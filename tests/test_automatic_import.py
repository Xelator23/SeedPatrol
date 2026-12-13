from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.import_journal import new_import_journal, read_pending_imports
from linkcheck.scanner import _Cancelled
from linkcheck.store import Store
from linkcheck.torrent_import_fs import ImportError as FilesystemImportError
from linkcheck.torrent_import_manager import AutomaticImportError, TorrentImportManager
from linkcheck.torrent_import_plan import _ContentMismatch
from linkcheck.torrent_meta import parse_torrent
from tests.test_torrent_import_plan import bencode, metainfo
from tests import test_torrent_import_integration as integration


def write_pending(config, plan, **changes):
    """Real durable v2 fixture, validated by the same reader as production."""
    source = Path(plan['files'][0]['source'])
    source.parent.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        source.write_bytes(b'film')
    value = source.stat()
    receipt = new_import_journal(config, plan)
    receipt.update(state='uncertain', phase='import_add', reason='Add-Antwort unklar; Torrent manuell prüfen.', global_blocked=False,
        files=[dict(source=str(source), target=plan['files'][0]['target'],
                    identity=[value.st_dev, value.st_ino], sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                    existed=False, length=value.st_size)], **changes)
    directory = Path(config.config_dir) / 'imports'
    directory.mkdir(exist_ok=True)
    path = directory / (receipt['id'] + '.json')
    path.write_text(json.dumps(receipt), encoding='utf-8')
    return path, receipt


class AutomaticImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'secret-radarr-key',
            'http://qbit.example', 'private-user', 'private-password', str(root), str(root / 'movies'),
            str(root / 'torrents'), str(root / 'config'), repair_enabled=True)
        for directory in (self.config.movie_root, self.config.torrent_root, self.config.config_dir):
            Path(directory).mkdir()
        self.source = str(Path(self.config.movie_root) / 'Film.mkv')
        self.store = Store(root / 'state.sqlite3')
        self.snapshot = dict(complete=False, movies=[dict(id=7, title='Film', path=self.source, statuses={})])
        self.store.set_snapshot(self.snapshot)
        self.scans = SimpleNamespace(lock=threading.RLock(), state=dict(running=True, kind='qui_search', phase='qui_verify'),
                                     progress=Mock(), cancel=threading.Event(), thread=object())
        self.repairs = SimpleNamespace(public=lambda: {'blocked': False})
        self.manager = TorrentImportManager(self.config, self.store, self.scans, self.repairs)
        self.manager._plan, self.manager._result, self.manager._expires = {'manual': 'plan'}, {'manual': 'result'}, 123
        self.cancel = threading.Event()
        self.progress = Mock()
        self.data = bencode(metainfo([('Original.mkv', b'film')]))
        metadata = parse_torrent(self.data)
        self.plan = dict(movie_id=7, movie_title='Fresh film', torrent_name=metadata['name'], infohash=metadata['infohash'],
            torrent_bytes=self.data, tracker_domains=metadata['tracker_domains'], save_path=str(Path(self.config.torrent_root) / 'chosen'),
            category='Movies', tags=['mine'], missing_files=[], warnings=[], files=[dict(kind='video', source=self.source,
                target=str(Path(self.config.torrent_root) / 'chosen' / 'Release' / 'Original.mkv'),
                relative_path='Release/Original.mkv', length=4, source_signature='private-signature',
                sha256='a' * 64, already_linked=False)])
        self.success = dict(verified=True, started=True, stopped=False, complete=True, progress=1.0,
            linked_count=1, already_linked_count=0, save_path=self.plan['save_path'], category='Movies', tags=['mine'],
            missing_nfo_count=0, missing_subtitle_count=0, tracker_domains=metadata['tracker_domains'], message='Verified')
        self.patches = [patch('linkcheck.torrent_import_manager.QbitClient'),
                        patch('linkcheck.torrent_import_manager.prepare_import', side_effect=lambda *a: deepcopy(self.plan)),
                        patch('linkcheck.torrent_import_manager.execute_import', side_effect=lambda *a: deepcopy(self.success))]
        self.factory, self.preparer, self.executor = [item.start() for item in self.patches]
        self.backend = self.factory.return_value
        self.backend.import_options.return_value = dict(categories=[dict(name='Movies', save_path='')], tags=['mine'])
        self.backend.torrent_by_hash.return_value = None

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.store.close()
        self.tmp.cleanup()

    def execute(self, **changes):
        args = dict(movie_id=7, torrent_bytes=self.data, save_path=self.plan['save_path'], category='Movies', tags=['mine'],
                    progress=self.progress, cancel=self.cancel, expected_binding=self.manager._binding())
        args.update(changes)
        return self.manager.execute_automatic(**args)

    def test_scoped_executor_error_requires_a_real_matching_v2_journal(self):
        error = FilesystemImportError('private-password https://private.example/passkey', uncertain=True,
                                      blocked=False, movie_blocked=True, safe_to_continue=True)
        written = []
        def uncertain(config, plan, progress, cancel):
            written.append(write_pending(config, plan)[0])
            raise error
        self.executor.side_effect = uncertain
        with self.assertRaises(AutomaticImportError) as caught:
            self.execute()
        self.assertTrue(caught.exception.safe_to_continue)
        self.assertTrue(caught.exception.movie_blocked)
        self.assertTrue(caught.exception.uncertain)
        self.assertFalse(caught.exception.blocked)
        self.assertFalse(self.manager._blocked)
        self.assertTrue(written[0].exists())
        self.assertEqual(len(read_pending_imports(self.config)), 1)
        event = self.store.list_history(limit=1)['items'][0]
        self.assertTrue(event['details']['movie_blocked'])
        self.assertFalse(event['details']['blocked'])
        self.assertEqual(event['status'], 'error')
        self.assertNotIn('private-password', str(event))
        self.assertNotIn('private.example', str(event))
        self.assertEqual(self.store.snapshot(), self.snapshot)

    def test_scoped_executor_error_without_matching_journal_fails_closed(self):
        for mode in ('missing', 'unrelated', 'malformed'):
            with self.subTest(mode=mode):
                self.manager._blocked = False
                self.manager._pending_imports = []
                directory = Path(self.config.config_dir) / 'imports'
                if directory.exists():
                    for path in directory.iterdir():
                        path.unlink()
                def uncertain(config, plan, progress, cancel):
                    if mode == 'unrelated':
                        unrelated = deepcopy(plan)
                        unrelated.update(movie_id=8, infohash='f' * 40)
                        unrelated['files'][0].update(source=str(Path(config.movie_root) / 'Other.mkv'),
                                                     target=str(Path(config.torrent_root) / 'chosen' / 'Other.mkv'))
                        write_pending(config, unrelated)
                    elif mode == 'malformed':
                        path, receipt = write_pending(config, plan)
                        receipt['version'] = 1
                        path.write_text(json.dumps(receipt), encoding='utf-8')
                    raise FilesystemImportError('Claimed isolation', uncertain=True,
                        blocked=False, movie_blocked=True, safe_to_continue=True)
                self.executor.side_effect = uncertain
                with self.assertRaises(AutomaticImportError) as caught:
                    self.execute()
                self.assertFalse(caught.exception.safe_to_continue)
                self.assertFalse(caught.exception.movie_blocked)
                self.assertTrue(caught.exception.blocked)
                self.assertTrue(caught.exception.uncertain)
                event = self.store.list_history(limit=1)['items'][0]
                self.assertTrue(event['details']['blocked'])
                self.assertFalse(event['details']['movie_blocked'])

    def test_durable_pending_rejects_same_movie_before_clients_but_other_movie_and_options_work(self):
        path, receipt = write_pending(self.config, self.plan)
        self.manager = TorrentImportManager(self.config, self.store, self.scans, self.repairs)
        self.assertFalse(self.manager.public()['blocked'])
        self.assertEqual(self.manager.public()['pending_imports'][0]['movie_id'], 7)
        self.assertEqual(self.manager.options()['categories'][0]['name'], 'Movies')
        self.factory.reset_mock()
        with self.assertRaises(AutomaticImportError) as caught:
            self.execute()
        self.assertTrue(caught.exception.movie_blocked)
        self.assertTrue(caught.exception.safe_to_continue)
        self.factory.assert_not_called()
        self.preparer.assert_not_called()
        self.executor.assert_not_called()
        event = self.store.list_history(limit=1)['items'][0]
        self.assertTrue(event['details']['movie_blocked'])
        self.assertFalse(event['details']['blocked'])
        other = bencode(metainfo([('Other.mkv', b'other')]))
        self.backend.torrent_by_hash.return_value = {'hash': parse_torrent(other)['infohash']}
        self.assertEqual(self.execute(movie_id=8, torrent_bytes=other)['status'], 'already_exists')
        self.scans.state['running'] = False
        self.manager.reconfigure(replace(self.config, qbit_password='changed-private-password'))
        self.assertFalse(self.manager.public()['blocked'])
        self.assertEqual(self.manager.public()['pending_imports'][0]['id'], receipt['id'])
        self.assertTrue(path.exists())

    def test_isolated_error_cannot_continue_if_its_history_cannot_be_saved(self):
        def uncertain(config, plan, progress, cancel):
            write_pending(config, plan)
            raise FilesystemImportError('Add unklar', uncertain=True, blocked=False,
                                        movie_blocked=True, safe_to_continue=True)
        self.executor.side_effect = uncertain
        with patch.object(self.store, 'append_history', side_effect=OSError('full')), \
                self.assertLogs('linkcheck.history', level='WARNING'), \
                self.assertRaises(AutomaticImportError) as caught:
            self.execute()
        self.assertTrue(caught.exception.movie_blocked)
        self.assertFalse(caught.exception.safe_to_continue)
        self.assertFalse(caught.exception.blocked)
        self.assertEqual(len(read_pending_imports(self.config)), 1)

    def test_fresh_plan_executor_snapshot_and_history_without_replacing_manual_ui_state(self):
        before = deepcopy(self.scans.state)
        guard = Mock()
        with patch('linkcheck.torrent_import_manager.threading.Thread') as thread:
            result = self.execute(prewrite_guard=guard)
        self.assertEqual((result['status'], result['verified'], result['started'], result['stopped']), ('imported', True, True, False))
        self.assertTrue(result['history_saved'])
        self.assertFalse(result['halt_queue'])
        self.assertEqual(self.scans.state, before)
        thread.assert_not_called()
        self.assertEqual(self.manager._plan, {'manual': 'plan'})
        self.assertEqual(self.manager._result, {'manual': 'result'})
        self.assertEqual(self.manager._expires, 123)
        self.assertEqual(self.preparer.call_args.args[2:7], (7, self.data, self.plan['save_path'], 'Movies', ['mine']))
        self.assertIs(self.preparer.call_args.args[-1], self.cancel)
        guard.assert_called_once_with()
        self.executor.assert_called_once()
        actual_plan = self.executor.call_args.args[1]
        self.assertEqual(actual_plan['_backend_binding'], self.manager._binding())
        self.assertEqual(actual_plan['torrent_backend'], 'qbit')
        self.assertFalse(self.store.snapshot()['complete'])
        self.assertTrue(all(row['status'] == 'linked' for row in self.store.snapshot()['movies'][0]['statuses'].values()))
        event = self.store.list_history()['items'][0]
        self.assertEqual((event['kind'], event['status'], event['details']['stage']), ('import', 'success', 'apply'))
        self.assertTrue(event['details']['started'])
        self.assertNotIn('private-signature', str(event))

    def test_existing_hash_is_skipped_before_piece_preparation_and_does_not_claim_link(self):
        self.backend.torrent_by_hash.return_value = {'hash': self.plan['infohash']}
        result = self.execute()
        self.assertEqual(result['status'], 'already_exists')
        self.assertFalse(result['verified'])
        self.assertIsNone(result['stopped'])
        self.preparer.assert_not_called()
        self.executor.assert_not_called()
        self.backend.torrent_by_hash.assert_called_once_with(self.plan['infohash'])
        self.assertEqual(self.store.snapshot(), self.snapshot)
        self.assertIn('bereits vorhanden', self.store.list_history()['items'][0]['summary'])

    def test_hash_appearing_after_prepare_is_also_skipped_without_executor(self):
        self.backend.torrent_by_hash.side_effect = [None, {'hash': self.plan['infohash']}]
        self.assertEqual(self.execute()['status'], 'already_exists')
        self.executor.assert_not_called()

    def test_binding_enabled_recovery_and_worker_reservation_guards_run_before_clients(self):
        for change in ('binding', 'disabled', 'recovery', 'idle', 'other-worker'):
            with self.subTest(change=change):
                self.manager.config = self.config
                self.manager._blocked = False
                self.scans.state = dict(running=True, kind='qui_search')
                if change == 'disabled':
                    self.manager.config = replace(self.config, repair_enabled=False)
                elif change == 'recovery':
                    self.manager._blocked = True
                elif change == 'idle':
                    self.scans.state['running'] = False
                elif change == 'other-worker':
                    self.scans.state['kind'] = 'scan'
                with self.assertRaises(AutomaticImportError) as caught:
                    self.execute(**({'expected_binding': 'stale'} if change == 'binding' else {}))
                self.assertFalse(caught.exception.safe_to_continue)
        self.factory.assert_not_called()
        self.executor.assert_not_called()

    def test_only_stable_content_mismatch_before_executor_is_safe_to_continue(self):
        for error, safe in ((_ContentMismatch('Größe weicht ab', []), True),
                            (ClientError('Die Filmdatei wurde verändert.'), False),
                            (RuntimeError('private-password https://private.example'), False)):
            with self.subTest(error=type(error)):
                self.preparer.side_effect = error
                with self.assertRaises(AutomaticImportError) as caught:
                    self.execute()
                self.assertEqual(caught.exception.safe_to_continue, safe)
                self.assertFalse(caught.exception.blocked)
                self.assertNotIn('private-password', str(caught.exception))
        self.executor.assert_not_called()

    def test_guard_rejection_and_changed_binding_after_prepare_do_not_write(self):
        guard = Mock(side_effect=ClientError('Zuordnung geändert.'))
        with self.assertRaises(AutomaticImportError):
            self.execute(prewrite_guard=guard)
        self.executor.assert_not_called()
        def changed(*args):
            self.manager.config = replace(self.config, qbit_url='http://different.example')
            return deepcopy(self.plan)
        self.preparer.side_effect = changed
        with self.assertRaises(AutomaticImportError):
            self.execute(expected_binding=self.manager._binding())
        self.executor.assert_not_called()

    def test_uncertain_and_unknown_executor_failures_block_without_retry(self):
        for error in (FilesystemImportError('Importstatus unklar.', uncertain=True), RuntimeError('untrusted failure'),
                      ClientError('Unklassifizierter Übergangsfehler.')):
            with self.subTest(error=type(error)):
                self.manager._blocked = False
                self.executor.reset_mock()
                self.executor.side_effect = error
                with self.assertRaises(AutomaticImportError) as caught:
                    self.execute()
                self.assertTrue(caught.exception.blocked)
                self.assertTrue(caught.exception.uncertain)
                self.assertFalse(caught.exception.safe_to_continue)
                self.assertTrue(self.manager._blocked)
                self.executor.assert_called_once()
                self.assertTrue(self.store.list_history(limit=1)['items'][0]['details']['blocked'])

    def test_safe_executor_failure_stops_queue_without_recovery_block(self):
        self.executor.side_effect = FilesystemImportError('Sicher zurückgerollt.')
        with self.assertRaises(AutomaticImportError) as caught:
            self.execute()
        self.assertFalse(caught.exception.blocked)
        self.assertFalse(caught.exception.safe_to_continue)
        self.assertFalse(self.manager._blocked)

    def test_unconfirmed_executor_result_is_never_success(self):
        self.executor.side_effect = None
        self.executor.return_value = dict(verified=True, started=False, stopped=True)
        with self.assertRaises(AutomaticImportError) as caught:
            self.execute()
        self.assertTrue(caught.exception.blocked)
        self.assertEqual(self.store.list_history(limit=1)['items'][0]['status'], 'error')

    def test_cancel_before_handoff_skips_work_but_late_cancel_does_not_undo_success(self):
        self.cancel.set()
        self.assertEqual(self.execute()['status'], 'cancelled')
        self.factory.assert_not_called()
        self.cancel.clear()
        def late_cancel(*args):
            self.cancel.set()
            return deepcopy(self.success)
        self.executor.side_effect = late_cancel
        self.assertEqual(self.execute()['status'], 'imported')
        self.assertEqual(self.store.list_history(limit=1)['items'][0]['status'], 'success')

    def test_progress_marks_add_recheck_start_noncancellable_and_history_failure_halts(self):
        def run(config, plan, callback, cancel):
            for phase in ('import_add', 'import_recheck', 'import_start'):
                callback(dict(phase=phase, detail='Ongoing'))
                self.assertFalse(self.progress.call_args.args[0]['cancellable'])
            return deepcopy(self.success)
        self.executor.side_effect = run
        with patch.object(self.store, 'append_history', side_effect=OSError('full')), \
                self.assertLogs('linkcheck.history', level='WARNING'):
            result = self.execute()
        self.assertEqual(result['status'], 'imported')
        self.assertTrue(result['verified'])
        self.assertTrue(result['halt_queue'])
        self.assertFalse(result['history_saved'])
        self.assertFalse(self.manager._blocked)
        self.assertTrue(self.scans.state['running'])

    def test_history_failure_also_stops_after_an_otherwise_safe_content_mismatch(self):
        self.preparer.side_effect = _ContentMismatch('Größe weicht ab', [])
        with patch.object(self.store, 'append_history', side_effect=OSError('full')), \
                self.assertLogs('linkcheck.history', level='WARNING'), \
                self.assertRaises(AutomaticImportError) as caught:
            self.execute()
        self.assertFalse(caught.exception.safe_to_continue)
        self.assertIn('History konnte nicht gespeichert werden', str(caught.exception))
        self.executor.assert_not_called()

    def test_connection_change_during_existing_lookup_does_not_misattribute_skip(self):
        def changed(identity):
            self.manager.config = replace(self.config, qbit_url='http://different.example')
            return {'hash': identity}
        self.backend.torrent_by_hash.side_effect = changed
        with self.assertRaises(AutomaticImportError):
            self.execute()
        self.preparer.assert_not_called()
        self.executor.assert_not_called()


