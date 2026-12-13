from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from linkcheck.clients import ClientError
from linkcheck.qui_search_manager import QuiSearchManager
from linkcheck.torrent_import_manager import AutomaticImportError, TorrentImportManager
from tests import test_qui_search_manager as fixtures


class Imports:
    def __init__(self, owner):
        self.owner = owner
        self.config = owner.config
        self.calls = []
        self.hook = None
        self.rule_hook = None
        self.binding = 'frozen-import-binding'
        self.connection = TorrentImportManager._preference_connection(self.config)

    def _binding(self):
        return self.binding

    def options(self):
        if not self.config.repair_enabled:
            raise PermissionError('Read only')
        return dict(categories=[dict(name='cross-seed-link', save_path='')], tags=['cross', 'verified'],
                    import_preferences=dict(connection_id=self.connection, category='cross-seed-link'))

    def path_suggestion(self, category, connection_id, *, groups=None):
        if self.rule_hook:
            return self.rule_hook(groups)
        return dict(source='qui_tracker', category=category, connection_id=connection_id,
                    tracker_name=groups[0]['name'], save_path=str(Path(self.config.torrent_root) / groups[0]['id']))

    def execute_automatic(self, movie_id, data, path, category, tags, progress, cancel, expected_binding, prewrite_guard=None):
        self.owner.assertTrue(self.owner.worker.state['running'])
        self.owner.assertEqual(self.owner.worker.state['kind'], 'qui_search')
        self.owner.assertEqual(expected_binding, self.binding)
        saved = self.owner.store._get(self.owner.manager._key('job'))
        self.owner.assertTrue(saved['_auto_attempts'])
        self.owner.assertTrue(any(value['status'] == 'reserved' for value in saved['_auto_attempts'].values()))
        self.calls.append(dict(movie_id=movie_id, data=data, path=path, category=category, tags=tags))
        if self.hook:
            return self.hook(prewrite_guard, progress, cancel)
        prewrite_guard()
        return dict(status='imported', verified=True, started=True, stopped=False, history_saved=True, halt_queue=False)


