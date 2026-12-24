from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from linkcheck.clients import ClientError
from linkcheck.seedvault_paths import resolve_category_path


class SeedVaultPaths(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.default = self.root / 'default'
        self.preferences = dict(torrent_changed_tmm_enabled=True, save_path=str(self.default))
        self.categories = {
            'Movies': dict(name='Movies', savePath=str(self.root / 'Film')),
            'Movies/HD': dict(savePath=''),
            'Movies/HD/UHD': dict(savePath=''),
            'Movies/Anime': dict(savePath='Other/Anime'),
            'Movies/Anime/TV': dict(savePath=''),
            'Series': dict(savePath=''),
        }

    def test_absolute_category_does_not_require_default_path_or_global_auto_tmm(self):
        prefs = dict(torrent_changed_tmm_enabled=True, auto_tmm_enabled=False)
        self.assertEqual(resolve_category_path(self.categories, prefs, 'Movies'), str(self.root / 'Film'))
        self.assertFalse((self.root / 'Film').exists())

    def test_relative_path_uses_global_default_even_with_absolute_parent(self):
        for inherit in (True, False):
            prefs = dict(self.preferences, use_subcategories=inherit)
            self.assertEqual(resolve_category_path(self.categories, prefs, 'Movies/Anime'),
                             str(self.default / 'Other' / 'Anime'))

    def test_implicit_paths_use_nearest_configured_ancestor_including_modern_clients(self):
        for prefs in (self.preferences, dict(self.preferences, use_subcategories=True)):
            self.assertEqual(resolve_category_path(self.categories, prefs, 'Series'), str(self.default / 'Series'))
            self.assertEqual(resolve_category_path(self.categories, prefs, 'Movies/HD/UHD'),
                             str(self.root / 'Film' / 'HD' / 'UHD'))
            self.assertEqual(resolve_category_path(self.categories, prefs, 'Movies/Anime/TV'),
                             str(self.default / 'Other' / 'Anime' / 'TV'))
        del self.categories['Movies/HD']
        self.assertEqual(resolve_category_path(self.categories, self.preferences, 'Movies/HD/UHD'),
                         str(self.root / 'Film' / 'HD' / 'UHD'))

    def test_explicitly_disabled_subcategories_ignore_parent_options(self):
        prefs = dict(self.preferences, use_subcategories=False)
        self.assertEqual(resolve_category_path(self.categories, prefs, 'Movies/HD'),
                         str(self.default / 'Movies' / 'HD'))

    def test_client_must_confirm_that_switching_category_preserves_auto_tmm(self):
        prefs = dict(self.preferences, torrent_changed_tmm_enabled=False, category_changed_tmm_enabled=True)
        with self.assertRaisesRegex(ClientError, 'Torrent verschieben'):
            resolve_category_path(self.categories, prefs, 'Movies')
        for prefs in (None, {}, dict(category_changed_tmm_enabled=True), dict(torrent_changed_tmm_enabled=1),
                      dict(torrent_changed_tmm_enabled='true')):
            with self.subTest(prefs=prefs), self.assertRaisesRegex(ClientError, 'keine eindeutige'):
                resolve_category_path(self.categories, prefs, 'Movies')

    def test_reject_ambiguous_or_malformed_responses_without_echoing_values(self):
        for bad in (None, {}, dict(savePath=None), dict(name='private', savePath='HD'),
                    dict(savePath='../private'), dict(savePath='HD/../private'), dict(savePath='private\x00'),
                    dict(savePath='\\\\server\\private'), dict(savePath='C:private')):
            with self.subTest(row=bad), self.assertRaises(ClientError) as caught:
                resolve_category_path({'Movies': bad}, self.preferences, 'Movies')
            self.assertNotIn('private', str(caught.exception))
        for bad in ('', '/Movies', 'Movies/', 'Movies//HD', '../private', 'Movies/..', 'Movies\\HD', 'HD?'):
            with self.subTest(name=bad), self.assertRaises(ClientError):
                resolve_category_path({bad: dict(savePath='')}, self.preferences, bad)
        with self.assertRaises(ClientError):
            resolve_category_path(self.categories, self.preferences, 'Missing')
        for prefs in (dict(self.preferences, use_subcategories=1), dict(self.preferences, save_path='relative'),
                      dict(torrent_changed_tmm_enabled=True)):
            with self.assertRaises(ClientError):
                resolve_category_path(self.categories, prefs, 'Movies/HD' if 'use_subcategories' in prefs else 'Series')
