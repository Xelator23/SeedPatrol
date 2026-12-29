"""NFO-only diagnostics must never turn a candidate into an eligible import."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck.torrent_verify import verify_candidate
from tests.test_torrent_import_plan import bencode, metainfo


class NfoConflictTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.folder = root / 'media' / 'Show' / 'S01'
        self.folder.mkdir(parents=True)
        self.config = SimpleNamespace(data_root=str(root), movie_root=str(root / 'media'),
                                      series_root=str(root / 'media'))
        self.video = self.folder / 'Local.S01E01.mkv'
        self.nfo = self.folder / 'Release.S01E01.nfo'
        self.content = b'v' * 10000
        self.video.write_bytes(self.content)
        self.nfo.write_bytes(b'wrong')
        self.file = ('Release.S01E01.mkv', self.content)
        self.sidecar = (self.nfo.name, b'right')

    def check(self, files, *, series=False, progress=None):
        rows = [dict(id=i, title='Show', path=str(self.folder.parent), series_id=18, season=1, tvdb_id=25,
                     hasFile=True, movieFile=dict(id=i, path=str(file)),
                     episodes=[dict(id=i, number=i, season=1, title='Episode')])
                for i, file in enumerate(sorted(self.folder.glob('*.mkv')), 1)]
        return verify_candidate(self.config, bencode(metainfo(files, piece_length=100)), rows[0], rows,
                                str(self.video), progress, Event(), series=series)

    def assert_conflict(self, result, expected):
        self.assertIn(result['status'], ('mismatch', 'unverifiable'))
        self.assertEqual(result.get('nfo_conflict'), expected, result)
        self.assertFalse(result['film_complete'])
        self.assertFalse(result['complete'])
        self.assertEqual(result['verified_bytes'], 0)

    def test_isolated_nfo_size_and_checksum_mismatch_are_confirmed(self):
        for series in (False, True):
            for value in (b'wrong', b'bigger'):
                with self.subTest(series=series, value=value):
                    self.nfo.write_bytes(value)
                    result = self.check([self.file, self.sidecar], series=series)
                    self.assert_conflict(result, 'confirmed')
                    self.assertEqual(result['diagnostics']['checked_bytes'], len(self.content))

    def test_same_size_or_size_conflict_on_shared_boundary_remains_probable(self):
        for series in (False, True):
            for value in (b'wrong', b'bigger'):
                with self.subTest(series=series, value=value):
                    self.nfo.write_bytes(value)
                    result = self.check([self.sidecar, self.file], series=series)
                    self.assert_conflict(result, 'probable')
                    self.assertEqual(result['diagnostics']['files'][1]['verified_bytes'], 9905)

    def test_trailing_boundary_requires_99_percent_of_each_video(self):
        for size, accepted in ((10001, True), (999, False), (10, False)):
            self.video.write_bytes(b'x' * size)
            result = self.check([(self.file[0], b'x' * size), self.sidecar])
            if accepted:
                self.assert_conflict(result, 'probable')
            else:
                self.assertNotIn('nfo_conflict', result)

    def test_missing_ambiguous_identical_and_duplicate_nfos_are_excluded(self):
        files = [self.file, self.sidecar]
        self.nfo.unlink()
        self.assertNotIn('nfo_conflict', self.check(files))
        self.assertNotIn('nfo_conflict', self.check(list(reversed(files))))
        self.nfo.write_bytes(b'right')
        self.assertNotIn('nfo_conflict', self.check(files))
        self.nfo.unlink()
        for name in ('one.nfo', 'two.nfo'):
            (self.folder / name).write_bytes(b'wrong')
        self.assertNotIn('nfo_conflict', self.check(files))
        (self.folder / 'two.nfo').unlink()
        files += [('Other.nfo', b'other')]
        self.assertNotIn('nfo_conflict', self.check(files))

    def test_extra_must_be_verified_even_after_an_isolated_bad_nfo(self):
        files = [self.file, ('Release.nfo', b'a' * 100), ('release.sfv', b'ok')]
        self.nfo.write_bytes(b'b' * 100)
        extra = self.folder / 'release.sfv'
        self.assertNotIn('nfo_conflict', self.check(files))
        extra.write_bytes(b'no')
        self.assertNotIn('nfo_conflict', self.check(files))
        extra.write_bytes(b'ok')
        self.assert_conflict(self.check(files), 'confirmed')
        self.assertNotIn('nfo_conflict', self.check([self.file, self.sidecar, ('release.sfv', b'ok')]))

    def test_independent_failure_disqualifies_even_when_over_99_percent_verified(self):
        self.content *= 5
        self.video.write_bytes(self.content[:-1] + b'x')
        for value in (b'wrong', b'bigger'):
            self.nfo.write_bytes(value)
            result = self.check([self.sidecar, (self.file[0], self.content)])
            self.assertGreater(result['diagnostics']['checked_bytes'], len(self.content) * .99)
            self.assertNotIn('nfo_conflict', result)

    def test_ordinary_bad_video_stops_at_first_piece(self):
        self.video.write_bytes(b'x' * len(self.content))
        with patch('linkcheck.candidate_pieces.partial_proof') as partial:
            result = self.check([self.file, self.sidecar])
        self.assertEqual(result['status'], 'mismatch')
        self.assertNotIn('nfo_conflict', result)
        partial.assert_not_called()

    def test_bad_initial_boundary_and_wrong_film_stop_at_first_independent_failure(self):
        self.video.write_bytes(b'x' * len(self.content))
        original_read, reads = os.read, []

        def track(fd, size):
            block = original_read(fd, size)
            reads.append(len(block))
            return block

        with patch('linkcheck.candidate_pieces.os.read', side_effect=track):
            result = self.check([self.sidecar, self.file])
        self.assertNotIn('nfo_conflict', result)
        self.assertEqual(result['status'], 'mismatch')
        self.assertEqual(sum(reads), 200)

    def test_size_conflict_must_still_exist_after_check(self):
        self.nfo.write_bytes(b'changed')
        result = self.check([self.file, self.sidecar], progress=lambda _: self.nfo.unlink(missing_ok=True))
        self.assertNotIn('nfo_conflict', result)

    def test_sonarr_pack_must_prove_all_remaining_episodes(self):
        second = self.folder / 'Local.S01E02.mkv'
        second.write_bytes(self.content)
        files = [self.file, self.sidecar, ('Release.S01E02.mkv', self.content)]
        self.assert_conflict(self.check(files, series=True), 'probable')
        second.write_bytes(b'x' * len(self.content))
        self.assertNotIn('nfo_conflict', self.check(files, series=True))
