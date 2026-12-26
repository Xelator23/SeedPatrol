import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from linkcheck import scanner
from linkcheck.clients import ClientError
from linkcheck.library_tag_links import collect, verify


class LibraryTagLinksTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = SimpleNamespace(data_root=root, movie_root=root / 'movies',
                                      series_root=root / 'tv', torrent_root=root / 'downloads')
        for path in (self.config.movie_root, self.config.series_root, self.config.torrent_root):
            path.mkdir()
        self.row = dict(name='Example', hash='a' * 40, save_path=str(self.config.torrent_root),
                        state='stalledUP', progress=1, category='Common', tags='one, two')
        self.files = []
        self.snapshot = dict(movies=[], tracker_torrents={'tracker.example': [self.row['hash']]})
        self.client = Mock()
        self.client.torrents.return_value = [self.row]
        self.client.torrent_by_hash.return_value = self.row
        self.client.files.return_value = self.files

    def link(self, number=1, library='radarr'):
        source = self.config.torrent_root / f'video{number}.mkv'
        root = self.config.series_root if library == 'sonarr' else self.config.movie_root
        target = root / f'Renamed {number}.mkv'
        source.write_bytes(b'video')
        os.link(source, target)
        self.files.append(dict(name=source.name, size=5, progress=1, priority=1))
        status = dict(status='linked', torrent_names=[self.row['name']])
        self.snapshot['movies'].append(dict(id=number, path=str(target), size=5,
                                            statuses={'tracker.example': status}))
        return dict(hash=self.row['hash'], source=str(source), target=str(target))

    def collect(self, library='radarr', **kwargs):
        return collect(self.config, self.client, library, self.snapshot, **kwargs)

    def test_scanner_evidence_for_both_real_snapshot_formats(self):
        self.config.radarr_public_url = 'http://localhost:7878'
        self.client.trackers.return_value = [dict(url='https://tracker.example/announce')]
        store = Mock()
        store.list_tracker_hosts.return_value = [dict(id='tracker.example')]
        for i, library in enumerate(('radarr', 'sonarr'), 1):
            with self.subTest(library=library):
                self.files.clear()
                pair = self.link(i, library)
                item = dict(id=i, title='Example', hasFile=True, movieFile=dict(path=pair['target'], size=5))
                item.update(series_id=2, series_title='Example', tvdb_id=7, season=1,
                            episodes=[dict(id=i, number=i)], sonarr_url='http://localhost:8989')
                with patch.object(scanner, 'QbitClient', return_value=self.client), \
                        patch.object(scanner, 'RadarrClient') as radarr, \
                        patch('linkcheck.sonarr.SonarrClient') as sonarr:
                    radarr.return_value.movies.return_value = [item]
                    sonarr.return_value.library.return_value = dict(files=[item], series_count=1,
                        episode_count=1, excluded_no_file=0, no_file_episodes=[])
                    snapshot = scanner.scan(self.config, store, Mock(), Event(), library=library)
                rows, skipped = collect(self.config, self.client, library, snapshot)
                self.assertEqual((len(rows), skipped), (1, 0), snapshot)
                self.assertEqual(verify(self.config, self.client, library, rows[0]), self.row)
        store.hash_get.assert_not_called()
        store.hash_put.assert_not_called()

    def test_inventory_read_once_and_file_queries_limited_to_linked_candidates(self):
        self.link()
        self.client.torrents.return_value.append(dict(self.row, name='Other', hash='b' * 40))
        self.snapshot['movies'][0]['statuses']['second.example'] = dict(
            status='linked', torrent_names=[self.row['name']])
        updates = []
        rows, skipped = self.collect(progress=updates.append)
        self.assertEqual([(i['current'], i['total']) for i in updates], [(1, 1)])
        self.assertEqual(skipped, 0)
        entry, = rows
        self.assertEqual((entry['hash'], entry['name'], entry['tags']), ('a' * 40, 'Example', 'one, two'))
        self.assertEqual(self.client.method_calls, [call.torrents(), call.files('a' * 40)])
        self.row['tags'] = 'updated'
        self.assertEqual(verify(self.config, self.client, 'radarr', entry)['tags'], 'updated')

    def test_copies_and_shared_files_never_trigger_live_requests(self):
        self.link()
        for state in ('copy', 'shared', 'unknown', 'missing'):
            self.snapshot['movies'][0]['statuses']['tracker.example']['status'] = state
            self.assertEqual(self.collect(), ([], 0))
        self.assertFalse(self.client.method_calls)

    def test_identical_contents_without_hardlink_rejected_and_links_scoped_to_library(self):
        pair = self.link()
        self.assertEqual(self.collect('sonarr'), ([], 1))
        target = Path(pair['target'])
        target.unlink()
        target.write_bytes(b'video')
        self.assertEqual(self.collect(), ([], 1))

    def test_new_hash_same_name_and_duplicate_live_hash_rejected(self):
        self.link()
        self.row['hash'] = 'b' * 40
        self.assertEqual(self.collect(), ([], 1))
        self.row['hash'] = 'a' * 40
        self.client.torrents.return_value.append(self.row.copy())
        self.assertEqual(self.collect(), ([], 1))
        self.client.files.assert_not_called()

    def test_multiple_records_claiming_one_target_are_not_unambiguous(self):
        self.link()
        self.snapshot['movies'].append(dict(self.snapshot['movies'][0], id=2))
        self.assertEqual(self.collect(), ([], 1))

    def test_two_library_names_for_same_file_are_ambiguous(self):
        pair = self.link()
        alias = self.config.movie_root / 'Alias.mkv'
        os.link(pair['source'], alias)
        self.snapshot['movies'].append(dict(self.snapshot['movies'][0], id=2, path=str(alias)))
        self.assertEqual(self.collect(), ([], 1))

    def test_only_complete_stable_torrent_with_safe_paths(self):
        self.link()
        self.client.torrents.return_value = [dict(self.row, state='checkingUP')]
        self.assertEqual(self.collect(), ([], 1))
        self.client.torrents.return_value = [self.row]
        for attributes in (dict(progress=0.9), dict(priority=0), dict(size=4),
                           dict(name='../movies/Renamed 1.mkv'), dict(name='')):
            with self.subTest(attributes=attributes):
                self.client.files.return_value = [dict(self.files[0], **attributes)]
                self.assertEqual(self.collect(), ([], 1))
        self.client.files.side_effect = ClientError('unavailable')
        self.assertEqual(self.collect(), ([], 1))

    def test_other_payloads_discs_and_unlinked_videos_block_whole_torrent(self):
        self.link()
        for name in ('music.flac', 'setup.exe', 'BDMV/clip.m2ts', 'disc.iso', 'other.mp4', 'video1.mkv'):
            with self.subTest(name=name):
                self.client.files.return_value = self.files + [dict(name=name, size=10, progress=1)]
                self.assertEqual(self.collect(), ([], 1))

    def test_sonarr_pack_and_automatic_last_episode_with_stale_snapshot(self):
        first = self.link(1, 'sonarr')
        second = self.link(2, 'sonarr')
        self.files.extend([dict(name='Sample/example.mp4', size=2, progress=1),
                           dict(name='Subs/sub.idx', size=8, progress=1), dict(name='video1.nfo', size=2, progress=1)])
        self.assertEqual(self.collect('sonarr')[1], 0)
        self.snapshot['movies'].pop()
        self.assertEqual(self.collect('sonarr'), ([], 1))
        self.client.reset_mock()
        self.assertEqual(self.collect('sonarr', pairs=[first]), ([], 1))
        self.assertEqual(self.collect('sonarr', pairs=[second])[1], 0)
        self.snapshot['movies'].clear()
        self.assertEqual(self.collect('sonarr', pairs=[first, second])[1], 0)
        self.client.torrents.assert_not_called()
        self.assertEqual(self.client.torrent_by_hash.call_count, 3)

    def test_auto_hook_rejects_pair_from_another_torrent_or_wrong_video(self):
        pair = self.link()
        self.assertEqual(self.collect(pairs=[dict(pair, hash='b' * 40)]), ([], 1))
        self.assertEqual(self.collect(pairs=[dict(pair, source=pair['source'] + '.other')]), ([], 1))
        self.assertEqual(self.collect(pairs=[]), ([], 0))

    def test_verify_rejects_recategorization_move_and_replacement_of_both_ends(self):
        pair = self.link()
        entry, = self.collect()[0]
        self.row['category'] = 'Changed'
        with self.assertRaises(ClientError):
            verify(self.config, self.client, 'radarr', entry)
        self.row['category'] = 'Common'
        moved = self.config.torrent_root / 'New'
        moved.mkdir()
        source, target = Path(pair['source']), Path(pair['target'])
        os.link(source, moved / source.name)
        entry, = self.collect()[0]
        self.row['save_path'] = str(moved)
        with self.assertRaises(ClientError):
            verify(self.config, self.client, 'radarr', entry)
        self.row['save_path'] = str(self.config.torrent_root)
        source.unlink()
        target.unlink()
        source.write_bytes(b'video')
        os.link(source, target)
        with self.assertRaises(ClientError):
            verify(self.config, self.client, 'radarr', entry)