class QuiSearchAutoImportTests(unittest.TestCase):
    preview = fixtures.QuiSearchManagerTests.preview
    start = fixtures.QuiSearchManagerTests.start
    tearDown = fixtures.QuiSearchManagerTests.tearDown

    def setUp(self):
        fixtures.QuiSearchManagerTests.setUp(self)
        self.config = replace(self.config, repair_enabled=True)
        self.manager.reconfigure(self.config)
        self.imports = Imports(self)
        self.manager.imports = self.imports
        self.client.data = fixtures.torrent(content=b'local film')

    def arm(self, job=None, **changes):
        job = job or self.manager.status()
        values = dict(job_id=job['job_id'], category='cross-seed-link', tags=['cross'], connection_id=self.imports.connection)
        values.update(changes)
        return self.manager.configure_auto_import(**values)

    def finished(self):
        self.manager.thread.join(4)
        self.assertFalse(self.manager.thread.is_alive())
        return self.manager.status()

    def candidates(self, count):
        original = self.client.response['candidates'][0]
        self.client.response['candidates'] = [dict(original, guid=f'guid-{i}', title=f'Candidate {i}') for i in range(count)]

    def multi_movie_download(self, duplicate_uncertain_hash=False):
        original = deepcopy(self.client.response['candidates'][0])
        def search(movie):
            movie_id = movie['id']
            indexes = [11, 22] if movie_id == 2 or movie_id == 3 and duplicate_uncertain_hash else [11]
            self.client.response['candidates'] = [dict(original, indexer_id=indexer,
                title=f'Film {movie_id} release {indexer}', guid=f'film-{movie_id}-{indexer}') for indexer in indexes]
        self.client.search_hook = search
        def download(candidate, indexer, cancel=None):
            name = candidate['guid']
            if duplicate_uncertain_hash and name == 'film-3-11':
                name = 'film-2-11'
            host = 'rocket.example' if indexer['id'] == 11 else 'other.example'
            return fixtures.bencode({b'announce': f'https://{host}/announce'.encode(), b'info': {
                b'name': f'{name}.mkv'.encode(), b'length': 10, b'piece length': 16,
                b'pieces': __import__('hashlib').sha1(b'local film').digest()}})
        return download

    @staticmethod
    def isolated_error(**changes):
        error = AutomaticImportError('Film benötigt Prüfung: qui-secret https://private.example/passkey',
                                     safe_to_continue=True, uncertain=True, blocked=False)
        error.movie_blocked = True
        for key, value in changes.items():
            setattr(error, key, value)
        return error

    def test_isolated_middle_movie_stays_blocked_across_trackers_while_third_movie_imports(self):
        download = self.multi_movie_download()
        def hook(guard, progress, cancel):
            guard()
            if self.imports.calls[-1]['movie_id'] == 2:
                raise self.isolated_error()
            return dict(status='imported', verified=True, started=True, stopped=False, history_saved=True)
        self.imports.hook = hook
        with patch.object(self.client, 'download', side_effect=download):
            job = self.start(self.preview([1, 2, 3], ['rocket.example', 'other.example']))
            self.arm(job)
            final = self.finished()
        self.assertEqual([call['movie_id'] for call in self.imports.calls], [1, 2, 3])
        self.assertEqual(final['auto_import']['status'], 'completed_with_errors')
        self.assertEqual({key: final['auto_import'][key] for key in ('added', 'needs_review', 'skipped', 'failed', 'current', 'total')},
                         dict(added=2, needs_review=1, skipped=1, failed=0, current=4, total=4))
        middle = final['movies'][1]
        self.assertEqual([row['auto_import']['status'] for row in middle['candidates']], ['needs_review', 'skipped'])
        archived = self.store.get_history(middle['history_id'])['details']['qui_search_result']
        self.assertEqual([row['auto_import']['status'] for row in archived['candidates']], ['needs_review', 'skipped'])
        persisted = self.store._get(self.manager._key('job'))
        self.assertEqual(set(persisted['_auto_blocked_movies']), {'2'})
        self.assertEqual(sum(row['status'] == 'needs_review' for row in persisted['_auto_attempts'].values()), 1)
        self.assertNotIn('_auto_blocked_movies', final)
        for value in (final, archived, persisted['_auto_blocked_movies']):
            self.assertNotIn('qui-secret', json.dumps(value))
            self.assertNotIn('private.example', json.dumps(value))
        restored = QuiSearchManager(self.config, self.store, self.worker, imports=self.imports)
        restored.configure_auto_import(job['job_id'], 'cross-seed-link', ['cross'], self.imports.connection)
        self.assertIsNone(restored.thread)
        self.assertEqual([call['movie_id'] for call in self.imports.calls], [1, 2, 3])
        # A crash while unrelated work is still queued must preserve the isolated
        # receipt and hash intent, but must never restart the unfinished queue.
        persisted.update(running=True, status='completed')
        persisted['auto_import']['status'] = 'running'
        persisted['movies'][2]['candidates'][0]['auto_import'] = dict(status='pending')
        with self.store.lock, self.store.db:
            self.store._put(self.manager._key('job'), persisted)
        interrupted = QuiSearchManager(self.config, self.store, self.worker, imports=self.imports)
        restored_job = interrupted.status()
        self.assertEqual(restored_job['auto_import']['status'], 'cancelled')
        self.assertEqual(restored_job['movies'][1]['candidates'][0]['auto_import']['status'], 'needs_review')
        self.assertEqual(restored_job['movies'][2]['candidates'][0]['auto_import']['status'], 'cancelled')
        self.assertEqual(interrupted._job['_auto_attempts'], persisted['_auto_attempts'])
        interrupted.configure_auto_import(job['job_id'], 'cross-seed-link', ['cross'], self.imports.connection)
        self.assertIsNone(interrupted.thread)
        self.assertEqual([call['movie_id'] for call in self.imports.calls], [1, 2, 3])

    def test_uncertain_infohash_is_never_retried_even_for_another_movie(self):
        download = self.multi_movie_download(duplicate_uncertain_hash=True)
        def hook(guard, progress, cancel):
            guard()
            if self.imports.calls[-1]['movie_id'] == 2:
                raise self.isolated_error()
            return dict(status='imported', verified=True, started=True, stopped=False, history_saved=True)
        self.imports.hook = hook
        with patch.object(self.client, 'download', side_effect=download):
            job = self.start(self.preview([1, 2, 3], ['rocket.example', 'other.example']))
            self.arm(job)
            final = self.finished()
        self.assertEqual([call['movie_id'] for call in self.imports.calls], [1, 2, 3])
        third = final['movies'][2]['candidates']
        self.assertEqual([row['auto_import']['status'] for row in third], ['skipped', 'added'])
        self.assertIn('Hash', third[0]['auto_import']['reason'])
        self.assertEqual(final['auto_import']['needs_review'], 1)

    def test_only_explicit_durable_isolation_can_continue_an_uncertain_import(self):
        for changes in ({'blocked': True}, {'safe_to_continue': False}, {'movie_blocked': False},
                        {'blocked': None}, {'movie_blocked': 1}):
            with self.subTest(changes=changes):
                self.imports.calls.clear()
                download = self.multi_movie_download()
                def hook(guard, progress, cancel):
                    guard()
                    if self.imports.calls[-1]['movie_id'] == 2:
                        raise self.isolated_error(**changes)
                    return dict(status='imported', verified=True, started=True, stopped=False, history_saved=True)
                self.imports.hook = hook
                with patch.object(self.client, 'download', side_effect=download):
                    job = self.start(self.preview([1, 2, 3], ['rocket.example', 'other.example']))
                    self.arm(job)
                    final = self.finished()
                self.assertEqual([call['movie_id'] for call in self.imports.calls], [1, 2])
                self.assertEqual(final['auto_import']['status'], 'blocked')
                self.assertEqual(final['auto_import']['needs_review'], 0)
                self.assertEqual(final['movies'][2]['candidates'][0]['auto_import']['status'], 'skipped')

    def test_completed_search_requires_explicit_arm_then_imports_once_and_amends_original_history(self):
        searched = self.start()
        self.assertEqual(self.imports.calls, [])
        identity = searched['movies'][0]['history_id']
        before_history_count = self.store.list_history()['total']
        self.arm(searched)
        job = self.finished()
        self.assertEqual(job['auto_import']['status'], 'completed')
        self.assertEqual(job['auto_import']['added'], 1)
        self.assertEqual(len(self.imports.calls), 1)
        self.assertEqual(self.imports.calls[0]['category'], 'cross-seed-link')
        self.assertEqual(self.imports.calls[0]['tags'], ['cross'])
        self.assertTrue(self.imports.calls[0]['path'].endswith('rocket.example'))
        self.assertEqual(self.store.import_preferences(self.imports.connection)['category'], 'cross-seed-link')
        event = self.store.get_history(identity)
        self.assertEqual(event['details']['qui_search_result']['candidates'][0]['auto_import']['status'], 'added')
        self.assertEqual(self.store.list_history()['total'], before_history_count)
        self.assertNotIn('_auto_binding', job)
        self.assertNotIn('_auto_attempts', job)
        self.arm(job)
        self.assertEqual(len(self.imports.calls), 1)
        with self.assertRaises(ClientError):
            self.arm(job, tags=['verified'])

    def test_arm_during_search_keeps_same_worker_until_import_finishes(self):
        entered, release = threading.Event(), threading.Event()
        self.client.search_hook = lambda movie: (entered.set(), release.wait(3))
        preview = self.preview()
        try:
            job = self.manager.start(preview['preview_id'])
            self.assertTrue(entered.wait(2))
            thread = self.manager.thread
            armed = self.arm(job)
            self.assertEqual(armed['auto_import']['status'], 'armed')
            self.assertEqual(self.imports.calls, [])
            self.assertTrue(self.worker.state['running'])
            release.set()
            final = self.finished()
            self.assertIs(self.manager.thread, thread)
            self.assertEqual(final['auto_import']['added'], 1)
        finally:
            release.set()

    def test_partial_and_cancelled_search_never_start_armed_imports(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                entered, release = threading.Event(), threading.Event()
                self.client.response['complete'] = cancel
                self.client.search_hook = lambda movie: (entered.set(), release.wait(3))
                try:
                    job = self.manager.start(self.preview()['preview_id'])
                    self.assertTrue(entered.wait(2))
                    self.arm(job)
                    if cancel:
                        self.manager.stop(job['job_id'])
                    release.set()
                    final = self.finished()
                    self.assertEqual(final['auto_import']['status'], 'cancelled' if cancel else 'ineligible')
                    self.assertEqual(self.imports.calls, [])
                finally:
                    release.set()

    def test_only_matched_complete_film_candidates_are_eligible(self):
        job = self.start()
        self.manager._job['movies'][0]['candidates'][0]['verification']['status'] = 'mismatch'
        with self.assertRaises(ClientError):
            self.arm(job)
        self.assertEqual(self.imports.calls, [])
        self.manager._job['movies'][0]['candidates'][0]['verification']['status'] = 'matched'
        self.manager._job['movies'][0]['candidates'][0]['verification']['film_complete'] = False
        with self.assertRaises(ClientError):
            self.arm(job)

    def test_no_refs_after_restart_or_readonly_configuration_cannot_arm(self):
        job = self.start()
        self.manager._refs.clear()
        with self.assertRaises(ClientError):
            self.arm(job)
        job = self.start()
        self.imports.config = replace(self.config, repair_enabled=False)
        with self.assertRaises(PermissionError):
            self.arm(job)
        restored = QuiSearchManager(self.config, self.store, self.worker, imports=self.imports)
        with self.assertRaises(ClientError):
            restored.configure_auto_import(job['job_id'], 'cross-seed-link', ['cross'], self.imports.connection)
        self.assertEqual(self.imports.calls, [])

    def test_missing_and_ambiguous_path_rules_skip_without_writes(self):
        self.imports.rule_hook = lambda groups: dict(source='none', save_path='')
        job = self.start()
        self.arm(job)
        final = self.finished()
        self.assertEqual(final['auto_import']['skipped'], 1)
        self.assertEqual(self.imports.calls, [])
        self.imports.rule_hook = None
        self.manager.save_mappings({'rocket.example': [11], 'other.example': [11]})
        job = self.start(self.preview(trackers=['rocket.example', 'other.example']))
        self.arm(job)
        final = self.finished()
        self.assertEqual(final['auto_import']['skipped'], 1)
        self.assertEqual(self.imports.calls, [])

    def test_maximum_one_success_or_existing_per_film_tracker(self):
        for outcome in ('imported', 'already_exists'):
            with self.subTest(outcome=outcome):
                self.candidates(3)
                self.imports.calls.clear()
                self.imports.hook = lambda guard, progress, cancel: (guard() or dict(status=outcome,
                    verified=True, started=True, stopped=False, history_saved=True))
                job = self.start()
                self.arm(job)
                final = self.finished()
                self.assertEqual(len(self.imports.calls), 1)
                self.assertEqual(final['auto_import']['skipped'], 2)
                self.assertEqual(final['auto_import']['added' if outcome == 'imported' else 'already_exists'], 1)

    def test_infohash_attempt_is_not_replayed_after_safe_mismatch(self):
        self.candidates(3)
        self.imports.hook = lambda guard, progress, cancel: (_ for _ in ()).throw(
            AutomaticImportError('Byte mismatch', safe_to_continue=True))
        job = self.start()
        self.arm(job)
        final = self.finished()
        self.assertEqual(len(self.imports.calls), 1)
        self.assertEqual((final['auto_import']['failed'], final['auto_import']['skipped']), (1, 2))
        self.assertEqual(final['auto_import']['status'], 'completed')

    def test_next_different_hash_can_follow_an_explicit_preflight_mismatch(self):
        self.candidates(2)
        job = self.start()
        original_download = self.client.download
        calls = []
        def download(candidate, indexer, cancel=None):
            calls.append(1)
            if len(calls) == 1:
                return original_download(candidate, indexer, cancel)
            return fixtures.bencode({b'announce': b'https://rocket.example/announce', b'info': {
                b'name': b'Different.Name.mkv', b'length': 10, b'piece length': 16,
                b'pieces': __import__('hashlib').sha1(b'local film').digest()}})
        def hook(guard, progress, cancel):
            guard()
            if len(self.imports.calls) == 1:
                raise AutomaticImportError('Fresh mismatch', safe_to_continue=True)
            return dict(status='imported', verified=True, started=True, stopped=False, history_saved=True)
        self.imports.hook = hook
        with patch.object(self.client, 'download', side_effect=download):
            self.arm(job)
            final = self.finished()
        self.assertEqual(len(self.imports.calls), 2)
        self.assertEqual((final['auto_import']['failed'], final['auto_import']['added']), (1, 1))

    def test_uncertain_errors_and_history_failure_stop_queue_without_rearming(self):
        for mode in ('uncertain', 'history'):
            with self.subTest(mode=mode):
                self.candidates(2)
                self.imports.calls.clear()
                def hook(guard, progress, cancel):
                    guard()
                    if mode == 'uncertain':
                        raise AutomaticImportError('Unknown add', uncertain=True, blocked=True)
                    return dict(status='imported', verified=True, started=True, stopped=False,
                                history_saved=False, halt_queue=True)
                self.imports.hook = hook
                job = self.start()
                self.arm(job)
                final = self.finished()
                self.assertEqual(final['auto_import']['status'], 'blocked')
                self.assertEqual(len(self.imports.calls), 1)
                self.arm(final)
                self.assertEqual(len(self.imports.calls), 1)

    def test_path_change_in_prewrite_guard_halts_before_simulated_write(self):
        written = []
        def hook(guard, progress, cancel):
            self.imports.rule_hook = lambda groups: dict(source='category', save_path='/changed')
            guard()
            written.append(True)
        self.imports.hook = hook
        job = self.start()
        self.arm(job)
        final = self.finished()
        self.assertEqual(final['auto_import']['status'], 'blocked')
        self.assertEqual(written, [])

    def test_stop_after_add_finishes_current_observation_without_starting_next(self):
        self.candidates(2)
        def hook(guard, progress, cancel):
            guard()
            progress(dict(phase='import_add', cancellable=False))
            self.manager.stop(self.manager._job['job_id'])
            progress(dict(phase='import_recheck', bytes_done=10, bytes_total=10))
            self.assertTrue(self.worker.state['running'])
            return dict(status='imported', verified=True, started=True, stopped=False, history_saved=True)
        self.imports.hook = hook
        job = self.start()
        self.arm(job)
        final = self.finished()
        self.assertEqual(len(self.imports.calls), 1)
        self.assertEqual(final['auto_import']['status'], 'cancelled')
        self.assertEqual(final['movies'][0]['candidates'][0]['auto_import']['status'], 'added')
        self.assertEqual(final['movies'][0]['candidates'][1]['auto_import']['status'], 'cancelled')
        self.assertEqual(final['auto_import']['current'], 2)
        self.assertEqual(final['auto_import']['cancelled'], 1)

    def test_thread_start_and_persistence_failure_always_release_worker(self):
        job = self.start()
        save = self.manager._save
        calls = []
        def failing_save():
            calls.append(1)
            if len(calls) == 3:
                raise OSError('Storage unavailable')
            return save()
        with patch.object(self.manager, '_save', side_effect=failing_save), \
                patch('linkcheck.qui_search_manager.threading.Thread.start', side_effect=RuntimeError('No thread')):
            with self.assertRaises(ClientError):
                self.arm(job)
        self.assertEqual(len(calls), 3)
        self.assertFalse(self.worker.state['running'])
        self.assertFalse(self.manager.status()['running'])
        self.assertEqual(self.manager.status()['auto_import']['status'], 'blocked')
        self.assertEqual(self.imports.calls, [])

    def test_restart_never_replays_persisted_import_intent(self):
        job = self.start()
        with self.store.lock, self.store.db:
            saved = self.store._get(self.manager._key('job'))
            saved['auto_import'] = dict(enabled=True, status='running')
            saved['movies'][0]['candidates'][0]['auto_import'] = dict(status='running')
            self.store._put(self.manager._key('job'), saved)
        restored = QuiSearchManager(self.config, self.store, self.worker, imports=self.imports).status()
        self.assertEqual(restored['auto_import']['status'], 'cancelled')
        self.assertEqual(restored['movies'][0]['candidates'][0]['auto_import']['status'], 'cancelled')
        self.assertEqual(self.imports.calls, [])


if __name__ == '__main__':
    unittest.main()
