"""Exercise the browser endpoints, real filesystem and background worker with fake Arr/qBit."""

from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from linkcheck.app import create_app
from linkcheck.clients import _Client, ClientError
from linkcheck.config import Config
from linkcheck.scanner import scan
from linkcheck.store import Store


class ReleaseFlow(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = self.data = Path(temp.name)
        for folder in ('config', 'tv/Example', 'movies/Example', 'torrents/Example.2017'):
            (data / folder).mkdir(parents=True)
        self.config = Config(radarr_url='http://movie.example', radarr_api_key='example-key', radarr_public_url='',
                             sonarr_url='http://series.example', sonarr_api_key='example-key',
                             qbit_url='http://client.example', qbit_username='', qbit_password='',
                             data_root=str(data), movie_root=str(data / 'movies'), series_root=str(data / 'tv'),
                             config_dir=str(data / 'config'), torrent_root=str(data / 'torrents'), repair_enabled=True)
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.store.register_trackers(['tracker.test', 'other.test'])
        self.store.set_preferences(['tracker.test'], 'any')
        self.enterContext(patch.object(_Client, '_request', autospec=True, side_effect=self.api))
        self.writes, self.queries = [], []
        self.scanner = Mock(wraps=scan)
        self.open()
        self.download = dict(hash='a' * 40, name='Example.2017.1080p', state='stalledUP',
                             progress=1, save_path=self.config.torrent_root)
        self.unrelated = dict(self.download, hash='b' * 40, name='Different show')
        self.quality = dict(quality=dict(name='Bluray-1080p', id=4))
        self.series = dict(id=9, tvdbId=33, title='Example', year=2017, path=str(data / 'tv/Example'))
        self.movie = dict(id=7, tmdbId=23, title='Example', year=2017, path=str(data / 'movies/Example'), hasFile=True)
        self.episodes, self.rows, self.files, self.candidates = [], [], [], []
        self.mode = 'ok'
        self.hardlinks = True

    def open(self, **kwargs):
        self.app = create_app(replace(self.config, **kwargs), store=self.store, scanner=self.scanner)
        self.app.testing = True
        self.client = self.app.test_client()
        self.scans = self.app.extensions['linkcheck_manager']

    def add(self, n=1, season=1, *, movie=False, new=b'new release'):
        name = f'Example.S{season:02d}E{n:02d}' if not movie else 'Example.2017'
        target = Path((self.movie if movie else self.series)['path']) / (name + '-OLD.mkv')
        target.write_bytes(b'old')
        source = self.data / 'torrents' / 'Example.2017' / (name + '-NEW.mkv')
        source.write_bytes(new)
        raw = dict(id=100 + n, path=str(target), size=3, releaseGroup='OLD', quality=self.quality,
                   customFormatScore=400, mediaInfo=dict(videoCodec='x265', audioCodec='DTS'))
        candidate = dict(path=str(source), quality=self.quality, releaseGroup='NEW', languages=[dict(id=4)],
                         size=len(new), customFormatScore=200, downloadId='never-submit')
        row = dict(id=raw['id'], title=name, path=str(target), size=3, statuses={})
        if movie:
            raw.update(movieId=7)
            row.update(id=7)
            self.movie.update(movieFile=raw)
            candidate.update(movie=self.movie)
        else:
            raw.update(seriesId=9)
            ep = dict(id=200 + n, seriesId=9, seasonNumber=season, episodeNumber=n, episodeFileId=raw['id'],
                      episodeFile=raw, hasFile=True)
            self.episodes.append(ep)
            candidate.update(series=self.series, episodes=[dict(id=ep['id'], seriesId=9)])
            row.update(series_id=9, series_title='Example', tvdb_id=33, season=season,
                       episodes=[dict(id=ep['id'], number=n, season=season, title='Chapter')])
        self.rows.append(row)
        self.files.append(dict(name=source.relative_to(self.data / 'torrents').as_posix(), size=len(new), progress=1))
        self.candidates.append(candidate)
        self.store.set_snapshot(dict(movies=self.rows, scanned_at='original'), 'radarr' if movie else 'sonarr')
        return target, source

    def api(self, client, method, path, *, params=None, json=None, **kwargs):
        def reply(data):
            return Mock(json=Mock(return_value=deepcopy(data)))
        if method == 'POST':
            self.writes.append((path, json))
            self.assertEqual(path, 'api/v3/command')
            self.assertEqual(json['importMode'], 'copy')
            item, = json['files']
            self.assertNotIn('downloadId', item)
            if self.mode == 'timeout':
                raise ClientError('Zeitüberschreitung')
            if self.mode == 'noop':
                return reply({'id': 42})
            if 'seriesId' in item:
                ep, = [e for e in self.episodes if e['id'] in item['episodeIds']]
                raw = ep['episodeFile']
                ep['episodeFileId'] += 500
            else:
                raw = self.movie['movieFile']
            source, old = Path(item['path']), Path(raw['path'])
            backup = list((self.data / '.linkcheck-backups').glob('*/*/' + old.name))
            self.assertTrue(backup)
            self.assertTrue(all(b.samefile(old) for b in backup))
            target = old.with_name(old.stem.replace('-OLD', '-ARR-NAMING') + '.mkv')
            old.unlink()
            if self.mode == 'copy':
                target.write_bytes(source.read_bytes())
            else:
                os.link(source, target)
            raw.update(id=raw['id'] + 500, path=str(target), size=target.stat().st_size)
            return reply(dict(id=42, name='ManualImport'))
        self.queries.append((path, params))
        if path == 'api/v2/torrents/info':
            if not params:
                return reply([self.download, self.unrelated])
            self.assertEqual(params['hashes'], self.download['hash'])
            return reply([self.download])
        if path == 'api/v2/torrents/files':
            self.assertEqual(params['hash'], self.download['hash'])
            return reply(self.files)
        if path == 'api/v2/torrents/trackers':
            self.assertEqual(params['hash'], self.download['hash'])
            return reply([dict(url='https://tracker.test/announce')])
        if path == 'api/v3/series/9':
            return reply(self.series)
        if path == 'api/v3/movie/7':
            return reply(self.movie)
        if path == 'api/v3/episode':
            return reply([e for e in self.episodes if e['id'] in params.get('episodeIds', [e['id']])
                          and e['episodeFileId'] == params.get('episodeFileId', e['episodeFileId'])])
        if path == 'api/v3/config/naming':
            return reply(dict(renameMovies=True, renameEpisodes=True))
        if path == 'api/v3/config/mediamanagement':
            return reply(dict(copyUsingHardlinks=self.hardlinks))
        if path == 'api/v3/manualimport':
            return reply(self.candidates)
        if path == 'api/v3/command/42':
            return reply(dict(id=42, name='ManualImport', status='completed'))
        raise AssertionError(path)

    def post(self, action, body, expected=202):
        response = self.client.post('/api/releases/' + action, json=body, headers={'X-LinkCheck-Request': '1'})
        self.assertEqual(response.status_code, expected, response.get_json())
        if expected != 202:
            return response.get_json()
        self.scans.thread.join(timeout=8)
        self.assertFalse(self.scans.thread.is_alive())
        data = self.client.get('/api/state').get_json()
        self.assertFalse(data['scan']['running'])
        return data['release']

    def preview(self, **options):
        request = options or dict(library='sonarr', series_scope={'series_id': 9})
        result = self.post('preview', request)
        self.assertFalse(result['error'], result)
        self.assertNotIn('never-submit', str(result))
        return result['plan']

    def selection(self, plan):
        return dict(plan_id=plan['plan_id'], choices=[row['options'][0]['id'] for row in plan['rows']],
                    confirmed=True, delete_backup=True)

    def test_select_one_episode_from_season_removes_only_backup_and_preserves_seed(self):
        first, source = self.add()
        sidecar = first.with_suffix('.de.srt')
        sidecar.write_bytes(b'de')
        second, _ = self.add(2)
        special, _ = self.add(3, season=0)
        self.rows[1]['sha_scanned_at'] = 'kept'
        self.rows[2]['sha_scanned_at'] = 'special'
        self.store.set_snapshot(dict(movies=self.rows, scanned_at='original', series_count=1,
                                     episode_count=5, excluded_no_file=2), 'sonarr')
        other_seed = self.data / 'torrents' / 'seeding.mkv'
        os.link(first, other_seed)
        plan = self.preview(library='sonarr', series_scope={'series_id': 9, 'season': 1})
        self.assertEqual(len(plan['rows']), 2)
        row = plan['rows'][0]
        self.assertEqual((row['current']['score'], row['options'][0]['score']), (400, 200))
        self.assertEqual((row['current']['group'], row['options'][0]['group']), ('OLD', 'NEW'))
        self.assertFalse(self.writes)
        self.assertFalse((self.data / '.linkcheck-backups').exists())
        body = self.selection(plan)
        body['choices'].pop()
        result = self.post('apply', body)
        self.assertFalse(result['error'], result)
        changed, = result['results']
        self.assertEqual(changed['status'], 'completed', changed)
        self.assertTrue(Path(changed['target']).samefile(source))
        self.assertIn('ARR-NAMING', changed['target'])
        self.assertEqual(changed['backup'], '')
        self.assertFalse((self.data / '.linkcheck-backups' / plan['plan_id']).exists())
        self.assertFalse(first.exists())
        self.assertEqual(other_seed.read_bytes(), b'old')
        self.assertEqual(sidecar.read_bytes(), b'de')
        self.assertTrue(second.exists() and special.exists())
        self.assertEqual(len(self.writes), 1)
        merged = self.store.snapshot('sonarr')
        self.assertEqual(merged['scanned_at'], 'original')
        self.assertEqual(merged['episode_count'], 5)
        self.assertEqual(merged['excluded_no_file'], 2)
        self.assertEqual([r['id'] for r in merged['movies']], [601, 102, 103])
        self.assertEqual(merged['movies'][0]['path'], changed['target'])
        self.assertEqual(merged['movies'][0]['statuses']['tracker.test']['status'], 'linked')
        self.assertEqual(merged['movies'][1]['sha_scanned_at'], 'kept')
        self.assertEqual(merged['movies'][2], self.rows[2])
        self.scanner.assert_called_once()
        self.assertFalse(self.scanner.call_args.kwargs['deep'])
        self.assertEqual([r['id'] for r in self.scanner.call_args.kwargs['release'].files], [601, 102])
        self.assertIn(('api/v3/episode', dict(seriesId=9, seasonNumber=1, includeEpisodeFile='true')), self.queries)
        self.post('apply', body, 409)
        history = self.client.get('/api/history?kind=release&library=sonarr').get_json()
        self.assertEqual(history['total'], 2)
        self.assertNotIn('backup_id', history['items'][0]['details'])
        self.assertIn('gelöscht', history['items'][0]['summary'])

    def test_radarr_copy_command_verified_by_real_inode(self):
        target, source = self.add(movie=True)
        other = dict(id=45, title='Unrelated', sha_scanned_at='before', statuses={})
        self.store.set_snapshot(dict(movies=self.rows + [other], scanned_at='before',
                                     tracker_counts={'tracker.test': 999}))
        plan = self.preview(library='radarr', movie_id=7)
        result = self.post('apply', self.selection(plan))
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertTrue(source.samefile(self.movie['movieFile']['path']))
        self.assertFalse(target.exists())
        self.assertEqual(self.writes[0][1]['files'][0]['movieId'], 7)
        self.assertFalse((self.data / '.linkcheck-backups' / plan['plan_id']).exists())
        saved = self.store.snapshot()
        self.assertEqual(saved['movies'][1], other)
        self.assertEqual(saved['movies'][0]['path'], self.movie['movieFile']['path'])
        self.assertEqual(saved['tracker_counts'], {'tracker.test': 999})
        self.assertNotIn('api/v3/movie', [url for url, _ in self.queries])
        self.scanner.assert_called_once()
        self.assertEqual([r['id'] for r in self.scanner.call_args.kwargs['release'].files], [7])

    def test_batch_refreshes_only_affected_seasons_once_without_deep_scan(self):
        self.add()
        self.add(2, season=2)
        self.add(3, season=3)
        other = dict(self.rows[2], id=999, series_id=88, sha_scanned_at='other')
        self.store.set_snapshot(dict(movies=self.rows + [other], scanned_at='original'), 'sonarr')
        plan = self.preview()
        body = self.selection(plan)
        body['choices'].pop()
        with patch('linkcheck.scanner._hash_file', side_effect=AssertionError('Unexpected SHA')):
            result = self.post('apply', body)
        self.assertFalse(result['error'], result)
        self.assertEqual([r['status'] for r in result['results']], ['completed', 'completed'])
        self.scanner.assert_called_once()
        selection = self.scanner.call_args.kwargs['release']
        self.assertEqual([r['season'] for r in selection.files], [1, 2])
        self.assertEqual(selection.hashes, ('a' * 40,))
        # Preview and preflight need the inventory to protect seeding library paths.
        # The follow-up must not fetch it a third time or inspect unrelated torrents.
        self.assertEqual(self.queries.count(('api/v2/torrents/info', None)), 2)
        self.assertEqual(self.store.snapshot('sonarr')['movies'][2:], [self.rows[2], other])
        self.assertNotIn('api/v3/series', [url for url, _ in self.queries])
        self.assertFalse((self.data / '.linkcheck-backups' / plan['plan_id']).exists())
        self.assertIsNone(self.store._get('release_pending'))

    def test_special_episode_uses_season_zero_and_leaves_existing_backups_untouched(self):
        self.add(season=0)
        self.add(2, season=1)
        retained = self.data / '.linkcheck-backups' / ('f' * 32) / '101'
        retained.mkdir(parents=True)
        (retained / 'earlier.mkv').write_bytes(b'earlier')
        result = self.post('apply', self.selection(self.preview(library='sonarr', movie_id=101)))
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertIn(('api/v3/episode', dict(seriesId=9, seasonNumber=0, includeEpisodeFile='true')), self.queries)
        self.assertEqual((retained / 'earlier.mkv').read_bytes(), b'earlier')
        self.assertEqual(self.store.snapshot('sonarr')['movies'][1], self.rows[1])

    def test_failed_or_misassigned_followup_keeps_snapshot_and_backup(self):
        old, _ = self.add()
        plan = self.preview()
        original = self.store.snapshot('sonarr')
        def malformed(*args, **kwargs):
            result = scan(*args, **kwargs)
            result['movies'][0]['episodes'][0]['id'] += 1
            return result
        self.scanner.side_effect = malformed
        result = self.post('apply', self.selection(plan))
        self.assertIn('Nachscan fehlgeschlagen', result['error'])
        row, = result['results']
        self.assertEqual(row['status'], 'uncertain')
        self.assertEqual((Path(row['backup']) / old.name).read_bytes(), b'old')
        self.assertEqual(self.store.snapshot('sonarr'), original)
        self.scanner.assert_called_once()
        event = self.store.list_history(kind='release')['items'][0]
        self.assertEqual(event['details']['backup_id'], Path(row['backup']).relative_to(self.data).as_posix())

    def test_only_exact_verified_source_can_release_its_own_backup(self):
        self.add()
        old, _ = self.add(2)
        plan = self.preview()
        def wrong_hash(*args, **kwargs):
            result = scan(*args, **kwargs)
            result['verified_links'][602] = {('b' * 40, self.candidates[1]['path'])}
            return result
        self.scanner.side_effect = wrong_hash
        result = self.post('apply', self.selection(plan))
        good, bad = result['results']
        self.assertEqual((good['status'], good['backup']), ('completed', ''))
        self.assertEqual(bad['status'], 'uncertain')
        self.assertEqual((Path(bad['backup']) / old.name).read_bytes(), b'old')
        self.assertFalse((self.data / '.linkcheck-backups' / plan['plan_id'] / '101').exists())
        self.assertNotIn('verified_links', self.store.snapshot('sonarr'))

    def test_write_failure_after_successful_import_never_discards_backup(self):
        old, source = self.add(movie=True)
        plan = self.preview(library='radarr', movie_id=7)
        with patch.object(self.store, 'set_snapshot', side_effect=OSError()):
            result = self.post('apply', self.selection(plan))
        row, = result['results']
        self.assertIn('Nachscan fehlgeschlagen', result['error'])
        self.assertEqual(row['status'], 'uncertain')
        self.assertTrue(source.samefile(row['target']))
        self.assertEqual((Path(row['backup']) / old.name).read_bytes(), b'old')
        self.assertEqual(self.store.snapshot()['movies'][0]['path'], str(old))

    def test_changed_new_file_between_refresh_and_cleanup_protects_old_version(self):
        old, source = self.add()
        plan = self.preview()
        save = self.store.set_snapshot
        def detach(snapshot, library):
            save(snapshot, library)
            path = Path(snapshot['movies'][0]['path'])
            path.unlink()
            path.write_bytes(source.read_bytes())
        with patch.object(self.store, 'set_snapshot', side_effect=detach):
            result = self.post('apply', self.selection(plan))
        row, = result['results']
        self.assertEqual(row['status'], 'uncertain')
        self.assertFalse(source.samefile(row['target']))
        self.assertEqual((Path(row['backup']) / old.name).read_bytes(), b'old')

    def test_failed_cleanup_warns_without_undoing_new_hardlink(self):
        old, source = self.add(movie=True)
        plan = self.preview(library='radarr', movie_id=7)
        with patch('linkcheck.release_manager.discard_backup', side_effect=PermissionError()):
            result = self.post('apply', self.selection(plan))
        row, = result['results']
        self.assertEqual(row['status'], 'completed', result)
        self.assertIn('Bereinigung unvollständig', row['message'])
        self.assertEqual((Path(row['backup']) / old.name).read_bytes(), b'old')
        self.assertTrue(source.samefile(row['target']))
        self.assertIn('backup_id', self.store.list_history(kind='release')['items'][0]['details'])

    def test_single_episode_preview_and_no_implicit_or_forged_authorization(self):
        self.add()
        self.add(2)
        plan = self.preview(library='sonarr', movie_id=102)
        self.assertEqual([r['id'] for r in plan['rows']], [102])
        body = self.selection(plan)
        self.post('apply', {k: v for k, v in body.items() if k != 'delete_backup'}, 409)
        for bad in [dict(confirmed=False), dict(confirmed=1), dict(delete_backup=False), dict(delete_backup=1),
                    dict(choices=body['choices'] * 2),
                    dict(choices=[]), dict(choices=['unknown']), dict(path='file'), dict(plan_id='old')]:
            self.post('apply', dict(body, **bad), 409)
        self.store.set_preferences(['other.test'], 'any')
        self.post('apply', body, 409)
        self.assertFalse(self.writes)

    def test_conflicting_episode_mapping_and_sha_copy_not_offered(self):
        self.add(new=b'old')
        self.add(2)
        self.candidates[1]['episodes'].append(dict(id=201, seriesId=9))
        plan = self.preview()
        self.assertFalse(any(row['options'] for row in plan['rows']))
        self.assertIn('identisch', plan['rows'][0]['reason'])
        self.assertFalse(self.writes)

    def test_one_inventory_and_unreadable_candidate_does_not_hide_other_episodes(self):
        self.add(new=b'xxx')
        self.add(2)
        with patch('linkcheck.repair_plan._Planner.digest', side_effect=OSError()):
            plan = self.preview()
        self.assertIn('SHA-Vergleich', plan['rows'][0]['reason'])
        self.assertFalse(plan['rows'][0]['options'])
        self.assertEqual(len(plan['rows'][1]['options']), 1)
        self.assertEqual(sum(route == 'api/v2/torrents/info' for route, _ in self.queries), 1)
        self.assertFalse(self.writes)

    def test_same_path_claimed_by_another_file_outside_selection_is_protected(self):
        old, _ = self.add()
        self.add(2)
        self.episodes[1]['episodeFile']['path'] = str(old)
        plan = self.preview(library='sonarr', movie_id=101)
        self.assertFalse(plan['rows'][0]['options'])
        self.assertIn('mehreren', plan['rows'][0]['reason'])
        self.assertFalse(self.writes)

    def test_changed_source_and_changed_target_do_not_block_other_files(self):
        old, _ = self.add()
        _, source = self.add(2)
        self.add(3)
        plan = self.preview()
        old.write_bytes(b'stale')
        source.write_bytes(b'changed source')
        result = self.post('apply', self.selection(plan))
        self.assertEqual([r['status'] for r in result['results']], ['failed', 'failed', 'completed'], result)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.writes[0][1]['files'][0]['episodeIds'], [203])

    def test_swap_or_tracker_progress_change_after_preview_stops_before_writing(self):
        self.add()
        self.add(2)
        plan = self.preview()
        self.candidates[0]['episodes'][0]['id'] = 202
        self.files[1]['progress'] = .99
        result = self.post('apply', self.selection(plan))
        self.assertEqual([r['status'] for r in result['results']], ['failed', 'failed'])
        self.assertFalse(self.writes)

    def test_noop_timeout_or_copy_is_never_reported_as_hardlink(self):
        self.add()
        for mode in ('noop', 'timeout', 'copy'):
            with self.subTest(mode=mode):
                self.mode = mode
                plan = self.preview()
                result = self.post('apply', self.selection(plan))
                row, = result['results']
                self.assertEqual(row['status'], 'uncertain', row)
                self.assertTrue(Path(row['backup']).is_dir())
        self.assertEqual(len(self.writes), 3)

    def test_preview_in_read_only_mode_cannot_apply(self):
        self.add()
        self.open(repair_enabled=False)
        plan = self.preview()
        self.post('apply', self.selection(plan), 403)
        self.assertFalse(self.writes)

    def test_expiry_and_stale_arr_settings_are_checked_before_writes(self):
        self.add()
        plan = self.preview()
        self.app.extensions['linkcheck_releases'].job['expires'] = 0
        self.post('apply', self.selection(plan), 409)
        plan = self.preview()
        self.hardlinks = False
        self.assertIn('Hardlinks', self.post('apply', self.selection(plan))['error'])
        self.assertFalse(self.writes)

    def test_library_path_seeding_discovered_after_preview_blocks_replacement(self):
        old, _ = self.add()
        plan = self.preview()
        with patch('linkcheck.release_sources.library_sources', return_value={old}):
            result = self.post('apply', self.selection(plan))
            self.assertEqual(result['results'][0]['status'], 'failed')
            self.assertFalse(self.preview()['rows'][0]['options'])
        self.assertFalse(self.writes)
        self.assertEqual(old.read_bytes(), b'old')

    def test_ambiguous_request_stops_subsequent_writes_and_leaves_backup(self):
        old, _ = self.add()
        other, _ = self.add(2)
        plan = self.preview()
        self.mode = 'timeout'
        result = self.post('apply', self.selection(plan))
        self.assertIn('ausgelassen', result['error'])
        self.assertEqual(result['results'][0]['status'], 'uncertain')
        self.assertTrue((Path(result['results'][0]['backup']) / old.name).samefile(old))
        self.assertEqual(other.read_bytes(), b'old')
        self.assertEqual(len(self.writes), 1)

    def test_pending_restart_keeps_recovery_location_in_history_without_resubmitting(self):
        manager = self.app.extensions['linkcheck_releases']
        saved = '.linkcheck-backups/' + 'a' * 32 + '/84'
        manager._checkpoint(dict(library='sonarr', title='Episode', backup_id=saved))
        self.open()
        self.open()
        events = self.store.list_history(kind='release')
        self.assertEqual(events['total'], 1)
        self.assertEqual(events['items'][0]['details']['backup_id'], saved)
        self.assertFalse(self.writes)

    def test_failed_or_unsafe_backup_prevents_command(self):
        self.add()
        plan = self.preview()
        (self.data / '.linkcheck-backups').write_text('occupied')
        result = self.post('apply', self.selection(plan))
        self.assertEqual(result['results'][0]['status'], 'failed')
        self.assertFalse(self.writes)
