"""Use only synthetic film files in a temporary directory."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from linkcheck.clients import ClientError
from linkcheck.repair_fs import _Directory
from linkcheck.scanner import _inspect
from linkcheck.srrdb_stage import stage_nfo


class SrrdbStageTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.folder = root / 'movies' / 'Film'
        self.folder.mkdir(parents=True)
        self.movie = self.folder / 'Film [1080p].mkv'
        self.movie.write_bytes(b'VIDEO')
        self.video = _inspect(self.movie, root, (root / 'movies',))
        self.old = self.folder / 'release.NfO'
        self.old.write_bytes(b'old nfo')
        self.payload = b'new nfo\r\n\xff'
        self.link = root / 'other.nfo'

    def assert_clean(self):
        self.assertEqual(list(self.folder.glob('*.tmp')), [])
        self.assertEqual(self.old.read_bytes(), b'old nfo')

    def test_only_commit_replaces_the_single_entry_with_the_same_name(self):
        (self.folder / 'Film-sample.mp4').write_bytes(b'SAMPLE')
        (self.folder / 'Subs').mkdir()
        (self.folder / 'Subs' / 'other.nfo').write_bytes(b'EXTRA')
        with stage_nfo(self.video, self.payload) as staged:
            self.assertEqual(staged.old.path, self.old)
            self.assertEqual(staged.source.path.parent, self.folder)
            self.assertNotEqual(staged.source.path.suffix.lower(), '.nfo')
            self.assertEqual(staged.source.path.read_bytes(), self.payload)
            self.assertEqual(self.old.read_bytes(), b'old nfo')
            staged.commit(self.old.name)
            self.assertFalse(staged.source.path.exists())
            self.assertEqual(self.old.stat().st_ino, staged.source.st.st_ino)
            with self.assertRaises(ClientError):
                staged.commit(self.old.name)
        self.assertEqual(self.old.read_bytes(), self.payload)
        self.assertEqual(self.movie.read_bytes(), b'VIDEO')
        self.assertEqual((self.folder / 'Subs' / 'other.nfo').read_bytes(), b'EXTRA')

    def test_original_name_preserves_case_and_only_appears_at_commit(self):
        destination = self.folder / 'Scene-Original.NFO'
        with stage_nfo(self.video, self.payload) as staged:
            self.assertFalse(destination.exists())
            self.assertEqual(self.old.read_bytes(), b'old nfo')
            self.assertIsNone(staged.commit(destination.name))
            self.assertFalse(staged.source.path.exists())
        self.assertEqual({p.name for p in self.folder.iterdir()}, {destination.name, self.movie.name})
        self.assertEqual(destination.read_bytes(), self.payload)
        self.assertEqual(destination.stat().st_nlink, 1)

    def test_invalid_original_name_never_replaces(self):
        for invalid in ('../bad.nfo', 'sub/bad.nfo', r'sub\bad.nfo', 'film.mkv', 'NUL.nfo', 'AUX .nfo', '.nfo', ''):
            with self.subTest(name=invalid):
                with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
                    staged.commit(invalid)
                self.assert_clean()

    def test_name_claimed_after_scan_is_not_overwritten(self):
        destination = self.folder / 'release-new.nfo'
        link = _Directory.link

        def claim(directory, *args):
            destination.write_bytes(b'foreign')
            link(directory, *args)

        with self.assertRaisesRegex(ClientError, 'belegt'), stage_nfo(self.video, self.payload) as staged:
            with patch.object(_Directory, 'link', claim):
                staged.commit(destination.name)
        self.assert_clean()
        self.assertEqual(destination.read_bytes(), b'foreign')

    def test_old_nfo_linked_during_publication_is_preserved(self):
        destination = self.folder / 'release-new.nfo'
        link = _Directory.link

        def link_old(directory, *args):
            link(directory, *args)
            self.link.hardlink_to(self.old)

        with self.assertRaisesRegex(ClientError, 'Hardlink'), stage_nfo(self.video, self.payload) as staged:
            with patch.object(_Directory, 'link', link_old):
                staged.commit(destination.name)
        self.assert_clean()
        self.assertTrue(self.old.samefile(self.link))
        self.assertFalse(destination.exists())

    def test_failed_old_unlink_rolls_back_only_while_old_still_exists(self):
        destination = self.folder / 'release-new.nfo'
        unlink = _Directory.unlink
        for removed in (False, True):
            def fail(directory, name):
                if name == self.old.name:
                    if removed:
                        unlink(directory, name)
                    raise OSError('I/O')
                unlink(directory, name)

            with self.subTest(removed=removed):
                with self.assertRaises(ClientError) as error, stage_nfo(self.video, self.payload) as staged:
                    with patch.object(_Directory, 'unlink', fail):
                        staged.commit(destination.name)
                if removed:
                    self.assertIn('wurde ausgetauscht', str(error.exception))
                    self.assertFalse(self.old.exists())
                    self.assertEqual(destination.read_bytes(), self.payload)
                else:
                    self.assert_clean()
                    self.assertFalse(destination.exists())

    def test_ineffective_temp_unlink_retries_only_the_staged_name_and_keeps_old(self):
        destination = self.folder / 'release-new.nfo'
        unlink = _Directory.unlink
        attempted = []

        def skip_first(directory, name):
            attempted.append(name)
            if len(attempted) > 1:
                unlink(directory, name)

        with patch.object(_Directory, 'unlink', skip_first):
            with self.assertRaisesRegex(ClientError, 'temporäre'), stage_nfo(self.video, self.payload) as staged:
                staged.commit(destination.name)
        self.assertEqual(attempted, [staged.source.path.name, destination.name, staged.source.path.name])
        self.assertFalse(destination.exists())
        self.assert_clean()

    def test_cancel_or_failed_verification_never_replaces(self):
        with stage_nfo(self.video, self.payload) as staged:
            pass
        self.assert_clean()
        with self.assertRaises(ClientError):
            staged.commit(self.old.name)
        with self.assertRaisesRegex(ClientError, 'Torrent-Piece'):
            with stage_nfo(self.video, self.payload):
                raise ClientError('Torrent-Piece weicht ab')
        self.assert_clean()

    def test_rejects_empty_payload_missing_nfo_multiple_nfos_and_another_video(self):
        with self.assertRaises(ClientError), stage_nfo(self.video, b''):
            self.fail()
        for name in ('second.nfo', 'other.MP4'):
            with self.subTest(name=name):
                extra = self.folder / name
                extra.write_bytes(b'OTHER')
                with self.assertRaises(ClientError), stage_nfo(self.video, self.payload):
                    self.fail()
                extra.unlink()
                with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
                    extra.write_bytes(b'OTHER')
                    staged.commit(self.old.name)
                extra.unlink()
                self.assert_clean()
        self.old.unlink()
        with self.assertRaises(ClientError), stage_nfo(self.video, self.payload):
            self.fail()
        self.assertEqual(list(self.folder.iterdir()), [self.movie])

    def test_hardlinked_old_nfo_blocks_before_staging_and_after_verification(self):
        self.link.hardlink_to(self.old)
        with self.assertRaisesRegex(ClientError, 'Hardlink'), stage_nfo(self.video, self.payload):
            self.fail()
        self.assert_clean()
        self.link.unlink()
        with self.assertRaisesRegex(ClientError, 'Hardlink'), stage_nfo(self.video, self.payload) as staged:
            self.link.hardlink_to(self.old)
            staged.commit(self.old.name)
        self.assert_clean()
        self.assertTrue(self.old.samefile(self.link))

    def test_hardlinked_temp_is_never_installed(self):
        with self.assertRaisesRegex(ClientError, 'Hardlink'), stage_nfo(self.video, self.payload) as staged:
            self.link.hardlink_to(staged.source.path)
            staged.commit(self.old.name)
        self.assert_clean()
        self.assertEqual(self.link.read_bytes(), self.payload)

    def test_changed_film_or_temp_aborts(self):
        for subject in ('temp', 'film'):
            with self.subTest(subject=subject):
                with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
                    path = self.movie if subject == 'film' else staged.source.path
                    path.write_bytes(b'changed content')
                    staged.commit(self.old.name)
                self.assert_clean()

    def test_swap_of_old_nfo_never_overwrites_a_foreign_file(self):
        with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
            self.old.rename(self.link)
            self.old.write_bytes(b'foreign')
            staged.commit(self.old.name)
        self.assertEqual(self.old.read_bytes(), b'foreign')
        self.assertEqual(self.link.read_bytes(), b'old nfo')
        self.assertEqual(list(self.folder.glob('*.tmp')), [])

    def test_no_cleanup_of_unowned_temp(self):
        with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
            path = staged.source.path
            path.rename(self.link)
            path.write_bytes(b'foreign')
            staged.commit(self.old.name)
        self.assertEqual(path.read_bytes(), b'foreign')
        self.assertEqual(self.old.read_bytes(), b'old nfo')

    def test_fsync_failure_and_failed_rename_leave_old_nfo(self):
        for operation in ('fsync', 'replace'):
            with self.subTest(operation=operation):
                with patch.object(os, operation, side_effect=OSError('I/O')):
                    with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
                        staged.commit(self.old.name)
                self.assert_clean()

    def test_directory_sync_error_after_rename_reports_the_completed_exchange(self):
        with self.assertRaisesRegex(ClientError, 'wurde ausgetauscht'), stage_nfo(self.video, self.payload) as staged:
            with patch('linkcheck.srrdb_stage._Directory.sync', side_effect=OSError('I/O')):
                staged.commit(self.old.name)
        self.assertEqual(self.old.read_bytes(), self.payload)
        self.assertEqual(list(self.folder.glob('*.tmp')), [])

    def test_reused_temp_name_after_commit_is_untouched(self):
        with stage_nfo(self.video, self.payload) as staged:
            staged.commit(self.old.name)
            staged.source.path.write_bytes(b'other file')
        self.assertEqual(staged.source.path.read_bytes(), b'other file')

    def copy_without_removing_source(self, source, target):
        copy = self.folder / 'copy'
        copy.write_bytes((self.folder / source).read_bytes())
        copy.replace(self.folder / target)

    def test_verified_copy_cleans_only_this_attempts_unchanged_temp(self):
        previous = self.folder / ('.seedpatrol-' + 'a' * 32 + '.tmp')
        previous.write_bytes(self.payload)
        with stage_nfo(self.video, self.payload) as staged:
            with patch('linkcheck.srrdb_stage._Directory.replace', side_effect=self.copy_without_removing_source):
                self.assertIsNone(staged.commit(self.old.name))
            self.assertFalse(staged.source.path.exists())
        self.assertEqual(self.old.read_bytes(), self.payload)
        self.assertEqual(previous.read_bytes(), self.payload)

    def test_no_op_replace_is_not_a_success(self):
        with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
            with patch('linkcheck.srrdb_stage._Directory.replace'):
                staged.commit(self.old.name)
        self.assert_clean()

    def test_damaged_destination_is_not_a_success(self):
        def damaged(source, target):
            (self.folder / source).replace(self.folder / target)
            self.old.write_bytes(b'x' * len(self.payload))

        with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
            with patch('linkcheck.srrdb_stage._Directory.replace', side_effect=damaged):
                staged.commit(self.old.name)
        self.assertEqual(self.old.read_bytes(), b'x' * len(self.payload))

    def test_missing_destination_preserves_the_remaining_temp(self):
        def missing(source, target):
            self.old.rename(self.link)

        with self.assertRaises(ClientError), stage_nfo(self.video, self.payload) as staged:
            with patch('linkcheck.srrdb_stage._Directory.replace', side_effect=missing):
                staged.commit(self.old.name)
        self.assertEqual(staged.source.path.read_bytes(), self.payload)
        self.assertEqual(self.link.read_bytes(), b'old nfo')

    def test_reused_name_during_replace_is_preserved_even_if_bytes_match(self):
        def reused(source, target):
            (self.folder / source).replace(self.folder / target)
            (self.folder / source).write_bytes(self.payload)

        with stage_nfo(self.video, self.payload) as staged:
            with patch('linkcheck.srrdb_stage._Directory.replace', side_effect=reused):
                self.assertIn(staged.source.path.name, staged.commit(self.old.name))
        self.assertEqual(staged.source.path.read_bytes(), self.payload)
        self.assertFalse(staged.source.path.samefile(self.old))

    def test_new_hardlink_at_temp_name_is_not_removed(self):
        def linked(source, target):
            (self.folder / source).replace(self.folder / target)
            (self.folder / source).hardlink_to(self.folder / target)

        with stage_nfo(self.video, self.payload) as staged:
            with patch('linkcheck.srrdb_stage._Directory.replace', side_effect=linked):
                self.assertIn(staged.source.path.name, staged.commit(self.old.name))
        self.assertTrue(staged.source.path.samefile(self.old))
        self.assertEqual(self.old.read_bytes(), self.payload)

    def test_no_silent_success_when_unlink_leaves_temp(self):
        with stage_nfo(self.video, self.payload) as staged:
            with patch('linkcheck.srrdb_stage._Directory.replace', side_effect=self.copy_without_removing_source), \
                    patch('linkcheck.srrdb_stage._Directory.unlink') as unlink:
                self.assertIn(staged.source.path.name, staged.commit(self.old.name))
        unlink.assert_called_once_with(staged.source.path.name)
        self.assertEqual(self.old.read_bytes(), self.payload)
        self.assertEqual(staged.source.path.read_bytes(), self.payload)

    def test_no_collision_with_existing_temp_path(self):
        existing = self.folder / '.seedpatrol-collision.tmp'
        existing.write_bytes(b'other file')
        with patch('linkcheck.srrdb_stage.uuid.uuid4') as token:
            token.return_value.hex = 'collision'
            with self.assertRaises(ClientError), stage_nfo(self.video, self.payload):
                self.fail()
        self.assertEqual(existing.read_bytes(), b'other file')
        self.assertEqual(self.old.read_bytes(), b'old nfo')

    def test_symbolic_link_is_never_a_destination(self):
        self.old.rename(self.link)
        try:
            self.old.symlink_to(self.link)
        except (NotImplementedError, OSError):
            self.skipTest('Creating symlinks is not permitted here')
        with self.assertRaises(ClientError), stage_nfo(self.video, self.payload):
            self.fail()
        self.assertTrue(self.old.is_symlink())
        self.assert_clean()
