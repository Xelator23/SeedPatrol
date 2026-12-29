import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from linkcheck.candidate_pieces import choose_source, partial_proof
from linkcheck.clients import ClientError
from linkcheck.scanner import _Cancelled, _inspect
from linkcheck.torrent_meta import parse_torrent
from tests.test_torrent_import_plan import bencode, metainfo


class CandidatePieceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cancel, self.updates = Event(), []

    def local(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return _inspect(path, self.root, (self.root,))

    def prepare(self, *parts, size=4):
        files = [(f'file-{i}', data) for i, data in enumerate(parts)]
        self.metadata = parse_torrent(bencode(metainfo(files, piece_length=size)))
        self.sources = [self.local(*entry) for entry in files]

    def proof(self):
        return partial_proof(self.metadata, self.sources, self.updates.append, self.cancel)

    def select(self, index, *choices):
        return choose_source(self.metadata, self.sources, index, choices, self.cancel)

    def test_only_complete_pieces_read_across_gaps_and_at_short_tail(self):
        self.prepare(b'aaaaa', b'?', b'bb', b'ccc', b'', b'ddd', b'?', b'eeeee!')
        self.sources[1] = self.sources[4] = self.sources[6] = None
        original, blocks = os.read, []

        def track(fd, size):
            block = original(fd, size)
            blocks.append(block)
            return block

        with patch('linkcheck.candidate_pieces.os.read', side_effect=track):
            self.assertEqual(self.proof(), ([4, 0, 0, 3, 0, 1, 0, 5], set()))
        self.assertEqual(b''.join(blocks), b'aaaacccdeeee!')
        self.assertEqual(self.updates[-1]['bytes_done'], 13)
        self.assertEqual(self.updates[-1]['bytes_total'], 13)
        self.assertNotIn('file-', str(self.updates))
        self.assertNotIn(str(self.root), str(self.updates))

    def test_bad_shared_piece_gets_no_credit_for_either_file(self):
        self.prepare(b'12345', b'6789', b'abc')
        self.sources[1] = self.local('wrong', b'6X89')
        self.assertEqual(self.proof(), ([4, 1, 3], {0, 1}))
        self.sources[2] = self.local('tail', b'abX')
        self.assertEqual(self.proof(), ([4, 0, 0], {0, 1, 2}))

    def test_missing_and_short_files_do_not_shift_later_offsets(self):
        self.prepare(b'abc', b'*', b'defg', b'x')
        self.sources[0] = self.sources[3] = None
        self.assertEqual(self.proof(), ([0, 0, 4, 0], set()))
        self.sources[2] = self.local('short', b'def')
        with patch('linkcheck.candidate_pieces.os.read') as read:
            self.assertEqual(self.proof(), ([0] * 4, set()))
            read.assert_not_called()

    def test_choice_needs_unique_matching_evidence_and_respects_neighbors(self):
        self.prepare(b'abc', b'de', b'fgh')
        correct, self.sources[1] = self.sources[1], None
        other = self.local('wrong', b'dX')
        self.assertIs(self.select(1, other, correct), correct)
        self.assertIsNone(self.sources[1])
        self.assertIsNone(self.select(1, other))
        self.assertIsNone(self.select(1, correct, self.local('duplicate', b'de')))
        self.sources[2] = None
        self.assertIsNone(self.select(1, correct, other))
        self.sources[0] = None
        self.assertIsNone(self.select(1, correct))

    def test_interior_piece_identifies_renamed_file_without_adjacent_files(self):
        self.prepare(b'abc', b'defghi', b'jkl')
        correct = self.sources[1]
        self.sources = [None] * 3
        self.assertIs(self.select(1, self.local('wrong', b'defXhi'), correct), correct)
        self.assertIsNone(self.select(1, self.local('short', b'defgh')))

    def test_invalid_or_excessive_choices_no_reads(self):
        self.prepare(b'abc', b'')
        with patch('linkcheck.candidate_pieces.os.read') as read:
            self.assertIsNone(self.select(0, *([self.sources[0]] * 9)))
            self.assertIsNone(self.select(1, self.sources[1]))
            self.assertIsNone(self.select(-1, self.sources[1]))
            self.assertIsNone(self.select(True, self.sources[1]))
            self.metadata['pieces'] = b'bad'
            with self.assertRaises(ClientError):
                self.proof()
            read.assert_not_called()

    def test_probe_is_bounded_and_does_not_guess_matching_prefix(self):
        self.prepare(b'abcdefghijkl')
        other = self.local('wrong', b'abcdefghijkX')
        with patch('linkcheck.candidate_pieces._PROBE_BYTES', 8):
            self.assertIsNone(self.select(0, other, self.sources[0]))

    def test_cancellation_and_read_errors_never_return_partial_success(self):
        self.prepare(b'abcdefgh')
        self.cancel.set()
        with self.assertRaises(_Cancelled):
            self.select(0, self.sources[0])
        with self.assertRaises(_Cancelled):
            self.proof()
        self.cancel.clear()
        with patch('linkcheck.candidate_pieces.os.read', side_effect=OSError('private-passkey')):
            with self.assertRaises(ClientError) as caught:
                self.proof()
            self.assertNotIn('private', str(caught.exception))
        with patch('linkcheck.candidate_pieces.os.read', return_value=b''):
            with self.assertRaises(ClientError):
                self.proof()
        with patch('linkcheck.candidate_pieces.os.read', side_effect=lambda *args: self.cancel.set() or b'abcd'):
            with self.assertRaises(_Cancelled):
                self.proof()

    def test_already_read_source_rechecked_before_return(self):
        self.prepare(b'1234', b'abcd')
        original = os.read

        def read(fd, size):
            block = original(fd, size)
            if block == b'abcd':
                os.utime(self.sources[0].path, (1000000000, 1000000000))
            return block

        with patch('linkcheck.candidate_pieces.os.read', side_effect=read):
            with self.assertRaises(ClientError):
                self.proof()
