import json
import os
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.settings import apply_settings, proof_changed, public_settings, settings_values, sonarr_proof_changed
from linkcheck.sonarr import SonarrClient


def response(payload):
    result = Mock(status_code=200)
    result.json.return_value = payload
    return result


class SonarrTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for sub in ('movies', 'torrents', 'series'):
            (self.root / sub).mkdir()
        self.config = Config('http://radarr.example', 'http://radarr.example', 'movie-key',
                             'http://qbit.example', '', '', str(self.root), str(self.root / 'movies'),
                             str(self.root / 'torrents'), str(self.root), sonarr_url='https://sonarr.example/base',
                             sonarr_api_key='series-secret', series_root=str(self.root / 'series'))
        self.series = dict(id=19, title='Nordlicht', path=str(self.root / 'series' / 'Nordlicht'),
                           year=2025, titleSlug='nordlicht', tvdbId=123, seriesType='standard')
        self.folder = Path(self.series['path'])
        self.file = dict(id=23, seriesId=19, relativePath='S02/E05+06.mkv', size=8212,
                         quality={'quality': {'name': 'WEBDL-1080p'}}, arbitraryKey='ignore',
                         mediaInfo={'videoCodec': 'HEVC', 'audioChannels': 5.1, 'extra': 'ignore'})
        self.episode = dict(id=1, seriesId=19, seasonNumber=2, episodeNumber=5, hasFile=True,
                            title='Treibgut', episodeFileId=23, episodeFile=self.file)
        self.session = Mock(headers={})
        self.client = SonarrClient(self.config, session=self.session)

    def test_settings_isolated_readiness_urls_env_and_rescan_proofs(self):
        empty = replace(self.config, sonarr_url='', sonarr_api_key='')
        self.assertTrue(empty.public()['configured'])
        self.assertFalse(empty.public()['sonarr_configured'])
        other = replace(self.config, radarr_api_key='', movie_root=str(self.root / 'unmounted'))
        self.assertFalse(other.public()['configured'])
        self.assertTrue(other.public()['sonarr_configured'])
        env = dict(SONARR_URL='https://sonarr.example/base/', SONARR_API_KEY='series-secret',
                   SONARR_PUBLIC_URL='https://tv.example/', DATA_ROOT=str(self.root), CONFIG_DIR=str(self.root))
        with patch.dict(os.environ, env, clear=True):
            boot = Config.from_env()
        self.assertEqual(boot.sonarr_url, self.config.sonarr_url)
        self.assertEqual(boot.series_root, str(self.root / 'media' / 'series'))
        self.assertEqual(boot.sonarr_public_url, 'https://tv.example')
        self.assertNotIn('series-secret', json.dumps(boot.public()))
        self.assertNotIn('series-secret', json.dumps(public_settings(boot)))
        self.assertTrue(public_settings(boot)['secrets']['sonarr_api_key_configured'])
        new = apply_settings(self.config, dict(sonarr_public_url='https://series.example/base/', sonarr_api_key=''))
        self.assertEqual(new.sonarr_api_key, self.config.sonarr_api_key)
        self.assertTrue(sonarr_proof_changed(self.config, new))
        self.assertFalse(proof_changed(self.config, new))
        self.assertFalse(sonarr_proof_changed(new, replace(new, radarr_api_key='other')))
        self.assertTrue(sonarr_proof_changed(new, replace(new, qbit_url='https://qbit2.example')))
        cleared = apply_settings(new, {'clear_sonarr_api_key': True, 'sonarr_public_url': ''})
        self.assertFalse(cleared.public()['sonarr_configured'])
        self.assertEqual(cleared.public()['sonarr_public_url'], self.config.sonarr_url)
        self.assertEqual(apply_settings(boot, settings_values(cleared), stored=True), replace(
            boot, **settings_values(cleared)))

    def test_existing_settings_without_sonarr_keep_working(self):
        with patch.dict(os.environ, {'CONFIG_DIR': str(self.root)}, clear=True):
            boot = Config.from_env()
        self.assertEqual(boot.series_root, '/data/media/series')
        old = {key: value for key, value in settings_values(self.config).items()
               if not key.startswith('sonarr_') and key != 'series_root'}
        saved = apply_settings(boot, old, stored=True)
        self.assertTrue(saved.public()['configured'])
        self.assertFalse(saved.public()['sonarr_configured'])
        self.assertEqual(saved.series_root, str(self.root / 'media' / 'series'))

    def test_reject_unsafe_settings(self):
        for draft in (dict(sonarr_url='https://user:pass@bad.example'),
                      dict(sonarr_public_url='http://public.example?key=secret'),
                      dict(clear_sonarr_api_key=True, sonarr_api_key='new'),
                      dict(series_root=''), dict(series_root='relative'), dict(series_root=str(self.root.parent)),
                      dict(series_root=str(self.root / 'movies')), dict(series_root=str(self.root / 'torrents' / 'show'))):
            with self.subTest(draft=draft), self.assertRaises(ValueError):
                apply_settings(self.config, draft)

    def test_library_joins_by_file_id_and_ignores_no_file_without_losing_specials(self):
        self.file['releaseGroup'] = 'BETA'
        other = dict(self.episode, id=2, episodeNumber=6, title='Die Boje')
        wanted = dict(id=3, seriesId=19, seasonNumber=2, episodeNumber=7, hasFile=False, episodeFileId=0)
        special = dict(self.episode, id=4, seasonNumber=0, episodeNumber=1, episodeFileId=24,
                       episodeFile=dict(id=24, path=str(self.folder / 'Special.mkv')))
        self.session.request.side_effect = [response([self.series]), response([other, wanted, special, self.episode])]
        progress, cancel = Mock(), Mock()
        result = self.client.library(cancel, progress)
        self.assertEqual(result['series_count'], 1)
        self.assertEqual(result['episode_count'], 4)
        self.assertEqual(result['excluded_no_file'], 1)
        self.assertEqual(result['no_file_episodes'][0]['number'], 7)
        self.assertEqual([x['id'] for x in result['files']], [24, 23])
        one, pair = result['files']
        self.assertEqual(one['season'], 0)
        self.assertEqual(pair['title'], 'Nordlicht · S02E05E06')
        self.assertEqual(pair['sonarr_url'], 'https://sonarr.example/base/series/nordlicht')
        self.assertEqual([e['id'] for e in pair['episodes']], [1, 2])
        self.assertEqual(pair['movieFile']['path'], str(self.folder / 'S02' / 'E05+06.mkv'))
        self.assertEqual(pair['movieFile']['releaseGroup'], 'BETA')
        self.assertEqual(pair['movieFile']['mediaInfo']['audioChannels'], 5.1)
        self.assertNotIn('ignore', json.dumps(pair))
        self.assertEqual(self.session.headers, {'X-Api-Key': 'series-secret'})
        self.assertFalse(self.session.trust_env)
        self.assertEqual(self.session.request.call_count, 2)
        self.session.request.assert_called_with('GET', 'https://sonarr.example/base/api/v3/episode',
                                                params={'seriesId': 19, 'includeEpisodeFile': 'true'},
                                                timeout=30, allow_redirects=False)
        progress.assert_called_once_with(1, 1, 'Nordlicht')
        self.assertEqual(cancel.call_count, 2)

    def test_refresh_reads_tvdb_id_and_german_search_title_from_sonarr(self):
        series = dict(self.series, title='Beacon: The Lost Island (2024)', tvdbId=999991,
                      translations=[None, dict(language=dict(name='French'), title='Autre titre'),
                                    dict(language=dict(name='German'), title='Leuchtfeuer – Die verschollene Insel')])
        self.session.request.side_effect = [response(series), response([self.episode])]
        row, = self.client.series_files(19)
        self.assertEqual(row['tvdb_id'], 999991)
        self.assertEqual(row['series_title'], series['title'])
        self.assertEqual(row['series_title_de'], 'Leuchtfeuer – Die verschollene Insel')

    def test_refresh_one_series_and_unsafe_paths_kept_as_uncheckable(self):
        for raw in (None, dict(id=23, relativePath='../other.mkv'),
                    dict(id=23, path=str(self.root / 'movies' / 'wrong.mkv')),
                    dict(id=23, path=str(self.folder / 'other.mkv'), relativePath='episode.mkv')):
            with self.subTest(raw=raw):
                self.session.request.side_effect = [response(self.series), response([dict(self.episode, episodeFile=raw)])]
                row, = self.client.series_files(19)
                self.assertEqual(self.session.request.call_args_list[-2].args[1], 'https://sonarr.example/base/api/v3/series/19')
                self.assertTrue(row['hasFile'])
                self.assertFalse(row['movieFile']['path'])

    def test_mismatched_ids_or_conflicting_multiepisode_claims_rejected(self):
        for row in (dict(self.episode, id=2, seriesId=99), dict(self.episode, id=True),
                    dict(self.episode, id=2, episodeFile=dict(self.file, seriesId=20)),
                    dict(self.episode, id=2, episodeFileId=55), dict(self.episode, id=2, episodeFile=dict(self.file, size=1))):
            self.session.request.side_effect = [response(self.series), response([self.episode, row])]
            with self.subTest(row=row), self.assertRaises(ClientError):
                self.client.series_files(19)
        self.session.request.side_effect = [response(self.series)]
        with self.assertRaises(ClientError):
            self.client.series_files(77)

    def test_safe_test_and_poster_routes_never_reflect_credentials(self):
        poster = Mock(status_code=200, headers={'Content-Type': 'image/jpeg; charset=UTF-8'}, content=b'image')
        self.session.request.side_effect = [
            response({'appName': 'Sonarr', 'version': '4.0.0.1234'}), poster,
            response({'appName': 'Radarr', 'version': '4.0.0'}), response({'appName': 'Sonarr', 'version': 'series-secret'}),
            Mock(status_code=200, headers={'Content-Type': 'text/html'}, content=b'<html>'),
            Mock(status_code=302), requests.ConnectionError('series-secret')]
        self.assertEqual(self.client.test(), '4.0.0.1234')
        self.assertEqual(self.client.poster(19), (b'image', 'image/jpeg'))
        self.session.request.assert_called_with('GET', 'https://sonarr.example/base/api/v3/mediacover/19/poster.jpg',
                                                timeout=30, allow_redirects=False)
        for op in (self.client.test, self.client.test, lambda: self.client.poster(19), self.client.test,
                   self.client.test, lambda: self.client.poster(True), lambda: self.client.poster('../other')):
            with self.assertRaises(ClientError) as error:
                op()
            self.assertNotIn('series-secret', str(error.exception))
