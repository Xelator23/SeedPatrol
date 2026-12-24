from pathlib import Path
from threading import Event
import unittest
from unittest.mock import Mock, call

from linkcheck.clients import ClientError
from linkcheck.release_sources import discover, library_sources, revalidate
from linkcheck.scanner import _Cancelled


class ReleaseSourceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.cwd() / 'downloads'
        self.trackers = [dict(id='tracker.test', name='Mein Tracker', hosts=['tracker.test', 'ipv6.test'])]
        self.owner = dict(title='Black Clover', year=2017, tvdbId=123, alternateTitles=[dict(title='Schwarzer Klee')])
        self.torrent = dict(hash='a' * 40, name='Black.Clover.2017.German.S01', save_path=str(self.root),
                            state='stalledUP', progress=1)
        self.video = dict(name='Pack/Black Clover - 123.mkv', progress=1, size=9876)
        self.qbit = Mock(spec=['torrents', 'torrent_by_hash', 'trackers', 'files'])
        self.qbit.torrents.return_value = [self.torrent]
        self.qbit.torrent_by_hash.return_value = self.torrent
        self.qbit.trackers.return_value = [dict(url='https://ipv6.test/private-key/announce')]
        self.qbit.files.return_value = [self.video]
        self.cancel = Event()
        self.progress = []

    def discover(self, library='sonarr'):
        return discover(self.qbit, self.trackers, library, self.owner, self.cancel, self.progress.append)

    def test_shortlists_once_per_pack_and_keeps_absolute_anime_numbers(self):
        pack = dict(self.torrent, hash='B' * 64, name='[Group] Schwarzer_Klee - 124 [1080p]')
        by_path = dict(self.torrent, hash='c' * 40, name='bc', content_path=str(self.root / 'Black.Clover' / '125.mkv'))
        by_id = dict(self.torrent, hash='d' * 40, name='Unknown {tvdb-123}')
        self.qbit.torrents.return_value += [pack, by_path, by_id, dict(self.torrent, name='Black.Cloverfield'),
                                            dict(self.torrent, name='Black.Clover [tvdb-1234]')]
        self.qbit.files.return_value.append(dict(self.video, name='Pack\\124.MKV'))
        videos = self.discover()
        self.assertEqual(len(videos), 8)
        self.assertEqual(videos[0], dict(path=str(self.root / self.video['name']), hash='a' * 40,
                                         torrent=self.torrent['name'], tracker='Mein Tracker',
                                         relative=self.video['name'], save_path=str(self.root), size=9876))
        self.assertEqual(videos[1]['relative'], 'Pack/124.MKV')
        expected = [call(char * length) for char, length in [('a', 40), ('b', 64), ('c', 40), ('d', 40)]]
        self.assertEqual(self.qbit.trackers.call_args_list, expected)
        self.assertEqual(self.qbit.files.call_args_list, expected)
        self.assertEqual(self.progress[-1]['total'], 4)
        self.assertNotIn('private-key', str(videos))

    def test_radarr_original_title_year_and_external_ids(self):
        self.owner = dict(title='Der Film', originalTitle='Lumière', tmdbId=123, year=2020, imdbId='tt1234567')
        labels = ['Lumiere.2020.1080p', 'xyz {tmdbid-123}', 'movie [tt1234567]',
                  'Der.Film.1998', 'xyz {tvdb-123}', 'Der.Film [tmdb-456]', 'Der.Film [tt1234568]']
        self.qbit.torrents.return_value = [dict(self.torrent, hash=str(i) * 40, name=name)
                                            for i, name in enumerate(labels)]
        self.assertEqual([row['torrent'] for row in self.discover('radarr')], labels[:3])

    def test_no_detail_reads_for_unstable_incomplete_or_invalid_torrents(self):
        self.qbit.torrents.return_value = [dict(self.torrent, **edit) for edit in (
            dict(state='checkingUP'), dict(state='moving'), dict(progress=0.99), dict(progress=True),
            dict(amount_left=1), dict(hash='invalid'), dict(save_path='relative'),
            dict(save_path=str(self.root / '..' / 'other')))]
        self.assertEqual(self.discover(), [])
        self.qbit.trackers.assert_not_called()
        self.qbit.files.assert_not_called()

    def test_no_files_for_ignored_or_unrelated_trackers(self):
        self.trackers[0]['ignored'] = True
        self.assertEqual(self.discover(), [])
        self.trackers[0]['ignored'] = False
        self.qbit.trackers.return_value = [dict(url='https://ipv6.test.invalid/announce'), dict(url='** [DHT] **')]
        self.assertEqual(self.discover(), [])
        self.qbit.files.assert_not_called()

    def test_library_sources_protects_exact_video_paths_regardless_of_status_or_tracker(self):
        root = self.root.parent / 'series' / 'Black Clover'
        self.qbit.torrents.return_value += [
            dict(self.torrent, hash='b' * 40, save_path=str(root.parent), content_path=str(root.parent / 'Other')),
            dict(self.torrent, hash='c' * 40, save_path=str(root.parent), progress=0.1, state='checkingDL'),
            dict(self.torrent, hash='d' * 40, save_path=str(root / 'Season 2'), state='pausedUP'),
        ]
        self.qbit.files.side_effect = {
            'c' * 40: [dict(name='Black Clover/Season 1/001.MKV', priority=0),
                       dict(name='Black Clover/Season 1/001.nfo'), dict(name='Black Clover 2/001.mkv')],
            'd' * 40: [dict(name='002.mp4')],
        }.__getitem__
        self.assertEqual(library_sources(self.qbit, root), {root / 'Season 1/001.MKV', root / 'Season 2/002.mp4'})
        self.assertEqual(self.qbit.files.call_args_list, [call('c' * 40), call('d' * 40)])
        self.qbit.trackers.assert_not_called()

    def test_library_sources_single_file_and_active_temporary_path(self):
        root = self.root.parent / 'movies' / 'Film'
        self.torrent.update(content_path=str(root / 'Film.mkv'), download_path=str(root), progress=0.8)
        self.qbit.files.return_value = [dict(name='Film.mkv')]
        self.assertEqual(library_sources(self.qbit, root), {root / 'Film.mkv'})
        self.torrent.update(save_path=str(root), progress=1)
        self.assertEqual(library_sources(self.qbit, root), {root / 'Film.mkv'})

    def test_library_sources_fails_closed_for_unverifiable_overlapping_torrents(self):
        root = self.root / 'Pack'
        self.torrent['content_path'] = str(root / 'Film.mkv')
        for rows in ([], [{}], [dict(name='../Film.mkv')], [dict(name='Pack/Other.mkv')]):
            with self.subTest(rows=rows), self.assertRaises(ClientError):
                self.qbit.files.return_value = rows
                library_sources(self.qbit, root)
        self.qbit.files.side_effect = ClientError('Dateiliste fehlt.')
        with self.assertRaisesRegex(ClientError, 'Dateiliste fehlt'):
            library_sources(self.qbit, root)
        self.qbit.files.reset_mock(side_effect=True)
        for edits in (dict(hash='bad'), dict(save_path='relative'), dict(save_path=str(self.root / 'Other'))):
            with self.subTest(edits=edits), self.assertRaises(ClientError):
                self.qbit.torrents.return_value = [dict(self.torrent, **edits)]
                library_sources(self.qbit, root)
        self.qbit.files.assert_not_called()

    def test_skip_samples_unsafe_paths_discs_duplicates_and_deselected_files(self):
        names = ['../oops.mkv', 'a/../oops.mkv', '/absolute.mkv', 'a:b.mkv', 'a\0b.mkv',
                 'samples/01.mkv', 'film.SAMPLE.mp4', 'BDMV/STREAM/001.m2ts', 'film.srt',
                 'dup/file.mkv', 'dup\\file.mkv']
        self.qbit.files.return_value += [dict(self.video, name=name) for name in names]
        self.qbit.files.return_value += [dict(self.video, name=f'{i}.mkv', **edit) for i, edit in enumerate((
            dict(progress=None), dict(progress=0.5), dict(priority=0), dict(size=0), dict(size=True)))]
        self.assertEqual([v['relative'] for v in self.discover()], [self.video['name']])

    def test_cancel_before_queries_or_between_tracker_and_files(self):
        self.cancel.set()
        with self.assertRaises(_Cancelled):
            self.discover()
        self.qbit.torrents.assert_not_called()
        self.cancel.clear()
        self.qbit.trackers.side_effect = lambda _: self.cancel.set() or [dict(url='udp://tracker.test:80')]
        with self.assertRaises(_Cancelled):
            self.discover()
        self.qbit.files.assert_not_called()

    def test_revalidate_one_pack_by_hash_only_and_allow_subset(self):
        self.qbit.files.return_value.append(dict(self.video, name='124.mkv'))
        selected = self.discover()
        self.qbit.reset_mock()
        selected[1]['episode_id'] = 999
        revalidate(self.qbit, self.trackers, selected[1:])
        self.qbit.torrents.assert_not_called()
        self.qbit.torrent_by_hash.assert_called_once_with(self.torrent['hash'])
        self.qbit.files.assert_called_once_with(self.torrent['hash'])
        self.qbit.trackers.assert_called_once_with(self.torrent['hash'])
        for invalid in [[], selected * 2, [selected[0], dict(selected[1], hash='b' * 40)]]:
            with self.assertRaises(ClientError):
                revalidate(self.qbit, self.trackers, invalid)

    def test_revalidate_fails_closed_after_changes(self):
        selected = self.discover()
        for edit in [None, dict(state='moving'), dict(progress=0.5), dict(hash='b' * 40),
                     dict(name='Renamed'), dict(save_path=str(self.root / 'other'))]:
            with self.subTest(torrent=edit), self.assertRaises(ClientError):
                self.qbit.torrent_by_hash.return_value = dict(self.torrent, **edit) if edit else None
                revalidate(self.qbit, self.trackers, selected)
        self.qbit.torrent_by_hash.return_value = self.torrent
        for edit in [None, dict(name='other.mkv'), dict(size=9877), dict(progress=0.9), dict(priority=0)]:
            with self.subTest(file=edit), self.assertRaises(ClientError):
                self.qbit.files.return_value = [dict(self.video, **edit)] if edit else []
                revalidate(self.qbit, self.trackers, selected)
        self.qbit.files.return_value = [self.video]
        self.qbit.trackers.return_value = []
        with self.assertRaises(ClientError):
            revalidate(self.qbit, self.trackers, selected)
