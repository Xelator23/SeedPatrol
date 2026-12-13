import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck import import_recovery as recovery
from linkcheck import torrent_import_fs as fs
from linkcheck.clients import ClientError
from linkcheck.import_journal import new_import_journal


class ExistingTorrent:
    def __init__(self, journal):
        self.journal = journal
        self.calls = []
        self.started = False
        self.absent = False
        self.bad_start = False
        self.overrides = {}
        self.file_overrides = {}
        self.extra_files = []
        self.on_files = None
        self.on_trackers = None
        self.on_start = None

    def login(self):
        self.calls.append('login')

    def import_preflight(self):
        self.calls.append('preflight')

    def torrent_by_hash(self, infohash):
        self.calls.append('get')
        assert infohash == self.journal['infohash']
        if self.absent:
            return None
        result = dict(hash=infohash, name='Original.Release', save_path=self.journal['save_path'],
                      download_path='', auto_tmm=False, category='Existing category', tags='one, two',
                      state='uploading' if self.started else 'stoppedUP', progress=1,
                      amount_left=0, total_size=sum(row['length'] for row in self.journal['files'] + self.journal['missing_files']))
        result.update(self.overrides)
        return result

    def files(self, infohash):
        self.calls.append('files')
        if self.on_files:
            self.on_files()
        save = Path(self.journal['save_path'])
        result = [dict(name=Path(row['target']).relative_to(save).as_posix(), size=row['length'], progress=1, priority=1)
                  for row in self.journal['files']]
        result += [dict(name=row['relative_path'], size=row['length'], progress=1, priority=1)
                   for row in self.journal['missing_files']]
        for item in result:
            item.update(self.file_overrides.get(item['name'], {}))
        return result + self.extra_files

    def trackers(self, infohash):
        if self.on_trackers:
            self.on_trackers()
        return [{'url': 'https://tracker.example/secret/announce'}, {'url': '** [DHT] **'}]

    def start_import(self, infohash):
        assert infohash == self.journal['infohash']
        self.calls.append('start')
        if self.on_start:
            self.on_start()
        self.started = True
        if self.bad_start:
            raise ClientError('Secret upstream failure')

    def stop_import(self, infohash):
        self.calls.append('stop')
        self.started = False

    def add_torrent_stopped(self, *args):
        raise AssertionError('Recovery must never add a torrent')

    def recheck(self, *args):
        raise AssertionError('Recovery must never recheck complete data')

    def close(self):
        self.calls.append('close')


class ImportRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.movies = self.root / 'data' / 'movies'
        self.torrents = self.root / 'data' / 'torrents'
        self.config_dir = self.root / 'config'
        self.imports = self.config_dir / 'imports'
        self.save = self.torrents / 'Tracker'
        for path in (self.movies, self.save, self.imports):
            path.mkdir(parents=True)
        self.config = SimpleNamespace(data_root=str(self.root / 'data'), movie_root=str(self.movies),
            torrent_root=str(self.torrents), config_dir=str(self.config_dir), repair_enabled=True,
            torrent_backend='qui', qui_url='https://qui.example', qui_instance_id=3)
        self.plan = dict(movie_id=41, infohash='a' * 40, save_path=str(self.save))
        self.journal = new_import_journal(self.config, self.plan)
        self.journal.update(state='uncertain', phase='import_verify_final', global_blocked=False,
                            reason='Eine Datei wurde während der SHA-Prüfung verändert.')
        self.contents = {}
        for source_name, target_name, contents in (
                ('Film (2024).mkv', 'Original.Release/release.mkv', b'V' * 4096),
                ('release.nfo', 'Original.Release/release.nfo', b'original nfo')):
            source, target = self.movies / source_name, self.save / target_name
            source.write_bytes(contents)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(source, target)
            value = source.stat()
            self.contents[source] = (contents, value.st_ino)
            self.journal['files'].append(dict(source=str(source), target=str(target), identity=[value.st_dev, value.st_ino],
                sha256=hashlib.sha256(contents).hexdigest(), length=len(contents), existed=False))
        self.path = self.imports / (self.journal['id'] + '.json')
        self.write_journal()
        self.qbit = ExistingTorrent(self.journal)
        self.cancel = threading.Event()
        self.events = []
        factory = patch.object(recovery, 'QbitClient', return_value=self.qbit)
        self.factory = factory.start()
        self.addCleanup(factory.stop)
        poll = patch.object(fs, '_POLL_SECONDS', 0)
        poll.start()
        self.addCleanup(poll.stop)

    def write_journal(self):
        self.path.write_text(json.dumps(self.journal), encoding='utf-8')

    def execute(self):
        return recovery.recover_import(self.config, self.journal['id'], self.events.append, self.cancel)

    def assert_sources_preserved(self):
        for path, (contents, inode) in self.contents.items():
            self.assertEqual(path.read_bytes(), contents)
            self.assertEqual(path.stat().st_ino, inode)
        for row in self.journal['files']:
            self.assertTrue(os.path.samefile(row['source'], row['target']))

    def assert_scoped_failure(self):
        with self.assertRaises(fs.ImportError) as raised:
            self.execute()
        self.assertTrue(raised.exception.uncertain)
        self.assertTrue(raised.exception.movie_blocked)
        self.assertFalse(raised.exception.blocked)
        self.assertTrue(self.path.exists())
        return raised.exception

    def test_recovers_existing_complete_torrent_without_add_link_or_recheck(self):
        def verify_intent():
            intent = json.loads(self.path.read_text())
            self.assertEqual(intent['state'], 'start_pending')
            self.assertTrue(intent['global_blocked'])
        self.qbit.on_start = verify_intent
        with patch.object(recovery._Directory, 'link', side_effect=AssertionError('No new links')):
            result = self.execute()
        self.assertTrue(result['recovered'] and result['verified'] and result['started'] and result['complete'])
        self.assertFalse(result['already_started'])
        self.assertEqual(result['linked_count'], 0)
        self.assertEqual(result['category'], 'Existing category')
        self.assertEqual(result['tags'], ['one', 'two'])
        self.assertEqual(result['tracker_domains'], ['tracker.example'])
        self.assertEqual(result['torrent_name'], 'Original.Release')
        self.assertEqual(self.qbit.calls.count('start'), 1)
        self.assertNotIn('stop', self.qbit.calls)
        self.assertFalse(self.path.exists())
        self.assert_sources_preserved()
        self.assertTrue(any(event.get('bytes_done') for event in self.events))

    def test_already_running_is_verified_without_start_or_stop(self):
        self.qbit.started = True
        result = self.execute()
        self.assertTrue(result['already_started'])
        self.assertNotIn('start', self.qbit.calls)
        self.assertNotIn('stop', self.qbit.calls)
        self.assertFalse(self.path.exists())

    def test_recheck_timeout_receipt_can_recover_complete_stopped_or_running_torrent(self):
        for already_started in (False, True):
            with self.subTest(already_started=already_started):
                self.journal['phase'] = 'import_recheck'
                self.write_journal()
                self.qbit.started = already_started
                self.qbit.calls.clear()
                result = self.execute()
                self.assertTrue(result['recovered'])
                self.assertEqual(result['already_started'], already_started)
                self.assertEqual(self.qbit.calls.count('start'), 0 if already_started else 1)
                self.assertNotIn('stop', self.qbit.calls)
                self.assert_sources_preserved()

    def test_existing_check_is_only_observed_until_complete(self):
        self.journal['phase'] = 'import_recheck'
        poll = self.qbit.torrent_by_hash
        for already_started in (False, True):
            with self.subTest(already_started=already_started):
                self.write_journal()
                self.qbit.started = already_started
                self.qbit.calls.clear()
                self.events.clear()
                states = iter(('checkingDL', 'queuedForChecking', 'checkingResumeData', 'checkingUP'))
                def checking_then_complete(infohash):
                    result = poll(infohash)
                    result['state'] = next(states, result['state'])
                    return result
                with patch.object(self.qbit, 'torrent_by_hash', side_effect=checking_then_complete):
                    result = self.execute()
                self.assertTrue(result['recovered'])
                self.assertEqual(self.qbit.calls.count('start'), 0 if already_started else 1)
                self.assertNotIn('stop', self.qbit.calls)
                self.assertTrue(any(row['phase'] == 'import_recovery_wait' and row['cancellable'] for row in self.events))

    def test_cancel_while_existing_check_runs_preserves_receipt_and_torrent(self):
        self.journal['phase'] = 'import_recheck'
        self.write_journal()
        before = self.path.read_bytes()
        self.qbit.overrides['state'] = 'checkingDL'
        def cancel_wait(event):
            if event['phase'] == 'import_recovery_wait':
                self.cancel.set()
        result = recovery.recover_import(self.config, self.journal['id'], cancel_wait, self.cancel)
        self.assertTrue(result['cancelled'])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn('start', self.qbit.calls)
        self.assertNotIn('stop', self.qbit.calls)

    def test_existing_check_timeout_keeps_scoped_receipt_without_client_mutations(self):
        self.journal['phase'] = 'import_recheck'
        self.write_journal()
        self.qbit.overrides['state'] = 'queuedForChecking'
        ticks = [0]
        def advance(_):
            ticks[0] += 1
        with patch.object(recovery.time, 'monotonic', side_effect=lambda: ticks[0]), \
                patch.object(fs, '_CHECKING_TIMEOUT', 2), patch.object(self.cancel, 'wait', side_effect=advance):
            error = self.assert_scoped_failure()
        self.assertIn('Wartezeit', str(error))
        self.assertEqual(json.loads(self.path.read_text())['phase'], 'import_recheck')
        self.assertNotIn('start', self.qbit.calls)
        self.assertNotIn('stop', self.qbit.calls)

    def test_changed_settings_while_waiting_prevent_hashing_or_start(self):
        self.qbit.overrides['state'] = 'checkingUP'
        def change_path(event):
            self.qbit.overrides['save_path'] = str(self.torrents)
        with patch.object(fs, 'verify_import_files') as hasher:
            with self.assertRaises(fs.ImportError):
                recovery.recover_import(self.config, self.journal['id'], change_path, self.cancel)
            hasher.assert_not_called()
        self.assertNotIn('start', self.qbit.calls)
        self.assertNotIn('stop', self.qbit.calls)

    def test_recheck_receipt_still_rejects_incomplete_or_changed_linked_data(self):
        self.journal['phase'] = 'import_recheck'
        self.write_journal()
        self.qbit.file_overrides['Original.Release/release.mkv'] = {'progress': 0.99}
        self.assert_scoped_failure()
        self.qbit.file_overrides.clear()
        Path(self.journal['files'][0]['source']).write_bytes(b'X' * 4096)
        self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_recheck_receipt_allows_only_complete_independent_previously_missing_sidecars(self):
        self.journal['phase'] = 'import_recheck'
        self.journal['missing_files'] = [dict(relative_path='Original.Release/extra.srt', kind='subtitle', length=4)]
        self.write_journal()
        self.assert_scoped_failure()
        target = self.save / 'Original.Release/extra.srt'
        target.write_bytes(b'text')
        other = self.movies / 'shared.srt'
        os.link(target, other)
        self.assert_scoped_failure()
        other.unlink()
        result = self.execute()
        self.assertTrue(result['recovered'])
        self.assertEqual(self.qbit.calls.count('start'), 1)

    def test_missing_torrent_never_added(self):
        self.qbit.absent = True
        self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_incomplete_files_block_even_if_torrent_reports_100_percent(self):
        self.qbit.file_overrides['Original.Release/release.nfo'] = {'progress': 0.9}
        self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_divergent_client_manifest_or_settings_block(self):
        for override in ({'save_path': str(self.torrents)}, {'auto_tmm': True}, {'state': 'downloading'},
                         {'progress': .999, 'amount_left': 1}, {'hash': 'b' * 40}):
            with self.subTest(override=override):
                self.qbit.overrides = override
                self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_extra_or_renamed_or_wrong_length_file_blocks(self):
        self.qbit.extra_files = [dict(name='extra.nfo', size=0, progress=1, priority=1)]
        self.assert_scoped_failure()
        self.qbit.extra_files = []
        for field in ({'name': 'other.mkv'}, {'size': 1}, {'priority': 0}):
            self.qbit.file_overrides['Original.Release/release.mkv'] = field
            self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_changed_bytes_and_replaced_inode_are_not_recovered(self):
        target = Path(self.journal['files'][0]['target'])
        target.write_bytes(b'X' * self.journal['files'][0]['length'])
        self.assert_scoped_failure()
        target.unlink()
        target.write_bytes(b'V' * self.journal['files'][0]['length'])
        self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_source_disappearance_blocks_even_with_valid_target(self):
        Path(self.journal['files'][0]['source']).unlink()
        self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_post_hash_file_change_is_caught_before_start(self):
        self.qbit.on_trackers = lambda: Path(self.journal['files'][0]['source']).write_bytes(b'X' * 4096)
        self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_category_or_tags_change_after_hash_blocks_without_changing_client(self):
        self.qbit.on_trackers = lambda: self.qbit.overrides.update(category='Changed elsewhere')
        self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_changed_files_during_durable_start_intent_block_before_post(self):
        save = recovery._save
        def mutate_after_save(directory, journal):
            save(directory, journal)
            if journal['state'] == 'start_pending':
                Path(self.journal['files'][0]['source']).write_bytes(b'X' * 4096)
        with patch.object(recovery, '_save', side_effect=mutate_after_save):
            self.assert_scoped_failure()
        self.assertNotIn('start', self.qbit.calls)

    def test_error_on_already_running_does_not_stop_it(self):
        self.qbit.started = True
        Path(self.journal['files'][0]['source']).write_bytes(b'X' * 4096)
        self.assert_scoped_failure()
        self.assertNotIn('stop', self.qbit.calls)

    def test_unknown_start_is_not_retried_and_receipt_remains(self):
        self.qbit.bad_start = True
        error = self.assert_scoped_failure()
        self.assertNotIn('Secret', str(error))
        self.assertEqual(self.qbit.calls.count('start'), 1)
        self.assertEqual(self.qbit.calls.count('stop'), 1)
        self.assertEqual(json.loads(self.path.read_text())['phase'], 'import_start')
        self.assert_sources_preserved()

    def test_cancel_before_start_preserves_original_receipt(self):
        before = self.path.read_bytes()
        self.cancel.set()
        result = self.execute()
        self.assertTrue(result['cancelled'])
        self.assertFalse(result['verified'])
        self.assertEqual(self.path.read_bytes(), before)
        self.factory.assert_not_called()

    def test_cancel_during_hash_never_starts(self):
        def progress(event):
            self.events.append(event)
            if event.get('bytes_done'):
                self.cancel.set()
        before = self.path.read_bytes()
        result = recovery.recover_import(self.config, self.journal['id'], progress, self.cancel)
        self.assertTrue(result['cancelled'])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn('start', self.qbit.calls)

    def test_early_phase_and_changed_backend_are_rejected_before_io(self):
        self.journal['phase'] = 'import_add'
        self.write_journal()
        self.assert_scoped_failure()
        self.journal['phase'] = 'import_verify_final'
        self.write_journal()
        self.config.qui_instance_id = 4
        self.assert_scoped_failure()
        self.factory.assert_not_called()

    def test_legacy_and_global_receipts_remain_globally_blocked(self):
        for updates in ({'version': 1}, {'global_blocked': True}):
            original = copy.deepcopy(self.journal)
            self.journal.update(updates)
            self.write_journal()
            with self.assertRaises(fs.ImportError) as raised:
                self.execute()
            self.assertTrue(raised.exception.blocked)
            self.journal = original
        self.factory.assert_not_called()

    def test_changed_roots_are_rejected_before_client_construction(self):
        self.config.movie_root = str(self.root / 'different-movies')
        with self.assertRaises(fs.ImportError) as raised:
            self.execute()
        self.assertTrue(raised.exception.blocked)
        self.factory.assert_not_called()

    def test_receipt_changed_while_waiting_for_lock_is_rejected(self):
        fresh = copy.deepcopy(self.journal)
        fresh['infohash'] = 'c' * 40
        with patch.object(recovery, '_receipt', side_effect=[copy.deepcopy(self.journal), fresh]):
            self.assert_scoped_failure()
        self.factory.assert_not_called()

    def test_other_journal_is_preserved_and_conflicting_journal_blocks(self):
        other = copy.deepcopy(self.journal)
        other['id'] = 'b' * 32
        other['movie_id'] = 42
        other['infohash'] = 'b' * 40
        other_path = self.imports / (other['id'] + '.json')
        other_path.write_text(json.dumps(other))
        self.assert_scoped_failure()
        self.factory.assert_not_called()
        for row in other['files']:
            row['source'] += '.separate'
            row['target'] += '.separate'
            row['identity'][1] += 999
        other_path.write_text(json.dumps(other))
        before = other_path.read_bytes()
        result = self.execute()
        self.assertTrue(result['recovered'])
        self.assertEqual(other_path.read_bytes(), before)

    def test_completed_previously_missing_sidecar_must_be_present_and_unlinked(self):
        self.journal['missing_files'] = [dict(relative_path='Original.Release/extra.srt', kind='subtitle', length=4)]
        self.write_journal()
        self.assert_scoped_failure()
        target = self.save / 'Original.Release/extra.srt'
        target.write_bytes(b'text')
        result = self.execute()
        self.assertTrue(result['complete'])
        self.assertEqual(target.read_bytes(), b'text')

    def test_failure_to_persist_start_never_sends_start_and_stays_global(self):
        with patch.object(recovery, '_save', side_effect=OSError('private secret path')):
            with self.assertRaises(fs.ImportError) as raised:
                self.execute()
        self.assertTrue(raised.exception.blocked)
        self.assertNotIn('start', self.qbit.calls)
        self.assertTrue(self.path.exists())

    def test_close_failure_after_verified_start_retains_journal(self):
        with patch.object(self.qbit, 'close', side_effect=RuntimeError('Secret close failure')):
            with self.assertRaises(fs.ImportError) as raised:
                self.execute()
        self.assertTrue(raised.exception.blocked)
        self.assertNotIn('Secret', str(raised.exception))
        self.assertTrue(self.path.exists())
        self.assertEqual(self.qbit.calls.count('start'), 1)

    def test_symlink_target_is_never_followed(self):
        if os.name == 'nt':
            self.skipTest('Creating symlinks requires Windows privileges')
        target = Path(self.journal['files'][0]['target'])
        target.unlink()
        target.symlink_to(self.journal['files'][0]['source'])
        with self.assertRaises(fs.ImportError) as raised:
            self.execute()
        self.assertTrue(raised.exception.blocked)
        self.factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
