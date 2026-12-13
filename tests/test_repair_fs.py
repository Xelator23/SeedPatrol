import errno
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck import repair_fs
from linkcheck.repair_fs import RepairError, execute_repair, recover_repairs


class SimulatedCrash(BaseException):
    pass


class StableHashTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'payload.bin'
        self.payload = b'unchanged payload for complete hashing'
        self.path.write_bytes(self.payload)
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.identity = repair_fs._identity(self.path.stat())
        self.retry_pause = patch.object(repair_fs, '_HASH_RETRY_SECONDS', 0)
        self.retry_pause.start()
        self.addCleanup(self.retry_pause.stop)

    def touch(self):
        current = self.path.stat()
        os.utime(self.path, ns=(current.st_atime_ns, current.st_mtime_ns + 1_000_000_000))

    def verify(self, progress=None, cancel=None, retry=True):
        with repair_fs._Directory(self.path.parent) as directory:
            helper = repair_fs.hash_stable_file if retry else repair_fs._hash
            return helper(directory, self.path.name, self.identity, self.digest, cancel, progress)

    def test_strict_hash_does_not_accept_matching_bytes_with_changed_metadata(self):
        with self.assertRaises(repair_fs.UnstableFileMetadata) as error:
            self.verify(lambda *_: self.touch(), retry=False)
        self.assertIn('st_mtime_ns', error.exception.changed_fields)
        self.assertEqual(self.path.read_bytes(), self.payload)

    def test_one_timestamp_change_retries_the_entire_file_and_requires_stability(self):
        reads = []
        def progress(done, total):
            reads.append((done, total))
            if len(reads) == 1:
                self.touch()
        result = self.verify(progress)
        self.assertEqual(reads, [(len(self.payload), len(self.payload))] * 2)
        self.assertEqual(repair_fs._signature(result), repair_fs._signature(self.path.stat()))

    @unittest.skipIf(os.name == 'nt', 'POSIX ctime records hardlink metadata changes')
    def test_ctime_only_hardlink_change_retries_without_ignoring_the_guard(self):
        reads = []
        before = self.path.stat()
        def progress(*_):
            reads.append(1)
            if len(reads) == 1:
                # POSIX timestamps may share one coarse clock tick even on a
                # nanosecond-capable filesystem. Exercise an observed ctime
                # change, not an assumption about how quickly the clock moves.
                link = self.path.with_name('another-link')
                deadline = time.monotonic() + 2
                while True:
                    os.link(self.path, link)
                    if self.path.stat().st_ctime_ns != before.st_ctime_ns:
                        break
                    link.unlink()
                    self.assertLess(time.monotonic(), deadline, 'Filesystem ctime did not advance')
                    time.sleep(.01)
        self.verify(progress)
        self.assertEqual(len(reads), 2)
        self.assertEqual(self.path.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertNotEqual(self.path.stat().st_ctime_ns, before.st_ctime_ns)

    def test_repeated_timestamp_churn_is_not_accepted_after_two_full_reads(self):
        reads = []
        def progress(*_):
            reads.append(1)
            self.touch()
        with self.assertRaises(repair_fs.UnstableFileMetadata):
            self.verify(progress)
        self.assertEqual(len(reads), 2)

    def test_real_digest_mismatch_with_metadata_change_never_retries(self):
        self.path.write_bytes(b'X' * len(self.payload))
        reads = []
        def progress(*_):
            reads.append(1)
            self.touch()
        with self.assertRaises(repair_fs.RepairError) as error:
            self.verify(progress)
        self.assertNotIsInstance(error.exception, repair_fs.UnstableFileMetadata)
        self.assertEqual(len(reads), 1)

    def test_content_changed_after_first_read_is_caught_by_fresh_retry(self):
        reads = []
        def progress(*_):
            reads.append(1)
            if len(reads) == 1:
                self.path.write_bytes(b'X' * len(self.payload))
                self.touch()
        with self.assertRaisesRegex(repair_fs.RepairError, 'Dateiinhalte'):
            self.verify(progress)
        self.assertEqual(len(reads), 2)

    def test_identity_change_is_not_retryable_even_with_matching_digest(self):
        real_stat = repair_fs._Directory.stat
        calls = []
        def stat_changed(directory, name):
            value = real_stat(directory, name)
            calls.append(1)
            if len(calls) == 2:
                fields = {key: getattr(value, key) for key in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')}
                fields['st_ino'] += 1
                return SimpleNamespace(**fields)
            return value
        with patch.object(repair_fs._Directory, 'stat', stat_changed):
            with self.assertRaises(repair_fs.RepairError) as error:
                self.verify()
        self.assertNotIsInstance(error.exception, repair_fs.UnstableFileMetadata)
        self.assertEqual(len(calls), 2)

    def test_cancel_during_retry_pause_prevents_second_read(self):
        cancel = threading.Event()
        reads = []
        def progress(*_):
            reads.append(1)
            self.touch()
        with patch.object(cancel, 'wait', side_effect=lambda *_: cancel.set()):
            with self.assertRaises(repair_fs._Cancelled):
                self.verify(progress, cancel)
        self.assertEqual(len(reads), 1)


class RepairFilesystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        self.sources = self.data / 'torrents'
        self.targets = self.data / 'media' / 'movies' / 'Bangkok'
        self.config_dir = self.root / 'config'
        self.sources.mkdir(parents=True)
        self.targets.mkdir(parents=True)
        self.config_dir.mkdir()
        self.config = SimpleNamespace(data_root=str(self.data), torrent_root=str(self.sources),
            movie_root=str(self.data / 'media' / 'movies'), config_dir=str(self.config_dir), repair_enabled=True)
        self.cancel = threading.Event()
        self.progress = []
        self.source = self.sources / 'Unrelated.Torrent.Release.Name.mkv'
        self.target = self.targets / 'Bangkok (2024) - Radarr exact name.mkv'
        self.source.write_bytes(b'complete verified video payload')
        self.target.write_bytes(self.source.read_bytes())
        self.original_inode = self.target.stat().st_ino

    def tearDown(self):
        self.tmp.cleanup()

    def pair(self, source, target, kind):
        return dict(source=str(source), target=str(target), kind=kind,
            source_signature=repair_fs._signature(source.stat()),
            target_signature=repair_fs._signature(target.stat()) if target.exists() else None,
            sha256=hashlib.sha256(source.read_bytes()).hexdigest())

    def plan(self, sidecars=False):
        files = [self.pair(self.source, self.target, 'video')]
        if sidecars:
            for suffix, kind in (('.de.srt', 'subtitle'), ('.nfo', 'nfo')):
                source = self.source.with_suffix(suffix)
                target = self.target.with_suffix(suffix)
                source.write_bytes(('verified ' + kind).encode())
                if kind == 'nfo':
                    target.write_bytes(source.read_bytes())
                files.append(self.pair(source, target, kind))
        return dict(movie_id=7, tracker_id='rocket.example', files=files)

    def execute(self, plan=None, progress=None):
        return execute_repair(self.config, plan or self.plan(), progress or self.progress.append, self.cancel)

    def removal_plan(self):
        plan = self.plan(sidecars=True)
        old = self.targets / Path(plan['files'][-1]['source']).name
        old.write_bytes(b'old release NFO with deliberately different contents')
        plan['remove_files'] = [dict(kind='nfo', target=str(old),
            target_signature=repair_fs._signature(old.stat()),
            sha256=hashlib.sha256(old.read_bytes()).hexdigest(),
            replacement_target=plan['files'][-1]['target'])]
        return plan, old

    def journals(self):
        return list((self.config_dir / 'repairs').glob('*.json'))

    def assert_clean(self):
        self.assertEqual(self.journals(), [])
        self.assertEqual(list(self.targets.glob('.linkcheck-*')), [])

    def assert_original(self):
        self.assertEqual(self.target.stat().st_ino, self.original_inode)
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())
        self.assertNotEqual(self.target.stat().st_ino, self.source.stat().st_ino)

    def test_repairs_video_subtitle_and_nfo_preserving_exact_target_and_source_content(self):
        plan = self.plan(sidecars=True)
        original_sources = {item['source']: (Path(item['source']).read_bytes(), Path(item['source']).stat().st_mode)
                            for item in plan['files']}
        with patch.object(os, 'chmod', side_effect=AssertionError('Never chmod a shared source inode')):
            result = self.execute(plan)
        self.assertTrue(result['verified'])
        self.assertFalse(result['cancelled'])
        self.assertEqual(result['linked_count'], 3)
        self.assertEqual(result['already_linked_count'], 0)
        for item in plan['files']:
            source, target = Path(item['source']), Path(item['target'])
            self.assertTrue(os.path.samefile(source, target))
            self.assertGreaterEqual(target.stat().st_nlink, 2)
            self.assertEqual(source.read_bytes(), original_sources[str(source)][0])
            self.assertEqual(source.stat().st_mode, original_sources[str(source)][1])
        self.assertTrue(self.target.exists())
        commit_index = next(index for index, event in enumerate(self.progress) if event['phase'] == 'repair_commit')
        self.assertTrue(all(not event['cancellable'] for event in self.progress[commit_index:]))
        self.assert_clean()

    def test_existing_hardlink_is_noop_but_separate_movie_with_other_links_is_blocked(self):
        other = self.target.with_name('Already linked elsewhere.mkv')
        os.link(self.target, other)
        with self.assertRaisesRegex(RepairError, 'weitere Hardlinks'):
            self.execute()
        self.assert_original()
        self.assertTrue(os.path.samefile(self.target, other))
        other.unlink()
        self.target.unlink()
        os.link(self.source, self.target)
        result = self.execute()
        self.assertEqual(result['linked_count'], 0)
        self.assertEqual(result['already_linked_count'], 1)
        self.assertTrue(result['verified'])
        self.assert_clean()

    def test_conflicting_existing_sidecar_blocks_before_media_writes(self):
        plan = self.plan(sidecars=True)
        sidecar = Path(plan['files'][-1]['target'])
        sidecar.write_bytes(b'valuable different NFO')
        plan['files'][-1]['target_signature'] = repair_fs._signature(sidecar.stat())
        with patch.object(os, 'link', side_effect=AssertionError('All contents checked before linking')):
            with self.assertRaisesRegex(RepairError, 'Dateiinhalte'):
                self.execute(plan)
        self.assertEqual(sidecar.read_bytes(), b'valuable different NFO')
        self.assert_original()
        self.assert_clean()

    def test_existing_subtitle_hardlinks_are_preserved_just_like_movie_hardlinks(self):
        plan = self.plan(sidecars=True)
        subtitle = plan['files'][1]
        target = Path(subtitle['target'])
        target.write_bytes(Path(subtitle['source']).read_bytes())
        alias = target.with_name('Other tracker subtitle.srt')
        os.link(target, alias)
        subtitle['target_signature'] = repair_fs._signature(target.stat())
        with self.assertRaisesRegex(RepairError, 'weitere Hardlinks'):
            self.execute(plan)
        self.assertTrue(os.path.samefile(target, alias))
        self.assertFalse(os.path.samefile(target, subtitle['source']))
        self.assert_original()
        self.assert_clean()

    def test_changed_source_since_plan_is_rejected(self):
        plan = self.plan()
        self.source.write_bytes(b'a different torrent file')
        with self.assertRaisesRegex(RepairError, 'seit der Vorschau geändert'):
            self.execute(plan)
        self.assertEqual(self.target.stat().st_ino, self.original_inode)
        self.assertEqual(self.target.read_bytes(), b'complete verified video payload')
        self.assert_clean()

    def test_all_stages_exist_before_first_target_replace_and_failure_rolls_back(self):
        plan = self.plan(sidecars=True)
        replace = os.replace
        replacements = 0
        def fail_second(source, target, **kwargs):
            nonlocal replacements
            if str(source).endswith('.new'):
                replacements += 1
                if replacements == 1:
                    self.assertEqual(len(list(self.targets.glob('.linkcheck-*.new'))), 3)
                    self.assertEqual(len(list(self.targets.glob('.linkcheck-*.bak'))), 2)
                if replacements == 2:
                    raise OSError(errno.EIO, 'simulated atomic replace failure')
            return replace(source, target, **kwargs)
        with patch.object(os, 'replace', fail_second):
            with self.assertRaises(RepairError):
                self.execute(plan)
        self.assertEqual(replacements, 2)
        self.assert_original()
        self.assertFalse(Path(plan['files'][1]['target']).exists())
        self.assertFalse(os.path.samefile(plan['files'][2]['source'], plan['files'][2]['target']))
        self.assert_clean()

    def test_link_permission_denial_and_readonly_or_cross_device_fail_without_file_loss(self):
        for code in (errno.EACCES, errno.EROFS, errno.EXDEV):
            with self.subTest(errno=code), patch.object(os, 'link', side_effect=OSError(code, 'denied')):
                with self.assertRaises(RepairError):
                    self.execute()
            self.assert_original()
            self.assert_clean()

    def test_cancel_after_staging_restores_original_but_cancel_during_commit_finishes(self):
        link = os.link
        def cancel_after_link(*args, **kwargs):
            result = link(*args, **kwargs)
            self.cancel.set()
            return result
        with patch.object(os, 'link', cancel_after_link):
            result = self.execute()
        self.assertTrue(result['cancelled'])
        self.assertFalse(result['verified'])
        self.assertEqual(result['linked_count'], 0)
        self.assert_original()
        self.assert_clean()
        self.cancel.clear()
        def cancel_at_commit(event):
            self.progress.append(event)
            if event['phase'] == 'repair_commit':
                self.cancel.set()
        result = self.execute(progress=cancel_at_commit)
        self.assertTrue(result['cancelled'])
        self.assert_original()
        self.assert_clean()
        self.cancel.clear()
        replace = os.replace
        def late_cancel(source, target, **kwargs):
            result = replace(source, target, **kwargs)
            if str(source).endswith('.new'):
                self.cancel.set()
            return result
        with patch.object(os, 'replace', late_cancel):
            result = self.execute()
        self.assertTrue(result['verified'])
        self.assertFalse(result['cancelled'])
        self.assertTrue(os.path.samefile(self.source, self.target))
        self.assert_clean()

    def test_disabled_mode_and_paths_outside_roots_cannot_write_media(self):
        self.config.repair_enabled = False
        with self.assertRaisesRegex(RepairError, 'deaktiviert'):
            self.execute()
        self.config.repair_enabled = True
        for field, value in (('source', str(self.target)), ('target', str(self.source)),
                             ('target', str(self.targets / '..' / 'outside.mkv'))):
            plan = self.plan()
            plan['files'][0][field] = value
            with self.subTest(field=field, path=value), self.assertRaises(RepairError):
                self.execute(plan)
        self.assert_original()
        self.assert_clean()

    def _symlink(self, target, path, directory=False):
        try:
            os.symlink(target, path, target_is_directory=directory)
        except OSError:
            if os.name == 'nt':
                self.skipTest('Windows process lacks symlink privilege')
            raise

    def test_symlink_source_target_and_parent_are_rejected_without_following(self):
        source_link = self.sources / 'link.mkv'
        self._symlink(self.source, source_link)
        plan = self.plan()
        plan['files'][0]['source'] = str(source_link)
        with self.assertRaises(RepairError):
            self.execute(plan)
        source_link.unlink()
        target_link = self.targets / 'linked-target.mkv'
        self._symlink(self.target, target_link)
        plan = self.plan()
        plan['files'][0]['target'] = str(target_link)
        with self.assertRaises(RepairError):
            self.execute(plan)
        target_link.unlink()
        parent_link = self.sources / 'nested'
        self._symlink(self.source.parent, parent_link, True)
        plan = self.plan()
        plan['files'][0]['source'] = str(parent_link / self.source.name)
        with self.assertRaises(RepairError):
            self.execute(plan)
        parent_link.unlink()
        self.assert_original()
        self.assert_clean()

    def test_crash_after_first_replace_is_recovered_atomically_from_journal(self):
        plan = self.plan(sidecars=True)
        replace = os.replace
        def crash_after_replace(source, target, **kwargs):
            result = replace(source, target, **kwargs)
            if str(source).endswith('.new'):
                raise SimulatedCrash()
            return result
        with patch.object(os, 'replace', crash_after_replace), self.assertRaises(SimulatedCrash):
            self.execute(plan)
        self.assertEqual(len(self.journals()), 1)
        self.assertTrue(os.path.samefile(self.source, self.target))
        with self.assertRaisesRegex(RepairError, 'ungeklärt') as failure:
            self.execute(plan)
        self.assertTrue(failure.exception.blocked)
        recovered = recover_repairs(self.config)
        self.assertEqual(recovered, dict(recovered=1, blocked=False, warnings=[]))
        self.assert_original()
        self.assertFalse(Path(plan['files'][1]['target']).exists())
        self.assert_clean()

    def test_crash_after_commit_finishes_cleanup_without_undoing_success(self):
        with patch.object(repair_fs, '_finish', side_effect=SimulatedCrash()), self.assertRaises(SimulatedCrash):
            self.execute(self.plan(sidecars=True))
        self.assertEqual(json.loads(self.journals()[0].read_text())['state'], 'committed')
        self.assertTrue(os.path.samefile(self.source, self.target))
        result = recover_repairs(self.config)
        self.assertFalse(result['blocked'])
        self.assertEqual(result['recovered'], 1)
        self.assertTrue(os.path.samefile(self.source, self.target))
        self.assert_clean()

    def test_recovery_refuses_to_overwrite_a_newer_target_or_delete_backup(self):
        replace = os.replace
        def crash_after_replace(source, target, **kwargs):
            result = replace(source, target, **kwargs)
            if str(source).endswith('.new'):
                raise SimulatedCrash()
            return result
        with patch.object(os, 'replace', crash_after_replace), self.assertRaises(SimulatedCrash):
            self.execute()
        self.target.unlink()
        self.target.write_bytes(b'newer user file must survive')
        result = recover_repairs(self.config)
        self.assertTrue(result['blocked'])
        self.assertEqual(result['recovered'], 0)
        self.assertEqual(self.target.read_bytes(), b'newer user file must survive')
        self.assertEqual(len(self.journals()), 1)
        backups = list(self.targets.glob('.linkcheck-*.bak'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b'complete verified video payload')
        self.assertEqual(self.source.read_bytes(), b'complete verified video payload')

    def test_changed_target_during_staging_is_preserved_and_journal_blocks_more_writes(self):
        link = os.link
        def change_after_backup(source, target, **kwargs):
            result = link(source, target, **kwargs)
            if str(target).endswith('.bak'):
                self.target.unlink()
                self.target.write_bytes(b'newer external import')
            return result
        with patch.object(os, 'link', change_after_backup), self.assertRaises(RepairError) as failure:
            self.execute()
        self.assertTrue(failure.exception.blocked)
        self.assertEqual(self.target.read_bytes(), b'newer external import')
        self.assertEqual(len(self.journals()), 1)
        self.assertEqual(len(list(self.targets.glob('.linkcheck-*.bak'))), 1)
        self.assertTrue(recover_repairs(self.config)['blocked'])

    def test_invalid_or_symlinked_journal_is_not_executed(self):
        directory = self.config_dir / 'repairs'
        directory.mkdir()
        journal = directory / ('a' * 32 + '.json')
        journal.write_text('{invalid json')
        self.assertTrue(recover_repairs(self.config)['blocked'])
        self.assertTrue(journal.exists())
        self.assert_original()

    def test_committed_cleanup_failure_blocks_further_repairs_without_undoing_links(self):
        with patch.object(repair_fs, '_finish', side_effect=OSError(errno.EIO, 'cleanup failed')):
            with self.assertRaises(RepairError) as failure:
                self.execute()
        self.assertTrue(failure.exception.blocked)
        self.assertTrue(os.path.samefile(self.source, self.target))
        self.assertEqual(len(self.journals()), 1)
        self.assertEqual(len(list(self.targets.glob('.linkcheck-*.bak'))), 1)
        self.assertFalse(recover_repairs(self.config)['blocked'])
        self.assertTrue(os.path.samefile(self.source, self.target))
        self.assert_clean()

    def test_removes_only_planned_old_nfo_after_all_replacements_pass_sha(self):
        plan, old = self.removal_plan()
        unrelated = self.targets / 'Keep this other NFO.nfo'
        unrelated.write_bytes(b'not explicitly planned')
        old_bytes = old.read_bytes()
        self.assertNotEqual(plan['remove_files'][0]['sha256'], plan['files'][-1]['sha256'])
        hash_file, unlink = repair_fs._hash, repair_fs._Directory.unlink
        verified_links = set()
        def verify_hash(directory, name, *args, **kwargs):
            result = hash_file(directory, name, *args, **kwargs)
            for item in plan['files']:
                target = Path(item['target'])
                if directory.path == target.parent and name == target.name and os.path.samefile(target, item['source']):
                    verified_links.add(item['target'])
            return result
        def check_before_unlink(directory, name):
            if directory.path == old.parent and name == old.name:
                self.assertEqual(verified_links, {item['target'] for item in plan['files']})
                journal = json.loads(self.journals()[0].read_text())
                self.assertEqual(journal['version'], 2)
                self.assertEqual(journal['state'], 'committing')
                backup = old.parent / journal['remove_files'][0]['backup']
                self.assertEqual(backup.read_bytes(), old_bytes)
            return unlink(directory, name)
        with patch.object(repair_fs, '_hash', verify_hash), patch.object(repair_fs._Directory, 'unlink', check_before_unlink):
            result = self.execute(plan)
        self.assertTrue(result['verified'])
        self.assertEqual(result['removed_count'], 1)
        self.assertEqual(result['linked_count'], 3)
        self.assertFalse(old.exists())
        self.assertEqual(unrelated.read_bytes(), b'not explicitly planned')
        for item in plan['files']:
            self.assertTrue(os.path.samefile(item['source'], item['target']))
            self.assertEqual(hashlib.sha256(Path(item['source']).read_bytes()).hexdigest(), item['sha256'])
        self.assert_clean()

    def test_failure_after_old_nfo_unlink_rolls_back_its_distinct_contents_and_links(self):
        plan, old = self.removal_plan()
        old_bytes, old_inode = old.read_bytes(), old.stat().st_ino
        unlink = repair_fs._Directory.unlink
        def fail_after_unlink(directory, name):
            result = unlink(directory, name)
            if directory.path == old.parent and name == old.name:
                raise OSError(errno.EIO, 'failed after NFO unlink')
            return result
        with patch.object(repair_fs._Directory, 'unlink', fail_after_unlink), self.assertRaises(RepairError):
            self.execute(plan)
        self.assert_original()
        self.assertEqual(old.read_bytes(), old_bytes)
        self.assertEqual(old.stat().st_ino, old_inode)
        self.assertFalse(Path(plan['files'][1]['target']).exists())
        self.assertFalse(os.path.samefile(plan['files'][2]['source'], plan['files'][2]['target']))
        self.assert_clean()

    def _crash_after_old_nfo_unlink(self, plan, old):
        unlink = repair_fs._Directory.unlink
        def crash(directory, name):
            result = unlink(directory, name)
            if directory.path == old.parent and name == old.name:
                raise SimulatedCrash()
            return result
        with patch.object(repair_fs._Directory, 'unlink', crash), self.assertRaises(SimulatedCrash):
            self.execute(plan)

    def test_recovery_after_nfo_unlink_restores_old_sha_not_replacement_sha(self):
        plan, old = self.removal_plan()
        old_bytes, old_inode = old.read_bytes(), old.stat().st_ino
        self._crash_after_old_nfo_unlink(plan, old)
        self.assertFalse(old.exists())
        self.assertEqual(json.loads(self.journals()[0].read_text())['version'], 2)
        recovered = recover_repairs(self.config)
        self.assertEqual(recovered, dict(recovered=1, blocked=False, warnings=[]))
        self.assert_original()
        self.assertEqual(old.read_bytes(), old_bytes)
        self.assertEqual(old.stat().st_ino, old_inode)
        self.assertFalse(Path(plan['files'][1]['target']).exists())
        self.assert_clean()

    def test_recovery_of_committed_removal_keeps_new_nfo_and_removes_only_backup(self):
        plan, old = self.removal_plan()
        with patch.object(repair_fs, '_finish', side_effect=SimulatedCrash()), self.assertRaises(SimulatedCrash):
            self.execute(plan)
        self.assertFalse(old.exists())
        self.assertEqual(json.loads(self.journals()[0].read_text())['state'], 'committed')
        recovered = recover_repairs(self.config)
        self.assertEqual(recovered, dict(recovered=1, blocked=False, warnings=[]))
        self.assertFalse(old.exists())
        for item in plan['files']:
            self.assertTrue(os.path.samefile(item['source'], item['target']))
        self.assert_clean()

    def test_recovery_preserves_recreated_old_nfo_and_its_distinct_backup(self):
        plan, old = self.removal_plan()
        old_bytes = old.read_bytes()
        self._crash_after_old_nfo_unlink(plan, old)
        old.write_bytes(b'new user NFO must survive')
        recovered = recover_repairs(self.config)
        self.assertTrue(recovered['blocked'])
        self.assertEqual(recovered['recovered'], 0)
        self.assertEqual(old.read_bytes(), b'new user NFO must survive')
        backups = list(self.targets.glob('.linkcheck-*-remove-0.bak'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), old_bytes)
        self.assertEqual(len(self.journals()), 1)

    def test_changed_old_nfo_or_existing_other_hardlink_blocks_before_writes(self):
        plan, old = self.removal_plan()
        old.write_bytes(b'updated NFO since preview')
        with self.assertRaisesRegex(RepairError, 'seit der Vorschau geändert'):
            self.execute(plan)
        self.assert_original()
        self.assertEqual(old.read_bytes(), b'updated NFO since preview')
        self.assert_clean()
        alias = old.with_name('Other tracker NFO.nfo')
        os.link(old, alias)
        plan['remove_files'][0]['target_signature'] = repair_fs._signature(old.stat())
        with self.assertRaisesRegex(RepairError, 'weitere Hardlinks'):
            self.execute(plan)
        self.assertTrue(os.path.samefile(old, alias))
        self.assert_original()
        self.assert_clean()

    def test_old_nfo_symlink_is_never_followed_or_removed(self):
        plan, old = self.removal_plan()
        old.unlink()
        self._symlink(self.source, old)
        with self.assertRaises(RepairError):
            self.execute(plan)
        self.assertTrue(old.is_symlink())
        self.assert_original()
        self.assert_clean()

    def test_nfo_cleanup_is_limited_to_explicit_replacement_in_exact_movie_folder(self):
        plan, old = self.removal_plan()
        entry = plan['remove_files'][0]
        cases = [('kind', 'subtitle'), ('target', str(self.target)),
            ('target', str(self.targets / 'not-an-nfo.srt')),
            ('target', str(self.targets.parent / 'Other movie' / 'old.nfo')),
            ('target', plan['files'][-1]['target']),
            ('replacement_target', str(self.targets / 'Unplanned.nfo'))]
        for field, value in cases:
            invalid = dict(plan, remove_files=[dict(entry, **{field: value})])
            with self.subTest(field=field, value=value), self.assertRaises(RepairError):
                self.execute(invalid)
        self.assertTrue(old.exists())
        self.assert_original()
        self.assert_clean()

    def test_legacy_v1_journal_without_removals_remains_recoverable(self):
        with patch.object(repair_fs, '_finish', side_effect=SimulatedCrash()), self.assertRaises(SimulatedCrash):
            self.execute()
        path = self.journals()[0]
        journal = json.loads(path.read_text())
        journal['version'] = 1
        journal.pop('remove_files')
        path.write_text(json.dumps(journal))
        recovered = recover_repairs(self.config)
        self.assertEqual(recovered, dict(recovered=1, blocked=False, warnings=[]))
        self.assertTrue(os.path.samefile(self.source, self.target))
        self.assert_clean()


if __name__ == '__main__':
    unittest.main()
