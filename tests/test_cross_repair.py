"""Cross-seed recovery uses real hardlinks and tiny v1 manifests with overlapping pieces."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from linkcheck import cross_repair
from linkcheck.app import create_app
from linkcheck.clients import ClientError, QbitClient
from linkcheck.config import Config
from linkcheck.store import Store
from linkcheck.torrent_meta import parse_torrent
from tests.test_torrent_import_plan import bencode, metainfo


class CrossRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = SimpleNamespace(data_root=str(root), movie_root=str(root / 'movies'),
                                      series_root=str(root / 'series'), torrent_root=str(root / 'torrents'),
                                      torrent_backend='qbit')
        self.folder = root / 'movies' / 'Der Film'
        self.save = root / 'torrents' / 'cross-seed'
        self.folder.mkdir(parents=True)
        self.library = 'radarr'
        self.options = dict(min_progress=99.7, nfo=True, subtitles=False)
        self.hosts = {'tracker.example'}
        self.cancel = Event()
        self.progress, self.write = MagicMock(), MagicMock()
        self.qbit = MagicMock(spec=QbitClient)
        self.radarr, self.sonarr = MagicMock(), MagicMock()
        self.enterContext(patch('linkcheck.cross_repair.create_torrent_client', return_value=self.qbit))
        self.enterContext(patch('linkcheck.cross_repair.RadarrClient', return_value=self.radarr))
        self.enterContext(patch('linkcheck.cross_repair.SonarrClient', return_value=self.sonarr))
        self.enterContext(patch('linkcheck.sonarr_nfo._POLL_SECONDS', 0))
        self.enterContext(patch('linkcheck.sonarr_nfo._CHECK_TIMEOUT', 0.1))
        self.enterContext(patch('linkcheck.sonarr_nfo._ACTION_TIMEOUT', 0.05))
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/secret-passkey/announce')]
        self.contents, self.links, self.rows = [], [], []
        self.radarr.movies.return_value = self.rows
        self.sonarr.library.return_value = dict(files=self.rows)
        self.sonarr.series_files.return_value = self.rows

    def video(self, name='release.mkv', episode=None):
        data = bytes([episode or 1]) * 4093
        target = self.save / 'Release' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        local = self.folder / (f'Folge {episode}.mp4' if episode else 'Lokaler Film.mkv')
        local.write_bytes(data)
        target.hardlink_to(local)
        row = dict(id=episode or 7, title=local.stem, path=str(self.folder), hasFile=True,
                   movieFile=dict(id=500, path=str(local), size=len(data)))
        if episode:
            row.update(series_id=88, season=2, path=str(self.folder.parent),
                       episodes=[dict(id=episode + 30, number=episode, season=2)])
        self.rows.append(row)
        self.contents.append((name, data))
        return target

    def sidecar(self, original='release.nfo', saved='Lokaler Film.NFO', data=b'nfo!'):
        source = self.folder / saved
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)
        target = self.save / 'Release' / original
        self.contents.append((original, data))
        self.links.append((source, target))

    def configure(self, active=True):
        raw = bencode(metainfo(self.contents, piece_length=16))
        metadata = parse_torrent(raw)
        self.infohash = metadata['infohash']
        self.torrent = dict(hash=self.infohash, name='Release', save_path=str(self.save),
                            state='stalledDL' if active else 'pausedDL', progress=.997,
                            total_size=metadata['total_length'], amount_left=10)
        self.items = [dict(index=i, name=f['relative_path'], size=f['length'], priority=1,
                           progress=.997 if f['relative_path'].endswith(('.mkv', '.mp4')) else 0)
                      for i, f in enumerate(metadata['files'])]
        self.qbit.torrents.return_value = [self.torrent]
        self.qbit.torrent_by_hash.side_effect = lambda _: self.torrent.copy()
        self.qbit.files.side_effect = lambda _: [item.copy() for item in self.items]
        self.qbit.export_torrent.return_value = raw
        self.qbit.stop_import.side_effect = lambda _: self.torrent.update(state='stoppedDL')
        self.qbit.recheck.side_effect = self.recheck
        self.qbit.start_import.side_effect = lambda _: self.torrent.update(state='stalledUP')

    def recheck(self, infohash):
        self.assertEqual(infohash, self.infohash)
        self.assertIn(self.torrent['state'], {'pausedDL', 'stoppedDL'})
        for source, target in self.links:
            self.assertTrue(target.samefile(source))
        self.torrent.update(state='stoppedUP', progress=1, amount_left=0)
        for item in self.items:
            item['progress'] = 1

    def preview(self):
        return cross_repair.preview(self.config, self.library, self.hosts, self.options, self.progress, self.cancel)

    def plan(self):
        plans, warnings = self.preview()
        self.assertEqual(warnings, [])
        self.assertEqual(len(plans), 1)
        self.assertTrue(all(not dst.exists() for _, dst in self.links))
        self.qbit.stop_import.assert_not_called()
        self.qbit.recheck.assert_not_called()
        return plans

    def apply(self, plans):
        return cross_repair.apply(self.config, self.library, self.hosts, self.options,
                                  plans, self.progress, self.cancel, self.write)

    def film(self):
        target = self.video()
        self.sidecar()
        self.configure()
        return target

    def test_api_confirmation_runs_real_link_checks_and_updates_history(self):
        self.video()
        self.sidecar()
        self.sidecar('Subs/short.de.srt', 'Lokaler Film.de.srt', b'deutsch')
        self.configure()
        root = Path(self.config.data_root)
        store = Store(root / 'state.sqlite3')
        self.addCleanup(store.close)
        store.register_trackers(list(self.hosts))
        store.set_preferences(list(self.hosts), 'any')
        cfg = Config('http://films', '', 'api-key', 'http://qbit', '', '', str(root),
                     self.config.movie_root, self.config.torrent_root, str(root), repair_enabled=True)
        app = create_app(cfg, store)
        client = app.test_client()
        manager = app.extensions['linkcheck_manager']
        headers = {'X-LinkCheck-Request': '1'}
        url = '/api/cross-repair'
        fields = ('id', 'enabled', 'hours', 'min_progress', 'nfo', 'subtitles')
        drafts = [{k: row[k] for k in fields} for row in client.get(url).json['schedules']]
        drafts[0]['subtitles'] = True
        self.assertEqual(client.put(url, json=dict(schedules=drafts), headers=headers).status_code, 200)
        self.assertEqual(client.post(url + '/plan', json=dict(id='radarr:default'), headers=headers).status_code, 202)
        manager.thread.join(5)
        state = client.get(url).json
        self.assertIsNotNone(state['plan'], state['error'])
        self.assertEqual([f['kind'] for f in state['plan']['files']], ['nfo', 'subtitle'])
        self.assertTrue(all(not target.exists() for _, target in self.links))
        data = dict(plan_id=state['plan']['id'])
        self.assertEqual(client.post(url + '/apply', json=data, headers=headers).status_code, 202)
        manager.thread.join(5)
        state = client.get(url).json
        self.assertIsNone(state['error'])
        self.assertEqual(state['result']['warnings'], [])
        self.assertEqual(state['result']['linked'], 2)
        self.qbit.start_import.assert_called_once_with(self.infohash)
        self.assertEqual(store.list_history(kind='repair')['items'][0]['details']['linked_count'], 2)

    def test_active_movie_rechecked_and_restarted_at_100_percent(self):
        self.film()
        plans = self.plan()
        self.assertEqual(plans[0]['movie_id'], 7)
        self.assertEqual(plans[0]['files'][0]['kind'], 'nfo')
        self.assertEqual(plans[0]['files'][0]['movie_id'], 7)
        self.assertEqual(self.apply(plans), dict(linked=1, skipped=0, rechecked=1, resumed=1, warnings=[]))
        self.assertEqual(self.write.call_count, 4)
        self.qbit.stop_import.assert_called_once_with(self.infohash)
        self.qbit.recheck.assert_called_once_with(self.infohash)
        self.qbit.start_import.assert_called_once_with(self.infohash)
        self.assertEqual(self.preview(), ([], []))

    def test_mixed_season_pack_renamed_subtitles_and_original_nfos_stays_paused(self):
        self.library = 'sonarr'
        self.folder = Path(self.config.series_root) / 'Serie' / 'Staffel 02'
        self.folder.mkdir(parents=True)
        for ep in (1, 2):
            stem = f'Episode{ep}/Release.S02E0{ep}'
            self.video(stem + '.mp4', ep)
            self.sidecar(stem + '.nfo', f'Release.S02E0{ep}.nfo', b'info' + bytes([ep]))
            self.sidecar(stem + '.de.srt', f'Folge {ep}.de.srt', b'deut' + bytes([ep]))
        self.configure(active=False)
        self.options['subtitles'] = True
        plans = self.plan()
        self.assertEqual(plans[0]['episode_files'], [1, 2])
        self.assertEqual([f['movie_id'] for f in plans[0]['files']], [1, 1, 2, 2])
        self.assertEqual(self.apply(plans), dict(linked=4, skipped=0, rechecked=1, resumed=0, warnings=[]))
        self.sonarr.series_files.assert_called_once_with(88)
        self.qbit.start_import.assert_not_called()
        self.qbit.stop_import.assert_not_called()

    def test_vobsub_pair_and_srt_under_missing_subs_folder_only_if_enabled(self):
        self.video()
        self.sidecar('Subs/short.idx', 'Subs/short.idx', b'index')
        self.sidecar('Subs/short.sub', 'Subs/short.sub', b'subtitle')
        self.sidecar('Subs/short.de.srt', 'Lokaler Film.de.srt', b'deutsch')
        self.configure()
        self.assertEqual(self.preview(), ([], []))
        self.options.update(nfo=False, subtitles=True)
        plans = self.plan()
        self.assertFalse((self.save / 'Release' / 'Subs').exists())
        self.assertEqual({f['kind'] for f in plans[0]['files']}, {'subtitle'})
        self.assertEqual(self.apply(plans), dict(linked=3, skipped=0, rechecked=1, resumed=1, warnings=[]))

    def test_threshold_state_and_tracker_before_library_calls(self):
        self.film()
        for value in (1, .99699, -1, True):
            self.torrent.update(progress=value)
            self.assertEqual(self.preview(), ([], []))
        self.torrent.update(progress=.998, state='checkingDL')
        self.assertEqual(self.preview(), ([], []))
        self.torrent.update(state='downloading')
        self.hosts = {'elsewhere.example'}
        self.assertEqual(self.preview(), ([], []))
        self.radarr.movies.assert_not_called()
        self.qbit.files.assert_not_called()

    def test_same_size_wrong_content_or_modified_overlapping_video_fails_proof(self):
        target = self.film()
        self.links[0][0].write_bytes(b'NOPE')
        plans, warnings = self.preview()
        self.assertFalse(plans)
        self.assertIn('Piece', str(warnings))
        self.links[0][0].write_bytes(b'nfo!')
        target.write_bytes(b'Z' * target.stat().st_size)
        self.assertIn('Piece', str(self.preview()[1]))
        self.qbit.stop_import.assert_not_called()

    def test_renamed_release_file_needs_unique_size_and_piece_match(self):
        self.video()
        self.sidecar('release.nfo', 'short-old-name.nfo')
        self.configure()
        self.plan()
        source, _ = self.links[0]
        source.write_bytes(b'NOPE')
        self.assertIn('Piece', str(self.preview()[1]))
        (self.folder / 'other.nfo').write_bytes(b'nfo!')
        self.assertIn('eindeutig', str(self.preview()[1]))
        self.qbit.stop_import.assert_not_called()

    def test_video_copy_or_changed_library_never_qualifies(self):
        target = self.film()
        plans = self.plan()
        content = target.read_bytes()
        target.unlink()
        target.write_bytes(content)
        self.assertFalse(self.preview()[0])
        self.assertEqual(self.apply(plans)['skipped'], 1)
        self.qbit.stop_import.assert_not_called()

    def test_unrelated_missing_bytes_deselected_or_partially_downloaded_skip(self):
        self.film()
        self.items[0]['progress'] = .8
        self.assertFalse(self.preview()[0])
        self.items[0]['progress'] = 1
        self.torrent['amount_left'] = 700
        self.assertFalse(self.preview()[0])
        self.torrent['amount_left'] = 4
        self.items[1]['priority'] = 0
        self.assertFalse(self.preview()[0])
        self.items[1].update(priority=1, progress=.5)
        self.assertFalse(self.preview()[0])
        self.qbit.stop_import.assert_not_called()

    def test_reject_ambiguous_source_existing_file_or_partial(self):
        self.film()
        _, target = self.links[0]
        other = self.folder / 'release.nfo'
        other.write_bytes(b'nfo!')
        self.assertFalse(self.preview()[0])
        other.unlink()
        for path in (target, target.with_name(target.name + '.!qB')):
            plans = self.plan()
            path.write_bytes(b'untouched')
            self.assertFalse(self.preview()[0])
            self.assertEqual(self.apply(plans)['skipped'], 1)
            self.assertEqual(path.read_bytes(), b'untouched')
            path.unlink()
        self.qbit.stop_import.assert_not_called()

    def test_revalidate_after_stop_do_not_overwrite_new_target(self):
        self.film()
        _, target = self.links[0]

        def race(_):
            self.torrent['state'] = 'pausedDL'
            target.write_bytes(b'other')

        self.qbit.stop_import.side_effect = race
        self.assertEqual(self.apply(self.plan())['skipped'], 1)
        self.assertEqual(target.read_bytes(), b'other')
        self.qbit.recheck.assert_not_called()
        self.qbit.start_import.assert_not_called()

    def test_uncertain_recheck_never_restarts(self):
        self.film()
        self.qbit.recheck.side_effect = lambda _: self.torrent.update(progress=1)
        result = self.apply(self.plan())
        self.assertEqual(result['linked'], 1)
        self.assertIn('100 %', str(result['warnings']))
        self.qbit.start_import.assert_not_called()

    def test_write_guard_rechecked_before_start(self):
        self.film()
        self.write.side_effect = [None, None, None, ClientError('gesperrt')]
        self.assertIn('gesperrt', str(self.apply(self.plan())['warnings']))
        self.qbit.start_import.assert_not_called()

    def test_temporary_download_verified_again_after_client_moves_files(self):
        self.film()
        final = self.save.parent / 'complete'
        final.mkdir()
        self.torrent.update(save_path=str(final), download_path=str(self.save),
                            content_path=str(self.save / 'Release'))

        def recheck(infohash):
            self.recheck(infohash)
            (self.save / 'Release').rename(final / 'Release')
            self.torrent.update(content_path=str(final / 'Release'))

        self.qbit.recheck.side_effect = recheck
        self.assertEqual(self.apply(self.plan()), dict(linked=1, skipped=0, rechecked=1, resumed=1, warnings=[]))
        self.assertTrue(self.links[0][0].samefile(final / 'Release' / 'release.nfo'))

    def test_temporary_storage_ambiguous_or_occupied(self):
        self.film()
        temp = self.save.parent / 'temp'
        temp.mkdir()
        self.torrent.update(download_path=str(temp))
        self.assertFalse(self.preview()[0])
        self.torrent.update(content_path=str(self.save / 'Release'))
        plans = self.plan()
        (temp / 'Release').mkdir()
        self.assertEqual(self.apply(plans)['skipped'], 1)
        self.assertFalse(self.preview()[0])
        self.qbit.stop_import.assert_not_called()

    def test_partially_downloaded_subtitle_blocks_whole_torrent(self):
        self.video()
        self.sidecar()
        self.sidecar('Subs/short.idx', 'Subs/short.idx', b'index')
        self.sidecar('Subs/short.sub', 'Subs/short.sub', b'subtitle')
        self.configure()
        self.assertFalse(self.preview()[0])
        self.options['subtitles'] = True
        plans = self.plan()
        partial = self.save / 'Release' / 'Subs' / 'short.sub.!qB'
        partial.parent.mkdir()
        partial.write_bytes(b'partial')
        self.assertEqual(self.apply(plans)['skipped'], 3)
        self.assertEqual(partial.read_bytes(), b'partial')
        self.assertFalse(self.preview()[0])
        self.qbit.stop_import.assert_not_called()

    def test_guard_rechecked_for_every_link_and_before_recheck(self):
        self.video()
        self.sidecar()
        self.sidecar('release.de.srt', 'Lokaler Film.de.srt', b'deut')
        self.options['subtitles'] = True
        self.configure()
        self.write.side_effect = [None, None, None, ClientError('gesperrt')]
        result = self.apply(self.plan())
        self.assertEqual(result['linked'], 2)
        self.assertIn('gesperrt', str(result['warnings']))
        self.qbit.recheck.assert_not_called()
        self.qbit.start_import.assert_not_called()

    def test_tracker_removed_during_recheck_keeps_torrent_stopped(self):
        self.film()

        def recheck(infohash):
            self.recheck(infohash)
            self.qbit.trackers.return_value = []

        self.qbit.recheck.side_effect = recheck
        self.assertIn('Tracker', str(self.apply(self.plan())['warnings']))
        self.qbit.start_import.assert_not_called()

    def test_shared_season_nfo_protects_every_episode_from_conflicting_imports(self):
        self.library = 'sonarr'
        self.folder = Path(self.config.series_root) / 'Serie' / 'Staffel 02'
        self.folder.mkdir(parents=True)
        for ep in (1, 2):
            self.video(f'Release.S02E0{ep}.mp4', ep)
        self.sidecar('Release.S02.nfo', 'Release.S02.NFO', b'pack')
        self.configure()
        self.items[0]['progress'] = 1
        self.items[1]['progress'] = .998
        plans = self.plan()
        self.assertEqual(plans[0]['episode_files'], [1, 2])
        self.assertEqual(self.apply(plans), dict(linked=1, skipped=0, rechecked=1, resumed=1, warnings=[]))

    def test_symbolic_subdirectory_is_never_followed(self):
        self.video()
        self.sidecar('Subs/short.sub', 'short.sub', b'subtitle')
        self.options.update(nfo=False, subtitles=True)
        self.configure()
        plans = self.plan()
        outside = self.folder.parent.parent / 'other'
        outside.mkdir()
        try:
            (self.save / 'Release' / 'Subs').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('Creating symbolic links is not supported on this system.')
        self.assertFalse(self.preview()[0])
        self.assertEqual(self.apply(plans)['skipped'], 1)
        self.assertEqual(list(outside.iterdir()), [])
        self.qbit.stop_import.assert_not_called()