class AutomaticImportIntegrationTests(unittest.TestCase):
    """The hook uses real source verification, filesystem links and journals."""

    setUp = integration.TorrentImportIntegrationTests.setUp
    tearDown = integration.TorrentImportIntegrationTests.tearDown
    join = integration.TorrentImportIntegrationTests.join

    def test_real_prepare_links_original_names_rechecks_and_starts_exactly_once(self):
        from linkcheck.torrent_import_plan import prepare_import
        from linkcheck.torrent_import_fs import execute_import

        self.expected_files = [
            (self.source, 'Release/Release.Video.mkv', self.source.read_bytes()),
            (self.subtitle, 'Release/Subs/Release.Video.de.forced.srt', self.subtitle.read_bytes()),
            (self.nfo, 'Release/Metadata/Original.Release.NFO', self.nfo.read_bytes()),
        ]
        self.torrent_bytes = bencode(metainfo(
            [(relative.split('/', 1)[1], content) for _, relative, content in self.expected_files],
            piece_length=self.source.stat().st_size + 3))
        self.infohash = parse_torrent(self.torrent_bytes)['infohash']
        originals = {path: (path.read_bytes(), path.stat()) for path, _, _ in self.expected_files}
        manager = self.app.extensions['linkcheck_imports']
        manager._plan, manager._result = {'manual': 'plan'}, {'manual': 'result'}
        self.scans.state = dict(running=True, kind='qui_search', phase='qui_auto_import')
        worker_before = deepcopy(self.scans.state)
        guard = Mock()
        progress = Mock()
        with patch('linkcheck.torrent_import_manager.prepare_import', wraps=prepare_import) as prepare, \
                patch('linkcheck.torrent_import_manager.execute_import', wraps=execute_import) as execute:
            result = manager.execute_automatic(7, self.torrent_bytes, str(self.save_path), 'Archive',
                ['verified', 'seed'], progress, threading.Event(), manager._binding(), prewrite_guard=guard)

        self.assertEqual((result['status'], result['verified'], result['started'], result['stopped']),
                         ('imported', True, True, False))
        self.assertTrue(result['history_saved'])
        self.assertEqual(result['linked_count'], 3)
        prepare.assert_called_once()
        execute.assert_called_once()
        guard.assert_called_once_with()
        self.assertGreaterEqual(self.radarr_reads, 1)
        self.assertEqual(self.scans.state, worker_before)
        self.assertEqual(manager._plan, {'manual': 'plan'})
        self.assertEqual(manager._result, {'manual': 'result'})
        self.assertEqual(self.qbit_calls.count('add_stopped'), 1)
        self.assertEqual(self.qbit_calls.count('recheck'), 1)
        self.assertEqual(self.qbit_calls.count('start'), 1)
        self.assertNotIn('stop', self.qbit_calls)
        self.assertEqual(self.submissions, [dict(data=self.torrent_bytes, save_path=str(self.save_path),
                                                category='Archive', tags=['seed', 'verified'])])
        for source, relative, _ in self.expected_files:
            self.assertTrue(os.path.samefile(source, self.save_path / relative))
            content, before = originals[source]
            after = source.stat()
            self.assertEqual(source.read_bytes(), content)
            self.assertEqual((after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_mode),
                             (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_mode))
        self.assertEqual(list((self.config_dir / 'imports').glob('*.json')), [])
        history = self.store.list_history()['items']
        self.assertEqual(len(history), 1)
        self.assertEqual((history[0]['kind'], history[0]['status'], history[0]['details']['stage']),
                         ('import', 'success', 'apply'))
        self.assertTrue(history[0]['details']['started'])
        self.assertNotIn('private-passkey', str(history))


if __name__ == '__main__':
    unittest.main()
