"""NFOs may supply poster IDs only, never inventory or transfer evidence."""

import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck import seedvault_nfo_hint as hints, seedvault_scan as vault


class SeedVaultNfoHintTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(temp).resolve()
        self.seed = root / 'torrents'
        self.seed.mkdir()
        self.config = SimpleNamespace(
            movie_root=str(root / 'movies'), series_root=str(root / 'tv'), torrent_root=str(self.seed),
            data_root=str(root), radarr_url='http://movies', sonarr_url='http://series',
            radarr_api_key='example', sonarr_api_key='example')
        client = self.enterContext(patch.object(vault, 'create_torrent_client')).return_value
        client.categories.return_value = ['Archive']
        client.torrents.return_value = [dict(hash='a' * 40, category='Archive', save_path=str(self.seed),
                                            name='Release', progress=1.0, state='stalledUP')]
        self.files = []
        client.files.return_value = self.files
        self.enterContext(patch.object(vault, 'RadarrClient')).return_value.movies.return_value = []
        self.enterContext(patch.object(vault, 'SonarrClient')).return_value._list.return_value = []

    def file(self, name, data=b'file'):
        path = self.seed / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.files.append(dict(name=name, size=len(data), progress=1.0, priority=1))
        return path

    def scan(self):
        result = vault.scan(self.config, None, ['Archive'], lambda progress: None, threading.Event())
        return json.loads(json.dumps(result))['items'][0]

    def test_only_confirmed_ids_leave_scene_nfo(self):
        self.file('Release/Film.2020.mkv')
        self.file('Release/Sample/clip.mp4')
        self.file('Release/Sample/clip.nfo', b'imdb.com/title/tt7654321/')
        before = self.scan()
        self.file('Release/short_name.NFO',
                  b'\xfd secret https://www.IMDb.com/title/tt1234567/?q=private \n'
                  b'http://m.imdb.com/title/TT1234567 \nhttps://www.themoviedb.org/movie/123-demo')
        after = self.scan()
        self.assertEqual(after.pop('cover_hint'), {'imdbId': 'tt1234567', 'tmdbId': 123})
        self.assertEqual(after, before)

    def test_yearless_movie_remains_ineligible(self):
        self.file('Release/Film.German.1080p.mkv')
        self.file('Release/info.nfo', b'imdb.com/title/tt12345678/')
        item = self.scan()
        self.assertEqual(item['cover_hint'], {'imdbId': 'tt12345678'})
        self.assertFalse(item['ready'])
        self.assertFalse(item['key'])
        self.assertIsNone(item['external_id'])
        self.assertIn('cover_key', item)

    def test_only_single_movie_without_explicit_id_gets_nfo_hint(self):
        self.file('Release/info.nfo', b'themoviedb.org/movie/123')
        for name in ('Show.S01E01.mkv', 'Film.2020.[tmdbid-42].mkv'):
            with self.subTest(name=name):
                self.file('Release/' + name)
                self.assertNotIn('cover_hint', self.scan())
                self.files.pop()
        self.file('Release/Film.2020.mkv')
        for extra in ('Other.mkv', 'Other.mp4', 'Other.iso', 'BDMV/index.bdmv', 'Other.nfo'):
            with self.subTest(extra=extra):
                self.file('Release/' + extra)
                self.assertNotIn('cover_hint', self.scan())
                self.files.pop()
        self.assertEqual(self.scan()['cover_hint'], {'tmdbId': 123})

    def test_unavailable_or_unconfirmed_nfo_does_not_change_the_movie(self):
        self.file('Release/Film.2020.mkv')
        before = self.scan()
        path = self.file('Release/info.nfo', b'imdb.com/title/tt1234567')
        row = self.files[-1]
        for change in (dict(progress=0.9), dict(progress=True), dict(priority=0), dict(size=1),
                       dict(name='Elsewhere/info.nfo'), dict(size=0)):
            with self.subTest(change=change):
                self.files[-1] = dict(row, **change)
                self.assertEqual(self.scan(), before)
        self.files[-1] = row
        with patch.object(hints._Directory, 'open', side_effect=PermissionError()):
            self.assertEqual(self.scan(), before)
        with path.open('ab') as stream:
            stream.truncate(hints._LIMIT + 1)
        row['size'] = path.stat().st_size
        with patch.object(hints._Directory, 'open') as opened:
            self.assertEqual(self.scan(), before)
            opened.assert_not_called()
        path.unlink()
        self.assertEqual(self.scan(), before)

    def test_conflicting_or_malformed_urls_are_ignored(self):
        for text in (b'imdb.com/title/tt1234567/ imdb.com/title/tt7654321/',
                     b'themoviedb.org/movie/123 tmdb.org/movie/456',
                     b'notimdb.com/title/tt1234567/ themoviedb.org/tv/123',
                     b'imdb.com/title/tt1234 imdb.com/title/tt1234567x',
                     b'themoviedb.org/movie/2147483648', b'http://elsewhere/imdb.com/title/tt1234567'):
            with self.subTest(text=text):
                self.assertIsNone(hints._ids(text))

    def test_nfo_cannot_alias_the_movie(self):
        data = b'imdb.com/title/tt1234567'
        movie = self.file('Release/Film.2020.mkv', data)
        other = self.file('Release/other.nfo', data)
        other.unlink()
        os.link(movie, other)
        self.assertNotIn('cover_hint', self.scan())

    def test_nfo_symlink_is_not_read(self):
        self.file('Release/Film.2020.mkv')
        path = self.file('Release/info.nfo', b'imdb.com/title/tt1234567')
        moved = path.rename(self.seed.parent / 'outside.nfo')
        try:
            path.symlink_to(moved)
        except OSError:
            self.skipTest('Creating symlinks requires elevated Windows permissions')
        self.assertNotIn('cover_hint', self.scan())
