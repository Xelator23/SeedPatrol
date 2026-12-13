from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from linkcheck.history import record_history, sanitize_event, sanitize_qui_result
from linkcheck.store import Store


def injection(**values):
    row = dict(torrent_name='Film.Release', indexer_name='Indexer', tracker_display_name='Example',
               tracker_domain='tracker.example', status='added', category='movies', tags=['Qui'],
               link_mode='hardlink', message='')
    return dict(row, **values)


def result(**values):
    return dict(dict(status='completed', injections=[injection()],
                     details_available=True, details_truncated=False), **values)


def event(**values):
    return dict(dict(kind='qui', status='success', title='Qui Cross-Seed', movie_id=7,
                     movie_title='Film', summary='Abgeschlossen.',
                     details={'run_id': 42, 'qui_result': result()}), **values)


class QuiHistoryResultsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.sqlite3'
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_result_survives_restart_and_replacement_of_current_qui_receipt(self):
        first = self.store.append_history(event())
        expected = deepcopy(self.store.get_history(first))
        self.store.set_qui_job({'run_id': 42, 'status': 'completed', 'result': result()})
        self.store.close()
        self.store = Store(self.path)
        self.store.set_qui_job({'run_id': 43, 'status': 'searching', 'result': None})
        second = self.store.append_history(event(movie_id=8, movie_title='Nächster Film',
            details={'run_id': 43, 'qui_result': result(injections=[injection(torrent_name='Other.Release')])}))
        self.assertEqual(self.store.get_history(first), expected)
        self.assertEqual(self.store.get_history(second)['details']['qui_result']['injections'][0]['torrent_name'], 'Other.Release')
        # Returned detail data is a detached JSON value, not mutable database state.
        self.store.get_history(first)['details']['qui_result']['injections'].clear()
        self.assertEqual(self.store.get_history(first), expected)

    def test_list_is_compact_but_single_item_retains_the_complete_allowlist(self):
        identifier = self.store.append_history(event())
        listing = self.store.list_history(kind='qui')['items'][0]
        self.assertEqual(listing['details'], {'run_id': 42, 'has_qui_result': True})
        full = self.store.get_history(identifier)
        self.assertEqual(full['details'], {'run_id': 42, 'qui_result': result()})
        self.assertNotIn('injections', json.dumps(self.store.list_history()))
        self.assertEqual(full['id'], identifier)
        self.assertEqual(full['created_at'], listing['created_at'])

    def test_deletion_and_retention_remove_blobs_without_changing_latest_receipt(self):
        receipt = {'run_id': 84, 'status': 'searching', 'result': None}
        self.store.set_qui_job(receipt)
        identifier = self.store.append_history(event())
        self.assertTrue(self.store.delete_history(identifier))
        self.assertIsNone(self.store.get_history(identifier))
        retained = self.store.append_history(event())
        for _ in range(1000):
            self.store.append_history(event(kind='scan', details={}))
        self.assertIsNone(self.store.get_history(retained))
        self.assertEqual(self.store.qui_job(), receipt)
        self.assertEqual(self.store.clear_history(), 1000)
        self.assertEqual(self.store.qui_job(), receipt)

    def test_old_events_and_non_qui_events_keep_their_existing_schema(self):
        old = self.store.append_history(event(details={'run_id': 4}))
        self.assertEqual(self.store.list_history()['items'][0]['details'], {'run_id': 4})
        self.assertEqual(self.store.get_history(old)['details'], {'run_id': 4})
        for kind in ('scan', 'sha', 'repair', 'import'):
            clean = sanitize_event(event(kind=kind))
            self.assertEqual(clean['details'], {'run_id': 42})

    def test_detail_lookup_rejects_invalid_ids_and_absent_id_is_none(self):
        self.assertIsNone(self.store.get_history(999))
        for invalid in (None, True, 0, -1, '1', 1.0, 1 << 64, []):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.store.get_history(invalid)
        self.assertEqual(self.store.list_history()['total'], 0)

    def test_allowlist_redacts_secrets_urls_and_omits_raw_paths_hashes_and_errors(self):
        self.store.set_settings({'qui_api_key': 'persisted-secret'})
        supplied = event(details={'qui_result': result(injections=[injection(
            torrent_name='Film persisted-secret environment-secret',
            indexer_name='https://indexer.example/private?apikey=hidden-key',
            tracker_display_name='magnet:?xt=urn:btih:private-hash&dn=Film',
            tracker_domain='https://tracker.example/announce?passkey=private',
            category='token=category-private',
            tags=['password=tag-private', 'udp://tracker.example/private'],
            message='Authorization: message-private',
            save_path='/private/path', source='/private/source', info_hash='private-info-hash',
            errorMessage='raw private error', download_url='https://private.example/download')],
            request={'Authorization': 'private request'}, verified=True)})
        before = deepcopy(supplied)
        identifier = record_history(self.store, supplied, SimpleNamespace(qui_api_key='environment-secret'))
        self.assertIsNotNone(identifier)
        self.assertEqual(supplied, before)
        full = self.store.get_history(identifier)
        raw = self.store.db.execute('SELECT event FROM history WHERE id=?', (identifier,)).fetchone()[0]
        for private in ('persisted-secret', 'environment-secret', 'indexer.example', 'hidden-key',
                        'magnet:', 'private-hash', 'category-private', 'tag-private', 'message-private',
                        '/private/path', '/private/source', 'private-info-hash', 'raw private error',
                        'download_url', 'request', 'verified'):
            with self.subTest(private=private):
                self.assertNotIn(private, raw)
        self.assertEqual(set(full['details']['qui_result']['injections'][0]), set(injection()))

    def test_malformed_payloads_do_not_invent_available_results_or_success(self):
        for malformed in (None, [], 'raw error', 5):
            with self.subTest(value=malformed):
                self.assertIsNone(sanitize_qui_result(malformed))
        for malformed in ({}, {'status': [], 'injections': {}},
                          {'status': 'running', 'injections': [None, [], {'status': 'pending'}]},
                          {'status': {}, 'injections': [{'status': []}, {'status': {}}]}):
            with self.subTest(value=malformed):
                clean = sanitize_qui_result(malformed)
                self.assertFalse(clean['details_available'])
                self.assertEqual(clean['injections'], [])
                self.assertNotIn(clean['status'], ('completed', 'success', 'added'))
        safe = sanitize_qui_result(result(injections=[injection(status='failed', tags={}, link_mode=[],
            torrent_name={}, message=['not text'], tracker_domain=[])], details_available='true'))
        self.assertFalse(safe['details_available'])
        self.assertEqual(safe['injections'][0]['status'], 'failed')
        self.assertEqual(safe['injections'][0]['link_mode'], 'unknown')
        self.assertEqual(safe['injections'][0]['tags'], [])

    def test_terminal_status_is_preserved_without_adding_unreported_counters(self):
        for status in ('completed', 'failed', 'canceled', 'skipped', 'detached'):
            with self.subTest(status=status):
                clean = sanitize_qui_result({'status': status, 'injections': []})
                self.assertEqual(clean, {'status': status, 'injections': [],
                    'details_available': False, 'details_truncated': False})

    def test_row_count_and_serialized_unicode_size_are_bounded(self):
        clean = sanitize_qui_result(result(injections=[injection() for _ in range(101)]))
        self.assertEqual(len(clean['injections']), 100)
        self.assertTrue(clean['details_truncated'])
        bulky = injection(torrent_name='🎬' * 1000, indexer_name='界' * 1000,
            tracker_display_name='界' * 1000, message='界' * 2000, tags=['🎬' * 500] * 100)
        clean = sanitize_qui_result(result(injections=[bulky] * 100))
        self.assertLessEqual(len(json.dumps(clean, ensure_ascii=False, allow_nan=False).encode('utf-8')), 48 * 1024)
        self.assertTrue(clean['details_truncated'])
        bounded = sanitize_qui_result(result(injections=[injection(torrent_name='A' * 500, message='B' * 900,
            category='C' * 400, tags=['D' * 200] * 101)]))
        row = bounded['injections'][0]
        self.assertLessEqual(len(row['torrent_name']), 240)
        self.assertLessEqual(len(row['message']), 600)
        self.assertLessEqual(len(row['category']), 200)
        self.assertEqual(len(row['tags']), 100)
        self.assertTrue(all(len(tag) <= 128 for tag in row['tags']))
        self.assertTrue(bounded['details_truncated'])


if __name__ == '__main__':
    unittest.main()
