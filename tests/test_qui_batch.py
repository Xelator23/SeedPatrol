from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.qui import QuiClient
from linkcheck.qui_manager import QuiManager
from linkcheck.store import Store


class Remote:
    def __init__(self, config):
        self.config = config
        self.reads = {}
        self.calls = []
        self.current = None
        self.run_status = 'success'
        self.category = 'movies'
        self.failure = None
        self.on_close = None
        self.on_trigger = None
        self.closed = 0

    def _count(self, name):
        self.reads[name] = self.reads.get(name, 0) + 1

    def _text(self, value, maximum=240):
        return QuiClient._text(self, value, maximum)

    def _instances(self):
        self._count('instances')
        return [{'id': 3, 'name': 'Target', 'isActive': True, 'capabilities': {'read': True}}]

    def settings(self):
        self._count('settings')
        return {'enabled': False, 'category': self.category, 'tags': [], 'start_paused': True}

    def directories(self):
        self._count('directories')
        return [{'id': 7, 'path': self.config.movie_root, 'instance_id': 3, 'enabled': True,
                 'category': '', 'tags': []}]

    def status(self, directory_id):
        self._count('status')
        if self.current is None:
            return {'runs': []}
        return {'runs': [dict(id=self.current[0], directory_id=7, scan_root=self.current[1],
            status=self.run_status, triggered_by='webhook', files_found=1, files_skipped=0,
            matches_found=1, torrents_added=1)]}

    def runs(self, directory_id):
        return self.status(directory_id)['runs']

    def preflight(self, folder):
        return QuiClient.preflight(self, folder)

    def trigger(self, folder, *, expected=None):
        proof = self.preflight(folder)
        if expected is not None and any(expected.get(key) != value for key, value in proof.items()):
            raise ClientError('Changed proof')
        self.calls.append(folder)
        if self.on_trigger:
            self.on_trigger()
        if self.failure:
            raise self.failure
        self.current = (40 + len(self.calls), folder)
        return dict(accepted=True, skipped=False, run_id=self.current[0], directory_id=7,
                    scan_root=folder, scope_changed=False)

    def run_results(self, directory_id, run_id):
        return [{'torrent_name': 'Release.' + str(run_id), 'indexer_name': 'Tracker', 'status': 'added'}]

    def close(self):
        self.closed += 1
        if self.on_close:
            self.on_close()


class QuiBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
            'http://qbit.example', '', '', str(self.root), str(self.root / 'movies'),
            str(self.root / 'torrents'), str(self.root / 'config'),
            qui_url='http://qui.example', qui_api_key='qui-secret', qui_instance_id=3)
        self.store = Store(self.root / 'state.sqlite3')
        self.library, movies = [], []
        for identity in (1, 2, 3):
            folder = self.root / 'movies' / f'Film {identity}'
            folder.mkdir(parents=True)
            video = folder / 'video.mkv'
            video.write_bytes(b'present film')
            self.library.append(dict(id=identity, title=f'Film {identity}', path=str(folder), hasFile=True,
                                     movieFile={'path': str(video)}))
            movies.append(dict(id=identity, title=f'Film {identity}', path=str(video)))
        # A complete-library scan may be incomplete only in tracker evidence.
        self.snapshot = dict(movies=movies, complete=False, warnings=['Tracker unknown'])
        self.store.set_snapshot(self.snapshot)
        self.scans = SimpleNamespace(lock=threading.RLock(), state={'running': False, 'kind': 'scan'})
        self.remote = Remote(self.config)
        self.radarr = MagicMock()
        self.radarr.movies.side_effect = lambda: deepcopy(self.library)
        self.patches = [patch('linkcheck.qui_manager.RadarrClient', return_value=self.radarr),
                        patch('linkcheck.qui_manager.QuiClient', return_value=self.remote)]
        for item in self.patches:
            item.start()
        self.manager = QuiManager(self.config, self.store, self.scans)
        self.manager.POLL_SECONDS = 0.01
        self.managers = [self.manager]

    def tearDown(self):
        self.remote.on_close = None
        for manager in self.managers:
            manager._stop.set()
            if manager.thread:
                manager.thread.join(3)
        for item in reversed(self.patches):
            item.stop()
        self.store.close()
        self.tmp.cleanup()

    def wait(self, predicate, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.005)
        self.fail('Condition was not reached')

    def preview(self):
        return self.manager.preview_batch(movie_ids=[row['id'] for row in self.store.snapshot()['movies']])

    def start(self, preview=None):
        preview = preview or self.preview()
        self.manager.start_batch(preview['preview_id'])
        return preview

    def finish(self, manager=None):
        manager = manager or self.manager
        manager.thread.join(3)
        self.assertFalse(manager.thread.is_alive())
        return manager.public()['batch']

    def restore(self):
        manager = QuiManager(self.config, self.store, self.scans)
        manager.POLL_SECONDS = 0.01
        self.managers.append(manager)
        manager.resume()
        return manager

    def test_preview_reads_library_and_qui_configuration_once_and_excludes_missing_files(self):
        Path(self.snapshot['movies'][2]['path']).unlink()
        self.store.register_trackers(['only-one.example'])
        self.store.set_preferences([], 'all')
        before = self.store.snapshot()
        preview = self.preview()
        self.assertEqual((preview['total'], preview['eligible'], preview['excluded']), (3, 2, 1))
        self.assertEqual([row['movie_id'] for row in preview['entries']], [1, 2, 3])
        self.assertEqual(preview['entries'][2]['status'], 'excluded')
        self.assertEqual(self.radarr.movies.call_count, 1)
        self.assertEqual(self.remote.reads, {'instances': 1, 'settings': 1, 'directories': 1, 'status': 1})
        self.assertEqual(self.remote.calls, [])
        self.assertIsNone(self.store.qui_batch())
        self.assertEqual(self.store.snapshot(), before)
        self.assertTrue(preview['ready'])

    def test_explicit_selection_preserves_order_and_excludes_changed_file_without_expanding(self):
        Path(self.snapshot['movies'][0]['path']).unlink()
        selected = [3, 1]
        with patch.object(self.manager, '_movie', wraps=self.manager._movie) as movie:
            preview = self.manager.preview_batch(movie_ids=selected)
        self.assertEqual([call.args[0] for call in movie.call_args_list], [3, 1])
        self.assertEqual([row['movie_id'] for row in preview['entries']], [3, 1])
        self.assertEqual((preview['scope'], preview['total'], preview['eligible'], preview['excluded']), ('selection', 2, 1, 1))
        self.assertEqual(preview['entries'][1]['status'], 'excluded')
        selected.append(2)  # The reviewed selection is already fixed.
        self.start(preview)
        batch = self.finish()
        self.assertEqual((batch['scope'], batch['total'], batch['processed'], batch['excluded']), ('selection', 2, 1, 1))
        self.assertEqual(self.remote.calls, [self.library[2]['path']])
        self.assertEqual([row['movie_id'] for row in self.store.qui_batch()['entries']], [3, 1])
        self.assertEqual(self.store.qui_batch()['scope'], 'selection')

    def test_invalid_or_missing_selection_is_rejected_before_remote_clients(self):
        invalid = [None, [], '1', (1,), [True], [False], [0], [-1], [1.0], ['1'], [[1]],
                   [1, 1], [4], [1000000000000], list(range(1, 20002))]
        with patch('linkcheck.qui_manager.RadarrClient') as radarr, patch('linkcheck.qui_manager.QuiClient') as qui:
            with self.assertRaises(ClientError):
                self.manager.preview_batch()
            for selection in invalid:
                with self.subTest(selection=str(selection)[:100]), self.assertRaises(ClientError):
                    self.manager.preview_batch(movie_ids=selection)
            duplicate = deepcopy(self.snapshot)
            duplicate['movies'].append(deepcopy(duplicate['movies'][0]))
            self.store.set_snapshot(duplicate)
            with self.assertRaises(ClientError):
                self.manager.preview_batch(movie_ids=[1])
            radarr.assert_not_called()
            qui.assert_not_called()
        self.assertIsNone(self.manager._batch_preview)
        self.assertIsNone(self.store.qui_batch())

    def test_restart_and_resume_keep_original_selection_despite_new_filters_and_snapshot_order(self):
        self.remote.run_status = 'searching'
        self.start(self.manager.preview_batch(movie_ids=[3, 1]))
        self.wait(lambda: self.manager.public()['job'] and self.manager.public()['job']['status'] == 'searching')
        self.manager._stop.set()
        self.finish()
        self.remote.run_status = 'success'
        restored = self.restore()
        batch = self.finish(restored)
        self.assertEqual((batch['scope'], batch['total'], batch['processed'], batch['pending']), ('selection', 2, 1, 1))
        self.store.set_snapshot(dict(self.snapshot, movies=list(reversed(self.snapshot['movies']))))
        self.store.register_trackers(['changed.example'])
        self.store.set_preferences(['changed.example'], 'all')
        with patch('linkcheck.qui_manager.RadarrClient') as radarr, patch('linkcheck.qui_manager.QuiClient') as qui:
            with self.assertRaises(ClientError):
                restored.preview_batch(batch['id'], movie_ids=[2])
            radarr.assert_not_called()
            qui.assert_not_called()
        preview = restored.preview_batch(batch['id'])
        self.assertEqual(preview['scope'], 'selection')
        self.assertEqual([row['movie_id'] for row in preview['entries']], [1])
        restored.continue_batch(batch['id'], preview['preview_id'])
        self.assertEqual(self.finish(restored)['status'], 'completed')
        self.assertEqual(self.remote.calls, [self.library[2]['path'], self.library[0]['path']])
        self.assertEqual([row['movie_id'] for row in self.store.qui_batch()['entries']], [3, 1])

    def test_legacy_library_queue_is_not_relabeled_as_current_selection_on_restart_or_resume(self):
        with patch.object(self.manager, '_launch'):
            self.start()
        self.manager._batch_worker_active = False
        self.manager._batch.pop('scope')
        self.manager._batch.update(status='paused', _auto_continue=False)
        self.manager._save_batch()
        self.scans.state = {'running': False, 'kind': 'scan'}
        restored = self.restore()
        batch = restored.public()['batch']
        self.assertEqual(batch['scope'], 'library')
        preview = restored.preview_batch(batch['id'])
        self.assertEqual(preview['scope'], 'library')
        self.assertIn('ältere Warteschlange', preview['warnings'][0])
        self.assertIn('nicht auf den aktuellen Filter', preview['warnings'][0])
        self.assertEqual([row['movie_id'] for row in preview['entries']], [1, 2, 3])
        restored.continue_batch(batch['id'], preview['preview_id'])
        self.assertEqual(self.finish(restored)['scope'], 'library')
        self.assertEqual(self.remote.calls, [row['path'] for row in self.library])

    def test_partial_or_cancelled_snapshots_are_not_a_library_queue(self):
        for key in ('partial', 'cancelled'):
            self.store.set_snapshot(dict(self.snapshot, **{key: True}))
            with self.subTest(key=key), self.assertRaises(ClientError):
                self.preview()
        self.assertEqual(self.remote.calls, [])

    def test_serial_completion_preserves_individual_results_and_retry_does_not_repeat(self):
        preview = self.start()
        batch = self.finish()
        self.assertEqual((batch['status'], batch['processed'], batch['pending']), ('completed', 3, 0))
        self.assertEqual(self.remote.calls, [row['path'] for row in self.library])
        self.assertNotIn(self.config.movie_root, self.remote.calls)
        self.assertFalse(self.scans.state['running'])
        history = self.store.list_history(kind='qui')['items']
        self.assertEqual(len(history), 3)
        self.assertEqual({row['movie_id'] for row in history}, {1, 2, 3})
        self.assertTrue(all(self.store.get_history(row['id'])['details']['qui_result']['injections'] for row in history))
        self.manager.start_batch(preview['preview_id'])
        self.assertEqual(len(self.remote.calls), 3)
        self.assertEqual(self.store.snapshot(), self.snapshot)
        self.assertNotIn('entries', batch)
        self.assertNotIn('proof_digest', str(self.manager.public()))

    def test_stop_keeps_current_monitor_and_rest_requires_fresh_confirmation(self):
        self.remote.run_status = 'searching'
        self.start()
        self.wait(lambda: self.manager.public()['job'] and self.manager.public()['job']['status'] == 'searching')
        batch_id = self.manager.public()['batch']['id']
        self.manager.stop_batch(batch_id)
        self.assertEqual(self.manager.public()['batch']['status'], 'stopping')
        self.assertTrue(self.scans.state['running'])
        self.remote.run_status = 'success'
        batch = self.finish()
        self.assertEqual((batch['status'], batch['processed'], batch['pending']), ('paused', 1, 2))
        self.assertEqual(len(self.remote.calls), 1)
        with self.assertRaises(ClientError):
            self.manager.continue_batch(batch_id, 'stale')
        preview = self.manager.preview_batch(batch_id)
        self.assertEqual([row['movie_id'] for row in preview['entries']], [2, 3])
        self.manager.continue_batch(batch_id, preview['preview_id'])
        self.assertEqual(self.finish()['status'], 'completed')
        self.assertEqual(len(self.remote.calls), 3)

    def test_uncertain_post_blocks_all_later_movies_and_restart_never_replays(self):
        error = ClientError('Unknown transport outcome')
        error.uncertain = True
        self.remote.failure = error
        self.start()
        batch = self.finish()
        self.assertEqual(batch['status'], 'blocked')
        self.assertEqual(len(self.remote.calls), 1)
        self.assertTrue(self.scans.state['running'])
        restored = self.restore()
        self.assertIsNone(restored.thread)
        self.assertEqual(restored.public()['job']['status'], 'unknown')
        with self.assertRaises(ClientError):
            restored.preview_batch(batch['id'])
        self.assertEqual(len(self.remote.calls), 1)

    def test_restart_only_monitors_known_current_run_then_pauses_rest(self):
        self.remote.run_status = 'searching'
        self.start()
        self.wait(lambda: self.manager.public()['job'] and self.manager.public()['job']['status'] == 'searching')
        self.manager._stop.set()
        self.finish()
        # The durable receipt still has the exact active run; startup never POSTs it.
        self.remote.run_status = 'success'
        restored = self.restore()
        batch = self.finish(restored)
        self.assertEqual((batch['status'], batch['processed'], batch['pending']), ('paused', 1, 2))
        self.assertEqual(len(self.remote.calls), 1)
        self.assertEqual(self.store.list_history(kind='qui')['total'], 1)

    def test_changed_settings_pause_before_next_post_then_new_preview_allows_them(self):
        self.remote.run_status = 'searching'
        self.start()
        self.wait(lambda: self.manager.public()['job'] and self.manager.public()['job']['status'] == 'searching')
        self.remote.category = 'changed'
        self.remote.run_status = 'success'
        batch = self.finish()
        self.assertEqual((batch['status'], batch['pending']), ('paused', 2))
        self.assertEqual(len(self.remote.calls), 1)
        preview = self.manager.preview_batch(batch['id'])
        self.assertEqual(preview['settings_groups'][0]['settings']['category'], 'changed')
        self.manager.continue_batch(batch['id'], preview['preview_id'])
        self.assertEqual(self.finish()['status'], 'completed')

    def test_initial_batch_and_job_persistence_failures_never_send_webhook(self):
        preview = self.preview()
        with patch.object(self.store, 'set_qui_batch', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                self.manager.start_batch(preview['preview_id'])
        self.assertEqual(self.remote.calls, [])
        self.assertFalse(self.scans.state['running'])
        with patch.object(self.store, 'set_qui_job', side_effect=OSError('full')):
            self.manager.start_batch(preview['preview_id'])
            self.assertEqual(self.finish()['status'], 'blocked')
        self.assertEqual(self.remote.calls, [])
        self.assertIsNone(self.store.qui_job())

    def test_crash_after_job_receipt_before_queue_claim_cannot_replay_pending_movie(self):
        preview = self.preview()
        original = self.store.set_qui_batch
        def fail_claim(batch):
            if any(row['status'] == 'active' for row in batch['entries']):
                raise OSError('claim failed')
            return original(batch)
        with patch.object(self.store, 'set_qui_batch', side_effect=fail_claim):
            self.manager.start_batch(preview['preview_id'])
            self.finish()
        self.assertEqual(self.remote.calls, [])
        self.assertIsNone(self.store.qui_job()['run_id'])
        restored = self.restore()
        self.assertIsNone(restored.thread)
        self.assertEqual(restored.public()['batch']['current']['movie_id'], 1)
        self.assertEqual(restored.public()['job']['status'], 'unknown')
        self.assertEqual(self.remote.calls, [])

    def test_stop_during_preflight_reserves_slot_until_worker_finishes_and_sends_nothing(self):
        preview = self.preview()
        entered, release = threading.Event(), threading.Event()
        original = self.manager._check
        def delayed(movie_id):
            entered.set()
            release.wait(3)
            return original(movie_id)
        try:
            with patch.object(self.manager, '_check', side_effect=delayed):
                self.manager.start_batch(preview['preview_id'])
                self.assertTrue(entered.wait(2))
                self.manager.stop_batch(self.manager.public()['batch']['id'])
                self.assertTrue(self.scans.state['running'])
                release.set()
                self.assertEqual(self.finish()['status'], 'paused')
        finally:
            release.set()
        self.assertFalse(self.scans.state['running'])
        self.assertEqual(self.remote.calls, [])

    def test_terminal_client_cleanup_retains_shared_slot_until_outer_finally(self):
        self.store.set_snapshot(dict(self.snapshot, movies=self.snapshot['movies'][:1]))
        preview = self.preview()
        entered, release = threading.Event(), threading.Event()
        def close_hook():
            if self.manager._job and self.manager._job['status'] == 'completed':
                entered.set()
                release.wait(3)
        self.remote.on_close = close_hook
        try:
            self.manager.start_batch(preview['preview_id'])
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.scans.state['running'])
            release.set()
            self.assertEqual(self.finish()['status'], 'completed')
            self.assertFalse(self.scans.state['running'])
        finally:
            release.set()

    def test_stopping_old_paused_batch_does_not_replace_other_scan_or_preview_state(self):
        preview = self.preview()
        with patch.object(self.manager, '_launch'):
            self.manager.start_batch(preview['preview_id'])
        self.manager._batch_worker_active = False
        self.manager._batch.update(status='paused', _auto_continue=False)
        for kind in ('scan', 'qui_preview'):
            state = {'running': True, 'kind': kind, 'phase': kind, 'detail': 'Foreign work'}
            self.scans.state = deepcopy(state)
            self.manager.stop_batch(self.manager.public()['batch']['id'])
            self.assertEqual(self.scans.state, state)

    def test_all_remaining_files_excluded_can_finish_queue_without_new_posts(self):
        self.remote.run_status = 'searching'
        self.start()
        self.wait(lambda: self.manager.public()['job'] and self.manager.public()['job']['status'] == 'searching')
        batch_id = self.manager.public()['batch']['id']
        self.manager.stop_batch(batch_id)
        self.remote.run_status = 'success'
        self.finish()
        for row in self.snapshot['movies'][1:]:
            Path(row['path']).unlink()
        preview = self.manager.preview_batch(batch_id)
        self.assertEqual((preview['eligible'], preview['excluded'], preview['ready']), (0, 2, True))
        self.manager.continue_batch(batch_id, preview['preview_id'])
        batch = self.finish()
        self.assertEqual((batch['status'], batch['processed'], batch['excluded']), ('completed', 1, 2))
        self.assertEqual(len(self.remote.calls), 1)

    def test_orphan_active_queue_entry_blocks_new_preview_and_start(self):
        preview = self.preview()
        with patch.object(self.manager, '_launch'):
            self.manager.start_batch(preview['preview_id'])
        self.manager._batch_worker_active = False
        self.manager._batch['entries'][0]['status'] = 'active'
        self.manager._batch['status'] = 'blocked'
        self.manager._save_batch()
        self.scans.state = {'running': False, 'kind': 'scan'}
        with self.assertRaises(ClientError):
            self.preview()
        self.manager.stop_batch(self.manager.public()['batch']['id'])
        self.assertEqual(self.manager.public()['batch']['status'], 'blocked')
        with self.assertRaises(ClientError):
            self.manager.start_batch('new-token')
        self.assertEqual(self.remote.calls, [])

    def test_history_failure_preserves_completed_receipt_and_blocks_next_until_archive_retry(self):
        with patch.object(self.store, 'append_history', side_effect=OSError('full')):
            with self.assertLogs('linkcheck.history', level='WARNING'):
                self.start()
                batch = self.finish()
            self.assertEqual((batch['status'], batch['processed'], batch['pending']), ('paused', 1, 2))
            self.assertTrue(batch['history_pending'])
            self.assertEqual(self.manager.public()['job']['status'], 'completed')
            self.assertFalse(self.store.qui_job()['_history_recorded'])
            self.assertTrue(self.store.qui_job()['result']['injections'])
            self.assertEqual(len(self.remote.calls), 1)
            preview = self.manager.preview_batch(batch['id'])
            with self.assertLogs('linkcheck.history', level='WARNING'), self.assertRaises(ClientError):
                self.manager.continue_batch(batch['id'], preview['preview_id'])
            single = self.manager.preview(2)
            with self.assertLogs('linkcheck.history', level='WARNING'), self.assertRaises(ClientError):
                self.manager.start(2, single['preview_id'])
            self.assertEqual(len(self.remote.calls), 1)
        self.manager.continue_batch(batch['id'], preview['preview_id'])
        self.assertEqual(self.finish()['status'], 'completed')
        self.assertEqual(len(self.remote.calls), 3)
        history = self.store.list_history(kind='qui')['items']
        self.assertEqual(len(history), 3)
        self.assertEqual(sorted(row['movie_id'] for row in history), [1, 2, 3])

    def test_final_result_archive_failure_can_be_retried_without_another_film(self):
        self.store.set_snapshot(dict(self.snapshot, movies=self.snapshot['movies'][:1]))
        with patch.object(self.store, 'append_history', side_effect=OSError('full')):
            with self.assertLogs('linkcheck.history', level='WARNING'):
                self.start()
                batch = self.finish()
        self.assertEqual((batch['status'], batch['pending'], batch['history_pending']), ('paused', 0, True))
        self.assertTrue(batch['requires_confirmation'])
        preview = self.manager.preview_batch(batch['id'])
        self.assertEqual((preview['total'], preview['eligible'], preview['ready']), (0, 0, True))
        self.manager.continue_batch(batch['id'], preview['preview_id'])
        self.assertEqual(self.finish()['status'], 'completed')
        self.assertEqual(len(self.remote.calls), 1)
        self.assertEqual(self.store.list_history(kind='qui')['total'], 1)


if __name__ == '__main__':
    unittest.main()
