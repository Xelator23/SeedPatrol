"""Server work must not depend on a browser continuing to poll it."""

from pathlib import Path
import tempfile
import threading
import unittest

from linkcheck.app import create_app
from linkcheck.config import Config
from linkcheck.store import Store


class BackgroundLifecycleTests(unittest.TestCase):
    def test_scan_completes_after_request_context_and_browser_client_are_gone(self):
        started, release = threading.Event(), threading.Event()
        with tempfile.TemporaryDirectory() as folder:
            config = Config('http://radarr.example', 'http://radarr.example', 'key',
                            'http://qbit.example', 'test-user', 'test-password', folder, str(Path(folder) / 'movies'),
                            str(Path(folder) / 'torrents'), folder)
            store = Store(Path(folder) / 'test.sqlite3')
            Path(config.movie_root).mkdir()
            Path(config.torrent_root).mkdir()

            def scanner(config, store, progress, cancel, **options):
                started.set()
                if not release.wait(5):
                    raise RuntimeError('Test worker was not released')
                if cancel.is_set():
                    raise RuntimeError('Closing a browser must not cancel server work')
                return dict(complete=True, scanned_at='test', movies=[], warnings=[])

            app = create_app(config, store, scanner=scanner)
            worker = app.extensions['linkcheck_manager']
            try:
                with app.test_client() as original_browser:
                    response = original_browser.post('/api/scan', json={'deep': False}, headers={'X-LinkCheck-Request': '1'})
                    self.assertEqual(response.status_code, 202)
                    self.assertTrue(started.wait(2))
                    self.assertTrue(original_browser.get('/api/state').json['scan']['running'])
                del original_browser
                self.assertTrue(worker.thread.is_alive())
                self.assertFalse(worker.cancel.is_set())
                # Another browser sees the same server job; reading another page
                # or settings does not create, restart, or stop that worker.
                with app.test_client() as reopened:
                    self.assertEqual(reopened.get('/').status_code, 200)
                    self.assertEqual(reopened.get('/api/settings').status_code, 200)
                    self.assertTrue(reopened.get('/api/state').json['scan']['running'])
                release.set()
                worker.thread.join(3)
                self.assertFalse(worker.thread.is_alive())
                state = app.test_client().get('/api/state').json
                self.assertFalse(state['scan']['running'])
                self.assertEqual(state['scan']['phase'], 'complete')
                self.assertTrue(state['snapshot']['complete'])
                self.assertEqual(store.list_history()['total'], 1)
            finally:
                release.set()
                if worker.thread:
                    worker.thread.join(3)
                store.close()
