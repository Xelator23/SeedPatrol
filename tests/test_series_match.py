import copy
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck.clients import ClientError
from linkcheck.scanner import _Cancelled
from linkcheck.series_match import match_scoped_sources, match_series_sources
from linkcheck.torrent_import_plan import _Sources, prepare_import, verify_import_plan
from linkcheck.torrent_meta import parse_torrent
from linkcheck.torrent_verify import verify_candidate
from tests.test_torrent_import_plan import bencode, metainfo


class SeriesMatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd() if os.name == 'nt' else None)
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name)
        self.folder = data / 'series' / 'Nordlicht' / 'S02'
        self.folder.mkdir(parents=True)
        self.save = data / 'torrents' / 'Destination'
        self.save.parent.mkdir()
        self.config = SimpleNamespace(data_root=str(data), series_root=str(data / 'series'),
                                      torrent_root=str(self.save.parent))
        self.cancel = threading.Event()
        self.first = self.episode(3, [3], 'Eisbruch.mkv', b'first')
        self.pair = self.episode(5, [5, 6], 'Treibgut.mkv', b'double')
        self.library = [self.first, self.pair]
        self.path = self.first['movieFile']['path']
        self.pack = [('Release.S02E05-E06.mkv', b'double'), ('Release.S02E03.mkv', b'first')]

    def episode(self, file_id, numbers, name, data):
        video = self.folder / name
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(data)
        return dict(id=file_id, title='Nordlicht', series_id=18, season=2, tvdb_id=25,
                    episodes=[dict(id=100 + n, number=n, season=2, title=f'Folge {n}') for n in numbers],
                    movieFile=dict(id=file_id, path=str(video)), hasFile=True)

    def match(self, files, *, selected=None, path=None, library=None):
        selected = selected or self.first
        return match_series_sources(_Sources(self.config, 'sonarr'), parse_torrent(bencode(metainfo(files))),
                                    selected, self.library if library is None else library,
                                    path or selected['movieFile']['path'], self.cancel)

    def verify(self, files, **kwargs):
        return verify_candidate(self.config, bencode(metainfo(files, **kwargs)), self.first,
                                self.library, self.path, None, self.cancel, series=True)

    def scoped(self, files, season=None, library=None, paths=None, name='Release'):
        scope = {'series_id': 18}
        if season is not None:
            scope['season'] = season
        rows = [dict(row, path=row.get('path', str(self.folder.parent)))
                for row in (self.library if library is None else library)]
        return match_scoped_sources(paths or _Sources(self.config, 'sonarr'),
                                    parse_torrent(bencode(metainfo(files, name=name))), rows, scope, self.cancel)

    def add_season_one(self):
        row = self.episode(9, [3], self.folder.parent / 'S01' / 'Anfang.mkv', b'pilot')
        row['season'] = 1
        row['episodes'][0].update(id=21, season=1)
        self.library.append(row)
        return row

    def test_scoped_match_needs_no_anchor_and_skips_stale_unrelated_files(self):
        Path(self.path).unlink()
        self.first['movieFile']['size'] = 5
        for season in (None, 2):
            for entry in (self.pack[0], ('Unbenannt.mkv', b'double')):
                with self.subTest(season=season, name=entry[0]):
                    paths = _Sources(self.config, 'sonarr')
                    with patch.object(paths, 'source', wraps=paths.source) as inspect:
                        matched, missing = self.scoped([entry], season, paths=paths)
                    self.assertEqual(missing, [])
                    self.assertEqual([f['source'] for f in matched], [self.pair['movieFile']['path']])
                    inspect.assert_called_once_with(Path(self.pair['movieFile']['path']))
        self.first['movieFile'].pop('size')
        self.assertEqual(len(self.scoped([('Unknown.mkv', b'double')])[0]), 1)
        with self.assertRaises(ClientError):
            self.scoped([('Unknown.mkv', b'first')])

    def test_scoped_collection_range_does_not_conflate_seasons(self):
        self.add_season_one()
        videos = [('S02/E03.mkv', b'first'), ('S01/E03.mkv', b'pilot'), ('S01/E03.fr.srt', b'de')]
        for name in ('Show.S01-S02', 'Show.Seasons.1-2', 'Show.Staffeln 1–2'):
            matched, missing = self.scoped(videos, name=name)
            self.assertEqual(matched[0]['relative_path'], name + '/S02/E03.mkv')
            self.assertEqual(len(matched), 2)
            self.assertEqual(len(missing), 1)
        with self.assertRaises(ClientError):
            self.scoped(videos, name='Show.S02-S03')
        with self.assertRaises(ClientError):
            self.scoped([('E03.mkv', b'first')], name='Show.S01-S02')

    def test_multi_season_matches_by_folder_or_tag_and_preserves_order(self):
        previous = self.add_season_one()
        for aliases in (['S02/E03.mkv', 'Season 1/E03.mkv'],
                        ['Show.S02E03.mkv', 'Show.1x03.mkv'],
                        ['Staffel 02/episode.mkv', 'S01/episode.mkv']):
            with self.subTest(aliases=aliases):
                matched, missing = self.scoped([(aliases[0], b'first'), (aliases[1], b'pilot'), self.pack[0]])
                self.assertEqual(missing, [])
                self.assertEqual([f['source'] for f in matched],
                                 [self.path, previous['movieFile']['path'], self.pair['movieFile']['path']])
        self.assertEqual(self.scoped([('E03.mkv', b'pilot')], 1)[0][0]['source'], previous['movieFile']['path'])
        with self.assertRaises(ClientError):
            self.scoped([('E03.mkv', b'pilot')])

    def test_scoped_season_zero_is_explicit(self):
        special = self.add_season_one()
        special['season'] = special['episodes'][0]['season'] = 0
        self.assertEqual(self.scoped([('Show.S00E03.mkv', b'pilot')], 0)[0][0]['source'],
                         special['movieFile']['path'])
        with self.assertRaises(ClientError):
            self.scoped(self.pack, 0)

    def add_special(self):
        row = self.episode(9, [3], self.folder.parent / 'Specials' / 'Bonus.mkv', b'bonus')
        row['season'] = row['episodes'][0]['season'] = 0
        row['episodes'][0]['id'] = 900
        self.library.append(row)
        return row

    def test_explicit_special_and_its_companions_keep_original_paths(self):
        special = self.add_special()
        folder = Path(special['movieFile']['path']).parent
        (folder / 'Bonus.nfo').write_bytes(b'extra')
        (folder / 'Bonus.de.srt').write_bytes(b'de')
        (self.folder / 'Eisbruch.nfo').write_bytes(b'other')
        for token in ('S00E03', '0x03'):
            for season in (2, None):
                with self.subTest(token=token, season=season):
                    base = f'Bonus.Nordlicht.{token}'
                    items = [(base + '.mkv', b'bonus'), (base + '.nfo', b'extra'),
                             ('Subs/' + base + '.de.srt', b'de'), self.pack[1], ('Release.S02E03.nfo', b'other')]
                    files, missing = self.scoped(items, season, name='Nordlicht.S02')
                    self.assertFalse(missing)
                    self.assertEqual([f['relative_path'] for f in files], ['Nordlicht.S02/' + p for p, _ in items])
                    self.assertEqual([Path(f['source']).parent for f in files], [folder] * 3 + [self.folder] * 2)

    def test_special_cannot_override_contradictory_episode_or_regular_season(self):
        self.add_special()
        for path in ('S01/Show.S00E03.mkv', 'S02E03/Show.S00E03.mkv', 'Show.S00E03.S01E03.mkv',
                     'Show.S01E03.mkv', 'Show.S00E04.mkv', 'Show.S00E03.S00E04.mkv'):
            with self.subTest(path=path), self.assertRaises(ClientError):
                self.scoped(self.pack + [(path, b'bonus')], 2, name='Nordlicht.S02')
        with self.assertRaises(ClientError):
            self.scoped([('Show.S00E03.mkv', b'bonus')], 2, name='Nordlicht.S02')
        with self.assertRaises(ClientError):
            self.scoped(self.pack + [('Show.S00E03.mkv', b'bonus')], 2, name='Nordlicht.S01')

    def test_wrong_special_bytes_block_match_even_if_size_and_episode_number_match(self):
        self.add_special()
        library = [dict(row, path=str(self.folder.parent)) for row in self.library]
        saved = [dict(row, path=row['movieFile']['path']) for row in library]
        items = [self.pack[1], ('Show.S00E03.mkv', b'first')]
        result = verify_candidate(self.config, bencode(metainfo(items, name='Show.S02')), library[0],
                                  library, self.path, None, self.cancel, series=True, series_scope=dict(series_id=18, season=2),
                                  selected_ids={self.first['id']}, scanned_series=saved)
        self.assertEqual(result['status'], 'mismatch')
        self.assertNotIn('episode_files', result)
        self.assertEqual(result['diagnostics']['files'][1]['season'], 0)

    def test_foreign_mixed_missing_and_duplicate_episodes_block_scoped_release(self):
        self.add_season_one()
        for season, videos in ((2, [('S01/E03.mkv', b'pilot')]), (1, self.pack),
                               (None, [('S01/Show.S02E03.mkv', b'pilot')]),
                               (None, self.pack + [('Show.S01E04.mkv', b'missing')]),
                               (None, self.pack + [('S02/E03.mkv', b'first')]),
                               (None, self.pack + [('Sample/Trailer.mkv', b'x')]),
                               (None, self.pack + [('S01/E03.srt', b'de')]),
                               (None, self.pack + [('Release.txt', b'info')])):
            with self.subTest(season=season, videos=videos), self.assertRaises(ClientError):
                self.scoped(videos, season)

    def test_other_series_or_invalid_sonarr_root_rejected(self):
        other = self.episode(14, [4], self.folder.parent.parent / 'Andere' / 'E04.mkv', b'alien')
        for row in (dict(self.first, series_id=99), dict(self.first, path=self.config.series_root),
                    dict(self.first, path=str(self.folder.parent / '..' / 'Nordlicht')),
                    dict(self.first, path=str(self.folder.parent / 'Other')),
                    dict(other, path=str(self.folder.parent / 'Andere')), other):
            with self.subTest(row=row), self.assertRaises(ClientError):
                self.scoped([self.pack[1]], library=[self.pair, row])
        self.cancel.set()
        with self.assertRaises(_Cancelled):
            self.scoped(self.pack)

    def test_season_aware_subtitles_and_series_nfo(self):
        self.add_season_one()
        (self.folder.parent / 'Nordlicht.nfo').write_bytes(b'series')
        (self.folder / 'Eisbruch.de.srt').write_bytes(b'zwei')
        (self.folder.parent / 'S01' / 'Anfang.de.srt').write_bytes(b'eins')
        files = [('S02/E03.mkv', b'first'), ('S02/E03.de.srt', b'zwei'), ('Nordlicht.nfo', b'series'),
                 ('S01/E03.mkv', b'pilot'), ('S01/E03.de.srt', b'eins'), ('S01/E03.fr.srt', b'missing')]
        matched, missing = self.scoped(files)
        self.assertEqual([Path(f['source']).name for f in matched],
                         ['Eisbruch.mkv', 'Eisbruch.de.srt', 'Nordlicht.nfo', 'Anfang.mkv', 'Anfang.de.srt'])
        self.assertEqual([item['relative_path'] for item in missing], ['Release/S01/E03.fr.srt'])
        with self.assertRaises(ClientError):
            self.scoped(files + [('E03.de.srt', b'eins')])

    def test_selected_episode_only_and_original_name_preserved(self):
        result = self.verify([('ignored', b'first')], name='Completely.Renamed.mkv', single=True)
        self.assertEqual(result['status'], 'matched')
        entries, missing = self.match([('Show.2x03.MKV', b'first')])
        self.assertEqual(missing, [])
        self.assertEqual(entries[0]['source'], self.path)
        self.assertEqual(entries[0]['relative_path'], 'Release/Show.2x03.MKV')
        self.assertEqual(entries[0]['kind'], 'video')
        self.assertEqual(entries[0]['sha256'], '')
        self.assertTrue(entries[0]['source_signature'])
        self.assertFalse(self.save.exists())

    def test_double_episode_is_one_file(self):
        for token in ('S02E05-E06', 'S02E05-06', 'S02E05–06', 'S02E05E06'):
            with self.subTest(token=token):
                entries, missing = self.match([(f'Show.{token}.mkv', b'double')], selected=self.pair)
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]['source'], self.pair['movieFile']['path'])
                self.assertEqual(missing, [])

    def test_explicit_single_episode_ignores_missing_unrelated_sibling(self):
        Path(self.pair['movieFile']['path']).unlink()
        self.assertEqual(self.verify([self.pack[1]])['status'], 'matched')
        self.assertEqual(self.verify(self.pack)['status'], 'unverifiable')

    def test_season_import_rechecks_even_non_selected_files_in_original_order(self):
        saved = dict(self.first, path=self.path)
        snapshot = dict(movies=[saved])
        store = SimpleNamespace(snapshot=lambda library: snapshot if library == 'sonarr' else None)
        with patch('linkcheck.torrent_import_plan.SonarrClient') as sonarr:
            sonarr.return_value.series_files.return_value = self.library
            plan = prepare_import(self.config, store, 3, bencode(metainfo(self.pack)), str(self.save),
                                  'MyCategory', [], None, self.cancel, library='sonarr')
            sonarr.return_value.series_files.assert_called_once_with(18)
        self.assertEqual(plan['episode_files'], [3, 5])
        self.assertEqual([f['source'] for f in plan['files']], [self.pair['movieFile']['path'], self.path])
        self.assertTrue(all(f['kind'] == 'video' and len(f['sha256']) == 64 for f in plan['files']))
        self.assertTrue(verify_import_plan(self.config, plan, None, self.cancel))
        Path(self.pair['movieFile']['path']).write_bytes(b'wrong!')
        with self.assertRaises(ClientError):
            verify_import_plan(self.config, plan, None, self.cancel)
        self.assertFalse(self.save.exists())

    def test_same_size_wrong_contents_fail_including_cross_file_pieces(self):
        self.assertEqual(self.verify(self.pack)['verified_bytes'], 11)
        bad = [(self.pack[0][0], b'wrong!'), self.pack[1]]
        self.assertEqual(self.verify(bad)['status'], 'mismatch')
        wrong_size = self.verify([('Show.S02E03.mkv', b'wrong!')])
        self.assertEqual(wrong_size['status'], 'mismatch')
        self.assertNotIn('episode_numbers', wrong_size['diagnostics']['files'][0])

    def test_wrong_numbers_seasons_duplicates_samples_and_unrelated_files_block(self):
        for files in ([self.pack[0]], [('Show.S01E03.mkv', b'first')], [('S01/new.mkv', b'first')],
                      [('Show.S02E04.mkv', b'first')], [('Show.S02E05.mkv', b'double'), self.pack[1]],
                      [self.pack[1], ('again.S02E03.mkv', b'first')], [self.pack[1], ('Sample/test.mkv', b'sample')],
                      [self.pack[1], ('release.txt', b'abc')], [self.pack[1], ('Show.S02E05.srt', b'de')],
                      [('show.nfo', b'test')], [('Show.S02E03.mkv', b'')]):
            with self.subTest(files=files), self.assertRaises(ClientError):
                self.match(files)

    def test_same_size_needs_unique_episode_mapping(self):
        fourth = self.episode(4, [4], 'Nachtschicht.mkv', b'equal')
        self.library.append(fourth)
        with self.assertRaises(ClientError):
            self.match([('A.mkv', b'first'), ('B.mkv', b'equal')])
        self.assertEqual(self.verify([('Show.S02E04.mkv', b'equal'), self.pack[1]])['status'], 'matched')

    def test_invalid_or_changed_sonarr_mapping_cannot_supply_a_video(self):
        for other in (dict(self.pair, season=3), dict(self.pair, series_id=25), dict(self.pair, hasFile=False),
                      dict(self.pair, episodes=self.first['episodes']), dict(self.pair, id=3),
                      dict(self.pair, movieFile=self.first['movieFile']),
                      self.episode(9, [5, 6], 'other/Other.mkv', b'double')):
            with self.subTest(other=other), self.assertRaises(ClientError):
                self.match(self.pack, library=[self.first, other])
        with self.assertRaises(ClientError):
            self.match(self.pack, path=self.pair['movieFile']['path'])
        with self.assertRaises(ClientError):
            self.match(self.pack, selected=dict(self.first, episodes=self.pair['episodes']))
        with self.assertRaises(ClientError):
            self.match(self.pack, library=[])

    def test_subtitles_and_nfos_pair_by_video_not_by_size(self):
        (self.folder / 'Eisbruch.nfo').write_bytes(b'111')
        (self.folder / 'Treibgut.nfo').write_bytes(b'222')
        (self.folder / 'Subs').mkdir()
        (self.folder / 'Subs' / 'Eisbruch.de.forced.srt').write_bytes(b'german')
        torrent = [self.pack[0], ('Release.S02E05-E06.nfo', b'222'), self.pack[1],
                   ('Release.S02E03.nfo', b'111'), ('Subs/Release.S02E03.de.forced.srt', b'german')]
        result = self.verify(torrent)
        self.assertEqual(result['status'], 'matched')
        self.assertEqual([row.get('episode_numbers') for row in result['diagnostics']['files']],
                         [[5, 6], None, [3], None, None])
        entries, missing = self.match(torrent)
        self.assertEqual(missing, [])
        self.assertEqual([Path(f['source']).name for f in entries],
                         ['Treibgut.mkv', 'Treibgut.nfo', 'Eisbruch.mkv', 'Eisbruch.nfo', 'Eisbruch.de.forced.srt'])

    def test_no_other_episode_sidecars_or_ambiguous_names(self):
        (self.folder / 'Treibgut.nfo').write_bytes(b'111')
        (self.folder / 'Treibgut.fr.srt').write_bytes(b'222')
        for sidecar in ('Treibgut.nfo', 'Treibgut.fr.srt'):
            with self.subTest(sidecar=sidecar), self.assertRaises(ClientError):
                self.match([self.pack[1], (sidecar, b'111')])
        files, missing = self.match([self.pack[1], ('Release.S02E03.nfo', b'111'), ('fr.srt', b'222')])
        self.assertEqual([f['kind'] for f in files], ['video'])
        self.assertEqual([f['kind'] for f in missing], ['nfo', 'subtitle'])
        (self.folder / 'Eisbruch.nfo').write_bytes(b'wrong size')
        with self.assertRaises(ClientError):
            self.match([self.pack[1], ('Release.S02E03.nfo', b'111')])
        (self.folder / 'Nfo').mkdir()
        (self.folder / 'Nfo' / 'Eisbruch.nfo').write_bytes(b'111')
        self.assertEqual(self.verify([self.pack[1], ('Release.S02E03.nfo', b'111')])['status'], 'matched')
        (self.folder / 'Eisbruch.nfo').write_bytes(b'111')
        with self.assertRaisesRegex(ClientError, 'nicht eindeutig'):
            self.match([self.pack[1], ('Release.S02E03.nfo', b'111')])

    def test_samples_and_extras_do_not_change_pack_or_episode_count(self):
        self.folder.joinpath('Sample').mkdir()
        self.folder.joinpath('Sample', 'renamed.mkv').write_bytes(b'clip')
        self.folder.joinpath('RELEASE.sfv').write_bytes(b'abc')
        for videos in (self.pack, [self.pack[1]]):
            files = videos + [('Sample/clip.mkv', b'clip'), ('release.sfv', b'abc')]
            result = self.verify(files)
            self.assertEqual(result['status'], 'matched')
            self.assertEqual(result['video_count'], len(videos))
            self.assertEqual([row['kind'] for row in result['diagnostics']['files']][-2:], ['sample', 'other'])
            matched, missing = self.scoped(files, 2)
            self.assertEqual([row['kind'] for row in matched][-2:], ['other', 'other'])
            self.assertFalse(missing)
        self.folder.joinpath('Sample', 'renamed.mkv').unlink()
        blocked = self.verify(files, piece_length=5)
        self.assertEqual(blocked['status'], 'unverifiable')
        self.assertEqual(blocked['diagnostics']['files'][0]['status'], 'verified')
        self.assertIn('Sample fehlt', blocked['reason'])
        with self.assertRaisesRegex(ClientError, 'Sample fehlt'):
            self.scoped(files, 2)

    def test_linked_pack_companion_must_belong_to_the_requested_episode(self):
        from linkcheck import linked_inventory

        release = self.save.parent / 'linked'
        release.mkdir()
        episode = release / 'Episode.mkv'
        other = release / 'Other.mkv'
        try:
            episode.hardlink_to(self.path)
            other.hardlink_to(self.pair['movieFile']['path'])
        except OSError as error:
            if os.name == 'nt' and getattr(error, 'winerror', None) in (5, 1314):
                self.skipTest('Windows sandbox does not permit hardlink creation')
            raise
        nfo = release / 'episode.nfo'
        nfo.write_bytes(b'yes')
        extra = linked_inventory._file(nfo, Path(self.config.data_root), self.save.parent)
        files = self.pack + [('Release.S02E03.nfo', b'yes')]
        with patch.object(linked_inventory, 'lookup', return_value=[(extra, str(other))]):
            self.assertEqual(self.verify(files)['status'], 'unverifiable')
        with patch.object(linked_inventory, 'lookup', return_value=[(extra, str(episode))]):
            result = self.verify(files)
        self.assertEqual(result['status'], 'matched')
        self.assertEqual(result['diagnostics']['files'][-1]['source'], 'torrent')
        self.assertNotIn(str(release), str(result))

    def test_renamed_nfo_with_foreign_episode_hint_is_not_selected_by_size(self):
        (self.folder / 'show.s02e06.nfo').write_bytes(b'nfo')
        (self.folder / 'show.s03e03.nfo').write_bytes(b'nfo')
        files = [self.pack[1], ('S02E03.nfo', b'nfo')]
        self.assertEqual(self.verify(files)['diagnostics']['files'][1]['status'], 'missing')
        (self.folder / 'renamed.nfo').write_bytes(b'nfo')
        self.assertEqual(self.verify(files)['status'], 'matched')

    def test_missing_sidecars_still_require_99_percent_and_complete_video_pieces(self):
        body = b'v' * 256
        Path(self.path).write_bytes(body)
        torrent = [('E03.mkv', body), ('E03.nfo', b'n'), ('E03.de.srt', b'd')]
        result = self.verify(torrent, piece_length=8)
        self.assertEqual(result['status'], 'matched')
        self.assertEqual((result['missing_nfo_count'], result['missing_subtitle_count']), (1, 1))
        self.assertEqual(result['video_count'], 1)
        self.assertFalse(result['complete'])
        self.assertEqual(self.verify(torrent, piece_length=7)['status'], 'unverifiable')
        self.assertEqual(self.verify([torrent[0], ('E03.nfo', b'123')], piece_length=8)['status'], 'unverifiable')

    def test_no_out_of_bounds_source_or_cancelled_match(self):
        bad = copy.deepcopy(self.first)
        bad['movieFile']['path'] = str(self.save.parent / 'outside.mkv')
        Path(bad['movieFile']['path']).write_bytes(b'first')
        with self.assertRaises(ClientError):
            self.match([self.pack[1]], library=[bad], selected=bad)
        self.cancel.set()
        with self.assertRaises(_Cancelled):
            self.match(self.pack)

    @unittest.skipIf(os.name == 'nt', 'Windows symlinks require special privileges.')
    def test_symlink_in_season_never_becomes_a_source(self):
        (self.folder / 'Eisbruch.nfo').symlink_to(self.path)
        self.assertEqual(self.verify([self.pack[1], ('E03.nfo', b'first')])['status'], 'unverifiable')
        Path(self.path).unlink()
        Path(self.path).symlink_to(self.pair['movieFile']['path'])
        self.assertEqual(self.verify([('E03.mkv', b'double')])['status'], 'unverifiable')
