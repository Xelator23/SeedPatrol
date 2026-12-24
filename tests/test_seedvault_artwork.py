from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import requests

from linkcheck import seedvault_artwork as art
from linkcheck.clients import ClientError


MOVIE = 'https://image.tmdb.org/t/p/w500/demo.jpg'
SERIES = 'https://artworks.thetvdb.com/banners/v4/series/42/posters/cover-1.png'
JPEG = b'\xff\xd8\xffexample'
PNG = b'\x89PNG\r\n\x1a\nexample'


class SeedVaultArtwork(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = SimpleNamespace(config_dir=temp.name, request_timeout=3,
                                      radarr_url='https://movies.example', sonarr_url='https://tv.example')
        self.cache = Path(temp.name) / 'seedvault-posters'
        self.arr = self.enterContext(patch.object(art.arr, 'client_for'))
        self.session = self.enterContext(patch.object(art.requests, 'Session')).return_value

    def response(self, data=JPEG, mime='image/jpeg', code=200, **headers):
        result = Mock(status_code=code, headers={'Content-Type': mime, **headers})
        result.iter_content.return_value = [data[:4], data[4:]]
        self.session.get.return_value = result
        return result

    def test_selects_poster_only_and_normalizes_remote_images(self):
        self.assertEqual(art.poster_url(dict(remotePoster=MOVIE.replace('w500', 'original'))), MOVIE)
        for prefix in ('www.', 'artworks.', ''):
            row = dict(remotePoster='/MediaCover/1/poster.jpg',
                       images=[None, dict(coverType='banner', url=MOVIE),
                               dict(coverType='poster', remoteUrl=SERIES.replace('artworks.', prefix))])
            self.assertEqual(art.poster_url(row), SERIES)
        self.assertEqual(art.poster_url(dict(images=[dict(coverType='poster', url=MOVIE)])), MOVIE)
        self.assertEqual(art.poster_url(dict(images=[dict(coverType='Poster', remoteUrl=SERIES)])), SERIES)
        for row in (None, {}, dict(images='invalid'), dict(images=[dict(coverType='fanart', url=MOVIE)])):
            self.assertEqual(art.poster_url(row), '')

    def test_tmdb_filename_requires_movie_id_and_only_a_poster_path(self):
        for field in ('posterPath', 'poster_path'):
            self.assertEqual(art.poster_url({field: '/demo.jpg', 'tmdbId': 7}),
                             'https://image.tmdb.org/t/p/w500/demo.jpg')
            self.assertEqual(art.poster_url({field: '/demo.jpg'}), '')
            for value in ('//elsewhere/test.jpg', '/MediaCover/1/poster.jpg', '/../demo.jpg', '/demo.jpg?key=1',
                          'http://example.test/cover.jpg', '/cover.svg', {}, '/%2e%2e.jpg'):
                self.assertEqual(art.poster_url({field: value, 'tmdbId': 7}), '')

    def test_rejects_untrusted_origins_and_parameters_before_any_request(self):
        for url in (None, '', 4, MOVIE.replace('https:', 'http:'), MOVIE + '?apikey=secret', MOVIE + '#x',
                    MOVIE.replace('.org', '.org:8080'), MOVIE.replace('.org', '.org.evil.example'),
                    MOVIE.replace('//', '//user:pass@'), MOVIE.replace('/demo', '/../demo'),
                    SERIES.replace('/cover', '/%2e%2e/cover'), SERIES.replace('.png', '.svg')):
            with self.subTest(url=url):
                self.assertEqual(art.poster_url(dict(remotePoster=url)), '')
                with self.assertRaises(ClientError):
                    art.load_poster(self.config, 'radarr', None, url)
        for library, value in (('other', 7), ('sonarr', -1), ('radarr', True), ('sonarr', '8')):
            with self.assertRaises(ClientError):
                art.load_poster(self.config, library, value, MOVIE)
        self.arr.assert_not_called()
        self.session.get.assert_not_called()

    def test_cdn_has_no_arr_session_and_uses_bounded_expiring_cache(self):
        response = self.response(PNG, 'image/png; charset=binary')
        for _ in range(2):
            self.assertEqual(art.load_poster(self.config, 'sonarr', None, SERIES), (PNG, 'image/png'))
        self.arr.assert_not_called()
        self.assertFalse(self.session.trust_env)
        self.session.get.assert_called_once_with(SERIES, timeout=3, stream=True, allow_redirects=False,
                                                 headers={'Accept-Encoding': 'identity'})
        response.close.assert_called_once()
        self.session.close.assert_called_once()
        entry, = self.cache.glob('*.cover')
        os.utime(entry, (1, 1))
        art.load_poster(self.config, 'sonarr', None, SERIES)
        self.assertEqual(self.session.get.call_count, 2)
        self.response()
        os.utime(entry, (entry.stat().st_mtime - 5,) * 2)
        with patch.object(art, '_CACHE_BYTES', len(JPEG)):
            art.load_poster(self.config, 'radarr', None, MOVIE)
        self.assertFalse(entry.exists())
        self.assertEqual([x.read_bytes() for x in self.cache.glob('*.cover')], [JPEG])

    def test_local_id_never_uses_cdn_and_cache_separates_instances(self):
        self.arr.return_value.poster.return_value = (JPEG, 'image/jpeg')
        for library in ('radarr', 'sonarr', 'sonarr'):
            self.assertEqual(art.load_poster(self.config, library, 3, MOVIE), (JPEG, 'image/jpeg'))
        self.config.sonarr_url = 'https://other.example'
        art.load_poster(self.config, 'sonarr', 3, MOVIE)
        self.assertEqual(self.arr.call_count, 3)
        self.assertEqual(self.arr.return_value.close.call_count, 3)
        self.session.get.assert_not_called()

    def test_simultaneous_episodes_share_one_fetch_and_corrupt_cache_is_replaced(self):
        self.response(PNG, 'image/png')
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: art.load_poster(self.config, 'sonarr', None, SERIES), range(10)))
        self.assertEqual(results, [(PNG, 'image/png')] * 10)
        self.assertEqual(self.session.get.call_count, 1)
        entry, = self.cache.glob('*.cover')
        entry.write_bytes(b'bad data')
        self.assertEqual(art.load_poster(self.config, 'sonarr', None, SERIES), (PNG, 'image/png'))
        self.assertEqual(self.session.get.call_count, 2)
        self.assertEqual(entry.read_bytes(), PNG)

    def test_unavailable_cache_does_not_hide_artwork(self):
        self.cache.write_bytes(b'leave in place')
        self.response()
        self.assertEqual(art.load_poster(self.config, 'radarr', None, MOVIE), (JPEG, 'image/jpeg'))
        self.assertEqual(self.cache.read_bytes(), b'leave in place')

    def test_download_errors_are_safe_and_not_cached(self):
        with patch.object(art, '_MAX_BYTES', 32):
            for response in (dict(code=302), dict(code=404), dict(mime='image/svg+xml'),
                             dict(data=b'<html>'), dict(data=PNG), dict(data=JPEG * 4),
                             {'Content-Length': '40'}, {'Content-Length': '2'}, {'Content-Encoding': 'gzip'}):
                with self.subTest(response=response):
                    self.response(**response)
                    with self.assertRaises(ClientError):
                        art.load_poster(self.config, 'radarr', None, MOVIE)
        self.session.get.side_effect = requests.Timeout('private')
        with self.assertRaises(ClientError) as error:
            art.load_poster(self.config, 'radarr', None, MOVIE)
        self.assertNotIn('private', str(error.exception))
        self.assertFalse(self.cache.exists())
