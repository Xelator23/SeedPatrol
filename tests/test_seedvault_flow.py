"""Exercise the browser endpoints, real worker and filesystem with local service doubles."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import threading
import unittest
from unittest.mock import patch, Mock

from linkcheck.app import create_app
from linkcheck.clients import _Client, ClientError
from linkcheck.config import Config
from linkcheck.instances import initial
from linkcheck.store import Store


class VaultFlow(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        self.movies, self.series, self.torrents = data / 'movies', data / 'shows', data / 'torrents'
        for root in (self.movies, self.series, self.torrents, self.series / 'anime', data / 'config'):
            root.mkdir()
        self.config = Config(radarr_url='http://movies.example', radarr_api_key='example-key', radarr_public_url='',
                             sonarr_url='http://series.example', sonarr_api_key='example-key',
                             qbit_url='http://client.example', qbit_username='', qbit_password='',
                             data_root=str(data), movie_root=str(self.movies), series_root=str(self.series),
                             config_dir=str(data / 'config'), torrent_root=str(self.torrents), repair_enabled=True)
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.torrent_rows, self.files, self.catalog, self.writes = {}, {}, {}, []
        self.lookups = []
        self.lookup_rows = [dict(id=0, title='Example', year=2020, tmdbId=12, tvdbId=22)]
        self.naming = dict(renameMovies=False, renameEpisodes=False,
                           standardMovieFormat='{Movie CleanTitle} ({Release Year}) - {[Quality Full]}',
                           standardEpisodeFormat='{Series Title} - S{season:00}E{episode:00}',
                           animeEpisodeFormat='{Series Title} - S{season:00}E{episode:00} - {Episode Title}')
        self.rename_queries = []
        self.command_status = 'completed'
        self.active_commands = []
        self.command_checks = 0
        self.scan_contents = []
        self.movie_name = 'Example (2020) - [WEBDL-1080p].mkv'
        self.categories = ['Archive', 'Rare', 'Movies', 'Series']
        self.tag_names = ['Rare Seed', 'Keep', 'Done', 'TV', 'HD']
        self.on_tags = None
        self.category_paths = {}
        self.preferences = dict(torrent_changed_tmm_enabled=False, save_path=str(self.torrents))
        self.on_category = None
        self.moving_reads = 0
        self.settings = dict(enabled=True, categories=['Archive', 'Rare'], presets=[],
                             radarr_category='Movies', sonarr_category='Series')
        self.enterContext(patch.object(_Client, '_request', autospec=True, side_effect=self.api))
        self.enterContext(patch('linkcheck.seedvault_arr.time.sleep', return_value=None))
        self.open()

    def open(self, **changes):
        self.app = create_app(replace(self.config, **changes), store=self.store)
        self.app.testing = True
        self.client = self.app.test_client()
        self.scans = self.app.extensions['linkcheck_manager']

    def add(self, *files, auto=False):
        infohash = f'{len(self.files)+1:040x}'
        self.torrent_rows[infohash] = dict(hash=infohash, category='Archive', state='stalledUP',
                                          name=files[0].split('/')[0], progress=1, auto_tmm=auto,
                                          save_path=str(self.torrents))
        self.files[infohash] = []
        for name in files:
            path = self.torrents / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'local media')
            self.files[infohash].append(dict(name=name, size=path.stat().st_size, progress=1, priority=1))
        return infohash

    def episodes(self):
        show = self.catalog['series']
        folder = Path(show['path']) / 'Season 01'
        for number in (1, 2, 3):
            row = dict(id=100 + number, seriesId=show['id'], episodeNumber=number, seasonNumber=1,
                       title=f'Chapter {number}', hasFile=False)
            candidates = folder.glob(f'*S01E{number:02d}*', case_sensitive=False)
            path = next((p for p in candidates if p.suffix.lower() in {'.mp4', '.mkv'}), None)
            if path:
                row.update(hasFile=True, episodeFileId=number,
                           episodeFile=dict(id=number, path=str(path), size=path.stat().st_size))
            yield row

    def rename(self, service, params):
        self.rename_queries.append((service, params))
        if service == 'Radarr':
            movie = self.catalog['movie']
            file = movie['movieFile']
            old = Path(file['path']).relative_to(movie['path']).as_posix()
            return [] if old == self.movie_name else [dict(movieId=movie['id'], movieFileId=file['id'],
                                                            existingPath=old, newPath=self.movie_name)]
        show = self.catalog['series']
        rows = []
        for episode in self.episodes():
            if not episode['hasFile']:
                continue
            number = episode['episodeNumber']
            old = Path(episode['episodeFile']['path']).relative_to(show['path']).as_posix()
            new = f'Season 01/Example - S01E{number:02d} - Chapter {number}{Path(old).suffix}'
            if old != new:
                rows.append(dict(seriesId=show['id'], episodeFileId=episode['episodeFileId'],
                                 seasonNumber=1, episodeNumbers=[number], existingPath=old, newPath=new))
        return rows

    def api(self, client, method, path, *, params=None, data=None, json=None, **kwargs):
        def reply(value):
            return Mock(json=Mock(return_value=deepcopy(value)))
        if method == 'POST':
            self.writes.append((path, data or json))
        if path == 'api/v2/torrents/categories':
            return reply({name: dict(savePath=self.category_paths.get(name, '')) for name in self.categories})
        if path == 'api/v2/torrents/tags':
            return reply(self.tag_names)
        if path in ('api/v2/torrents/addTags', 'api/v2/torrents/removeTags'):
            row = self.torrent_rows[data['hashes']]
            names = {name.strip() for name in row['tags'].split(',') if name.strip()}
            delta = set(data['tags'].split(','))
            self.assertNotIn('', delta)
            row['tags'] = ', '.join(sorted(names | delta if path.endswith('addTags') else names - delta))
            if self.on_tags:
                self.on_tags(path, row)
            return Mock(status_code=200, text='')
        if path == 'api/v2/app/preferences':
            return reply(self.preferences)
        if path == 'api/v2/torrents/info':
            if params and self.moving_reads:
                self.moving_reads -= 1
                return reply([dict(self.torrent_rows[params['hashes']], state='moving')])
            return reply([self.torrent_rows[params['hashes']]] if params else list(self.torrent_rows.values()))
        if path == 'api/v2/torrents/files':
            return reply(self.files[params['hash']])
        if path == 'api/v2/torrents/setCategory':
            self.torrent_rows[data['hashes']]['category'] = data['category']
            if self.on_category:
                self.on_category(data['hashes'])
            return reply({})
        if path == 'api/v3/rootfolder':
            root = self.movies if client.service == 'Radarr' else self.series / 'anime'
            return reply([dict(path=str(root)), dict(path=str(self.torrents))])
        if path == 'api/v3/qualityprofile':
            return reply([dict(id=4, name='HD'), dict(id=5, name='Anime')])
        if path == 'api/v3/config/naming' and method == 'GET':
            return reply(self.naming)
        if path == 'api/v3/rename' and method == 'GET':
            return reply(self.rename(client.service, params))
        if path == 'api/v3/episode':
            return reply(list(self.episodes()))
        if path == 'api/v3/command' and method == 'GET':
            return reply(self.active_commands.pop(0) if self.active_commands else [])
        if path == 'api/v3/moviefile' and method == 'GET':
            row = self.catalog['movie']
            self.assertEqual(params, dict(movieId=row['id']))
            return reply(self.movie_files(row))
        if path == 'api/v3/command':
            if 'movieId' in json:
                row = self.catalog['movie']
                p = next(p for p in Path(row['path']).iterdir() if p.suffix.lower() in {'.mp4', '.mkv'})
                self.scan_contents.append({entry.name for entry in p.parent.iterdir()})
                row.update(hasFile=True, movieFile=dict(id=6, path=str(p), size=p.stat().st_size))
            return reply(dict(id=70, status=self.command_status))
        if path == 'api/v3/command/70' and method == 'GET':
            self.command_checks += 1
            return reply(dict(id=70, status='completed'))
        match = re.fullmatch('api/v3/(movie|series)(/lookup|/[0-9]+)?', path)
        if match:
            name, suffix = match.groups()
            if suffix == '/lookup':
                self.lookups.append((method, name, params))
                return reply(self.lookup_rows)
            if suffix:
                return reply(self.catalog[name])
            if method == 'GET':
                return reply([self.catalog[name]] if name in self.catalog else [])
            self.catalog[name] = dict(json, id=1, hasFile=False)
            return reply(self.catalog[name])
        raise AssertionError(path)

    def movie_files(self, movie):
        return [dict(movie['movieFile'], movieId=movie['id'])] if movie.get('movieFile') else []

    def get(self, action):
        return self.client.get('/api/seedvault/' + action).get_json()

    def post(self, action, data=None, expected=202):
        response = self.client.post('/api/seedvault/' + action, json=data or {}, headers={'X-LinkCheck-Request': '1'})
        self.assertEqual(response.status_code, expected, response.get_json())
        return response.get_json()

    def wait(self):
        self.scans.thread.join(timeout=8)
        status = self.get('status')
        self.assertFalse(status['running'])
        self.assertFalse(status['error'], status)
        return status

    def scan(self):
        self.post('settings', self.settings, 200)
        self.post('scan')
        self.wait()
        return self.get('results')['items']

    def preview(self, items):
        self.post('preview', dict(items=items))
        plan = self.wait()['plan']
        self.assertTrue(plan)
        return plan

    def covers(self):
        stamp = self.get('results')['scanned_at']
        self.post('metadata', dict(scanned_at=stamp), 200)
        worker = self.app.extensions['linkcheck_seedvault'].covers.thread
        if worker:
            worker.join(timeout=3)
        result = self.get('metadata')
        self.assertFalse(result['running'])
        return result

    def test_sidebar_uses_cached_all_source_count_across_restart_and_settings_changes(self):
        def count(library='radarr'):
            return self.client.get('/api/state?library=' + library).get_json()['seedvault_open_count']

        self.assertIsNone(count())
        self.add('Example.2020.720p.mkv')
        self.add('Example.2020.1080p.mkv')
        show = self.add('Example.S01/Example.S01E01.mkv', 'Example.S01/Example.S01E02.mkv')
        self.torrent_rows[show]['category'] = 'Rare'
        self.add('Archive.2020.iso')
        self.scan()
        self.assertEqual(count(), 2)
        self.assertEqual(len(self.get('results?category=Rare')['items']), 2)
        self.open()
        vault = self.app.extensions['linkcheck_seedvault']
        with patch.object(vault, '_get', side_effect=AssertionError('unexpected inventory read')):
            self.assertEqual(count('sonarr'), 2)
            self.assertEqual(count(), 2)
        self.post('settings', dict(self.settings, categories=['Archive']), 200)
        self.assertIsNone(count())
        self.post('scan')
        self.wait()
        self.assertEqual(count(), 1)
        self.post('settings', dict(self.settings, enabled=False, categories=['Archive']), 200)
        self.assertIsNone(count())

    def test_discs_only_read_artwork_once_per_title_and_keep_category_scope(self):
        iso = self.add('ex-01.iso')
        self.torrent_rows[iso]['name'] = 'Example.2020.DVD9'
        self.add('Example.2020.UHD/BDMV/index.bdmv', 'Example.2020.UHD/BDMV/STREAM/001.m2ts')
        dvd = self.add('Example.S02/Disc.1/VIDEO_TS/VIDEO_TS.IFO')
        self.torrent_rows[dvd]['category'] = 'Rare'
        self.lookup_rows[0].update(posterPath='/demo.jpg')
        self.open(repair_enabled=False)
        self.assertEqual(self.scan(), [])
        report = self.get('results?covers=1')
        self.assertFalse(report['covers_complete'])
        self.assertFalse(self.lookups)
        self.assertEqual(len(report['discs']), 3)
        self.assertEqual(report['stats']['movies']['total'], 0)
        self.assertEqual(report['stats']['series']['total'], 0)
        for disc in report['discs']:
            self.assertEqual(disc['title'], 'Example')
            self.assertTrue({'key', 'id', 'ready', 'external_id', 'arr_id'}.isdisjoint(disc))
        titles = self.covers()['titles']
        self.assertEqual(self.lookups, [('GET', 'movie', {'term': 'Example'}), ('GET', 'series', {'term': 'Example'})])
        self.assertEqual(len(titles), 2)
        for value in titles.values():
            self.assertEqual(value['status'], 'artwork')
            self.assertRegex(value['poster'], r'^[0-9a-f]{64}$')
            self.assertNotIn('external_id', value)
        self.post('scan')
        self.wait()
        self.open(repair_enabled=False)
        cached = self.get('results?covers=1&category=Rare')
        self.assertTrue(cached['covers_complete'])
        series, = cached['discs']
        self.assertEqual((series['season'], series['disc_number']), (2, 1))
        self.assertEqual(cached['cover_titles'], {series['cover_key']: titles[series['cover_key']]})
        self.assertEqual(self.covers()['titles'], titles)
        self.assertEqual(len(self.lookups), 2)
        self.assertFalse(self.writes)

    def test_legacy_disc_uses_stored_client_label_without_querying_host_directories(self):
        film = self.add('private-folder/BDMV/index.bdmv')
        self.torrent_rows[film]['name'] = 'Example.2020.BLURAY'
        self.add('Collection/Disc1.iso', 'Collection/Disc2.iso')
        self.scan()
        vault = self.app.extensions['linkcheck_seedvault']
        snapshot = vault._get('snapshot')
        snapshot['discs'] = [{k: d[k] for k in ('category', 'path', 'kind')} for d in snapshot['discs']]
        vault._save('snapshot', snapshot)
        self.lookup_rows[0].update(posterPath='/demo.jpg')
        self.assertEqual(self.get('results?covers=1')['cover_titles'], {})
        self.assertFalse(self.lookups)
        self.assertEqual(self.covers()['total'], 1)
        self.assertEqual(self.lookups, [('GET', 'movie', {'term': 'Example'})])
        report = self.get('results?covers=1')
        named, = [d for d in report['discs'] if d.get('cover_key')]
        self.assertEqual((named['title'], named['year']), ('Example', 2020))
        self.assertIn(named['cover_key'], report['cover_titles'])
        self.assertEqual(vault._get('snapshot'), snapshot)

    def test_disc_without_clear_match_cannot_be_chosen_for_transfer(self):
        self.add('Example.2020.iso')
        self.lookup_rows.append(dict(title='Example', year=2020, tmdbId=33, posterPath='/other.jpg'))
        self.assertEqual(self.scan(), [])
        data = self.covers()
        key, = data['titles']
        self.assertEqual(data['titles'][key], dict(status='missing'))
        self.post('match', dict(scanned_at=data['scanned_at'], key=key, external_id=33), 400)
        self.assertFalse(self.writes)

    def test_cover_lookup_reads_once_per_title_and_works_on_old_snapshots(self):
        self.add('Example.2020.DV.HDR10.1080p.mkv')
        self.add('Example.S01/Example.S01E01.DV.1080p.mkv', 'Example.S01/Example.S01E02.1080p.mkv')
        self.add('Example.S02E01.mkv')
        self.lookup_rows[0].update(remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')
        self.open(repair_enabled=False)
        movie, episode, _, _ = self.scan()
        self.assertEqual(movie['dynamic_range'], 'Dolby Vision / HDR10')
        self.assertEqual(episode['dynamic_range'], 'Dolby Vision')
        data = self.covers()
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['current'], 2)
        self.assertEqual(data['titles'][episode['key']]['external_id'], 22)
        self.assertEqual(data['titles'][movie['key']]['external_id'], 12)
        self.assertNotIn('https://', str(data))
        self.assertEqual(self.lookups, [('GET', 'movie', {'term': 'Example'}), ('GET', 'series', {'term': 'Example'})])
        token = data['titles'][movie['key']]['poster']
        route = '/api/seedvault/posters/' + token
        with patch('linkcheck.seedvault_manager.load_poster', return_value=(b'poster', 'image/jpeg')) as load:
            self.assertEqual(self.client.get(route).data, b'poster')
            self.assertEqual(load.call_args.args[1:], ('radarr', None, 'https://image.tmdb.org/t/p/w500/demo.jpg'))
            self.assertEqual(self.client.get('/api/seedvault/posters/12').status_code, 404)
            load.assert_called_once()
            self.open(repair_enabled=False)
            self.assertEqual(self.covers(), data)
            self.assertEqual(len(self.lookups), 2)
            self.post('settings', dict(self.settings, enabled=False), 200)
            self.assertEqual(self.client.get(route).status_code, 404)
            self.post('metadata', dict(scanned_at=data['scanned_at']), 400)
        self.assertFalse(self.writes)
        self.assertFalse(self.catalog)

    def test_unchanged_scan_reuses_poster_and_changed_swarm_does_not_invalidate_it(self):
        torrent = self.add('Example.2020.mkv')
        self.lookup_rows[0].update(remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')
        item, = self.scan()
        data = self.covers()
        route = '/api/seedvault/posters/' + data['titles'][item['key']]['poster']
        with patch('linkcheck.seedvault_artwork._download', return_value=(b'\xff\xd8\xffposter', 'image/jpeg')) as load:
            response = self.client.get(route)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.cache_control.private)
            self.assertEqual(response.cache_control.max_age, 3600)
            self.assertIn('Authorization', response.vary)
            conditional = {'If-None-Match': response.headers['ETag']}
            self.torrent_rows[torrent]['num_complete'] = 7
            self.post('scan')
            self.wait()
            report = self.get('results?covers=1')
            self.assertNotEqual(report['scanned_at'], data['scanned_at'])
            self.assertEqual(report['items'][0]['seeders'], 7)
            self.assertTrue(report['covers_complete'])
            self.assertEqual(report['cover_titles'], data['titles'])
            self.post('metadata', dict(scanned_at=data['scanned_at']), 400)
            self.assertEqual(self.get('metadata')['titles'], data['titles'])
            cached = self.client.get(route, headers=conditional)
            self.assertEqual((cached.status_code, cached.data), (304, b''))
            self.assertEqual(cached.headers['Cache-Control'], response.headers['Cache-Control'])
            self.assertEqual(cached.headers['ETag'], response.headers['ETag'])
            self.open()
            self.assertEqual(self.get('results?covers=1')['cover_titles'], data['titles'])
            self.assertEqual(self.client.get(route).data, response.data)
            self.assertEqual(len(self.lookups), 1)
            load.assert_called_once()
            for path in ('results', 'metadata', 'status', 'settings'):
                self.assertEqual(self.client.get('/api/seedvault/' + path).headers['Cache-Control'], 'no-store')
            self.post('settings', dict(self.settings, enabled=False), 200)
            missing = self.client.get(route, headers=conditional)
            self.assertEqual((missing.status_code, missing.headers['Cache-Control']), (404, 'no-store'))
            load.assert_called_once()

    def test_cover_results_return_cached_tiles_then_only_look_up_new_titles_on_post(self):
        self.add('Example.2020.mkv')
        self.lookup_rows[0].update(remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')
        item, = self.scan()
        cold = self.get('results?covers=1')
        self.assertEqual((cold['covers_complete'], cold['cover_titles']), (False, {}))
        self.assertFalse(self.lookups)
        first = self.covers()['titles']
        self.assertTrue(first[item['key']]['poster'])
        torrent = self.add('Other.2019.mkv')
        self.torrent_rows[torrent]['category'] = 'Rare'
        self.lookup_rows.append(dict(title='Other', year=2019, tmdbId=88, posterPath='/new.jpg'))
        self.post('scan')
        self.wait()
        warm = self.get('results?covers=1')
        self.assertFalse(warm['covers_complete'])
        self.assertEqual(warm['cover_titles'], first)
        self.assertEqual(len(self.lookups), 1)
        self.assertNotIn('https://', str(warm['cover_titles']))
        self.assertEqual(len(self.covers()['titles']), 2)
        self.assertEqual([query['term'] for _, _, query in self.lookups], ['Example', 'Other'])
        filtered = self.get('results?covers=1&category=Archive')
        self.assertTrue(filtered['covers_complete'])
        self.assertEqual(filtered['cover_titles'], first)
        self.assertFalse(self.writes)

    def test_local_poster_revision_is_private_and_replaces_disk_and_browser_keys(self):
        self.add('Example.2020.mkv')
        poster = dict(coverType='poster', url='/MediaCover/45/poster.jpg?lastWrite=1')
        backdrop = dict(coverType='fanart', url='/MediaCover/45/fanart.jpg')
        self.catalog['movie'] = dict(id=45, tmdbId=23, title='Example', year=2020, hasFile=False,
                                     images=[poster, backdrop])

        def rescan():
            self.post('scan')
            self.wait()
            item, = self.get('results')['items']
            self.assertNotIn('poster_revision', item)
            data = self.covers()
            self.assertNotIn('lastWrite', str(data))
            return '/api/seedvault/posters/' + data['titles'][item['key']]['poster']

        self.post('settings', self.settings, 200)
        with patch('linkcheck.clients.RadarrClient.poster', side_effect=[
                (b'\xff\xd8\xfffirst', 'image/jpeg'), (b'\xff\xd8\xffsecond', 'image/jpeg')]) as load:
            route = rescan()
            first = self.client.get(route)
            self.assertEqual(first.data, b'\xff\xd8\xfffirst')
            backdrop['url'] += '?lastWrite=2'
            self.assertEqual(route, rescan())
            self.assertEqual(self.client.get(route).data, first.data)
            load.assert_called_once_with(45)
            poster['url'] = '/MediaCover/45/poster.jpg?lastWrite=2'
            updated = rescan()
            self.assertNotEqual(route, updated)
            self.assertEqual(self.client.get(route).status_code, 404)
            second = self.client.get(updated, headers={'If-None-Match': first.headers['ETag']})
            self.assertEqual(second.data, b'\xff\xd8\xffsecond')
            self.assertNotEqual(first.headers['ETag'], second.headers['ETag'])
            self.assertEqual(load.call_count, 2)
            self.catalog['movie']['tmdbId'] = 72
            self.assertNotEqual(rescan(), updated)

    def test_existing_entry_without_file_gets_local_poster_without_an_arr_scan(self):
        self.catalog['movie'] = dict(id=45, tmdbId=23, title='Example', year=2020, hasFile=False)
        self.add('Example.2020.mkv')
        item, = self.scan()
        match = self.covers()['titles'][item['key']]
        self.assertEqual((match['status'], item['status']), ('listed', 'missing'))
        self.assertFalse(self.lookups)
        route = '/api/seedvault/posters/' + match['poster']
        with patch('linkcheck.seedvault_manager.load_poster', side_effect=ClientError('Unavailable')) as load:
            response = self.client.get(route)
            self.assertEqual((response.status_code, response.headers['Cache-Control']), (404, 'no-store'))
            self.assertEqual(load.call_args.args[1:], ('radarr', 45, ''))
        self.assertFalse(self.writes)

    def test_manual_match_only_uses_known_candidates_and_validates_again_for_transfer(self):
        self.add('Example.2020.mkv')
        item, = self.scan()
        self.lookup_rows.append(dict(id=0, title='Official', originalTitle='Example', year=2020, tmdbId=34,
                                     remotePoster='https://image.tmdb.org/t/p/original/movie.jpg'))
        data = self.covers()
        self.assertEqual(data['titles'][item['key']]['status'], 'ambiguous')
        self.assertNotIn('https://', str(data))
        match = dict(scanned_at=data['scanned_at'], key=item['key'], external_id=34)
        self.post('match', dict(match, external_id=82), 400)
        self.post('match', dict(match, scanned_at='stale'), 400)
        self.post('match', dict(match, url='invalid'), 400)
        self.post('match', match, 200)
        self.open()
        chosen = self.covers()['titles'][item['key']]
        self.assertEqual((chosen['title'], chosen['status']), ('Official', 'manual'))
        self.assertTrue(chosen['poster'])
        self.assertEqual(self.get('results')['items'][0]['status'], 'unlisted')
        selection = [dict(id=item['id'], profile_id=4, root=str(self.movies))]
        self.assertEqual(self.preview(selection)['entries'][0]['external_id'], 34)
        self.lookup_rows.pop()
        self.assertTrue(self.preview(selection)['entries'][0]['error'])
        self.assertFalse(self.writes)
        cleared = self.post('match', dict(match, external_id=None), 200)
        self.assertEqual(cleared['titles'][item['key']]['status'], 'ambiguous')
        self.assertIsNone(self.get('status')['plan'])
        self.assertEqual(self.client.get('/api/seedvault/posters/' + chosen['poster']).status_code, 404)

    def test_rescan_keeps_running_lookups_and_saves_progress_before_a_changed_scan(self):
        self.add('Example.2020.mkv')
        self.add('Second.2021.mkv')
        first, second = self.scan()
        vault = self.app.extensions['linkcheck_seedvault']
        started, finish = threading.Event(), threading.Event()

        def delayed(_, item):
            if item['title'] == 'Second':
                started.set()
                finish.wait(5)
                return dict(status='missing', candidates=[])
            return dict(status='matched', candidates=[dict(title='Example', external_id=12, year=2020,
                                                            url='https://image.tmdb.org/t/p/w500/demo.jpg')])

        with patch('linkcheck.seedvault_metadata.lookup', side_effect=delayed) as lookup:
            stamp = self.get('results')['scanned_at']
            self.post('metadata', dict(scanned_at=stamp), 200)
            self.assertTrue(started.wait(2))
            original = vault.covers
            try:
                token = self.get('metadata')['titles'][first['key']]['poster']
                self.post('scan')
                self.wait()
                self.assertIs(vault.covers, original)
                self.assertNotEqual(self.get('metadata')['scanned_at'], stamp)
                self.assertTrue(self.get('metadata')['running'])
                self.add('Third.2022.mkv')
                self.post('scan')
                self.wait()
                self.assertIsNone(vault.covers)
                self.assertIn(first['key'], vault._get('metadata'))
            finally:
                finish.set()
                original.thread.join(3)
            self.assertEqual(lookup.call_count, 2)
        self.assertNotIn(second['key'], vault._get('metadata'))
        self.assertEqual(self.covers()['titles'][first['key']]['poster'], token)
        self.assertNotIn('Example', [params['term'] for _, _, params in self.lookups])

    def test_metadata_lookup_is_independent_and_discards_late_replies(self):
        self.add('Example.2020.mkv')
        self.scan()
        stamp = self.get('results')['scanned_at']
        started, finish = threading.Event(), threading.Event()

        def delayed(*_):
            started.set()
            finish.wait(3)
            return dict(status='missing', candidates=[])

        with patch('linkcheck.seedvault_metadata.lookup', side_effect=delayed) as lookup:
            self.assertTrue(self.post('metadata', dict(scanned_at=stamp), 200)['running'])
            self.assertTrue(started.wait(2))
            covers = self.app.extensions['linkcheck_seedvault'].covers
            try:
                self.assertFalse(self.get('status')['running'])
                self.assertTrue(self.post('metadata', dict(scanned_at=stamp), 200)['running'])
                self.post('settings', dict(self.settings, categories=['Rare']), 200)
            finally:
                finish.set()
                covers.thread.join(3)
            lookup.assert_called_once()
        self.assertFalse(covers.titles)
        self.assertFalse(self.app.extensions['linkcheck_seedvault']._get('metadata'))
        self.assertFalse(self.writes)

    def test_failure_does_not_hide_other_covers_or_send_exception_text(self):
        self.add('Example.2020.mkv')
        self.add('Example.S01E02.mkv')
        movie, series = self.scan()
        with patch('linkcheck.clients.RadarrClient._list', side_effect=ClientError('private diagnostic')):
            data = self.covers()
        self.assertEqual(data['titles'][movie['key']]['status'], 'error')
        self.assertEqual(data['titles'][series['key']]['status'], 'matched')
        self.assertNotIn('private diagnostic', str(data))
        self.assertFalse(self.writes)

    def confirm(self, plan):
        self.post('apply', dict(token=plan['token']))
        status = self.wait()
        self.post('apply', dict(token=plan['token']), 400)
        return status

    def tagged_preview(self, **overrides):
        infohash = self.add('Example.2020.mkv')
        self.torrent_rows[infohash].update(tags='Rare Seed, Keep')
        self.settings.update(source_mode='tags', categories=[], tags=['Rare Seed'],
                             radarr_add_tags=['Done'], radarr_remove_tags=['Rare Seed'])
        self.settings.update(overrides)
        row, = self.scan()
        return infohash, self.preview([dict(id=row['id'], profile_id=4, root=str(self.movies))])

    def test_tag_filters_and_scoped_snapshot(self):
        self.assertEqual(self.get('options')['tags'], sorted(self.tag_names))
        first = self.add('Example.2020.mkv')
        self.torrent_rows[first].update(tags='Rare Seed, HD', category='')
        self.add('No.Tags.2019.mkv')
        self.settings.update(source_mode='any', tags=['Rare Seed'])
        self.assertEqual(len(self.scan()), 2)
        result = self.get('results?category=&tag=Rare%20Seed')
        self.assertEqual(result['available_categories'], ['', 'Archive', 'Rare'])
        self.assertEqual(result['available_tags'], ['', 'HD', 'Rare Seed'])
        self.assertEqual([r['hash'] for r in result['items']], [first])
        self.assertEqual(self.get('results?tag=')['torrents'][0]['category'], 'Archive')
        self.assertIn('error', self.get('results?tag=Seed'))
        self.post('settings', dict(self.settings, source_mode='both'), 200)
        self.assertIsNone(self.get('results')['scanned_at'])
        self.assertFalse(self.writes)

    def test_tag_settings_are_validated(self):
        for invalid in [dict(source_mode='all'), dict(tags=['Rare Seed']), dict(source_mode='tags'),
                        dict(source_mode='both', tags=['a,b']), dict(source_mode='any', tags=['a', 'a']),
                        dict(radarr_add_tags=['']), dict(sonarr_remove_tags='HD'),
                        dict(radarr_add_tags=['HD'], radarr_remove_tags=['HD']),
                        dict(radarr_keep_category=True), dict(sonarr_keep_category=1, sonarr_category=''),
                        dict(radarr_category='', radarr_add_tags=['Done'])]:
            with self.subTest(invalid=invalid):
                self.post('settings', dict(self.settings, **invalid), 400)
        for mode in ('any', 'both'):
            self.post('settings', dict(self.settings, source_mode=mode, tags=[]), 200)
            self.post('scan', expected=400)
        self.assertFalse(self.writes)

    def test_tag_only_keep_category_and_remove_only_selected_tags_after_confirm(self):
        infohash, plan = self.tagged_preview(radarr_category='', radarr_keep_category=True,
                                            radarr_add_tags=['Done', 'Keep'], radarr_remove_tags=['Rare Seed', 'HD'])
        entry, = plan['entries']
        self.assertTrue(entry['keep_category'])
        self.assertEqual(entry['add_tags'], ['Done'])
        self.assertEqual(entry['remove_tags'], ['Rare Seed'])
        self.assertFalse(self.writes)
        result = self.confirm(plan)
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertEqual(self.torrent_rows[infohash]['tags'], 'Done, Keep')
        self.assertEqual([p for p, _ in self.writes if p.startswith('api/v2/')],
                         ['api/v2/torrents/addTags', 'api/v2/torrents/removeTags'])
        self.assertEqual(self.get('results')['torrents'], [])

    def test_tag_selected_torrent_keeps_tags_without_actions_and_skips_destination(self):
        infohash, plan = self.tagged_preview(radarr_add_tags=[], radarr_remove_tags=[])
        result = self.confirm(plan)
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')
        self.assertEqual(self.torrent_rows[infohash]['tags'], 'Rare Seed, Keep')
        self.assertEqual(self.get('results')['torrents'], [])
        self.assertFalse(any(p.endswith('Tags') for p, _ in self.writes))

    def test_tag_change_or_missing_target_tag_before_apply_blocks_all_writes(self):
        infohash, plan = self.tagged_preview()
        self.tag_names.remove('Done')
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.tag_names.append('Done')
        item, = self.get('results')['items']
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        self.torrent_rows[infohash]['tags'] = 'Keep'
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)

    def test_tag_retry_after_lost_reply_adds_once_and_preserves_unrelated_changes(self):
        infohash, plan = self.tagged_preview()

        def lost_reply(path, row):
            self.assertEqual(row['category'], 'Movies')
            self.assertTrue(path.endswith('addTags'))
            raise ClientError('Verbindung unterbrochen.')

        self.on_tags = lost_reply
        result = self.confirm(plan)
        pending, = result['pending']
        self.assertTrue(pending['tags_pending'])
        self.assertEqual(self.torrent_rows[infohash]['tags'], 'Done, Keep, Rare Seed')
        self.torrent_rows[infohash]['tags'] += ', HD'
        self.on_tags = None
        self.writes.clear()
        self.open()
        self.post('retry', dict(retry_id=pending['retry_id']))
        result = self.wait()
        self.assertEqual(result['pending'], [], result)
        self.assertEqual(self.writes, [('api/v2/torrents/removeTags', {'hashes': infohash, 'tags': 'Rare Seed'})])
        self.assertEqual(self.torrent_rows[infohash]['tags'], 'Done, HD, Keep')

    def test_unconfirmed_new_tag_prevents_removal_of_the_source_tag(self):
        infohash, plan = self.tagged_preview(radarr_category='', radarr_keep_category=True)

        def delayed_add(path, row):
            self.assertTrue(path.endswith('addTags'))
            row['tags'] = 'Rare Seed, Keep'

        self.on_tags = delayed_add
        pending, = self.confirm(plan)['pending']
        self.assertTrue(pending['tags_pending'])
        self.assertEqual(self.torrent_rows[infohash]['tags'], 'Rare Seed, Keep')
        self.assertEqual([p for p, _ in self.writes if p.endswith('Tags')], ['api/v2/torrents/addTags'])

    def test_lost_reply_to_remove_is_confirmed_without_a_second_write(self):
        infohash, plan = self.tagged_preview(radarr_category='', radarr_keep_category=True)

        def lost_reply(path, row):
            if path.endswith('removeTags'):
                raise ClientError('Verbindung unterbrochen.')

        self.on_tags = lost_reply
        pending, = self.confirm(plan)['pending']
        self.assertTrue(pending['tags_pending'])
        self.assertEqual(self.torrent_rows[infohash]['tags'], 'Done, Keep')
        self.writes.clear()
        self.open()
        self.post('retry', dict(retry_id=pending['retry_id']))
        result = self.wait()
        self.assertEqual(result['pending'], [], result)
        self.assertFalse(self.writes)

    def test_tag_retry_never_moves_torrent_back_after_external_category_change(self):
        infohash, plan = self.tagged_preview()
        self.on_tags = Mock(side_effect=ClientError('Antwort fehlt.'))
        pending, = self.confirm(plan)['pending']
        self.torrent_rows[infohash].update(tags='Rare Seed, Keep', category='Archive')
        self.writes.clear()
        self.post('retry', dict(retry_id=pending['retry_id']))
        self.assertTrue(self.wait()['pending'])
        self.assertFalse(self.writes)

    def test_keep_category_does_not_retag_if_source_tag_disappears_during_scan(self):
        from linkcheck import seedvault_arr
        infohash, plan = self.tagged_preview(radarr_category='', radarr_keep_category=True)
        rescan = seedvault_arr.rescan

        def changed(client, title):
            rescan(client, title)
            self.torrent_rows[infohash]['tags'] = 'Keep'

        with patch.object(seedvault_arr, 'rescan', changed):
            pending, = self.confirm(plan)['pending']
        self.assertTrue(pending['keep_category'])
        self.assertIn('Tags', pending['message'])
        self.assertFalse(any(p.endswith('Tags') for p, _ in self.writes))

    def test_tags_follow_confirmed_move_and_naming_after_automatic_management(self):
        self.preferences['torrent_changed_tmm_enabled'] = True
        self.naming['renameMovies'] = True
        self.on_category = self.move_torrent
        infohash = self.add('Example.2020.mkv', 'Example.2020.nfo', auto=True)
        self.torrent_rows[infohash].update(tags='Rare Seed, Keep', category='')
        self.settings.update(source_mode='tags', categories=[], tags=['Rare Seed'],
                             radarr_add_tags=['Done'], radarr_remove_tags=['Rare Seed'])
        row, = self.scan()
        plan = self.preview([dict(id=row['id'], profile_id=4, root=str(self.movies))])
        result = self.confirm(plan)
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertEqual(self.torrent_rows[infohash]['tags'], 'Done, Keep')
        self.assertEqual(self.torrent_rows[infohash]['save_path'], str(self.torrents / 'Movies'))
        self.assertEqual([p.rsplit('/', 1)[-1] for p, _ in self.writes if p.startswith('api/v2/')],
                         ['setCategory', 'addTags', 'removeTags'])

    def test_incomplete_pack_never_retags_before_sonarr_confirms_the_whole_pack(self):
        infohash = self.add('Example.2020.S01E01.mkv', 'Example.2020.S01E02.mkv')
        self.torrent_rows[infohash]['tags'] = 'Rare Seed, Keep'
        self.settings.update(sonarr_add_tags=['TV'], sonarr_remove_tags=['Rare Seed'])
        a, b = self.scan()
        plan = self.preview([dict(id=a['id'], profile_id=5, root=str(self.series / 'anime'), series_type='anime')])
        self.assertEqual(plan['entries'][0]['add_tags'], [])
        self.assertEqual(plan['entries'][0]['remove_tags'], [])
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'completed')
        self.assertFalse(any(p.endswith('Tags') for p, _ in self.writes))
        plan = self.preview([dict(id=b['id'])])
        result = self.confirm(plan)
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertEqual(self.torrent_rows[infohash]['tags'], 'Keep, TV')
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Series')

    def test_scoped_settings_readonly_scan_and_guardrails(self):
        self.assertFalse(self.get('settings')['enabled'])
        self.post('scan', expected=400)
        self.post('settings', dict(self.settings, sonarr_category='Archive'), 400)
        self.assertEqual(self.get('options')['sonarr']['roots'], [str(self.series / 'anime')])
        self.add('Example.2020.mkv')
        self.open(repair_enabled=False)
        row, = self.scan()
        self.assertEqual(row['status'], 'unlisted')
        self.assertNotIn('source_signature', row)
        self.assertEqual(self.get('results?category=Rare')['stats']['movies']['total'], 0)
        self.assertEqual(self.get('results?category=Rare')['torrents'], [])
        self.post('preview', dict(items=[dict(id=row['id'])]), 400)
        self.assertFalse(self.writes)
        self.open(torrent_backend='qui', qui_instance_id=3, qui_url='http://qui.example')
        self.assertFalse(self.get('settings')['enabled'])
        self.open()
        self.assertEqual(self.settings, self.get('settings'))
        report = self.get('results')
        self.assertEqual(len(report['items']), 1)
        self.assertEqual(report['stats']['torrents']['total'], 1)
        self.assertEqual(report['torrents'][0]['hash'], row['hash'])

    def test_alternate_instance_import_preserves_other_version_in_default_radarr(self):
        extra = self.movies.parent / '4k'
        extra.mkdir()
        registry = initial(self.config)
        endpoint = 'http://4k.example'
        registry['instances']['radarr'].append(dict(registry['instances']['radarr'][0], id='4k', name='4K',
                                                   radarr_url=endpoint, radarr_api_key='4k-key', movie_root=str(extra)))
        self.store.set_settings({}, instance_registry=registry)
        self.open()
        self.client.environ_base['HTTP_X_SEEDPATROL_REVISION'] = registry['revision']
        original = self.movies / 'Example.1080p.mkv'
        original.write_bytes(b'old')
        infohash = self.add('Example.2020.2160p.mkv')

        def route(client, method, path, **kwargs):
            if client.service == 'Radarr':
                if client.base_url == self.config.radarr_url:
                    self.assertEqual((method, path), ('GET', 'api/v3/movie'))
                    return Mock(json=Mock(return_value=[dict(id=1, title='Example', tmdbId=12, year=2020,
                                hasFile=True, movieFile=dict(id=6, path=str(original), size=3))]))
                self.assertEqual(client.base_url, endpoint)
                if path == 'api/v3/rootfolder':
                    return Mock(json=Mock(return_value=[dict(path=str(extra))]))
            return self.api(client, method, path, **kwargs)

        with patch.object(_Client, '_request', new=route):
            row, = self.scan()
            self.assertEqual(row['status'], 'other')
            self.post('preview', dict(targets=dict(radarr='4k', sonarr='default'),
                                      items=[dict(id=row['id'], profile_id=4, root=str(extra))]))
            plan = self.wait()['plan']
            self.assertEqual(plan['targets']['radarr'], '4k')
            self.assertFalse(plan['entries'][0]['error'], plan)
            result = self.confirm(plan)
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')
        self.assertEqual(original.read_bytes(), b'old')
        self.assertTrue(next(extra.rglob('*.mkv')).samefile(self.torrents / 'Example.2020.2160p.mkv'))
        self.assertEqual(self.scans.config.radarr_url, self.config.radarr_url)
        self.assertEqual(self.get('settings')['targets']['radarr'], 'default')

    def test_new_film_and_sidecar_links_only_after_confirmation(self):
        infohash = self.add('Example.2020.mkv', 'Example.2020.nfo', 'Example.2020.de.forced.srt')
        item, = self.scan()
        selected = dict(id=item['id'], profile_id=4, root=str(self.movies))
        plan = self.preview([dict(selected, root=str(self.torrents))])
        self.assertTrue(plan['entries'][0]['error'])
        self.post('apply', dict(token=plan['token']), 400)
        plan = self.preview([selected])
        self.assertFalse(plan['entries'][0]['error'], plan)
        self.assertFalse(plan['entries'][0]['files'][0]['naming']['enabled'])
        self.assertFalse(self.writes)
        self.assertFalse(list(self.movies.iterdir()))
        self.post('apply', dict(token='unreviewed'), 400)
        status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'completed', status)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')
        self.assertFalse(self.rename_queries)
        report = self.get('results')
        self.assertEqual(report['items'], [])
        self.assertEqual(report['torrents'], [])
        self.assertEqual(report['stats']['torrents']['total'], 0)
        self.assertEqual(self.writes[0][1]['qualityProfileId'], 4)
        self.assertFalse(self.writes[0][1]['addOptions']['searchForMovie'])
        for file in self.files[infohash]:
            self.assertTrue((Path(self.catalog['movie']['path']) / file['name']).samefile(self.torrents / file['name']))

    def test_prefixed_movie_uses_clean_title_for_lookup_and_keeps_source_names(self):
        base = 'Example.2020.1080p.WEB-GRP/grp-example.2020-1080p'
        self.add(base + '.mkv', base + '.nfo', base + '.de.srt')
        row, = self.scan()
        self.assertEqual((row['title'], row['year']), ('Example', 2020))
        plan = self.preview([dict(id=row['id'], profile_id=4, root=str(self.movies))])
        entry, = plan['entries']
        self.assertFalse(entry['error'], plan)
        self.assertEqual({Path(f['target']).name for f in entry['files']},
                         {'grp-example.2020-1080p.mkv', 'grp-example.2020-1080p.nfo', 'grp-example.2020-1080p.de.srt'})
        self.assertFalse(self.writes)

    def test_scene_short_name_uses_full_release_for_cover_and_preview(self):
        release = 'Overlord.The.Sacred.Kingdom.2024.ANiME.German.DL.1080p.BluRay.AVC-eXMP'
        name = f'{release}/exmp-overlordsacredkingdom.2024-avc.mkv'
        self.add(name)
        self.lookup_rows = [dict(id=0, tmdbId=123, title='OVERLORD: The Sacred Kingdom', year=2024,
                                 remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')]
        item, = self.scan()
        self.assertEqual((item['title'], item['year'], item['relative_path']),
                         ('Overlord The Sacred Kingdom', 2024, name))
        match = self.covers()['titles'][item['key']]
        self.assertEqual(self.lookups, [('GET', 'movie', {'term': 'Overlord The Sacred Kingdom'})])
        self.assertEqual((match['status'], match['external_id']), ('matched', 123))
        self.assertRegex(match['poster'], '^[a-f0-9]{64}$')
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        self.assertFalse(plan['entries'][0]['error'], plan)
        self.assertFalse(self.writes)

    def test_one_word_filename_uses_full_title_and_year_for_cover_and_preview(self):
        release = 'Der.gelbe.Strom.1955.German.720p.BluRay.x264-DM3O'
        name = f'{release}/dm3o-strom-720p.mkv'
        self.add(name)
        self.lookup_rows = [dict(id=0, tmdbId=tmdb, title='Der gelbe Strom', year=year,
                                 remotePoster=f'https://image.tmdb.org/t/p/original/{tmdb}.jpg')
                            for tmdb, year in [(12, 2019), (34, 1955)]]
        item, = self.scan()
        match = self.covers()['titles'][item['key']]
        self.assertEqual(self.lookups, [('GET', 'movie', {'term': 'Der gelbe Strom'})])
        self.assertEqual((match['status'], match['external_id'], match['year']), ('matched', 34, 1955))
        self.assertTrue(match['poster'])
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        entry, = plan['entries']
        self.assertFalse(entry['error'], plan)
        self.assertEqual(entry['files'][0]['source'], str(self.torrents / name))
        self.assertFalse(self.writes)

    def test_torrent_title_with_abbreviated_group_and_movie_reaches_cover_and_preview(self):
        release = 'Vier.Faeuste.Hart.wie.Diamanten.1976.German.720p.WEB.h264-DEMOHiLL'
        name = f'{release}/demo-vier_diamanten_720p.mkv'
        self.add(name)
        self.lookup_rows = [dict(id=0, tmdbId=123, title='Vier Fäuste – Hart wie Diamanten', year=1976,
                                 remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')]
        item, = self.scan()
        self.assertEqual((item['title'], item['year']), ('Vier Faeuste Hart wie Diamanten', 1976))
        match = self.covers()['titles'][item['key']]
        self.assertEqual(self.lookups[0][2]['term'], item['title'])
        self.assertEqual((match['status'], match['external_id']), ('matched', 123))
        self.assertTrue(match['poster'])
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        entry, = plan['entries']
        self.assertFalse(entry['error'], plan)
        self.assertEqual(entry['files'][0]['source'], str(self.torrents / name))
        self.assertFalse(self.writes)

    def test_multilingual_movie_keeps_all_names_searchable_but_has_one_display_title(self):
        release = ('Die.Jaeger.der.Wolken.-.Cloud.Hunters.-.I.cacciatori.di.nuvole.'
                   '1985.4K.Remastered.German.1080p.BluRay-MAMA')
        self.add(release + '.mkv')
        image = self.add('disc.iso')
        self.torrent_rows[image]['name'] = release
        self.lookup_rows = [dict(id=0, tmdbId=123, title='Cloud Hunters', year=1985,
                                 originalTitle='I cacciatori di nuvole',
                                 translations=[dict(title='Die Jäger der Wolken')], posterPath='/demo.jpg')]
        item, = self.scan()
        disc, = self.get('results')['discs']
        for row in (item, disc):
            self.assertEqual(row['display_title'], 'Die Jäger der Wolken')
            self.assertIn('Cloud Hunters', row['title'])
            self.assertEqual(row['year'], 1985)
        self.assertEqual(item['relative_path'], release + '.mkv')
        vault = self.app.extensions['linkcheck_seedvault']
        vault._save('metadata', {item['key']: dict(status='missing', candidates=[], lookup_version=5, expires=9999999999)})
        titles = self.covers()['titles']
        self.assertEqual(titles[item['key']]['status'], 'matched')
        self.assertEqual(titles[disc['cover_key']]['status'], 'artwork')
        self.assertEqual(titles[item['key']]['poster'], titles[disc['cover_key']]['poster'])
        self.assertTrue(titles[item['key']]['poster'])
        self.assertEqual([params['term'] for _, _, params in self.lookups],
                         ['Die Jäger der Wolken', 'Cloud Hunters', 'I cacciatori di nuvole'] * 2)
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        self.assertEqual(plan['entries'][0]['external_id'], 123)
        self.assertFalse(self.writes)

    def test_german_movie_transfer_checks_id_again_before_writing(self):
        infohash = self.add('Devil.Fahrstuhl.Zur.Hoelle.2010.German.1080p.mkv')
        self.lookup_rows = [dict(id=0, tmdbId=123, title='Devil', year=2010,
                                 translations=[dict(title='Devil – Fahrstuhl zur Hölle')],
                                 remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')]
        item, = self.scan()
        self.assertEqual(self.covers()['titles'][item['key']]['external_id'], 123)
        selection = [dict(id=item['id'], profile_id=4, root=str(self.movies))]
        plan = self.preview(selection)
        self.assertFalse(plan['entries'][0]['error'], plan)
        self.assertEqual(plan['entries'][0]['external_id'], 123)
        self.assertFalse(self.writes)
        self.lookup_rows[0]['tmdbId'] = 124
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        plan = self.preview(selection)
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'completed')
        self.assertEqual((self.catalog['movie']['title'], self.catalog['movie']['tmdbId']), ('Devil', 124))

    def test_existing_movie_matches_spelled_umlaut_only_at_correct_year(self):
        self.add('Devil.Fahrstuhl.Zur.Hoelle.2010.mkv')
        self.add('Devil.Fahrstuhl.Zur.Hoelle.2020.mkv')
        self.catalog['movie'] = dict(id=3, title='Devil – Fahrstuhl zur Hölle', tmdbId=123, year=2010,
                                     path=str(self.movies / 'Devil'), qualityProfileId=4, hasFile=False)
        older, newer = sorted(self.scan(), key=lambda row: row['year'])
        self.assertEqual((older['status'], older['arr_id']), ('missing', 3))
        self.assertEqual(newer['status'], 'unlisted')
        self.assertFalse(self.writes)

    def test_cover_matches_exact_string_alias_with_correct_year_only(self):
        self.add('Example.2020.mkv')
        self.lookup_rows = [dict(id=0, tmdbId=year, title='Beispiel', year=year, alternateTitles=['Example'])
                            for year in (2014, 2020)]
        item, = self.scan()
        self.assertEqual(self.covers()['titles'][item['key']]['external_id'], 2020)

    def test_yearless_movie_uses_unique_translation_and_waits_for_confirmation(self):
        release = 'Secret.Division.749.German.DL.EAC3.1080p.WEB.H264-DEMOGRP'
        video = f'{release}/{release}.mkv'
        infohash = self.add(video)
        self.lookup_rows = [dict(id=0, title='Bureau 749', year=2024, tmdbId=1033462,
                                 remotePoster='https://image.tmdb.org/t/p/original/demo.jpg',
                                 translations=[dict(title='Secret Division 749')]),
                            dict(id=0, title='Secret Division 749 II', year=2025, tmdbId=42)]
        item, = self.scan()
        self.assertEqual((item['inferred_movie'], item['year'], item['external_id']),
                         ('Secret Division 749', 2024, 1033462))
        self.assertEqual((item['status'], item['ready']), ('unlisted', True))
        cover = self.covers()['titles'][item['key']]
        self.assertEqual((cover['status'], cover['year'], cover['external_id']), ('matched', 2024, 1033462))
        self.assertTrue(cover['poster'])
        self.assertEqual(self.lookups[-1], ('GET', 'movie', {'term': 'tmdb:1033462'}))
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        entry, = plan['entries']
        self.assertFalse(entry['error'], plan)
        self.assertEqual((entry['inferred_movie'], entry['year'], entry['external_id']),
                         ('Secret Division 749', 2024, 1033462))
        self.assertEqual(entry['title'], 'Bureau 749')
        self.assertFalse(self.writes)
        self.assertFalse(list(self.movies.iterdir()))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        result, = self.confirm(plan)['results']
        self.assertEqual(result['status'], 'completed', result)
        movie = self.catalog['movie']
        self.assertEqual((movie['tmdbId'], movie['year']), (1033462, 2024))
        self.assertTrue(Path(movie['movieFile']['path']).samefile(self.torrents / video))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_yearless_movie_rechecks_original_title_for_remakes_and_changed_ids(self):
        infohash = self.add('Secret.Division.749.German.1080p.WEB-GRP.mp4')
        film = dict(id=0, title='Secret Division 749', year=2024, tmdbId=1033462)
        self.lookup_rows = [film]
        item, = self.scan()
        selection = [dict(id=item['id'], profile_id=4, root=str(self.movies))]
        self.lookup_rows.append(dict(film, year=1990, tmdbId=42))
        self.assertTrue(self.preview(selection)['entries'][0]['error'])
        self.lookup_rows.pop()
        plan = self.preview(selection)
        self.assertFalse(plan['entries'][0]['error'], plan)
        self.lookup_rows = [dict(film, tmdbId=123)]
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.assertGreaterEqual(self.lookups.count(('GET', 'movie', {'term': 'Secret Division 749'})), 4)
        self.assertFalse(self.writes)
        self.assertFalse(list(self.movies.iterdir()))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')

    def test_yearless_movie_requires_the_same_torrent_name_and_single_video_at_transfer(self):
        name = 'Secret.Division.749.German.1080p.WEB-GRP.mp4'
        infohash = self.add(name)
        self.lookup_rows = [dict(id=0, title='Secret Division 749', year=2024, tmdbId=1033462)]
        item, = self.scan()
        selection = [dict(id=item['id'], profile_id=4, root=str(self.movies))]
        self.torrent_rows[infohash]['name'] = 'Another.Movie.German.1080p'
        self.assertIn('Torrentname', self.preview(selection)['entries'][0]['error'])
        self.torrent_rows[infohash]['name'] = name
        plan = self.preview(selection)
        self.assertFalse(plan['entries'][0]['error'], plan)
        self.files[infohash].append(dict(name='Other.mkv', progress=1, priority=1, size=48))
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)

    def test_torrent_year_must_remain_confirmed_by_radarr_at_preview_and_apply(self):
        release = 'Rohbau.2023.GERMAN.720p.WEB.h264-demHD'
        self.add(f'{release}/demhd-rohbau-web-720p.mkv')
        film = dict(title='Rohbau', year=2024, secondaryYear=2023, tmdbId=1181546, imdbId='tt18966112')
        self.lookup_rows = [film]
        item, = self.scan()
        selection = [dict(id=item['id'], profile_id=4, root=str(self.movies))]
        film.pop('secondaryYear')
        self.assertTrue(self.preview(selection)['entries'][0]['error'])
        film['secondaryYear'] = 2023
        plan = self.preview(selection)
        entry, = plan['entries']
        self.assertFalse(entry['error'], entry)
        self.assertEqual((entry['year'], entry['torrent_year']), (2024, 2023))
        film['secondaryYear'] = 2022
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)
        film['secondaryYear'] = 2023
        item, = self.scan()
        plan = self.preview(selection)
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'completed')
        self.assertEqual(self.catalog['movie']['year'], 2024)

    def test_subtitle_proposal_requires_explicit_review_and_keeps_same_identity(self):
        source = 'traeume_leben_weiter_1080p-demo.mkv'
        self.add(source)
        title = 'Träume leben weiter – Die Geschichte von Emilia und Yuna'
        film = dict(title='Dreams Live On', translations=[dict(title=title)], year=2025, tmdbId=77,
                    remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')
        self.lookup_rows = [film]
        item, = self.scan()
        self.assertTrue(item['review_movie'])
        self.assertEqual((item['display_title'], item['year']), (title, 2025))
        self.assertTrue(self.covers()['titles'][item['key']]['poster'])
        selection = [dict(id=item['id'], profile_id=4, root=str(self.movies))]
        plan = self.preview(selection)
        entry, = plan['entries']
        self.assertTrue(entry['review_movie'])
        self.assertEqual(entry['inferred_movie'], title)
        for extra in ({}, dict(reviewed_movies=['other']), dict(reviewed_movies=[item['id']] * 2)):
            self.post('apply', dict(token=plan['token'], **extra), 400)
        self.assertFalse(self.writes)
        film['translations'] = [dict(title='Träume leben weiter – Ein anderer Film')]
        self.post('apply', dict(token=plan['token'], reviewed_movies=[item['id']]))
        self.assertEqual(self.wait()['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)
        film['translations'] = [dict(title=title)]
        self.scan()
        plan = self.preview(selection)
        self.post('apply', dict(token=plan['token'], reviewed_movies=[item['id']]))
        self.assertEqual(self.wait()['results'][0]['status'], 'completed')
        self.assertTrue(Path(self.catalog['movie']['movieFile']['path']).samefile(self.torrents / source))

    def test_yearless_release_shows_confirmed_spelling_and_rechecks_both_queries(self):
        self.add('4.Koenige.German.AC3.1080p.WebHD.h264-EXaMPLE.mkv')
        self.lookup_rows = [dict(tmdbId=42, title='4 Könige', year=2015,
                                 remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')]
        item, = self.scan()
        self.assertEqual((item['inferred_movie'], item['display_title']), ('4 Koenige', '4 Könige'))
        selection = [dict(id=item['id'], profile_id=4, root=str(self.movies))]
        plan = self.preview(selection)
        entry, = plan['entries']
        self.assertFalse(entry['error'], entry)
        self.assertEqual((entry['inferred_movie'], entry['year'], entry['external_id']), ('4 Könige', 2015, 42))
        self.lookup_rows.append(dict(tmdbId=99, title='4 Koenige', year=1999))
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        # Scan, preview, confirmation and the automatic inventory refresh after failure.
        self.assertEqual([params['term'] for _, _, params in self.lookups], ['4 Koenige', '4 Könige'] * 4)
        self.assertFalse(self.writes)

    def test_yearless_release_can_have_a_cover_but_stays_unavailable_for_transfer(self):
        self.add('4.Koenige.German.AC3.1080p.WebHD.h264-EXaMPLE.mkv')
        self.lookup_rows = [dict(tmdbId=42, title='4 Könige',
                                 remotePoster='https://image.tmdb.org/t/p/original/demo.jpg')]
        item, = self.scan()
        self.assertEqual((item['title'], item['status'], item['key'], item['ready']), ('4 Koenige', 'unknown', '', False))
        data = self.covers()
        match = data['titles'][item['cover_key']]
        self.assertEqual(match['status'], 'artwork')
        self.assertEqual(match['title'], '4 Könige')
        self.assertTrue(match['poster'])
        self.assertNotIn('external_id', match)
        self.post('match', dict(scanned_at=data['scanned_at'], key=item['cover_key'], external_id=42), 400)
        self.assertFalse(self.writes)

    def test_expanded_movie_titles_replace_cached_filename_misses_in_cover_search(self):
        self.add('Elser.Er.haette.die.Welt.veraendert.2015.German.1080p.BluRay.x264-EXAMPLESET/'
                 'exampleset-elerhadiweve_1080p.mkv')
        self.add('Maedelsabend.Nuechtern.zu.schuechtern.German.DL.1080p.BluRay.x264-SamPleTeam/'
                 'sam-maedelsabend-1080p.mkv')
        elser, yearless = self.scan()
        self.assertEqual([params['term'] for _, _, params in self.lookups],
                         ['Maedelsabend Nuechtern zu schuechtern', 'Mädelsabend Nüchtern zu schüchtern'])
        self.lookups.clear()
        vault = self.app.extensions['linkcheck_seedvault']
        vault._save('metadata', {
            'radarr:hint:' + row['id']: dict(status='missing', candidates=[], lookup_version=2, expires=9999999999)
            for row in (elser, yearless)
        })
        self.lookup_rows = [
            dict(title='Elser – Er hätte die Welt verändert', year=2015, tmdbId=91,
                 remotePoster='https://image.tmdb.org/t/p/original/first.jpg'),
            dict(title='Mädelsabend – Nüchtern zu schüchtern!', tmdbId=92,
                 remotePoster='https://image.tmdb.org/t/p/original/second.jpg'),
        ]
        data = self.covers()['titles']
        self.assertEqual([params['term'] for _, _, params in self.lookups],
                         ['Elser Er haette die Welt veraendert', 'Elser Er hätte die Welt verändert',
                          'Maedelsabend Nuechtern zu schuechtern'])
        self.assertEqual(data[elser['key']]['external_id'], 91)
        for key, row in zip((elser['key'], yearless['cover_key']), self.lookup_rows, strict=True):
            self.assertEqual(data[key]['title'], row['title'])
            self.assertTrue(data[key]['poster'])
        self.assertFalse(yearless['ready'])
        self.assertNotIn('external_id', data[yearless['cover_key']])
        self.assertFalse(self.writes)

    def test_legacy_cached_misses_are_retried_once_and_healthy_covers_kept(self):
        self.add('Example.2020.mkv')
        self.add('Missing.2019.mkv')
        self.add('Other.2018.mkv')
        first, second, third = self.scan()
        vault = self.app.extensions['linkcheck_seedvault']
        candidate = dict(external_id=80, title='Other', year=2018, url='https://image.tmdb.org/t/p/w500/demo.jpg')
        vault._save('metadata', {
            first['key']: dict(status='matched', candidates=[dict(candidate, title='Example', url='')], expires=9999999999),
            second['key']: dict(status='missing', candidates=[], lookup_version=2, expires=9999999999),
            third['key']: dict(status='matched', candidates=[candidate], expires=9999999999),
        })
        self.lookup_rows[0].update(remotePoster=candidate['url'])
        data = self.covers()
        self.assertTrue(data['titles'][first['key']]['poster'])
        self.assertTrue(data['titles'][third['key']]['poster'])
        self.assertEqual([x[2]['term'] for x in self.lookups], ['Example', 'Missing', 'Missing (2019)'])
        self.open(repair_enabled=False)
        self.assertEqual(self.covers(), data)
        self.assertEqual(len(self.lookups), 3)

    def test_nfo_hint_only_supplies_artwork_and_changes_invalidate_cached_misses_and_hits(self):
        film = 'Das.Biest.1959.German.DL.720p.BluRay.x264-DX'
        extra = film + '/dx-film.nfo'
        infohash = self.add(film + '/dx-dasbiest-720p.mkv', extra)
        self.lookup_rows = []
        item, = self.scan()
        key = item['key']
        self.assertEqual(self.covers()['titles'][key]['status'], 'missing')
        data = b'https://www.imdb.com/title/tt1234567/?q=private'
        (self.torrents / extra).write_bytes(data)
        self.files[infohash][1]['size'] = len(data)
        self.lookup_rows = [dict(title='Original title', year=1959, tmdbId=33, imdbId='tt1234567',
                                 remotePoster='https://image.tmdb.org/t/p/w500/cover.jpg')]
        movie, = self.scan()
        self.assertEqual(movie, item)
        self.assertNotIn('cover_hint', movie)
        result = self.covers()
        match = result['titles'][key]
        self.assertEqual((match['status'], match['title']), ('artwork', 'Das Biest'))
        self.assertTrue(match['poster'])
        self.assertNotIn('external_id', match)
        self.assertNotIn('tt1234567', str(result))
        self.assertNotIn('private', str(self.lookups))
        self.assertEqual(self.lookups[-1], ('GET', 'movie', {'term': 'imdb:tt1234567'}))
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        self.assertTrue(plan['entries'][0]['error'])
        self.assertFalse(self.writes)
        (self.torrents / extra).write_bytes(data.replace(b'1234567', b'7654321'))
        self.scan()
        self.assertEqual(self.covers()['titles'][key]['status'], 'missing')
        self.assertEqual(self.client.get('/api/seedvault/posters/' + match['poster']).status_code, 404)

    def test_cover_rechecks_all_present_seasons_once_when_inventory_changes(self):
        self.add('Example.S01E01.mkv')
        show, = self.scan()
        key = show['key']
        self.lookup_rows[0].update(seasons=[dict(seasonNumber=1)],
                                   remotePoster='https://artworks.thetvdb.com/banners/posters/first.jpg')
        first = self.covers()['titles'][key]
        self.assertEqual(first['external_id'], 22)
        self.add('Example.S05E01.mkv', 'Example.S05E02.mkv')
        self.scan()
        self.lookup_rows.extend([
            dict(title='Example', tvdbId=33, seasons=[dict(seasonNumber=5)]),
            dict(title='Example', tvdbId=44, seasons=[dict(seasonNumber=n) for n in (1, 5)],
                 remotePoster='https://artworks.thetvdb.com/banners/posters/all.jpg'),
        ])
        data = self.covers()
        match = data['titles'][key]
        self.assertTrue(match['poster'])
        self.assertNotEqual(match['poster'], first['poster'])
        self.assertEqual(data['total'], 1)
        self.assertEqual(len(self.lookups), 2)
        self.open()
        self.assertEqual(self.covers(), data)
        self.assertEqual(len(self.lookups), 2)
        self.assertFalse(self.writes)

    def test_cover_replaces_pre_season_cache_without_affecting_library_or_files(self):
        self.add('Abandoned.Engineering.2016.S06E01.1080p.mkv')
        item, = self.scan()
        vault = self.app.extensions['linkcheck_seedvault']
        old = dict(title='Wrong', year=2016, external_id=21,
                   url='https://artworks.thetvdb.com/banners/posters/old.jpg')
        vault._save('metadata', {item['key']: dict(status='matched', candidates=[old],
                                                   lookup_version=2, expires=9999999999)})
        self.lookup_rows = [dict(title='Abandoned Engineering', year=2017, tvdbId=22,
                                 seasons=[dict(seasonNumber=6)],
                                 remotePoster='https://artworks.thetvdb.com/banners/posters/new.jpg')]
        match = self.covers()['titles'][item['key']]
        self.assertEqual(match['status'], 'artwork')
        self.assertNotIn('external_id', match)
        self.assertTrue(match['poster'])
        self.assertEqual(self.get('results')['items'], [item])
        self.assertEqual(len(self.lookups), 1)
        self.assertFalse(self.writes)

    def test_failed_translation_retries_do_not_disable_the_remaining_series(self):
        for title in ('First', 'Second', 'Third', 'Example'):
            self.add(f'{title}.S01E01.mkv')
        *unmatched, show = self.scan()

        def localized(_route, params):
            if 'language' in params:
                raise ClientError('private diagnostic')
            return self.lookup_rows if params['term'] == 'Example' else []

        self.lookup_rows[0].update(remotePoster='https://artworks.thetvdb.com/banners/posters/demo.jpg')
        with patch('linkcheck.sonarr.SonarrClient._list', side_effect=localized):
            data = self.covers()
        self.assertTrue(all(data['titles'][i['key']]['status'] == 'error' for i in unmatched))
        self.assertTrue(data['titles'][show['key']]['poster'])
        self.assertNotIn('private diagnostic', str(data))

    def named_movie(self, *sidecars):
        self.naming['renameMovies'] = True
        infohash = self.add('Example.2020.mkv', *sidecars)
        item, = self.scan()
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        self.assertFalse(plan['entries'][0]['error'], plan)
        return infohash, plan

    def test_mp4_movie_uses_radarr_naming_and_keeps_original_sidecars(self):
        self.naming['renameMovies'] = True
        self.movie_name = 'El Gringo (2012) - [Bluray-1080p].mp4'
        self.lookup_rows = [dict(id=0, title='El Gringo', year=2012, tmdbId=12)]
        release = 'El.Gringo.2012.German.1080p.BluRay.x264-MOCK'
        video = f'{release}/mock-gringo-1080p.mp4'
        infohash = self.add(video, f'{release}/info.nfo', f'{release}/Subs/original.de.srt')
        row, = self.scan()
        plan = self.preview([dict(id=row['id'], profile_id=4, root=str(self.movies))])
        entry, = plan['entries']
        self.assertFalse(entry['error'], plan)
        self.assertTrue(entry['files'][0]['naming']['suggestion'].endswith('.mp4'))
        result, = self.confirm(plan)['results']
        self.assertEqual(result['status'], 'completed', result)
        folder = Path(self.catalog['movie']['path'])
        self.assertTrue((folder / self.movie_name).samefile(self.torrents / video))
        for extra in ('info.nfo', 'Subs/original.de.srt'):
            self.assertTrue((folder / extra).samefile(self.torrents / release / extra))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_sonarr_mixed_pack_keeps_each_extension_after_rename(self):
        self.naming['renameEpisodes'] = True
        pack = 'Example.2020.S01.1080p-GRP'
        files = [f'{pack}/grp.example.s01e01-1080p.mp4', f'{pack}/grp.example.s01e02-1080p.mkv']
        infohash = self.add(*files)
        rows = self.scan()
        self.assertEqual(len(rows), 2)
        plan = self.preview([dict(id=row['id'], profile_id=5, root=str(self.series / 'anime'), series_type='anime')
                             for row in rows])
        self.assertFalse(plan['entries'][0]['error'], plan)
        result, = self.confirm(plan)['results']
        self.assertEqual(result['status'], 'completed', result)
        season = Path(self.catalog['series']['path']) / 'Season 01'
        for number, name in enumerate(files, 1):
            target = season / f'Example - S01E{number:02d} - Chapter {number}{Path(name).suffix}'
            self.assertTrue(target.samefile(self.torrents / name))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Series')

    def test_radarr_naming_uses_indexed_name_only_for_the_single_movie(self):
        self.command_status = 'queued'
        infohash, plan = self.named_movie('Example.2020.nfo', 'Example.2020.de.forced.srt')
        files = {f['kind']: f for f in plan['entries'][0]['files']}
        video = files['video']
        self.assertEqual(video['action'], 'link')
        self.assertEqual(video['naming'], dict(enabled=True, service='Radarr', pattern=self.naming['standardMovieFormat'],
                                               suggestion='Example (2020) - […].mkv'))
        self.assertFalse(files['subtitle'].get('follows_naming'))
        self.assertFalse(files['nfo'].get('follows_naming'))
        self.assertFalse(self.rename_queries)
        self.assertFalse(self.writes)
        self.assertFalse(list(self.movies.iterdir()))
        status = self.confirm(plan)
        result, = status['results']
        self.assertEqual(result['status'], 'completed', status)
        self.assertEqual(result['names'], [self.movie_name])
        self.assertIn(('Radarr', dict(movieId=1)), self.rename_queries)
        self.assertEqual(self.command_checks, 3)
        self.assertEqual(self.scan_contents[:2], [{'Example.2020.mkv'}, {self.movie_name}])
        target = Path(self.catalog['movie']['path']) / self.movie_name
        self.assertEqual(Path(self.catalog['movie']['movieFile']['path']), target)
        self.assertTrue(target.samefile(self.torrents / 'Example.2020.mkv'))
        subtitle = target.parent / 'Example.2020.de.forced.srt'
        self.assertTrue(subtitle.samefile(self.torrents / 'Example.2020.de.forced.srt'))
        nfo = target.parent / 'Example.2020.nfo'
        self.assertTrue(nfo.samefile(self.torrents / nfo.name))
        self.assertEqual(set(target.parent.iterdir()), {target, subtitle, nfo})
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_single_movie_preserves_release_nfo_and_vobsub_paths_after_rename_and_move(self):
        release = 'Devil.Fahrstuhl.Zur.Hoelle.2010.REMASTERED.GERMAN.DL.1080P.BLURAY.X264-DEMOGROUP'
        video = release + '.mkv'
        extras = [release + '(2010).nfo', 'Subs/demogroup-devilremastered-1080p-de.idx',
                  'Subs/demogroup-devilremastered-1080p-de.sub']
        self.lookup_rows = [dict(id=0, title='Devil - Fahrstuhl zur Hölle', year=2010, tmdbId=44040)]
        self.naming['renameMovies'] = True
        self.movie_name = 'Devil - Fahrstuhl zur Hölle (2010) - [Bluray-1080p].mkv'
        self.preferences['torrent_changed_tmm_enabled'] = True
        self.on_category = self.move_torrent
        infohash = self.add(*(f'{release}/{name}' for name in [video, *extras]), auto=True)
        item, = self.scan()
        plan = self.preview([dict(id=item['id'], profile_id=4, root=str(self.movies))])
        entry, = plan['entries']
        self.assertFalse(entry['error'], entry)
        folder = Path(entry['folder'])
        self.assertFalse(folder.exists())
        self.assertFalse(self.writes)
        self.assertEqual(len(entry['files']), 4)
        for file in entry['files']:
            self.assertEqual(file['action'], 'link', file)
            self.assertFalse(file.get('follows_naming'))
            relative = Path(file['source']).relative_to(self.torrents / release)
            self.assertEqual(Path(file['target']), folder / relative)
        status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'completed', status)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')
        moved = self.torrents / 'Movies' / release
        self.assertTrue((folder / self.movie_name).samefile(moved / video))
        self.assertFalse((folder / video).exists())
        for name in extras:
            self.assertTrue((folder / name).samefile(moved / name))
        self.assertEqual({p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()},
                         {self.movie_name, *extras})

    def test_naming_change_after_preview_blocks_all_writes(self):
        infohash, plan = self.named_movie()
        self.naming['standardMovieFormat'] = '{Movie CleanTitle} ({Release Year})'
        status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'failed', status)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertFalse(self.writes)
        self.assertFalse(list(self.movies.iterdir()))

    def missing_movie_link(self, *, review=True):
        infohash, plan = self.named_movie()
        foreign = dict(movieId=1, movieFileId=555, existingPath='Example.2020.mkv', newPath='Wrong.mkv')
        with patch.object(self, 'rename', return_value=[foreign]):
            status = self.confirm(plan)
        pending, = status['pending']
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        key = pending['retry_id']
        movie = self.catalog['movie']
        old = Path(movie['path']) / 'Example.2020.mkv'
        self.assertTrue(old.samefile(self.torrents / old.name))
        old.unlink()
        movie.pop('movieFile')
        movie['hasFile'] = False
        if review:
            writes = list(self.writes)
            self.post('retry', dict(retry_id=key))
            pending, = self.wait()['pending']
            self.assertEqual(pending['retry_id'], key)
            self.assertIs(pending['restore_link'], True)
            self.assertEqual(self.writes, writes)
            self.assertEqual(list(old.parent.iterdir()), [])
            self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        return infohash, key, old

    def test_missing_movie_link_requires_explicit_restore_and_resumes_naming_after_restart(self):
        infohash, key, old = self.missing_movie_link()
        self.open()
        self.assertIs(self.get('status')['pending'][0]['restore_link'], True)
        self.post('retry', dict(retry_id=key, restore_link=True))
        status = self.wait()
        self.assertEqual(status['pending'], [], status)
        self.assertEqual(status['results'][0]['names'], [self.movie_name])
        target = old.with_name(self.movie_name)
        self.assertEqual(list(old.parent.iterdir()), [target])
        self.assertTrue(target.samefile(self.torrents / old.name))
        self.assertEqual(Path(self.catalog['movie']['movieFile']['path']), target)
        self.assertEqual(sum(path == 'api/v3/movie' for path, _ in self.writes), 1)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_missing_movie_link_rejects_restore_without_review(self):
        infohash, key, old = self.missing_movie_link(review=False)
        writes = list(self.writes)
        self.post('retry', dict(retry_id=key, restore_link=True), 400)
        self.assertEqual(self.writes, writes)
        self.assertEqual(list(old.parent.iterdir()), [])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertEqual(self.get('status')['pending'][0]['retry_id'], key)

    def assert_movie_restore_blocked(self, infohash, key):
        writes = list(self.writes)
        self.post('retry', dict(retry_id=key, restore_link=True))
        status = self.wait()
        self.assertEqual(status['pending'][0]['retry_id'], key, status)
        self.assertEqual(self.writes, writes)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')

    def test_movie_restore_rechecks_source_identity_even_at_same_size(self):
        infohash, key, old = self.missing_movie_link()
        source = self.torrents / old.name
        source.rename(source.with_suffix('.original'))
        source.write_bytes(b'other media')
        self.assertEqual(source.stat().st_size, self.files[infohash][0]['size'])
        self.assert_movie_restore_blocked(infohash, key)
        self.assertEqual(list(old.parent.iterdir()), [])
        self.assertEqual(source.read_bytes(), b'other media')

    def test_movie_restore_does_not_replace_new_occupant_of_reviewed_path(self):
        infohash, key, old = self.missing_movie_link()
        old.write_bytes(b'other media')
        self.assert_movie_restore_blocked(infohash, key)
        self.assertEqual(list(old.parent.iterdir()), [old])
        self.assertEqual(old.read_bytes(), b'other media')
        self.assertEqual((self.torrents / old.name).read_bytes(), b'local media')

    def test_movie_restore_rechecks_radarr_for_foreign_movie_file(self):
        infohash, key, old = self.missing_movie_link()
        foreign = dict(id=555, path=str(old.with_name('Other.mkv')), size=11)
        self.catalog['movie'].update(hasFile=True, movieFile=foreign)
        self.assert_movie_restore_blocked(infohash, key)
        self.assertEqual(list(old.parent.iterdir()), [])
        self.assertEqual(self.catalog['movie']['movieFile'], foreign)

    def test_naming_cannot_escape_movie_folder(self):
        self.movie_name = '../Outside.mkv'
        infohash, plan = self.named_movie()
        status = self.confirm(plan)
        self.assertTrue(self.rename_queries)
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertFalse((self.movies / 'Outside.mkv').exists())
        old = Path(self.catalog['movie']['path']) / 'Example.2020.mkv'
        self.assertTrue(old.samefile(self.torrents / old.name))

    def test_naming_rejects_mismatched_movie_file_id(self):
        infohash, plan = self.named_movie()
        foreign = dict(movieId=1, movieFileId=555, existingPath='Example.2020.mkv', newPath='Wrong.mkv')
        with patch.object(self, 'rename', return_value=[foreign]):
            status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        folder = Path(self.catalog['movie']['path'])
        self.assertEqual(list(folder.iterdir()), [folder / 'Example.2020.mkv'])

    def test_radarr_duplicate_ids_share_one_verified_rename_then_one_final_record(self):
        infohash, plan = self.named_movie('Example.2020.nfo')
        rename, records = self.rename, self.movie_files

        def duplicate(movie):
            file, = records(movie)
            if Path(file['path']).name == self.movie_name:
                return [file]
            return [dict(file, id=7), file]

        def suggestions(service, params):
            proposal, = rename(service, params)
            return [dict(proposal, movieFileId=7), proposal]

        with patch.object(self, 'rename', side_effect=suggestions), patch.object(self, 'movie_files', side_effect=duplicate):
            status = self.confirm(plan)
        self.assertEqual(status['pending'], [], status)
        self.assertEqual(status['results'][0]['names'], [self.movie_name])
        folder = Path(self.catalog['movie']['path'])
        self.assertEqual({p.name for p in folder.iterdir()}, {self.movie_name, 'Example.2020.nfo'})
        self.assertTrue((folder / self.movie_name).samefile(self.torrents / 'Example.2020.mkv'))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')
        self.assertEqual(len(self.rename_queries), 1)

    def test_conflicting_radarr_previews_do_not_rename_or_change_category(self):
        infohash, plan = self.named_movie()
        rename, records = self.rename, self.movie_files

        def conflicting(service, params):
            proposal, = rename(service, params)
            return [proposal, dict(proposal, movieFileId=7, newPath='Different.mkv')]

        def duplicate(movie):
            file, = records(movie)
            return [file, dict(file, id=7)]

        with patch.object(self, 'rename', side_effect=conflicting), patch.object(self, 'movie_files', side_effect=duplicate):
            status = self.confirm(plan)
        self.assertTrue(status['pending'][0]['naming_pending'])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        folder = Path(self.catalog['movie']['path'])
        self.assertEqual(list(folder.iterdir()), [folder / 'Example.2020.mkv'])

    def test_radarr_refresh_already_indexed_link_skips_redundant_initial_scan(self):
        infohash, plan = self.named_movie()
        self.active_commands = [[dict(name='RefreshMovie', status='started', body=dict(movieIds=[1]))],
                                [dict(name='RescanMovie', status='queued', body=dict(movieId=2))]]

        def index_during_refresh(_):
            movie = self.catalog['movie']
            path = Path(movie['path']) / 'Example.2020.mkv'
            movie.update(hasFile=True, movieFile=dict(id=5, path=str(path), size=path.stat().st_size))

        with patch('linkcheck.seedvault_arr.time.sleep', side_effect=index_during_refresh) as sleep:
            status = self.confirm(plan)
        sleep.assert_called_once_with(1)
        self.assertEqual(status['pending'], [], status)
        self.assertEqual(self.scan_contents, [{self.movie_name}])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_radarr_scan_timeout_is_retryable_without_triggering_a_parallel_scan(self):
        infohash, plan = self.named_movie()
        self.active_commands = [[dict(name='RescanMovie', status='started', body=dict(movieId=1))]] * 61
        pending, = self.confirm(plan)['pending']
        self.assertEqual(self.scan_contents, [])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.post('retry', dict(retry_id=pending['retry_id']))
        self.assertEqual(self.wait()['pending'], [])
        self.assertEqual(sum(p == 'api/v3/movie' for p, _ in self.writes), 1)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_existing_nfo_protected_before_rescanning_renamed_video(self):
        infohash, plan = self.named_movie()
        old = Path(plan['entries'][0]['files'][0]['target'])
        extra = old.with_suffix('.nfo')
        rename = self.rename

        def discovered(service, params):
            extra.write_bytes(b'local metadata')
            return rename(service, params)

        with patch.object(self, 'rename', side_effect=discovered):
            status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        self.assertEqual(extra.read_bytes(), b'local metadata')
        self.assertTrue(old.samefile(self.torrents / old.name))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertEqual(len(self.scan_contents), 1)

    def test_resuming_sidecars_does_not_repeat_the_rename(self):
        infohash, plan = self.named_movie('Example.2020.nfo', 'Subs/de/original.forced.srt')
        with patch('linkcheck.seedvault_links.add_sidecars', side_effect=PermissionError()):
            status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        folder = Path(self.catalog['movie']['path'])
        self.assertEqual(list(folder.iterdir()), [folder / self.movie_name])
        self.open()
        self.post('retry', dict(retry_id=status['pending'][0]['retry_id']))
        status = self.wait()
        self.assertEqual(status['pending'], [], status)
        self.assertEqual(len(self.rename_queries), 1)
        self.assertTrue((folder / 'Example.2020.nfo').samefile(self.torrents / 'Example.2020.nfo'))
        self.assertTrue((folder / 'Subs/de/original.forced.srt').samefile(self.torrents / 'Subs/de/original.forced.srt'))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_naming_collision_can_be_retried_after_restart_without_readding_movie(self):
        infohash, plan = self.named_movie()
        old = Path(plan['entries'][0]['files'][0]['target'])
        target = old.with_name(self.movie_name)
        rename = self.rename

        def occupied(service, params):
            if not target.exists():
                target.write_bytes(b'other movie')
            return rename(service, params)

        with patch.object(self, 'rename', side_effect=occupied):
            status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        self.assertEqual(target.read_bytes(), b'other movie')
        self.assertTrue(old.samefile(self.torrents / old.name))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        pending, = status['pending']
        self.assertTrue(pending['naming_pending'])
        target.unlink()
        self.open()
        self.assertEqual(self.get('status')['pending'], [pending])
        self.post('retry', dict(retry_id=pending['retry_id']))
        status = self.wait()
        self.assertEqual(status['pending'], [], status)
        self.assertEqual(status['results'][0]['names'], [self.movie_name])
        self.assertEqual(sum(p == 'api/v3/movie' for p, _ in self.writes), 1)
        self.assertTrue(target.samefile(self.torrents / old.name))
        self.assertFalse(old.exists())
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_restart_after_new_link_before_unlink_finishes_naming_once(self):
        infohash, plan = self.named_movie('Example.2020.de.srt')
        old = Path(plan['entries'][0]['files'][0]['target'])
        new = old.with_name(self.movie_name)
        with patch('linkcheck.seedvault_links._Directory.unlink', side_effect=PermissionError()):
            status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        self.assertTrue(new.samefile(old))
        self.assertTrue(old.samefile(self.torrents / old.name))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.open()
        self.catalog['movie']['qualityProfileId'] = 5
        self.post('retry', dict(retry_id=status['pending'][0]['retry_id']))
        self.assertTrue(self.wait()['pending'])
        self.assertTrue(new.samefile(old))
        self.catalog['movie']['qualityProfileId'] = 4
        self.naming['renameMovies'] = False
        self.post('retry', dict(retry_id=status['pending'][0]['retry_id']))
        self.assertTrue(self.wait()['pending'])
        self.assertTrue(new.samefile(old))
        self.naming['renameMovies'] = True
        self.post('retry', dict(retry_id=status['pending'][0]['retry_id']))
        status = self.wait()
        self.assertEqual(status['pending'], [], status)
        self.assertEqual(len(self.rename_queries), 1)
        subtitle = old.with_suffix('.de.srt')
        self.assertEqual(set(new.parent.iterdir()), {new, subtitle})
        self.assertTrue(new.samefile(self.torrents / old.name))
        self.assertTrue(subtitle.samefile(self.torrents / 'Example.2020.de.srt'))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_retry_after_second_scan_failure_uses_final_paths_only(self):
        from linkcheck import seedvault_arr
        infohash, plan = self.named_movie()
        original_scan = seedvault_arr.rescan
        scans = []

        def delayed_scan(*args, **kwargs):
            scans.append(1)
            if len(scans) == 2:
                raise ClientError('Bibliothek gerade nicht erreichbar.')
            original_scan(*args, **kwargs)

        with patch.object(seedvault_arr, 'rescan', side_effect=delayed_scan):
            status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        original = self.torrents / 'Example.2020.mkv'
        target = Path(self.catalog['movie']['path']) / self.movie_name
        self.assertTrue(original.samefile(target))
        self.assertFalse(target.with_name(original.name).exists())
        self.open()
        self.post('retry', dict(retry_id=status['pending'][0]['retry_id']))
        status = self.wait()
        self.assertEqual(status['pending'], [], status)
        self.assertEqual(len(self.rename_queries), 1)
        self.assertEqual(status['results'][0]['names'], [target.name])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_existing_name_matches_arr_without_second_rescan(self):
        self.movie_name = 'Example.2020.mkv'
        infohash, plan = self.named_movie()
        status = self.confirm(plan)
        self.assertEqual(status['results'][0]['names'], [self.movie_name])
        self.assertEqual(sum(p == 'api/v3/command' for p, _ in self.writes), 1)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def move_torrent(self, infohash):
        row = self.torrent_rows[infohash]
        dest = self.torrents / row['category']
        for item in self.files[infohash]:
            path = dest / item['name']
            path.parent.mkdir(parents=True, exist_ok=True)
            (Path(row['save_path']) / item['name']).rename(path)
        row['save_path'] = str(dest)
        self.moving_reads = 3

    def automatic_movie(self, *sidecars, relocate=True):
        self.preferences['torrent_changed_tmm_enabled'] = relocate
        self.on_category = self.move_torrent
        infohash = self.add('Example.2020.mkv', *sidecars, auto=True)
        row, = self.scan()
        plan = self.preview([dict(id=row['id'], profile_id=4, root=str(self.movies))])
        return infohash, plan

    def pending_automatic_movie(self):
        self.naming['renameMovies'] = True
        infohash, plan = self.automatic_movie()
        foreign = dict(movieId=1, movieFileId=555, existingPath='Example.2020.mkv', newPath='Wrong.mkv')
        with patch.object(self, 'rename', return_value=[foreign]):
            status = self.confirm(plan)
        pending, = status['pending']
        self.assertTrue(pending['naming_pending'])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        old = Path(self.catalog['movie']['path']) / 'Example.2020.mkv'
        self.assertTrue(old.samefile(self.torrents / old.name))
        return infohash, pending['retry_id'], old

    def externally_completed_movie(self):
        infohash, key, old = self.pending_automatic_movie()
        target = old.rename(old.with_name(self.movie_name))
        self.catalog['movie']['movieFile'].update(path=str(target))
        self.torrent_rows[infohash]['category'] = 'Movies'
        self.move_torrent(infohash)
        self.moving_reads = 0
        source = self.torrents / 'Movies' / old.name
        self.assertTrue(target.samefile(source))
        self.writes.clear()
        self.open()
        self.assertEqual(self.get('status')['pending'][0]['retry_id'], key)
        return infohash, key, target, source

    def test_scan_retires_stale_naming_after_external_completion_and_move(self):
        infohash, key, target, source = self.externally_completed_movie()
        self.post('scan')
        self.assertEqual(self.wait()['pending'], [])
        self.open()
        self.assertEqual(self.get('status')['pending'], [])
        self.post('retry', dict(retry_id=key), 400)
        self.assertFalse(self.writes)
        self.assertTrue(target.samefile(source))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_retry_recognizes_already_completed_naming_and_move_without_writes(self):
        infohash, key, target, source = self.externally_completed_movie()
        self.post('retry', dict(retry_id=key))
        status = self.wait()
        self.assertEqual(status['results'][0]['status'], 'completed', status)
        self.assertEqual(status['pending'], [], status)
        self.open()
        self.assertEqual(self.get('status')['pending'], [])
        self.assertFalse(self.writes)
        self.assertTrue(target.samefile(source))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_moved_movie_with_identical_copy_is_not_a_completed_hardlink(self):
        _, key, target, source = self.externally_completed_movie()
        target.unlink()
        target.write_bytes(source.read_bytes())
        self.assertFalse(target.samefile(source))
        self.post('scan')
        self.assertEqual(self.wait()['pending'][0]['retry_id'], key)
        self.post('retry', dict(retry_id=key))
        self.assertEqual(self.wait()['pending'][0]['retry_id'], key)
        self.assertFalse(self.writes)
        self.assertFalse(target.samefile(source))
        self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_incomplete_moved_torrent_keeps_naming_pending_despite_hardlink(self):
        infohash, key, target, source = self.externally_completed_movie()
        self.torrent_rows[infohash].update(progress=0.99, state='downloading')
        self.files[infohash][0]['progress'] = 0.99
        self.post('scan')
        self.assertEqual(self.wait()['pending'][0]['retry_id'], key)
        self.post('retry', dict(retry_id=key))
        self.assertEqual(self.wait()['pending'][0]['retry_id'], key)
        self.assertFalse(self.writes)
        self.assertTrue(target.samefile(source))

    def test_second_successful_apply_retires_previous_naming_for_same_movie(self):
        infohash, key, old = self.pending_automatic_movie()
        old.unlink()
        movie = self.catalog['movie']
        movie.pop('movieFile')
        movie['hasFile'] = False
        row, = self.scan()
        self.assertEqual((row['status'], row['arr_id']), ('missing', movie['id']))
        self.assertEqual(self.get('status')['pending'][0]['retry_id'], key)
        plan = self.preview([dict(id=row['id'])])
        self.assertFalse(plan['entries'][0]['error'], plan)
        status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'completed', status)
        self.assertEqual(status['pending'], [], status)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')
        self.assertTrue(old.with_name(self.movie_name).samefile(self.torrents / 'Movies' / old.name))
        self.assertEqual(sum(p == 'api/v3/movie' for p, _ in self.writes), 1)
        self.assertEqual(sum(p == 'api/v2/torrents/setCategory' for p, _ in self.writes), 1)
        self.open()
        self.assertEqual(self.get('status')['pending'], [])

    def test_automatic_move_waits_for_client_and_verifies_final_library_names(self):
        self.naming['renameMovies'] = True
        infohash, plan = self.automatic_movie('Example.2020.nfo', 'Example.2020.de.srt')
        dest = self.torrents / 'Movies'
        self.assertIn(str(dest), plan['entries'][0]['warning'])
        self.assertFalse(dest.exists())
        status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'completed', status)
        self.assertEqual(self.moving_reads, 0)
        self.assertTrue(self.torrent_rows[infohash]['auto_tmm'])
        movie = Path(self.catalog['movie']['path'])
        self.assertTrue((movie / self.movie_name).samefile(dest / 'Example.2020.mkv'))
        self.assertTrue((movie / 'Example.2020.nfo').samefile(dest / 'Example.2020.nfo'))
        self.assertTrue((movie / 'Example.2020.de.srt').samefile(dest / 'Example.2020.de.srt'))
        self.assertEqual([p for p, _ in self.writes if p.startswith('api/v2/')], ['api/v2/torrents/setCategory'])

    def test_legacy_hardlinks_allow_recovery_without_repeating_radarr_import(self):
        infohash, plan = self.automatic_movie(relocate=False)
        self.assertIn('Torrent verschieben', plan['entries'][0]['warning'])
        pending, = self.confirm(plan)['pending']
        key = pending['retry_id']
        vault = self.app.extensions['linkcheck_seedvault']
        legacy = dict(vault.pending[key])
        for field in ('category_path', 'auto_tmm', 'complete'):
            legacy.pop(field)
        legacy['message'] = ('Hardlinks erstellt. Kategoriewechsel offen. Automatische Torrentverwaltung '
                             'aktiv oder unbekannt. Wechsel könnte Dateien verschieben.')
        vault._remember(key, legacy)
        self.open()
        self.writes.clear()
        entry, = self.get('status')['pending']
        self.assertTrue(entry['confirm_move'])
        self.assertEqual(entry['destination'], 'Movies')
        self.assertNotIn('oder unbekannt', entry['message'])
        self.preferences['torrent_changed_tmm_enabled'] = True
        self.post('retry', dict(retry_id=key, allow_move='true'), 400)
        self.post('retry', dict(retry_id=key, allow_move=True, target='other'), 400)
        self.post('retry', dict(retry_id=key))
        self.assertTrue(self.wait()['pending'])
        self.assertFalse(self.writes)
        self.post('retry', dict(retry_id=key, allow_move=True))
        self.assertEqual(self.wait()['pending'], [])
        self.assertEqual(self.writes, [('api/v2/torrents/setCategory', dict(hashes=infohash, category='Movies'))])
        self.assertTrue((self.torrents / 'Movies/Example.2020.mkv').samefile(self.catalog['movie']['movieFile']['path']))

    def test_lost_category_reply_and_restart_verify_moved_torrent_without_writes(self):
        infohash, plan = self.automatic_movie()
        def lose_reply(digest):
            self.move_torrent(digest)
            self.moving_reads = 0
            raise ClientError('Verbindung unterbrochen.')
        self.on_category = lose_reply
        entry, = self.confirm(plan)['pending']
        self.assertFalse(entry['confirm_move'])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')
        self.open()
        self.writes.clear()
        self.post('retry', dict(retry_id=entry['retry_id']))
        self.assertEqual(self.wait()['pending'], [])
        self.assertFalse(self.writes)

    def test_move_with_broken_nfo_link_is_not_successful(self):
        infohash, plan = self.automatic_movie('Example.2020.nfo')
        def break_link(digest):
            self.move_torrent(digest)
            nfo = self.torrents / 'Movies/Example.2020.nfo'
            replacement = nfo.with_suffix('.copy')
            replacement.write_bytes(nfo.read_bytes())
            replacement.replace(nfo)
        self.on_category = break_link
        entry, = self.confirm(plan)['pending']
        self.assertIn('Hardlink zur ursprünglichen', entry['message'])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_no_move_if_even_unlinked_extra_would_be_overwritten(self):
        occupied = self.torrents / 'Movies/Extras/readme.txt'
        occupied.parent.mkdir(parents=True)
        occupied.write_bytes(b'keep')
        infohash, plan = self.automatic_movie('Extras/readme.txt')
        self.assertIn('belegt', plan['entries'][0]['warning'])
        self.assertTrue(self.confirm(plan)['pending'])
        self.assertEqual(occupied.read_bytes(), b'keep')
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertFalse(any(p.endswith('/setCategory') for p, _ in self.writes))

    def test_stale_move_destination_prevents_all_writes(self):
        _, plan = self.automatic_movie()
        self.category_paths['Movies'] = 'different'
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)

    def test_move_does_not_break_second_torrent_using_the_same_path(self):
        infohash, plan = self.automatic_movie()
        other = 'a' * 40
        self.torrent_rows[other] = dict(self.torrent_rows[infohash], hash=other, category='Unrelated',
                                        content_path=str(self.torrents / 'Example.2020.mkv'))
        self.files[other] = deepcopy(self.files[infohash])
        entry, = self.confirm(plan)['pending']
        self.assertIn('anderer Torrent', entry['message'])
        self.assertTrue((self.torrents / 'Example.2020.mkv').is_file())
        self.assertFalse(any(p.endswith('/setCategory') for p, _ in self.writes))

    def test_move_rechecks_destination_after_inventory_read(self):
        infohash, plan = self.automatic_movie()
        occupied = self.torrents / 'Movies/Example.2020.mkv'
        def late_collision(*args):
            occupied.parent.mkdir()
            occupied.write_bytes(b'other torrent')
        with patch('linkcheck.seedvault_move.check_shared', side_effect=late_collision):
            entry, = self.confirm(plan)['pending']
        self.assertIn('belegt', entry['message'])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertEqual(occupied.read_bytes(), b'other torrent')

    def test_legacy_move_already_done_in_client_needs_verification_only(self):
        infohash, plan = self.automatic_movie(relocate=False)
        entry, = self.confirm(plan)['pending']
        self.preferences['torrent_changed_tmm_enabled'] = True
        self.torrent_rows[infohash]['category'] = 'Movies'
        self.move_torrent(infohash)
        self.moving_reads = 0
        self.open()
        self.writes.clear()
        self.post('retry', dict(retry_id=entry['retry_id'], allow_move=True))
        self.assertEqual(self.wait()['pending'], [])
        self.assertFalse(self.writes)

    def test_relocation_timeout_preserves_links_and_retries_only_verification(self):
        infohash, plan = self.automatic_movie()
        self.on_category = None
        entry, = self.confirm(plan)['pending']
        self.assertIn('noch nicht bestätigt', entry['message'])
        self.move_torrent(infohash)
        self.moving_reads = 0
        self.open()
        self.writes.clear()
        self.post('retry', dict(retry_id=entry['retry_id']))
        self.assertEqual(self.wait()['pending'], [])
        self.assertFalse(self.writes)

    def test_same_folder_auto_tmm_remains_enabled(self):
        self.category_paths['Movies'] = str(self.torrents)
        infohash, plan = self.automatic_movie()
        self.on_category = None
        self.assertIn('Speicherort bleibt gleich', plan['entries'][0]['warning'])
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'completed')
        self.assertTrue(self.torrent_rows[infohash]['auto_tmm'])
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Movies')

    def test_unsafe_category_path_and_unknown_management_do_not_move(self):
        self.category_paths['Movies'] = str(self.series)
        infohash, plan = self.automatic_movie()
        self.assertIn('außerhalb', plan['entries'][0]['warning'])
        entry, = self.confirm(plan)['pending']
        self.torrent_rows[infohash].pop('auto_tmm')
        self.category_paths.clear()
        self.post('retry', dict(retry_id=entry['retry_id'], allow_move=True))
        self.assertIn('Verwaltungsmodus', self.wait()['pending'][0]['message'])
        self.assertFalse(any(p.endswith('/setCategory') for p, _ in self.writes))

    def test_pending_category_retry_is_persistent_and_only_changes_category(self):
        self.naming['renameMovies'] = True
        infohash = self.add('Example.2020.mkv', auto=True)
        target = self.movies / 'Example' / 'Old name.mkv'
        target.parent.mkdir()
        target.write_bytes(b'local media')
        self.catalog['movie'] = dict(id=3, title='Example', tmdbId=12, year=2020, path=str(target.parent),
                                     qualityProfileId=4, hasFile=True, movieFile=dict(id=6, path=str(target), size=11))
        item, = self.scan()
        self.assertEqual(item['status'], 'copy')
        plan = self.preview([dict(id=item['id'])])
        self.assertFalse(plan['entries'][0]['error'], plan)
        status = self.confirm(plan)
        self.assertEqual(status['results'][0]['status'], 'pending', status)
        self.assertTrue(target.samefile(self.torrents / 'Example.2020.mkv'))
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        key = status['pending'][0]['retry_id']
        history = self.client.get('/api/history?kind=seedvault').get_json()
        self.assertEqual(history['items'][0]['details']['retry_id'], key)
        self.open()
        self.writes.clear()
        self.torrent_rows[infohash]['auto_tmm'] = False
        self.post('retry', dict(retry_id=key))
        self.assertEqual(self.wait()['pending'], [])
        self.assertEqual(self.writes, [('api/v2/torrents/setCategory', dict(hashes=infohash, category='Movies'))])
        self.assertFalse(self.rename_queries)
        self.assertTrue(target.samefile(self.torrents / 'Example.2020.mkv'))

    def test_scene_series_and_article_use_qbit_titles_for_both_cover_lookups(self):
        self.add('El.Gringo.2012.German.DL.1080p.BluRay.x264-MOCK/mock-gringo-1080p.mkv')
        pack = 'Criminal.Intent.Verbrechen.im.Visier.S10.German.1080p.WebHD.H264-DEX'
        self.add(*(f'{pack}/dex.criminal.intent.s10e{n:02}-1080p.mkv' for n in range(1, 9)))
        self.lookup_rows = [
            dict(title='El Gringo', year=2012, tmdbId=12,
                 remotePoster='https://image.tmdb.org/t/p/original/demo.jpg'),
            dict(title='Criminal Intent – Verbrechen im Visier', tvdbId=34, seasons=[dict(seasonNumber=10)],
                 remotePoster='https://artworks.thetvdb.com/banners/posters/show.jpg'),
        ]
        movie, *episodes = self.scan()
        titles = self.covers()['titles']
        self.assertCountEqual(self.lookups, [('GET', 'movie', {'term': 'El Gringo'}),
                                             ('GET', 'series', {'term': 'Criminal Intent Verbrechen im Visier'})])
        self.assertEqual(titles[movie['key']]['external_id'], 12)
        self.assertEqual({titles[item['key']]['external_id'] for item in episodes}, {34})
        self.assertTrue(all(match['poster'] for match in titles.values()))
        self.assertFalse(self.writes)

    def test_scene_episode_uses_full_show_for_lookup_and_raw_stem_for_sidecars(self):
        base = 'Example.2020.S01.1080p-GRP/Example.S01E01.1080p-GRP/grp-ex.web.18p-s01e01'
        self.add(base + '.mkv', base + '.nfo', base + '.de.srt')
        row, = self.scan()
        self.assertEqual((row['title'], row['year']), ('Example', 2020))
        plan = self.preview([dict(id=row['id'], profile_id=5, root=str(self.series / 'anime'), series_type='anime')])
        entry, = plan['entries']
        self.assertFalse(entry['error'], plan)
        files = {f['kind']: Path(f['target']).name for f in entry['files']}
        self.assertEqual(files, dict(video='grp-ex.web.18p-s01e01.mkv', nfo='grp-ex.web.18p-s01e01.nfo',
                                     subtitle='grp-ex.web.18p-s01e01.de.srt'))
        self.assertFalse(self.writes)

    def test_sonarr_partial_pack_names_only_selected_episode(self):
        self.naming['renameEpisodes'] = True
        folder = self.series / 'anime' / 'Example'
        season = folder / 'Season 01'
        season.mkdir(parents=True)
        other = season / 'Old.S01E03.mkv'
        other.write_bytes(b'already in library')
        nfo = other.with_suffix('.nfo')
        nfo.write_bytes(b'existing')
        self.catalog['series'] = dict(id=3, title='Example', tvdbId=22, year=2020, path=str(folder),
                                      qualityProfileId=5, seriesType='anime', seasonFolder=True)
        infohash = self.add('Example.2020.S01E01.mkv', 'Example.2020.S01E02.mkv')
        row = next(item for item in self.scan() if item['episodes'] == [1])
        plan = self.preview([dict(id=row['id'])])
        self.assertFalse(plan['entries'][0]['error'], plan)
        video, = plan['entries'][0]['files']
        self.assertEqual(video['naming']['service'], 'Sonarr')
        self.assertEqual(video['naming']['pattern'], self.naming['animeEpisodeFormat'])
        self.assertIn('S01E01', video['naming']['suggestion'])
        status = self.confirm(plan)
        result, = status['results']
        self.assertEqual(result['status'], 'completed', status)
        self.assertIn(('Sonarr', dict(seriesId=3, seasonNumber=1)), self.rename_queries)
        target = season / 'Example - S01E01 - Chapter 1.mkv'
        self.assertEqual(result['names'], [target.name])
        self.assertTrue(target.samefile(self.torrents / 'Example.2020.S01E01.mkv'))
        self.assertEqual(set(season.iterdir()), {other, target, nfo})
        self.assertEqual(nfo.read_bytes(), b'existing')
        self.assertEqual(other.read_bytes(), b'already in library')
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertFalse(any(p.endswith('/setCategory') for p, _ in self.writes))

    def test_anime_series_single_registration_across_pack_and_episode(self):
        names = [f'Example.2020.S01E{i:02d}.mkv' for i in range(1, 4)]
        self.add(*names[:2])
        self.add(names[2])
        rows = self.scan()
        plan = self.preview([dict(id=row['id'], profile_id=5, root=str(self.series / 'anime'), series_type='anime')
                             for row in rows])
        self.assertEqual(len(plan['entries']), 2)
        self.assertFalse(any(e['error'] for e in plan['entries']), plan)
        status = self.confirm(plan)
        self.assertEqual([r['status'] for r in status['results']], ['completed', 'completed'], status)
        self.assertEqual(sum(p == 'api/v3/series' for p, _ in self.writes), 1)
        self.assertEqual(self.catalog['series']['seriesType'], 'anime')
        self.assertEqual(self.catalog['series']['qualityProfileId'], 5)
        self.assertFalse(self.catalog['series']['addOptions']['searchForMissingEpisodes'])
        self.assertTrue(all(t['category'] == 'Series' for t in self.torrent_rows.values()))

    def test_partial_pack_keeps_source_until_all_links_confirmed(self):
        self.on_category = self.move_torrent
        self.preferences['torrent_changed_tmm_enabled'] = True
        infohash = self.add('Example.2020.S01E01.mkv', 'Example.2020.S01E02.mkv', auto=True)
        a, b = self.scan()
        selected = dict(id=a['id'], profile_id=5, root=str(self.series / 'anime'), series_type='anime')
        plan = self.preview([selected])
        self.assertIn('ganzen Torrent', plan['entries'][0]['warning'])
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'completed')
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertEqual(self.get('results')['stats']['seasons']['partial'], 1)
        plan = self.preview([dict(id=b['id'])])
        self.assertFalse(plan['entries'][0]['error'], plan)
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'completed')
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Series')
        for episode in self.episodes():
            if episode['hasFile']:
                path = Path(episode['episodeFile']['path'])
                self.assertTrue(path.samefile(self.torrents / 'Series' / path.name))

    def test_stale_preview_and_browser_paths_do_not_mutate_anything(self):
        self.add('Example.2020.mkv')
        row, = self.scan()
        selected = dict(id=row['id'], profile_id=4, root=str(self.movies))
        self.post('preview', dict(items=[dict(selected, target='other')]), 400)
        plan = self.preview([selected])
        self.categories.remove('Movies')
        result = self.confirm(plan)
        self.assertEqual(result['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)

    def test_lost_rescan_reply_keeps_proof_and_retries_only_category(self):
        infohash = self.add('Example.2020.mkv')
        row, = self.scan()
        plan = self.preview([dict(id=row['id'], profile_id=4, root=str(self.movies))])
        from linkcheck import seedvault_arr
        rescan = seedvault_arr.rescan

        def lost_reply(client, title):
            rescan(client, title)
            raise ClientError('Verbindung unterbrochen.')

        with patch.object(seedvault_arr, 'rescan', lost_reply):
            result = self.confirm(plan)
        self.assertEqual(self.torrent_rows[infohash]['category'], 'Archive')
        self.assertEqual(result['results'][0]['status'], 'pending')
        self.writes.clear()
        self.post('retry', dict(retry_id=result['pending'][0]['retry_id']))
        self.assertEqual(self.wait()['pending'], [])
        self.assertEqual(self.writes, [('api/v2/torrents/setCategory', dict(hashes=infohash, category='Movies'))])

    def test_changed_auto_management_requires_fresh_plan(self):
        infohash = self.add('Example.2020.mkv', auto=True)
        row, = self.scan()
        plan = self.preview([dict(id=row['id'], profile_id=4, root=str(self.movies))])
        self.torrent_rows[infohash]['auto_tmm'] = False
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)

    def test_single_invalid_movie_does_not_block_series(self):
        film = self.add('Example.2020.mkv')
        show = self.add('Example.2020.S01E01.mkv')
        rows = self.scan()
        plan = self.preview([dict(id=rows[0]['id'], root=str(self.movies), profile_id=999),
                             dict(id=rows[1]['id'], root=str(self.series / 'anime'), profile_id=5, series_type='anime')])
        self.assertTrue(plan['entries'][0]['error'])
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'completed')
        self.assertEqual(self.torrent_rows[film]['category'], 'Archive')
        self.assertEqual(self.torrent_rows[show]['category'], 'Series')
        self.assertNotIn('movie', self.catalog)

    def test_changed_source_before_confirmation_keeps_original_and_skips_title_creation(self):
        self.add('Example.2020.mkv')
        row, = self.scan()
        plan = self.preview([dict(id=row['id'], profile_id=4, root=str(self.movies))])
        Path(row['source']).write_bytes(b'changed')
        self.assertEqual(self.confirm(plan)['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)
        self.assertFalse(list(self.movies.iterdir()))

    def test_background_work_survives_navigation_and_cancels(self):
        self.post('settings', self.settings, 200)
        waiting = threading.Event()
        def blocked(config, store, categories, progress, cancel):
            waiting.set()
            cancel.wait(5)
            from linkcheck.scanner import _check_cancel
            _check_cancel(cancel)
        with patch('linkcheck.seedvault_scan.scan', blocked):
            self.post('scan')
            self.assertTrue(waiting.wait(2))
            self.client = self.app.test_client()
            self.assertTrue(self.get('status')['running'])
            self.post('settings', self.settings, 400)
            self.post('scan', expected=400)
            self.post('cancel')
            self.assertEqual(self.wait()['phase'], 'cancelled')
