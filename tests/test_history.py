from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck.history import record_history, sanitize_event, worker_event
from linkcheck.store import Store


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.sqlite3'
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def event(self, kind='scan', status='success', **values):
        return dict(kind=kind, status=status, title='Test', summary='Fertig.', **values)

    def test_persistent_history_orders_pages_and_filters_with_accurate_total(self):
        first = self.store.append_history(self.event(movie_id=7, movie_title='Film'))
        second = self.store.append_history(self.event('sha', details={'stage': 'scan', 'scope': 'movie', 'deep': True}))
        third = self.store.append_history(self.event('scan', 'cancelled'))
        self.store.close()
        self.store = Store(self.path)
        page = self.store.list_history(limit=2)
        self.assertEqual((page['total'], page['limit'], page['offset']), (3, 2, 0))
        self.assertEqual([row['id'] for row in page['items']], [third, second])
        self.assertIsNotNone(datetime.fromisoformat(page['items'][0]['created_at']).tzinfo)
        self.assertEqual(self.store.list_history(limit=2, offset=2)['items'][0]['id'], first)
        filtered = self.store.list_history(limit=1, offset=1, kind='scan')
        self.assertEqual(filtered['total'], 2)
        self.assertEqual([row['id'] for row in filtered['items']], [first])
        self.assertEqual(self.store.list_history(kind='repair')['total'], 0)
        self.assertEqual(self.store.list_history(offset=99)['items'], [])

    def test_deletion_only_changes_history_and_never_resets_ids(self):
        self.store.register_trackers(['one.example', 'two.example'])
        self.store.merge_trackers('one.example', ['two.example'])
        self.store.set_preferences(['one.example'], 'all')
        self.store.set_snapshot({'movies': [{'id': 7}], 'complete': True})
        self.store.hash_put('signature', 'digest')
        self.store.set_settings({'radarr_url': 'http://radarr', 'radarr_api_key': 'private'})
        journal = Path(self.tmp.name) / 'journal.json'
        journal.write_text('must stay untouched')
        before = (self.store.list_trackers(), self.store.preferences(), self.store.snapshot(),
                  self.store.settings(), self.store.hash_get('signature'))
        first = self.store.append_history(self.event())
        second = self.store.append_history(self.event('repair'))
        self.assertTrue(self.store.delete_history(first))
        self.assertFalse(self.store.delete_history(first))
        self.assertEqual(self.store.list_history()['items'][0]['id'], second)
        self.assertEqual(self.store.clear_history(), 1)
        self.assertEqual(self.store.clear_history(), 0)
        self.assertEqual(self.store.list_history()['total'], 0)
        self.assertEqual((self.store.list_trackers(), self.store.preferences(), self.store.snapshot(),
                          self.store.settings(), self.store.hash_get('signature')), before)
        self.assertEqual(journal.read_text(), 'must stay untouched')
        self.assertGreater(self.store.append_history(self.event()), second)

    def test_retention_keeps_only_the_latest_1000(self):
        first = self.store.append_history(self.event())
        for index in range(1000):
            last = self.store.append_history(self.event('sha', details={'movie_count': index}))
        self.assertEqual(self.store.list_history()['total'], 1000)
        self.assertEqual(self.store.list_history()['items'][0]['id'], last)
        self.assertFalse(self.store.delete_history(first))
        self.assertEqual(self.store.list_history(limit=1, offset=999)['items'][0]['id'], first + 1)

    def test_allowlist_and_redaction_remove_plans_credentials_urls_and_invalid_detail_types(self):
        self.store.set_settings({'radarr_api_key': 'api-private', 'qbit_password': 'password-private'})
        event = self.event('import', movie_title='Film api-private',
            details={'stage': 'apply', 'scope': 'movie', 'linked_count': 2, 'verified': True,
                     'source': '/secret/path', 'torrent_bytes': b'passkey', 'sha256': 'x' * 64,
                     'warning_count': True, 'bytes_done': -1, 'duration_seconds': float('nan'),
                     'stopped': 'true', 'error': 'https://tracker.example/private/passkey'})
        event.update(title='password-private', summary='https://tracker.example/private/passkey api_key=other-secret',
                     torrent_bytes=b'private torrent contents', error='must not persist',
                     created_at='untrusted time', id=999)
        identifier = self.store.append_history(event)
        stored = self.store.list_history()['items'][0]
        self.assertEqual(stored['id'], identifier)
        self.assertNotEqual(stored['created_at'], 'untrusted time')
        self.assertEqual(stored['details'], {'stage': 'apply', 'scope': 'movie', 'linked_count': 2, 'verified': True})
        serialized = json.dumps(stored)
        for secret in ('api-private', 'password-private', 'other-secret', 'tracker.example',
                       '/secret/path', 'torrent_bytes', 'must not persist', 'sha256'):
            self.assertNotIn(secret, serialized)
        raw = self.store.db.execute('SELECT event FROM history').fetchone()[0]
        self.assertNotIn('private torrent contents', raw)

    def test_invalid_queries_and_events_do_not_change_store(self):
        for event in ({'kind': 'anything', 'status': 'success'}, {'kind': [], 'status': 'error'},
                      self.event(movie_id=True), self.event(movie_id=-1), self.event(status='running')):
            with self.subTest(event=event), self.assertRaises(ValueError):
                self.store.append_history(event)
        for values in ({'limit': 0}, {'limit': 201}, {'limit': True}, {'offset': -1}, {'kind': 'unknown'}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.store.list_history(**values)
        for value in (True, 0, '1'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.store.delete_history(value)
        self.assertEqual(self.store.list_history()['total'], 0)
        self.assertEqual(sanitize_event(self.event(details={'stage': [], 'scope': {}}))['details'], {})

    def test_import_history_distinguishes_started_nfo_download_from_complete_and_legacy_stop(self):
        state = dict(kind='import_apply', movie_id=7, movie_title='Film')
        for result, expected in (
            (dict(verified=True, stopped=True), 'gestoppt übernommen'),
            (dict(verified=True, started=True, stopped=False, complete=True, missing_nfo_count=0),
             'vollständig geprüft und automatisch gestartet'),
            (dict(verified=True, started=True, stopped=False, complete=False, missing_nfo_count=1, missing_subtitle_count=2),
             'Fehlende NFOs oder Untertitel werden nachgeladen'),
        ):
            with self.subTest(result=result):
                record_history(self.store, worker_event('import', state, 'success', 1, result=result))
                item = self.store.list_history(limit=1)['items'][0]
                self.assertIn(expected, item['summary'])
                for key, value in result.items():
                    self.assertEqual(item['details'][key], value)


    def test_connection_overrides_persist_without_mutating_preferences_or_snapshot_by_default(self):
        self.assertEqual(self.store.settings(), {})
        self.store.register_trackers(['one.example'])
        self.store.set_snapshot({'movies': [{'id': 1}]})
        before = self.store.preferences()
        values = {'radarr_url': 'http://new-radarr', 'radarr_api_key': 'secret', 'repair_enabled': True}
        self.store.set_settings(values)
        values['radarr_url'] = 'changed outside'
        read = self.store.settings()
        read['radarr_api_key'] = 'changed outside'
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.settings(), {'radarr_url': 'http://new-radarr', 'radarr_api_key': 'secret', 'repair_enabled': True})
        self.assertEqual(self.store.preferences(), before)
        self.assertEqual(self.store.snapshot(), {'movies': [{'id': 1}]})

    def test_settings_and_snapshot_invalidation_commit_or_rollback_together(self):
        self.store.set_settings({'radarr_url': 'http://old'})
        snapshot = {'movies': [{'id': 7}]}
        self.store.set_snapshot(snapshot)
        self.store.hash_put('signature', 'digest')
        identifier = self.store.append_history(self.event())
        self.store.db.execute("CREATE TRIGGER reject_snapshot_delete BEFORE DELETE ON settings "
                              "WHEN OLD.key='snapshot' BEGIN SELECT RAISE(ABORT, 'blocked'); END")
        self.store.db.commit()
        with self.assertRaises(Exception):
            self.store.set_settings({'radarr_url': 'http://new'}, invalidate_snapshot=True)
        self.assertEqual(self.store.settings(), {'radarr_url': 'http://old'})
        self.assertEqual(self.store.snapshot(), snapshot)
        self.store.db.execute('DROP TRIGGER reject_snapshot_delete')
        self.store.db.commit()
        self.store.set_settings({'radarr_url': 'http://new'}, invalidate_snapshot=True)
        self.assertIsNone(self.store.snapshot())
        self.assertEqual(self.store.hash_get('signature'), 'digest')
        self.assertEqual(self.store.list_history()['items'][0]['id'], identifier)

    def test_history_wrapper_redacts_environment_secrets_and_is_best_effort(self):
        config = SimpleNamespace(radarr_api_key='env-secret', qbit_password='env-password', qbit_username='admin')
        record_history(self.store, self.event(movie_title='Film env-secret env-password admin'), config)
        text = json.dumps(self.store.list_history())
        for secret in ('env-secret', 'env-password', 'admin'):
            self.assertNotIn(secret, text)
        with patch.object(self.store, 'append_history', side_effect=RuntimeError('sensitive database failure')):
            with self.assertLogs('linkcheck.history', level='WARNING') as logs:
                self.assertIsNone(record_history(self.store, self.event(), config))
        self.assertNotIn('sensitive database failure', str(logs.output))

    def test_qui_key_from_settings_or_environment_never_reaches_history(self):
        persisted_key = 'private-qui-settings-value'
        environment_key = 'private-qui-environment-value'
        self.store.set_settings({'qui_api_key': persisted_key})
        config = SimpleNamespace(qui_api_key=environment_key)
        event = self.event(movie_title='Film ' + persisted_key + ' ' + environment_key)
        event.update(title=persisted_key, summary=environment_key)
        record_history(self.store, event, config)
        self.store.append_history(self.event(movie_title='Film ' + persisted_key))
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.list_history()['total'], 2)
        persisted_history = '\n'.join(row[0] for row in self.store.db.execute('SELECT event FROM history'))
        for secret in (persisted_key, environment_key):
            self.assertNotIn(secret, json.dumps(self.store.list_history()))
            self.assertNotIn(secret, persisted_history)
        self.assertIn('[verborgen]', persisted_history)

    def test_qui_history_is_persistent_filterable_and_only_keeps_safe_run_details(self):
        details = dict(stage='scan', scope='movie', run_id=41, directory_id=2, instance_id=3,
                       matches_found=2, torrents_added=1, files_found=3, files_skipped=1,
                       errorMessage='https://tracker.example/announce?passkey=private',
                       raw_response={'torrentData': 'private'}, source='/private/film.mkv')
        identifier = self.store.append_history(self.event('qui', movie_id=7, movie_title='Film', details=details))
        self.store.append_history(self.event('scan'))
        self.store.close()
        self.store = Store(self.path)
        history = self.store.list_history(kind='qui')
        self.assertEqual(history['total'], 1)
        entry = history['items'][0]
        self.assertEqual(entry['id'], identifier)
        self.assertEqual(entry['details'], {key: value for key, value in details.items()
                         if key not in ('errorMessage', 'raw_response', 'source')})
        self.assertNotIn('private', json.dumps(entry))
        self.assertNotIn('verified', entry['details'])
        self.assertEqual(sanitize_event({'kind': 'qui', 'status': 'success'})['title'], 'Qui Cross-Seed')
        self.assertTrue(self.store.delete_history(identifier))
        self.assertEqual(self.store.list_history(kind='qui')['total'], 0)
        self.assertEqual(self.store.list_history()['total'], 1)

    def test_qui_receipt_persists_independently_of_history_and_rejects_invalid_writes(self):
        self.assertIsNone(self.store.qui_job())
        self.store.set_snapshot({'movies': [{'id': 7}]})
        self.store.hash_put('signature', 'digest')
        identifier = self.store.append_history(self.event('qui'))
        receipt = dict(movie_id=7, directory_id=2, run_id=41, status='pending',
                       result={'torrents_added': 1})
        expected = deepcopy(receipt)
        self.store.set_qui_job(receipt)
        receipt['result']['torrents_added'] = 999
        self.store.qui_job()['result']['torrents_added'] = 888
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.qui_job(), expected)
        self.store.delete_history(identifier)
        self.store.clear_history()
        self.assertEqual(self.store.qui_job(), expected)
        for invalid in ([], 'receipt', {1: 'invalid key'}, {'value': float('nan')}, {'value': 'a' * (128 * 1024)}):
            with self.subTest(value=type(invalid).__name__), self.assertRaises((ValueError, TypeError)):
                self.store.set_qui_job(invalid)
            self.assertEqual(self.store.qui_job(), expected)
        self.store.set_qui_job(None)
        self.assertIsNone(self.store.qui_job())
        self.assertEqual(self.store.snapshot(), {'movies': [{'id': 7}]})
        self.assertEqual(self.store.hash_get('signature'), 'digest')

    @unittest.skipUnless(os.name == 'posix', 'POSIX database permissions')
    def test_database_and_companions_are_private_before_and_after_settings_persist(self):
        self.store.close()
        self.path = Path(self.tmp.name) / 'private.sqlite3'
        old_umask = os.umask(0)
        try:
            self.store = Store(self.path)
            paths = [Path(str(self.path) + suffix) for suffix in ('', '-wal', '-shm')]
            self.assertTrue(all(path.exists() for path in paths))
            for path in paths:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                path.chmod(0o666)  # Simulate permissive existing appdata files.
            media = Path(self.tmp.name) / 'untouched-film.mkv'
            media.write_bytes(b'unchanged')
            media.chmod(0o644)
            directory_mode = stat.S_IMODE(Path(self.tmp.name).stat().st_mode)
            self.store.set_settings({'radarr_api_key': 'persisted-secret', 'qbit_password': 'persisted-password'})
            for path in paths:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(media.stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(Path(self.tmp.name).stat().st_mode), directory_mode)
            self.store.close()
            self.store = Store(self.path)
            self.assertEqual(self.store.settings()['radarr_api_key'], 'persisted-secret')
            for path in paths:
                if path.exists():
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        finally:
            os.umask(old_umask)

    @unittest.skipUnless(os.name == 'posix', 'POSIX database permissions')
    def test_database_protection_rejects_symlink_or_hardlink_without_chmod_of_target(self):
        unrelated = Path(self.tmp.name) / 'unrelated-file'
        unrelated.write_bytes(b'not a database')
        unrelated.chmod(0o644)
        for suffix, link in (('symlink', os.symlink), ('hardlink', os.link)):
            path = Path(self.tmp.name) / ('unsafe-' + suffix + '.sqlite3')
            link(unrelated, path)
            with self.subTest(link=suffix), self.assertRaises(OSError):
                Store(path)
            self.assertEqual(unrelated.read_bytes(), b'not a database')
            self.assertEqual(stat.S_IMODE(unrelated.stat().st_mode), 0o644)
            path.unlink()


if __name__ == '__main__':
    unittest.main()
