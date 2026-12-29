from contextlib import ExitStack
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck import torrent_import_plan
from linkcheck.clients import ClientError
from linkcheck.scanner import _Cancelled
from linkcheck.torrent_verify import verify_candidate
from tests.test_torrent_import_plan import bencode, metainfo


class CandidateVerificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.movie_root = self.root / 'movies'
        self.source = self.movie_root / 'Local Film' / 'Renamed Radarr Film.mkv'
        self.source.parent.mkdir(parents=True)
        self.content = b'0123456789abcdefghijklmno'
        self.source.write_bytes(self.content)
        # Deliberately no torrent_root, save_path, category or repair flag.
        self.config = SimpleNamespace(data_root=str(self.root), movie_root=str(self.movie_root))
        self.movie = dict(id=7, title='Film', hasFile=True, movieFile=dict(path=str(self.source)))
        self.library = [deepcopy(self.movie)]
        self.meta = metainfo([('Original.Release.mkv', self.content)])
        self.cancel = threading.Event()
        self.progress = []

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, **changes):
        arguments = dict(config=self.config, torrent_bytes=bencode(self.meta), raw_movie=self.movie,
                         library=self.library, expected_path=str(self.source), progress=self.progress.append,
                         cancel=self.cancel)
        arguments.update(changes)
        return verify_candidate(**arguments)

    def extra(self, name, data):
        path = self.source.parent / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_matched_readonly_source_requires_no_target_or_write_permission(self):
        original_open = os.open
        def readonly_open(path, flags, *args, **kwargs):
            self.assertFalse(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            return original_open(path, flags, *args, **kwargs)
        before = self.source.stat()
        with ExitStack() as stack:
            for name in ('link', 'unlink', 'remove', 'replace', 'rename', 'mkdir', 'makedirs', 'write'):
                stack.enter_context(patch.object(os, name, side_effect=AssertionError('No write operation')))
            stack.enter_context(patch.object(os, 'open', side_effect=readonly_open))
            stack.enter_context(patch.object(os, 'statvfs', create=True, side_effect=AssertionError('No mount-write check')))
            stack.enter_context(patch.object(torrent_import_plan, '_Paths', side_effect=AssertionError('No destination')))
            stack.enter_context(patch.object(torrent_import_plan, 'RadarrClient', side_effect=AssertionError('No API')))
            result = self.check()
        self.assertEqual(result['status'], 'matched')
        self.assertTrue(result['film_complete'])
        self.assertTrue(result['complete'])
        self.assertEqual(result['verified_bytes'], len(self.content))
        self.assertNotIn('video_count', result)
        after = self.source.stat()
        self.assertEqual((before.st_ino, before.st_size, before.st_nlink, before.st_mtime_ns),
                         (after.st_ino, after.st_size, after.st_nlink, after.st_mtime_ns))
        self.assertTrue(self.progress)
        self.assertEqual(self.progress[-1]['bytes_done'], len(self.content))
        self.assertTrue(all(row['phase'] == 'candidate_verify' for row in self.progress))
        self.assertNotIn(str(self.source), str(self.progress))

    def test_exact_main_size_mismatch_is_rejected_before_hash_reads(self):
        self.source.write_bytes(b'V' * 1234)
        self.meta = metainfo([('Different.mkv', b'V' * 1235)])
        with patch.object(os, 'read', side_effect=AssertionError('No data read for wrong main size')):
            result = self.check()
        self.assertEqual(result['status'], 'mismatch')
        self.assertIn('Torrent 1.235 Byte', result['reason'])
        self.assertIn('Radarr 1.234 Byte', result['reason'])
        self.assertEqual(result['verified_bytes'], 0)
        self.assertFalse(result['film_complete'])

    def test_equal_size_wrong_bytes_is_piece_mismatch_and_no_cache_shortcut(self):
        self.assertEqual(self.check()['status'], 'matched')
        self.source.write_bytes(b'X' * len(self.content))
        result = self.check()
        self.assertEqual(result['status'], 'mismatch')
        self.assertIn('Torrent-Piece', result['reason'])
        self.assertFalse(result['complete'])

    def test_cross_file_piece_proof_uses_renamed_subtitles_and_nfo(self):
        subtitle, nfo = b'German subtitle', b'original nfo'
        self.extra(self.source.stem + '.de.srt', subtitle)
        self.extra('Renamed.nfo', nfo)
        self.meta = metainfo([('Original.Release.mkv', self.content),
                              ('Original.Release.de.srt', subtitle), ('release.nfo', nfo)],
                             piece_length=len(self.content) + 2)
        result = self.check()
        self.assertEqual(result['status'], 'matched')
        self.assertEqual(result['verified_bytes'], len(self.content) + len(subtitle) + len(nfo))
        self.assertTrue(result['complete'])

    def test_missing_isolated_one_percent_nfo_subtitle_preserves_complete_film_evidence(self):
        self.content = b'V' * 9900
        self.source.write_bytes(self.content)
        self.meta = metainfo([('Original.Release.mkv', self.content), ('release.nfo', b'N' * 40),
                              ('Original.Release.de.srt', b'S' * 60)], piece_length=100)
        result = self.check()
        self.assertEqual(result['status'], 'matched')
        self.assertTrue(result['film_complete'])
        self.assertFalse(result['complete'])
        self.assertEqual(result['verified_bytes'], 9900)
        self.assertEqual(result['missing_nfo_count'], 1)
        self.assertEqual(result['missing_subtitle_count'], 1)
        self.assertIn('ungeprüft', result['reason'])
        self.assertFalse((self.source.parent / 'release.nfo').exists())

    def test_missing_boundary_piece_or_more_than_one_percent_is_unverifiable_not_mismatch(self):
        for size, nfo, piece in ((9900, 100, 4096), (9900, 101, 100)):
            with self.subTest(nfo=nfo, piece=piece):
                self.content = b'V' * size
                self.source.write_bytes(self.content)
                self.meta = metainfo([('Original.Release.mkv', self.content), ('release.nfo', b'N' * nfo)], piece_length=piece)
                result = self.check()
                self.assertEqual(result['status'], 'unverifiable')
                self.assertFalse(result['film_complete'])
                self.assertEqual(result['verified_bytes'], 0)
                self.assertIn('Torrent-Piece' if piece == 4096 else 'Mindestens 99 %', result['reason'])
                counts = result['diagnostics']
                self.assertEqual(counts['checked_bytes'], 8192 if piece == 4096 else 9900)
                self.assertEqual(counts['files'][0]['status'], 'partial' if piece == 4096 else 'verified')
                self.assertEqual(counts['files'][1]['status'], 'missing')
                self.assertEqual(counts['total_bytes'], size + nfo)

    def test_ambiguous_sidecar_and_missing_sample_are_unverifiable(self):
        self.extra('a.nfo', b'abc')
        self.extra('b.nfo', b'abc')
        for filename in ('release.nfo', 'sample.mkv'):
            self.meta = metainfo([('Original.Release.mkv', self.content), (filename, b'abc')])
            result = self.check()
            self.assertEqual(result['status'], 'unverifiable')
            reason, status = ('NFO nicht eindeutig', 'ambiguous') if filename.endswith('nfo') else ('Sample fehlt', 'missing')
            self.assertIn(reason, result['reason'])
            self.assertIn('3 Byte', result['reason'])
            self.assertEqual(result['diagnostics']['files'][1]['status'], status)
            self.assertEqual(result['diagnostics']['files'][1]['candidates'], 2 if status == 'ambiguous' else 0)
            self.assertNotIn(filename, result['reason'])

    def test_full_movie_plus_missing_sample_reports_evidence_without_import_approval(self):
        self.meta = metainfo([('Original.Release.mkv', self.content), ('Sample/private.mkv', b'abc')],
                             piece_length=len(self.content))
        result = self.check()
        self.assertEqual(result['status'], 'unverifiable')
        self.assertFalse(result['film_complete'])
        self.assertIn('Hauptfilm vollständig geprüft', result['reason'])
        self.assertEqual(result['diagnostics']['checked_bytes'], len(self.content))
        self.assertNotIn('private', str(result))
        self.assertNotIn(str(self.root), str(result))
        self.assertEqual(self.progress[-1]['bytes_done'], len(self.content))

    def test_bad_video_is_not_hidden_by_missing_sample(self):
        self.meta = metainfo([('Original.Release.mkv', self.content), ('Sample/private.mkv', b'abc')],
                             piece_length=5)
        self.source.write_bytes(b'X' * len(self.content))
        result = self.check()
        self.assertEqual(result['status'], 'mismatch')
        self.assertIn('Prüfblock weicht ab', result['reason'])
        self.assertIn('Sample fehlt', result['reason'])
        self.assertEqual(result['diagnostics']['checked_bytes'], 0)
        self.assertEqual([row['status'] for row in result['diagnostics']['files']], ['mismatch', 'missing'])

    def test_case_only_and_arbitrary_subtitle_renames(self):
        self.extra('Subs/original.de.SRT', b'abc')
        self.extra('Subs/umbenannt.ass', b'xyz')
        self.meta = metainfo([('Original.Release.mkv', self.content), ('Original.DE.srt', b'abc'),
                              ('Subs/release.ASS', b'xyz')])
        result = self.check()
        self.assertEqual(result['status'], 'matched')
        self.assertEqual([row['source'] for row in result['diagnostics']['files']], ['library', 'library', 'renamed'])
        self.assertEqual(result['diagnostics']['checked_bytes'], len(self.content) + 6)

    def test_wrong_leading_sidecar_does_not_hide_independent_video_proof(self):
        self.extra('original.nfo', b'bad!!')
        self.meta = metainfo([('original.nfo', b'good!'), ('Original.Release.mkv', self.content)], piece_length=5)
        result = self.check()
        self.assertEqual(result['status'], 'mismatch')
        self.assertEqual(result['diagnostics']['checked_bytes'], len(self.content))
        self.assertEqual([row['status'] for row in result['diagnostics']['files']], ['mismatch', 'verified'])
        self.assertFalse(result['film_complete'])

    def test_bad_shared_piece_only_credits_earlier_complete_pieces(self):
        self.extra('original.nfo', b'bad')
        self.meta = metainfo([('Original.Release.mkv', self.content), ('original.nfo', b'abc')], piece_length=7)
        result = self.check()
        self.assertEqual(result['status'], 'mismatch')
        self.assertEqual(result['diagnostics']['checked_bytes'], 21)
        self.assertEqual([row['status'] for row in result['diagnostics']['files']], ['mismatch', 'mismatch'])

    def test_unsupported_format_multiple_main_or_no_main_remain_unverifiable(self):
        cases = [metainfo([('one.mkv', self.content), ('two.mp4', b'other')]),
                 metainfo([('sample.mkv', self.content)]),
                 metainfo([('nfo.nfo', b'nfo')])]
        hybrid = deepcopy(self.meta)
        hybrid[b'info'][b'meta version'] = 2
        cases.append(hybrid)
        for metadata, reason in zip(cases, ('2 Hauptvideodateien', 'keine unterstützte Hauptvideodatei',
                                           'keine unterstützte Hauptvideodatei', 'v2- und Hybrid-Torrents')):
            with self.subTest(info=metadata[b'info'].keys()):
                result = self.check(torrent_bytes=bencode(metadata))
                self.assertEqual(result['status'], 'unverifiable')
                self.assertIn(reason, result['reason'])
        self.assertEqual(self.check(torrent_bytes=b'not-a-torrent')['status'], 'unverifiable')

    def test_changed_expected_path_missing_source_and_duplicate_library_are_unverifiable(self):
        self.assertEqual(self.check(expected_path=str(self.source.with_name('Other.mkv')))['status'], 'unverifiable')
        self.assertEqual(self.check(library=self.library * 2)['status'], 'unverifiable')
        self.source.unlink()
        self.assertEqual(self.check()['status'], 'unverifiable')

    def test_cancellation_before_and_during_read_propagates(self):
        self.cancel.set()
        with self.assertRaises(_Cancelled):
            self.check()
        self.cancel.clear()
        def cancel_on_progress(update):
            self.cancel.set()
        with self.assertRaises(_Cancelled):
            self.check(progress=cancel_on_progress)

    def test_same_size_mutation_during_read_is_unverifiable_even_if_piece_mismatches(self):
        original_read = os.read
        changed = False
        def mutate(fd, length):
            nonlocal changed
            data = original_read(fd, length)
            if not changed and data:
                changed = True
                self.source.write_bytes(b'Z' * len(self.content))
            return data
        with patch.object(os, 'read', side_effect=mutate):
            result = self.check()
        self.assertEqual(result['status'], 'unverifiable')
        self.assertFalse(result['film_complete'])

    def test_failure_messages_do_not_include_raw_os_errors_or_private_paths(self):
        with patch.object(os, 'read', side_effect=OSError('private-passkey https://private.example/secret /private/path')):
            result = self.check()
        self.assertEqual(result['status'], 'unverifiable')
        for private in ('private-passkey', 'private.example', '/private/path', str(self.source)):
            self.assertNotIn(private, str(result))

    def test_unexpected_client_error_path_remains_generic(self):
        for reason in ('Unexpected /private/path: secret', 'Unexpected C:\\private\\film.mkv: secret'):
            with self.subTest(reason=reason), patch('linkcheck.torrent_verify._verify', side_effect=ClientError(reason)):
                result = self.check()
                self.assertEqual(result['status'], 'unverifiable')
                self.assertNotIn('private', result['reason'])
                self.assertNotIn('secret', result['reason'])

    def test_symlink_source_is_unverifiable(self):
        actual = self.source.with_suffix('.actual')
        self.source.rename(actual)
        try:
            self.source.symlink_to(actual)
        except OSError as error:
            if os.name == 'nt' and getattr(error, 'winerror', None) in (5, 1314):
                self.skipTest('Windows symlink privilege unavailable')
            raise
        self.assertEqual(self.check()['status'], 'unverifiable')


if __name__ == '__main__':
    unittest.main()
