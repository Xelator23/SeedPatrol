import copy
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck import repair_plan
from linkcheck.clients import ClientError


class MemoryStore:
    def __init__(self, path):
        self.saved = {'movies': [{'id': 7, 'title': 'Movie', 'path': str(path),
                                 'statuses': {'rocket.example': {'status': 'copy'}}}]}
        self.groups = [{'id': 'rocket.example', 'name': 'Rocket', 'ignored': False,
                        'hosts': ['rocket.example', 'announce.rocket.example']}]
        self.hashes = {}

    def snapshot(self):
        return copy.deepcopy(self.saved)

    def list_trackers(self):
        return copy.deepcopy(self.groups)

    def hash_get(self, signature):
        return self.hashes.get(signature)

    def hash_put(self, signature, digest):
        self.hashes[signature] = digest


class RepairPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.cwd() if os.name == 'nt' else None)
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        self.movies = self.data / 'media' / 'movies'
        self.downloads = self.data / 'torrents'
        self.target = self.movies / 'Movie (2024)' / 'Exact old Radarr filename (2024).mkv'
        self.target.parent.mkdir(parents=True)
        self.downloads.mkdir(parents=True)
        self.content = b'verified video content' * 50
        self.target.write_bytes(self.content)
        self.config = SimpleNamespace(data_root=str(self.data), movie_root=str(self.movies),
                                      torrent_root=str(self.downloads), request_timeout=5)
        self.store = MemoryStore(self.target)
        self.library = [{'id': 7, 'title': 'Live movie title', 'hasFile': True,
                         'movieFile': {'path': str(self.target), 'size': len(self.content)}}]
        self.torrents = []
        self.file_lists = {}
        self.tracker_lists = {}
        self.queried = []
        self.cancel = threading.Event()
        self.progress = []
        self.closed = []
        owner = self

        class Radarr:
            def movies(self):
                owner.queried.append('radarr')
                return owner.library

            def close(self):
                owner.closed.append('radarr')

        class Qbit:
            def login(self):
                owner.queried.append('login')

            def torrents(self):
                owner.queried.append('torrents')
                return owner.torrents

            def trackers(self, torrent_hash):
                owner.queried.append(('trackers', torrent_hash))
                return owner.tracker_lists[torrent_hash]

            def files(self, torrent_hash):
                owner.queried.append(('files', torrent_hash))
                return owner.file_lists[torrent_hash]

            def close(self):
                owner.closed.append('qbit')

        self.patches = [patch.object(repair_plan, 'RadarrClient', return_value=Radarr()),
                        patch.object(repair_plan, 'QbitClient', return_value=Qbit())]
        for item in self.patches:
            item.start()
        self.add_torrent('hash-a')
        self.source_name = 'Release/Completely.Different.Title.mkv'
        self.source = self.add_file('hash-a', self.source_name, self.content)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def add_torrent(self, key):
        self.torrents.append(dict(hash=key, name=f'Torrent {key}', save_path=str(self.downloads),
                                 progress=1, state='pausedUP'))
        self.file_lists[key] = []
        self.tracker_lists[key] = [{'url': 'https://announce.rocket.example/secret/announce'},
                                   {'url': 'https://other.example/secret/announce'}]

    def add_file(self, key, name, content, progress=1):
        path = self.downloads / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        self.file_lists[key].append(dict(name=name, size=len(content), progress=progress))
        return path

    def prepare(self):
        return repair_plan.prepare_repair(self.config, self.store, 7, 'rocket.example',
                                          self.progress.append, self.cancel)

    def hardlink(self, source, target):
        try:
            os.link(source, target)
        except OSError as error:
            if os.name == 'nt' and getattr(error, 'winerror', None) in (5, 1314):
                self.skipTest('Windows sandbox does not permit hardlink creation')
            raise

    def symlink(self, source, target, directory=False):
        try:
            os.symlink(source, target, target_is_directory=directory)
        except OSError as error:
            if os.name == 'nt' and getattr(error, 'winerror', None) in (5, 1314):
                self.skipTest('Windows sandbox does not permit symlink creation')
            raise

    def test_exact_live_movie_name_and_sidecar_suffixes_are_preserved_without_writes(self):
        self.add_file('hash-a', 'Release/Completely.Different.Title.de.forced.srt', b'german')
        self.add_file('hash-a', 'Release/Completely.Different.Title.en.idx', b'index')
        self.add_file('hash-a', 'Release/Completely.Different.Title.en.sub', b'subtitle')
        self.add_file('hash-a', 'Release/Subs/German.srt', b'generic german')
        self.add_file('hash-a', 'Release/Subtitles/en/forced.vtt', b'generic forced')
        self.add_file('hash-a', 'Release/release.nfo', b'nfo')
        self.add_file('hash-a', 'Release/Samples/sample.mkv', b'sample')
        self.add_file('hash-a', 'Release/Samples/sample.nfo', b'ignored')
        self.add_file('hash-a', 'Release/readme.txt', b'ignored')
        (self.downloads / 'Release/not-listed.srt').write_bytes(b'not in torrent')
        before, target_stat = self.store.snapshot(), self.target.stat()
        plan = self.prepare()
        self.assertEqual(plan['movie_id'], 7)
        self.assertEqual(plan['source_domains'], ['announce.rocket.example', 'other.example'])
        self.assertEqual(plan['movie_title'], 'Live movie title')
        self.assertEqual(plan['files'][0]['source'], str(self.source))
        self.assertEqual(plan['files'][0]['target'], str(self.target))
        self.assertFalse(plan['files'][0]['already_linked'])
        self.assertEqual(len(plan['files']), 7)
        expected = {self.target.name, self.target.stem + '.de.forced.srt', self.target.stem + '.en.idx',
                    self.target.stem + '.en.sub', self.target.stem + '.German.srt',
                    self.target.stem + '.en.forced.vtt', 'release.nfo'}
        self.assertEqual({Path(item['target']).name for item in plan['files']}, expected)
        for item in plan['files']:
            self.assertEqual(Path(item['target']).parent, self.target.parent)
            self.assertEqual(len(item['sha256']), 64)
            self.assertTrue(item['source_signature'].startswith('sha256:'))
            if item['kind'] != 'video':
                self.assertIsNone(item['target_signature'])
                self.assertFalse(Path(item['target']).exists())
        self.assertEqual(self.target.stat().st_ino, target_stat.st_ino)
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertEqual(self.store.snapshot(), before)
        self.assertTrue(self.store.hashes)
        self.assertEqual(set(self.closed), {'radarr', 'qbit'})
        self.assertNotIn('secret', str(plan))

    def test_saved_copy_status_cannot_authorize_different_source_content(self):
        self.source.write_bytes(b'X' * len(self.content))
        with self.assertRaisesRegex(ClientError, 'inhaltsgleiche'):
            self.prepare()
        self.assertEqual(self.target.read_bytes(), self.content)

    def test_live_radarr_rename_requires_a_new_scan(self):
        self.library[0]['movieFile']['path'] = str(self.target.with_name('Renamed.mkv'))
        with self.assertRaisesRegex(ClientError, 'Dateipfad hat sich geändert'):
            self.prepare()
        self.assertNotIn('torrents', self.queried)

    def test_only_live_selected_tracker_domains_are_allowed(self):
        self.tracker_lists['hash-a'] = [{'url': 'https://unrelated.example/announce'}]
        with self.assertRaises(ClientError):
            self.prepare()
        self.assertNotIn(('files', 'hash-a'), self.queried)

    def test_incomplete_or_unstable_torrent_and_relevant_files_are_blocked(self):
        for state in ('moving', 'checkingUP', 'checkingResumeData', 'error', 'unknown'):
            with self.subTest(state=state):
                self.torrents[0]['state'] = state
                with self.assertRaises(ClientError):
                    self.prepare()
        self.torrents[0]['state'] = 'pausedUP'
        self.file_lists['hash-a'][0]['progress'] = .8
        with self.assertRaises(ClientError):
            self.prepare()
        self.file_lists['hash-a'][0]['progress'] = 1
        self.add_file('hash-a', 'Release/Completely.Different.Title.de.srt', b'incomplete', progress=.5)
        with self.assertRaisesRegex(ClientError, 'Begleitdatei ist nicht vollständig'):
            self.prepare()

    def test_generic_sidecars_are_blocked_for_multi_movie_torrents(self):
        self.add_file('hash-a', 'Release/Second.Movie.mkv', b'another video')
        self.add_file('hash-a', 'Release/release.nfo', b'ambiguous')
        with self.assertRaisesRegex(ClientError, 'NFO-Zuordnung'):
            self.prepare()
        self.file_lists['hash-a'].pop()
        self.add_file('hash-a', 'Release/Subs/en.srt', b'ambiguous')
        with self.assertRaisesRegex(ClientError, 'Untertitel-Zuordnung'):
            self.prepare()

    def test_own_stem_sidecars_do_not_take_files_from_another_movie(self):
        self.add_file('hash-a', 'Release/Second.Movie.mkv', b'another video')
        self.add_file('hash-a', 'Release/Second.Movie.nfo', b'not this film')
        self.add_file('hash-a', 'Release/Second.Movie.en.srt', b'not this film')
        self.add_file('hash-a', 'Release/Completely.Different.Title.nfo', b'this film')
        plan = self.prepare()
        self.assertEqual(len(plan['files']), 2)
        self.assertTrue(plan['files'][1]['source'].endswith('Completely.Different.Title.nfo'))

    def test_existing_different_sidecar_blocks_and_identical_sidecar_can_be_linked(self):
        self.add_file('hash-a', 'Release/Completely.Different.Title.de.srt', b'expected')
        target = self.target.with_suffix('.de.srt')
        target.write_bytes(b'conflicting content')
        with self.assertRaisesRegex(ClientError, 'Zielkonflikt'):
            self.prepare()
        self.assertEqual(target.read_bytes(), b'conflicting content')
        target.write_bytes(b'expected')
        plan = self.prepare()
        sidecar = next(item for item in plan['files'] if item['kind'] == 'subtitle')
        self.assertIsNotNone(sidecar['target_signature'])
        self.assertFalse(sidecar['already_linked'])

    def test_existing_video_hardlink_still_plans_missing_sidecars(self):
        self.target.unlink()
        self.hardlink(self.source, self.target)
        self.add_file('hash-a', 'Release/Completely.Different.Title.de.srt', b'subtitle')
        plan = self.prepare()
        self.assertTrue(plan['files'][0]['already_linked'])
        self.assertEqual(len(plan['files']), 2)
        self.assertIsNone(plan['files'][1]['target_signature'])

    def test_video_with_other_existing_hardlinks_is_not_replaced(self):
        self.hardlink(self.target, self.target.with_suffix('.backup'))
        with self.assertRaisesRegex(ClientError, 'bereits andere Hardlinks'):
            self.prepare()

    def test_sources_outside_torrent_root_and_traversal_are_rejected(self):
        self.torrents[0]['save_path'] = str(self.movies)
        self.file_lists['hash-a'][0]['name'] = self.target.relative_to(self.movies).as_posix()
        with self.assertRaises(ClientError):
            self.prepare()
        self.torrents[0]['save_path'] = str(self.downloads)
        self.file_lists['hash-a'][0]['name'] = '../escape.mkv'
        with self.assertRaisesRegex(ClientError, 'Unsicherer relativer'):
            self.prepare()

    def test_symlink_source_is_rejected(self):
        self.source.unlink()
        self.symlink(self.target, self.source)
        with self.assertRaises(ClientError):
            self.prepare()

    def test_symlink_parent_is_rejected(self):
        original = self.source.parent
        moved = original.with_name('Moved')
        original.rename(moved)
        self.symlink(moved, original, True)
        with self.assertRaises(ClientError):
            self.prepare()

    def test_new_sidecar_target_cannot_be_a_dangling_symlink(self):
        self.add_file('hash-a', 'Release/Completely.Different.Title.de.srt', b'subtitle')
        target = self.target.with_suffix('.de.srt')
        self.symlink(self.root / 'absent.srt', target)
        with self.assertRaises(ClientError):
            self.prepare()

    def test_selects_one_deterministic_torrent_with_complete_related_sidecars(self):
        self.add_torrent('hash-b')
        source = self.add_file('hash-b', 'Other/Another.Release.mkv', self.content)
        self.add_file('hash-b', 'Other/Another.Release.en.srt', b'english')
        self.add_file('hash-b', 'Other/Another.Release.nfo', b'nfo')
        plan = self.prepare()
        self.assertEqual(plan['torrent_hash'], 'hash-b')
        self.assertEqual(plan['files'][0]['source'], str(source))
        self.assertEqual(len(plan['files']), 3)
        self.torrents.reverse()
        self.assertEqual(self.prepare(), plan)

    def test_duplicate_sidecar_destinations_are_blocked(self):
        self.add_file('hash-a', 'Release/Subs/en.srt', b'one')
        self.add_file('hash-a', 'Release/Subtitles/en.srt', b'two')
        with self.assertRaisesRegex(ClientError, 'dasselbe Ziel'):
            self.prepare()

    def test_regional_language_suffix_and_generic_nfo_outside_video_folder(self):
        self.add_file('hash-a', 'Release/Completely.Different.Title.en-US.forced.srt', b'subtitle')
        self.add_file('hash-a', 'description.nfo', b'generic nfo for the only main video')
        plan = self.prepare()
        targets = {Path(item['target']).name for item in plan['files']}
        self.assertIn(self.target.stem + '.en-US.forced.srt', targets)
        self.assertIn('description.nfo', targets)

    def test_invalid_identity_and_ignored_tracker_do_not_start_api_requests(self):
        for movie_id in (True, 0, -1, '7'):
            with self.subTest(movie_id=movie_id):
                with self.assertRaises(ClientError):
                    repair_plan.prepare_repair(self.config, self.store, movie_id, 'rocket.example',
                                               self.progress.append, self.cancel)
        self.store.groups[0]['ignored'] = True
        with self.assertRaises(ClientError):
            self.prepare()
        self.assertEqual(self.queried, [])

    def test_changed_source_after_hash_cannot_be_returned_in_plan(self):
        original = repair_plan._hash_file
        changed = False
        def mutate_after_hash(file, *args):
            nonlocal changed
            digest = original(file, *args)
            if file.path == self.source and not changed:
                changed = True
                self.source.write_bytes(self.content + b'changed')
            return digest
        with patch.object(repair_plan, '_hash_file', side_effect=mutate_after_hash):
            with self.assertRaisesRegex(ClientError, 'verändert'):
                self.prepare()
        self.assertEqual(self.target.read_bytes(), self.content)

    def test_cancel_during_preparation_does_not_change_files_or_snapshot(self):
        before = self.store.snapshot()
        self.cancel.set()
        with self.assertRaisesRegex(ClientError, 'abgebrochen'):
            self.prepare()
        self.assertEqual(self.target.read_bytes(), self.content)
        self.assertEqual(self.store.snapshot(), before)
        self.assertEqual(self.queried, [])

    def test_nested_nfo_preserves_exact_original_basename_case_and_extension(self):
        source = self.add_file('hash-a', 'Release/Metadata/CaseOriginal.NFO', b'original NFO')
        before = self.store.snapshot()
        plan = self.prepare()
        self.assertEqual(len(plan['files']), 2)
        self.assertEqual(plan['files'][0]['target'], str(self.target))
        nfo = next(item for item in plan['files'] if item['kind'] == 'nfo')
        self.assertEqual(nfo['source'], str(source))
        self.assertEqual(nfo['target'], str(self.target.parent / 'CaseOriginal.NFO'))
        self.assertIsNone(nfo['target_signature'])
        self.assertEqual(plan['remove_files'], [])
        self.assertEqual(plan['warnings'], [])
        self.assertFalse(Path(nfo['target']).exists())
        self.assertFalse(self.target.with_suffix('.nfo').exists())
        self.assertEqual(source.read_bytes(), b'original NFO')
        self.assertEqual(self.store.snapshot(), before)

    def test_multiple_nfos_keep_their_distinct_original_names(self):
        names = ('Release/encounters-baad_1080p.nfo', 'Release/Metadata/Extra.NFO')
        for index, name in enumerate(names):
            self.add_file('hash-a', name, f'NFO {index}'.encode())
        plan = self.prepare()
        nfos = [item for item in plan['files'] if item['kind'] == 'nfo']
        self.assertEqual({Path(item['target']).name for item in nfos},
                         {'encounters-baad_1080p.nfo', 'Extra.NFO'})
        self.assertTrue(all(Path(item['target']).parent == self.target.parent for item in nfos))
        self.assertEqual(plan['remove_files'], [])

    def test_nfos_with_same_basename_in_different_folders_are_blocked(self):
        self.add_file('hash-a', 'Release/one/release.nfo', b'one')
        self.add_file('hash-a', 'Release/two/release.nfo', b'two')
        with self.assertRaisesRegex(ClientError, 'dasselbe Ziel'):
            self.prepare()
        self.assertFalse((self.target.parent / 'release.nfo').exists())

    def test_existing_original_nfo_requires_identical_content_before_linking(self):
        source = self.add_file('hash-a', 'Release/encounters-baad_1080p.nfo', b'new NFO')
        destination = self.target.parent / source.name
        destination.write_bytes(b'different existing NFO')
        inode = destination.stat().st_ino
        with self.assertRaisesRegex(ClientError, 'anderen Inhalt.*nicht überschrieben'):
            self.prepare()
        self.assertEqual(destination.read_bytes(), b'different existing NFO')
        self.assertEqual(destination.stat().st_ino, inode)
        destination.write_bytes(b'new NFO')
        plan = self.prepare()
        nfo = next(item for item in plan['files'] if item['kind'] == 'nfo')
        self.assertEqual(nfo['target'], str(destination))
        self.assertIsNotNone(nfo['target_signature'])
        self.assertFalse(nfo['already_linked'])
        self.assertEqual(plan['remove_files'], [])
        self.assertEqual(destination.stat().st_ino, inode)

    def test_already_linked_original_nfo_is_preserved(self):
        source = self.add_file('hash-a', 'Release/encounters-baad_1080p.nfo', b'original NFO')
        destination = self.target.parent / source.name
        self.hardlink(source, destination)
        inode = destination.stat().st_ino
        plan = self.prepare()
        nfo = next(item for item in plan['files'] if item['kind'] == 'nfo')
        self.assertTrue(nfo['already_linked'])
        self.assertEqual(nfo['target'], str(destination))
        self.assertEqual(destination.stat().st_ino, inode)
        self.assertEqual(destination.stat().st_nlink, 2)
        self.assertEqual(plan['remove_files'], [])

    def test_legacy_canonical_and_unrelated_nfos_are_neither_changed_nor_removed(self):
        source = self.add_file('hash-a', 'Release/encounters-baad_1080p.nfo', b'original NFO')
        legacy = self.target.with_suffix('.nfo')
        legacy.write_bytes(b'legacy different content')
        unrelated = self.target.parent / 'other-release.nfo'
        unrelated.write_bytes(b'leave this alone')
        legacy_inode = legacy.stat().st_ino
        plan = self.prepare()
        nfo = next(item for item in plan['files'] if item['kind'] == 'nfo')
        self.assertEqual(nfo['target'], str(self.target.parent / source.name))
        self.assertEqual(plan['remove_files'], [])
        self.assertEqual(legacy.stat().st_ino, legacy_inode)
        self.assertEqual(legacy.read_bytes(), b'legacy different content')
        self.assertEqual(unrelated.read_bytes(), b'leave this alone')
        self.assertNotIn(str(legacy), str(plan['files']))
        self.assertNotIn(str(unrelated), str(plan['files']))

    def test_original_nfo_with_other_hardlinks_is_blocked(self):
        source = self.add_file('hash-a', 'Release/encounters-baad_1080p.nfo', b'original NFO')
        destination = self.target.parent / source.name
        destination.write_bytes(b'original NFO')
        self.hardlink(destination, self.target.parent / 'keep-linked.nfo')
        with self.assertRaisesRegex(ClientError, 'bereits andere Hardlinks'):
            self.prepare()
        self.assertEqual(destination.read_bytes(), b'original NFO')

    def test_original_nfo_target_symlink_is_blocked(self):
        source = self.add_file('hash-a', 'Release/encounters-baad_1080p.nfo', b'original NFO')
        destination = self.target.parent / source.name
        other = self.root / 'outside.nfo'
        other.write_bytes(b'untouched')
        self.symlink(other, destination)
        with self.assertRaises(ClientError):
            self.prepare()
        self.assertEqual(other.read_bytes(), b'untouched')

    def test_original_nfo_non_regular_target_is_blocked(self):
        source = self.add_file('hash-a', 'Release/encounters-baad_1080p.nfo', b'original NFO')
        destination = self.target.parent / source.name
        destination.mkdir()
        with self.assertRaises(ClientError):
            self.prepare()
        self.assertTrue(destination.is_dir())

    def test_original_nfo_changed_after_hash_invalidates_plan(self):
        source = self.add_file('hash-a', 'Release/encounters-baad_1080p.nfo', b'original NFO')
        destination = self.target.parent / source.name
        destination.write_bytes(b'original NFO')
        original = repair_plan._hash_file
        def mutate_after_hash(file, *args):
            digest = original(file, *args)
            if file.path == destination:
                destination.write_bytes(b'changed after preview hash')
            return digest
        with patch.object(repair_plan, '_hash_file', side_effect=mutate_after_hash):
            with self.assertRaisesRegex(ClientError, 'Zieldatei wurde während der Planung verändert'):
                self.prepare()
        self.assertEqual(destination.read_bytes(), b'changed after preview hash')
        self.assertFalse(self.target.with_suffix('.nfo').exists())


if __name__ == '__main__':
    unittest.main()
