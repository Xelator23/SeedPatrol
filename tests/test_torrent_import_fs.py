import errno
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck import torrent_import_fs as fs
from linkcheck import repair_fs
from linkcheck.clients import ClientError
from linkcheck.repair_fs import _signature
from linkcheck.torrent_meta import parse_torrent


def bencode(value):
    if isinstance(value, bytes):
        return str(len(value)).encode() + b':' + value
    if isinstance(value, int):
        return b'i' + str(value).encode() + b'e'
    if isinstance(value, list):
        return b'l' + b''.join(map(bencode, value)) + b'e'
    return b'd' + b''.join(bencode(key) + bencode(value[key]) for key in sorted(value)) + b'e'


class FakeQbit:
    def __init__(self, plan):
        self.plan = plan
        self.added = False
        self.calls = []
        self.bad_add = False
        self.bad_state = None
        self.bad_files = False
        self.preflight_error = False
        self.duplicate = False
        self.duplicate_on_second = False
        self.lookups = 0
        self.on_add = None
        self.add_states = []
        self.recheck_states = ['checkingUP']
        self.recheck_queue = []
        self.started = False
        self.bad_start = False
        self.start_state = None
        self.on_start = None
        self.file_overrides = {}
        self.after_start_fields = {}
        self.after_start_files = {}

    def login(self):
        self.calls.append('login')

    def import_preflight(self):
        self.calls.append('preflight')
        if self.preflight_error:
            raise ClientError('Unsafe preferences')

    def import_options(self):
        return dict(categories=[dict(name='Movies', save_path='/unrelated/category/default')], tags=['checked'])

    def torrent_by_hash(self, infohash):
        self.lookups += 1
        if not (self.added or self.duplicate or (self.duplicate_on_second and self.lookups > 1)):
            return None
        missing = self.plan.get('missing_files', [])
        total = sum(item['length'] for item in self.plan['files'] + missing)
        left = sum(item['length'] for item in missing)
        state = (self.add_states.pop(0) if self.added and self.add_states else
                 self.recheck_queue.pop(0) if self.recheck_queue else
                 self.start_state or ('downloading' if left else 'uploading') if self.started else
                 self.bad_state or ('stoppedDL' if left else 'stoppedUP'))
        if state is None:
            return None
        result = dict(hash=infohash, state=state, save_path=self.plan['save_path'],
                    download_path='', auto_tmm=False, category='Movies', tags='checked',
                    progress=(total-left)/total, amount_left=left, total_size=total)
        if self.started:
            result.update(self.after_start_fields)
        return result

    def add_torrent_stopped(self, data, save_path, category, tags):
        self.calls.append('add')
        self.added = True
        for item in self.plan['files']:
            assert os.path.samefile(item['source'], item['target'])
        assert data == self.plan['torrent_bytes']
        assert save_path == self.plan['save_path']
        assert category == 'Movies' and tags == ['checked']
        if self.on_add:
            self.on_add()
        if self.bad_add:
            raise ClientError('A secret-bearing upstream timeout must not be forwarded')

    def recheck(self, infohash):
        assert not self.add_states, 'Must confirm the stopped add before requesting recheck'
        self.calls.append('recheck')
        self.recheck_queue = list(self.recheck_states)

    def start_import(self, infohash):
        assert infohash == self.plan['infohash']
        self.calls.append('start')
        assert not self.recheck_queue, 'The observed recheck must finish before start'
        if self.on_start:
            self.on_start()
        self.started = True
        if self.bad_start:
            raise ClientError('Secret-bearing unknown start response')

    def files(self, infohash):
        result = [dict(name=item['relative_path'], size=item['length'], progress=(0.5 if self.bad_files else 1), priority=1)
                  for item in self.plan['files']]
        result.extend(dict(name=item['relative_path'], size=item['length'], progress=0, priority=1)
                      for item in self.plan.get('missing_files', []))
        for item in result:
            item.update(self.file_overrides.get(item['name'], {}))
            if self.started:
                item.update(self.after_start_files.get(item['name'], {}))
        return result

    def stop_import(self, infohash):
        self.calls.append('stop')

    def trackers(self, infohash):
        return [{'url': 'https://tracker.example/private/passkey'}, {'url': 'https://unrelated.example/private/secret'}]

    def close(self):
        self.calls.append('close')


