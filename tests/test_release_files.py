"""Use real temporary hardlinks, never live media or external services."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck.clients import ClientError
from linkcheck.release_files import discard_backup, retain
from linkcheck.scanner import _inspect


class ReleaseBackups(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = self.root / 'tv'
        self.library.mkdir()
        self.video = self.library / 'Show.S01E01.mkv'
        self.video.write_bytes(b'old release')
        self.sub = self.video.with_suffix('.de.srt')
        self.sub.write_bytes(b'subtitle')
        self.nfo = self.video.with_suffix('.nfo')
        self.nfo.write_bytes(b'notes')
        self.torrent = self.root / 'download.mkv'
        self.torrent.write_bytes(b'new release')

    def backup(self, file_id, plan_id='a' * 32):
        old = _inspect(self.video, self.root, (self.library,))
        return retain(SimpleNamespace(data=self.root), plan_id, file_id, old, SimpleNamespace(path=self.torrent))

    def test_only_own_backup_removed_after_original_link_count_changes(self):
        prior, _ = self.backup(1, 'b' * 32)
        other, second = self.backup(2)
        folder, token = self.backup(1)
        self.video.unlink()
        self.nfo.unlink()
        os.link(self.torrent, self.video)
        discard_backup(token)
        self.assertFalse(folder.exists())
        self.assertEqual((other / self.video.name).read_bytes(), b'old release')
        self.assertTrue((other / self.nfo.name).exists())
        discard_backup(second)
        self.assertFalse(folder.parent.exists())
        self.assertTrue((prior / 'backup.json').exists())
        self.assertEqual((prior / self.video.name).read_bytes(), b'old release')
        self.assertTrue(self.video.samefile(self.torrent))
        self.assertEqual(self.sub.read_bytes(), b'subtitle')

    def test_unexpected_entry_blocks_all_cleanup(self):
        folder, token = self.backup(1)
        (folder / 'extra').write_text('keep')
        with self.assertRaises(ClientError):
            discard_backup(token)
        self.assertEqual((folder / 'extra').read_text(), 'keep')
        self.assertTrue((folder / self.video.name).samefile(self.video))

    def test_changed_manifest_is_never_used_as_a_deletion_list(self):
        folder, token = self.backup(1)
        (folder / 'backup.json').write_text('{"files":["../../../download.mkv"]}')
        with self.assertRaises(ClientError):
            discard_backup(token)
        self.assertEqual(self.torrent.read_bytes(), b'new release')
        self.assertTrue((folder / self.video.name).samefile(self.video))

    def test_replaced_sidecar_blocks_cleanup_before_any_unlink(self):
        folder, token = self.backup(1)
        sub = folder / self.sub.name
        sub.unlink()
        sub.write_bytes(self.sub.read_bytes())
        with self.assertRaises(ClientError):
            discard_backup(token)
        self.assertTrue(sub.exists())
        self.assertTrue((folder / self.video.name).samefile(self.video))

    def test_directory_substitution_with_same_links_rejected(self):
        folder, token = self.backup(1)
        original = folder.with_name('original')
        folder.rename(original)
        folder.mkdir()
        for file in original.iterdir():
            os.link(file, folder / file.name)
        with self.assertRaises(ClientError):
            discard_backup(token)
        self.assertTrue((folder / self.video.name).samefile(self.video))

    def test_denied_sidecar_removal_preserves_video_and_manifest(self):
        folder, token = self.backup(1)
        with patch('linkcheck.release_files._Directory.unlink', side_effect=PermissionError()) as unlink:
            with self.assertRaises(PermissionError):
                discard_backup(token)
            self.assertIn(unlink.call_args.args[0], (self.sub.name, self.nfo.name))
        self.assertTrue((folder / self.video.name).samefile(self.video))
        self.assertTrue((folder / 'backup.json').exists())

    @unittest.skipUnless(os.name == 'posix', 'Unprivileged symlinks require POSIX')
    def test_symlink_cannot_substitute_a_saved_link(self):
        folder, token = self.backup(1)
        nfo = folder / self.nfo.name
        nfo.unlink()
        nfo.symlink_to(self.nfo)
        with self.assertRaises(ClientError):
            discard_backup(token)
        self.assertTrue(nfo.is_symlink())
        self.assertTrue((folder / self.video.name).samefile(self.video))
