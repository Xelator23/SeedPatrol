import hashlib
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import requests

from linkcheck.clients import ClientError
from linkcheck.qui_search_client import QuiRateLimitError, QuiSearchClient
from linkcheck.scanner import _Cancelled
from linkcheck.torrent_meta import parse_torrent


def config():
    return SimpleNamespace(qui_url='https://qui.example/base', qui_api_key='private-qui-key',
        request_timeout=5, qbit_password='private-qbit-password', radarr_api_key='private-radarr-key', app_password='')


def indexer(**changes):
    return dict(dict(id=7, name='Selected tracker', enabled=True, backend='prowlarr',
        base_url='https://prowlarr.example/prowlarr', indexer_id='42'), **changes)


def candidate(**changes):
    return dict(dict(indexer_id=7, title='Example.Movie.2024', size=3, seeders=12,
        download_url='https://prowlarr.example/prowlarr/42/download?apikey=private-indexer-key&link=opaque&file=movie',
        guid='private-guid', infohash_v1='', infohash_v2=''), **changes)


def movie(**changes):
    return dict(dict(id=9, title='Example Movie', year=2024, imdbId='tt1234567', tmdbId=123), **changes)


def bencode(value):
    if isinstance(value, bytes):
        return str(len(value)).encode() + b':' + value
    if isinstance(value, int):
        return b'i' + str(value).encode() + b'e'
    return b'd' + b''.join(bencode(key) + bencode(value[key]) for key in sorted(value)) + b'e'


def torrent_bytes():
    return bencode({b'announce': b'https://tracker.example/private-passkey/announce',
        b'info': {b'length': 3, b'name': b'Movie.mkv', b'piece length': 4, b'pieces': hashlib.sha1(b'abc').digest()}})


class Response:
    def __init__(self, value=None, *, status=200, raw=None, headers=None):
        self.status_code = status
        self.headers = {'Content-Type': 'application/json', **(headers or {})}
        self.raw = json.dumps(value).encode() if raw is None else raw
        self.closed = False

    def iter_content(self, chunk_size):
        for offset in range(0, len(self.raw), chunk_size):
            yield self.raw[offset:offset + chunk_size]

    def close(self):
        self.closed = True


class Session:
    def __init__(self, responses=()):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []
        self.cookies = requests.cookies.RequestsCookieJar()
        self.auth = None
        self.trust_env = True
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls.append(dict(method=method, url=url, headers=dict(self.headers),
            auth=self.auth, cookies=dict(self.cookies), **kwargs))
        if not self.responses:
            raise AssertionError('Unexpected HTTP request')
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        self.closed = True