class RecheckWaitTests(unittest.TestCase):
    """Clock-driven polling tests without filesystem writes or real waits."""

    def setUp(self):
        self.plan = dict(infohash='a' * 40, save_path=str(Path.cwd() / 'test-torrent-root'),
                         category='Movies', tags=['checked'],
                         files=[dict(relative_path='Film.mkv', length=100, identity=[1, 2])])
        self.qbit = FakeQbit(self.plan)
        self.qbit.added = True
        self.now = 0
        self.events = []
        clock = patch.object(fs.time, 'monotonic', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        wait = patch.object(threading.Event, 'wait', side_effect=self.advance)
        wait.start()
        self.addCleanup(wait.stop)

    def advance(self, *_):
        self.now += 30

    def verify(self):
        return fs._wait_verified(self.qbit, self.plan, self.plan['files'], self.events.append)

    def test_checking_longer_than_two_minutes_can_finish_normally(self):
        self.qbit.recheck_queue = ['checkingUP'] * 10 + ['stoppedUP', 'stoppedUP']
        self.verify()
        self.assertEqual(self.now, 330)
        self.assertTrue(all(event['cancellable'] is False for event in self.events))
        self.assertNotIn('start', self.qbit.calls)

    def test_queued_check_then_long_check_can_finish(self):
        self.qbit.recheck_queue = ['queuedForChecking'] * 8 + ['checkingDL'] * 4 + ['stoppedUP', 'stoppedUP']
        self.verify()
        self.assertEqual(self.now, 390)

    def test_initial_add_check_is_also_allowed_longer_than_two_minutes(self):
        self.qbit.add_states = ['checkingResumeData'] * 5 + ['queuedForChecking'] * 5 + ['stoppedUP']
        fs._wait_added(self.qbit, self.plan, self.events.append)
        self.assertEqual(self.now, 300)
        self.assertNotIn('recheck', self.qbit.calls)

    def test_continuous_checking_or_queue_cannot_extend_absolute_maximum(self):
        for state in ('checkingUP', 'queuedForChecking'):
            for added in (False, True):
                with self.subTest(state=state, initial_add=added):
                    self.now = 0
                    self.qbit.bad_state = state
                    with self.assertRaisesRegex(fs.ImportError, '30 Minuten'):
                        if added:
                            fs._wait_added(self.qbit, self.plan, self.events.append)
                        else:
                            self.verify()
                    self.assertEqual(self.now, fs._CHECKING_TIMEOUT)
        self.assertNotIn('start', self.qbit.calls)
        self.assertNotIn('recheck', self.qbit.calls)

    def test_never_observed_checking_keeps_short_timeout_despite_100_percent(self):
        with self.assertRaisesRegex(fs.ImportError, 'keinen sichtbaren Prüfzustand'):
            self.verify()
        self.assertEqual(self.now, fs._RECHECK_TIMEOUT)

    def test_absent_initial_add_keeps_short_timeout(self):
        self.qbit.added = False
        with self.assertRaises(fs.ImportError):
            fs._wait_added(self.qbit, self.plan, self.events.append)
        self.assertEqual(self.now, fs._RECHECK_TIMEOUT)

    def test_incomplete_stopped_state_after_checking_gets_only_short_grace(self):
        self.qbit.recheck_queue = ['checkingUP'] * 10
        self.qbit.bad_files = True
        with self.assertRaises(fs.ImportError):
            self.verify()
        self.assertEqual(self.now, 300 + fs._RECHECK_TIMEOUT)


class TorrentImportFilesystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.movie_root = self.root / 'data' / 'movies'
        self.movies = self.movie_root / 'Radarr Film (2024)'
        self.torrents = self.root / 'data' / 'torrents'
        self.config_dir = self.root / 'config'
        for path in (self.movies, self.torrents, self.config_dir):
            path.mkdir(parents=True)
        self.config = SimpleNamespace(data_root=str(self.root / 'data'), movie_root=str(self.movie_root),
            torrent_root=str(self.torrents), config_dir=str(self.config_dir), repair_enabled=True)
        self.save = self.torrents / 'explicit' / 'chosen'
        self.cancel = threading.Event()
        self.progress = []
        contents = [b'video contents crossing torrent boundaries', b'subtitle contents', b'different NFO contents']
        relative = ['Original.Release/release.mkv', 'Original.Release/Subs/release.de.srt', 'Original.Release/release.nfo']
        sources = ['Radarr exact name.mkv', 'Radarr exact name.de.srt', 'release.nfo']
        files = []
        for name, rel, content, kind in zip(sources, relative, contents, ('video', 'subtitle', 'nfo')):
            source = self.movies / name
            source.write_bytes(content)
            files.append(dict(source=str(source), target=str(self.save.joinpath(*rel.split('/'))),
                relative_path=rel, length=len(content), kind=kind, source_signature=_signature(source.stat()),
                sha256=hashlib.sha256(content).hexdigest(), already_linked=False))
        all_bytes = b''.join(contents)
        info = {b'name': b'Original.Release', b'piece length': 16,
                b'pieces': b''.join(hashlib.sha1(all_bytes[index:index + 16]).digest() for index in range(0, len(all_bytes), 16)),
                b'files': [{b'length': len(content), b'path': [part.encode() for part in rel.split('/')[1:]]}
                           for rel, content in zip(relative, contents)]}
        data = bencode({b'announce': b'https://tracker.example/private/passkey', b'info': info})
        metadata = parse_torrent(data)
        self.plan = dict(movie_id=1, movie_title='Radarr Film', torrent_name=metadata['name'],
            infohash=metadata['infohash'], tracker_domains=metadata['tracker_domains'], save_path=str(self.save),
            category='Movies', tags=['checked'], torrent_bytes=data, files=files, warnings=[])
        self.originals = {item['source']: (Path(item['source']).read_bytes(), Path(item['source']).stat().st_ino)
                          for item in files}
        self.qbit = FakeQbit(self.plan)
        self.factory = patch.object(fs, 'QbitClient', return_value=self.qbit)
        self.factory.start()
        self.addCleanup(self.factory.stop)
        self.poll = patch.object(fs, '_POLL_SECONDS', 0)
        self.poll.start()
        self.addCleanup(self.poll.stop)

    def execute(self, progress=None):
        return fs.execute_import(self.config, self.plan, progress or self.progress.append, self.cancel)

    def journals(self):
        return list((self.config_dir / 'imports').glob('*.json'))

    def assert_sources_preserved(self):
        for path, (content, inode) in self.originals.items():
            self.assertEqual(Path(path).read_bytes(), content)
            self.assertEqual(Path(path).stat().st_ino, inode)

    def assert_links(self):
        for item in self.plan['files']:
            self.assertTrue(os.path.samefile(item['source'], item['target']))

    def missing_nfo_plan(self, kind='nfo'):
        missing = self.plan['files'].pop()
        Path(missing['source']).unlink()
        relative = missing['relative_path'] if kind == 'nfo' else 'Original.Release/missing.fr.srt'
        self.plan['missing_files'] = [dict(relative_path=relative, length=missing['length'], kind=kind)]
        contents = [b'v' * 4096, b's' * 16]
        for item, content in zip(self.plan['files'], contents):
            source = Path(item['source'])
            source.write_bytes(content)
            item.update(length=len(content), source_signature=_signature(source.stat()), sha256=hashlib.sha256(content).hexdigest())
        all_bytes = b''.join(contents) + b'n' * missing['length']
        original_files = self.plan['files'] + self.plan['missing_files']
        info = {b'name': b'Original.Release', b'piece length': 16,
                b'pieces': b''.join(hashlib.sha1(all_bytes[index:index + 16]).digest() for index in range(0, len(all_bytes), 16)),
                b'files': [{b'length': item['length'], b'path': [part.encode() for part in item['relative_path'].split('/')[1:]]}
                           for item in original_files]}
        data = bencode({b'announce': b'https://tracker.example/private/passkey', b'info': info})
        self.plan.update(torrent_bytes=data, infohash=parse_torrent(data)['infohash'])
        self.originals = {item['source']: (Path(item['source']).read_bytes(), Path(item['source']).stat().st_ino)
                          for item in self.plan['files']}

    def test_original_structure_real_pieces_hardlinks_and_verified_start_success(self):
        result = self.execute()
        self.assertTrue(result['verified'])
        self.assertFalse(result['stopped'])
        self.assertTrue(result['started'])
        self.assertTrue(result['complete'])
        self.assertFalse(result['cancelled'])
        self.assertEqual(result['linked_count'], 3)
        self.assertEqual(result['tracker_domains'], ['tracker.example'])
        self.assertEqual(result['save_path'], str(self.save))
        self.assert_links()
        self.assert_sources_preserved()
        self.assertEqual(self.journals(), [])
        self.assertEqual(self.qbit.calls, ['login', 'preflight', 'add', 'recheck', 'start', 'close'])
        index = next(index for index, event in enumerate(self.progress) if event['phase'] == 'import_add')
        self.assertTrue(all(event.get('cancellable') is False for event in self.progress[index:]))

    def test_final_sha_retries_one_metadata_change_without_readding_or_rechecking(self):
        original_hash = repair_fs._hash
        final_passes = []
        def hash_with_late_timestamp(directory, name, identity, digest, cancel=None, progress=None):
            if 'recheck' in self.qbit.calls and name == 'release.mkv':
                final_passes.append(1)
                if len(final_passes) == 1:
                    def touch(*_):
                        source = Path(self.plan['files'][0]['source'])
                        st = source.stat()
                        os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
                    progress = touch
            return original_hash(directory, name, identity, digest, cancel, progress)
        with patch.object(repair_fs, '_hash', hash_with_late_timestamp), patch.object(repair_fs, '_HASH_RETRY_SECONDS', 0):
            result = self.execute()
        self.assertTrue(result['started'])
        self.assertEqual(len(final_passes), 2)
        self.assertEqual(self.qbit.calls.count('add'), 1)
        self.assertEqual(self.qbit.calls.count('recheck'), 1)
        self.assertEqual(self.qbit.calls.count('start'), 1)
        self.assert_links()
        self.assert_sources_preserved()
        self.assertEqual(self.journals(), [])

    def test_shared_verifier_emits_dictionary_progress_and_honors_cancel(self):
        self.execute()
        rows = [dict(item, identity=repair_fs._identity(Path(item['source']).stat()))
                for item in self.plan['files']]
        events = []
        def progress(event):
            self.assertIsInstance(event, dict)
            self.assertEqual(event['phase'], 'import_verify_final')
            self.assertTrue(event['cancellable'])
            self.assertEqual(event['total'], len(rows))
            events.append(event)
        evidence = fs.verify_import_files(rows, progress=progress)
        fs.guard_verified_import_files(evidence)
        self.assertEqual(events[-1]['current'], len(rows))
        self.assertTrue(any(event['bytes_done'] > 0 for event in events))
        cancel = threading.Event()
        def cancel_on_progress(event):
            if event['bytes_done'] > 0:
                cancel.set()
        with self.assertRaises(repair_fs._Cancelled):
            fs.verify_import_files(rows, cancel=cancel, progress=cancel_on_progress)
        self.assertEqual(self.qbit.calls.count('start'), 1)

    def test_repeated_final_metadata_changes_preserve_journal_and_never_start(self):
        original_hash = repair_fs._hash
        final_passes = []
        def hash_with_churn(directory, name, identity, digest, cancel=None, progress=None):
            if 'recheck' in self.qbit.calls and name == 'release.mkv':
                final_passes.append(1)
                def touch(*_):
                    source = Path(self.plan['files'][0]['source'])
                    st = source.stat()
                    os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
                progress = touch
            return original_hash(directory, name, identity, digest, cancel, progress)
        with patch.object(repair_fs, '_hash', hash_with_churn), patch.object(repair_fs, '_HASH_RETRY_SECONDS', 0):
            with self.assertRaises(fs.ImportError) as error:
                self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertEqual(len(final_passes), 2)
        self.assertNotIn('start', self.qbit.calls)
        self.assertEqual(self.qbit.calls.count('add'), 1)
        self.assertEqual(self.qbit.calls.count('stop'), 1)
        self.assertEqual(json.loads(self.journals()[0].read_text())['phase'], 'import_verify_final')
        self.assert_links()
        self.assert_sources_preserved()

    def test_earlier_verified_file_change_during_later_hash_blocks_start(self):
        original_hash = repair_fs._hash
        changed = []
        def hash_with_earlier_change(directory, name, identity, digest, cancel=None, progress=None):
            checked = original_hash(directory, name, identity, digest, cancel, progress)
            if 'recheck' in self.qbit.calls and name == 'release.de.srt':
                source = Path(self.plan['files'][0]['source'])
                st = source.stat()
                os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
                changed.append(1)
            return checked
        with patch.object(repair_fs, '_hash', hash_with_earlier_change):
            with self.assertRaisesRegex(fs.ImportError, 'anschließend verändert'):
                self.execute()
        self.assertEqual(changed, [1])
        self.assertNotIn('start', self.qbit.calls)
        self.assert_links()
        self.assertEqual(len(self.journals()), 1)

    def test_file_change_after_final_hash_during_network_read_blocks_start(self):
        original_trackers = self.qbit.trackers
        def trackers_with_changed_file(infohash):
            source = Path(self.plan['files'][0]['source'])
            st = source.stat()
            os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
            return original_trackers(infohash)
        self.qbit.trackers = trackers_with_changed_file
        with self.assertRaisesRegex(fs.ImportError, 'anschließend verändert'):
            self.execute()
        self.assertNotIn('start', self.qbit.calls)
        self.assert_links()
        self.assertEqual(len(self.journals()), 1)

    def test_existing_identical_hardlinks_are_reused_without_replacement(self):
        for item in self.plan['files']:
            target, source = Path(item['target']), Path(item['source'])
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(source, target)
            item.update(already_linked=True, source_signature=_signature(source.stat()))
        result = self.execute()
        self.assertEqual(result['already_linked_count'], 3)
        self.assertEqual(result['linked_count'], 0)
        self.assert_links()
        self.assert_sources_preserved()

    def test_initial_add_check_finishes_stopped_before_explicit_recheck(self):
        self.qbit.add_states = ['checkingResumeData', 'queuedForChecking', 'checkingUP', 'stoppedDL']
        result = self.execute()
        self.assertTrue(result['verified'])
        self.assertEqual(self.qbit.calls.count('recheck'), 1)
        self.assertNotIn('stop', self.qbit.calls)
        self.assert_links()
        self.assert_sources_preserved()

    def test_start_requires_observed_recheck_and_durable_intent_and_targets_only_own_hash(self):
        self.qbit.recheck_states = ['stoppedUP', 'stoppedUP', None, 'checkingUP', 'stoppedUP', 'stoppedUP']
        def verify_start_boundary():
            self.assertEqual(self.qbit.recheck_queue, [])
            self.assertEqual(json.loads(self.journals()[0].read_text())['state'], 'start_pending')
            self.assert_links()
            self.assert_sources_preserved()
        self.qbit.on_start = verify_start_boundary
        self.qbit.start_state = 'queuedUP'
        result = self.execute()
        self.assertTrue(result['started'])
        self.assertTrue(result['complete'])
        self.assertEqual(result['progress'], 1.0)
        self.assertEqual(self.qbit.calls.count('start'), 1)

    def test_permanently_stale_100_percent_never_starts(self):
        self.qbit.recheck_states = []
        with patch.object(fs, '_RECHECK_TIMEOUT', .01), self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertNotIn('start', self.qbit.calls)
        self.assertEqual(self.qbit.calls.count('stop'), 1)
        self.assert_links()
        self.assertEqual(len(self.journals()), 1)

    def test_unknown_start_result_is_not_retried_and_preserves_links_for_manual_check(self):
        self.qbit.bad_start = True
        with self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertNotIn('Secret', str(error.exception))
        self.assertEqual(self.qbit.calls.count('start'), 1)
        self.assertEqual(self.qbit.calls.count('stop'), 1)
        self.assertEqual(json.loads(self.journals()[0].read_text())['state'], 'uncertain')
        self.assert_links()
        self.assert_sources_preserved()

    def test_full_torrent_reported_downloading_after_start_is_stopped_and_never_retried(self):
        self.qbit.start_state = 'downloading'
        with self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertEqual(self.qbit.calls.count('start'), 1)
        self.assertEqual(self.qbit.calls.count('stop'), 1)
        self.assert_links()
        self.assertEqual(len(self.journals()), 1)

    def test_missing_nfo_only_can_start_above_99_percent_without_linking_absent_data(self):
        self.missing_nfo_plan()
        result = self.execute()
        self.assertTrue(result['verified'])
        self.assertTrue(result['started'])
        self.assertFalse(result['stopped'])
        self.assertFalse(result['complete'])
        self.assertGreaterEqual(result['progress'], .99)
        self.assertLess(result['progress'], 1)
        self.assertEqual(result['missing_nfo_count'], 1)
        self.assertEqual(result['linked_count'], 2)
        self.assertFalse((self.save / self.plan['missing_files'][0]['relative_path']).exists())
        self.assertEqual(self.qbit.calls.count('start'), 1)
        self.assertNotIn('stop', self.qbit.calls)
        self.assert_links()
        self.assert_sources_preserved()

    def test_missing_nfo_does_not_allow_incomplete_hardlinked_video_after_start(self):
        self.missing_nfo_plan()
        video = self.plan['files'][0]['relative_path']
        self.qbit.after_start_files[video] = {'progress': .999}
        with self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertEqual(self.qbit.calls.count('start'), 1)
        self.assertEqual(self.qbit.calls.count('stop'), 1)
        self.assert_links()
        self.assert_sources_preserved()

    def test_missing_subtitle_only_can_download_after_verified_film_and_99_percent(self):
        self.missing_nfo_plan(kind='subtitle')
        result = self.execute()
        self.assertTrue(result['started'])
        self.assertFalse(result['complete'])
        self.assertEqual(result['missing_nfo_count'], 0)
        self.assertEqual(result['missing_subtitle_count'], 1)
        self.assertFalse((self.save / self.plan['missing_files'][0]['relative_path']).exists())
        self.assertEqual(result['linked_count'], 2)
        self.assert_links()
        self.assert_sources_preserved()

    def test_missing_sidecar_replaced_by_hardlink_before_start_is_never_downloaded(self):
        self.missing_nfo_plan()
        target = self.save / self.plan['missing_files'][0]['relative_path']
        source = self.plan['files'][0]['source']
        def intervene(event):
            if event['phase'] == 'import_start':
                os.link(source, target)
        with self.assertRaises(fs.ImportError) as error:
            self.execute(intervene)
        self.assertTrue(error.exception.uncertain)
        self.assertNotIn('start', self.qbit.calls)
        self.assertEqual(self.qbit.calls.count('stop'), 1)
        self.assertTrue(os.path.samefile(source, target))
        self.assert_sources_preserved()

    def test_missing_sidecar_hardlink_inserted_during_start_is_preserved_and_stopped(self):
        self.missing_nfo_plan(kind='subtitle')
        target = self.save / self.plan['missing_files'][0]['relative_path']
        source = self.plan['files'][0]['source']
        self.qbit.on_start = lambda: os.link(source, target)
        with self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertEqual(self.qbit.calls.count('start'), 1)
        self.assertEqual(self.qbit.calls.count('stop'), 1)
        self.assertTrue(os.path.samefile(source, target))
        self.assert_sources_preserved()

    def test_missing_nfo_threshold_rejects_bad_progress_left_and_existing_sidecars(self):
        self.missing_nfo_plan()
        missing, entries = self.plan['missing_files'], self.plan['files']
        self.qbit.added = True
        torrent = self.qbit.torrent_by_hash(self.plan['infohash'])
        files = self.qbit.files(self.plan['infohash'])
        self.assertIsNotNone(fs._checked_state(torrent, files, entries, missing))
        for fields in ({'progress': .989}, {'progress': True}, {'progress': float('nan')},
                       {'amount_left': True}, {'amount_left': 100}, {'amount_left': 0}, {'total_size': 1}):
            with self.subTest(fields=fields):
                self.assertIsNone(fs._checked_state(dict(torrent, **fields), files, entries, missing))
        for index in (0, 1):
            for fields in ({'progress': .999}, {'priority': 0}, {'progress': True}):
                changed = [dict(row) for row in files]
                changed[index].update(fields)
                with self.subTest(index=index, fields=fields):
                    self.assertIsNone(fs._checked_state(torrent, changed, entries, missing))

    def test_unconfirmed_stopped_add_never_rechecks_and_preserves_links(self):
        self.qbit.bad_state = 'checkingUP'
        with patch.object(fs, '_RECHECK_TIMEOUT', .01), patch.object(fs, '_CHECKING_TIMEOUT', .01), \
                self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertNotIn('recheck', self.qbit.calls)
        self.assertIn('stop', self.qbit.calls)
        self.assert_links()
        self.assert_sources_preserved()
        self.assertEqual(len(self.journals()), 1)

    def test_initial_add_check_becoming_active_never_rechecks(self):
        self.qbit.add_states = ['checkingResumeData', 'downloading']
        with self.assertRaises(fs.ImportError):
            self.execute()
        self.assertNotIn('recheck', self.qbit.calls)
        self.assertIn('stop', self.qbit.calls)
        self.assert_links()
        self.assert_sources_preserved()

    def test_different_existing_target_is_never_overwritten_or_submitted(self):
        target = Path(self.plan['files'][-1]['target'])
        target.parent.mkdir(parents=True)
        target.write_bytes(b'valuable different NFO')
        with self.assertRaises(ClientError):
            self.execute()
        self.assertEqual(target.read_bytes(), b'valuable different NFO')
        self.assertNotIn('add', self.qbit.calls)
        self.assertFalse(Path(self.plan['files'][0]['target']).exists())
        self.assertEqual(self.journals(), [])
        self.assert_sources_preserved()

    def test_changed_source_and_false_piece_metadata_fail_before_creating_links(self):
        self.plan['files'][0]['source_signature'] = 'stale'
        with self.assertRaises(ClientError):
            self.execute()
        self.assertFalse(self.save.exists())
        self.assertNotIn('add', self.qbit.calls)
        self.assert_sources_preserved()

    def test_link_failure_rolls_back_only_own_links_and_new_empty_directories(self):
        link = os.link
        count = 0
        def fail_second(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError(errno.EXDEV, 'no hardlinks here')
            return link(*args, **kwargs)
        with patch.object(os, 'link', fail_second), self.assertRaises(ClientError):
            self.execute()
        self.assertFalse((self.torrents / 'explicit').exists())
        self.assertEqual(self.journals(), [])
        self.assertNotIn('add', self.qbit.calls)
        self.assert_sources_preserved()

    def test_destination_becoming_readonly_after_plan_blocks_before_client_journal_and_hash(self):
        with patch.object(os, 'statvfs', create=True, return_value=SimpleNamespace(f_flag=0)):
            self.assertTrue(fs.verify_import_plan(self.config, self.plan, self.progress.append, self.cancel))
        with patch.object(os, 'statvfs', create=True, return_value=SimpleNamespace(f_flag=1)), \
                patch.object(fs, 'QbitClient') as client, patch.object(fs, '_journal_directory') as journal, \
                patch.object(fs, 'verify_import_plan') as verify:
            with self.assertRaises(ClientError) as error:
                self.execute()
        self.assertIn('schreibgeschützt', str(error.exception))
        self.assertIn('Read/Write', str(error.exception))
        client.assert_not_called()
        journal.assert_not_called()
        verify.assert_not_called()
        self.assertFalse((self.config_dir / 'imports').exists())
        self.assertFalse(self.save.exists())
        self.assert_sources_preserved()

    def test_late_readonly_link_error_rolls_back_and_names_mount_without_leaking_path(self):
        original_link, count = os.link, 0
        def fail_second(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError(errno.EROFS, 'api_key=private-error-secret', '/private/password=hidden-path')
            return original_link(*args, **kwargs)
        with patch.object(os, 'statvfs', create=True, return_value=SimpleNamespace(f_flag=0)), \
                patch.object(os, 'link', side_effect=fail_second), self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertEqual(count, 2)
        message = str(error.exception)
        self.assertIn('Read/Write', message)
        self.assertNotIn('private-error-secret', message)
        self.assertNotIn('hidden-path', message)
        self.assertFalse((self.torrents / 'explicit').exists())
        self.assertEqual(self.journals(), [])
        self.assertNotIn('add', self.qbit.calls)
        self.assertFalse(error.exception.uncertain)
        self.assert_sources_preserved()

    def test_other_oserror_reports_only_errno_name_without_raw_message_or_filename(self):
        injected = OSError(errno.EACCES, 'password=raw-error-secret', '/private/token=hidden-filename')
        with patch.object(os, 'statvfs', create=True, return_value=SimpleNamespace(f_flag=0)), \
                patch.object(fs._Directory, 'link', side_effect=injected), self.assertRaises(fs.ImportError) as error:
            self.execute()
        message = str(error.exception)
        self.assertIn('EACCES', message)
        self.assertNotIn('raw-error-secret', message)
        self.assertNotIn('hidden-filename', message)
        self.assertEqual(self.journals(), [])
        self.assertFalse((self.torrents / 'explicit').exists())
        self.assertNotIn('add', self.qbit.calls)
        self.assert_sources_preserved()

    def test_cancel_at_locked_add_boundary_rolls_back_but_late_cancel_finishes(self):
        def cancel(event):
            self.progress.append(event)
            if event['phase'] == 'import_add':
                self.cancel.set()
        result = self.execute(cancel)
        self.assertTrue(result['cancelled'])
        self.assertFalse(self.save.exists())
        self.assertNotIn('add', self.qbit.calls)
        self.assertEqual(self.journals(), [])
        self.cancel.clear()
        # Own link/unlink operations changed ctime; preparing again refreshes it.
        for item in self.plan['files']:
            item['source_signature'] = _signature(Path(item['source']).stat())
        self.qbit.on_add = self.cancel.set
        result = self.execute()
        self.assertTrue(result['verified'])
        self.assertFalse(result['cancelled'])
        self.assert_links()

    def test_unknown_add_result_keeps_links_journal_and_attempts_only_stop(self):
        self.qbit.bad_add = True
        with self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertFalse(error.exception.blocked)
        self.assertTrue(error.exception.movie_blocked)
        self.assertTrue(error.exception.safe_to_continue)
        self.assertNotIn('secret', str(error.exception))
        self.assertIn('stop', self.qbit.calls)
        self.assertNotIn('recheck', self.qbit.calls)
        self.assert_links()
        self.assert_sources_preserved()
        self.assertEqual(json.loads(self.journals()[0].read_text())['state'], 'uncertain')

    def test_partial_file_even_with_global_100_percent_never_succeeds_or_resumes(self):
        self.qbit.bad_files = True
        with patch.object(fs, '_RECHECK_TIMEOUT', .01), self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertIn('stop', self.qbit.calls)
        self.assertNotIn('start', self.qbit.calls)
        self.assert_links()
        self.assertEqual(len(self.journals()), 1)

    def test_unexpected_active_qbit_state_stops_and_preserves_links(self):
        self.qbit.bad_state = 'downloading'
        with self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertIn('stop', self.qbit.calls)
        self.assert_links()
        self.assert_sources_preserved()

    def test_existing_torrent_and_unsafe_qbit_preferences_block_before_media_writes(self):
        for flag in ('duplicate', 'preflight_error'):
            setattr(self.qbit, flag, True)
            with self.subTest(flag=flag), self.assertRaises(ClientError):
                self.execute()
            setattr(self.qbit, flag, False)
            self.assertFalse(self.save.exists())
            self.assertNotIn('add', self.qbit.calls)
            self.assertNotIn('start', self.qbit.calls)
            self.assertEqual(self.journals(), [])

    def test_external_add_during_preparation_keeps_links_without_touching_that_torrent(self):
        self.qbit.duplicate_on_second = True
        with self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertNotIn('add', self.qbit.calls)
        self.assertNotIn('stop', self.qbit.calls)
        self.assertNotIn('start', self.qbit.calls)
        self.assert_links()
        self.assertEqual(len(self.journals()), 1)

    def test_changed_new_link_is_preserved_instead_of_deleted_during_rollback(self):
        def mutate(event):
            if event['phase'] == 'import_link' and event['current'] == 1:
                path = Path(self.plan['files'][0]['target'])
                path.unlink()
                path.write_bytes(b'new user data')
                self.cancel.set()
        with self.assertRaises(fs.ImportError) as error:
            self.execute(mutate)
        self.assertTrue(error.exception.uncertain)
        self.assertEqual(Path(self.plan['files'][0]['target']).read_bytes(), b'new user data')
        self.assert_sources_preserved()
        self.assertNotIn('add', self.qbit.calls)
        self.assertEqual(len(self.journals()), 1)

    def test_pending_journal_blocks_new_import_without_qbit_changes(self):
        imports = self.config_dir / 'imports'
        imports.mkdir()
        (imports / 'old.json').write_text('{}')
        with self.assertRaises(fs.ImportError) as error:
            self.execute()
        self.assertTrue(error.exception.uncertain)
        self.assertEqual(self.qbit.calls, ['close'])
        self.assertFalse(self.save.exists())

    def test_target_parent_symlink_is_rejected(self):
        try:
            os.symlink(self.movies, self.torrents / 'explicit', target_is_directory=True)
        except OSError:
            if os.name == 'nt':
                self.skipTest('Windows process lacks symlink privilege')
            raise
        with self.assertRaises(ClientError):
            self.execute()
        self.assertNotIn('add', self.qbit.calls)
        self.assert_sources_preserved()


if __name__ == '__main__':
    unittest.main()
