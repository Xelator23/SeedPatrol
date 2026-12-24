"""Scoped Sonarr SHA tests using the real scanner, worker, API and temporary files."""

from copy import deepcopy
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from linkcheck import scanner
from tests import test_series_flow as fixtures


class SeriesShaTests(unittest.TestCase):
    join = fixtures.SeriesFlowTests.join
    post = fixtures.SeriesFlowTests.post
    scan = fixtures.SeriesFlowTests.scan

    def setUp(self):
        fixtures.SeriesFlowTests.setUp(self)
        self.scope = dict(series_id=88, season=2)
        self.body = dict(library='sonarr', deep=True, series_scope=self.scope)
        # One single and one double episode in season 2, one special and
        # another series. The special has the same byte size as a selected file.
        for file_id, show, season, data in ((3, 88, 0, self.content[0]), (4, 99, 2, b'unrelated show')):
            video = self.tv / f'{show}' / f'Season {season}' / 'extra.mkv'
            video.parent.mkdir(parents=True)
            video.write_bytes(data)
            self.files.append(dict(self.files[0], id=file_id, season=season, series_id=show,
                                   path=str(video.parent.parent), movieFile=dict(id=file_id, path=str(video), size=len(data)),
                                   episodes=[dict(id=100+file_id, number=1, season=season, title='Extra')]))
        self.api.series_files.side_effect = lambda show: deepcopy([r for r in self.files if r['series_id'] == show])
        self.api.library.side_effect = lambda **kwargs: dict(files=deepcopy(self.files), series_count=2,
            episode_count=6, excluded_no_file=1, no_file_episodes=[dict(series_id=88, season=2, number=7)])
        self.qbit.torrents.return_value = [dict(hash='a'*40, progress=1, state='stalledUP',
                                                save_path=str(self.torrents), name='Release')]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/announce')]
        items = []
        for i, data in enumerate(self.content + [b'unrelated show']):
            path = self.torrents / f'{i}.mkv'
            path.write_bytes(data)
            items.append(dict(name=path.name, size=len(data), progress=1, priority=1))
        self.qbit.files.return_value = items
        self.original = self.scan()
        self.api.reset_mock()
        self.qbit.reset_mock()

    def test_season_one_inventory_no_unrelated_io_and_one_hash_per_double_episode(self):
        with patch.object(scanner, '_inspect', wraps=scanner._inspect) as inspect_file, \
             patch.object(scanner, '_hash_file', wraps=scanner._hash_file) as digest:
            snapshot = self.scan(deep=True, series_scope=self.scope)
        self.api.series_files.assert_called_once_with(88)
        self.api.library.assert_not_called()
        self.qbit.torrents.assert_called_once()
        self.qbit.files.assert_called_once()
        self.assertEqual(self.original['movies'][2:], snapshot['movies'][2:])
        self.assertEqual({k:v for k,v in snapshot.items() if k != 'movies'},
                         {k:v for k,v in self.original.items() if k != 'movies'})
        for row in snapshot['movies'][:2]:
            self.assertTrue(row['sha_scanned_at'])
            self.assertEqual(row['statuses']['tracker.example']['status'], 'copy')
        paths = {Path(row['movieFile']['path']) for row in self.files[:2]} | {self.torrents/'0.mkv', self.torrents/'1.mkv'}
        self.assertEqual({Path(call.args[0]) for call in inspect_file.call_args_list}, paths)
        self.assertCountEqual([call.args[0].path for call in digest.call_args_list], paths)
        event = self.client.get('/api/history?kind=sha&library=sonarr').json['items'][0]
        self.assertEqual(event['movie_title'], 'Nordlicht · Staffel 2')
        self.assertEqual(event['details']['scope'], 'series')
        self.assertEqual(event['details']['movie_count'], 2)
        self.assertEqual(event['details']['episode_count'], 3)
        self.assertEqual(self.worker.state['series_scope'], self.scope)

    def test_whole_series_includes_specials_and_selection_can_target_only_season_zero(self):
        special = self.scan(deep=True, series_scope=dict(series_id=88, season=0))
        self.assertEqual([row['id'] for row in special['movies'] if 'sha_scanned_at' in row], [3])
        self.assertIn('Staffel 0', self.worker.state['movie_title'])
        result = self.scan(deep=True, series_scope=dict(series_id=88))
        self.assertEqual([row['id'] for row in result['movies'] if 'sha_scanned_at' in row], [1, 2, 3])
        self.assertEqual(self.worker.state['movie_title'], 'Nordlicht · Serie')
        self.assertEqual(self.original['movies'][3], result['movies'][3])

    def test_qbit_directly_using_a_file_from_another_season_is_not_read(self):
        special = Path(self.files[2]['movieFile']['path'])
        self.qbit.torrents.return_value[0]['save_path'] = str(special.parent)
        self.qbit.files.return_value = [dict(name=special.name, size=len(self.content[0]), progress=1, priority=1)]
        with patch.object(scanner, '_inspect', wraps=scanner._inspect) as inspect_file:
            result = self.scan(deep=True, series_scope=self.scope)
        self.assertNotIn(special, [Path(call.args[0]) for call in inspect_file.call_args_list])
        self.assertEqual(result['movies'][0]['statuses']['tracker.example']['status'], 'unknown')
        self.assertFalse(result['complete'])

    def test_qbit_directly_using_a_selected_file_still_confirms_shared(self):
        selected = Path(self.files[0]['movieFile']['path'])
        self.qbit.torrents.return_value[0]['save_path'] = str(selected.parent)
        self.qbit.files.return_value = [dict(name=selected.name, size=len(self.content[0]), progress=1, priority=1)]
        result = self.scan(deep=True, series_scope=self.scope)
        self.assertEqual(result['movies'][0]['statuses']['tracker.example']['status'], 'shared')

    def test_missing_local_file_is_unknown_but_other_files_are_checked(self):
        Path(self.files[0]['movieFile']['path']).unlink()
        result = self.scan(deep=True, series_scope=self.scope)
        self.assertEqual(result['movies'][0]['statuses']['tracker.example']['status'], 'unknown')
        self.assertEqual(result['movies'][1]['statuses']['tracker.example']['status'], 'copy')
        self.assertFalse(result['complete'])

    def test_invalid_empty_or_mixed_scope_never_runs_a_larger_scan(self):
        for invalid in [None, [], {}, dict(series_id=True), dict(series_id=0), dict(series_id='88'),
                        dict(self.scope, season=False), dict(self.scope, season=-1), dict(self.scope, episode=1)]:
            self.post('/api/scan', dict(self.body, series_scope=invalid), 400)
        for override in [dict(library='radarr'), dict(movie_id=1), dict(deep=False)]:
            self.post('/api/scan', dict(self.body, **override), 400)
        for missing in [dict(series_id=100), dict(self.scope, season=99)]:
            self.post('/api/scan', dict(self.body, series_scope=missing), 404)
        self.api.library.assert_not_called()
        self.api.series_files.assert_not_called()
        self.qbit.login.assert_not_called()
        self.assertEqual(self.store.snapshot('sonarr'), self.original)

    def test_stale_show_changed_scope_or_duplicate_file_ids_leave_snapshot_intact(self):
        for live in ([dict(self.files[0], tvdb_id=1000), self.files[1]], self.files[:1],
                     [self.files[0], self.files[0]], [self.files[0], dict(self.files[1], season=1)],
                     [self.files[0], self.files[1], dict(self.files[1], id=5)]):
            self.api.series_files.side_effect = None
            self.api.series_files.return_value = live
            self.post('/api/scan', self.body)
            self.assertEqual(self.worker.state['phase'], 'error')
            self.assertEqual(self.store.snapshot('sonarr'), self.original)
        self.qbit.login.assert_not_called()

    def test_wrong_partial_result_does_not_replace_series_or_full_snapshot(self):
        partial = dict(self.original, movies=self.original['movies'][:2], partial=True, series_scope=self.scope)
        for wrong in [dict(partial, series_scope=dict(series_id=88)), dict(partial, library='radarr'),
                      dict(partial, movies=self.original['movies']), dict(partial, movies=partial['movies'][:1]),
                      dict(partial, movies=[partial['movies'][0], dict(partial['movies'][1], path='changed')])]:
            self.worker.scanner = lambda *args, **kwargs: wrong
            self.post('/api/scan', self.body)
            self.assertEqual(self.worker.state['phase'], 'error')
            self.assertEqual(self.store.snapshot('sonarr'), self.original)

    def test_concurrent_scan_rejected_cancel_keeps_both_snapshots(self):
        entered = threading.Event()

        def wait_for_cancel(*args, **kwargs):
            entered.set()
            self.worker.cancel.wait(3)
            return deepcopy(self.files[:3])

        self.api.series_files.side_effect = wait_for_cancel
        start = self.client.post('/api/scan', json=self.body, headers=self.headers)
        self.assertEqual(start.status_code, 202)
        self.assertTrue(entered.wait(2))
        status = self.client.get('/api/state?library=sonarr').json['scan']
        self.assertEqual(status['series_scope'], self.scope)
        self.assertTrue(status['running'])
        self.assertIn('Nordlicht · Staffel 2', status['detail'])
        self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 409)
        self.post('/api/scan/cancel', {}, 200)
        self.assertEqual(self.worker.state['phase'], 'cancelled')
        self.assertEqual(self.store.snapshot('sonarr'), self.original)
        self.assertEqual(self.store.snapshot(), self.previous)
