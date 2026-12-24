"""Scoped Sonarr repairs from the HTTP request to real, verified hardlinks."""

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.config import Config
from linkcheck.repair_fs import execute_repair
from linkcheck.store import Store


class SeriesRepairTests(unittest.TestCase):
    tracker = 'tracker.example'
    headers = {'X-LinkCheck-Request': '1'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for directory in ('movies', 'series', 'torrents', 'config'):
            (self.root / directory).mkdir()
        self.config = Config('http://radarr.example', 'http://radarr.example', 'movie-key',
                             'http://qbit.example', '', '', str(self.root), str(self.root / 'movies'),
                             str(self.root / 'torrents'), str(self.root / 'config'), repair_enabled=True,
                             sonarr_url='https://sonarr.example', sonarr_api_key='series-secret',
                             series_root=str(self.root / 'series'))
        self.store = Store(self.root / 'state.sqlite3')
        self.addCleanup(self.store.close)
        self.store.register_trackers([self.tracker, 'other.example'])
        self.app = create_app(self.config, self.store)
        self.client = self.app.test_client()
        self.scans = self.app.extensions['linkcheck_manager']
        self.radarr = self.enterContext(patch('linkcheck.repair_plan.RadarrClient'))
        self.sonarr = self.enterContext(patch('linkcheck.repair_plan.SonarrClient')).return_value
        self.qbit = self.enterContext(patch('linkcheck.repair_plan.QbitClient')).return_value
        self.sources, self.targets, self.live = {}, {}, {}
        rows = []
        # All videos have the same size, including a different series and an unverified candidate.
        for file_id, show, season, numbers, status in (
                (10, 18, 0, [1], 'copy'), (11, 18, 1, [1], 'copy'),
                (12, 18, 2, [1], 'copy'), (13, 18, 2, [2, 3], 'copy'),
                (14, 18, 2, [4], 'candidate'), (15, 18, 2, [5], 'missing'),
                (16, 19, 2, [1], 'copy')):
            title = 'Nordlicht' if show == 18 else 'Andere Serie'
            code = f'S{season:02d}' + ''.join(f'E{n:02d}' for n in numbers)
            source = self.root / 'torrents' / f'{title}.{code}.mkv'
            target = self.root / 'series' / title / f'Season {season:02d}' / f'{title} - {code}.mkv'
            target.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(f'data-{file_id}'.encode())
            target.write_bytes(source.read_bytes())
            self.sources[file_id], self.targets[file_id] = source, target
            episodes = [dict(id=100 * file_id + n, number=n, season=season, title=f'Folge {n}') for n in numbers]
            row = dict(id=file_id, title=f'{title} · {code}', series_title=title, series_id=show,
                       tvdb_id=1000 + show, season=season, episodes=episodes)
            self.live[file_id] = dict(row, hasFile=True, path=str(target.parent.parent),
                                      movieFile=dict(path=str(target), size=target.stat().st_size))
            statuses = {self.tracker: dict(status=status, torrent_names=['Release']),
                        'other.example': dict(status='copy' if file_id == 15 else 'missing')}
            rows.append(dict(row, statuses=statuses, path=str(target), size=target.stat().st_size))
        self.snapshot = dict(library='sonarr', movies=rows, complete=True, scanned_at='original',
                             tracker_counts={self.tracker: 1, 'other.example': 1})
        self.store.set_snapshot(self.snapshot, 'sonarr')
        self.store.set_snapshot(dict(movies=[dict(id=12, title='Film')]))
        self.sonarr.series_files.return_value = [row for row in self.live.values() if row['series_id'] == 18]
        self.sidecars = []
        for suffix in ('.nfo', '.srt'):
            self.sources[12].with_suffix(suffix).write_bytes(b'torrent')
            extra = self.targets[12].with_suffix(suffix)
            extra.write_bytes(b'local')
            self.sidecars.append(extra)
        self.qbit.torrents.return_value = [dict(hash='internal-torrent-hash', name='Release',
                                               save_path=self.config.torrent_root, state='stalledUP', progress=1)]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/private-passkey/announce')]
        self.qbit.files.return_value = [dict(name=p.name, size=p.stat().st_size, progress=1)
                                        for p in (self.root / 'torrents').iterdir()]

    def request(self, **fields):
        body = dict(library='sonarr', series_scope={'series_id': 18, 'season': 2}, tracker_id=self.tracker)
        body.update(fields)
        return self.client.post('/api/repair/plan', json=body, headers=self.headers)

    def finish(self, response):
        self.assertEqual(response.status_code, 202, response.json)
        self.scans.thread.join(10)
        self.assertFalse(self.scans.thread.is_alive())
        self.assertEqual(self.scans.status()['library'], 'sonarr')
        self.radarr.assert_not_called()
        return self.client.get('/api/state?library=sonarr').json['repair']

    def plan(self, season=2, expected=(12, 13)):
        scope = {'series_id': 18}
        if season is not None:
            scope['season'] = season
        state = self.finish(self.request(series_scope=scope))
        self.assertIsNone(state['error'])
        plan = state['plan']
        self.assertEqual(plan['series_scope'], scope)
        self.assertIsNone(plan['movie_id'])
        self.assertEqual(plan['tracker_id'], self.tracker)
        self.assertEqual(plan['library'], 'sonarr')
        self.assertCountEqual([(f['source'], f['target'], f['kind'], f['action']) for f in plan['files']],
                              [(str(self.sources[i]), str(self.targets[i]), 'video', 'replace') for i in expected])
        for private in ('private-passkey', 'internal-torrent-hash', 'source_signature', 'target_signature', 'sha256'):
            self.assertNotIn(private, str(plan))
        self.assertEqual(self.linked(), set())
        self.sonarr.series_files.assert_called_once_with(18)
        self.qbit.torrents.assert_called_once()
        self.qbit.files.assert_called_once_with('internal-torrent-hash')
        return plan

    def apply(self, plan):
        return self.finish(self.client.post('/api/repair/apply', json={'plan_id': plan['id']}, headers=self.headers))

    def linked(self):
        return {i for i, target in self.targets.items() if target.samefile(self.sources[i])}

    def test_season_repairs_only_confirmed_copies_and_double_episode_once(self):
        plan = self.plan()
        self.assertEqual(self.client.post('/api/repair/apply', json={'plan_id': 'wrong'}, headers=self.headers).status_code, 409)
        self.assertEqual(self.linked(), set())
        applied = self.apply(plan)
        self.assertIsNone(applied['error'])
        result = applied['result']
        self.assertTrue(result['verified'])
        self.assertEqual(result['linked_count'], 2)
        self.assertEqual(result['series_scope'], plan['series_scope'])
        self.assertEqual(self.linked(), {12, 13})
        self.assertEqual(self.qbit.torrents.call_count, 2)
        self.assertEqual(self.qbit.files.call_count, 2)
        self.assertEqual(self.sonarr.series_files.call_count, 2)
        self.assertEqual([p.read_bytes() for p in self.sidecars], [b'local', b'local'])
        self.assertFalse(list((self.root / 'config' / 'repairs').glob('*.json')))
        self.assertEqual(self.store.snapshot(), dict(movies=[dict(id=12, title='Film')]))
        saved = self.store.snapshot('sonarr')
        self.assertEqual(saved['scanned_at'], 'original')
        for original, row in zip(self.snapshot['movies'], saved['movies'], strict=True):
            if row['id'] in (12, 13):
                self.assertEqual(row['statuses'][self.tracker]['status'], 'linked')
            else:
                self.assertEqual(row, original)
        history = self.store.list_history(kind='repair', library='sonarr')['items']
        self.assertEqual(history[0]['details']['scope'], 'series')
        self.assertEqual(history[0]['details']['linked_count'], 2)
        self.assertEqual(self.client.post('/api/repair/apply', json={'plan_id': plan['id']}, headers=self.headers).status_code, 409)
        self.assertEqual(self.request().status_code, 409)

    def test_entire_series_includes_specials_and_other_seasons_but_not_other_series(self):
        result = self.apply(self.plan(None, (10, 11, 12, 13)))
        self.assertIsNone(result['error'])
        self.assertEqual(self.linked(), {10, 11, 12, 13})

    def test_specials_are_not_the_entire_series(self):
        self.apply(self.plan(0, (10,)))
        self.assertEqual(self.linked(), {10})

    def test_tracker_group_resolves_to_real_source_endpoint(self):
        alias = 'ipv6.example'
        self.store.register_trackers([alias])
        self.store.merge_trackers(self.tracker, [alias])
        for row in self.snapshot['movies']:
            row['statuses'][alias] = row['statuses'][self.tracker]
            row['statuses'][self.tracker] = dict(status='missing')
        self.store.set_snapshot(self.snapshot, 'sonarr')
        self.qbit.trackers.return_value = [dict(url=f'https://{alias}/announce')]
        self.apply(self.plan())
        self.assertEqual(self.linked(), {12, 13})
        row = next(r for r in self.store.snapshot('sonarr')['movies'] if r['id'] == 13)
        self.assertEqual(row['statuses'][alias]['status'], 'linked')
        self.assertEqual(row['statuses'][self.tracker]['status'], 'missing')

    def test_stale_copy_before_preview_is_skipped_with_warning(self):
        self.sources[13].write_bytes(b'changed')
        plan = self.plan(expected=(12,))
        self.assertTrue(any('S02E02E03' in warning for warning in plan['warnings']))
        self.apply(plan)
        self.assertEqual(self.linked(), {12})
        self.assertEqual(self.targets[13].read_bytes(), b'data-13')

    def test_changed_membership_after_preview_invalidates_entire_plan(self):
        plan = self.plan()
        self.live[13]['episodes'] = self.live[13]['episodes'][:1]
        self.assertTrue(self.apply(plan)['error'])
        self.assertEqual(self.linked(), set())
        self.assertEqual(self.store.snapshot('sonarr'), self.snapshot)

    def test_changed_torrent_after_preview_invalidates_entire_plan(self):
        plan = self.plan()
        self.qbit.torrents.return_value[0]['hash'] = 'another-hash'
        self.assertTrue(self.apply(plan)['error'])
        self.assertEqual(self.linked(), set())

    def test_tracker_group_change_after_preview_cannot_expand_repairs(self):
        plan = self.plan()
        self.store.merge_trackers(self.tracker, ['other.example'])
        self.assertTrue(self.apply(plan)['error'])
        self.assertEqual(self.linked(), set())

    def test_equal_size_edit_to_second_source_rejects_batch_before_first_write(self):
        plan = self.plan()
        self.sources[13].write_bytes(b'changed')
        self.assertEqual(self.sources[13].stat().st_size, self.targets[13].stat().st_size)
        self.assertTrue(self.apply(plan)['error'])
        self.assertEqual(self.linked(), set())
        self.assertEqual(self.targets[13].read_bytes(), b'data-13')
        self.assertEqual(self.store.snapshot('sonarr'), self.snapshot)

    def test_no_copy_in_selected_season_never_falls_back_to_other_seasons(self):
        for row in self.snapshot['movies']:
            if row['series_id'] == 18 and row['season'] == 2:
                row['statuses'][self.tracker]['status'] = 'candidate'
        self.store.set_snapshot(self.snapshot, 'sonarr')
        self.assertEqual(self.request().status_code, 409)
        self.sonarr.series_files.assert_not_called()
        self.qbit.torrents.assert_not_called()

    def test_cancel_between_files_keeps_only_the_confirmed_link(self):
        plan = self.plan()

        def apply_first(*args, **kwargs):
            result = execute_repair(*args, **kwargs)
            self.scans.cancel.set()
            return result

        with patch('linkcheck.repair_manager.execute_repair', side_effect=apply_first):
            self.apply(plan)
        self.assertEqual(self.scans.status()['phase'], 'cancelled')
        self.assertEqual(len(self.linked()), 1)
        rows = self.store.snapshot('sonarr')['movies']
        self.assertEqual({row['id'] for row in rows if row['statuses'][self.tracker]['status'] == 'linked'}, self.linked())

    def test_scope_and_request_validation_never_expand_a_selection(self):
        for scope in (None, {}, [], {'series_id': True}, {'series_id': 18, 'season': False},
                      {'series_id': 18, 'season': -1}, {'series_id': 18, 'seasons': [1, 2]}):
            with self.subTest(scope=scope):
                self.assertEqual(self.request(series_scope=scope).status_code, 400)
        for kwargs in (dict(library='radarr'), dict(movie_id=12), dict(tracker_id=[]), dict(target='x')):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.request(**kwargs).status_code, 400)
        self.assertEqual(self.request(series_scope={'series_id': 999}).status_code, 404)
        self.assertEqual(self.request(tracker_id='absent.example').status_code, 404)
        self.qbit.torrents.assert_not_called()

    def test_writes_disabled_or_busy_blocks_scope_plan_before_live_lookups(self):
        readonly = create_app(replace(self.config, repair_enabled=False), self.store).test_client()
        body = dict(library='sonarr', tracker_id=self.tracker, series_scope={'series_id': 18})
        self.assertEqual(readonly.post('/api/repair/plan', json=body, headers=self.headers).status_code, 403)
        with patch.dict(self.scans.state, running=True):
            self.assertEqual(self.request().status_code, 409)
        self.sonarr.series_files.assert_not_called()
        self.qbit.torrents.assert_not_called()
