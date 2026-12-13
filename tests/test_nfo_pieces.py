import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from linkcheck.clients import ClientError
from linkcheck.nfo_pieces import verify_nfo_pieces
from linkcheck.scanner import _Cancelled, _inspect
from linkcheck.torrent_meta import parse_torrent
from tests.test_torrent_import_plan import bencode, metainfo


class NfoPieceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd() if os.name == 'nt' else None)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cancel = threading.Event()

    def prepare(self, files, size=8):
        self.metadata = parse_torrent(bencode(metainfo(files, piece_length=size)))
        self.sources = []
        for name, data in files:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            self.sources.append(_inspect(path, self.root, (self.root,)))

    def check(self, missing):
        return verify_nfo_pieces(self.metadata, self.sources, missing, self.cancel)

    def read_bytes(self, missing):
        original, blocks = os.read, []

        def track(fd, size):
            block = original(fd, size)
            blocks.append(block)
            return block

        with patch('linkcheck.nfo_pieces.os.read', side_effect=track):
            counts = self.check(missing)
        self.assertEqual(sum(counts), sum(map(len, blocks)))
        return b''.join(blocks)

    def change(self, index, data):
        path = self.sources[index].path
        path.write_bytes(data)
        self.sources[index] = _inspect(path, self.root, (self.root,))

    def test_only_intersecting_pieces_including_video_tail_and_head(self):
        self.prepare([('video.mkv', b'a' * 29), ('release.NFO', b'x' * 9),
                      ('next.mkv', b'b' * 58), ('untouched.mkv', b'other')], 16)
        self.sources[-1] = None
        self.change(0, b'c' * 16 + b'a' * 13)
        self.assertEqual(self.read_bytes({1}), b'a' * 13 + b'x' * 9 + b'b' * 10)
        self.change(2, b'd' + b'b' * 57)
        with self.assertRaisesRegex(ClientError, 'Piece 3'):
            self.check({1})

    def test_shared_piece_read_once_for_two_nfos_and_empty_file(self):
        self.prepare([('E01.nfo', b'1'), ('a.srt', b''), ('E02.nfo', b'22'), ('a.mkv', b'a' * 21)])
        self.sources[1] = None
        self.assertEqual(self.read_bytes({0, 2}), b'122aaaaa')
        self.change(0, b'z')
        with self.assertRaisesRegex(ClientError, 'Piece 1'):
            self.check({2})

    def test_nfo_across_many_pieces_rejects_bad_middle_piece(self):
        self.prepare([('film.mkv', b'123'), ('release.nfo', b'a' * 24), ('fr.srt', b'45')])
        self.assertEqual(self.read_bytes({1}), b'123' + b'a' * 24 + b'45')
        self.change(1, b'a' * 9 + b'b' + b'a' * 14)
        with self.assertRaisesRegex(ClientError, 'Piece 2'):
            self.check({1})

    def test_disjoint_pieces_and_final_short_piece(self):
        self.prepare([('first.nfo', b'123'), ('film.mkv', b'a' * 37), ('last.nfo', b'x')])
        self.assertEqual(self.read_bytes({0, 2}), b'123aaaaax')
        self.sources[1] = None
        self.assertEqual(self.read_bytes({2}), b'x')
        with self.assertRaises(ClientError):
            self.check({0})

    def test_aligned_nfo_needs_no_neighbor(self):
        self.prepare([('film.mkv', b'a' * 24), ('a.nfo', b'abcdefgh'), ('b.srt', b'z')])
        self.sources[0] = self.sources[2] = None
        self.assertEqual(self.read_bytes({1}), b'abcdefgh')

    def test_required_sources_must_exist_and_match_exact_lengths(self):
        self.prepare([('a.mkv', b'1234'), ('a.nfo', b'1234')])
        for index in (0, 1):
            with self.subTest(index=index):
                original = self.sources[index]
                self.sources[index] = None
                with self.assertRaises(ClientError):
                    self.check({1})
                self.sources[index] = original
                self.change(index, b'12345')
                with self.assertRaises(ClientError):
                    self.check({1})
                self.change(index, b'1234')

    def test_invalid_selection_or_metadata_never_reads_files(self):
        self.prepare([('film.mkv', b'ab'), ('empty.nfo', b''), ('a.nfo', b'123')])
        with patch('linkcheck.nfo_pieces.os.read') as read:
            for selection in ({-1}, {0}, {1}, {3}, {False}, {'2'}, {2, 0}):
                with self.subTest(selection=selection), self.assertRaises(ClientError):
                    self.check(selection)
            self.metadata['pieces'] = b''
            with self.assertRaises(ClientError):
                self.check({2})
            read.assert_not_called()

    def test_changed_source_before_and_during_verification(self):
        self.prepare([('film.mkv', b'1234'), ('a.nfo', b'1234')])
        path = self.sources[0].path
        original = os.read

        def read(fd, size):
            block = original(fd, size)
            if path.stat().st_mtime_ns == self.sources[0].st.st_mtime_ns and block == b'1234':
                os.utime(path, (1000000000, 1000000000))
            return block

        with patch('linkcheck.nfo_pieces.os.read', side_effect=read), self.assertRaises(ClientError):
            self.check({1})
        with self.assertRaises(ClientError):
            self.check({1})

    def test_previously_read_file_is_checked_again_after_later_reads(self):
        self.prepare([('film.mkv', b'1234'), ('a.nfo', b'ABCD')])
        original = os.read

        def read(fd, size):
            block = original(fd, size)
            if block == b'ABCD':
                os.utime(self.sources[0].path, (1000000000, 1000000000))
            return block

        with patch('linkcheck.nfo_pieces.os.read', side_effect=read), self.assertRaises(ClientError):
            self.check({1})

    def test_short_reads_and_redaction(self):
        self.prepare([('a.nfo', b'1234')])
        with patch('linkcheck.nfo_pieces.os.read', return_value=b''), self.assertRaises(ClientError):
            self.check({0})
        with patch('linkcheck.nfo_pieces.os.read', side_effect=OSError('secret-identity')):
            with self.assertRaises(ClientError) as caught:
                self.check({0})
            self.assertNotIn('secret', str(caught.exception))

    def test_cancellation_before_and_between_reads(self):
        self.prepare([('a.nfo', b'123456789')])
        self.cancel.set()
        with self.assertRaises(_Cancelled):
            self.check({0})
        self.cancel.clear()
        original = os.read

        def read(fd, size):
            self.cancel.set()
            return original(fd, size)

        with patch('linkcheck.nfo_pieces.os.read', side_effect=read) as reader:
            with self.assertRaises(_Cancelled):
                self.check({0})
            self.assertEqual(reader.call_count, 1)

    @unittest.skipIf(os.name == 'nt', 'Windows symlinks require special privileges.')
    def test_symlink_swap_of_adjacent_file_or_parent_is_rejected(self):
        self.prepare([('video.mkv', b'123'), ('info/a.nfo', b'456')])
        video = self.sources[0].path
        video.rename(self.root / 'moved.mkv')
        video.symlink_to(self.root / 'moved.mkv')
        with self.assertRaises(ClientError):
            self.check({1})
        video.unlink()
        (self.root / 'moved.mkv').rename(video)
        self.sources[0] = _inspect(video, self.root, (self.root,))
        folder = self.sources[1].path.parent
        folder.rename(self.root / 'real')
        folder.symlink_to(self.root / 'real', target_is_directory=True)
        with self.assertRaises(ClientError):
            self.check({1})
