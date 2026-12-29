import copy
import hashlib
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck.clients import ClientError
from linkcheck import torrent_meta, torrent_import_plan


def bencode(value):
    if isinstance(value, bytes):
        return str(len(value)).encode() + b':' + value
    if isinstance(value, int):
        return b'i' + str(value).encode() + b'e'
    if isinstance(value, list):
        return b'l' + b''.join(bencode(item) for item in value) + b'e'
    if isinstance(value, dict):
        return b'd' + b''.join(bencode(key) + bencode(value[key]) for key in sorted(value)) + b'e'
    raise TypeError(value)


def metainfo(files, name='Release', piece_length=7, single=False):
    data = b''.join(content for _, content in files)
    info = {b'name': name.encode(), b'piece length': piece_length,
            b'pieces': b''.join(hashlib.sha1(data[pos:pos + piece_length]).digest()
                               for pos in range(0, len(data), piece_length))}
    if single:
        info[b'length'] = len(data)
    else:
        info[b'files'] = [{b'path': [part.encode() for part in path.split('/')], b'length': len(content)}
                          for path, content in files]
    return {b'announce': b'https://announce.rocket.example/secret-passkey/announce', b'info': info,
            b'announce-list': [[b'udp://other.example:1337/announce'], [b'https://announce.rocket.example/secret/announce']]}


class TorrentMetaTests(unittest.TestCase):
    def setUp(self):
        self.meta = metainfo([('Film.mkv', b'abcdefghi')])

    def test_exact_infohash_and_file_order_without_tracker_secrets(self):
        self.meta = metainfo([('Film.mkv', b'abcdefghi'), ('Subs/en.srt', b'subtitles')])
        result = torrent_meta.parse_torrent(bencode(self.meta))
        self.assertEqual(result['infohash'], hashlib.sha1(bencode(self.meta[b'info'])).hexdigest())
        self.assertEqual(result['files'], [dict(relative_path='Release/Film.mkv', length=9),
                                           dict(relative_path='Release/Subs/en.srt', length=9)])
        self.assertEqual(result['tracker_domains'], ['announce.rocket.example', 'other.example'])
        self.assertNotIn('secret', str(result))
        self.assertTrue(result['multi_file'])

    def test_single_file_does_not_add_a_second_name_directory(self):
        result = torrent_meta.parse_torrent(bencode(metainfo([('ignored', b'abc')], name='Original.mkv', single=True)))
        self.assertEqual(result['files'], [dict(relative_path='Original.mkv', length=3)])
        self.assertFalse(result['multi_file'])

    def test_rejects_malformed_bencode_duplicate_keys_and_resource_limits(self):
        values = [b'', b'd4:infode4:infodee', b'd4:infod1:bi1e1:ai2eee', b'i03e', b'i-0e',
                  b'4:abc', bencode(self.meta) + b'extra', b'l' * 34 + b'e' * 34,
                  b'x' * (torrent_meta.MAX_TORRENT_BYTES + 1), b'li999999999999999999999999ee']
        for value in values:
            with self.subTest(value=value[:45]):
                with self.assertRaises(ClientError):
                    torrent_meta.parse_torrent(value)

    def test_rejects_v2_hybrid_padding_and_symlinks(self):
        variants = []
        for key, value in ((b'meta version', 2), (b'file tree', {})):
            meta = copy.deepcopy(self.meta)
            meta[b'info'][key] = value
            variants.append(meta)
        for key, value in ((b'attr', b'p'), (b'attr', b'l'), (b'symlink path', [b'outside']),
                           (b'path', [b'.pad', b'9'])):
            meta = copy.deepcopy(self.meta)
            meta[b'info'][b'files'][0][key] = value
            variants.append(meta)
        for meta in variants:
            with self.subTest(meta=meta):
                with self.assertRaisesRegex(ClientError, 'nicht unterstützt'):
                    torrent_meta.parse_torrent(bencode(meta))

    def test_rejects_unsafe_alternative_and_colliding_paths(self):
        for path in ([b'..', b'Film.mkv'], [b'/absolute.mkv'], [b'C:\\Film.mkv'], [b'bad\x00.mkv'],
                     [b'.'], [b''], [b'bad.'], [b'CON.nfo'], [b'not-utf8-\xff.mkv']):
            meta = copy.deepcopy(self.meta)
            meta[b'info'][b'files'][0][b'path'] = path
            with self.subTest(path=path), self.assertRaises(ClientError):
                torrent_meta.parse_torrent(bencode(meta))
        for paths in (['A', 'a'], ['A', 'A/file'], ['A/file', 'A']):
            with self.subTest(paths=paths), self.assertRaisesRegex(ClientError, 'kollidierende'):
                torrent_meta.parse_torrent(bencode(metainfo([(path, b'x') for path in paths])))
        for key in ('name', 'path'):
            meta = copy.deepcopy(self.meta)
            holder = meta[b'info'] if key == 'name' else meta[b'info'][b'files'][0]
            holder[(key + '.utf-8').encode()] = b'Different' if key == 'name' else [b'Different']
            with self.subTest(key=key), self.assertRaisesRegex(ClientError, 'alternative'):
                torrent_meta.parse_torrent(bencode(meta))

    def test_rejects_piece_count_size_and_file_count_mismatches(self):
        for key, value in ((b'piece length', 0), (b'piece length', 64 * 1024 * 1024 + 1),
                           (b'pieces', b'x' * 19), (b'pieces', b'x' * 20), (b'files', [])):
            meta = copy.deepcopy(self.meta)
            meta[b'info'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ClientError):
                torrent_meta.parse_torrent(bencode(meta))
        with self.assertRaisesRegex(ClientError, '256'):
            torrent_meta.parse_torrent(bencode(metainfo([(str(index), b'x') for index in range(257)])))


class ImportPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path.cwd() if os.name == 'nt' else None)
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        self.movies = self.data / 'media' / 'movies'
        self.torrents = self.data / 'torrents'
        self.source = self.movies / 'Movie (2024)' / 'Radarr Movie (2024).mkv'
        self.source.parent.mkdir(parents=True)
        self.torrents.mkdir(parents=True)
        self.content = b'0123456789abcdefghijklmno'
        self.source.write_bytes(self.content)
        self.save_path = self.torrents / 'Chosen' / 'New'
        self.config = SimpleNamespace(data_root=str(self.data), movie_root=str(self.movies), torrent_root=str(self.torrents))
        self.saved = dict(movies=[dict(id=7, title='Saved title', path=str(self.source))])
        self.store = SimpleNamespace(snapshot=lambda: copy.deepcopy(self.saved))
        self.library = [dict(id=7, title='Live movie title', hasFile=True, movieFile=dict(path=str(self.source)))]
        self.meta = metainfo([('Other.Release.mkv', self.content)])
        self.cancel = threading.Event()
        self.progress = []
        self.closed = False
        owner = self

        class Radarr:
            def movies(self):
                return owner.library

            def close(self):
                owner.closed = True

        self.mock = patch.object(torrent_import_plan, 'RadarrClient', return_value=Radarr())
        self.mock.start()

    def tearDown(self):
        self.mock.stop()
        self.tmp.cleanup()

    def add_source(self, relative, content):
        path = self.source.parent / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def prepare(self, **kwargs):
        values = dict(movie_id=7, torrent_bytes=bencode(self.meta), save_path=str(self.save_path),
                      category='Movies', tags=['ready', 'seed'], progress=self.progress.append, cancel=self.cancel)
        values.update(kwargs)
        return torrent_import_plan.prepare_import(self.config, self.store, **values)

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

    def test_verifies_cross_file_pieces_and_keeps_original_structure_without_writes(self):
        files = [('Other.Release.mkv', self.content), ('Subs/en.srt', b'english subtitle'),
                 ('Meta/Release.NFO', b'original nfo'), ('Docs/readme.txt', b'notes'), ('empty.txt', b'')]
        self.meta = metainfo(files, name='Original.Release', piece_length=13)
        subtitle = self.add_source(self.source.stem + '.en.srt', files[1][1])
        nfo = self.add_source('Release.NFO', files[2][1])
        readme = self.add_source('extras/readme.txt', files[3][1])
        empty = self.add_source('empty.txt', b'')
        before = copy.deepcopy(self.saved)
        plan = self.prepare()
        self.assertEqual(plan['movie_title'], 'Live movie title')
        self.assertEqual(plan['save_path'], str(self.save_path))
        self.assertEqual(plan['category'], 'Movies')
        self.assertEqual(plan['tags'], ['ready', 'seed'])
        self.assertEqual(plan['tracker_domains'], ['announce.rocket.example', 'other.example'])
        self.assertEqual([item['source'] for item in plan['files']], list(map(str, (self.source, subtitle, nfo, readme, empty))))
        self.assertEqual([item['relative_path'] for item in plan['files']], ['Original.Release/' + path for path, _ in files])
        for item, (_, data) in zip(plan['files'], files):
            self.assertEqual(item['sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual(item['target'], str(self.save_path / item['relative_path']))
            self.assertFalse(item['already_linked'])
            self.assertFalse(Path(item['target']).exists())
        self.assertFalse(self.save_path.exists())
        self.assertEqual(self.saved, before)
        self.assertTrue(self.closed)
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, self.progress.append, self.cancel))

    def test_single_file_and_explicit_torrent_root_are_supported(self):
        self.meta = metainfo([('ignored', self.content)], name='Original.mkv', single=True)
        plan = self.prepare(save_path=str(self.torrents))
        self.assertEqual(plan['files'][0]['target'], str(self.torrents / 'Original.mkv'))
        self.assertEqual(plan['files'][0]['relative_path'], 'Original.mkv')

    def test_save_path_is_explicit_and_never_defaults_to_upload(self):
        for value in ('', ' ', None, 'relative', str(self.movies), str(self.torrents / '..' / 'outside')):
            with self.subTest(path=value), self.assertRaises(ClientError):
                self.prepare(save_path=value)
        self.assertFalse((self.torrents / 'upload').exists())

    def test_readonly_destination_blocks_before_radarr_inventory_or_piece_hashing(self):
        def readonly(path):
            if not Path(path).exists():
                raise FileNotFoundError()
            return SimpleNamespace(f_flag=1)
        with patch.object(os, 'statvfs', create=True, side_effect=readonly) as probe, \
                patch.object(torrent_import_plan, 'RadarrClient') as radarr, \
                patch.object(torrent_import_plan, '_verify') as verify:
            with self.assertRaises(ClientError) as error:
                self.prepare()
        self.assertIn('schreibgeschützt', str(error.exception))
        self.assertIn('Read/Write', str(error.exception))
        radarr.assert_not_called()
        verify.assert_not_called()
        self.assertEqual(Path(probe.call_args.args[0]), self.torrents)
        self.assertFalse(self.save_path.exists())
        self.assertEqual(self.source.read_bytes(), self.content)

    def test_writable_nearest_parent_allows_multiple_missing_destination_directories(self):
        inspected = []
        def writable(path):
            if not Path(path).exists():
                raise FileNotFoundError()
            inspected.append(Path(path))
            self.assertTrue(Path(path).is_dir())
            return SimpleNamespace(f_flag=0)
        with patch.object(os, 'statvfs', create=True, side_effect=writable):
            plan = self.prepare()
        self.assertTrue(inspected)
        self.assertTrue(all(path == self.torrents for path in inspected))
        self.assertEqual(plan['save_path'], str(self.save_path))
        self.assertEqual(plan['files'][0]['sha256'], hashlib.sha256(self.content).hexdigest())
        self.assertFalse(self.save_path.exists())
        self.assertFalse(Path(plan['files'][0]['target']).exists())

    def test_wrong_bytes_with_correct_size_fail_piece_verification(self):
        self.source.write_bytes(b'X' * len(self.content))
        with self.assertRaisesRegex(ClientError, 'Torrent-Piece'):
            self.prepare()
        self.assertFalse(self.save_path.exists())

    def test_corruption_in_piece_spanning_files_is_detected(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('subtitle.srt', b'good')], piece_length=len(self.content) + 1)
        self.add_source('subtitle.srt', b'evil')
        with self.assertRaisesRegex(ClientError, 'Torrent-Piece 1'):
            self.prepare()

    def test_missing_large_nfo_and_ambiguous_sidecar_sources_block(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.nfo', b'nfo')])
        with self.assertRaisesRegex(ClientError, '99 %'):
            self.prepare()
        self.add_source('one/release.nfo', b'nfo')
        self.add_source('two/release.nfo', b'nfo')
        with self.assertRaisesRegex(ClientError, 'eindeutig'):
            self.prepare()

    def configure_missing_nfo(self, video_size=9900, nfo_size=100, piece_length=100, before=False):
        self.content = b'V' * video_size
        self.source.write_bytes(self.content)
        rows = [('Other.Release.mkv', self.content), ('Metadata/release.nfo', b'N' * nfo_size)]
        self.meta = metainfo(list(reversed(rows)) if before else rows, piece_length=piece_length)

    def test_missing_aligned_nfo_at_exact_99_percent_is_separate_and_readonly(self):
        self.configure_missing_nfo()
        original = self.source.stat()
        plan = self.prepare()
        self.assertEqual(len(plan['files']), 1)
        self.assertEqual(plan['files'][0]['sha256'], hashlib.sha256(self.content).hexdigest())
        self.assertEqual(plan['missing_files'], [dict(relative_path='Release/Metadata/release.nfo', length=100, kind='nfo')])
        self.assertIn('99 %', plan['warnings'][0])
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        after = self.source.stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns, after.st_nlink),
                         (original.st_ino, original.st_mtime_ns, original.st_nlink))
        self.assertEqual(self.source.read_bytes(), self.content)
        self.assertFalse(self.save_path.exists())
        self.assertEqual(self.progress[-1]['bytes_done'], 9900)
        self.assertEqual(self.progress[-1]['bytes_total'], 9900)

    def test_missing_empty_nfo_has_no_download_bytes_and_is_not_planned(self):
        self.configure_missing_nfo(nfo_size=0)
        with self.assertRaisesRegex(ClientError, 'fehlende NFO'):
            self.prepare()
        self.assertFalse(self.save_path.exists())

    def test_missing_nfo_over_one_percent_is_rejected_before_hashing(self):
        self.configure_missing_nfo(nfo_size=101)
        with patch.object(torrent_import_plan.os, 'read') as read, self.assertRaisesRegex(ClientError, '99 %'):
            self.prepare()
        read.assert_not_called()
        self.assertFalse(self.save_path.exists())

    def test_missing_nfo_sharing_last_video_piece_is_never_skipped(self):
        self.configure_missing_nfo(video_size=10000, nfo_size=50, piece_length=4096)
        with patch.object(torrent_import_plan.os, 'read') as read, self.assertRaisesRegex(ClientError, 'teilt ein Torrent-Piece'):
            self.prepare()
        read.assert_not_called()
        self.assertFalse(self.save_path.exists())

    def test_missing_nfo_prefix_does_not_skip_or_misindex_video_proof(self):
        self.configure_missing_nfo(before=True)
        plan = self.prepare()
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        self.source.write_bytes(b'X' + self.content[1:])
        with self.assertRaisesRegex(ClientError, 'Torrent-Piece 2'):
            self.prepare()

    def test_missing_nfo_between_present_files_keeps_subtitle_proof(self):
        self.configure_missing_nfo(video_size=10000)
        subtitle = self.add_source('sub.srt', b'S' * 100)
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.nfo', b'N' * 100),
                              ('sub.srt', subtitle.read_bytes())], piece_length=100)
        plan = self.prepare()
        self.assertEqual([item['kind'] for item in plan['files']], ['video', 'subtitle'])
        self.assertEqual(plan['files'][1]['sha256'], hashlib.sha256(b'S' * 100).hexdigest())
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        subtitle.write_bytes(b'Z' * 100)
        with self.assertRaisesRegex(ClientError, 'Torrent-Piece 102'):
            self.prepare()

    def test_missing_nfo_boundary_into_subtitle_is_blocked(self):
        self.configure_missing_nfo(video_size=10000)
        self.add_source('sub.srt', b'S' * 100)
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.nfo', b'N'),
                              ('sub.srt', b'S' * 100)], piece_length=100)
        with self.assertRaisesRegex(ClientError, 'teilt ein Torrent-Piece'):
            self.prepare()

    def test_missing_samples_or_other_files_never_use_sidecar_exception(self):
        self.configure_missing_nfo(video_size=10000)
        for name in ('Sample/sample.mkv', 'readme.txt'):
            self.meta = metainfo([('Other.Release.mkv', self.content), (name, b'X')], piece_length=100)
            with self.subTest(name=name), self.assertRaisesRegex(ClientError, '(Sample|Zusatzdatei) fehlt.*1 Byte'):
                self.prepare()
        self.assertFalse(self.save_path.exists())

    def test_missing_srt_and_nfo_share_exact_one_percent_budget(self):
        self.configure_missing_nfo()
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.nfo', b'N' * 40),
                              ('Subs/Other.Release.de.forced.srt', b'S' * 60)], piece_length=100)
        plan = self.prepare()
        self.assertEqual(len(plan['files']), 1)
        self.assertEqual(plan['missing_files'], [
            dict(relative_path='Release/release.nfo', length=40, kind='nfo'),
            dict(relative_path='Release/Subs/Other.Release.de.forced.srt', length=60, kind='subtitle')])
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        self.assertFalse(self.save_path.exists())
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.nfo', b'N' * 40),
                              ('Subs/Other.Release.de.forced.srt', b'S' * 61)], piece_length=100)
        with self.assertRaisesRegex(ClientError, '99 %'):
            self.prepare()

    def test_missing_subtitle_allowlist_including_idx_sub_pair(self):
        self.configure_missing_nfo(video_size=9900)
        for extension in ('.srt', '.ass', '.ssa', '.sup', '.vtt'):
            self.meta = metainfo([('Other.Release.mkv', self.content), ('Subs/sub' + extension, b'S' * 100)], piece_length=100)
            with self.subTest(extension=extension):
                plan = self.prepare()
                self.assertEqual(plan['missing_files'][0]['kind'], 'subtitle')
                self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Subs/release.idx', b'I' * 20),
                              ('Subs/release.sub', b'S' * 80)], piece_length=100)
        plan = self.prepare()
        self.assertEqual([item['kind'] for item in plan['missing_files']], ['subtitle', 'subtitle'])
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        self.assertFalse(self.save_path.exists())

    def test_missing_subtitle_sharing_video_piece_blocks(self):
        self.configure_missing_nfo(video_size=10000)
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Other.Release.srt', b'S' * 50)], piece_length=4096)
        with self.assertRaisesRegex(ClientError, 'teilt ein Torrent-Piece'):
            self.prepare()

    def test_present_idx_missing_sub_mixed_piece_blocks(self):
        self.configure_missing_nfo()
        idx = self.add_source('release.idx', b'I' * 20)
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.idx', idx.read_bytes()),
                              ('release.sub', b'S' * 80)], piece_length=100)
        with self.assertRaisesRegex(ClientError, 'teilt ein Torrent-Piece'):
            self.prepare()
        self.assertEqual(idx.read_bytes(), b'I' * 20)
        self.assertFalse(self.save_path.exists())

    def test_wrong_size_original_or_renamed_subtitle_is_not_treated_as_missing(self):
        self.configure_missing_nfo()
        relative = 'Other.Release.de.forced.srt'
        self.meta = metainfo([('Other.Release.mkv', self.content), (relative, b'S' * 100)], piece_length=100)
        for name in (relative, self.source.stem + '.de.forced.srt'):
            present = self.add_source(name, b'valuable different subtitle')
            with self.subTest(name=name), self.assertRaisesRegex(ClientError, 'Untertitel.*abweichende Größe'):
                self.prepare()
            self.assertEqual(present.read_bytes(), b'valuable different subtitle')
            present.unlink()
        self.assertFalse(self.save_path.exists())

    def test_two_subtitles_require_one_unique_piece_match(self):
        self.configure_missing_nfo()
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.srt', b'S' * 100)], piece_length=100)
        first = self.add_source('one/release.srt', b'S' * 100)
        second = self.add_source('two/release.srt', b'X' * 100)
        plan = self.prepare()
        self.assertEqual(plan['files'][1]['source'], str(first))
        self.assertEqual(plan['missing_files'], [])
        self.assertEqual(second.read_bytes(), b'X' * 100)
        second.write_bytes(first.read_bytes())
        with self.assertRaisesRegex(ClientError, 'Untertitel nicht eindeutig'):
            self.prepare()

    def test_wrong_same_size_subtitle_fails_piece_proof_instead_of_being_downloaded(self):
        self.configure_missing_nfo()
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.srt', b'S' * 100)], piece_length=100)
        present = self.add_source('release.srt', b'X' * 100)
        with self.assertRaisesRegex(ClientError, 'Torrent-Piece 100'):
            self.prepare()
        self.assertEqual(present.read_bytes(), b'X' * 100)
        self.assertFalse(self.save_path.exists())

    def test_other_language_does_not_replace_or_block_missing_subtitle(self):
        self.configure_missing_nfo()
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Other.Release.de.srt', b'S' * 100)], piece_length=100)
        english = self.add_source(self.source.stem + '.en.srt', b'English only')
        plan = self.prepare()
        self.assertEqual(plan['missing_files'][0]['kind'], 'subtitle')
        self.assertEqual(len(plan['files']), 1)
        self.assertEqual(english.read_bytes(), b'English only')
        self.assertFalse(self.save_path.exists())

    def test_unrelated_same_size_subtitle_cannot_block_isolated_missing_sub(self):
        self.configure_missing_nfo()
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Other.Release.de.srt', b'S' * 100)], piece_length=100)
        self.add_source(self.source.stem + '.en.srt', b'E' * 100)
        plan = self.prepare()
        self.assertEqual(plan['missing_files'][0]['kind'], 'subtitle')
        self.assertEqual(len(plan['files']), 1)

    def test_existing_or_later_subtitle_download_target_is_never_overwritten(self):
        self.configure_missing_nfo()
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Subs/release.srt', b'S' * 100)], piece_length=100)
        plan = self.prepare()
        target = self.save_path / plan['missing_files'][0]['relative_path']
        target.parent.mkdir(parents=True)
        target.write_bytes(b'valuable different subtitle')
        for action in (self.prepare, lambda: torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel)):
            with self.assertRaisesRegex(ClientError, 'Zielkonflikt'):
                action()
        self.assertEqual(target.read_bytes(), b'valuable different subtitle')

    def test_existing_missing_nfo_target_is_never_overwritten(self):
        self.configure_missing_nfo()
        target = self.save_path / 'Release/Metadata/release.nfo'
        target.parent.mkdir(parents=True)
        target.write_bytes(b'valuable different NFO')
        before = target.stat()
        with self.assertRaisesRegex(ClientError, 'Zielkonflikt'):
            self.prepare()
        self.assertEqual(target.read_bytes(), b'valuable different NFO')
        self.assertEqual(target.stat().st_ino, before.st_ino)

    def test_verify_missing_nfo_claims_cannot_reclassify_or_change_files(self):
        self.configure_missing_nfo()
        plan = self.prepare()
        for key, value in (('kind', 'subtitle'), ('length', 99), ('relative_path', '../outside.nfo'),
                           ('source', str(self.source))):
            changed = copy.deepcopy(plan)
            changed['missing_files'][0][key] = value
            with self.subTest(key=key), self.assertRaises(ClientError):
                torrent_import_plan.verify_import_plan(self.config, changed, None, self.cancel)
        changed = copy.deepcopy(plan)
        changed['missing_files'].append(changed['missing_files'][0])
        with self.assertRaises(ClientError):
            torrent_import_plan.verify_import_plan(self.config, changed, None, self.cancel)
        self.assertFalse(self.save_path.exists())

    def test_verify_missing_nfo_target_appearing_after_preview_blocks(self):
        self.configure_missing_nfo()
        plan = self.prepare()
        target = self.save_path / plan['missing_files'][0]['relative_path']
        target.parent.mkdir(parents=True)
        target.write_bytes(b'foreign NFO')
        with self.assertRaisesRegex(ClientError, 'Zielkonflikt'):
            torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel)
        self.assertEqual(target.read_bytes(), b'foreign NFO')

    def test_missing_nfo_symlink_target_and_ancestor_are_blocked(self):
        self.configure_missing_nfo()
        target = self.save_path / 'Release/Metadata/release.nfo'
        target.parent.mkdir(parents=True)
        self.symlink(self.source, target)
        with self.assertRaisesRegex(ClientError, 'Zielkonflikt'):
            self.prepare()
        target.unlink()
        target.parent.rmdir()
        self.symlink(self.source.parent, target.parent, directory=True)
        with self.assertRaises(ClientError):
            self.prepare()

    def test_consecutive_missing_nfos_with_empty_present_file_keep_piece_offsets(self):
        self.configure_missing_nfo(video_size=10000)
        self.add_source('empty.txt', b'')
        self.meta = metainfo([('one.nfo', b'N' * 70), ('empty.txt', b''), ('two.nfo', b'M' * 30),
                              ('Other.Release.mkv', self.content)], piece_length=100)
        plan = self.prepare()
        self.assertEqual(len(plan['missing_files']), 2)
        self.assertEqual([item['kind'] for item in plan['files']], ['other', 'video'])
        self.assertEqual(plan['files'][0]['sha256'], hashlib.sha256(b'').hexdigest())
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))

    def test_unique_renamed_nfo_requires_real_pieces_and_keeps_original_torrent_target(self):
        content = b'original NFO bytes'
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Metadata/Release.NFO', content)],
                             piece_length=len(self.content) + 2)
        renamed = self.add_source('Extras/' + self.source.stem + '.NfO', content)
        before = renamed.stat()
        plan = self.prepare()
        nfo = plan['files'][1]
        self.assertEqual(nfo['kind'], 'nfo')
        self.assertEqual(nfo['source'], str(renamed))
        self.assertEqual(nfo['relative_path'], 'Release/Metadata/Release.NFO')
        self.assertEqual(nfo['target'], str(self.save_path / 'Release/Metadata/Release.NFO'))
        self.assertEqual(nfo['sha256'], hashlib.sha256(content).hexdigest())
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        after = renamed.stat()
        self.assertEqual((after.st_ino, after.st_size, after.st_mtime_ns, after.st_nlink),
                         (before.st_ino, before.st_size, before.st_mtime_ns, before.st_nlink))
        self.assertEqual(renamed.read_bytes(), content)
        self.assertFalse(self.save_path.exists())

    def test_renamed_nfo_with_different_same_size_content_fails_piece_verification(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Release.NFO', b'good')],
                             piece_length=len(self.content) + 1)
        renamed = self.add_source(self.source.stem + '.nfo', b'evil')
        with self.assertRaisesRegex(ClientError, 'Torrent-Piece 1'):
            self.prepare()
        self.assertEqual(renamed.read_bytes(), b'evil')
        self.assertFalse(self.save_path.exists())

    def test_nfo_fallback_rejects_wrong_size_and_non_nfo_extension(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Release.NFO', b'nfo')])
        wrong_size = self.add_source(self.source.stem + '.nfo', b'too long')
        wrong_extension = self.add_source(self.source.stem + '.txt', b'nfo')
        with self.assertRaisesRegex(ClientError, 'NFO.*abweichende Größe'):
            self.prepare()
        self.assertEqual(wrong_size.read_bytes(), b'too long')
        self.assertEqual(wrong_extension.read_bytes(), b'nfo')
        self.assertFalse(self.save_path.exists())

    def test_exact_nfo_basename_and_size_take_priority_over_renamed_candidate(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Release.NFO', b'good')])
        original = self.add_source('Release.NFO', b'good')
        self.add_source(self.source.stem + '.nfo', b'evil')
        self.assertEqual(self.prepare()['files'][1]['source'], str(original))

    def test_wrong_exact_name_does_not_hide_verified_alternative_or_overwrite_original(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Release.NFO', b'good')])
        original = self.add_source('Release.NFO', b'evil')
        renamed = self.add_source(self.source.stem + '.nfo', b'good')
        plan = self.prepare()
        self.assertEqual(plan['files'][1]['source'], str(renamed))
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        self.assertEqual(original.read_bytes(), b'evil')
        self.assertEqual(renamed.read_bytes(), b'good')
        self.assertFalse(self.save_path.exists())

    def test_multiple_same_size_renamed_nfos_require_one_unique_piece_match(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Release.NFO', b'good')])
        first = self.add_source(self.source.stem + '.nfo', b'good')
        second = self.add_source('Extras/Other.NFO', b'evil')
        plan = self.prepare()
        self.assertEqual(plan['files'][1]['source'], str(first))
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        self.assertEqual(first.read_bytes(), b'good')
        self.assertEqual(second.read_bytes(), b'evil')
        self.assertFalse(self.save_path.exists())

    def test_linked_torrent_companion_needs_stable_video_hardlink_for_preview_and_recheck(self):
        from linkcheck import linked_inventory

        release = self.torrents / 'Original'
        release.mkdir()
        anchor = release / 'Original.mkv'
        self.hardlink(self.source, anchor)
        nfo = release / 'old.nfo'
        nfo.write_bytes(b'good')
        file = linked_inventory._file(nfo, self.data, self.torrents)
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Release.NFO', b'good')])
        with patch.object(linked_inventory, 'lookup', return_value=[(file, str(anchor))]):
            self.assertEqual(self.prepare()['files'][1]['source'], str(nfo))
            regenerated = self.add_source('Release.NFO', b'kodi')
            plan = self.prepare()
            self.assertEqual(regenerated.read_bytes(), b'kodi')
        self.assertEqual(plan['files'][1]['source'], str(nfo))
        self.assertEqual(plan['files'][1]['torrent_anchor'], str(anchor))
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))
        anchor.unlink()
        anchor.write_bytes(self.content)
        with self.assertRaises(ClientError):
            torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel)
        self.assertFalse(self.save_path.exists())

    def test_exact_subtitle_basename_has_priority_over_radarr_suffix(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Other.Release.en.srt', b'good')])
        original = self.add_source('Other.Release.en.srt', b'good')
        self.add_source(self.source.stem + '.en.srt', b'evil')
        self.assertEqual(self.prepare()['files'][1]['source'], str(original))

    def test_no_main_video_reports_missing_video_including_sample_only(self):
        for files in ([('release.nfo', b'metadata')], [('sample.mkv', self.content)]):
            self.meta = metainfo(files)
            with self.subTest(files=files), patch.object(torrent_import_plan, '_verify') as verify:
                with self.assertRaisesRegex(ClientError, 'keine unterstützte Hauptvideodatei'):
                    self.prepare()
                verify.assert_not_called()
        self.assertFalse(self.save_path.exists())

    def test_multiple_main_videos_report_count_without_selecting_matching_size(self):
        self.meta = metainfo([('one.mkv', self.content), ('two.mp4', b'other')])
        with patch.object(torrent_import_plan, '_verify') as verify:
            with self.assertRaisesRegex(ClientError, 'enthält 2 Hauptvideodateien.*genau eine'):
                self.prepare()
            verify.assert_not_called()
        self.assertFalse(self.save_path.exists())

    def test_empty_radarr_movie_has_specific_error_before_piece_hashing(self):
        self.source.write_bytes(b'')
        with patch.object(torrent_import_plan, '_verify') as verify:
            with self.assertRaisesRegex(ClientError, r'Radarr-Filmdatei ist leer \(0 Byte\)'):
                self.prepare()
            verify.assert_not_called()
        self.assertFalse(self.save_path.exists())

    def test_main_size_mismatch_reports_exact_sizes_and_keeps_strict_film_gate(self):
        # A one-byte difference is less than 1%, but that exception only covers
        # absent NFO/subtitle files, never a different main movie.
        for radarr_size, torrent_size in ((1234, 1235), (1235, 1234)):
            self.source.write_bytes(b'V' * radarr_size)
            self.meta = metainfo([('Other.Release.mkv', b'V' * torrent_size)])
            with self.subTest(radarr_size=radarr_size), patch.object(torrent_import_plan, '_verify') as verify:
                with self.assertRaises(ClientError) as caught:
                    self.prepare()
                message = str(caught.exception)
                self.assertIn(f"Torrent {torrent_size:,} Byte".replace(',', '.'), message)
                self.assertIn(f"Radarr {radarr_size:,} Byte".replace(',', '.'), message)
                self.assertIn('Differenz 1 Byte', message)
                self.assertIn('99-%-Regel gilt nur für fehlende NFO-/Untertiteldateien', message)
                for private_value in (str(self.source), str(self.save_path), 'Other.Release',
                                      'announce.rocket.example', 'secret-passkey'):
                    self.assertNotIn(private_value, message)
                verify.assert_not_called()
            self.assertFalse(self.save_path.exists())

    def test_samples_must_be_present_and_piece_verified(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('Sample/sample.mkv', b'sample')])
        with self.assertRaises(ClientError):
            self.prepare()
        sample = self.add_source('Sample/sample.mkv', b'sample')
        plan = self.prepare()
        self.assertEqual(plan['files'][1]['kind'], 'other')
        self.assertEqual(plan['files'][1]['source'], str(sample))

    def test_existing_identical_copy_is_a_conflict_not_an_overwrite(self):
        target = self.save_path / 'Release' / 'Other.Release.mkv'
        target.parent.mkdir(parents=True)
        target.write_bytes(self.content)
        inode = target.stat().st_ino
        with self.assertRaisesRegex(ClientError, 'Zielkonflikt'):
            self.prepare()
        self.assertEqual(target.stat().st_ino, inode)
        self.assertEqual(target.read_bytes(), self.content)

    def test_existing_same_inode_is_allowed(self):
        target = self.save_path / 'Release' / 'Other.Release.mkv'
        target.parent.mkdir(parents=True)
        self.hardlink(self.source, target)
        plan = self.prepare()
        self.assertTrue(plan['files'][0]['already_linked'])
        self.assertTrue(torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel))

    def test_symlink_source_and_destination_ancestors_are_blocked(self):
        moved = self.source.with_suffix('.original')
        self.source.rename(moved)
        self.symlink(moved, self.source)
        with self.assertRaises(ClientError):
            self.prepare()
        self.source.unlink()
        moved.rename(self.source)
        self.symlink(self.source.parent, self.torrents / 'Chosen', directory=True)
        with self.assertRaises(ClientError):
            self.prepare()

    def test_other_radarr_movie_directory_is_not_used(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.nfo', b'nfo')])
        other = self.add_source('OtherFilm/other.mkv', b'other video')
        self.add_source('OtherFilm/release.nfo', b'nfo')
        self.library.append(dict(id=8, movieFile=dict(path=str(other))))
        with self.assertRaisesRegex(ClientError, 'fehlt'):
            self.prepare()

    def test_shared_radarr_film_folder_is_ambiguous(self):
        other = self.add_source('other.mkv', b'other video')
        self.library.append(dict(id=8, movieFile=dict(path=str(other))))
        with self.assertRaisesRegex(ClientError, 'Mehrere Radarr-Filme'):
            self.prepare()

    def test_only_three_source_subdirectories_and_256_files_are_scanned(self):
        self.meta = metainfo([('Other.Release.mkv', self.content), ('release.nfo', b'nfo')])
        too_deep = self.add_source('one/two/three/four/release.nfo', b'nfo')
        with self.assertRaisesRegex(ClientError, 'fehlt'):
            self.prepare()
        allowed = self.add_source('one/two/three/release.nfo', b'nfo')
        self.assertEqual(self.prepare()['files'][1]['source'], str(allowed))
        for index in range(255):
            self.add_source(f'file-{index}.txt', b'x')
        with self.assertRaisesRegex(ClientError, '256'):
            self.prepare()
        self.assertTrue(too_deep.exists())

    def test_live_radarr_path_must_match_saved_snapshot(self):
        self.library[0]['movieFile']['path'] = str(self.source.with_name('Renamed.mkv'))
        with self.assertRaisesRegex(ClientError, 'Dateipfad hat sich geändert'):
            self.prepare()

    def test_verify_rejects_stale_signatures_hashes_metadata_and_new_target(self):
        plan = self.prepare()
        for key, value in (('sha256', '0' * 64), ('target', str(self.torrents / 'unexpected')),
                           ('source_signature', 'stale'), ('relative_path', '../escape')):
            changed = copy.deepcopy(plan)
            changed['files'][0][key] = value
            with self.subTest(key=key), self.assertRaises(ClientError):
                torrent_import_plan.verify_import_plan(self.config, changed, None, self.cancel)
        changed = copy.deepcopy(plan)
        changed['infohash'] = '0' * 40
        with self.assertRaises(ClientError):
            torrent_import_plan.verify_import_plan(self.config, changed, None, self.cancel)
        target = Path(plan['files'][0]['target'])
        target.parent.mkdir(parents=True)
        target.write_bytes(b'new foreign file')
        with self.assertRaisesRegex(ClientError, 'Zielkonflikt'):
            torrent_import_plan.verify_import_plan(self.config, plan, None, self.cancel)
        self.assertEqual(target.read_bytes(), b'new foreign file')

    def test_source_change_after_piece_read_is_detected(self):
        original = os.read
        changed = False
        def mutate_after_read(fd, size):
            nonlocal changed
            block = original(fd, size)
            if block and not changed:
                changed = True
                self.source.write_bytes(b'X' * len(self.content))
            return block
        with patch.object(torrent_import_plan.os, 'read', side_effect=mutate_after_read):
            with self.assertRaises(ClientError):
                self.prepare()
        self.assertFalse(self.save_path.exists())

    def test_cancellation_and_invalid_options_do_not_change_files(self):
        self.cancel.set()
        with self.assertRaisesRegex(ClientError, 'abgebrochen'):
            self.prepare()
        self.cancel.clear()
        for kwargs in (dict(movie_id=True), dict(category=None), dict(tags='tag'), dict(tags=['bad,tag'])):
            with self.subTest(kwargs=kwargs), self.assertRaises(ClientError):
                self.prepare(**kwargs)
        def stop(data):
            self.cancel.set()
        with self.assertRaisesRegex(ClientError, 'abgebrochen'):
            self.prepare(progress=stop)
        self.assertEqual(self.source.read_bytes(), self.content)
        self.assertFalse(self.save_path.exists())


if __name__ == '__main__':
    unittest.main()
