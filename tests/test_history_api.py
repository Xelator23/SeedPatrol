import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.store import Store


class HistoryApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'private-key',
                             'http://qbit.example', '', 'private-password', str(root), str(root),
                             str(root), str(root))
        self.store = Store(root / 'state.sqlite3')
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {
            'movies': [{'id': 42}], 'complete': True, 'library_count': 3,
            'excluded_no_file': 2, 'warnings': [], 'scanned_at': 'now'})
        self.client = self.app.test_client()
        self.headers = {'X-LinkCheck-Request': '1'}
        self.manager = self.app.extensions['linkcheck_manager']

    def tearDown(self):
        self.manager.stop()
        if self.manager.thread:
            self.manager.thread.join(3)
        self.store.close()
        self.tmp.cleanup()

    def run_scan(self, body=None):
        response = self.client.post('/api/scan', json=body or {}, headers=self.headers)
        self.assertEqual(response.status_code, 202)
        self.manager.thread.join(2)
        self.assertFalse(self.manager.status()['running'])

    def test_completed_scan_is_recorded_once_with_safe_useful_counts(self):
        self.run_scan()
        result = self.client.get('/api/history').json
        self.assertEqual(result['total'], 1)
        event = result['items'][0]
        self.assertEqual((event['kind'], event['status']), ('scan', 'success'))
        self.assertEqual(event['details']['movie_count'], 1)
        self.assertEqual(event['details']['library_count'], 3)
        self.assertEqual(event['details']['excluded_no_file'], 2)
        self.assertEqual(event['details']['scope'], 'library')
        self.assertTrue(event['created_at'])
        self.client.get('/api/state')
        self.client.get('/api/history')
        self.assertEqual(self.store.list_history()['total'], 1)

    def test_single_sha_logs_movie_context_without_saved_file_details(self):
        self.store.set_snapshot({'movies': [{'id': 42, 'title': 'Film private-key'}], 'complete': True})
        self.manager.scanner = lambda *a, **k: {'partial': True, 'movie_id': 42,
            'movies': [{'id': 42, 'path': '/secret/file.mkv'}], 'scanned_at': 'now', 'complete': True}
        self.run_scan({'deep': True, 'movie_id': 42})
        response = self.client.get('/api/history?kind=sha')
        event = response.json['items'][0]
        self.assertEqual(event['kind'], 'sha')
        self.assertEqual(event['movie_id'], 42)
        self.assertEqual(event['details']['scope'], 'movie')
        self.assertNotIn('private-key', response.get_data(as_text=True))
        self.assertNotIn('/secret/file.mkv', response.get_data(as_text=True))

    def test_failure_logs_safe_status_without_upstream_exception(self):
        def fail(*args, **kwargs):
            raise ClientError('https://tracker.example/announce?passkey=private-password')
        self.manager.scanner = fail
        self.run_scan({'deep': True})
        response = self.client.get('/api/history')
        self.assertEqual(response.json['items'][0]['status'], 'error')
        self.assertNotIn('private-password', response.get_data(as_text=True))
        self.assertNotIn('announce', response.get_data(as_text=True))

    def test_cancel_logs_once_and_keeps_previous_evidence(self):
        entered = threading.Event()
        def scan(config, store, progress, cancel, **kwargs):
            entered.set()
            cancel.wait(2)
            return {'movies': [], 'cancelled': True}
        self.manager.scanner = scan
        previous = {'movies': [{'id': 5}], 'complete': True}
        self.store.set_snapshot(previous)
        self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 202)
        self.assertTrue(entered.wait(1))
        self.client.post('/api/scan/cancel', json={}, headers=self.headers)
        self.manager.thread.join(2)
        self.assertEqual(self.store.snapshot(), previous)
        self.assertEqual(self.store.list_history()['items'][0]['status'], 'cancelled')
        self.assertEqual(self.store.list_history()['total'], 1)

    def test_history_storage_failure_does_not_change_success(self):
        with patch.object(self.store, 'append_history', side_effect=OSError('private-password')):
            self.run_scan()
        self.assertEqual(self.manager.status()['phase'], 'complete')
        self.assertEqual(self.store.snapshot()['movies'], [{'id': 42}])

    def test_filter_pagination_and_delete_touch_only_history(self):
        self.run_scan()
        self.run_scan({'deep': True})
        self.run_scan()
        snapshot = self.store.snapshot()
        response = self.client.get('/api/history?kind=scan&limit=1&offset=1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['total'], 2)
        self.assertEqual(len(response.json['items']), 1)
        self.assertEqual(response.json['items'][0]['kind'], 'scan')
        event_id = response.json['items'][0]['id']
        self.assertEqual(self.client.delete(f'/api/history/{event_id}', json={}, headers=self.headers).json, {'deleted': True})
        self.assertEqual(self.client.delete(f'/api/history/{event_id}', json={}, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.delete('/api/history', json={}, headers=self.headers).json, {'deleted_count': 2})
        self.assertEqual(self.store.list_history()['total'], 0)
        self.assertEqual(self.store.snapshot(), snapshot)

    def test_history_mutations_require_origin_and_explicit_empty_body(self):
        self.run_scan()
        event_id = self.store.list_history()['items'][0]['id']
        for route in ('/api/history', f'/api/history/{event_id}'):
            self.assertEqual(self.client.delete(route, json={}).status_code, 403)
            self.assertEqual(self.client.delete(route, json={}, headers=dict(self.headers, Origin='http://elsewhere.example')).status_code, 403)
            self.assertEqual(self.client.delete(route, json={'confirm': True}, headers=self.headers).status_code, 400)
        self.assertEqual(self.store.list_history()['total'], 1)
        for event_id in (0, 1 << 64):
            self.assertEqual(self.client.delete(f'/api/history/{event_id}', json={}, headers=self.headers).status_code, 400)
        for query in ('limit=0', 'limit=201', 'offset=-1', 'limit=bad', 'kind=all', 'unexpected=1'):
            self.assertEqual(self.client.get('/api/history?' + query).status_code, 400)


if __name__ == '__main__':
    unittest.main()
