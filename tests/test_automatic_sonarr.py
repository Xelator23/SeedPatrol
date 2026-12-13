"""Automatic Sonarr imports reuse the manual pack planner and the real journalled executor."""

from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock

from linkcheck.clients import ClientError
from linkcheck.import_journal import read_pending_imports
from linkcheck.torrent_import_manager import AutomaticImportError
from linkcheck.torrent_meta import parse_torrent
from tests import test_scoped_import as scoped
from tests.test_automatic_import import write_pending


class AutomaticSonarrTests(unittest.TestCase):
    join = scoped.ScopedImportTests.join

    def setUp(self):
        scoped.ScopedImportTests.setUp(self)
        self.worker.state = dict(running=True, library='sonarr', kind='qui_search', phase='qui_auto_import')
        self.guard = Mock()
        self.radarr = self.store.snapshot()
        self.saved = self.store.snapshot('sonarr')
        for raw, old in zip(self.rows, self.saved['movies']):
            raw['title'] = old['title'] = f"Nordlicht · Folge {raw['id']}"
        self.store.set_snapshot(self.saved, 'sonarr')
        self.configure([2, 3], dict(series_id=88, season=2))

    def configure(self, ids, scope):
        data = scoped.release([self.items[i - 1] for i in ids])
        metadata = parse_torrent(data)
        self.args = dict(movie_id=None if scope else ids[0], torrent_bytes=data, save_path=str(self.save),
                         category='TV', tags=['ready'], progress=Mock(), cancel=self.worker.cancel,
                         expected_binding=self.manager._binding(), prewrite_guard=self.guard,
                         library='sonarr', series_scope=scope, verified_hash=metadata['infohash'], episode_files=ids)
        self.qbit.files.return_value = [dict(name=f['relative_path'], size=f['length'], progress=1, priority=1)
                                        for f in metadata['files']]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/announce')]
        state = dict(phase=None)
        self.qbit.add_torrent_stopped.side_effect = lambda *a: state.update(phase='stoppedUP')
        self.qbit.recheck.side_effect = lambda *_: state.update(phase='checkingUP')
        self.qbit.start_import.side_effect = lambda *_: state.update(phase='stalledUP')

        def torrent(infohash):
            if state['phase'] is None:
                return None
            value = dict(hash=infohash, state=state['phase'], save_path=str(self.save), download_path='',
                         auto_tmm=False, category='TV', tags='ready', progress=1, amount_left=0,
                         total_size=metadata['total_length'])
            if state['phase'] == 'checkingUP':
                state['phase'] = 'stoppedUP'
            return value

        self.qbit.torrent_by_hash.side_effect = torrent

    def execute(self, **args):
        return self.manager.execute_automatic(**{**self.args, **args})

    def assert_imported(self, expected_title):
        result = self.execute()
        ids = self.args['episode_files']
        self.assertEqual(result['status'], 'imported')
        self.assertEqual(result['library'], 'sonarr')
        self.assertEqual(result['episode_files'], sorted(ids))
        self.assertEqual(result.get('series_scope'), self.args['series_scope'])
        self.assertEqual(result['movie_id'], ids[0])
        self.assertEqual(result['title'], expected_title)
        self.guard.assert_called_once_with()
        self.qbit.add_torrent_stopped.assert_called_once_with(self.args['torrent_bytes'], str(self.save), 'TV', ['ready'])
        self.qbit.recheck.assert_called_once_with(self.args['verified_hash'])
        self.qbit.start_import.assert_called_once_with(self.args['verified_hash'])
        self.assertFalse(read_pending_imports(self.cfg))
        self.assertEqual(self.store.snapshot(), self.radarr)
        for row in self.store.snapshot('sonarr')['movies']:
            if row['id'] in ids:
                target = self.save / 'Nordlicht' / self.items[row['id'] - 1][0]
                self.assertTrue(target.samefile(row['path']))
                self.assertEqual(row['statuses']['tracker.example']['status'], 'linked')
            else:
                self.assertEqual(row, self.saved['movies'][row['id'] - 1])
        event, = self.store.list_history()['items']
        self.assertEqual((event['library'], event['movie_id'], event['movie_title']),
                         ('sonarr', ids[0], expected_title))
        self.assertEqual(event['details']['stage'], 'apply')
        self.assertIn('automatisch', event['title'])
        if self.args['series_scope']:
            self.assertEqual(event['details']['scope'], 'series')

    def test_season_import_updates_only_confirmed_files(self):
        self.assert_imported('Nordlicht · Staffel 2')

    def test_whole_series_preserves_primary_id_in_torrent_order(self):
        self.configure([3, 1, 2], dict(series_id=88))
        self.assert_imported('Nordlicht · Serie')

    def test_removed_category_or_tag_prevents_import(self):
        for choices in (dict(category='removed'), dict(tags=['removed'])):
            with self.subTest(choices=choices), self.assertRaises(AutomaticImportError):
                self.execute(**choices)
        self.api.series_files.assert_not_called()
        self.qbit.add_torrent_stopped.assert_not_called()
        self.assertFalse(self.save.exists())

    def test_episode_import_does_not_conflict_with_same_radarr_id(self):
        self.configure([1], None)
        write_pending(self.cfg, dict(movie_id=1, infohash='a' * 40, save_path=str(self.save),
                                    files=[dict(source=str(Path(self.cfg.movie_root) / 'Film.mkv'),
                                                target=str(self.save / 'Film.mkv'))]))
        result = self.execute()
        self.assertEqual((result['status'], result['episode_files'], result['title']),
                         ('imported', [1], 'Nordlicht · Folge 1'))
        self.assertEqual(self.store.snapshot(), self.radarr)
        self.assertEqual(self.store.list_history()['items'][0]['library'], 'sonarr')
        pending, = read_pending_imports(self.cfg)
        self.assertEqual(pending['library'], 'radarr')

    def test_existing_hash_does_not_mark_episodes_as_linked(self):
        self.qbit.torrent_by_hash.side_effect = lambda h: {'hash': h}
        result = self.execute()
        self.assertEqual(result['status'], 'already_exists')
        self.assertEqual(result['library'], 'sonarr')
        self.assertEqual(result['episode_files'], [2, 3])
        self.assertEqual(result['series_scope'], self.args['series_scope'])
        self.assertEqual(self.store.snapshot('sonarr'), self.saved)
        self.qbit.add_torrent_stopped.assert_not_called()
        self.api.series_files.assert_not_called()

    def test_empty_ambiguous_mixed_or_stale_proof_rejected_before_client(self):
        for changes in (dict(episode_files=[]), dict(episode_files=[2, 2]), dict(episode_files=[True, 3]),
                        dict(episode_files=[1, 3]), dict(episode_files=[3, 99]), dict(verified_hash='0' * 40),
                        dict(series_scope={'series_id': 89}), dict(series_scope=None, movie_id=2),
                        dict(library='radarr'), dict(movie_id=2)):
            with self.subTest(changes=changes), self.assertRaises(AutomaticImportError):
                self.execute(**changes)
        self.qbit.login.assert_not_called()
        self.api.series_files.assert_not_called()
        self.assertFalse(self.save.exists())

    def test_pack_must_match_exact_verified_set_even_when_other_files_match(self):
        with self.assertRaises(AutomaticImportError):
            self.execute(episode_files=[2])
        self.qbit.add_torrent_stopped.assert_not_called()
        self.guard.assert_not_called()
        self.assertFalse(self.save.exists())

    def test_secondary_episode_reassigned_by_sonarr_cannot_be_imported(self):
        self.rows[2]['episodes'][0]['id'] = 999
        with self.assertRaises(AutomaticImportError):
            self.execute()
        self.qbit.add_torrent_stopped.assert_not_called()
        self.assertFalse(self.save.exists())

    def test_guard_and_sonarr_binding_checked_before_write(self):
        for key in ('series_root', 'sonarr_url', 'sonarr_api_key'):
            self.manager.config = replace(self.cfg, **{key: 'changed'})
            with self.subTest(key=key), self.assertRaises(AutomaticImportError):
                self.execute()
        self.manager.config = self.cfg
        self.qbit.login.assert_not_called()
        with self.assertRaises(AutomaticImportError):
            self.execute(prewrite_guard=lambda: False)
        self.assertFalse(self.save.exists())

    def test_pending_secondary_file_is_reserved_before_any_client_call(self):
        write_pending(self.cfg, dict(library='sonarr', movie_id=3, infohash='a' * 40, save_path=str(self.save),
                                    files=[dict(source=str(self.root / 'old.mkv'), target=str(self.save / 'old.mkv'))]))
        with self.assertRaises(AutomaticImportError) as caught:
            self.execute()
        self.assertTrue(caught.exception.movie_blocked)
        self.assertTrue(caught.exception.safe_to_continue)
        self.qbit.login.assert_not_called()

    def test_uncertain_pack_keeps_journal_and_reserves_all_video_paths(self):
        self.qbit.add_torrent_stopped.side_effect = ClientError('qBittorrent: Antwort unklar.')
        with self.assertRaises(AutomaticImportError) as caught:
            self.execute()
        self.assertTrue(caught.exception.safe_to_continue)
        self.assertTrue(caught.exception.movie_blocked)
        self.assertFalse(caught.exception.blocked)
        pending, = read_pending_imports(self.cfg)
        self.assertEqual((pending['library'], pending['movie_id']), ('sonarr', 2))
        self.assertEqual(len(pending['files']), 2)
        self.assertEqual(self.store.snapshot('sonarr'), self.saved)
        self.configure([3], None)
        with self.assertRaises(AutomaticImportError) as conflict:
            self.execute()
        self.assertTrue(conflict.exception.movie_blocked)
        self.assertEqual(self.qbit.add_torrent_stopped.call_count, 1)
        self.configure([1], None)
        self.assertEqual(self.execute()['status'], 'imported')
        self.assertEqual(self.qbit.add_torrent_stopped.call_count, 2)