class QuiSearchClientTests(unittest.TestCase):
    def test_cancelled_download_never_starts_http(self):
        client, api, download = self.client()
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(_Cancelled):
            client.download(candidate(), indexer(), cancel=cancel)
        self.assertEqual(download.calls, [])
        self.assertEqual(api.calls, [])

    def test_cancel_during_torrent_stream_closes_response_without_parsing_or_retry(self):
        cancel = threading.Event()
        response = Response(raw=torrent_bytes())
        def chunks(chunk_size):
            yield response.raw[:5]
            cancel.set()
            yield response.raw[5:]
        response.iter_content = chunks
        client, api, download = self.client(downloads=[response])
        with patch('linkcheck.qui_search_client.parse_torrent') as parse:
            with self.assertRaises(_Cancelled):
                client.download(candidate(), indexer(), cancel=cancel)
            parse.assert_not_called()
        self.assertTrue(response.closed)
        self.assertEqual(len(download.calls), 1)
        self.assertEqual(api.calls, [])

    def client(self, responses=(), downloads=()):
        api, download = Session(responses), Session(downloads)
        client = QuiSearchClient(config(), api, download)
        self.addCleanup(client.close)
        return client, api, download

    def test_indexer_list_is_allowlisted_and_exposes_no_credentials(self):
        row = indexer(name='Tracker private-qui-key', api_key='private-indexer-key',
            apiKey='private-other-key', basic_username='private-user', last_test_error='private-url')
        client, api, download = self.client([Response([row])])
        result = client.indexers()
        self.assertEqual(result, [dict(indexer(name='Tracker [verborgen]'), has_basic_auth=True)])
        self.assertNotIn('private-', json.dumps(result))
        self.assertEqual(api.calls[0]['url'], 'https://qui.example/base/api/torznab/indexers')
        self.assertEqual(api.calls[0]['headers'], {'X-API-Key': 'private-qui-key'})
        self.assertEqual(download.calls, [])
        empty, _, _ = self.client([Response(None)])
        self.assertEqual(empty.indexers(), [])

    def test_invalid_indexer_metadata_fails_without_download(self):
        for rows in ({}, [None], [indexer(id=True)], [indexer(), indexer()],
                     [indexer(enabled='true')], [indexer(backend='other')],
                     [indexer(base_url='https://user:secret@prowlarr.example')],
                     [indexer(base_url='https://prowlarr.example/?apikey=secret')],
                     [indexer(base_url='https://prowlarr.example/../other')]):
            client, _, download = self.client([Response(rows)])
            with self.subTest(rows=rows), self.assertRaises(ClientError):
                client.indexers()
            self.assertEqual(download.calls, [])

    def test_search_uses_only_selected_internal_ids_and_radarr_metadata(self):
        client, api, download = self.client([Response([indexer(), indexer(id=8)]),
            Response({'results': [candidate()], 'total': 1})])
        result = client.search(movie(), [7])
        self.assertTrue(result['complete'])
        self.assertEqual(result['candidates'], [candidate()])
        self.assertIn('noch nicht', result['message'])
        self.assertEqual([call['method'] for call in api.calls], ['GET', 'POST'])
        self.assertEqual(api.calls[-1]['url'], 'https://qui.example/base/api/torznab/search')
        self.assertEqual(api.calls[-1]['json'], {'query': 'Example Movie', 'categories': [2000],
            'indexer_ids': [7], 'limit': 100, 'offset': 0, 'imdb_id': 'tt1234567', 'tmdb_id': 123, 'year': 2024})
        self.assertEqual(api.calls[-1]['timeout'], (5, 300))
        self.assertFalse(api.calls[-1]['allow_redirects'])
        self.assertEqual(download.calls, [])

    def test_sonarr_uses_tv_fields_for_seasons_episodes_and_specials(self):
        series = dict(series_title=' Example Show ', title='Example Show · S02E04', tvdb_id=456,
                      year=2025, tmdbId=999, imdbId='tt1234567')
        for season, episode in ((2, None), (2, 4), (0, 1)):
            with self.subTest(season=season, episode=episode):
                client, api, download = self.client([Response([indexer(id=8), indexer(
                    capabilities=['search', 'tv-search'], categories=[{'category_id': 5040, 'parent_category_id': 5000}])]),
                    Response({'results': [candidate()], 'total': 1})])
                result = client.search_tv(series, [7], season, episode)
                self.assertTrue(result['complete'])
                self.assertEqual(result['candidates'], [candidate()])
                self.assertEqual([call['method'] for call in api.calls], ['GET', 'POST'])
                expected = dict(query='Example Show', categories=[5000], indexer_ids=[7], tvdb_id='456',
                                season=season, limit=100, offset=0)
                if episode is not None:
                    expected['episode'] = episode
                self.assertEqual(api.calls[-1]['json'], expected)
                self.assertEqual(download.calls, [])

    def test_id_only_search_requires_tvdb_capability_even_on_recheck(self):
        for caps in (None, [], ['tv-search'], ['tv-search-season']):
            with self.subTest(caps=caps):
                client, api, _ = self.client([Response([indexer(capabilities=caps)])])
                result = client.search_tv({'tvdbId': 999991}, [7], 1)
                self.assertFalse(result['complete'])
                self.assertIn('TVDB-ID', result['message'])
                self.assertEqual([c['method'] for c in api.calls], ['GET'])
        for value in (True, '', 0, '999991', -1):
            client, api, _ = self.client()
            with self.subTest(value=value), self.assertRaises(ClientError):
                client.search_tv({'tvdbId': value}, [7], 1)
            self.assertEqual(api.calls, [])

    def test_tv_invalid_selection_or_episode_never_requests_all(self):
        for series, ids, season, episode in ((None, [7], 1, None), ({}, [7], 1, 1),
                (movie(), [7], True, None), (movie(), [7], -1, 1), (movie(), [7], 1, True),
                (movie(), [7], 1, -1), (movie(), [7], '2', 4), (movie(), [], 1, None), (movie(), [True], 1, 1)):
            client, api, _ = self.client()
            with self.subTest(ids=ids, season=season, episode=episode), self.assertRaises(ClientError):
                client.search_tv(series, ids, season, episode)
            self.assertEqual(api.calls, [])

    def test_qui_138_incompatible_indexers_are_not_empty_success_or_global_search(self):
        for fields, reason in ((dict(categories=[{'category_id': 5000}]), 'Filmkategorie'),
                               (dict(capabilities=['search', 'tv-search']), 'Filmsuche'),
                               (dict(capabilities=['movie-search-q']), 'Filmsuche'),
                               (dict(categories=[{'category_id': 2040}]), 'Filmkategorie'),
                               (dict(categories=[{'category_id': '2000'}]), 'Kategorieangaben'),
                               (dict(capabilities='movie-search'), 'Suchfunktionen')):
            with self.subTest(fields=fields):
                client, api, download = self.client([
                    Response([indexer(id=8), indexer(name='Test private-qui-key', **fields)])])
                result = client.search(movie(), [7])
                self.assertFalse(result['complete'])
                self.assertEqual(result['candidates'], [])
                self.assertIn('Test', result['message'])
                self.assertIn(reason, result['message'])
                self.assertNotIn('private-', result['message'])
                self.assertEqual([call['method'] for call in api.calls], ['GET'])
                self.assertEqual(download.calls, [])

    def test_qui_138_compatible_subset_preserves_matches_and_reports_excluded_and_missing(self):
        rows = [indexer(id=8, name='Nur TV', categories=[{'category_id': 5000}]),
                indexer(id=9, name='Keine Antwort', categories=[{'category_id': 2000}]),
                indexer(id=10, name='Nicht ausgewählt'), indexer(capabilities=['movie-search'])]
        client, api, _ = self.client([Response(rows), Response({'results': [candidate()],
            'total': 1, 'partial': True, 'missingIndexerIds': [9]})])
        report = client.search(movie(), [9, 8, 7])
        self.assertEqual(api.calls[-1]['json']['indexer_ids'], [9, 7])
        self.assertFalse(report['complete'])
        self.assertEqual(report['candidates'], [candidate()])
        self.assertIn('Nur TV', report['message'])
        self.assertIn('Keine Antwort', report['message'])
        self.assertNotIn('Nicht ausgewählt', report['message'])
        client, api, _ = self.client([Response(rows), Response({'results': [], 'total': 0})])
        self.assertFalse(client.search(movie(), [8, 7])['complete'])
        self.assertEqual(api.calls[-1]['json']['indexer_ids'], [7])
        client, _, _ = self.client([Response(rows), Response({'results': [candidate(indexer_id=8)], 'total': 1})])
        with self.assertRaises(ClientError):
            client.search(movie(), [8, 7])

    def test_qui_138_missing_id_alone_prevents_negative_result_and_validates_scope(self):
        client, _, _ = self.client([Response([indexer()]),
            Response({'results': [], 'total': 0, 'partial': False, 'missingIndexerIds': [7]})])
        report = client.search(movie(), [7])
        self.assertFalse(report['complete'])
        self.assertIn('Selected tracker', report['message'])
        for bad in ([8], [7, 7], [True], ['7'], 'private-key', {}):
            client, _, _ = self.client([Response([indexer()]),
                Response({'results': [], 'total': 0, 'missingIndexerIds': bad})])
            with self.subTest(bad=bad), self.assertRaises(ClientError):
                client.search(movie(), [7])

    def test_missing_caps_known_parent_and_matching_parameter_caps_are_supported(self):
        for fields in (dict(categories=[], capabilities=[]), dict(categories=None, capabilities=None),
                       dict(categories=[{'category_id': 2040, 'parent_category_id': 2000}]),
                       dict(categories=[{'category_id': 2000}], capabilities=[' MOVIE-SEARCH ']),
                       dict(capabilities=['movie-search-imdbid']), dict(capabilities=['movie-search-tmdbid']),
                       dict(capabilities=['movie-search-year'])):
            with self.subTest(fields=fields):
                client, _, _ = self.client([Response([indexer(**fields)]), Response({'results': [], 'total': 0})])
                self.assertTrue(client.search(movie(), [7])['complete'])
        client, api, _ = self.client([Response([indexer(capabilities=['movie-search-year'])])])
        self.assertFalse(client.search(movie(year=None), [7])['complete'])
        self.assertEqual(len(api.calls), 1)

    def test_tv_capabilities_must_fit_the_actual_parameters(self):
        rows = [indexer(capabilities=['tv-search-ep']), indexer(id=8, capabilities=['tv-search-tvdbid']),
                indexer(id=9, capabilities=['tv-search-season']), indexer(id=10, capabilities=['movie-search']),
                indexer(id=11, categories=[{'category_id': 2000}])]
        for tvdb, season, episode, expected in ((123, 2, 1, [7, 8, 9]), (None, 2, None, [9]), (123, 0, 1, [8])):
            with self.subTest(tvdb=tvdb, season=season, episode=episode):
                client, api, _ = self.client([Response(rows), Response({'results': [], 'total': 0})])
                result = client.search_tv({'title': 'Serie', 'tvdbId': tvdb}, [7, 8, 9, 10, 11], season, episode)
                self.assertFalse(result['complete'])
                self.assertIn('Seriensuche', result['message'])
                self.assertIn('Serienkategorie', result['message'])
                self.assertEqual(api.calls[-1]['json']['indexer_ids'], expected)
                self.assertEqual('tvdb_id' in api.calls[-1]['json'], tvdb is not None)

    def test_download_rejects_embedded_sonarr_key_before_network(self):
        client, api, download = self.client()
        client.config.sonarr_api_key = 'private-sonarr-key'
        entry = candidate(download_url='https://prowlarr.example/prowlarr/42/download?apikey=private%2Dsonarr-key')
        self.assertFalse(client.can_download(entry, indexer()))
        self.assertEqual(api.calls + download.calls, [])

    def test_invalid_or_empty_selection_never_opens_search_or_falls_back_to_all(self):
        for ids in (None, [], (), [True], [0], [-1], [1.0], ['7'], [7, 7], [[7]], list(range(1, 1002))):
            client, api, download = self.client()
            with self.subTest(ids=str(ids)[:50]), self.assertRaises(ClientError):
                client.search(movie(), ids)
            self.assertEqual(api.calls, [])
            self.assertEqual(download.calls, [])
        for data in (None, {}, movie(title=''), movie(title='bad\nname')):
            client, api, _ = self.client()
            with self.subTest(movie=data), self.assertRaises(ClientError):
                client.search(data, [7])
            self.assertEqual(api.calls, [])

    def test_disabled_or_missing_selected_indexer_cannot_be_reported_as_empty_success(self):
        for rows in ([indexer(enabled=False)], [indexer(id=8)], []):
            client, api, _ = self.client([Response(rows)])
            with self.subTest(rows=rows), self.assertRaises(ClientError):
                client.search(movie(), [7])
            self.assertEqual([call['method'] for call in api.calls], ['GET'])

    def test_search_without_valid_optional_ids_still_sends_title_and_fixed_scope(self):
        client, api, _ = self.client([Response([indexer()]), Response({'results': None, 'total': 0})])
        result = client.search(movie(imdbId='https://secret', tmdbId=True, year='2024'), [7])
        self.assertEqual(result['candidates'], [])
        self.assertTrue(result['complete'])
        self.assertEqual(api.calls[-1]['json'], {'query': 'Example Movie', 'categories': [2000],
            'indexer_ids': [7], 'limit': 100, 'offset': 0})

    def test_partial_truncated_and_async_answers_never_claim_complete_or_repeat_post(self):
        for response in (Response({'results': [candidate()], 'total': 1, 'partial': True, 'jobId': 12}),
                         Response({'results': [candidate()], 'total': 9}),
                         Response({'results': [], 'total': 0, 'partial': True}),
                         Response({'results': [], 'total': 0, 'errors': [{'message': 'private-error'}]}),
                         Response({'results': [], 'total': 0, 'failedIndexers': [7]}),
                         Response({'results': [], 'total': 0, 'missing_indexer_ids': [7]}),
                         Response({'results': [], 'total': 0, 'status': 'running'}),
                         Response({'jobId': 12}, status=202),
                         Response({'results': [candidate()], 'total': 1}, status=202)):
            client, api, _ = self.client([Response([indexer()]), response])
            client.on_rate_limit = lambda *_: self.fail('Accepted searches must not be repeated')
            with self.subTest(response=response):
                result = client.search(movie(), [7])
            self.assertFalse(result['complete'])
            self.assertNotIn('private-', result['message'])
            self.assertEqual([call['method'] for call in api.calls], ['GET', 'POST'])

    def test_unselected_indexer_and_malformed_results_are_rejected_entirely(self):
        values = [None, {}, {'results': None, 'total': 1}, {'results': [], 'total': True},
            {'results': [], 'total': 0, 'partial': 'false'}, {'results': [candidate()], 'total': 0}]
        for bad in (candidate(indexer_id=8), candidate(indexer_id=True), candidate(size=-1),
                    candidate(size=True), candidate(seeders=-1), candidate(seeders='12'),
                    candidate(title=''), candidate(infohash_v1='invalid'), candidate(download_url='bad\nurl')):
            values.append({'results': [candidate(), bad], 'total': 2})
        for value in values:
            client, api, _ = self.client([Response([indexer()]), Response(value)])
            with self.subTest(value=value), self.assertRaises(ClientError):
                client.search(movie(), [7])
            self.assertEqual(len(api.calls), 2)

    def test_only_the_limited_request_repeats_and_releases_its_connection_before_waiting(self):
        limited = [Response(status=429, headers={'Retry-After': value}) for value in
                   (' 900 ', 'Thu, 01 Jan 1970 00:01:00 GMT', 'not a date')]
        client, api, downloads = self.client([limited[0], Response([indexer()]), limited[1], limited[2],
                                               Response({'results': [candidate()], 'total': 1})])
        waits = []

        def wait(delay, attempt):
            self.assertTrue(limited[len(waits)].closed)
            waits.append((delay, attempt))

        client.on_rate_limit = wait
        with patch('linkcheck.qui_search_client.time.time', return_value=11.2):
            result = client.search_tv({'title': 'Serie'}, [7], 2, 4)
        self.assertTrue(result['complete'])
        self.assertEqual(len(result['candidates']), 1)
        self.assertEqual(waits, [(900, 1), (49, 1), (None, 2)])
        self.assertEqual([call['method'] for call in api.calls], ['GET', 'GET', 'POST', 'POST', 'POST'])
        self.assertEqual(api.calls[0], api.calls[1])
        self.assertEqual(api.calls[2:], [api.calls[2]] * 3)
        self.assertEqual(downloads.calls, [])

    def test_rate_limit_has_a_retry_budget_and_never_shortens_excessive_waits(self):
        for value, expected in [('901', []), ('9' * 5000, []), ('Thu, 01 Jan 1970 00:16:00 GMT', []),
                                (None, [None] * 3), ('-2', [None] * 3), ('0', [0] * 3)]:
            with self.subTest(value=str(value)[:32]), patch('linkcheck.qui_search_client.time.time', return_value=0):
                limits = [Response(status=429, headers={'Retry-After': value}) for _ in range(1 + len(expected))]
                client, api, _ = self.client(limits)
                waits = []
                client.on_rate_limit = lambda delay, attempt: waits.append((delay, attempt))
                with self.assertRaisesRegex(QuiRateLimitError, '^Qui: Suchlimit erreicht'):
                    client.indexers()
                self.assertEqual(waits, list(zip(expected, range(1, 4))))
                self.assertEqual(len(api.calls), len(limits))
                self.assertTrue(all(response.closed for response in limits))

    def test_cancel_during_rate_limit_wait_never_resends_the_query(self):
        client, api, _ = self.client([Response([indexer()]), Response(status=429)])

        def stop(delay, attempt):
            raise _Cancelled()

        client.on_rate_limit = stop
        with self.assertRaises(_Cancelled):
            client.search(movie(), [7])
        self.assertEqual(len(api.calls), 2)

    def test_download_never_uses_search_rate_limit_retry(self):
        client, _, download = self.client(downloads=[Response(status=429)])
        client.on_rate_limit = lambda *_: self.fail('Do not retry torrent downloads')
        with self.assertRaises(ClientError):
            client.download(candidate(), indexer())
        self.assertEqual(len(download.calls), 1)

    def test_search_transport_is_bounded_redacted_and_does_not_retry(self):
        for response in (Response(status=403), Response(status=429), Response(status=500),
                         Response(status=302, headers={'Location': 'https://private-indexer-key.example'}),
                         Response(raw=b'private-qui-key'),
                         Response({}, headers={'Content-Length': str(5 * 1024 * 1024)}),
                         requests.Timeout('private-qui-key private-indexer-key')):
            client, api, _ = self.client([Response([indexer()]), response])
            if getattr(response, 'status_code', None) != 429:
                client.on_rate_limit = lambda *_: self.fail('Only explicit HTTP 429 responses are retryable')
            with self.subTest(response=response), self.assertRaises(ClientError) as caught:
                client.search(movie(), [7])
            self.assertNotIn('private-', str(caught.exception))
            self.assertEqual(len(api.calls), 2)
            if isinstance(response, Response):
                self.assertTrue(response.closed)

    def test_prowlarr_download_validates_torrent_and_never_sends_qui_auth_or_cookies(self):
        raw = torrent_bytes()
        response = Response(raw=raw, headers={'Content-Type': 'application/x-bittorrent'})
        client, api, download = self.client(downloads=[response])
        download.headers.update({'X-API-Key': 'private-qui-key', 'Authorization': 'private-auth'})
        download.cookies.set('session', 'private-cookie')
        download.auth = ('private-user', 'private-password')
        entry = candidate(infohash_v1=parse_torrent(raw)['infohash'])
        self.assertEqual(client.download(entry, indexer()), raw)
        call = download.calls[0]
        self.assertEqual(call['method'], 'GET')
        self.assertEqual(call['url'], entry['download_url'])
        self.assertEqual(call['headers'], {'Accept': 'application/x-bittorrent, application/octet-stream'})
        self.assertIsNone(call['auth'])
        self.assertEqual(call['cookies'], {})
        self.assertFalse(download.trust_env)
        self.assertFalse(call['allow_redirects'])
        self.assertTrue(call['stream'])
        self.assertEqual(api.calls, [])
        self.assertTrue(response.closed)

    def test_known_prowlarr_and_jackett_download_routes_respect_external_id_and_basepath(self):
        cases = [
            (indexer(), 'https://prowlarr.example/prowlarr/api/v1/indexer/42/download?apikey=secret&link=id'),
            (indexer(backend='jackett', base_url='https://jackett.example/jackett', indexer_id='selected'),
             'https://jackett.example/jackett/dl/selected/?jackett_apikey=secret&path=opaque'),
            (indexer(backend='jackett', base_url='https://jackett.example/jackett/api/v2.0/indexers/selected/results/torznab/', indexer_id=''),
             'https://jackett.example/jackett/dl/selected?jackett_apikey=secret&path=opaque')]
        for idx, url in cases:
            client, _, download = self.client(downloads=[Response(raw=torrent_bytes())])
            with self.subTest(url=url):
                self.assertEqual(client.download(candidate(download_url=url), idx), torrent_bytes())
            self.assertEqual(len(download.calls), 1)

    def test_download_rejects_foreign_origin_path_ids_protocols_and_credentials_before_io(self):
        invalid_urls = [
            'https://evil.example/prowlarr/42/download?apikey=secret',
            'http://prowlarr.example/prowlarr/42/download?apikey=secret',
            'https://prowlarr.example:9443/prowlarr/42/download?apikey=secret',
            'https://prowlarr.example.evil/prowlarr/42/download?apikey=secret',
            'https://user:secret@prowlarr.example/prowlarr/42/download?apikey=secret',
            'https://prowlarr.example/prowlarr/7/download?apikey=secret',
            'https://prowlarr.example/prowlarr/43/download?apikey=secret',
            'https://prowlarr.example/42/download?apikey=secret',
            'https://prowlarr.example/prowlarr/../42/download?apikey=secret',
            'https://prowlarr.example/prowlarr/%34%32/download?apikey=secret',
            'https://prowlarr.example/prowlarr/42%2fdownload?apikey=secret',
            'https://prowlarr.example/prowlarr//42/download?apikey=secret',
            'https://prowlarr.example/prowlarr/42/download?apikey=secret#fragment',
            'https://prowlarr.example/prowlarr/api/v1/command?apikey=secret',
            'https://prowlarr.example/prowlarr/42/download?link=opaque',
            'https://prowlarr.example/prowlarr/42/download?apikey=private%2Dqui%2Dkey&link=opaque',
            '//prowlarr.example/prowlarr/42/download?apikey=secret', 'file:///etc/passwd',
            'magnet:?xt=private-passkey', '']
        for url in invalid_urls:
            client, api, download = self.client()
            with self.subTest(url=url), self.assertRaises(ClientError) as caught:
                client.download(candidate(download_url=url), indexer())
            self.assertNotIn('private-passkey', str(caught.exception))
            self.assertEqual(api.calls + download.calls, [])

    def test_can_download_uses_same_allowlist_without_any_network(self):
        client, api, download = self.client()
        self.assertTrue(client.can_download(candidate(), indexer()))
        for item, idx in ((candidate(), indexer(backend='native')),
                          (candidate(download_url=''), indexer()),
                          (candidate(indexer_id=8), indexer()),
                          (candidate(infohash_v1=True), indexer()),
                          (candidate(download_url='https://evil.example/42/download?apikey=secret'), indexer()),
                          (None, indexer()), (candidate(), None)):
            with self.subTest(candidate=item, indexer=idx):
                self.assertFalse(client.can_download(item, idx))
        self.assertEqual(api.calls + download.calls, [])
        for idx in (indexer(id=8), indexer(enabled=False), indexer(backend='native'),
                    indexer(has_basic_auth=True), indexer(indexer_id=''),
                    indexer(backend='jackett', indexer_id='all')):
            client, api, download = self.client()
            with self.subTest(indexer=idx), self.assertRaises(ClientError):
                client.download(candidate(), idx)
            self.assertEqual(api.calls + download.calls, [])

    def test_download_redirect_timeout_oversize_or_invalid_metainfo_is_safe_and_not_retried(self):
        responses = [Response(status=301, headers={'Location': 'https://tracker/private-passkey'}),
            Response(status=401), Response(status=500), requests.Timeout('private-indexer-key'),
            Response(raw=b'<html>private-passkey</html>'), Response(raw=b'magnet:?xt=private-passkey'),
            Response(raw=torrent_bytes(), headers={'Content-Length': str(17 * 1024 * 1024)})]
        for response in responses:
            client, _, download = self.client(downloads=[response])
            with self.subTest(response=response), self.assertRaises(ClientError) as caught:
                client.download(candidate(), indexer())
            self.assertNotIn('private-', str(caught.exception))
            self.assertEqual(len(download.calls), 1)
            if isinstance(response, Response):
                self.assertTrue(response.closed)
        client, _, download = self.client(downloads=[Response(raw=b'x' * 300)])
        with patch('linkcheck.qui_search_client.MAX_TORRENT_BYTES', 128), self.assertRaises(ClientError):
            client.download(candidate(), indexer())
        self.assertEqual(len(download.calls), 1)

    def test_download_rejects_different_infohash_and_close_releases_both_sessions(self):
        client, api, download = self.client(downloads=[Response(raw=torrent_bytes())])
        with self.assertRaises(ClientError):
            client.download(candidate(infohash_v1='0' * 40), indexer())
        client.close()
        self.assertTrue(api.closed)
        self.assertTrue(download.closed)
        same = Session()
        with self.assertRaises(ClientError):
            QuiSearchClient(config(), same, same)


if __name__ == '__main__':
    unittest.main()
