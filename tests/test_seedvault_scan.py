import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from linkcheck import seedvault_scan as vault
from linkcheck.clients import ClientError
from linkcheck.scanner import _Cancelled


class SeedVaultScan(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        self.movies, self.shows, self.torrents = data / 'movies', data / 'series', data / 'torrents'
        for root in (self.movies, self.shows, self.torrents):
            root.mkdir()
        self.config = SimpleNamespace(
            movie_root=str(self.movies), series_root=str(self.shows), torrent_root=str(self.torrents),
            data_root=str(data), radarr_url='http://movies', sonarr_url='http://series',
            radarr_api_key='example', sonarr_api_key='example')
        self.rows, self.files, self.catalog, self.series = [], {}, [], []
        self.client = Mock(spec=['login', 'close', 'categories', 'torrents', 'files'])
        self.client.categories.return_value = ['A', 'B', 'C']
        self.client.torrents.return_value = self.rows
        self.client.files.side_effect = self.files.__getitem__
        self.radarr = Mock(spec=['movies', '_list', 'close'])
        self.radarr.movies.return_value = self.catalog
        self.radarr._list.return_value = []
        self.sonarr = Mock(spec=['_list', '_episodes', 'close'])
        self.sonarr._list.return_value = self.series
        for client, fake in [('create_torrent_client', self.client), ('RadarrClient', self.radarr),
                             ('SonarrClient', self.sonarr)]:
            self.enterContext(patch.object(vault, client, return_value=fake))
        self.digests = {}
        self.store = SimpleNamespace(hash_get=self.digests.get, hash_put=self.digests.__setitem__)
        self.progress = []

    def add(self, *names, category='A', tags=None, label=None, content=b'video'):
        infohash = f'{len(self.rows) + 1:040x}'
        self.rows.append(dict(category=category, name=label or names[0].split('/')[0], hash=infohash,
                              save_path=str(self.torrents), progress=1.0, state='stalledUP'))
        if tags is not None:
            self.rows[-1]['tags'] = tags
        self.files[infohash] = []
        for name in names:
            source = self.torrents / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(content)
            self.files[infohash].append(dict(name=name, size=len(content), progress=1.0, priority=1))
        return self.torrents / names[0]

    def movie(self, title, *, linked=None, content=None, year=2020):
        index = len(self.catalog) + 1
        folder = self.movies / f'{title} ({year})'
        row = dict(id=index, title=title, year=year, tmdbId=100 + index, path=str(folder),
                   qualityProfileId=23, hasFile=False)
        self.catalog.append(row)
        if linked is not None or content is not None:
            folder.mkdir(parents=True)
            target = folder / 'movie.mkv'
            if linked:
                os.link(linked, target)
            else:
                target.write_bytes(content)
            row.update(hasFile=True, movieFile=dict(path=str(target), size=target.stat().st_size,
                                                    quality={'quality': {'name': 'WEBDL-1080p'}}))
        return row

    def scan(self, categories=('A', 'B'), **kwargs):
        result = vault.scan(self.config, self.store, list(categories), self.progress.append, threading.Event(), **kwargs)
        return json.loads(json.dumps(result))

    def test_source_modes_filter_before_file_reads_and_skip_tagged_destinations(self):
        self.add('Both.2020.mkv', tags='Second, First, Second')
        self.add('Category.2021.mkv')
        self.add('Other.2022.mkv', category='B', tags='First')
        self.add('Loose.2023.mkv', category='', tags='Second')
        self.add('Partial.2024.mkv', category='B', tags='First one, Secondhand')
        self.add('Moved.2025.mkv', category='Movies', tags='First')
        self.add('Moved.S01E01.mkv', category='Series', tags='Second')
        self.add('Invalid.2022.mkv', category='B', tags=['First'])
        self.client.categories.return_value.extend(['Movies', 'Series'])
        for mode, expected in [('categories', [0, 1]), ('tags', [0, 2, 3]), ('any', [0, 1, 2, 3]), ('both', [0])]:
            with self.subTest(mode=mode):
                self.client.files.reset_mock()
                categories = [] if mode == 'tags' else ['A']
                sources = dict(source_mode=mode, categories=categories, tags=['First', 'Second'],
                               radarr_category='Movies', sonarr_category='Series')
                snapshot = self.scan(categories, sources=sources if mode != 'categories' else None)
                hashes = [self.rows[n]['hash'] for n in expected]
                self.assertEqual([call.args[0] for call in self.client.files.call_args_list], hashes)
                for field in ('torrents', 'items'):
                    self.assertEqual([row['hash'] for row in snapshot[field]], hashes)
                    self.assertEqual(snapshot[field][0]['tags'], ['First', 'Second'])
                if mode == 'any':
                    self.assertEqual(vault.summarize(snapshot, '')['items'][0]['category'], '')
                    self.assertEqual(vault.summarize(snapshot, tag='')['stats']['torrents']['total'], 1)
                    self.assertEqual(vault.summarize(snapshot, 'B', 'Second')['stats']['movies']['total'], 0)
                    self.assertEqual(vault.summarize(snapshot, 'A', 'First')['stats']['movies']['total'], 1)
                    self.assertEqual(vault.summarize(snapshot, tag='First')['stats']['movies']['total'], 2)

    def test_missing_sources_do_not_broaden_tag_or_category_selection(self):
        self.add('Lost.2020.mkv', category='Missing')
        self.add('Tagged.2021.mkv', category='B', tags='Include')
        sources = dict(source_mode='both', categories=['Missing'], tags=['Include'])
        result = self.scan(['Missing'], sources=sources)
        self.assertIn('Missing', result['warnings'][0])
        self.assertEqual(result['torrents'], [])
        self.client.files.assert_not_called()
        result = self.scan(['Missing'], sources=dict(sources, source_mode='any'))
        self.assertEqual([row['category'] for row in result['torrents']], ['B'])
        self.client.files.assert_called_once_with(self.rows[1]['hash'])
        self.assertEqual(sources['categories'], ['Missing'])
        self.client.files.reset_mock()
        self.rows[1].pop('tags')
        result = self.scan([], sources=dict(categories=[], tags=['Include'], source_mode='tags'))
        self.assertFalse(result['torrents'])
        self.assertIn('Tag', result['warnings'][0])
        self.client.files.assert_not_called()
        for mode in ('any', 'both', 'tags'):
            with self.subTest(mode=mode), self.assertRaises(ClientError):
                self.scan(['A'], sources=dict(categories=['A'], tags=[], source_mode=mode))

    def test_tag_selection_intersects_preview_hashes_and_preserves_entire_pack(self):
        self.add('Other.2020.mkv', tags='Include')
        self.add('Series.S01/Series.S01E01.mkv', 'Series.S01/Series.S01E02.mkv', category='', tags='Include')
        self.add('Excluded.2021.mkv', tags='Ignore')
        sources = dict(source_mode='tags', categories=[], tags=['Include'], radarr_category='', sonarr_category='')
        result = self.scan([], sources=sources, torrent_hashes={row['hash'] for row in self.rows[1:]})
        self.client.files.assert_called_once_with(self.rows[1]['hash'])
        report = vault.summarize(result, '', 'Include')
        self.assertEqual([row['episodes'] for row in report['items']], [[1], [2]])
        self.assertEqual(report['stats']['torrents']['total'], 1)
        self.assertEqual(report['stats']['episodes']['total'], 2)
        self.assertFalse(vault.summarize(result, '', '')['torrents'])

    def test_disc_names_and_counts_resolve_after_category_and_tag_filters(self):
        self.add('disc.iso', label='First.Movie.1998.DVD9', tags='Red, Shared')
        self.add('disc.iso', label='Other.Movie.2010.DVD5', tags='Blue, Shared')
        self.add('disc.iso', label='Last.Movie.2020.DVD9', category='B')
        snapshot = self.scan()
        original = json.dumps(snapshot)
        merged, = vault.summarize(snapshot)['discs']
        self.assertEqual(merged['tags'], ['Blue', 'Red', 'Shared'])
        self.assertEqual(merged['categories'], ['A', 'B'])
        self.assertNotIn('cover_key', merged)
        shared = vault.summarize(snapshot, 'A', 'Shared')
        self.assertEqual(shared['stats']['torrents']['total'], 2)
        self.assertEqual(shared['stats']['discs']['iso'], 1)
        self.assertNotIn('cover_key', shared['discs'][0])
        self.assertEqual(vault.summarize(snapshot, tag='Red')['discs'][0]['title'], 'First Movie')
        blue, = vault.summarize(snapshot, 'A', 'Blue')['discs']
        self.assertEqual(blue['title'], 'Other Movie')
        self.assertEqual(blue['tags'], ['Blue', 'Shared'])
        self.assertFalse(vault.summarize(snapshot, 'B', 'Blue')['discs'])
        self.assertEqual(vault.summarize(snapshot, tag='')['discs'][0]['title'], 'Last Movie')
        self.assertEqual(json.dumps(snapshot), original)

    def test_scoped_preview_reads_all_pack_files_but_no_unrelated_torrents(self):
        self.add('Other.2020.mkv')
        self.add('Series.S01/Series.S01E01.mkv', 'Series.S01/Series.S01E02.mkv', 'Series.S01/Series.nfo')
        self.add('Unselected.2020.mkv', category='C')
        selected = self.rows[1]['hash']
        result = vault.scan(self.config, self.store, ['A'], self.progress.append, threading.Event(),
                            torrent_hashes={selected, self.rows[2]['hash']})
        self.client.files.assert_called_once_with(selected)
        self.assertEqual([row['hash'] for row in result['torrents']], [selected])
        self.assertEqual([row['episodes'] for row in result['items']], [[1], [2]])
        self.assertTrue(all(row['pack'] for row in result['items']))
        self.client.files.reset_mock()
        vault.scan(self.config, self.store, ['A'], self.progress.append, threading.Event(), torrent_hashes=set())
        self.client.files.assert_not_called()

    def test_selected_categories_dedup_linked_versions_and_renamed_files(self):
        linked = self.add('Renamed/File.mkv')
        self.add('Film.2020.2160p.mkv', category='B', content=b'other release')
        self.add('Not.Selected.2024.mkv', category='C')
        self.movie('Film', linked=linked)
        result = self.scan()
        self.assertEqual(len(result['items']), 2)
        self.assertEqual([x['status'] for x in result['items']], ['linked', 'other'])
        self.assertEqual(self.client.files.call_count, 2)
        self.assertEqual(result['items'][1]['resolution'], '2160p')
        self.assertEqual(result['items'][1]['quality'], 'WEBDL-1080p')
        self.assertEqual(vault.summarize(result)['stats']['movies'], dict(total=1, linked=1))
        self.assertEqual(vault.summarize(result, 'B')['stats']['movies'], dict(total=1, linked=0))
        self.assertEqual(len(vault.summarize(result, 'B')['items']), 1)
        self.assertEqual([row['status'] for row in result['torrents']], ['recognized', 'recognized'])
        self.assertFalse(self.digests)

    def test_resolution_uses_each_file_before_pack_and_library_and_does_not_guess_from_remaster(self):
        release = 'Series.S01.2160p'
        self.add(f'{release}/Series.S01E01.720p.mkv', f'{release}/Series.S01E02.1080i.mp4',
                 f'{release}/Series.S01E03.mkv')
        self.add('Example.1985.4K.Remastered.German.Dubbed.1080p.BluRay.mkv')
        self.add('Film.2021.4K.Remastered.mkv')
        self.add('Demo.2018.4K.mkv')
        self.add('Old.2020.DVD.mkv')
        self.add('Unclear.2021.1080p.720p.mkv')
        result = self.scan()
        expected = ['720p', '1080i', '2160p', '1080p', '', '2160p', '', '']
        self.assertEqual([item['resolution'] for item in result['items']], expected)
        result['items'][0]['resolution'] = '2160p'  # Cached pack from an older scan.
        self.assertEqual([item['resolution'] for item in vault.summarize(result)['items']], expected)
        self.assertEqual(result['items'][0]['resolution'], '2160p')

    def test_open_count_matches_covers_including_mixed_and_unidentified_releases(self):
        snapshot = dict(scanned_at='today', items=[], discs=[dict(kind='iso')])
        self.assertIsNone(vault.open_entry_count(None))
        self.assertIsNone(vault.open_entry_count(dict(snapshot, scanned_at=None)))
        self.assertEqual(vault.open_entry_count(snapshot), 0)
        snapshot['items'] = [
            dict(key='radarr:1', status='linked'),
            dict(key='radarr:1', status='other'),
            dict(key='radarr:1', status='unlisted'),
            dict(key='radarr:2', status='linked'),
            dict(key='sonarr:1', season=1, status='missing'),
            dict(key='sonarr:1', season=2, status='missing'),
            dict(key='', hash='a', season=None, status='unknown'),
            dict(key='', hash='a', season=None, status='unknown'),
            dict(key='', hash='b', season=None, status='unknown'),
        ]
        self.assertEqual(vault.open_entry_count(snapshot), 4)

    def test_inventory_counts_one_per_torrent_before_file_and_title_filters(self):
        self.add('Film.2020.1080p.mkv')
        self.add('Film.2020.2160p.mkv')
        self.add('Show.S01/Show.S01E01.mkv', 'Show.S01/Show.S01E02.mkv')
        self.add('Film.2020.iso')
        self.add('No.Year.1080p.mkv', category='B')
        self.add('Other.avi', 'Other.nfo', category='B')
        self.add('Sample/Clip.mkv', category='B')
        self.add('Unavailable.mkv', category='B')
        self.add('Other.Category.2023.mkv', category='C')
        self.files[self.rows[7]['hash']] = []
        snapshot = self.scan()
        self.client.torrents.assert_called_once_with()
        self.assertEqual(self.client.files.call_count, 8)
        report = vault.summarize(snapshot)
        totals = report['stats']
        self.assertEqual(totals['torrents'], dict(total=8, recognized=4, unknown=1, skipped=2, error=1))
        self.assertEqual([totals[k]['total'] for k in ('movies', 'series', 'seasons', 'episodes')], [1, 1, 1, 2])
        self.assertEqual([t['hash'] for t in report['torrents']], [r['hash'] for r in self.rows[:8]])
        self.assertEqual(vault.summarize(snapshot, 'A')['stats']['torrents']['total'], 4)
        scoped = vault.summarize(snapshot, 'B')
        self.assertEqual(scoped['stats']['torrents'], dict(total=4, recognized=0, unknown=1, skipped=2, error=1))
        unclear, other, sample, failed = scoped['torrents']
        self.assertEqual(unclear['reason'], scoped['items'][0]['reason'])
        self.assertIn('MKV', other['reason'])
        self.assertIn('Sample', sample['reason'])
        self.assertIn('Dateiliste', failed['reason'])
        self.assertEqual(vault.summarize(snapshot, 'C')['stats']['torrents']['total'], 0)
        del snapshot['torrents']
        old_report = vault.summarize(snapshot)
        self.assertIsNone(old_report['torrents'])
        self.assertIsNone(old_report['stats']['torrents'])

    def test_mp4_inventory_handles_uppercase_mixed_packs_samples_and_unfinished_torrents(self):
        self.add('Example.2020.MP4', 'Sample/clip.mp4')
        self.add('Show.S02/Show.S02E01.mkv', 'Show.S02/Show.S02E02.mp4')
        self.add('Incomplete.2020.mp4')
        self.files[self.rows[-1]['hash']][0]['progress'] = 0.8
        self.add('Sample/Only.MP4')
        result = self.scan()
        movie, first, second, incomplete = result['items']
        self.assertEqual((movie['title'], movie['year'], movie['library']), ('Example', 2020, 'radarr'))
        self.assertEqual([first['episodes'], second['episodes']], [[1], [2]])
        self.assertTrue(first['pack'] and second['pack'])
        self.assertEqual(first['key'], second['key'])
        self.assertFalse(incomplete['ready'])
        self.assertEqual(vault.summarize(result)['stats']['torrents'],
                         dict(total=4, recognized=2, unknown=1, skipped=1, error=0))

    def test_inventory_preserves_read_failures_and_deduplicates_valid_hashes(self):
        self.add('Film.2020.mkv')
        infohash = 'AB' * 32
        self.files[infohash] = self.files.pop(self.rows[0]['hash'])
        self.rows[0].update(hash=infohash, num_complete=8, num_seeds=1, tracker='private tracker')
        self.rows.append(dict(self.rows[0], hash=infohash.lower()))
        self.rows.extend(dict(category='A', hash=value, name='Unreadable') for value in (None, 'private hash'))
        self.rows.append(dict(self.rows[0], hash='f' * 40, name='invalid\ud800'))
        self.add('File.Error.mkv')

        def read_files(key):
            if key == infohash:
                return self.files[key]
            raise ClientError('private exception')

        self.client.files.side_effect = read_files
        result = self.scan()
        self.assertEqual(self.client.files.call_count, 2)
        self.assertNotIn('private', json.dumps(result))
        first, *errors = result['torrents']
        self.assertEqual(first, dict(name='Film.2020.mkv', hash=infohash.lower(), category='A',
                                     seeders=8, connected_seeders=1, status='recognized', reason='', discs=[]))
        self.assertEqual(first['hash'], result['items'][0]['hash'])
        self.assertEqual([item['hash'] for item in errors], ['', '', 'f' * 40, self.rows[-1]['hash']])
        self.assertTrue(all(item['status'] == 'error' and item['reason'] for item in errors))

    def test_inventory_mixed_pack_retains_recognized_items_and_reports_first_problem(self):
        self.add('Pack/Film.2020.mkv', 'Pack/Other.mkv')
        self.add('More/Title.2022.mkv', 'More/Bad.2022.mkv')
        self.files[self.rows[-1]['hash']][1]['name'] = '../danger.mkv'
        self.add('Lost.iso').unlink()
        snapshot = self.scan()
        partial, unsafe, lost = snapshot['torrents']
        self.assertEqual(partial['status'], 'unknown')
        self.assertIn('1 von 2', partial['reason'])
        self.assertEqual(unsafe['status'], 'error')
        self.assertIn('unsicher', unsafe['reason'])
        self.assertEqual(lost['status'], 'error')
        self.assertFalse(lost['discs'])
        self.assertEqual(vault.summarize(snapshot)['stats']['movies']['total'], 2)

    def test_seeder_counts_follow_each_torrent_and_are_refreshed_on_scan(self):
        self.add('Show.S01/Show.S01E01.mkv', 'Show.S01/Show.S01E02.mkv')
        self.rows[-1].update(num_complete=7, num_seeds=0)
        self.add('Show.S01E01.720p.mkv', category='B')
        self.rows[-1].update(num_complete=0, num_seeds=0)
        result = self.scan()
        pack = vault.summarize(result, 'A')['items']
        self.assertEqual([(i['seeders'], i['connected_seeders']) for i in pack], [(7, 0), (7, 0)])
        self.assertEqual(vault.summarize(result, 'B')['items'][0]['seeders'], 0)
        self.rows[0].update(num_complete=3, num_seeds=1)
        refreshed = self.scan(('A',))['items']
        self.assertEqual([(i['seeders'], i['connected_seeders']) for i in refreshed], [(3, 1), (3, 1)])
        self.assertEqual(self.client.torrents.call_count, 2)

    def test_unknown_swarm_size_is_neither_zero_nor_the_connected_count(self):
        self.add('Film.2020.mkv')
        self.rows[0]['num_seeds'] = 1
        self.assertIsNone(self.scan()['items'][0]['seeders'])
        for value in (None, -1, True, 1.5, '2', 2**60):
            with self.subTest(value=value):
                self.rows[0]['num_complete'] = value
                item, = self.scan()['items']
                self.assertIsNone(item['seeders'])
                self.assertEqual(item['connected_seeders'], 1)

    def test_equal_size_proof_and_unequal_content(self):
        self.add('A.Film.2020.1080p.mkv')
        self.add('Other.2020.mkv')
        self.movie('Ein Film', content=b'video')['alternateTitles'] = [{'title': 'A Film'}]
        self.movie('Other', content=b'other')
        copy, other = self.scan()['items']
        self.assertEqual((copy['status'], copy['ready'], copy['movie_id']), ('copy', True, 1))
        self.assertEqual(copy['sha256'], hashlib.sha256(b'video').hexdigest())
        self.assertIn(copy['source_signature'], self.digests)
        self.assertIn(copy['target_signature'], self.digests)
        self.assertEqual((other['status'], other['ready']), ('other', False))
        self.assertTrue(any(event['phase'] == 'sha' for event in self.progress))

    def test_empty_entries_external_id_unlisted_remakes_and_ambiguous_names(self):
        self.movie('Listed')
        self.movie('Double')
        self.movie('Double')
        self.add('Listed.2020.mkv')
        self.add('Localized (2020) [tmdbid-101].mkv')
        self.add('Listed.1984.1080p.mkv')
        self.add('Double.2020.mkv')
        self.add('film.mkv')
        self.add('1917.2019.German.mkv')
        rows = self.scan()['items']
        self.assertEqual([i['status'] for i in rows],
                         ['missing', 'missing', 'unlisted', 'unknown', 'unknown', 'unlisted'])
        self.assertEqual(rows[1]['arr_id'], 1)
        self.assertEqual(rows[0]['profile_id'], 23)
        self.assertEqual(rows[5]['title'], '1917')
        self.assertEqual(rows[5]['year'], 2019)
        self.assertNotEqual(rows[2]['key'], rows[0]['key'])
        self.assertFalse(rows[3]['ready'])

    def test_yearless_movie_uses_existing_radarr_record_once_per_title_and_scan(self):
        film = self.movie('Bureau 749', year=2024)
        self.radarr._list.return_value = [dict(film, alternateTitles=[{'title': 'Secret Division 749 (2024)'}])]
        self.add('Secret.Division.749.German.1080p.mkv')
        self.add('Secret.Division.749.German.720p.MP4')
        rows = self.scan()['items']
        self.radarr._list.assert_called_once_with('api/v3/movie/lookup', params={'term': 'Secret Division 749'})
        self.assertEqual(len(rows), 2)
        for item in rows:
            self.assertEqual((item['status'], item['ready'], item['arr_id']), ('missing', True, film['id']))
            self.assertEqual((item['key'], item['year'], item['external_id']), ('radarr:1', 2024, film['tmdbId']))
            self.assertNotIn('cover_key', item)
        self.radarr._list.return_value.append(dict(title='Secret Division 749', year=1990, tmdbId=99))
        for item in self.scan()['items']:
            self.assertEqual((item['status'], item['ready'], item['key']), ('unknown', False, ''))
            self.assertIn('cover_key', item)

    def test_yearless_movie_needs_one_exact_id_and_year_even_without_a_poster(self):
        self.add('Secret.Division.749.German.1080p.mkv')
        hit = dict(title='Secret Division 749', year=2024, tmdbId=1033462)
        for results in ([], [dict(hit, title='Secret Division 749 II')], [dict(hit, year=None)],
                        [dict(hit, year=749)], [dict(hit, tmdbId=True)], [dict(hit, id=77)],
                        [hit, dict(hit, tmdbId=41)], [hit, dict(hit, year=2023)], [hit, dict(hit, year=None)]):
            with self.subTest(results=results):
                self.radarr._list.return_value = results
                item, = self.scan()['items']
                self.assertEqual((item['status'], item['ready'], item['external_id']), ('unknown', False, None))
                self.assertIn('cover_key', item)
        self.radarr._list.side_effect = ClientError('private exception')
        item, = self.scan()['items']
        self.assertFalse(item['ready'])
        self.assertNotIn('private', item['reason'])

    def test_yearless_movie_lookup_skips_packs_discs_and_conflicting_names(self):
        name = 'Secret.Division.749.German.1080p-GRP'
        self.add(name + '.mkv', name + '.mp4')
        self.add(name + '.mkv', 'other.iso')
        self.add(name + '.mkv', label='Another.Movie.German.1080p-GRP')
        self.add('grp-xzq-1080p.mp4', label=name)
        self.add(name.replace('1080p', '720p') + '.mkv', label=name)
        self.add(name + '.mkv', label=name.replace('1080p', '4K'))
        for item in self.scan()['items']:
            self.assertFalse(item['ready'])
        self.radarr._list.assert_not_called()

    def test_single_movies_with_scene_names_require_the_full_radarr_title(self):
        examples = [
            ('4.Koenige.German.AC3.1080p.WebHD.h264-EXaMPLE',
             '4.Koenige.German.AC3.1080p.WebHD.h264-EXaMPLE.mkv', '4 Könige', 2015),
            ('Die.Spur.des.Bernsteinzimmers.German.1992.DVDRiP.x264.iNTERNAL-AbC',
             'abc-b3rnsteinz1mmer-x264.mkv', 'Die Spur des Bernsteinzimmers', 1992),
            ('Dracula.Die.wahre.Geschichte.2026.GERMAN.DOKU.1080p.WEB.h264-MOCK',
             'mock-draculadwg2026-1080p.mkv', 'Dracula – Die wahre Geschichte', 2026),
            ('Maedelsabend.Nuechtern.zu.schuechtern.German.DL.1080p.BluRay.x264-SamPleTeam',
             'sam-maedelsabend-1080p.mkv', 'Mädelsabend – Nüchtern zu schüchtern!', 2014),
            ('Rohbau.2023.GERMAN.720p.WEB.h264-demHD', 'demhd-rohbau-web-720p.mkv', 'Rohbau', 2023),
            ('Sightseers.German.DL.1080p.BluRay.x264-ABC', 'abc-sightseers-1080p.mkv', 'Sightseers', 2012),
            ('The.International.German.DL.1080p.BluRay.x264-DEMOBAND',
             'dmd-the.international-1080p.mkv', 'The International', 2009),
            ('', 'traeume_leben_weiter_1080p-demo.mkv', 'Träume leben weiter', 2020),
        ]
        for folder, filename, _, _ in examples:
            self.add(f'{folder}/{filename}' if folder else filename)
        # A poster or a year in a folder alone cannot authorize any of these.
        for item in self.scan()['items']:
            self.assertFalse(item['ready'])
            self.assertIn('cover_key', item)
        self.radarr._list.return_value = [
            dict(title=f'Original {i}', year=year, tmdbId=i, translations=[dict(title=title)])
            for i, (_, _, title, year) in enumerate(examples, 1)
        ]
        for i, (item, (_, filename, title, year)) in enumerate(zip(self.scan()['items'], examples, strict=True), 1):
            with self.subTest(filename=filename):
                self.assertEqual((item['status'], item['ready']), ('unlisted', True), item['reason'])
                self.assertEqual((item['display_title'], item['year'], item['external_id']), (title, year, i))
                self.assertTrue(item['inferred_movie'])
                self.assertNotIn('cover_key', item)

    def test_scene_lookup_rejects_unconfirmed_words_years_groups_and_formats(self):
        self.add('Dracula.Die.wahre.Geschichte.2026.GERMAN.1080p-MOCK/mock-draculadwg2025-1080p.mkv')
        self.add('Dracula.Die.wahre.Geschichte.2026.GERMAN.1080p-MOCK/mock-draculadw2026-1080p.mkv')
        self.add('Dracula.Die.wahre.Geschichte.II.2026.GERMAN.1080p-MOCK/mock-draculadwgi2026-1080p.mkv')
        self.add('Die.Spur.des.Bernsteinzimmers.German.1992.DVDRiP.x265-AbC/abc-b3rnsteinz1mmer-x264.mkv')
        self.add('Rohbau.2023.GERMAN.720p.BluRay-demHD/demhd-rohbau-web-720p.mkv')
        self.add('Rohbau.2023.GERMAN.720p.WEB-demHD/demhd-rohbau-web-1080p.mkv')
        self.add('The.Good.German.2006.720p.WEB-GRP/grp-the.good-web-720p.mkv')
        self.add('Operation.Gold.Rush.German.1080p-GRP/grp-operation-1080p.mkv',
                 label='Operation.Other.Movie.German.1080p-GRP')
        self.add('grp-operation-1080p.mkv', label='Operation.Gold.Rush.German.1080p-GRP')
        self.add('The.International.German.DL.1080p-DEMOBAND/dmd-international-1080p.mkv')
        self.add('Sightseers.German.1080p-ABC/abc-sightseers-720p.mp4')
        self.add('Sightseers.German.1080p-ABC/other-sightseers-1080p.mkv')
        self.add('Sightseers.German.1080p-ABC/abc-sightseers-1080p.mkv', 'other.mp4')
        self.add('Maedelsabend.Teil.2.German.1080p-SamPleTeam/sam-maedelsabend-1080p.mkv')
        for item in self.scan()['items']:
            self.assertFalse(item['ready'], item['relative_path'])
        self.radarr._list.assert_not_called()

    def test_scene_lookup_keeps_release_year_and_rejects_remakes(self):
        folder = 'Rohbau.2023.GERMAN.720p.WEB.h264-demHD'
        self.add(f'{folder}/demhd-rohbau-web-720p.mp4')
        hit = dict(title='Rohbau', year=2023, tmdbId=123)
        other = dict(hit, year=2020, tmdbId=456)
        for rows in ([other], [hit, other], [dict(hit, title='Rohbau II')]):
            self.radarr._list.return_value = rows
            item, = self.scan()['items']
            self.assertEqual((item['year'], item['ready'], item['external_id']), (2023, False, None))
        film = self.movie('Rohbau', year=2023)
        self.radarr._list.return_value = [film]
        item, = self.scan()['items']
        self.assertEqual((item['status'], item['arr_id']), ('missing', film['id']))

    def test_scene_alternate_year_requires_explicit_radarr_confirmation(self):
        release = 'Rohbau.2023.GERMAN.720p.WEB.h264-demHD'
        self.add(f'{release}/demhd-rohbau-web-720p.mkv')
        row = dict(title='Rohbau', year=2024, tmdbId=1181546, imdbId='tt18966112')
        for secondary in (None, 2022, '2023', 2023.0):
            self.radarr._list.return_value = [dict(row, secondaryYear=secondary)]
            item, = self.scan()['items']
            self.assertFalse(item['ready'])
            self.assertIn('2023', item['reason'])
            self.assertIn('2024', item['reason'])
        self.radarr._list.return_value = [dict(row, secondaryYear=2023)]
        item, = self.scan()['items']
        self.assertEqual((item['year'], item['torrent_year'], item['external_id']), (2024, 2023, 1181546))
        self.assertTrue(item['ready'])
        self.assertNotIn('review_movie', item)
        self.radarr._list.return_value.append(dict(row, year=2023, tmdbId=777))
        item, = self.scan()['items']
        self.assertFalse(item['ready'])

    def test_subtitle_proposals_do_not_accept_fragments_sequels_or_competing_films(self):
        self.add('traeume_leben_weiter_1080p-demo.mkv')
        row = dict(title='Träume leben weiter – Die Geschichte von Emilia und Yuna', year=2025, tmdbId=77)
        for rows in ([dict(row, title='Träume leben weiter im Herzen')],
                     [dict(row, title='Träume leben weiter – Teil zwei')],
                     [dict(row, title='Träume leben weiter: Kapitel IV')],
                     [dict(row, title='Träume leben weiter – Noch mehr 2')],
                     [dict(row, title='Andere Träume leben weiter – Die Geschichte von Emilia und Yuna')],
                     [dict(row, year=None)], [dict(row, tmdbId=None)],
                     [row, dict(row, title='Träume leben weiter: Eine andere Geschichte', tmdbId=78)],
                     [row, dict(row, title='Träume leben weiter', tmdbId=78)]):
            self.radarr._list.return_value = rows
            item, = self.scan()['items']
            self.assertFalse(item['ready'], rows)
            self.assertNotIn('review_movie', item)
        self.add('Das.Biest.German.1080p.mp4')
        self.add('Traeume.leben.weiter.German.1080p-GRP/grp-traeume.leben.weiter-1080p.mkv')
        self.radarr._list.return_value = [row, dict(row, title='Das Biest – The Bat', tmdbId=78)]
        suggested, short, abbreviated = self.scan()['items']
        self.assertTrue(suggested['review_movie'])
        self.assertFalse(short['ready'])
        self.assertFalse(abbreviated['ready'])

    def test_yearless_german_spellings_must_agree_across_queries_and_library(self):
        self.add('traeume_leben_weiter_1080p-demo.mkv')
        film = dict(title='Träume leben weiter', tmdbId=77, year=2020)
        for first, second, ready in (([], [film], True), ([film], [film], True),
                                     ([film], [dict(film, tmdbId=78)], False),
                                     ([film], [dict(film, year=1990)], False),
                                     ([film], ClientError('lookup failed'), False)):
            self.radarr._list.side_effect = [first, second]
            item, = self.scan()['items']
            self.assertEqual(item['ready'], ready)
            self.assertEqual([call.kwargs['params']['term'] for call in self.radarr._list.call_args_list[-2:]],
                             ['traeume leben weiter', 'träume leben weiter'])
        self.movie('Träume leben weiter', year=2020)
        self.radarr._list.side_effect = [[], [film]]
        item, = self.scan()['items']
        self.assertFalse(item['ready'])
        self.assertIsNone(item['external_id'])

    def test_yearless_movie_cannot_use_a_conflicting_nfo_or_break_a_tie_with_it(self):
        video = 'Secret.Division.749.German.1080p.mkv'
        self.add(video, 'info.nfo', content=b'https://www.themoviedb.org/movie/1234')
        hit = dict(title='Secret Division 749', year=2024, tmdbId=1033462)
        self.radarr._list.return_value = [hit]
        item, = self.scan()['items']
        self.assertIn('NFO', item['reason'])
        self.assertFalse(item['ready'])
        self.radarr._list.return_value.append(dict(hit, tmdbId=1234, year=1990))
        item, = self.scan()['items']
        self.assertIsNone(item['external_id'])
        self.assertFalse(item['ready'])

    def test_movie_release_group_prefix_is_not_part_of_the_radarr_title(self):
        release = 'Black.November.2012.German.DL.1080p.WEB.H264-DEMoCASE'
        name = f'{release}/democase-black.november.2012-1080p.mkv'
        self.add(name)
        self.add('Black.November.2012.720p.mkv', category='B')
        result = self.scan()
        item, other = result['items']
        self.assertEqual((item['title'], item['year'], item['resolution']), ('Black November', 2012, '1080p'))
        self.assertEqual((item['relative_path'], item['torrent']), (name, release))
        self.assertEqual(item['key'], other['key'])
        self.assertEqual(vault.summarize(result)['stats']['movies']['total'], 1)

        self.movie('Black November', year=2012)
        self.movie('Black November', year=1990)
        matched, = self.scan(('A',))['items']
        self.assertEqual((matched['status'], matched['arr_id']), ('missing', 1))

    def test_movie_group_requires_matching_release_and_preserves_title_hyphens(self):
        self.add('grp-spider-man.2002-1080p.mkv', label='Spider-Man.2002.1080p-GRP')
        self.add('Spider-Man.2002.mkv', label='Man.2002.1080p-OTHER')
        self.add('Kick-Ass.2010.mkv', label='Another.Film.2010.1080p-KICK')
        self.add('Example.2020.1080p-GRP/grp-example.1990-1080p.mkv')
        rows = self.scan()['items']
        self.assertEqual([i['title'] for i in rows[:3]], ['Spider-Man', 'Spider-Man', 'Kick-Ass'])
        self.assertEqual(rows[3]['status'], 'unknown')
        self.assertFalse(rows[3]['ready'])

    def test_scene_stem_can_omit_an_article_only_with_consistent_release_hints(self):
        self.movie('Beyond the Sea', year=2024)
        self.add('Beyond.The.Sea.2024.1080p-GRP/grp-beyondsea.2024-avc.mkv')
        self.add('Beyond.The.Sea.2024.1080p-OTHER/grp-beyondsea.2024-avc.mkv')
        self.add('Beyond.Theatre.Sea.2024.1080p-GRP/grp-beyondsea.2024-avc.mkv')
        self.add('The.Sea.2024.1080p-GRP/grp-sea.2024-avc.mkv')
        self.add('Beyond.The.Sea.2024.1080p-GRP/grp-beyondsea.1999-avc.mkv')
        self.add('Beyond.The.Sea.2024.720p-GRP/grp-beyondsea.2024-avc.mkv', label='The.Beyond.Sea.2024-GRP')
        rows = self.scan()['items']
        self.assertEqual((rows[0]['title'], rows[0]['arr_id']), ('Beyond the Sea', 1))
        self.assertEqual([i['status'] for i in rows[1:]], ['unlisted'] * 3 + ['unknown'] * 2)

    def test_group_before_underscore_needs_confirmation_by_release(self):
        self.add('Wovon.Traeumt.Das.Internet.2016.1080p-DTP/dtp_wovon.traeumt.das.internet.1080p.mkv')
        self.add('My_Story.2024.1080p.mkv')
        first, second = self.scan()['items']
        self.assertEqual((first['title'], first['year']), ('Wovon Traeumt Das Internet', 2016))
        self.assertEqual(second['title'], 'My Story')

    def test_short_movie_stems_use_the_full_release_title_and_preserve_sources(self):
        examples = [
            ('Bademeister.Report.1973.GERMAN.1080P.BLURAY.X264-DEMOGROUP',
             'demogroup-bademeisterreport-1080-de.mkv', 'Bademeister Report', 1973),
            ('Das.Biest.1959.German.DL.720p.BluRay.x264-DX', 'dx-dasbiest-720p.mkv', 'Das Biest', 1959),
            ('Detektiv.Conan.Film.08.Der.Magier.mit.den.Silberschwingen.2004.ANIME.German.DL.1080p.BluRay.AVC-eXMP',
             'exmp-conan08-avc.mkv', 'Detektiv Conan Film 08 Der Magier mit den Silberschwingen', 2004),
            ('20.Funerals.2004.German.DL.1080p.BluRay.AVC-DeMoOne', 'dem-20.funerals.2004.avc.mkv',
             '20 Funerals', 2004),
            ('Elser.Er.haette.die.Welt.veraendert.2015.German.1080p.BluRay.x264-EXAMPLESET',
             'exampleset-elerhadiweve_1080p.mkv', 'Elser Er haette die Welt veraendert', 2015),
            ('ExitUs.Play.it.Backwards.2015.German.DTS.720p.BluRay.x264-FICTIVE',
             'fictive-exitus.720p.mkv', 'ExitUs Play it Backwards', 2015),
            ('Maedelsabend.Nuechtern.zu.schuechtern.German.DL.1080p.BluRay.x264-SamPleTeam',
             'sam-maedelsabend-1080p.mkv', 'Maedelsabend Nuechtern zu schuechtern', None),
        ]
        for folder, filename, _, _ in examples:
            self.add(f'{folder}/{filename}')
        for item, (folder, filename, title, year) in zip(self.scan()['items'], examples, strict=True):
            with self.subTest(filename=filename):
                self.assertEqual((item['title'], item['year']), (title, year))
                self.assertEqual((item['relative_path'], item['torrent']), (f'{folder}/{filename}', folder))
                if year:
                    self.assertEqual((item['status'], item['ready']), ('unlisted', True))
                else:
                    self.assertEqual((item['status'], item['ready'], item['key']), ('unknown', False, ''))
                    self.assertTrue(item['cover_key'])

    def test_single_movie_scene_abbreviations_use_the_release_title_for_radarr(self):
        examples = [
            ('Cut.Bank.Kleine.Morde.unter.Nachbarn.2014.German.DL.1080p.BluRay.x264.iNTERNAL-DemoSet',
             'ds-cut.bank.kleine.morde.unter.nachbarn.1080p.mkv', 'Cut Bank Kleine Morde unter Nachbarn', 2014),
            ('All.Inclusive.Willkommen.im.Luxus.2025.German.DL.1080p.BluRay.x264-DX',
             'dx-allincwilluxus-1080p.mkv', 'All Inclusive Willkommen im Luxus', 2025),
            ('Dracula.und.seine.Opfer.1969.German.DL.1080p.BluRay.x264-DM3O',
             'dm3o-draculasopfer-1080p.mkv', 'Dracula und seine Opfer', 1969),
            ('Land.der.Pharaonen.1955.Alternative.Widescreen.Fassung.German.720p.BluRay.x264-DM3O',
             'dm3o-pharaonen-ws-720p.mkv', 'Land der Pharaonen', 1955),
            ('Dein.Schicksal.in.meiner.Hand.1957.German.720p.BluRay.x264-DM3O',
             'dm3o-schicksalmeinerhand.1957-720p.mkv', 'Dein Schicksal in meiner Hand', 1957),
            ('Sofia.The.Possession.2024.German.1080p.BluRay.x264-DM3O',
             'dm3o-sofia.2024-1080p.mkv', 'Sofia The Possession', 2024),
            ('Der.gelbe.Strom.1955.German.720p.BluRay.x264-DM3O',
             'dm3o-strom-720p.mkv', 'Der gelbe Strom', 1955),
            ('Der.Triumph.des.Musketiers.1964.German.720p.BluRay.x264-DM3O',
             'dm3o-triumphmusketiers.1964-720p.mkv', 'Der Triumph des Musketiers', 1964),
        ]
        for folder, filename, _, _ in examples:
            self.add(f'{folder}/{filename}', f'{folder}/info.nfo', f'{folder}/Sample/sample.mkv')
        result = self.scan()['items']
        for item, (folder, filename, title, year) in zip(result, examples, strict=True):
            with self.subTest(filename=filename):
                self.assertEqual((item['title'], item['year']), (title, year))
                self.assertEqual((item['relative_path'], item['torrent']), (f'{folder}/{filename}', folder))
                self.assertEqual((item['status'], item['ready']), ('unlisted', True))
                self.movie(title, year=year)
        self.assertEqual([row['arr_id'] for row in self.scan()['items']], list(range(1, len(examples) + 1)))

    def test_three_letter_scene_codes_use_the_dated_qbit_release(self):
        examples = [
            ('The.Raven.2012.German.DL.1080p.BluRay.x264-EXAMPLE',
             'exe-raven.1080p.mkv', 'The Raven', 2012),
            ('Cabin.Fever.The.New.Outbreak.2016.German.DL.1080p.BluRay.x264-DEMOSET',
             'dem-cabin.fever.1080p.mkv', 'Cabin Fever The New Outbreak', 2016),
            ('Haensel.und.Gretel.1987.German.DL.1080p.BluRay.x264-MOCKX',
             'mox-hanselgretel1987-1080p.mkv', 'Haensel und Gretel', 1987),
            ('Mord.nach.Mass.1972.German.DL.1080p.BluRay.x264-MOCKX',
             'mox-mordmass.1972-1080p.mkv', 'Mord nach Mass', 1972),
        ]
        for folder, filename, _, _ in examples:
            self.add(f'{folder}/{filename}', f'{folder}/info.nfo')
        for row, (folder, filename, title, year) in zip(self.scan()['items'], examples, strict=True):
            with self.subTest(filename=filename):
                self.assertEqual((row['title'], row['year']), (title, year))
                self.assertEqual((row['status'], row['ready']), ('unlisted', True))
                self.assertEqual((row['relative_path'], row['torrent']), (f'{folder}/{filename}', folder))
                self.movie(title.replace('Haensel', 'Hänsel').replace('Mass', 'Maß'), year=year)
        self.assertEqual([row['arr_id'] for row in self.scan()['items']], [1, 2, 3, 4])

    def test_joined_scene_words_with_a_year_can_omit_but_not_contradict_the_resolution(self):
        label = 'Mord.nach.Mass.1972.German.DL.1080p.BluRay.x264-MOCKX'
        self.add('mox-mordmass-1972.mp4', label=label)
        self.add('mox-mordmass.1972.4K.mkv', label=label)
        self.add('mox-mordmass.1972.720p.mkv', label=label)
        first, *conflicts = self.scan()['items']
        self.assertEqual((first['title'], first['year'], first['ready']), ('Mord nach Mass', 1972, True))
        for row in conflicts:
            self.assertEqual((row['status'], row['ready'], row['key']), ('unknown', False, ''))
            self.assertIn('Auflösungen', row['reason'])

    def test_three_letter_scene_codes_require_consistent_title_group_and_release(self):
        label = 'Haensel.und.Gretel.1987.German.1080p-MOCKX'
        name = 'mox-hanselgretel1987-1080p.MP4'
        self.add(name, label=label)
        self.add(name.replace('1987', '1986'), label=label)
        self.add(name.replace('1080p', '720p'), label=label)
        self.add(name, label=label.replace('MOCKX', 'MOCKZ'))
        self.add(name, label=label.replace('Gretel', 'Peter'))
        self.add(name, 'second.mkv', label=label)
        self.add(f'Other.1987.German.1080p-MOCKX/{name}', label=label)
        self.add('dem-cabin.fever.1080p.mkv', label='Cabin.Fever.The.Outbreak.II.2016.1080p-DEMOSET')
        self.add('exe-raven.2011.1080p.mkv', label='The.Raven.2012.1080p-EXAMPLE')
        first, *others = self.scan()['items']
        self.assertEqual((first['title'], first['year'], first['ready']), ('Haensel und Gretel', 1987, True))
        for row in others:
            with self.subTest(name=row['relative_path'], label=row['torrent']):
                self.assertEqual((row['status'], row['ready'], row['key']), ('unknown', False, ''))

    def test_abbreviated_movie_uses_torrent_title_with_or_without_a_release_folder(self):
        release = 'Vier.Faeuste.Hart.wie.Diamanten.1976.German.720p.WEB.h264-DEMOHiLL'
        self.add('demo-vier_diamanten_720p.mkv', label=release)
        self.add('Stille.Wege.im.Winter.2022.German.1080p-GRP/grp-stille.winter.1080p.mkv')
        self.movie('Vier Fäuste – Hart wie Diamanten', year=1976)
        first, second = self.scan()['items']
        self.assertEqual((first['arr_id'], first['year'], first['status']), (1, 1976, 'missing'))
        self.assertEqual((second['title'], second['year']), ('Stille Wege im Winter', 2022))

    def test_movie_boundary_words_require_consistent_single_release(self):
        folder = 'Stille.Wege.im.Winter.2022.German.1080p-GROUP'
        source = f'{folder}/grou-stille_winter_1080p.mkv'
        self.add(source, label='Stille.Nacht.im.Winter.2022.German.1080p-GROUP')
        self.add(source, f'{folder}/extra.mp4')
        self.add(source.replace('_1080p', '_720p'))
        self.add(source.replace('grou-', 'team-'))
        self.add(source.replace('stille_winter', 'still_winter'))
        self.add(source.replace('stille_winter', 'winter_stille'))
        self.add(source.replace('Wege.', 'Wege.II.'))
        self.add(source.replace('Wege.', 'Wege.2.'))
        self.add(source.replace('_1080p', '_1990_1080p'))
        for item in self.scan()['items']:
            with self.subTest(path=item['relative_path']):
                self.assertEqual((item['status'], item['ready'], item['key']), ('unknown', False, ''))

    def test_library_movie_can_confirm_two_translated_titles_of_a_dated_release(self):
        name = 'Der.blaue.Himmel.-.Blue.Skies.-.Il.cielo.blu.2020.German.1080p-DEMO'
        self.add('feature.mp4', label=name)
        movie = self.movie('Blue Skies')
        movie['originalTitle'] = 'Il cielo blu'
        item, = self.scan()['items']
        self.assertEqual((item['arr_id'], item['status']), (movie['id'], 'missing'))
        self.movie('Der blaue Himmel')
        item, = self.scan()['items']
        self.assertEqual(item['status'], 'unknown')
        self.assertFalse(item['ready'])

    def test_qbit_name_has_priority_over_matching_filenames_and_release_folders(self):
        self.add('nordlicht.2022.mkv', label='Nord.Licht.2022.German.1080p-GRP')
        self.add('nordlicht.s02e01.mkv', label='Nord.Licht.S02.German.1080p-GRP')
        self.add('nordlicht.s02e02.mkv', label='Nord.Licht.S03.German.1080p-GRP')
        self.add('WestWind.S02E01/ww-s02e01.mkv', label='West.Wind.S02.1080p-GRP')
        self.add('Unknown.1080p.mkv', label='Film.Sammlung.2021.1080p-GRP')
        rows = self.scan()['items']
        self.assertEqual([row['title'] for row in rows[:2]], ['Nord Licht', 'Nord Licht'])
        self.assertEqual(rows[2]['status'], 'unknown')
        self.assertEqual(rows[3]['title'], 'West Wind')
        self.assertFalse(rows[4]['ready'])

    def test_qbit_title_can_supply_artwork_for_an_unknown_short_name_without_enabling_transfer(self):
        release = 'Lichter.der.Nacht.2020.German.1080p-GRP'
        self.add(f'{release}/grp-xzq-1080p.mp4')
        self.add('grp-xzq-720p.mkv', label=release)
        first, mismatch = self.scan()['items']
        self.assertEqual((first['title'], first['year']), ('Lichter der Nacht', 2020))
        self.assertTrue(first['cover_key'])
        self.assertNotEqual(first['cover_key'], mismatch['cover_key'])
        for item in (first, mismatch):
            self.assertEqual((item['status'], item['ready'], item['key']), ('unknown', False, ''))

    def test_single_movie_can_omit_a_leading_article_with_matching_group_and_resolution(self):
        release = 'El.Gringo.2012.German.DL.1080p.BluRay.x264-MOCK'
        name = f'{release}/mock-gringo-1080p.mkv'
        self.add(name)
        self.add('Der.Schatten.2022.German.720p-GRP/grp-schatten-720p.mkv')
        self.add(name.replace('El.', 'Young.'))
        self.add(name.replace('-MOCK', '-MOCKTEAM'))
        self.add(name.replace('gringo-1080p', 'gringo-720p'))
        self.add(name, f'{release}/other.mp4')
        self.add(name.replace('gringo-1080p', 'gringo.1999-1080p'))
        first, second, *ambiguous = self.scan()['items']
        self.assertEqual((first['title'], first['year'], first['relative_path']), ('El Gringo', 2012, name))
        self.assertEqual((second['title'], second['year']), ('Der Schatten', 2022))
        self.assertTrue(all(row['status'] == 'unknown' and not row['ready'] for row in ambiguous))

    def test_single_letter_group_and_full_movie_initials_use_the_qbit_name(self):
        release = 'Das.Geheimnis.von.Kells.2009.German.DL.1080p.BluRay.x264-GDEMO'
        source = f'{release}/g-dgvk-1080p.mkv'
        self.add(source)
        self.add('G-DGVK-1080p.MP4', label=release)
        rows = self.scan()['items']
        self.assertEqual([row['relative_path'] for row in rows], [source, 'G-DGVK-1080p.MP4'])
        for row in rows:
            self.assertEqual((row['title'], row['year'], row['status']), ('Das Geheimnis von Kells', 2009, 'unlisted'))
        self.movie('Das Geheimnis von Kells', year=2009)
        self.assertEqual({row['key'] for row in self.scan()['items']}, {'radarr:1'})

    def test_movie_initials_do_not_override_conflicts_or_imply_a_sequel(self):
        release = 'Das.Geheimnis.von.Kells.2009.German.DL.1080p.BluRay.x264-GDEMO'
        source = f'{release}/g-dgvk-1080p.mkv'
        self.add(source.replace('g-dgvk', 'x-dgvk'))
        self.add(source.replace('g-dgvk', 'g-dgkv'))
        self.add(source.replace('-1080p', '-720p'))
        self.add(source.replace('-1080p', '.2011-1080p'))
        self.add(source.replace('Kells.2009', 'Kells.II.2009').replace('dgvk', 'dgvki'))
        self.add(source.replace('Kells.2009', 'Kells.2.2009'))
        self.add(source, label=release.replace('Kells', 'Kiel'))
        self.add(source, f'{release}/extra.mp4')
        self.add('g-dgvk-1080p.mp4', label=release.replace('2009.', ''))
        for row in self.scan()['items']:
            with self.subTest(path=row['relative_path']):
                self.assertEqual((row['status'], row['ready'], row['key']), ('unknown', False, ''))

    def test_single_word_needs_consistent_release_and_no_competing_video(self):
        folder = 'Der.gelbe.Strom.1955.German.720p.BluRay.x264-DM3O'
        source = f'{folder}/dm3o-strom-720p.mkv'
        self.add(source, label='Ein.anderer.Strom.1987.720p-DM3O')
        self.add(source, f'{folder}/other.mp4')
        self.add(source, f'{folder}/other.720p.mkv')
        self.add(source.replace('strom-720p', 'strom-1080p'))
        self.add(source.replace('strom-720p', 'strom-ws-720p'))
        self.add(source.replace('Strom.1955', 'Strom.2.1955'))
        self.add(source.replace('dm3o-', 'other-'))
        self.add(source.replace('strom-720p', 'traum-720p'))
        self.add('Sofia.The.Possession.2024.1080p-DM3O/dm3o-sofia.2023-1080p.mkv')
        self.add('Cut.Bank.Kleine.Morde.2014.1080p-VideoTeam/ds-cut.bank.kleine.morde.1080p.mkv')
        for item in self.scan()['items']:
            with self.subTest(path=item['relative_path']):
                self.assertEqual((item['status'], item['ready'], item['key']), ('unknown', False, ''))

    def test_encoded_word_only_supplies_a_cover_with_matching_release_and_group(self):
        filename = 'abc-b3rnsteinz1mmer-x264.mkv'
        self.add('Das.Bernsteinzimmer.2010.German.1080p-ABC/' + filename)
        self.add('Das.Bernsteinzimmer.2010.German.1080p-OTHER/' + filename)
        self.add('Das.Bernsteinzimmer.2010.German.720p-ABC/' + filename,
                 label='Anderes.Bernsteinzimmer.2011.German.720p-ABC')
        items = self.scan()['items']
        self.assertEqual(items[0]['title'], 'Das Bernsteinzimmer')
        self.assertTrue(items[0]['cover_key'])
        for item in items[1:]:
            self.assertEqual(item['title'], 'abc-b3rnsteinz1mmer')
        for item in items:
            self.assertEqual((item['status'], item['ready'], item['key']), ('unknown', False, ''))

    def test_artwork_hints_for_genitive_scene_word_and_compact_group(self):
        release = 'Die.Spur.des.Bernsteinzimmers.German.1992.DVDRiP.x264.iNTERNAL-AbC'
        filename = 'abc-b3rnsteinz1mmer-x264.mkv'
        self.add(f'{release}/{filename}')
        self.add(f'{release.replace("1992", "2008")}/{filename}')
        self.add('The.International.German.DL.1080p.BluRay.x264-DEMOBAND/dmd-the.international-1080p.mkv')
        self.movie('Die Spur des Bernsteinzimmers', year=1992)
        first, remake, yearless = self.scan()['items']
        self.assertEqual((first['title'], first['year']), ('Die Spur des Bernsteinzimmers', 1992))
        self.assertNotEqual(first['cover_key'], remake['cover_key'])
        self.assertEqual((yearless['title'], yearless['year']), ('The International', None))
        for item in (first, remake, yearless):
            self.assertTrue(item['cover_key'])
            self.assertEqual((item['status'], item['ready'], item['key'], item['arr_id']),
                             ('unknown', False, '', None))

    def test_long_movie_stems_and_release_casing(self):
        folder = 'Backduell.um.die.Krone.und.das.Herz.des.Prinzen.2023.German.DL.1080p.WEB.h264-DEMOHILL'
        source = f'{folder}/demo-das_backduell_um_die_krone_1080p.mkv'
        release = 'Die.Liebeshexen.vom.Rio.Cannibale.1980.German.DL.1080p.BluRay.AVC-DEMOHD'
        self.add(source)
        self.add(f'{release}/{release.lower()}.mkv')
        first, second = self.scan()['items']
        self.assertEqual((first['title'], first['year']), ('Backduell um die Krone und das Herz des Prinzen', 2023))
        self.assertEqual((second['title'], second['year']), ('Die Liebeshexen vom Rio Cannibale', 1980))
        self.assertEqual(first['relative_path'], source)
        self.assertEqual((first['status'], second['status']), ('unlisted', 'unlisted'))

    def test_short_movie_fragments_do_not_infer_a_sequel_or_choose_between_releases(self):
        name = 'grp-das_duell_um_die_goldene_krone_1080p.mkv'
        prefix = 'Duell.um.die.goldene.Krone.'
        self.add(prefix + 'Teil.2.2023.German.1080p-GRP/' + name)
        self.add(prefix + 'und.das.Herz.2023.German.1080p-OTHER/' + name)
        self.add(prefix + 'und.das.Herz.2023.German.1080p-GRP/' + name,
                 label=prefix + 'und.die.Welt.2023.German.1080p-GRP')
        self.add('Die.Spur.des.Bernsteinzimmers.German.1992.DVDRiP.x264-ABC/abc-b3rnsteinz1mmer-x264.mkv',
                 label='Die.Spur.des.Bernsteinzimmers.German.1998.DVDRiP.x264-ABC')
        self.add('The.International.German.1080p-DEMOBAND/dmd-International-1080p.mkv')
        rows = self.scan()['items']
        for item in rows:
            self.assertEqual((item['status'], item['ready'], item['key'], item['year']),
                             ('unknown', False, '', None))
        self.assertEqual(rows[3]['title'], 'abc-b3rnsteinz1mmer')
        self.assertEqual(rows[4]['title'], 'dmd-International')

    def test_standalone_movie_keeps_the_whole_title_and_year(self):
        self.add('Attila.Der.Hunne.2001.German.DL.1080p.BluRay.x264-eXMP.mkv')
        row, = self.scan()['items']
        self.assertEqual((row['title'], row['year']), ('Attila Der Hunne', 2001))

    def test_short_movie_stems_require_group_and_title_evidence_without_conflicts(self):
        self.add('20.Funerals.2004.1080p-DeMoOne/de-20.funerals.1080p.mkv')
        self.add('ExitUs.Play.it.Backwards.2015.720p-FICTIVE/fictive-exitu.720p.mkv')
        self.add('ExitUs.Play.it.Backwards.2015.720p-OTHER/fictive-exitus.720p.mkv')
        self.add('20.Funerals.2004.1080p-DeMoOne/dem-20.funerals.1994.avc.mkv')
        self.add('ExitUs.Play.it.Backwards.2015.720p-FICTIVE/fictive-exitus.720p.mkv',
                 label='ExitUs.Another.Story.2015.720p-FICTIVE')
        for item in self.scan()['items']:
            with self.subTest(path=item['relative_path']):
                self.assertEqual((item['status'], item['ready'], item['key']), ('unknown', False, ''))

    def test_packs_double_episode_and_single_sources(self):
        linked = self.add('Show.S01/Show.S01E01E02.1080p.mkv', 'Show.S01/Show.S01E03.1080p.mkv')
        self.add('Show.S01E03.720p.mkv', category='B')
        self.add('Show.S02/Season 02/E01.mkv', category='B')
        self.add('Show.S03E01.mkv', category='B')
        folder = self.shows / 'Show'
        folder.mkdir()
        target = folder / 'S01E01E02.mkv'
        os.link(linked, target)
        self.series.append(dict(id=9, tvdbId=10, title='Show', path=str(folder), qualityProfileId=5,
                                seriesType='anime', year=2019))
        file = dict(id=29, season=1, episodes=[dict(number=n, season=1) for n in (1, 2)],
                    movieFile=dict(path=str(target), size=target.stat().st_size))
        self.sonarr._episodes.return_value = ([file], [dict(number=3, season=1), dict(number=1, season=2)])
        result = self.scan()
        items = result['items']
        self.assertEqual([i['status'] for i in items], ['linked', 'missing', 'missing', 'missing', 'unknown'])
        self.assertEqual([i['pack'] for i in items], [True, True, False, False, False])
        self.assertEqual(items[0]['movie_id'], 29)
        self.assertEqual(items[1]['series_type'], 'anime')
        self.assertEqual(items[0]['episodes'], [1, 2])
        self.assertTrue(all(i['key'] == 'sonarr:9' for i in items[:4]))
        stats = vault.summarize(result)['stats']
        self.assertEqual(stats['series']['total'], 1)
        self.assertEqual(stats['episodes'], dict(total=4, linked=2))
        self.assertEqual(stats['seasons'], dict(total=2, linked=0, partial=1))
        self.assertEqual(vault.summarize(result, 'A')['stats']['episodes'], dict(total=3, linked=2))
        self.assertFalse(self.digests)

    def test_series_count_uses_distinct_show_keys_within_selected_categories(self):
        self.add('Show.2020.S01E01E02.1080p.mkv', 'Show.2020.S02E01.mkv')
        self.add('Show.2020.S01E01.720p.mkv', category='B')
        self.add('Show.1990.S01E01.mkv', category='B')
        self.add('Film.2020.mkv')
        result = self.scan()
        stats = vault.summarize(result)['stats']
        self.assertEqual(stats['series']['total'], 2)
        self.assertEqual(stats['seasons']['total'], 3)
        self.assertEqual(stats['episodes']['total'], 4)
        self.assertEqual(stats['movies']['total'], 1)
        self.assertEqual(vault.summarize(result, 'A')['stats']['series']['total'], 1)
        self.assertEqual(vault.summarize(result, 'B')['stats']['series']['total'], 2)
        self.assertEqual(vault.summarize(result, 'C')['stats']['series']['total'], 0)

    def test_same_episode_in_separate_torrents_last_link_completes_season(self):
        self.add('Show.S01/Show.S01E01.mkv', 'Show.S01/Show.S01E02.mkv')
        self.add('Show.S01E01.mkv', category='B')
        result = self.scan()
        self.assertEqual([i['status'] for i in result['items']], ['unlisted'] * 3)
        result['items'][1]['status'] = result['items'][2]['status'] = 'linked'
        all_stats = vault.summarize(result)['stats']
        self.assertEqual(all_stats['episodes'], dict(total=2, linked=2))
        self.assertEqual(all_stats['seasons'], dict(total=1, linked=1, partial=0))
        self.assertEqual(vault.summarize(result, 'A')['stats']['seasons'], dict(total=1, linked=0, partial=1))

    def test_scene_filenames_use_full_release_title_for_the_whole_pack(self):
        release = 'Lena.Lorenz.S12.GERMAN.1080p.WEB.AVC-4DM'
        names = [f'{release}/Lena.Lorenz.S12E{n:02}.GERMAN.1080p.WEB.AVC-4DM/4dm-ll.web.18p-s12e{n:02}.mkv'
                 for n in range(1, 7)]
        self.add(*names)
        result = self.scan()
        rows = result['items']
        self.assertEqual([row['relative_path'] for row in rows], names)
        self.assertEqual([row['episodes'] for row in rows], [[n] for n in range(1, 7)])
        self.assertTrue(all(row['title'] == 'Lena Lorenz' and row['season'] == 12 and row['pack']
                            and row['resolution'] == '1080p' and row['torrent'] == release for row in rows))
        stats = vault.summarize(result)['stats']
        self.assertEqual([stats[k]['total'] for k in ('series', 'seasons', 'episodes')], [1, 1, 6])

    def test_dotted_group_and_short_show_name_resolve_the_whole_pack(self):
        show = 'Criminal.Intent.Verbrechen.im.Visier'
        release = f'{show}.S10.German.1080p.WebHD.H264-DEX'
        names = [f'{release}/{show}.S10E{n:02}.Episode.German.1080p.WebHD.H264-DEX/'
                 f'dex.criminal.intent.s10e{n:02}-1080p.mkv' for n in range(1, 9)]
        self.add(*names)
        rows = self.scan()['items']
        self.assertEqual([row['relative_path'] for row in rows], names)
        self.assertEqual([row['episodes'] for row in rows], [[n] for n in range(1, 9)])
        self.assertEqual({row['title'] for row in rows}, {'Criminal Intent Verbrechen im Visier'})
        self.assertEqual(len({row['key'] for row in rows}), 1)
        self.assertTrue(all(row['season'] == 10 and row['pack'] for row in rows))
        self.series.append(dict(id=9, tvdbId=10, title='Criminal Intent – Verbrechen im Visier',
                                path=str(self.shows / 'Show')))
        self.sonarr._episodes.return_value = ([], [dict(number=n, season=10) for n in range(1, 9)])
        self.assertEqual({row['key'] for row in self.scan()['items']}, {'sonarr:9'})

    def test_series_group_and_first_name_before_conjunction_identify_a_season_pack(self):
        label = 'Alvinnn.und.die.Chipmunks.S04.German.1080p.Webrip.x264-TVTEST'
        names = [f'{label}/tvtest.alvinnn.s04e{n:02}-1080p.mkv' for n in range(1, 27)]
        self.add(*names)
        rows = self.scan()['items']
        self.assertEqual({row['title'] for row in rows}, {'Alvinnn und die Chipmunks'})
        self.assertEqual([row['episodes'] for row in rows], [[n] for n in range(1, 27)])
        self.assertTrue(all(row['season'] == 4 and row['pack'] for row in rows))
        self.assertEqual(len({row['key'] for row in rows}), 1)

    def test_series_first_name_needs_a_matching_group_conjunction_and_scope(self):
        label = 'Alvinnn.und.die.Chipmunks.S04.German.1080p.Webrip.x264-TVTEST'
        self.add('tvtest_alvinnn_s04e01.mp4', label=label)
        self.add('other.alvinnn.s04e02.mkv', label=label)
        self.add('tvtest.alvinnn.s04e03.mkv', label=label.replace('und.die', 'bei.den'))
        self.add('tvtest.alvinnn.s05e04.mkv', label=label)
        self.add('Other.Series.S04/tvtest.alvinnn.s04e05.mkv', label=label)
        first, group, title, season, conflict = self.scan()['items']
        self.assertEqual(first['title'], 'Alvinnn und die Chipmunks')
        self.assertEqual([group['title'], title['title']], ['other alvinnn', 'tvtest alvinnn'])
        self.assertFalse(season['ready'] or conflict['ready'])

    def test_pack_named_after_first_video_still_checks_conflicting_series_ids(self):
        self.add('Show.S01E01.[tvdbid-456].mp4', 'Show.S01E02.[tvdbid-123].mkv')
        first, second = self.scan()['items']
        self.assertEqual((first['external_id'], first['episodes']), (456, [1]))
        self.assertEqual((second['status'], second['ready']), ('unknown', False))
        self.assertIn('TVDB', second['reason'])

    def test_separated_series_group_needs_matching_title_group_year_and_scope(self):
        label = 'Nord.Licht.Am.Hafen.2020.S02.1080p-GRP'
        self.add('grp_nord_licht_s02e01.mkv', label=label)
        self.add('grp.other.show.s02e02.mkv', label=label)
        self.add('abc.nord.licht.s02e03.mkv', label=label)
        self.add('grp.nord.lich.s02e04.mkv', label=label)
        self.add('grp.nord.licht.s03e05.mkv', label=label)
        self.add('grp.nord.licht.2010.s02e06.mkv', label=label)
        self.add('Other.Series.S02/Grp.Nord.Licht.S02E07.mkv', label=label)
        rows = self.scan()['items']
        self.assertEqual((rows[0]['title'], rows[0]['year']), ('Nord Licht Am Hafen', 2020))
        self.assertEqual([i['title'] for i in rows[1:4]], ['grp other show', 'abc nord licht', 'grp nord lich'])
        self.assertTrue(all(i['status'] == 'unknown' and not i['ready'] for i in rows[4:]))

    def test_abbreviated_episode_matches_sonarr_from_torrent_or_folder(self):
        self.add('grp-nl-s02e01.mkv', label='Nord.Licht.2020.S02.1080p-GRP')
        self.add('Nord.Licht.S02E02/nl-s02e02.mkv', label='Collection')
        self.series.append(dict(id=9, tvdbId=10, title='Nord Licht', year=2020, path=str(self.shows / 'Show')))
        self.sonarr._episodes.return_value = ([], [dict(number=n, season=2) for n in (1, 2)])
        rows = self.scan()['items']
        self.assertEqual([(i['title'], i['key'], i['status']) for i in rows],
                         [('Nord Licht', 'sonarr:9', 'missing')] * 2)

    def test_abbreviations_do_not_override_clear_names_or_resolve_conflicts(self):
        self.add('Collection.S01/Real.Title.S01E01.mkv')
        self.add('Show.S01/Other.S01E01/abc.web.18p-s01e01.mkv')
        self.add('abc.web.18p-s01e02.mkv', label='Other.S02.1080p')
        self.add('abc.web.18p-s01e03.mkv', label='Other.S01E04.1080p')
        self.add('Show.2010.S01/Show.2020.S01E01/abc.web.18p-s01e01.mkv')
        rows = self.scan()['items']
        self.assertEqual(rows[0]['title'], 'Real Title')
        self.assertTrue(all(i['status'] == 'unknown' and not i['ready'] for i in rows[1:]))

    def test_nested_episodes_ranges_and_conflicting_or_incomplete_scopes(self):
        self.add('Series.Name/Season 1/E03.mkv')
        self.add('Series.Name.S01-S03/S02/Series.Name.S02E02-04.mkv')
        self.add('Series.Name.S01/Series.Name.S02E02.mkv')
        self.add('Movie.2020/Movie.CD1.mkv', 'Movie.2020/Movie.CD2.mkv')
        rows = self.scan()['items']
        self.assertEqual((rows[0]['title'], rows[0]['season'], rows[0]['episodes']), ('Series Name', 1, [3]))
        self.assertEqual((rows[1]['season'], rows[1]['episodes']), (2, [2, 3, 4]))
        self.assertEqual(rows[1]['key'], rows[0]['key'])
        self.assertEqual([i['status'] for i in rows[2:]], ['unknown'] * 3)

    def test_copy_with_additional_links_is_not_ready(self):
        self.add('A.Film.2020.mkv')
        movie = self.movie('A Film', content=b'video')
        os.link(movie['movieFile']['path'], self.movies / 'additional.mkv')
        item = self.scan()['items'][0]
        self.assertEqual(item['status'], 'copy')
        self.assertFalse(item['ready'])

    def test_sonarr_unconfirmed_episode_does_not_count_or_become_a_new_show(self):
        self.add('Show.S01E01.mkv')
        self.series.append(dict(id=9, tvdbId=10, title='Show', path=str(self.shows / 'Show')))
        self.sonarr._episodes.side_effect = ClientError('sensitive')
        result = self.scan()
        item = result['items'][0]
        self.assertEqual((item['status'], item['ready']), ('unknown', False))
        self.assertEqual(vault.summarize(result)['stats']['series']['total'], 0)
        self.assertEqual(vault.summarize(result)['stats']['episodes']['total'], 0)
        self.assertNotIn('sensitive', json.dumps(result))
        self.assertTrue(result['warnings'])

    def test_disc_counts_do_not_trigger_library_or_sha_checks(self):
        self.add('Disc.2160p.iso', 'Film.1080p/BDMV/index.bdmv', 'Film.1080p/BDMV/STREAM/001.m2ts',
                 'Film.1080p/BDMV/Extra.2020.mkv', 'Film.UHD/BDMV/STREAM/001.m2ts',
                 'Old/VIDEO_TS/VIDEO_TS.IFO', 'Old/VIDEO_TS/001.VOB', 'Unknown/BDMV/index.bdmv',
                 label='Mixed')
        self.add('Disc.2160p.iso', category='B')
        result = self.scan()
        self.assertFalse(result['items'])
        report = vault.summarize(result)
        self.assertEqual(report['stats']['torrents'], dict(total=2, recognized=2, unknown=0, skipped=0, error=0))
        self.assertEqual([len(t['discs']) for t in report['torrents']], [5, 1])
        self.assertEqual(report['torrents'][1]['discs'], [dict(path=str(self.torrents / 'Disc.2160p.iso'), kind='iso')])
        self.assertEqual(report['stats']['discs'], dict(iso=1, bluray=1, uhd=1, dvd=1, unknown=1))
        self.assertEqual([{k: row[k] for k in ('path', 'kind', 'categories')} for row in report['discs']], [
            dict(path=str(self.torrents / 'Disc.2160p.iso'), kind='iso', categories=['A', 'B']),
            dict(path=str(self.torrents / 'Film.1080p/BDMV'), kind='bluray', categories=['A']),
            dict(path=str(self.torrents / 'Film.UHD/BDMV'), kind='uhd', categories=['A']),
            dict(path=str(self.torrents / 'Old/VIDEO_TS'), kind='dvd', categories=['A']),
            dict(path=str(self.torrents / 'Unknown/BDMV'), kind='unknown', categories=['A']),
        ])
        self.assertEqual([row.get('title') for row in report['discs']], [None, 'Film', 'Film', 'Old', None])
        self.assertEqual(report['discs'][1]['cover_key'], report['discs'][2]['cover_key'])
        self.assertEqual([row.get('resolution') for row in report['discs']], ['2160p', '1080p', '2160p', None, None])
        scoped = vault.summarize(result, 'B')
        self.assertEqual(scoped['stats']['discs']['iso'], 1)
        self.assertEqual(scoped['discs'], [dict(path=str(self.torrents / 'Disc.2160p.iso'), kind='iso',
                                                categories=['B'], resolution='2160p', torrent_name='Disc.2160p.iso')])
        self.radarr.movies.assert_not_called()
        self.sonarr._list.assert_not_called()
        self.assertFalse(self.digests)

    def test_disc_filters_deduplicate_roots_and_resolve_conflicts_in_scope(self):
        root = str(self.torrents / 'Film/BDMV')
        result = dict(items=[], discs=[
            dict(category='B', path=root, kind='uhd'),
            dict(category='A', path=root, kind='bluray'),
            dict(category='A', path=root, kind='bluray'),
        ])
        snapshot = json.dumps(result)
        report = vault.summarize(result)
        self.assertEqual(report['stats']['discs'], dict(iso=0, bluray=0, uhd=0, dvd=0, unknown=1))
        self.assertEqual(report['discs'], [dict(path=root, kind='unknown', categories=['A', 'B'])])
        self.assertEqual(vault.summarize(result, 'A')['discs'], [dict(path=root, kind='bluray', categories=['A'])])
        self.assertFalse(vault.summarize(result, 'C')['discs'])
        self.assertEqual(json.dumps(result), snapshot)

    def test_mixed_disc_and_mkv_release(self):
        self.add('Film.2020/BDMV/index.bdmv', 'Film.2020/Film.2020.mkv', 'Film.2020/sample.mkv')
        result = self.scan()
        self.assertEqual(len(result['discs']), 1)
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['status'], 'unlisted')
        self.assertNotEqual(result['discs'][0]['cover_key'], result['items'][0]['key'])

    def test_disc_name_conflicts_are_scoped_to_the_selected_categories(self):
        self.add('disc.iso', label='First.Movie.1998.DVD9')
        self.add('disc.iso', label='Other.Movie.2010.DVD5', category='B')
        snapshot = self.scan()
        disc, = vault.summarize(snapshot)['discs']
        self.assertEqual(disc['categories'], ['A', 'B'])
        self.assertNotIn('cover_key', disc)
        self.assertNotIn('torrent_name', disc)
        self.assertEqual(vault.summarize(snapshot, 'B')['discs'][0]['title'], 'Other Movie')

    def test_partial_failure_does_not_invent_new_titles(self):
        self.add('Film.2020.mkv')
        self.add('Show.S02E01.mkv')
        self.radarr.movies.side_effect = ClientError('sensitive')
        result = self.scan(['A', 'Missing'])
        self.assertEqual([i['status'] for i in result['items']], ['unknown', 'unlisted'])
        self.assertFalse(result['items'][0]['ready'])
        self.assertNotIn('sensitive', json.dumps(result))
        self.assertEqual(len(result['warnings']), 2)
        self.radarr.close.assert_called_once()
        self.client.close.assert_called_once()

    def test_unstable_missing_and_unsafe_sources_are_never_ready(self):
        self.add('Pending.2020.mkv')
        self.rows[-1]['state'] = 'checkingUP'
        self.add('Missing.2020.mkv').unlink()
        self.add('Old.2020.mkv')
        self.files[self.rows[-1]['hash']][0]['name'] = '../escape.mkv'
        result = self.scan()
        self.assertEqual([i['status'] for i in result['items']], ['unknown', 'unknown'])
        self.assertEqual([t['status'] for t in result['torrents']], ['unknown', 'error', 'error'])
        self.assertFalse(any(i['ready'] for i in result['items']))
        self.assertTrue(result['warnings'])
        self.assertFalse(self.digests)

    def test_cancel_and_empty_selection(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(_Cancelled):
            vault.scan(self.config, self.store, ['A'], self.progress.append, event)
        with self.assertRaises(ClientError):
            self.scan([])
        self.client.login.assert_not_called()
