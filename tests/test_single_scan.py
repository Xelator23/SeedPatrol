"""Normal, per-title hardlink scans through the API and real scan worker."""

from pathlib import Path
import threading
import unittest
from unittest.mock import call, patch

from linkcheck import scanner
from tests import test_instances as instances
from tests.test_sonarr import response


class SingleScanTests(unittest.TestCase):
    save = instances.InstanceApiTests.save
    switch = instances.InstanceApiTests.switch

    def setUp(self):
        instances.InstanceApiTests.setUp(self)
        self.worker = self.app.extensions['linkcheck_manager']
        self.qbit = self.enterContext(patch('linkcheck.scanner.QbitClient')).return_value
        self.qbit.torrents.return_value = []
        self.digest = self.enterContext(patch.object(scanner, '_hash_file', side_effect=AssertionError))
        self.store.register_trackers(['tracker.example'])
        self.old = dict(scanned_at='full', complete=True, deep=True, library_count=2, warnings=[],
                        movies=[dict(id=11, title='Film', sha_scanned_at='old', release_group='Old'),
                                dict(id=12, title='Anderer Film', sha_scanned_at='keep')])
        self.store.set_snapshot(self.old)

    def scan(self, library='radarr', target=11, phase='complete'):
        start = self.client.post('/api/scan/single', json=dict(library=library, id=target), headers=self.headers)
        self.assertEqual(start.status_code, 202, start.json)
        self.worker.thread.join(5)
        self.assertFalse(self.worker.thread.is_alive())
        self.assertEqual(self.worker.status()['phase'], phase, self.worker.status())
        self.digest.assert_not_called()
        return self.store.snapshot(library)

    def torrent(self, file):
        self.qbit.torrents.return_value = [dict(hash='a' * 40, progress=1, state='stalledUP',
                                                save_path=str(file.parent), name='Release')]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/announce')]
        self.qbit.files.return_value = [dict(name=file.name, progress=1, size=file.stat().st_size),
                                        dict(name='unrelated.mkv', progress=1, size=983)]

    def test_only_active_movie_and_matching_torrent_sizes_no_deep_scan(self):
        instance = self.save()['instances']['radarr'][1]['id']
        self.switch('radarr', instance)
        prior = dict(self.old, scanned_at='full-4k')
        self.store.set_snapshot(prior)
        video = self.root / '4k' / 'Film.mkv'
        video.write_bytes(b'local movie')
        torrent = self.root / 'torrents' / 'film.mkv'
        torrent.hardlink_to(video)
        self.torrent(torrent)
        raw = dict(id=11, title='Film 4K', hasFile=True, movieFile=dict(path=str(video)))
        with patch('requests.Session.request', return_value=response(raw)) as api, \
                patch.object(scanner, '_inspect', wraps=scanner._inspect) as inspect:
            snapshot = self.scan()
        api.assert_called_once_with('GET', 'http://films4k/api/v3/movie/11', timeout=30, allow_redirects=False)
        self.assertEqual({Path(item.args[0]) for item in inspect.call_args_list}, {video, torrent})
        self.assertEqual(snapshot['scanned_at'], 'full-4k')
        self.assertEqual(snapshot['movies'][1], prior['movies'][1])
        row = snapshot['movies'][0]
        self.assertEqual(row['title'], 'Film 4K')
        self.assertEqual(row['statuses']['tracker.example']['status'], 'linked')
        self.assertTrue(row['scanned_at'])
        self.assertNotIn('sha_scanned_at', row)
        self.assertNotIn('release_group', row)
        self.assertEqual(self.store.snapshot(instance_id='default'), self.old)
        history = self.client.get('/api/history?kind=scan&library=radarr').json['items'][0]
        self.assertEqual(history['title'], 'Einzelscan')
        self.assertEqual(history['details']['scope'], 'movie')
        self.assertFalse(history['details']['deep'])

    def test_series_replaces_changed_files_across_all_seasons_and_recounts_episodes(self):
        folder = self.root / 'tv' / 'Nordlicht'
        folder.mkdir()
        show = dict(id=88, title='Nordlicht', path=str(folder), tvdbId=123)
        episodes = []
        for episode_id, season, file_id in [(1, 0, 20), (2, 1, 30), (3, 1, 30), (4, 2, 40), (5, 2, None)]:
            item = dict(id=episode_id, seriesId=88, seasonNumber=season, episodeNumber=episode_id,
                        hasFile=file_id is not None)
            if file_id:
                video = folder / f'{file_id}.mkv'
                video.write_bytes(b'episode')
                item.update(episodeFileId=file_id, episodeFile=dict(id=file_id, relativePath=video.name))
            episodes.append(item)
        torrent = self.root / 'torrents' / 'episode.mkv'
        torrent.write_bytes(b'episode')
        self.torrent(torrent)
        other = dict(id=123, series_id=99, episodes=[dict(id=20)], sha_scanned_at='keep')
        missing = dict(series_id=99, season=1, number=2)
        self.store.set_snapshot(dict(scanned_at='full-tv', complete=True, series_count=2,
            movies=[other, dict(id=19, series_id=88, tvdb_id=123, episodes=[dict(id=1)], series_title='Nordlicht')],
            no_file_episodes=[missing, dict(series_id=88, season=1, number=3)],
            episode_count=4, library_count=4, excluded_no_file=2), 'sonarr')
        with patch('linkcheck.sonarr.SonarrClient._request', side_effect=[response(show), response(episodes)]) as api:
            snapshot = self.scan('sonarr', 88)
        self.assertEqual(api.call_args_list, [call('GET', 'api/v3/series/88'),
            call('GET', 'api/v3/episode', params={'seriesId': 88, 'includeEpisodeFile': 'true'})])
        self.qbit.torrents.assert_called_once()
        self.qbit.files.assert_called_once()
        self.assertEqual(snapshot['movies'][0], other)
        rows = snapshot['movies'][1:]
        self.assertEqual([(r['season'], r['id'], len(r['episodes'])) for r in rows],
                         [(0, 20, 1), (1, 30, 2), (2, 40, 1)])
        self.assertTrue(all(r['statuses']['tracker.example']['status'] == 'candidate' for r in rows))
        self.assertTrue(all(r['scanned_at'] and 'sha_scanned_at' not in r for r in rows))
        self.assertEqual(snapshot['scanned_at'], 'full-tv')
        self.assertEqual(snapshot['library_count'], 7)
        self.assertEqual(self.store.sonarr_summary(), dict(series_count=2, episode_count=7, excluded_no_file=2))
        self.assertEqual(snapshot['no_file_episodes'][0], missing)
        self.assertEqual(snapshot['no_file_episodes'][1]['number'], 5)
        self.assertEqual(self.store.snapshot(), self.old)

    def test_invalid_or_missing_selection_cannot_start_library_scan(self):
        for data, code in [({}, 400), (dict(id=11), 400), (dict(library='radarr', id=True), 400),
                           (dict(library='sonarr', id=11, season=1), 400), (dict(library='radarr', id=11, deep=True), 400),
                           (dict(library='radarr', id=40), 404), (dict(library='sonarr', id=11), 404)]:
            result = self.client.post('/api/scan/single', json=data, headers=self.headers)
            self.assertEqual(result.status_code, code)
        self.assertIsNone(self.worker.thread)
        self.qbit.login.assert_not_called()
        self.assertEqual(self.store.snapshot(), self.old)

    def test_changed_series_identity_or_file_id_collision_keeps_entire_snapshot(self):
        prior = dict(scanned_at='full-tv', movies=[
            dict(id=19, series_id=88, tvdb_id=123, episodes=[dict(id=1)], series_title='Nordlicht'),
            dict(id=20, series_id=89, tvdb_id=124, episodes=[dict(id=2)], series_title='Other')])
        self.store.set_snapshot(prior, 'sonarr')
        folder = self.root / 'tv' / 'Nordlicht'
        folder.mkdir()
        (folder / 'local.mkv').write_bytes(b'episode')
        episode = dict(id=1, seriesId=88, seasonNumber=1, episodeNumber=1, hasFile=True,
                       episodeFileId=20, episodeFile=dict(id=20, relativePath='local.mkv'))
        for tvdb in [999, 123]:
            show = dict(id=88, title='Nordlicht', path=str(folder), tvdbId=tvdb)
            with patch('linkcheck.sonarr.SonarrClient._request', side_effect=[response(show), response([episode])]):
                self.assertEqual(self.scan('sonarr', 88, phase='error'), prior)

    def test_wrong_title_missing_file_or_cancel_preserves_result(self):
        for raw in [dict(id=12, title='Other'), dict(id=11, hasFile=False)]:
            with patch('linkcheck.scanner.RadarrClient._request', return_value=response(raw)):
                self.assertEqual(self.scan(phase='error'), self.old)
        entered = threading.Event()

        def wait(*args):
            entered.set()
            self.worker.cancel.wait(3)
            return response(dict(id=11))

        with patch('linkcheck.scanner.RadarrClient._request', side_effect=wait):
            data = dict(library='radarr', id=11)
            self.assertEqual(self.client.post('/api/scan/single', json=data, headers=self.headers).status_code, 202)
            self.assertTrue(entered.wait(2))
            self.assertFalse(self.worker.status()['deep'])
            self.assertNotIn('SHA', self.worker.status()['detail'])
            self.assertEqual(self.client.post('/api/scan/single', json=data, headers=self.headers).status_code, 409)
            self.client.post('/api/scan/cancel', json={}, headers=self.headers)
            self.worker.thread.join(5)
        self.assertEqual(self.worker.status()['phase'], 'cancelled')
        self.assertEqual(self.store.snapshot(), self.old)
        self.qbit.login.assert_not_called()
