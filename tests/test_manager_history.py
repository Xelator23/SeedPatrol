from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.repair_manager import RepairManager
from linkcheck.store import Store
from linkcheck.torrent_import_manager import TorrentImportManager


class FakeScans:
    def __init__(self, kind):
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.state = dict(kind=kind, phase=kind, running=True, cancellable=True,
                          movie_id=7, movie_title='Film', error=None)

    def progress(self, value):
        self.state.update(value)


class ManagerHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state.sqlite3')
        self.config = Config('http://radarr', 'http://radarr', 'private-key', 'http://qbit', 'user', 'private-password',
                             str(self.root), str(self.root / 'movies'), str(self.root / 'torrents'), str(self.root),
                             repair_enabled=False)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def manager(self, kind, stage):
        scans = FakeScans(kind + ('_plan' if stage == 'preview' else '_apply'))
        manager = (RepairManager(self.config, self.store, scans) if kind == 'repair' else
                   TorrentImportManager(self.config, self.store, scans, SimpleNamespace(public=lambda: {'blocked': False})))
        return manager, scans

    def plan(self):
        return dict(id='private-plan-id', movie_id=7, tracker_id='tracker.example', movie_title='Film',
                    torrent_name='Release', tracker_domains=['tracker.example'], created_at='time', expires_at='time',
                    save_path='/data/torrents', category='Movies', tags=[],
                    torrent_backend='qbit', qui_instance_id=None,
                    files=[{'source': '/private/path', 'target': '/target', 'kind': 'video', 'sha256': 'secret-hash'}],
                    torrent_bytes=b'private-passkey', warnings=[])

    def test_success_preview_and_apply_each_emit_once_and_polling_does_not_duplicate(self):
        for kind in ('repair', 'import'):
            for stage in ('preview', 'apply'):
                with self.subTest(kind=kind, stage=stage):
                    self.store.clear_history()
                    manager, scans = self.manager(kind, stage)
                    plan = self.plan()
                    def worker(*args):
                        if stage == 'preview':
                            manager._plan = plan
                            manager._expires = time.monotonic() + 60
                        else:
                            manager._result = dict(linked_count=1, already_linked_count=2, verified=True,
                                                   stopped=(kind == 'import'))
                        return True
                    manager._run(worker, *([plan] if stage == 'apply' else []))
                    for _ in range(3):
                        manager.public()
                    history = self.store.list_history()
                    self.assertEqual(history['total'], 1)
                    item = history['items'][0]
                    self.assertEqual((item['kind'], item['status'], item['movie_id'], item['movie_title']),
                                     (kind, 'success', 7, 'Film'))
                    self.assertEqual(item['details']['stage'], stage)
                    self.assertEqual(item['details']['file_count'], 1)
                    if stage == 'apply':
                        self.assertEqual(item['details']['linked_count'], 1)
                        self.assertTrue(item['details']['verified'])
                    self.assertNotIn('private-passkey', str(history))
                    self.assertNotIn('secret-hash', str(history))
                    self.assertNotIn('/private/path', str(history))
                    self.assertFalse(scans.state['running'])
                    self.assertEqual(scans.state['phase'], 'complete')

    def test_failures_and_cancellations_persist_safe_terminal_context(self):
        for kind in ('repair', 'import'):
            for outcome in ('error', 'cancelled', 'cancel_exception', 'blocked'):
                with self.subTest(kind=kind, outcome=outcome):
                    self.store.clear_history()
                    manager, scans = self.manager(kind, 'apply')
                    def worker(*args):
                        if outcome == 'cancelled':
                            return False
                        if outcome in ('cancel_exception', 'blocked'):
                            scans.cancel.set()
                        error = ClientError('https://tracker.example/private-passkey private-key private-password')
                        if outcome == 'blocked':
                            error.blocked = True
                        raise error
                    manager._run(worker, self.plan())
                    item = self.store.list_history()['items'][0]
                    expected = 'cancelled' if outcome in ('cancelled', 'cancel_exception') else 'error'
                    self.assertEqual(item['status'], expected)
                    self.assertEqual(item['details']['stage'], 'apply')
                    self.assertEqual(item['details']['blocked'], outcome == 'blocked')
                    for secret in ('tracker.example', 'private-passkey', 'private-key', 'private-password'):
                        self.assertNotIn(secret, str(item))
                    self.assertFalse(scans.state['running'])

    def test_preview_cancel_after_worker_result_is_recorded_as_cancelled(self):
        for kind in ('repair', 'import'):
            with self.subTest(kind=kind):
                manager, scans = self.manager(kind, 'preview')
                def worker():
                    manager._plan = self.plan()
                    scans.cancel.set()
                    return True
                manager._run(worker)
                self.assertIsNone(manager._plan)
                self.assertEqual(self.store.list_history()['items'][0]['status'], 'cancelled')

    def test_history_failure_does_not_turn_success_into_operation_error(self):
        for kind in ('repair', 'import'):
            with self.subTest(kind=kind):
                manager, scans = self.manager(kind, 'apply')
                with patch.object(self.store, 'append_history', side_effect=RuntimeError('database unavailable')):
                    with self.assertLogs('linkcheck.history', level='WARNING'):
                        manager._run(lambda: True)
                self.assertEqual(scans.state['phase'], 'complete')
                self.assertFalse(scans.state['running'])
                self.assertIsNone(manager._error)

    def test_reconfigure_invalidates_plans_without_losing_blocks_or_history(self):
        identifier = self.store.append_history(dict(kind='scan', status='success'))
        for kind in ('repair', 'import'):
            with self.subTest(kind=kind):
                manager, scans = self.manager(kind, 'apply')
                scans.state['running'] = False
                manager._plan, manager._result, manager._expires = self.plan(), {'verified': True}, 123
                manager._blocked, manager._error = True, 'Existing recovery conflict'
                if kind == 'repair':
                    manager._recovery_warnings = ['Keep recovery evidence']
                changed = replace(self.config, radarr_url='http://new-radarr')
                manager.reconfigure(changed)
                self.assertIs(manager.config, changed)
                self.assertIsNone(manager._plan)
                self.assertIsNone(manager._result)
                self.assertEqual(manager._expires, 0)
                self.assertTrue(manager._blocked)
                self.assertEqual(manager._error, 'Existing recovery conflict')
                if kind == 'repair':
                    self.assertEqual(manager._recovery_warnings, ['Keep recovery evidence'])
        self.assertEqual(self.store.list_history()['items'][0]['id'], identifier)

    def test_reconfigure_during_operation_is_rejected_without_state_change(self):
        for kind in ('repair', 'import'):
            with self.subTest(kind=kind):
                manager, scans = self.manager(kind, 'apply')
                manager._plan = self.plan()
                before = manager._plan
                with self.assertRaises(ClientError):
                    manager.reconfigure(replace(self.config, radarr_url='http://new'))
                self.assertIs(manager.config, self.config)
                self.assertIs(manager._plan, before)

    def test_enabling_repair_runs_recovery_again_and_preserves_prior_block(self):
        manager, scans = self.manager('repair', 'preview')
        scans.state['running'] = False
        manager._blocked = True
        manager._recovery_warnings = ['prior']
        with patch('linkcheck.repair_manager.recover_repairs', return_value={'blocked': False, 'warnings': []}) as recovery:
            manager.reconfigure(replace(self.config, repair_enabled=True))
        recovery.assert_called_once()
        self.assertTrue(manager._blocked)
        self.assertEqual(manager._recovery_warnings, ['prior'])

    def test_enabling_import_detects_existing_journal_without_deleting_it(self):
        manager, scans = self.manager('import', 'preview')
        scans.state['running'] = False
        directory = self.root / 'imports'
        directory.mkdir()
        journal = directory / 'pending.json'
        journal.write_text('preserve journal')
        manager.reconfigure(replace(self.config, repair_enabled=True))
        self.assertTrue(manager._blocked)
        self.assertEqual(journal.read_text(), 'preserve journal')


if __name__ == '__main__':
    unittest.main()
