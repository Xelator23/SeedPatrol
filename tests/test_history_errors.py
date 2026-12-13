from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.history import record_history, sanitize_event, worker_event
from linkcheck.store import Store


class HistoryErrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'private-radarr-key',
                             'http://qbit.example', 'private-user', 'private-password',
                             str(root), str(root / 'movies'), str(root / 'torrents'), str(root / 'config'),
                             qui_api_key='private-qui-key', app_password='private-app-password')
        self.path = root / 'state.sqlite3'
        self.store = Store(self.path)
        self.app = create_app(self.config, self.store, scanner=lambda *args, **kwargs: {})
        self.scans = self.app.extensions['linkcheck_manager']

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_failure(self, kind, error):
        def failure(*args, **kwargs):
            raise error
        self.scans.cancel.clear()
        self.scans.state.update(kind=f'{kind}_plan' if kind in {'repair', 'import'} else 'scan',
                                phase='starting', running=True, error=None, movie_id=7,
                                movie_title='Absolution', cancellable=True)
        if kind in {'scan', 'sha'}:
            self.scans.scanner = failure
            self.scans._run(kind == 'sha', movie_id=7)
        else:
            manager = self.app.extensions['linkcheck_repairs' if kind == 'repair' else 'linkcheck_imports']
            manager._run(failure)
        return self.store.list_history(limit=1)['items'][0]

    def test_all_failure_workers_preserve_concrete_safe_error_and_restart_retains_it(self):
        message = ('Die Hauptvideodatei hat eine andere Größe: Torrent 5.264.679.097 Byte, '
                   'Radarr 5.264.679.099 Byte (Differenz 2 Byte). Die Filmgröße muss exakt übereinstimmen.')
        identities = []
        for kind in ('scan', 'sha', 'import', 'repair'):
            with self.subTest(kind=kind):
                event = self.run_failure(kind, ClientError(message))
                self.assertEqual(event['kind'], kind)
                self.assertEqual(event['status'], 'error')
                self.assertEqual(event['details']['error'], message)
                self.assertEqual(event['movie_title'], 'Absolution')
                identities.append(event['id'])
                self.assertFalse(self.scans.state['running'])
        self.store.close()
        self.store = Store(self.path)
        for identity in identities:
            self.assertEqual(self.store.get_history(identity)['details']['error'], message)

    def test_failure_messages_redact_configured_secrets_urls_and_key_value_credentials(self):
        sensitive = ('private-radarr-key', 'private-password', 'private-qui-key',
                     'private-app-password', 'private-user', 'other-token', 'tracker.example')
        message = ('Fehler private-radarr-key private-password private-qui-key private-app-password private-user '
                   'https://tracker.example/private-passkey/announce token=other-token. Differenz 2 Byte.')
        for kind in ('scan', 'sha', 'import', 'repair'):
            with self.subTest(kind=kind):
                event = self.run_failure(kind, ClientError(message))
                self.assertIn('Differenz 2 Byte', event['details']['error'])
                serialized = json.dumps(event)
                for secret in sensitive:
                    self.assertNotIn(secret, serialized)
        raw = ' '.join(row['event'] for row in self.store.db.execute('SELECT event FROM history'))
        for secret in sensitive:
            self.assertNotIn(secret, raw)

    def test_unexpected_exceptions_store_existing_generic_message_not_raw_exception(self):
        for kind in ('scan', 'sha', 'import', 'repair'):
            with self.subTest(kind=kind):
                event = self.run_failure(kind, RuntimeError('untrusted raw detail /private/path api_key=raw-secret'))
                self.assertIn('fehlgeschlagen', event['details']['error'])
                for fragment in ('untrusted', '/private/path', 'raw-secret'):
                    self.assertNotIn(fragment, json.dumps(event))

    def test_error_allowlist_is_bounded_and_only_for_failed_scan_sha_repair_import(self):
        event = dict(kind='import', status='error', details={'error': 'reason ' * 200})
        self.assertEqual(len(sanitize_event(event)['details']['error']), 600)
        for status in ('success', 'cancelled'):
            self.assertNotIn('error', sanitize_event(dict(event, status=status))['details'])
        self.assertNotIn('error', sanitize_event(dict(event, kind='qui'))['details'])
        for value in (None, '', [], {}, True, 123):
            with self.subTest(value=value):
                self.assertNotIn('error', sanitize_event(dict(event, details={'error': value}))['details'])

    def test_legacy_history_is_not_backfilled_or_mutated(self):
        event = dict(kind='import', status='error', title='Alter Import', summary='Vorgang fehlgeschlagen.',
                     details={'stage': 'preview'})
        before = deepcopy(event)
        identity = self.store.append_history(event)
        self.assertEqual(event, before)
        self.assertNotIn('error', self.store.get_history(identity)['details'])
        self.assertNotIn('error', self.store.list_history()['items'][0]['details'])

    def test_success_and_cancelled_worker_events_never_inherit_stale_error(self):
        state = dict(kind='import_plan', movie_id=7, movie_title='Film')
        for status in ('success', 'cancelled'):
            event = worker_event('import', state, status, 1, error='old failure')
            identity = record_history(self.store, event, self.config)
            self.assertNotIn('error', self.store.get_history(identity)['details'])


if __name__ == '__main__':
    unittest.main()
