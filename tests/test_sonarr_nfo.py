"""Sonarr NFO repair through Flask, workers and real hardlinks in temporary directories."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError, QbitClient
from linkcheck.config import Config
from linkcheck.sonarr_nfo import _check_download
from linkcheck.torrent_meta import parse_torrent
from tests.test_qui_search_manager import bencode


TRACKER = 'tracker.example'
HEADERS = {'X-LinkCheck-Request': '1'}
BASE = '/api/sonarr/nfo/'


class SonarrNfoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'tv' / 'Nordlicht' / 'Staffel 02'
        self.save = self.root / 'torrents' / 'TV'
        self.folder.mkdir(parents=True)
        (self.root / 'movies').mkdir()
        self.sonarr = MagicMock()
        self.backend = 'qbit'
        self.qbit = MagicMock(spec=QbitClient)
        self.enterContext(patch('linkcheck.sonarr_nfo.SonarrClient', return_value=self.sonarr))
        self.enterContext(patch('linkcheck.sonarr_nfo.create_torrent_client', return_value=self.qbit))
        self.enterContext(patch('linkcheck.sonarr_nfo._POLL_SECONDS', 0))
        self.enterContext(patch('linkcheck.sonarr_nfo._CHECK_TIMEOUT', 0.1))
        self.enterContext(patch('linkcheck.sonarr_nfo._ACTION_TIMEOUT', 0.1))
        self.addCleanup(self.qbit.add_torrent_stopped.assert_not_called)
        self.sources, self.targets, self.videos, self.rows = [], [], [], []
        entries, data = [], b''
        for episode in (1, 2):
            sub = f'Folge {episode}'
            release = f'Gruppe.S02E0{episode}'
            video = self.folder / f'Lokaler Name {episode}.mkv'
            video.write_bytes(f'Video Folge {episode}'.encode())
            # Both NFOs have the same size, but only one has kept the release name.
            nfo = (self.folder / (release.upper() + '.nFo') if episode == 1
                   else self.folder / (video.stem.upper() + '.NFO'))
            nfo.write_bytes(f'NFO {episode}'.encode())
            self.rows.append(dict(id=episode, title=f'Nordlicht S02E0{episode}', path=str(self.folder.parent),
                                  series_id=88, series_title='Nordlicht', season=2, hasFile=True,
                                  episodes=[dict(id=episode + 10, number=episode, season=2)],
                                  movieFile=dict(id=episode, path=str(video), size=video.stat().st_size)))
            dest = self.save / 'Nordlicht.S02' / sub
            dest.mkdir(parents=True)
            linked = dest / (release + '.mkv')
            linked.hardlink_to(video)
            self.videos.append(linked)
            self.sources.append(nfo)
            self.targets.append(dest / (release.lower() + '.NFO'))
            for name, content in ((linked.name, video.read_bytes()), (self.targets[-1].name, nfo.read_bytes())):
                entries.append({b'length': len(content), b'path': [sub.encode(), name.encode()]})
                data += content
        self.entries, self.data = entries, data
        self.configure_torrent(entries, data)
        self.sonarr.library.return_value = dict(files=self.rows)
        self.sonarr.series_files.return_value = self.rows

    def configure_torrent(self, entries, data):
        # The NFOs share pieces with the adjacent video data.
        pieces = b''.join(hashlib.sha1(data[i:i + 16]).digest() for i in range(0, len(data), 16))
        raw = bencode({b'announce': b'https://tracker.example/secret-passkey/announce',
                       b'info': {b'name': b'Nordlicht.S02', b'files': entries,
                                 b'piece length': 16, b'pieces': pieces}})
        metadata = parse_torrent(raw)
        self.infohash = metadata['infohash']
        self.items = [dict(index=i, name=f['relative_path'], size=f['length'], priority=1,
                           progress=0 if f['relative_path'].endswith('.NFO') else 0.97)
                      for i, f in enumerate(metadata['files'])]
        self.torrent = dict(hash=self.infohash, name='Nordlicht.S02', save_path=str(self.save),
                            state='stoppedDL', progress=0.97, total_size=metadata['total_length'], amount_left=10)
        self.qbit.torrents.return_value = [self.torrent]
        self.qbit.torrent_by_hash.side_effect = lambda _: self.torrent.copy()
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/secret-passkey/announce')]
        self.qbit.files.side_effect = lambda _: [item.copy() for item in self.items]
        self.qbit.export_torrent.return_value = raw
        self.qbit.stop_import.side_effect = self.stop
        self.qbit.recheck.side_effect = self.complete
        self.qbit.start_import.side_effect = self.resume

    def stop(self, infohash):
        self.assertEqual(infohash, self.infohash)
        self.assertFalse(any(path.exists() for path in self.targets))
        self.torrent['state'] = 'stoppedDL'

    def complete(self, infohash):
        self.assertEqual(infohash, self.infohash)
        self.assertEqual(self.torrent['state'], 'stoppedDL')
        for src, dst in zip(self.sources, self.targets):
            self.assertTrue(src.samefile(dst))
        self.torrent.update(state='stoppedUP', progress=1, amount_left=0)
        for item in self.items:
            item['progress'] = 1

    def resume(self, infohash):
        self.assertEqual(infohash, self.infohash)
        self.assertEqual(self.torrent['state'], 'stoppedUP')
        self.assertEqual(self.torrent['progress'], 1)
        self.assertTrue(all(item['progress'] == 1 for item in self.items))
        self.torrent['state'] = 'stalledUP'

    def open_app(self, enabled=True):
        cfg = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
                     'http://qbit.example', '', '', str(self.root), str(self.root / 'movies'),
                     str(self.root / 'torrents'), str(self.root / 'config'), repair_enabled=enabled,
                     sonarr_url='http://sonarr.example', sonarr_api_key='sonarr-secret', series_root=str(self.root / 'tv'),
                     torrent_backend=self.backend, qui_url='http://qui.example', qui_instance_id=1, qui_api_key='qui-secret')
        app = create_app(cfg)
        self.client = app.test_client()
        self.worker = app.extensions['linkcheck_manager']
        store = app.extensions['linkcheck_store']
        self.addCleanup(store.close)
        self.addCleanup(self.join)
        store.register_trackers([TRACKER, 'other.example'])
        store.set_preferences([TRACKER], 'any')

    def join(self):
        if self.worker.thread:
            self.worker.thread.join(10)
            self.assertFalse(self.worker.thread.is_alive())

    def post(self, action, body, status=202, headers=HEADERS):
        response = self.client.post(BASE + action, json=body, headers=headers)
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        if status != 202:
            return
        self.assertTrue(response.json['started'])
        self.join()
        state = self.client.get('/api/state')
        self.assertEqual(state.status_code, 200)
        self.assertNotIn(b'secret-passkey', state.data)
        self.assertNotIn(self.infohash.encode(), state.data)
        return state.json['nfo']

    def plan(self, enabled=True, tracker=TRACKER):
        self.open_app(enabled)
        state = self.post('plan', dict(tracker_ids=[tracker]))
        self.assertIsNone(state['error'], state)
        self.assertIsNone(state['result'])
        self.assertEqual(state['plan']['tracker_ids'], [tracker])
        self.assertTrue(state['plan']['expires_at'])
        self.qbit.recheck.assert_not_called()
        self.qbit.stop_import.assert_not_called()
        self.qbit.start_import.assert_not_called()
        self.assertFalse(any(path.exists() for path in self.targets))
        return state['plan']

    def test_staffelpack_verified_before_linking_and_rechecked_once(self):
        plan = self.plan()
        self.sonarr.library.assert_called_once()
        self.sonarr.series_files.assert_not_called()
        self.assertEqual(plan['warnings'], [])
        self.assertEqual(plan['active'], 0)
        self.assertEqual(plan['files'], [dict(source=str(src), target=str(dst), title=row['title'], active=False)
                                        for src, dst, row in zip(self.sources, self.targets, self.rows)])
        self.qbit.export_torrent.assert_called_once_with(self.infohash)
        self.qbit.export_torrent.reset_mock()
        state = self.post('apply', dict(plan_id=plan['id']))
        self.assertIsNone(state['plan'])
        self.assertIsNone(state['error'], state)
        self.assertEqual(state['result'], dict(linked=2, rechecked=1, skipped=0, resumed=0, warnings=[]))
        for src, dst in zip(self.sources, self.targets):
            self.assertTrue(src.samefile(dst))
        self.sonarr.series_files.assert_called_once_with(88)
        self.qbit.export_torrent.assert_called_once_with(self.infohash)
        self.qbit.recheck.assert_called_once_with(self.infohash)
        self.qbit.stop_import.assert_not_called()
        self.qbit.start_import.assert_not_called()
        self.post('apply', dict(plan_id=plan['id']), 409)

    def add_foreign_download(self):
        # Same season, episode, tracker and size. Neither the video inode nor
        # the release NFO belongs to the selected Sonarr series.
        local = self.root / 'tv' / 'Suedlicht' / 'Staffel 02'
        local.mkdir(parents=True)
        video = local / 'Lokaler Name 1.mkv'
        video.write_bytes(b'Video Folge X')
        self.assertEqual(video.stat().st_size, self.videos[0].stat().st_size)
        nfo = local / 'Suedlicht.S02E01.nfo'
        nfo.write_bytes(b'NFO X')
        other = dict(self.rows[0], id=101, series_id=99, series_title='Suedlicht',
                     title='Suedlicht S02E01', path=str(local.parent),
                     movieFile=dict(id=101, path=str(video), size=video.stat().st_size),
                     episodes=[dict(id=111, number=1, season=2)])
        self.sonarr.library.return_value = dict(files=[*self.rows, other])
        folder = self.save / 'Suedlicht.S02'
        folder.mkdir()
        linked = folder / 'Suedlicht.S02E01.mkv'
        linked.hardlink_to(video)
        self.assertFalse(linked.samefile(self.videos[0]))
        data = linked.read_bytes() + nfo.read_bytes()
        raw = bencode({b'info': {b'name': folder.name.encode(), b'piece length': 32,
                                b'pieces': hashlib.sha1(data).digest(),
                                b'files': [{b'length': f.stat().st_size, b'path': [f.name.encode()]}
                                           for f in (linked, nfo)]}})
        metadata = parse_torrent(raw)
        other_hash = metadata['infohash']
        # A custom client title can include the selected show's name. The actual
        # file paths still have to match before exporting this torrent.
        foreign = dict(self.torrent, hash=other_hash, name='Nordlicht und Suedlicht',
                       state='downloading', total_size=len(data), amount_left=5)
        self.qbit.torrents.return_value.insert(0, foreign)
        items = [dict(index=i, name=f['relative_path'], size=f['length'], priority=1, progress=0 if i else 0.97)
                 for i, f in enumerate(metadata['files'])]
        self.qbit.files.side_effect = lambda h: [item.copy() for item in (items if h == other_hash else self.items)]
        selected_raw = self.qbit.export_torrent.return_value
        self.qbit.export_torrent.side_effect = lambda h: raw if h == other_hash else selected_raw
        return folder / nfo.name

    def test_selected_series_ignores_unrelated_download_without_snapshot(self):
        other_target = self.add_foreign_download()
        self.torrent['state'] = 'stalledDL'
        self.open_app()
        self.assertIsNone(self.worker.store.snapshot('sonarr'))
        state = self.post('plan', dict(tracker_ids=[TRACKER], series_id=88))
        self.assertIsNone(state['error'], state)
        plan = state['plan']
        for value in (state, plan):
            self.assertEqual(value['series_id'], 88)
            self.assertEqual(value['series_title'], 'Nordlicht')
        self.assertEqual([f['target'] for f in plan['files']], list(map(str, self.targets)))
        self.assertEqual(plan['active'], 1)
        self.sonarr.library.assert_not_called()
        self.sonarr.series_files.assert_called_once_with(88)
        self.qbit.export_torrent.assert_called_once_with(self.infohash)
        self.qbit.stop_import.assert_not_called()
        self.post('apply', dict(plan_id=plan['id'], series_id=99), 400)
        self.qbit.stop_import.assert_not_called()
        self.sonarr.series_files.reset_mock()
        self.assert_resumed_once(plan['id'])
        self.sonarr.series_files.assert_called_once_with(88)
        self.sonarr.library.assert_not_called()
        self.assertTrue(all(c.args == (self.infohash,) for c in self.qbit.export_torrent.call_args_list))
        self.assertFalse(other_target.exists())
        final = self.client.get('/api/state').json['nfo']
        self.assertEqual(final['series_id'], 88)
        self.assertEqual(final['series_title'], 'Nordlicht')

    def test_selected_series_copies_with_matching_release_nfo_are_kept(self):
        self.separate_videos()
        self.sources[1].rename(self.folder / 'Gruppe.S02E02.nfo')
        self.open_app()
        state = self.post('plan', dict(tracker_ids=[TRACKER], series_id=88))
        self.assertIsNone(state['error'], state)
        self.assertEqual(len(state['plan']['files']), 2, state)
        self.qbit.export_torrent.assert_called_once_with(self.infohash)
        self.sonarr.library.assert_not_called()

    def assert_mixed_pack_is_skipped(self, foreign_name):
        # The extra video is complete, but has no NFO or video link to the selected series.
        foreign = self.save / 'Nordlicht.S02' / foreign_name
        foreign.write_bytes(b'Video Folge X')
        extra = {b'path': [foreign.name.encode()], b'length': foreign.stat().st_size}
        self.configure_torrent([*self.entries, extra], self.data + foreign.read_bytes())
        self.items[-1]['progress'] = 1
        self.torrent['state'] = 'downloading'
        self.open_app()
        state = self.post('plan', dict(tracker_ids=[TRACKER], series_id=88))
        self.assertIsNone(state['error'], state)
        self.assertFalse(state['plan']['files'], state)
        self.post('apply', dict(plan_id=state['plan']['id']), 409)
        self.qbit.stop_import.assert_not_called()
        self.qbit.recheck.assert_not_called()
        self.assertFalse(any(path.exists() for path in self.targets))

    def test_selected_series_skips_mixed_torrent_with_unmapped_video(self):
        self.assert_mixed_pack_is_skipped('Suedlicht.S02E03.mkv')

    def test_mixed_torrent_same_size_and_episode_are_insufficient_for_extra_video(self):
        self.assert_mixed_pack_is_skipped('Suedlicht.S02E02.mkv')

    def test_foreign_series_id_from_sonarr_cannot_supply_sources(self):
        self.sonarr.series_files.return_value = [dict(row, series_id=99, series_title='Suedlicht')
                                                 for row in self.rows]
        self.open_app()
        state = self.post('plan', dict(tracker_ids=[TRACKER], series_id=88))
        self.assertFalse((state['plan'] or {}).get('files'))
        self.assertNotEqual(state['series_title'], 'Suedlicht')
        self.sonarr.series_files.assert_called_once_with(88)
        self.sonarr.library.assert_not_called()
        self.qbit.export_torrent.assert_not_called()
        self.qbit.stop_import.assert_not_called()

    def test_series_changed_after_preview_does_not_stop_download(self):
        self.torrent['state'] = 'downloading'
        self.open_app()
        plan = self.post('plan', dict(tracker_ids=[TRACKER], series_id=88))['plan']
        self.sonarr.series_files.return_value = [dict(row, series_id=99) for row in self.rows]
        self.assert_skipped_without_actions(plan['id'])
        self.qbit.stop_import.assert_not_called()
        self.sonarr.library.assert_not_called()

    def test_empty_series_does_not_fall_back_to_library_or_leak_into_next_plan(self):
        self.sonarr.series_files.return_value = []
        self.open_app()
        empty = self.post('plan', dict(tracker_ids=[TRACKER], series_id=99))
        self.assertEqual(empty['series_id'], 99)
        self.assertFalse((empty['plan'] or {}).get('files'))
        self.sonarr.library.assert_not_called()
        self.qbit.export_torrent.assert_not_called()
        library = self.post('plan', dict(tracker_ids=[TRACKER]))
        self.sonarr.library.assert_called_once()
        for value in (library, library['plan']):
            self.assertIsNone(value['series_id'])
            self.assertFalse(value['series_title'])
        self.assertEqual(len(library['plan']['files']), 2)

    def test_invalid_series_id_never_expands_to_entire_library(self):
        self.open_app()
        for value in (None, True, False, 0, -1, 1.0, '88', [], {}):
            with self.subTest(value=value):
                self.post('plan', dict(tracker_ids=[TRACKER], series_id=value), 400)
        self.sonarr.library.assert_not_called()
        self.sonarr.series_files.assert_not_called()
        self.qbit.torrents.assert_not_called()

    def test_wrong_piece_rejects_entire_torrent(self):
        self.sources[1].write_bytes(self.sources[0].read_bytes())
        plan = self.plan()
        self.assertFalse(plan['files'])
        self.assertIn('Piece', str(plan['warnings']))
        self.post('apply', dict(plan_id=plan['id']), 409)

    def separate_videos(self):
        for linked in self.videos:
            content = linked.read_bytes()
            linked.unlink()
            linked.write_bytes(content)

    def test_video_copies_without_original_nfo_names_are_not_evidence(self):
        self.separate_videos()
        self.sources[0].rename(self.folder / 'Lokaler Name 1.nfo')
        self.assertFalse(self.plan()['files'])

    def test_video_copies_require_exact_release_names_and_matching_pieces(self):
        self.separate_videos()
        self.sources[1] = self.sources[1].rename(self.folder / 'GRUPPE.S02E02.nfo')
        plan = self.plan()
        self.assertEqual(len(plan['files']), 2, plan)
        state = self.post('apply', dict(plan_id=plan['id']))
        self.assertEqual(state['result']['linked'], 2, state)
        for src, dst in zip(self.sources, self.targets):
            self.assertTrue(src.samefile(dst))
        for video, row in zip(self.videos, self.rows):
            self.assertFalse(video.samefile(row['movieFile']['path']))
        self.qbit.recheck.assert_called_once_with(self.infohash)

    def test_exact_release_name_does_not_override_size_mismatch(self):
        self.separate_videos()
        self.sources[1].rename(self.folder / 'GRUPPE.S02E02.nfo')
        Path(self.rows[1]['movieFile']['path']).write_bytes(b'different video length')
        self.assertFalse(self.plan()['files'])

    def test_exact_release_name_does_not_override_episode_mismatch(self):
        self.separate_videos()
        self.sources[1].rename(self.folder / 'GRUPPE.S02E02.nfo')
        self.rows[0]['episodes'][0]['number'] = 7
        self.assertFalse(self.plan()['files'])

    def test_nonselected_tracker_skipped_before_file_list(self):
        self.assertFalse(self.plan(tracker='other.example')['files'])
        self.qbit.files.assert_not_called()
        self.qbit.export_torrent.assert_not_called()

    def test_changed_tracker_blocks_application(self):
        plan = self.plan()
        self.qbit.trackers.return_value = [dict(url='https://other.example/announce')]
        result = self.post('apply', dict(plan_id=plan['id']))['result']
        self.assertEqual(result['skipped'], 2)
        self.assertFalse(any(path.exists() for path in self.targets))
        self.qbit.recheck.assert_not_called()

    def test_mismatched_export_hash_is_rejected(self):
        self.torrent['hash'] = '0' * 40
        plan = self.plan()
        self.assertFalse(plan['files'])
        self.assertTrue(plan['warnings'])

    def test_partial_download_is_preserved(self):
        partial = Path(str(self.targets[1]) + '.!qB')
        partial.write_bytes(b'partial')
        plan = self.plan()
        self.assertFalse(plan['files'])
        self.assertTrue(plan['warnings'])
        self.assertEqual(partial.read_bytes(), b'partial')

    def active_plan(self, state='downloading'):
        self.torrent['state'] = state
        plan = self.plan()
        self.assertEqual(plan['active'], 1, plan)
        self.assertEqual([f['active'] for f in plan['files']], [True, True])
        self.assertEqual(self.torrent['state'], state)
        return plan['id']

    def assert_resumed_once(self, plan_id):
        state = self.post('apply', dict(plan_id=plan_id))
        self.assertIsNone(state['error'], state)
        self.assertEqual(state['result'], dict(linked=2, rechecked=1, skipped=0, resumed=1, warnings=[]))
        self.qbit.stop_import.assert_called_once_with(self.infohash)
        self.qbit.recheck.assert_called_once_with(self.infohash)
        self.qbit.start_import.assert_called_once_with(self.infohash)
        self.assertEqual(self.torrent['state'], 'stalledUP')

    def test_active_torrent_fast_recheck_resumes_only_after_confirmation(self):
        self.assert_resumed_once(self.active_plan('stalledDL'))

    def test_qui_waits_for_a_new_snapshot_between_complete_observations(self):
        self.backend = 'qui'
        plan_id = self.active_plan('stalledDL')
        with patch('linkcheck.sonarr_nfo.time.sleep') as sleep:
            self.assert_resumed_once(plan_id)
        self.assertTrue(any(c.args[0] > 2 for c in sleep.call_args_list))

    def test_waits_for_confirmed_stop_when_client_status_lags(self):
        plan_id = self.active_plan('stalledDL')
        stale = []

        def delayed_status(infohash):
            if self.qbit.stop_import.called and len(stale) < 3:
                self.assertFalse(any(path.exists() for path in self.targets))
                stale.append(infohash)
                return dict(self.torrent, state='stalledDL')
            return self.torrent.copy()

        self.qbit.torrent_by_hash.side_effect = delayed_status
        self.assert_resumed_once(plan_id)
        self.assertEqual(stale, [self.infohash] * 3)

    def test_active_torrent_with_skipped_file_is_not_stopped(self):
        self.torrent['state'] = 'downloading'
        self.items[0]['priority'] = 0
        plan = self.plan()
        self.assertFalse(plan['files'])
        self.assertIn('abgewählt', str(plan['warnings']))

    def test_active_download_must_be_explainable_by_shared_pieces(self):
        file = dict(relative_path='episode.mkv', length=10000)
        source = MagicMock()
        source.st.st_size = file['length']
        item = dict(priority=1, progress=0.99)
        args = dict(files=[file]), {'episode.mkv': item}, [source]
        _check_download(*args, [100])
        for covered in (0, 50):
            with self.assertRaises(ClientError):
                _check_download(*args, [covered])

    def test_different_download_path_explained_before_matching(self):
        self.torrent.update(state='downloading', download_path=str(self.root / 'temporary'))
        self.videos[0].unlink()
        self.videos[1].unlink()
        plan = self.plan()
        self.assertFalse(plan['files'])
        self.assertIn('Downloadpfad', str(plan['warnings']))

    def test_changed_selection_invalidates_preview(self):
        plan_id = self.active_plan()
        self.worker.store.set_preferences(['other.example'], 'any')
        self.post('apply', dict(plan_id=plan_id), 409)
        self.qbit.stop_import.assert_not_called()
        self.qbit.recheck.assert_not_called()

    def test_readonly_target_detected_before_pause(self):
        plan_id = self.active_plan()
        with patch('linkcheck.sonarr_nfo.os.access', return_value=False):
            self.assert_skipped_without_actions(plan_id)
        self.qbit.stop_import.assert_not_called()

    def test_active_torrent_waits_for_observed_check_to_finish(self):
        plan_id = self.active_plan()
        observed = []

        def recheck(infohash):
            self.assertEqual(self.torrent['state'], 'stoppedDL')
            self.torrent['state'] = 'checkingDL'

        def status(infohash):
            if self.torrent['state'] == 'checkingDL':
                if not observed:
                    observed.append(infohash)
                else:
                    self.torrent['state'] = 'stoppedDL'
                    self.complete(infohash)
            return self.torrent.copy()

        self.qbit.recheck.side_effect = recheck
        self.qbit.torrent_by_hash.side_effect = status
        self.assert_resumed_once(plan_id)
        self.assertEqual(observed, [self.infohash])

    def assert_not_resumed(self, plan_id):
        result = self.post('apply', dict(plan_id=plan_id))['result']
        self.assertEqual(result['linked'], 2, result)
        self.assertEqual(result['rechecked'], 1)
        self.assertEqual(result['resumed'], 0)
        self.assertTrue(result['warnings'])
        self.qbit.stop_import.assert_called_once_with(self.infohash)
        self.qbit.recheck.assert_called_once_with(self.infohash)
        self.qbit.start_import.assert_not_called()
        for src, dst in zip(self.sources, self.targets):
            self.assertTrue(src.samefile(dst))

    def test_check_still_in_progress_never_resumes(self):
        plan_id = self.active_plan('queuedDL')
        self.qbit.recheck.side_effect = lambda _: self.torrent.update(state='checkingDL')
        self.assert_not_resumed(plan_id)

    def test_ninety_nine_percent_is_insufficient_for_resume(self):
        plan_id = self.active_plan('forcedDL')
        self.qbit.recheck.side_effect = lambda _: self.torrent.update(progress=0.99, amount_left=1)
        self.assert_not_resumed(plan_id)

    def test_global_completion_does_not_override_incomplete_file(self):
        plan_id = self.active_plan()

        def incomplete(infohash):
            self.complete(infohash)
            self.items[1]['progress'] = 0

        self.qbit.recheck.side_effect = incomplete
        self.assert_not_resumed(plan_id)

    def test_one_complete_reading_is_insufficient_for_resume(self):
        plan_id = self.active_plan()
        complete_reads = []

        def files(infohash):
            items = [item.copy() for item in self.items]
            if self.torrent['state'] == 'stoppedUP':
                if complete_reads:
                    items[1]['progress'] = 0
                complete_reads.append(infohash)
            return items

        self.qbit.files.side_effect = files
        self.assert_not_resumed(plan_id)
        self.assertGreaterEqual(len(complete_reads), 2)

    def test_save_path_changed_during_check_prevents_resume(self):
        plan_id = self.active_plan()

        def moved(infohash):
            self.complete(infohash)
            self.torrent['save_path'] = str(self.save.parent)

        self.qbit.recheck.side_effect = moved
        self.assert_not_resumed(plan_id)

    def assert_skipped_without_actions(self, plan_id):
        result = self.post('apply', dict(plan_id=plan_id))['result']
        self.assertEqual(result['skipped'], 2, result)
        self.assertEqual(result['resumed'], 0)
        self.assertFalse(any(path.exists() for path in self.targets))
        self.qbit.recheck.assert_not_called()
        self.qbit.start_import.assert_not_called()

    def test_stop_not_confirmed_prevents_links_and_recheck(self):
        plan_id = self.active_plan()
        self.qbit.stop_import.side_effect = None
        self.assert_skipped_without_actions(plan_id)
        self.qbit.stop_import.assert_called_once_with(self.infohash)

    def test_source_changed_during_stop_is_checked_again_before_linking(self):
        plan_id = self.active_plan()

        def stop_and_change_source(infohash):
            self.stop(infohash)
            self.sources[1].write_bytes(b'other')

        self.qbit.stop_import.side_effect = stop_and_change_source
        self.assert_skipped_without_actions(plan_id)
        self.qbit.stop_import.assert_called_once_with(self.infohash)
        self.assertEqual(self.torrent['state'], 'stoppedDL')

    def test_manually_stopped_since_preview_is_skipped(self):
        plan_id = self.active_plan()
        self.torrent['state'] = 'stoppedDL'
        self.assert_skipped_without_actions(plan_id)
        self.qbit.stop_import.assert_not_called()

    def test_save_path_changed_since_preview_prevents_stop(self):
        plan_id = self.active_plan()
        self.torrent['save_path'] = str(self.save.parent)
        self.assert_skipped_without_actions(plan_id)
        self.qbit.stop_import.assert_not_called()

    def test_download_completed_since_preview_prevents_stop(self):
        plan_id = self.active_plan()
        self.torrent.update(state='stalledUP', progress=1, amount_left=0)
        self.assert_skipped_without_actions(plan_id)
        self.qbit.stop_import.assert_not_called()

    def test_same_size_mutation_after_plan_blocks_all_links(self):
        plan = self.plan()
        self.sources[1].write_bytes(b'other')
        state = self.post('apply', dict(plan_id=plan['id']))
        self.assertEqual(state['result']['skipped'], 2)
        self.assertIn('Piece', str(state['result']['warnings']))
        self.assertFalse(any(path.exists() for path in self.targets))
        self.qbit.recheck.assert_not_called()

    def test_restarted_torrent_is_skipped(self):
        plan = self.plan()
        self.torrent['state'] = 'downloading'
        self.assert_skipped_without_actions(plan['id'])
        self.qbit.stop_import.assert_not_called()

    def test_late_target_is_never_overwritten(self):
        plan = self.plan()
        self.targets[1].write_bytes(b'keep this file')
        state = self.post('apply', dict(plan_id=plan['id']))
        self.assertEqual(state['result']['skipped'], 2)
        self.assertEqual(self.targets[1].read_bytes(), b'keep this file')
        self.assertFalse(self.targets[0].exists())
        self.qbit.recheck.assert_not_called()

    def test_read_only_permits_preview_but_not_apply(self):
        plan = self.plan(enabled=False)
        self.assertEqual(len(plan['files']), 2)
        self.post('apply', dict(plan_id=plan['id']), 403)
        self.sonarr.series_files.assert_not_called()
        self.assertFalse(any(path.exists() for path in self.targets))

    def test_invalid_or_injected_plan_and_cross_origin_are_rejected(self):
        plan_id = self.active_plan()
        self.post('apply', dict(plan_id='invalid'), 409)
        self.post('apply', dict(plan_id=plan_id, files=[]), 400)
        for headers in ({}, {**HEADERS, 'Origin': 'http://other.example'}):
            self.post('plan', dict(tracker_ids=[TRACKER]), 403, headers)
            self.post('apply', dict(plan_id=plan_id), 403, headers)
        self.sonarr.series_files.assert_not_called()
        self.qbit.stop_import.assert_not_called()
        self.assertFalse(any(path.exists() for path in self.targets))

    def test_unknown_or_malformed_tracker_selection_cannot_start_worker(self):
        self.open_app()
        for ids in ([], TRACKER, [TRACKER, TRACKER], [None]):
            self.post('plan', dict(tracker_ids=ids), 400)
        self.post('plan', dict(tracker_ids=['unknown.example']), 409)
        self.sonarr.library.assert_not_called()
        self.qbit.torrents.assert_not_called()
