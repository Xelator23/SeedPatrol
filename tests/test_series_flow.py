"""Sonarr across scan, inventory, scoped search, piece verification and the real import worker."""

from copy import deepcopy
from io import BytesIO
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.import_journal import new_import_journal, plan_conflicts
from linkcheck.qui_search_client import QuiRateLimitError, QuiSearchClient
from linkcheck.torrent_meta import parse_torrent
from tests.test_qui_search_client import Response, Session, candidate, indexer
from tests.test_qui_search_manager import bencode, SearchClient


def season_torrent(contents, names=None, name=b'Original.S02'):
    data = b''.join(contents)
    names = names or [b'Original.S02E03.mkv', b'Original.S02E05E06.mkv', b'Original.S02E07.mkv']
    files = [{b'length': len(payload), b'path': [name]} for payload, name in zip(contents, names)]
    return bencode({b'announce': b'https://tracker.example/secret-passkey/announce',
                    b'info': {b'name': name, b'files': files, b'piece length': 8,
                              b'pieces': b''.join(hashlib.sha1(data[i:i + 8]).digest()
                                                 for i in range(0, len(data), 8))}})


class SeriesFlowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        self.tv, self.movies, self.torrents = data / 'tv', data / 'movies', data / 'torrents'
        folder = self.tv / 'Nordlicht' / 'Season 02'
        for path in (folder, self.movies, self.torrents):
            path.mkdir(parents=True)
        self.cfg = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
            'http://qbit.example', '', '', str(data), str(self.movies), str(self.torrents), str(data / 'config'),
            repair_enabled=True, sonarr_url='http://sonarr.example', sonarr_api_key='sonarr-secret',
            series_root=str(self.tv), qui_url='http://qui.example', qui_instance_id=3, qui_api_key='qui-secret')
        self.content = [b'first episode', b'two episodes in one video!']
        self.files = []
        for i, numbers in enumerate(([3], [5, 6]), 1):
            video = folder / f'Local File {i}.mkv'
            video.write_bytes(self.content[i-1])
            self.files.append(dict(id=i, title=f'Nordlicht S02E{numbers[0]:02}', series_id=88, season=2,
                                   year=2025, series_title='Nordlicht', tvdb_id=991, hasFile=True, path=str(folder.parent),
                                   movieFile=dict(id=i, path=str(video), size=video.stat().st_size),
                                   sonarr_url='http://sonarr.example/series/nordlicht',
                                   episodes=[dict(id=n, number=n, season=2, title=f'Folge {n}') for n in numbers]))
        self.api = MagicMock()
        self.api.library.side_effect = lambda **kwargs: dict(files=deepcopy(self.files), series_count=1,
            episode_count=4, excluded_no_file=1, no_file_episodes=[dict(series_id=88, number=7, season=2, title='Siebte')])
        self.api.series_files.side_effect = lambda series_id: deepcopy(self.files) if series_id == 88 else []
        self.api.poster.return_value = (b'example-image', 'image/jpeg')
        for module in ('sonarr', 'qui_search_manager', 'torrent_import_plan'):
            self.enterContext(patch(f'linkcheck.{module}.SonarrClient', return_value=self.api))
        self.qbit = MagicMock()
        self.qbit.torrents.return_value = []
        self.qbit.import_options.return_value = dict(categories=[dict(name='TV', save_path='')], tags=[])
        for module in ('scanner', 'torrent_import_manager', 'torrent_import_fs'):
            self.enterContext(patch(f'linkcheck.{module}.QbitClient', return_value=self.qbit))
        self.enterContext(patch('linkcheck.torrent_import_fs._POLL_SECONDS', 0))
        self.search = SearchClient()
        self.search.search_tv = MagicMock(side_effect=lambda *args: deepcopy(self.search.response))
        self.search.data = season_torrent(self.content)
        self.enterContext(patch('linkcheck.qui_search_manager.QuiSearchClient', return_value=self.search))
        self.app = create_app(self.cfg)
        self.client = self.app.test_client()
        self.store = self.app.extensions['linkcheck_store']
        self.worker = self.app.extensions['linkcheck_manager']
        self.addCleanup(self.store.close)
        self.addCleanup(self.join)
        self.store.register_trackers(['tracker.example'])
        self.previous = dict(movies=[dict(id=1, title='Film', path=str(self.movies / 'one.mkv'), statuses={})])
        self.store.set_snapshot(self.previous)
        self.headers = {'X-LinkCheck-Request': '1'}

    def join(self):
        if self.worker.thread:
            self.worker.thread.join(10)
            self.assertFalse(self.worker.thread.is_alive())

    def post(self, url, data, status=202):
        result = self.client.post(url, json=data, headers=self.headers)
        self.assertEqual(result.status_code, status, result.get_data(as_text=True))
        self.join()
        return result.json

    def scan(self, **params):
        self.post('/api/scan', dict(library='sonarr', **params))
        self.assertEqual(self.worker.state['phase'], 'complete', self.worker.state)
        self.assertEqual(self.store.snapshot(), self.previous)
        return self.store.snapshot('sonarr')

    def test_scoped_state_and_episode_sha_keep_double_episode_and_film_separate(self):
        self.qbit.torrents.return_value = [dict(hash='a'*40, progress=1, state='stalledUP',
                                                 save_path=str(self.torrents), name='Release')]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/announce')]
        self.qbit.files.return_value = [dict(name='renamed.mkv', size=len(self.content[1]), progress=1, priority=1)]
        (self.torrents / 'renamed.mkv').write_bytes(self.content[1])
        first = self.scan()
        self.assertEqual(first['movies'][1]['statuses']['tracker.example']['status'], 'candidate')
        second = self.scan(deep=True, movie_id=2)
        self.assertEqual(first['movies'][0], second['movies'][0])
        self.assertEqual(second['movies'][1]['statuses']['tracker.example']['status'], 'copy')
        self.assertEqual(second['scanned_at'], first['scanned_at'])
        state = self.client.get('/api/state?library=sonarr').json
        self.assertIsNone(state['snapshot'])
        self.assertEqual(state['sonarr_summary'], dict(series_count=1, episode_count=4, excluded_no_file=1))
        self.assertEqual(state['sonarr_open_count'], 1)
        self.assertEqual(len(state['sonarr_snapshot']['movies']), 2)
        self.assertEqual(len(state['sonarr_snapshot']['movies'][1]['episodes']), 2)
        radarr = self.client.get('/api/state?library=radarr').json
        self.assertIsNone(radarr['sonarr_snapshot'])
        self.assertEqual(radarr['sonarr_open_count'], 1)
        self.assertEqual(self.client.get('/api/sonarr/posters/88').data, b'example-image')
        self.assertEqual(self.client.get('/api/sonarr/posters/1').status_code, 404)
        self.assertEqual(self.client.get('/api/history?library=radarr').json['total'], 0)
        self.assertEqual(self.client.get('/api/history?library=sonarr&kind=sha').json['total'], 1)
        self.assertEqual(self.client.get('/api/history?library=unknown').status_code, 400)
        self.post('/api/scan', {'library': 'other'}, 400)

    def test_sonarr_badge_follows_tracker_preferences_without_opening_series(self):
        state_url = '/api/state?library=radarr'
        self.assertIsNone(self.client.get(state_url).json['sonarr_open_count'])
        first, second = 'tracker.example', 'second.example'
        self.store.register_trackers([second])
        files = [dict(file, statuses={first: dict(status='linked'), second: dict(status='unknown')})
                 for file in self.files]
        files.append(dict(id=3, series_id=99, season=1, episodes=[], statuses={}))
        self.store.set_snapshot(dict(movies=files, no_file_episodes=[dict(series_id=100, season=1, number=1)]),
                                'sonarr')
        self.assertEqual(self.client.get(state_url).json['sonarr_open_count'], 0)
        for selected, mode, expected in (([second], 'any', 1), ([first, second], 'any', 1),
                                         ([first, second], 'all', 0), ([], 'any', None)):
            with self.subTest(selected=selected, mode=mode):
                result = self.client.put('/api/preferences', headers=self.headers,
                                         json=dict(selected_trackers=selected, missing_mode=mode))
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json['sonarr_open_count'], expected)
                state = self.client.get(state_url).json
                self.assertIsNone(state['sonarr_snapshot'])
                self.assertEqual(state['sonarr_open_count'], expected)
        self.api.library.assert_not_called()

    def test_series_posters_are_scoped_and_invalidated(self):
        self.scan()
        self.assertTrue(self.store.has_poster('radarr', 1))
        with patch.object(self.store, 'snapshot', wraps=self.store.snapshot) as read:
            self.assertTrue(self.store.has_poster('sonarr', 88))
            self.assertFalse(self.store.has_poster('sonarr', 1))
            read.assert_called_once_with('sonarr')
        self.store.set_settings({}, invalidate_sonarr=True)
        self.assertEqual(self.client.get('/api/sonarr/posters/88').status_code, 404)
        self.api.poster.assert_not_called()
        self.assertTrue(self.store.has_poster('radarr', 1))

    def test_targeted_sha_rejects_reassigned_series(self):
        original = self.scan()
        self.files[0]['tvdb_id'] += 1
        self.post('/api/scan', dict(library='sonarr', deep=True, movie_id=1))
        self.assertEqual(self.worker.state['phase'], 'error')
        self.assertEqual(self.store.snapshot('sonarr'), original)

    def test_failed_series_scan_retains_both_snapshots(self):
        original = self.scan()
        self.api.library.side_effect = ClientError('Sonarr fehlgeschlagen')
        self.post('/api/scan', dict(library='sonarr'))
        self.assertEqual(self.worker.state['phase'], 'error')
        self.assertEqual(self.store.snapshot('sonarr'), original)
        self.assertEqual(self.store.snapshot(), self.previous)

    def start_search(self, ids, *, mappings=None, **options):
        mappings = mappings or {'tracker.example': [11]}
        self.store.register_trackers(list(mappings))
        self.scan()
        self.app.extensions['linkcheck_qui_search'].save_mappings(mappings)
        preview = self.post('/api/qui/search/preview', dict(library='sonarr', movie_ids=ids,
                            tracker_ids=list(mappings), **options), 200)
        self.assertEqual(preview['library'], 'sonarr')
        self.assertEqual(preview.get('packs_only', False), options.get('packs_only', False))
        self.started_search = self.post('/api/qui/search/start', dict(preview_id=preview['preview_id']))
        result = self.client.get('/api/qui/search').json
        self.assertEqual(result['library'], 'sonarr')
        self.assertNotIn('secret-passkey', str(result))
        self.assertEqual(result.get('packs_only', False), options.get('packs_only', False))
        if options.get('packs_only') and result['status'] in {'completed', 'partial'}:
            initial = self.started_search['series_progress']
            if result.get('rate_limit_exhausted'):
                self.assertLess(result['series_progress']['current'], initial['total'])
            else:
                self.assertEqual(result['series_progress'], dict(initial, current=initial['total']))
        else:
            self.assertNotIn('series_progress', result)
        return result

    def test_progress_counts_seasons_then_unique_episode_numbers_without_counting_trackers(self):
        manager = self.app.extensions['linkcheck_qui_search']
        progress = []
        self.files[0]['season'] = self.files[0]['episodes'][0]['season'] = 0
        def replies(*args):
            job = manager.status()
            progress.append((job['series_progress'], self.worker.state.get('series_progress')))
            return dict(complete=True, candidates=[])
        self.search.search_tv.side_effect = replies
        job = self.start_search([1, 2], mappings={'tracker.example': [11], 'other.example': [22]})
        expected = [dict(kind='pack', current=0, total=2), dict(kind='pack', current=1, total=2),
                    dict(kind='episode', current=0, total=3), dict(kind='episode', current=1, total=3),
                    dict(kind='episode', current=1, total=3)]
        self.assertEqual(self.started_search['series_progress'], expected[0])
        self.assertEqual(progress, [(step, step) for step in expected])
        self.assertEqual((job['current'], job['total']), (2, 2))
        self.assertNotIn('series_progress', self.worker.state)

    def test_series_progress_does_not_survive_stop(self):
        manager = self.app.extensions['linkcheck_qui_search']
        stopping = []
        def cancel(*args):
            stopping.append(manager.stop(manager.status()['job_id']))
            return dict(complete=True, candidates=[])
        self.search.search_tv.side_effect = cancel
        job = self.start_search([1, 2])
        self.assertEqual(self.started_search['series_progress'], dict(kind='pack', current=0, total=1))
        self.assertEqual(job['status'], 'stopped')
        self.assertNotIn('series_progress', stopping[0])
        self.assertNotIn('series_progress', self.worker.state)

    def test_season_tvdb_only_season_request_keeps_seven_releases_and_checks_each(self):
        title = 'Beacon: The Lost Island (2024)'
        folder = self.tv / 'Leuchtfeuer' / 'Season 01'
        folder.mkdir(parents=True)
        videos = [f'episode {i}'.encode() for i in range(1, 9)]
        template, self.files = self.files[0], []
        for i, data in enumerate(videos, 1):
            path = folder / f'Leuchtfeuer S01E{i:02}.mkv'
            path.write_bytes(data)
            self.files.append(dict(template, id=i, season=1, year=2024, series_title=title,
                                   tvdb_id=999991, title=f'{title} S01E{i:02}', path=str(folder.parent),
                                   movieFile=dict(id=i, path=str(path), size=len(data)),
                                   episodes=[dict(id=i, number=i, season=1, title=f'Folge {i}')]))
        release = 'Leuchtfeuer – Die verschollene Insel 2024 S01 GERMAN DL 1080p WEB-DL DDP 5.1 ATMOS NF DV HDR H.265-DemoHD'
        hits = [candidate(indexer_id=11, title=release if i == 0 else f'Leuchtfeuer S01 Release {i}',
                          guid=str(i), download_url=f'https://prowlarr.example/42/download?id={i}')
                for i in range(7)]
        catalog = [indexer(id=11, name='TestIndex', capabilities=['tv-search', ' TV-SEARCH-TVDBID '])]
        api = Session([Response(catalog), Response(catalog), Response(dict(total=7, results=hits))])
        client = QuiSearchClient(self.cfg, api)
        self.addCleanup(client.close)
        self.search.catalog = client.indexers()
        self.search.search_tv.side_effect = client.search_tv
        names = [f'Leuchtfeuer.S01E{i:02}.mkv'.encode() for i in range(1, 9)]
        def download(hit, indexer, cancel=None):
            content = videos if hit['guid'] == '0' else [b'other bytes'] * 8
            return season_torrent(content, names, name=b'Leuchtfeuer.S01')
        self.search.download = MagicMock(side_effect=download)
        job = self.start_search(list(range(1, 9)), series_scope=dict(series_id=88, season=1))
        self.assertEqual(job['status'], 'completed', job)
        self.assertEqual([c['json'] for c in api.calls if c['method'] == 'POST'],
                         [dict(query='', tvdb_id='999991', season=1, categories=[5000],
                               indexer_ids=[11], limit=100, offset=0)])
        self.assertEqual(job['series_queries'], ['TVDB-ID 999991'])
        results = [c for m in job['movies'] for c in m['candidates']]
        self.assertEqual([c['title'] for c in results], [hit['title'] for hit in hits])
        self.assertEqual(self.search.download.call_count, 7)
        self.assertEqual([c['title'] for c in results if c['verification']['status'] == 'matched'], [release])
        self.assertEqual({c['search_kind'] for c in results}, {'pack'})
        self.assertEqual([c['episode_count'] for c in results if 'episode_count' in c], [8])

    def test_tvdb_fallback_only_for_indexer_without_retained_pack(self):
        for row in self.files:
            row['series_title_de'] = 'Das – Nordlicht (2025)'
        for item in self.search.catalog:
            item['tvdb_search'] = True
        def replies(show, indexers, season, episode):
            if episode is not None:
                return dict(complete=True, candidates=[])
            if 'tvdbId' in show:
                return deepcopy(self.search.response)
            return dict(complete=True, candidates=[dict(self.search.response['candidates'][0], indexer_id=22)])
        self.search.search_tv.side_effect = replies
        job = self.start_search([1, 2], mappings={'tracker.example': [11, 22]})
        self.assertEqual(job['status'], 'completed', job)
        self.assertEqual([c.args for c in self.search.search_tv.call_args_list],
                         [({'tvdbId': 991}, [11, 22], 2, None), ({'title': 'Das Nordlicht'}, [22], 2, None)])
        self.assertEqual(job['series_queries'], ['TVDB-ID 991', 'Das Nordlicht'])

    def test_tvdb_episode_keeps_number_and_retries_only_after_empty_success(self):
        self.search.catalog[0]['tvdb_search'] = True
        self.search.search_tv.side_effect = [dict(complete=True, candidates=[]),
                                             dict(complete=False, candidates=[], message='Zeitlimit')]
        job = self.start_search([1], episode_only=True)
        self.assertEqual(job['status'], 'partial')
        self.assertEqual([c.args for c in self.search.search_tv.call_args_list],
                         [({'tvdbId': 991}, [11], 2, 3), ({'title': 'Nordlicht'}, [11], 2, 3)])

    def test_tvdb_error_does_not_trigger_a_title_retry(self):
        self.search.catalog[0]['tvdb_search'] = True
        self.files[0]['series_title_de'] = 'Polarlicht'
        self.search.search_tv.side_effect = ClientError('Suchlimit erreicht')
        job = self.start_search([1], episode_only=True)
        self.assertEqual(job['status'], 'partial')
        self.assertIn('Suchlimit', job['movies'][0]['message'])
        self.search.search_tv.assert_called_once_with({'tvdbId': 991}, [11], 2, 3)

    def test_episode_returned_for_pack_does_not_prevent_title_fallback(self):
        self.search.catalog[0]['tvdb_search'] = True
        def replies(show, indexers, season, episode):
            self.search.data = season_torrent(self.content[:1] if 'tvdbId' in show else self.content)
            return deepcopy(self.search.response)
        self.search.search_tv.side_effect = replies
        job = self.start_search([1, 2])
        self.assertEqual([c.args for c in self.search.search_tv.call_args_list],
                         [({'tvdbId': 991}, [11], 2, None), ({'title': 'Nordlicht'}, [11], 2, None)])
        pack, = job['movies'][0]['candidates']
        self.assertEqual(pack['verification']['video_count'], 2)

    def test_changed_translation_invalidates_preview_before_querying_qui(self):
        self.scan()
        self.app.extensions['linkcheck_qui_search'].save_mappings({'tracker.example': [11]})
        preview = self.post('/api/qui/search/preview', dict(library='sonarr', movie_ids=[1],
                            tracker_ids=['tracker.example']), 200)
        self.files[0]['series_title_de'] = 'Anderer Titel'
        self.post('/api/qui/search/start', dict(preview_id=preview['preview_id']), 409)
        self.search.search_tv.assert_not_called()

    def test_episode_retry_skips_completed_pack_and_files(self):
        def answer(show, ids, season, number):
            if number == 5:
                raise QuiRateLimitError()
            return dict(complete=True, candidates=[])
        self.search.search_tv.side_effect = answer
        job = self.start_search([1, 2])
        self.assertEqual([call.args[-1] for call in self.search.search_tv.call_args_list], [None, 3, 5])
        self.assertEqual(job['status'], 'partial')
        self.assertEqual(job['movies'][1]['incomplete_kinds'], ['episode'])
        data = dict(library='sonarr', movie_ids=[2], tracker_ids=['tracker.example'], episode_only=False,
                    retry_job_id=job['job_id'])
        for change in (dict(episode_only=True), dict(packs_only=True), dict(series_scope=dict(series_id=88))):
            self.post('/api/qui/search/preview', dict(data, **change), 409)
        for invalid in (None, '', True, 'x' * 129):
            self.post('/api/qui/search/preview', dict(data, retry_job_id=invalid), 400)
        self.search.search_tv.side_effect = lambda *args: dict(candidates=[], complete=True)
        preview = self.post('/api/qui/search/preview', data, 200)
        started = self.post('/api/qui/search/start', dict(preview_id=preview['preview_id']))
        self.assertTrue(started['retry_episodes_only'])
        self.assertEqual(started['series_progress'], dict(kind='episode', current=0, total=2))
        self.assertEqual([call.args[-1] for call in self.search.search_tv.call_args_list], [None, 3, 5, 5, 6])
        self.assertEqual(self.client.get('/api/qui/search').json['status'], 'completed')

    def test_pack_limit_keeps_earlier_verified_season_out_of_retry(self):
        extra = deepcopy(self.files[0])
        video = Path(extra['movieFile']['path']).with_name('next.mkv')
        video.write_bytes(b'next season')
        extra.update(id=3, season=3, episodes=[dict(id=8, number=1, title='Next', season=3)],
                     movieFile=dict(id=3, path=str(video), size=video.stat().st_size))
        self.files.append(extra)
        self.search.search_tv.side_effect = [deepcopy(self.search.response), QuiRateLimitError()]
        job = self.start_search([1, 2, 3])
        self.assertEqual([row['complete'] for row in job['movies']], [True, True, False])
        first = self.store.get_history(job['movies'][0]['history_id'])
        self.assertEqual(first['details']['qui_search_result']['candidates'][0]['verification']['status'], 'matched')
        preview = self.post('/api/qui/search/preview', dict(library='sonarr', tracker_ids=['tracker.example'],
                            movie_ids=[3], episode_only=False, retry_job_id=job['job_id']), 200)
        self.search.search_tv.side_effect = lambda *args: dict(candidates=[], complete=True)
        self.post('/api/qui/search/start', dict(preview_id=preview['preview_id']))
        self.assertEqual([call.args[2:] for call in self.search.search_tv.call_args_list],
                         [(2, None), (3, None), (3, None), (3, 1)])

    def test_pack_retry_never_adds_episode_search(self):
        self.search.search_tv.side_effect = QuiRateLimitError()
        job = self.start_search([1, 2], packs_only=True)
        self.assertEqual(job['status'], 'partial')
        self.assertEqual(self.search.search_tv.call_count, 1)
        data = dict(library='sonarr', movie_ids=[1, 2], tracker_ids=['tracker.example'], packs_only=True,
                    retry_job_id=job['job_id'])
        self.search.search_tv.side_effect = lambda *args: dict(candidates=[], complete=True)
        preview = self.post('/api/qui/search/preview', data, 200)
        self.post('/api/qui/search/start', dict(preview_id=preview['preview_id']))
        self.assertEqual([call.args[-1] for call in self.search.search_tv.call_args_list], [None, None])

    def test_incomplete_indexer_is_not_successful_zero(self):
        self.search.response = dict(candidates=[], complete=False, message='Keine Serienkategorie')
        job = self.start_search([1, 2])
        self.assertEqual(job['status'], 'partial')
        self.assertTrue(all('Serienkategorie' in m['message'] for m in job['movies']))
        self.assertEqual([call.args[-1] for call in self.search.search_tv.call_args_list], [None, 3, 5, 6])
        self.assertTrue(all(c.args[1] == [11] for c in self.search.search_tv.call_args_list))
        self.assertEqual(self.client.get('/api/history?kind=qui&library=sonarr').json['items'][0]['status'], 'error')

    def test_episode_with_sample_is_still_checked_as_one_episode(self):
        self.search.data = season_torrent([self.content[0], b'clip'], [b'Original.S02E03.mkv', b'sample.mkv'])
        job = self.start_search([1], episode_only=True)
        candidate = job['movies'][0]['candidates'][0]
        self.assertEqual(candidate['verification']['status'], 'unverifiable')
        self.assertFalse(candidate['import_available'])
        rows = candidate['verification']['diagnostics']['files']
        self.assertEqual([(r['kind'], r['status']) for r in rows], [('video', 'partial'), ('sample', 'missing')])
        self.assertEqual(rows[0]['verified_bytes'], 8)
        self.assertEqual((rows[0]['season'], rows[0]['episode_numbers']), (2, [3]))
        self.assertNotIn('episode_numbers', rows[1])
        self.assertEqual([call.args[2:] for call in self.search.search_tv.call_args_list], [(2, 3)])

    def test_explicit_episode_never_queries_or_hashes_pack(self):
        # Even if the indexer includes a pack in an episode response, no
        # other video in the directory should be verified or offered.
        with patch('linkcheck.qui_search_manager.verify_candidate') as verify:
            job = self.start_search([1], episode_only=True)
        verify.assert_not_called()
        self.assertTrue(job['episode_only'])
        self.assertEqual(job['movies'][0]['candidates'], [])
        self.assertEqual([call.args[2:] for call in self.search.search_tv.call_args_list], [(2, 3)])

    def test_one_filtered_row_still_tries_the_pack_when_not_an_episode_click(self):
        job = self.start_search([2], episode_only=False)
        self.assertFalse(job['episode_only'])
        self.assertEqual(job['movies'][0]['candidates'][0]['verification']['status'], 'matched')
        self.assertEqual(job['movies'][0]['candidates'][0]['episode_count'], 3)
        self.assertEqual([call.args[2:] for call in self.search.search_tv.call_args_list], [(2, None)])

    def test_persisted_search_groups_handle_specials_and_missing_metadata(self):
        row = self.files[0]
        row.update(season=0, series_title='Nordlicht sonarr-secret')
        row['episodes'][0]['season'] = 0
        self.search.allow_download = False
        self.start_search([1], episode_only=False)
        manager = self.app.extensions['linkcheck_qui_search']
        manager._load()
        job = manager.status()
        self.assertNotIn('sonarr-secret', str(job))
        self.assertNotIn('private-key', str(job))
        movie, = job['movies']
        self.assertEqual((movie['series_id'], movie['series_title'], movie['season'], movie['episode_numbers']),
                         (88, 'Nordlicht [verborgen]', 0, [3]))
        self.assertEqual([c['search_kind'] for c in movie['candidates']], ['pack', 'episode'])
        self.assertTrue(all('episode_count' not in c for c in movie['candidates']))

    def test_unrelated_or_ambiguous_scopes_are_rejected_before_search(self):
        self.scan()
        self.app.extensions['linkcheck_qui_search'].save_mappings({'tracker.example': [11]})
        body = dict(library='sonarr', movie_ids=[1], tracker_ids=['tracker.example'])
        for selection, status in [
                (dict(episode_only=True, series_scope={'series_id':88}), 400),
                (dict(series_scope={'series_id':88, 'season':False}), 400),
                (dict(series_scope={'series_id':88, 'path':'bad'}), 400),
                (dict(series_scope={'series_id':89}), 409),
                (dict(series_scope={'series_id':88, 'season':3}), 409)]:
            self.post('/api/qui/search/preview', dict(body, **selection), status)
        self.search.search_tv.assert_not_called()

    def test_pack_prevents_redundant_episode_queries_for_covered_tracker_only(self):
        progress = []
        def replies(show, indexers, season, episode):
            progress.append(self.app.extensions['linkcheck_qui_search'].status()['series_progress'])
            return deepcopy(self.search.response) if episode is None else dict(candidates=[], complete=True)
        self.search.search_tv.side_effect = replies
        job = self.start_search([1, 2], series_scope={'series_id':88, 'season':2},
                                mappings={'tracker.example':[11], 'other.example':[22]})
        self.assertEqual(job['status'], 'completed', job)
        self.assertEqual([c.args[1:] for c in self.search.search_tv.call_args_list],
                         [([11, 22], 2, None), ([22], 2, 3), ([22], 2, 5), ([22], 2, 6)])
        self.assertEqual(len(self.search.auto_downloads), 1)
        self.assertEqual(progress[1], dict(kind='episode', current=0, total=3))

    def test_pack_missing_first_episode_falls_back_only_for_that_file(self):
        video = Path(self.files[0]['movieFile']['path']).with_name('episode7.mkv')
        video.write_bytes(b'episode-seven')
        extra = deepcopy(self.files[0])
        extra.update(id=3, episodes=[dict(id=7, number=7, title='Siebte', season=2)],
                     movieFile=dict(id=3, path=str(video), size=video.stat().st_size))
        self.files.append(extra)
        progress = []
        def replies(show, indexers, season, episode):
            progress.append(self.app.extensions['linkcheck_qui_search'].status()['series_progress'])
            if episode is None:
                self.search.data = season_torrent([self.content[1], video.read_bytes()],
                                                  [b'Original.S02E05E06.mkv', b'Original.S02E07.mkv'])
            else:
                self.search.data = season_torrent(self.content[:1])
            return deepcopy(self.search.response)
        self.search.search_tv.side_effect = replies
        job = self.start_search([1, 2, 3], series_scope=dict(series_id=88, season=2))
        self.assertEqual([c.args[2:] for c in self.search.search_tv.call_args_list], [(2,None), (2,3)])
        self.assertEqual(progress, [dict(kind='pack', current=0, total=1), dict(kind='episode', current=0, total=1)])
        self.assertEqual([c['verification']['video_count'] for c in job['movies'][0]['candidates']], [2,1])
        self.assertEqual([(c['search_kind'], c['episode_count']) for c in job['movies'][0]['candidates']],
                         [('pack', 3), ('episode', 1)])
        pack, single = job['movies'][0]['candidates']
        self.assertEqual([r['episode_numbers'] for r in pack['verification']['diagnostics']['files']], [[5, 6], [7]])
        self.assertEqual(single['verification']['diagnostics']['files'][0]['episode_numbers'], [3])
        self.assertTrue(all(m['complete'] for m in job['movies']))

    def test_whole_series_pack_covers_separate_seasons_and_allows_scoped_plan(self):
        first = self.files[0]
        first.update(season=1, episodes=[dict(season=1, id=1, number=1, title='Pilot')])
        src = Path(first['movieFile']['path'])
        new = src.parent.parent / 'Season 01' / 'pilot.mkv'
        new.parent.mkdir()
        src.rename(new)
        first['movieFile']['path'] = str(new)
        self.search.data = season_torrent(self.content, [b'Original.S01E01.mkv', b'Original.S02E05E06.mkv'],
                                         name=b'Nordlicht.TV')
        manager = self.app.extensions['linkcheck_qui_search']
        progress = []
        record = manager._history
        def capture(movie):
            progress.append(manager.status()['series_progress'])
            return record(movie)
        with patch.object(manager, '_history', side_effect=capture):
            job = self.start_search([1,2], series_scope={'series_id':88})
        self.assertEqual(progress, [dict(kind='pack', current=2, total=2)])
        self.assertEqual(job['series_scope'], {'series_id':88})
        candidate = job['movies'][0]['candidates'][0]
        self.assertEqual(candidate['verification'].get('season_count'), 2, candidate)
        rows = candidate['verification']['diagnostics']['files']
        self.assertEqual([(r['season'], r['episode_numbers']) for r in rows], [(1, [1]), (2, [5, 6])])
        self.assertEqual(candidate['episode_count'], 3)
        self.assertEqual([c.args[2:] for c in self.search.search_tv.call_args_list], [(1,None)])
        self.qbit.torrent_by_hash.return_value = None
        self.post('/api/qui/search/import', dict(job_id=job['job_id'], candidate_id=candidate['id'],
                  save_path=str(self.torrents / 'TV'), category='TV', tags=[]))
        plan = self.client.get('/api/state').json['torrent_import']['plan']
        self.assertEqual(plan['series_scope'], {'series_id':88})
        self.assertEqual(len(plan['files']), 2)

    def test_all_season_lookups_precede_single_episode_fallback(self):
        self.files[0]['season'] = 1
        self.files[0]['episodes'][0]['season'] = 1
        self.search.response = dict(candidates=[], complete=True)
        job = self.start_search([1, 2], series_scope={'series_id':88})
        self.assertEqual(job['status'], 'completed')
        self.assertEqual([c.args[2:] for c in self.search.search_tv.call_args_list],
                         [(1, None), (2, None), (1, 3), (2, 5), (2, 6)])

    def test_packs_only_empty_season_counts_once_and_persists_without_episode_requests(self):
        self.search.response = dict(candidates=[], complete=True)
        job = self.start_search([1, 2], packs_only=True, series_scope=dict(series_id=88, season=2))
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(job['series_progress'], dict(kind='pack', current=1, total=1))
        self.assertEqual((job['current'], job['total']), (2, 2))
        self.assertTrue(all(m['complete'] and not m['candidates'] for m in job['movies']))
        self.assertFalse(any('abgedeckt' in m['message'] for m in job['movies']))
        self.assertNotIn('series_progress', self.worker.state)
        events = self.client.get('/api/history?kind=qui&library=sonarr').json
        self.assertEqual(events['total'], 1)
        self.assertEqual(events['items'][0]['details']['qui_search_result']['pack_title'], 'Nordlicht · Staffel 2')
        self.assertIn('Nur Staffelpacks', events['items'][0]['summary'])
        self.app.extensions['linkcheck_qui_search'].reconfigure(self.cfg)
        self.assertEqual(self.client.get('/api/qui/search').json, job)
        self.search.search_tv.assert_called_once_with({'title': 'Nordlicht'}, [11], 2, None)

    def test_packs_only_batch_keeps_failed_season_partial_and_never_switches_progress_to_episodes(self):
        self.files[0]['season'] = self.files[0]['episodes'][0]['season'] = 0
        progress = []
        def replies(show, indexers, season, episode):
            progress.append(self.worker.state.get('series_progress'))
            if season == 0:
                raise ClientError('Suchlimit erreicht')
            return dict(complete=True, candidates=[])
        self.search.search_tv.side_effect = replies
        job = self.start_search([1, 2], packs_only=True, mappings={'tracker.example': [11], 'other.example': [22]})
        self.assertEqual(job['status'], 'partial')
        self.assertIn('Suchlimit erreicht', job['movies'][0]['message'])
        self.assertEqual(progress, [dict(kind='pack', current=n, total=2) for n in range(2)])
        self.assertEqual([c.args[1:] for c in self.search.search_tv.call_args_list],
                         [([11, 22], 0, None), ([11, 22], 2, None)])

    def test_packs_only_filtered_file_drops_single_video_and_can_retry_normal_search(self):
        self.search.data = season_torrent(self.content[:1])
        job = self.start_search([1], packs_only=True, episode_only=False)
        self.assertEqual(job['movies'][0]['candidates'], [])
        self.assertEqual(job['status'], 'completed')
        self.search.search_tv.assert_called_once_with({'title': 'Nordlicht'}, [11], 2, None)
        regular = self.start_search([1], packs_only=False, episode_only=False)
        self.assertEqual(regular['movies'][0]['candidates'][0]['search_kind'], 'episode')
        self.assertEqual([c.args[2:] for c in self.search.search_tv.call_args_list], [(2,None), (2,None), (2,3)])

    def test_packs_only_rejects_non_boolean_movie_and_episode_requests(self):
        data = dict(library='sonarr', movie_ids=[1, 2], tracker_ids=['tracker.example'], packs_only=True)
        for overrides in [dict(library='radarr'), dict(movie_ids=[1]), dict(movie_ids=[1], episode_only=True),
                          dict(packs_only=1), dict(packs_only='false'), dict(packs_only=None)]:
            with self.subTest(**overrides):
                self.post('/api/qui/search/preview', dict(data, **overrides), 400)
        self.search.search_tv.assert_not_called()

    def test_packs_only_is_bound_to_the_preview(self):
        self.scan()
        manager = self.app.extensions['linkcheck_qui_search']
        manager.save_mappings({'tracker.example': [11]})
        preview = manager.preview([1, 2], ['tracker.example'], 'sonarr', packs_only=True)
        self.post('/api/qui/search/start', dict(preview_id=preview['preview_id'], packs_only=False), 400)
        manager._preview['public'].pop('packs_only')
        with self.assertRaises(ClientError):
            manager.start(preview['preview_id'])
        self.search.search_tv.assert_not_called()

    def test_pack_is_recorded_once_for_all_covered_files(self):
        job = self.start_search([1, 2], series_scope={'series_id':88, 'season':2})
        self.assertEqual(len(self.search.auto_downloads), 1)
        self.assertEqual([c.args[2:] for c in self.search.search_tv.call_args_list], [(2,None)])
        self.assertTrue(all(m['complete'] for m in job['movies']))
        self.assertEqual(job['current'], 2)
        events = self.client.get('/api/history?kind=qui&library=sonarr').json
        self.assertEqual(events['total'], 1)
        self.assertEqual(events['items'][0]['details']['qui_search_result']['pack_title'], 'Nordlicht · Staffel 2')

    def test_pack_lookup_failure_falls_back_but_search_stays_partial(self):
        self.search.data = season_torrent(self.content[:1])
        self.search.search_tv.side_effect = [ClientError('Keine Antwort'), self.search.response]
        job = self.start_search([1], series_scope=dict(series_id=88, season=2))
        self.assertEqual([c.args[2:] for c in self.search.search_tv.call_args_list], [(2,None),(2,3)])
        self.assertEqual(job['status'], 'partial')
        self.assertEqual(job['movies'][0]['candidates'][0]['verification']['status'], 'matched')

    def test_failed_live_verification_cannot_offer_an_import(self):
        manager = self.app.extensions['linkcheck_qui_search']
        with patch.object(manager, '_verification_library', side_effect=OSError):
            job = self.start_search([1])
        candidate = job['movies'][0]['candidates'][0]
        self.assertEqual(candidate['verification']['status'], 'unverifiable')
        self.assertFalse(candidate['import_available'])
        with patch.object(manager, '_download_reference') as download:
            with self.assertRaises(ClientError):
                manager.candidate_torrent(job['job_id'], candidate['id'])
            download.assert_not_called()

    def test_broken_pack_or_missing_episode_never_reaches_qbit(self):
        for contents in ([self.content[0], b'!'*len(self.content[1])], self.content+[b'not on disk']):
            self.search.data = season_torrent(contents)
            job = self.start_search([1], episode_only=False)
            candidate = job['movies'][0]['candidates'][0]
            self.assertNotEqual(candidate['verification']['status'], 'matched')
            self.assertNotIn('video_count', candidate['verification'])
            self.assertFalse(candidate['import_available'])
            self.assertFalse(self.qbit.add_torrent_stopped.called)

    def test_pack_diagnostics_keep_torrent_order_and_specials_even_on_piece_mismatch(self):
        first = self.files[0]
        first['season'] = first['episodes'][0]['season'] = 0
        self.search.data = season_torrent([self.content[1], b'!' * len(self.content[0])],
                                         [b'Original.S02E05E06.mkv', b'Original.S00E03.mkv'], name=b'Nordlicht.TV')
        job = self.start_search([1, 2], series_scope={'series_id': 88})
        candidate = job['movies'][0]['candidates'][0]
        self.assertEqual(candidate['verification']['status'], 'mismatch')
        self.assertFalse(candidate['import_available'])
        rows = candidate['verification']['diagnostics']['files']
        self.assertEqual([(r['season'], r['episode_numbers']) for r in rows], [(2, [5, 6]), (0, [3])])
        self.assertEqual(rows[-1]['status'], 'mismatch')

    def test_double_episode_is_one_video_even_in_a_season_directory(self):
        self.search.data = season_torrent(self.content[1:], [b'Original.S02E05E06.mkv'])
        job = self.start_search([2])
        self.assertEqual(self.started_search['series_progress'], dict(kind='episode', current=0, total=2))
        self.assertEqual([call.args[-1] for call in self.search.search_tv.call_args_list], [5, 6])
        verification = job['movies'][0]['candidates'][0]['verification']
        self.assertEqual(verification['status'], 'matched', verification)
        self.assertEqual(verification['video_count'], 1)
        self.assertEqual(verification['diagnostics']['files'][0]['episode_numbers'], [5, 6])
        self.assertEqual(job['movies'][0]['episode_numbers'], [5, 6])
        self.assertEqual(job['movies'][0]['candidates'][0]['episode_count'], 2)
        self.assertNotIn('Staffelpack', verification['reason'])

    def season_with_special(self):
        # All files have the same size, including S00E01 and S01E01.
        template, self.files, self.content = self.files[0], [], []
        root = self.tv / 'Nordlicht'
        names = []
        for i in range(13):
            season, number = (1, i) if i else (0, 1)
            code = f'S{season:02}E{number:02}'
            video = root / ('Season 01' if season else 'Specials') / f'Nordlicht - {code}.mkv'
            video.parent.mkdir(exist_ok=True)
            content = f'Episode {code}'.encode()
            video.write_bytes(content)
            self.content.append(content)
            names.append(f'Original.{code}.1080p.mkv'.encode())
            self.files.append(dict(template, id=i + 1, season=season, title=f'Nordlicht {code}',
                movieFile=dict(id=i + 1, path=str(video), size=len(content)),
                episodes=[dict(id=i + 1, number=number, season=season, title=code)]))
        self.api.library.side_effect = lambda **kwargs: dict(files=deepcopy(self.files), series_count=1,
            episode_count=len(self.files), excluded_no_file=0, no_file_episodes=[])
        self.search.data = season_torrent(self.content, names, name=b'Original.S01.1080p')
        self.search.response['candidates'][0]['title'] = 'Nordlicht S01 1080p'

    def prepare_season_with_special(self):
        self.season_with_special()
        job = self.start_search(list(range(2, 14)), series_scope=dict(series_id=88, season=1))
        candidate = job['movies'][0]['candidates'][0]
        check = candidate['verification']
        self.assertEqual(check['status'], 'matched', check)
        self.assertEqual((check['season_count'], check['video_count']), (1, 13))
        self.assertTrue(check['complete'])
        self.assertEqual([(r['season'], r['episode_numbers']) for r in check['diagnostics']['files']],
                         [(0, [1])] + [(1, [n]) for n in range(1, 13)])
        self.assertEqual(job['movies'][0]['pack_title'], 'Nordlicht · Staffel 1')
        self.search.search_tv.assert_called_once_with({'title': 'Nordlicht'}, [11], 1, None)
        self.qbit.torrent_by_hash.return_value = None
        save = self.torrents / 'TV'
        self.post('/api/qui/search/import', dict(job_id=job['job_id'], candidate_id=candidate['id'],
                  save_path=str(save), category='TV', tags=[]))
        plan = self.client.get('/api/state').json['torrent_import']['plan']
        self.assertIsNotNone(plan, self.worker.state)
        self.assertEqual(len(plan['files']), 13)
        self.assertEqual(plan['movie_id'], 2)
        self.assertIn('Staffelpack mit 13 Videodateien, davon 1 Special', plan['warnings'][0])
        self.assertFalse(save.exists())
        return plan, save

    def test_season_pack_links_special_from_own_folder_in_original_torrent_order(self):
        plan, save = self.prepare_season_with_special()
        self.apply_verified_pack(plan, save)
        special = self.tv / 'Nordlicht' / 'Specials' / 'Nordlicht - S00E01.mkv'
        self.assertTrue(special.samefile(save / 'Original.S01.1080p' / 'Original.S00E01.1080p.mkv'))

    def test_special_reassigned_after_preview_blocks_entire_season_import(self):
        plan, save = self.prepare_season_with_special()
        self.files[0]['episodes'][0]['id'] = 999
        self.post('/api/torrent-import/apply', {'plan_id': plan['id']})
        self.assertEqual(self.worker.state['phase'], 'error', self.worker.state)
        self.qbit.add_torrent_stopped.assert_not_called()
        self.assertFalse(save.exists())

    def test_unlisted_special_on_disk_cannot_authorize_import_of_season_pack(self):
        self.season_with_special()
        self.files.pop(0)  # S00E01 still exists on disk but Sonarr no longer lists it.
        job = self.start_search(list(range(2, 14)), series_scope=dict(series_id=88, season=1), packs_only=True)
        candidate = job['movies'][0]['candidates'][0]
        self.assertEqual(candidate['verification']['status'], 'unverifiable')
        self.assertIn('S00E01', candidate['verification']['reason'])
        self.assertFalse(candidate['import_available'])
        self.qbit.add_torrent_stopped.assert_not_called()

    def test_verified_pack_round_trip_uses_episode_sources_only(self):
        job = self.start_search([2], series_scope=dict(series_id=88, season=2))
        self.assertEqual(job['status'], 'completed')
        self.assertEqual(len(job['movies'][0]['candidates']), 1)
        candidate = job['movies'][0]['candidates'][0]
        self.assertEqual(candidate['verification']['status'], 'matched', candidate)
        self.assertIn('Alle 2 Videodateien', candidate['verification']['reason'])
        self.assertEqual(candidate['verification']['video_count'], 2)
        event = self.client.get('/api/history?kind=qui&library=sonarr').json['items'][0]
        archived = event['details']['qui_search_result']['candidates'][0]
        self.assertEqual(archived['verification']['video_count'], 2)
        rows = archived['verification']['diagnostics']['files']
        self.assertEqual(rows, candidate['verification']['diagnostics']['files'])
        self.assertEqual([(r['season'], r['episode_numbers']) for r in rows], [(2, [3]), (2, [5, 6])])
        self.assertNotIn('Local File', str(rows))
        self.assertEqual(candidate['verification']['verified_bytes'], sum(map(len, self.content)))
        self.assertTrue(candidate['import_available'])
        self.assertFalse(self.qbit.add_torrent_stopped.called)
        self.assertEqual([call.args[-1] for call in self.search.search_tv.call_args_list], [None])
        save = self.torrents / 'TV'
        self.qbit.torrent_by_hash.return_value = None
        self.post('/api/qui/search/import', dict(job_id=job['job_id'], candidate_id=candidate['id'],
                  save_path=str(save), category='TV', tags=[]))
        plan = self.client.get('/api/state').json['torrent_import']['plan']
        self.assertIsNotNone(plan, self.worker.state)
        self.assertEqual(plan['library'], 'sonarr')
        self.assertTrue(any('Staffelpack mit 2 Videodateien' in note for note in plan['warnings']))
        self.assertEqual(len(plan['files']), 2)
        self.assertFalse(save.exists())
        self.apply_verified_pack(plan, save)

    def apply_verified_pack(self, plan, save):
        meta = parse_torrent(self.search.data)
        self.qbit.files.return_value = [dict(name=f['relative_path'], size=f['length'], progress=1, priority=1)
                                        for f in meta['files']]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/announce')]
        phase = {'state': None}
        self.qbit.add_torrent_stopped.side_effect = lambda *a, **k: phase.update(state='stoppedUP')
        self.qbit.recheck.side_effect = lambda *_: phase.update(state='checkingUP')
        self.qbit.start_import.side_effect = lambda *_: phase.update(state='stalledUP')

        def torrent(infohash):
            if phase['state'] is None:
                return None
            value = dict(hash=infohash, state=phase['state'], save_path=str(save), download_path='',
                         auto_tmm=False, category='TV', tags='', progress=1, amount_left=0,
                         total_size=sum(map(len, self.content)))
            if phase['state'] == 'checkingUP':
                phase['state'] = 'stoppedUP'
            return value

        self.qbit.torrent_by_hash.side_effect = torrent
        self.post('/api/torrent-import/apply', {'plan_id': plan['id']})
        self.assertEqual(self.worker.state['phase'], 'complete', self.worker.state)
        self.qbit.start_import.assert_called_once_with(meta['infohash'])
        for source, file in zip(self.files, meta['files']):
            self.assertTrue(Path(source['movieFile']['path']).samefile(save / file['relative_path']))
        for file in self.store.snapshot('sonarr')['movies']:
            self.assertEqual(file['statuses']['tracker.example']['status'], 'linked')
        self.assertEqual(self.store.snapshot(), self.previous)

    def test_manual_series_upload_revalidates_episode_assignment(self):
        self.scan()
        self.qbit.torrent_by_hash.return_value = None
        self.files[0]['episodes'][0]['number'] = 8
        response = self.client.post('/api/torrent-import/plan', headers=self.headers, data=dict(
            library='sonarr', movie_id='1', category='TV', tags='[]', save_path=str(self.torrents),
            torrent=(BytesIO(self.search.data), 'pack.torrent')))
        self.assertEqual(response.status_code, 202)
        self.join()
        self.assertEqual(self.worker.state['phase'], 'error')
        self.assertFalse(self.qbit.add_torrent_stopped.called)

    def test_conflicts_separate_ids_not_shared_hashes(self):
        receipt = new_import_journal(self.cfg, dict(library='sonarr', movie_id=1,
            save_path=str(self.torrents), infohash='a'*40))
        self.assertEqual(plan_conflicts(dict(movie_id=1), [receipt]), [])
        self.assertEqual(plan_conflicts(dict(library='sonarr', movie_id=1), [receipt]), [receipt])
        self.assertEqual(plan_conflicts(dict(movie_id=99, infohash='a'*40), [receipt]), [receipt])
