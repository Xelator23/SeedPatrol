from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.qui_manager import binding
from linkcheck.store import Store


class QuiBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.folder = self.root / 'movies' / 'Film'
        self.folder.mkdir(parents=True)
        self.video = self.folder / 'renamed.mkv'
        self.video.write_bytes(b'local film')
        self.config = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
            'http://qbit.example', '', '', str(self.root), str(self.root / 'movies'),
            str(self.root / 'torrents'), str(self.root / 'config'),
            qui_url='http://qui.example', qui_api_key='qui-secret', qui_instance_id=3)
        self.store = Store(self.root / 'state.sqlite3')
        self.snapshot = dict(movies=[dict(id=1, title='Film', path=str(self.video))], complete=True)
        self.store.set_snapshot(self.snapshot)
        self.library = [dict(id=1, title='Film', path=str(self.folder), hasFile=True,
                             movieFile=dict(path=str(self.video)))]
        self.remote = MagicMock()
        self.remote.preflight.return_value = dict(directory_id=7, directory_path=str(self.folder.parent),
            scan_root=str(self.folder), instance_id=3, instance=dict(id=3, name='qBit'),
            settings=dict(category='cross-seed', tags=['Qui'], start_paused=True, allow_partial=False))
        self.remote.trigger.return_value = dict(accepted=True, skipped=False, run_id=42,
            directory_id=7, directory_path=str(self.folder.parent), scan_root=str(self.folder), scope_changed=False)
        self.run = dict(id=42, directory_id=7, scan_root=str(self.folder), triggered_by='webhook',
                        status='success', files_found=2, files_skipped=0, matches_found=1, torrents_added=1)
        self.remote.status.return_value = dict(runs=[self.run])
        self.remote.runs.return_value = [self.run]
        self.remote.run_results.return_value = [dict(torrent_name='Film.Release', indexer='Example', status='added')]
        self.remote.instances.return_value = [dict(id=3, name='qBit')]
        self.remote.directories.return_value = [dict(id=7, path=str(self.folder.parent), instance_id=3, enabled=True)]
        self.patches = [patch('linkcheck.qui_manager.QuiClient', return_value=self.remote),
                        patch('linkcheck.qui_manager.RadarrClient'),
                        patch('linkcheck.app.QuiClient', return_value=self.remote)]
        for item in self.patches:
            item.start()
        self.patches[1].target.RadarrClient.return_value.movies.side_effect = lambda: deepcopy(self.library)
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: self.snapshot)
        self.client = self.app.test_client()
        self.qui = self.app.extensions['linkcheck_qui']
        self.qui.POLL_SECONDS = 0.01
        self.scans = self.app.extensions['linkcheck_manager']
        self.headers = {'X-LinkCheck-Request': '1'}

    def tearDown(self):
        self.qui._stop.set()
        if self.qui.thread:
            self.qui.thread.join(3)
        for item in reversed(self.patches):
            item.stop()
        self.store.close()
        self.tmp.cleanup()

    def preview(self):
        response = self.client.get('/api/qui/preview/1')
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def start(self, preview=None):
        preview = preview or self.preview()
        response = self.client.post('/api/qui/scan', json=dict(movie_id=1, preview_id=preview['preview_id']), headers=self.headers)
        self.assertEqual(response.status_code, 202, response.json)
        self.qui.thread.join(3)
        return self.qui.public()['job']

    def test_preview_is_read_only_and_automatic_add_is_explicit(self):
        result = self.preview()
        self.assertEqual(result['path'], str(self.folder))
        self.assertEqual(result['settings']['category'], 'cross-seed')
        self.assertTrue(any('automatisch' in value for value in result['warnings']))
        self.remote.trigger.assert_not_called()
        self.assertIsNone(self.store.qui_job())
        self.assertEqual(self.store.snapshot(), self.snapshot)

    def test_confirmed_movie_scan_records_result_without_claiming_sha(self):
        job = self.start()
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(job['progress']['torrents_added'], 1)
        self.assertFalse(job['active'])
        self.assertEqual(self.remote.trigger.call_count, 1)
        self.assertEqual(self.remote.trigger.call_args.args, (str(self.folder),))
        self.assertEqual(self.remote.trigger.call_args.kwargs['expected']['directory_id'], 7)
        history = self.store.list_history()['items']
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['kind'], 'qui')
        self.assertNotIn('verified', history[0]['details'])
        self.assertEqual(self.store.snapshot(), self.snapshot)
        self.assertFalse(self.scans.state['running'])

    def test_repeated_confirmation_never_repeats_webhook(self):
        preview = self.preview()
        self.start(preview)
        response = self.client.post('/api/qui/scan', json=dict(movie_id=1, preview_id=preview['preview_id']), headers=self.headers)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.remote.trigger.call_count, 1)

    def test_changed_qui_settings_invalidate_confirmation_before_post(self):
        preview = self.preview()
        self.remote.preflight.return_value['settings']['category'] = 'changed'
        self.assertEqual(self.start(preview)['status'], 'failed')
        self.remote.trigger.assert_not_called()

    def test_changed_radarr_path_invalidates_confirmation(self):
        preview = self.preview()
        self.library[0]['movieFile']['path'] = str(self.folder / 'changed.mkv')
        self.assertEqual(self.start(preview)['status'], 'failed')
        self.remote.trigger.assert_not_called()

    def test_only_a_single_existing_movie_folder_can_be_submitted(self):
        for change in ('root', 'absent', 'other_movie'):
            with self.subTest(change=change):
                previous = deepcopy(self.library)
                if change == 'root':
                    self.library[0]['path'] = str(self.folder.parent)
                elif change == 'absent':
                    self.library[0]['hasFile'] = False
                else:
                    self.library.append(dict(id=2, path=str(self.folder), movieFile=dict(path=str(self.video))))
                self.assertEqual(self.client.get('/api/qui/preview/1').status_code, 409)
                self.library = previous
        self.remote.trigger.assert_not_called()

    def test_expired_preview_and_foreign_movie_cannot_start(self):
        preview = self.preview()
        self.qui._expires = 0
        for movie_id in (1, 2):
            response = self.client.post('/api/qui/scan', json=dict(movie_id=movie_id, preview_id=preview['preview_id']), headers=self.headers)
            self.assertEqual(response.status_code, 409)
        self.remote.trigger.assert_not_called()

    def test_transport_timeout_has_unknown_outcome_and_no_retry(self):
        error = ClientError('Verbindung fehlgeschlagen.')
        error.uncertain = True
        self.remote.trigger.side_effect = error
        job = self.start()
        self.assertEqual(job['status'], 'unknown')
        self.assertTrue(self.scans.state['running'])
        self.assertEqual(self.remote.trigger.call_count, 1)
        self.assertEqual(self.client.get('/api/qui/preview/1').status_code, 409)

    def test_merged_run_scope_is_never_attributed_to_movie(self):
        self.run['scan_root'] = str(self.folder.parent)
        job = self.start()
        self.assertEqual(job['status'], 'unknown')
        self.assertEqual(job['progress'], {})
        self.assertEqual(self.store.list_history()['total'], 0)
        self.remote.run_results.assert_not_called()

    def test_missing_run_is_unknown_not_no_match(self):
        self.remote.status.return_value = dict(runs=[])
        self.remote.runs.return_value = []
        self.assertEqual(self.start()['status'], 'unknown')

    def test_result_details_failure_keeps_confirmed_terminal_counts(self):
        self.remote.run_results.side_effect = ClientError('Unavailable')
        job = self.start()
        self.assertEqual(job['status'], 'completed')
        self.assertFalse(job['result']['details_available'])
        self.assertEqual(job['progress']['torrents_added'], 1)

    def test_restart_resumes_read_monitoring_without_resubmitting(self):
        self.run['scan_root'] = str(self.folder.parent)
        job = self.start()
        self.run['scan_root'] = str(self.folder)
        restored = create_app(self.config, self.store)
        manager = restored.extensions['linkcheck_qui']
        manager.thread.join(3)
        self.assertEqual(manager.public()['job']['id'], job['id'])
        self.assertEqual(manager.public()['job']['status'], 'completed')
        self.assertEqual(self.remote.trigger.call_count, 1)

    def test_restart_with_no_receipt_run_id_never_replays_post(self):
        error = ClientError('Timeout')
        error.uncertain = True
        self.remote.trigger.side_effect = error
        self.start()
        restored = create_app(self.config, self.store)
        manager = restored.extensions['linkcheck_qui']
        self.assertEqual(manager.public()['job']['status'], 'unknown')
        self.assertIsNone(manager.thread)
        self.assertEqual(self.remote.trigger.call_count, 1)

    def test_dismiss_stops_monitoring_not_qui_and_history_clear_keeps_receipt(self):
        self.remote.status.return_value = dict(runs=[])
        self.remote.runs.return_value = []
        job = self.start()
        response = self.client.post('/api/qui/dismiss', json={'job_id': job['id']}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['job']['status'], 'detached')
        self.assertFalse(self.scans.state['running'])
        self.assertEqual(self.remote.trigger.call_count, 1)
        self.store.clear_history()
        self.assertEqual(self.store.qui_job()['id'], job['id'])

    def test_foreign_token_unknown_fields_and_csrf_are_rejected(self):
        payload = dict(movie_id=1, preview_id='bad')
        self.assertEqual(self.client.post('/api/qui/scan', json=payload).status_code, 403)
        for payload in ({'movie_id': True, 'preview_id': 'x'}, {'movie_id': 1, 'preview_id': 'x', 'path': '/data'},
                        {'movie_id': 1, 'preview_id': []}):
            self.assertEqual(self.client.post('/api/qui/scan', json=payload, headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post('/api/qui/dismiss', json={'job_id': 'unknown'}, headers=self.headers).status_code, 409)

    def test_draft_connection_test_does_not_save_or_echo_secret(self):
        response = self.client.post('/api/qui/test', json=dict(qui_url='http://draft.example', qui_api_key='draft-secret'), headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['instances'], [dict(id=3, name='qBit')])
        self.assertNotIn('draft-secret', response.get_data(as_text=True))
        self.assertEqual(self.store.settings(), {})

    def test_qui_settings_save_preserves_movie_evidence_and_clears_preview(self):
        self.preview()
        response = self.client.put('/api/settings', json={'qui_url': 'http://new.example'}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertFalse(response.json['requires_rescan'])
        self.assertEqual(self.store.snapshot(), self.snapshot)
        self.assertIsNone(self.qui._preview)

    def test_state_does_not_expose_receipt_tokens_or_credentials(self):
        self.start()
        response = self.client.get('/api/state')
        public = response.get_data(as_text=True)
        for secret in ('_binding', '_preview_id', 'qui-secret', 'radarr-secret'):
            self.assertNotIn(secret, public)

    def test_receipt_must_persist_before_remote_action(self):
        preview = self.preview()
        with patch.object(self.store, 'set_qui_job', side_effect=OSError('full')):
            response = self.client.post('/api/qui/scan', json=dict(movie_id=1, preview_id=preview['preview_id']), headers=self.headers)
        self.assertEqual(response.status_code, 502)
        self.remote.trigger.assert_not_called()
        self.assertIsNone(self.qui.public()['job'])
        self.assertFalse(self.scans.state['running'])

    def test_dismiss_during_preflight_prevents_late_submission_and_reuse(self):
        preview = self.preview()
        entered, release = threading.Event(), threading.Event()
        original = deepcopy(self.remote.preflight.return_value)
        def delayed(*args):
            entered.set()
            release.wait(3)
            return deepcopy(original)
        self.remote.preflight.side_effect = delayed
        try:
            response = self.client.post('/api/qui/scan', json=dict(movie_id=1, preview_id=preview['preview_id']), headers=self.headers)
            self.assertEqual(response.status_code, 202)
            self.assertTrue(entered.wait(2))
            job = self.qui.public()['job']
            self.qui.dismiss(job['id'])
            with self.assertRaises(ClientError):
                self.qui.start(1, 'another-token')
            response = self.client.put('/api/settings', json={'qui_url': 'http://other.example'}, headers=self.headers)
            self.assertEqual(response.status_code, 409)
        finally:
            release.set()
            self.qui.thread.join(3)
        self.remote.trigger.assert_not_called()
        self.assertEqual(self.qui.public()['job']['status'], 'detached')

    def test_terminal_result_fetch_keeps_shared_slot_reserved(self):
        preview = self.preview()
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.set()
            release.wait(3)
            return []
        self.remote.run_results.side_effect = delayed
        try:
            response = self.client.post('/api/qui/scan', json=dict(movie_id=1, preview_id=preview['preview_id']), headers=self.headers)
            self.assertEqual(response.status_code, 202)
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.scans.state['running'])
            self.assertFalse(self.scans.start())
            self.assertEqual(self.client.get('/api/state').status_code, 200)
        finally:
            release.set()
            self.qui.thread.join(3)
        self.assertEqual(self.qui.public()['job']['status'], 'completed')

    def test_dismiss_cannot_rewrite_completed_result(self):
        job = self.start()
        before = self.store.list_history()
        self.qui.dismiss(job['id'])
        self.assertEqual(self.qui.public()['job']['status'], 'completed')
        self.assertEqual(self.store.list_history(), before)

    def test_large_result_is_truncated_without_losing_terminal_counts(self):
        self.remote.run_results.return_value = [dict(torrent_name=f'Release {i}', tags=['x' * 128] * 100)
                                                for i in range(100)]
        self.run['torrents_added'] = 100
        job = self.start()
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(job['progress']['torrents_added'], 100)
        self.assertTrue(job['result']['details_truncated'])
        self.assertLess(len(job['result']['injections']), 100)
        self.assertEqual(self.client.get('/api/history?kind=qui').status_code, 200)

    def test_history_keeps_each_result_after_next_qui_job_and_restart(self):
        self.remote.run_results.return_value = [dict(torrent_name='First.Release', indexer_name='First Tracker',
            tracker_domain='first.example', status='added', category='Movies', tags=['first'], link_mode='hardlink')]
        self.start()
        first_id = self.store.list_history()['items'][0]['id']
        self.remote.run_results.return_value = [dict(torrent_name='Second.Release', indexer_name='Second Tracker',
            tracker_domain='second.example', status='failed', category='Movies', tags=['second'], link_mode='regular')]
        self.start()
        second_id = self.store.list_history()['items'][0]['id']
        restored = create_app(self.config, self.store).test_client()
        for event_id, release in ((first_id, 'First.Release'), (second_id, 'Second.Release')):
            response = restored.get(f'/api/history/{event_id}')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json['details']['qui_result']['injections'][0]['torrent_name'], release)
        self.assertEqual(self.remote.trigger.call_count, 2)
        self.assertEqual(self.remote.run_results.call_count, 2)
        listing = restored.get('/api/history').json['items']
        self.assertTrue(all(item['details']['has_qui_result'] for item in listing))
        self.assertTrue(all('qui_result' not in item['details'] for item in listing))

    def test_history_result_reads_do_not_contact_qui_or_start_work(self):
        self.start()
        event_id = self.store.list_history()['items'][0]['id']
        before = list(self.remote.mock_calls)
        for _ in range(2):
            response = self.client.get(f'/api/history/{event_id}')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.remote.mock_calls, before)
        self.assertFalse(self.scans.state['running'])

    def test_deleting_history_removes_details_but_not_current_receipt(self):
        job = self.start()
        event_id = self.store.list_history()['items'][0]['id']
        response = self.client.delete(f'/api/history/{event_id}', json={}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(f'/api/history/{event_id}').status_code, 404)
        self.assertEqual(self.qui.public()['job']['id'], job['id'])
        for invalid in (0, 9223372036854775808):
            self.assertEqual(self.client.get(f'/api/history/{invalid}').status_code, 400)

    def test_older_history_does_not_borrow_details_from_newest_receipt(self):
        self.start()
        event_id = self.store.append_history(dict(kind='qui', status='success', movie_id=1,
            movie_title='Old film', details=dict(run_id=42, directory_id=7, instance_id=3)))
        response = self.client.get(f'/api/history/{event_id}')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('qui_result', response.json['details'])

    def test_missing_counts_never_become_zero_in_result_message(self):
        for key in ('files_found', 'files_skipped', 'matches_found', 'torrents_added'):
            self.run.pop(key)
        job = self.start()
        self.assertEqual(job['status'], 'completed')
        self.assertNotIn('0 Torrent', job['message'])
        self.assertIn('nicht gemeldet', job['message'])


if __name__ == '__main__':
    unittest.main()
