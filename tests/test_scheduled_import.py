"""Scheduled searches use real local files and simulated Arr, Qui and qBittorrent clients."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from linkcheck import instances
from linkcheck.app import create_app
from linkcheck.scheduled_import import ScheduledImports
from linkcheck.torrent_meta import parse_torrent
from tests import test_qui_search_manager as films, test_series_flow as series


def schedule(app, target, category, tags):
    scheduler = app.extensions['linkcheck_automation']
    keys = ('id', 'mode', 'hours', 'time', 'enabled', 'deep', 'auto_search', 'auto_repair')
    rows = [{k: row[k] for k in keys} for row in scheduler.public()['schedules']]
    chosen = next(row for row in rows if row['id'] == target)
    chosen.update(enabled=True, mode='interval', hours=1, auto_search=True,
                  auto_import=True, import_category=category, import_tags=tags)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    scheduler.configure(dict(timezone='UTC', schedules=rows), now)
    due = now + timedelta(hours=1)
    scheduler.tick(due)
    scheduler.manager.thread.join(10)
    if scheduler.manager.thread.is_alive():
        raise AssertionError('Import worker still running')
    scheduler.tick(due)
    return next(row for row in scheduler.public()['schedules'] if row['id'] == target)


class ScheduledFilmTests(unittest.TestCase):
    tearDown = films.QuiSearchManagerTests.tearDown

    def setUp(self):
        films.QuiSearchManagerTests.setUp(self)
        self.config = replace(self.config, repair_enabled=True)
        Path(self.config.torrent_root).mkdir()
        Path(self.config.config_dir).mkdir(exist_ok=True)
        self.client.data = films.torrent(content=b'local film')
        self.store.set_preferences(['rocket.example'], 'any')
        registry = instances.initial(self.config)
        default = registry['instances']['radarr'][0]
        registry['instances']['radarr'].append(dict(default, id='uhd', name='4K', add_tags=['UHD'],
                                                     remove_tags=['HD'], radarr_url='http://4k.example'))
        default.update(add_tags=['HD'])
        with self.store.lock, self.store.db:
            self.store._put('arr_instances', registry)
        for movie in self.snapshot['movies']:
            movie['statuses'] = {'rocket.example': dict(status='missing')}
        self.current = deepcopy(self.snapshot)
        self.current['complete'] = True
        self.current['movies'] = self.current['movies'][:1]
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: deepcopy(self.current))
        self.qbit = MagicMock()
        self.qbit.import_options.return_value = dict(categories=[
            dict(name='4K', save_path=str(Path(self.config.torrent_root) / '4K'))], tags=['UHD', 'HD', 'auto'])
        self.qbit.torrent_by_hash.return_value = None
        self.enterContext(patch('linkcheck.torrent_import_manager.QbitClient', return_value=self.qbit))
        self.enterContext(patch('linkcheck.torrent_import_plan.RadarrClient', return_value=self.radarr))
        self.write = self.enterContext(patch('linkcheck.torrent_import_manager.execute_import', return_value=dict(
            verified=True, started=True, stopped=False, tracker_domains=['rocket.example'], complete=True)))

    def due(self):
        return schedule(self.app, 'radarr:uhd', '4K', ['auto', 'HD'])

    def test_import_scoped_to_inactive_instance_including_history_snapshot_and_tags(self):
        before = self.store.snapshot()
        row = self.due()
        self.assertIn('1 hinzugefügt', row['last_report'], row)
        self.write.assert_called_once()
        config, plan = self.write.call_args.args[:2]
        self.assertEqual(config.radarr_url, 'http://4k.example')
        self.assertEqual(plan['category'], '4K')
        self.assertCountEqual(plan['tags'], ['auto', 'UHD'])
        self.assertEqual(self.store.active_instance('radarr'), 'default')
        self.assertEqual(self.store.snapshot(), before)
        self.assertEqual(self.store.snapshot(instance_id='uhd')['movies'][0]['statuses']['rocket.example']['status'], 'linked')
        self.assertFalse(self.store.list_history(kind='import')['items'])
        self.assertIsNone(self.store._get(self.manager._key('job')))
        registry = self.store.instance_registry()
        registry['active_instances']['radarr'] = 'uhd'
        with self.store.lock, self.store.db:
            self.store._put('arr_instances', registry)
        self.assertEqual(self.store.list_history(kind='import')['items'][0]['status'], 'success')
        history = self.store.list_history(kind='qui')['items'][0]['details']['qui_search_result']
        self.assertEqual(history['candidates'][0]['auto_import']['status'], 'added')
        self.assertNotIn('private-key', str(history))

    def test_incomplete_last_batch_invalidates_all_earlier_hits(self):
        self.current['movies'].append(self.snapshot['movies'][1])
        def partial(movie):
            self.client.response['complete'] = movie['id'] != 2
        self.client.search_hook = partial
        with patch('linkcheck.qui_search_manager.MAX_JOB_CANDIDATES', 1):
            row = self.due()
        self.assertEqual(row['last_status'], 'partial')
        self.assertIn('unvollständiger Suche', row['last_report'])
        self.qbit.import_options.assert_not_called()
        self.write.assert_not_called()

    def test_changed_torrent_does_not_write(self):
        def swap():
            if len(self.client.auto_downloads) == 2:
                self.client.data = self.client.data.replace(b'Film.mkv', b'Test.mkv')
        self.client.download_hook = swap
        row = self.due()
        self.assertIn('1 Fehler', row['last_report'])
        self.write.assert_not_called()

    def test_missing_tag_does_not_write(self):
        self.qbit.import_options.return_value['tags'] = ['HD']
        self.assertIn('nicht mehr aktuell', self.due()['last_report'])
        self.write.assert_not_called()

    def test_category_without_safe_path_is_skipped(self):
        self.qbit.import_options.return_value['categories'][0]['save_path'] = ''
        row = self.due()
        self.assertIn('Zielpfad', row['last_report'])
        self.assertEqual(row['last_status'], 'partial')
        self.write.assert_not_called()

    def test_disabling_at_final_target_check_stops_before_writing(self):
        from linkcheck.torrent_import_manager import TorrentImportManager
        original = TorrentImportManager.path_suggestion
        scheduler = self.app.extensions['linkcheck_automation']
        def lookup(manager, *args, **kwargs):
            result = original(manager, *args, **kwargs)
            if self.qbit.torrent_by_hash.call_count == 2:
                keys = ('id', 'mode', 'hours', 'time', 'enabled', 'deep', 'auto_search', 'auto_repair')
                draft = [{k: row[k] for k in keys} for row in scheduler.public()['schedules']]
                scheduler.configure(dict(timezone='UTC', schedules=draft), datetime.now(timezone.utc))
            return result
        with patch.object(TorrentImportManager, 'path_suggestion', lookup):
            row = self.due()
        self.assertFalse(row['auto_import'])
        self.assertEqual(row['last_status'], 'partial')
        self.write.assert_not_called()

    def test_duplicate_across_batches_only_processed_once(self):
        self.current['movies'].append(self.snapshot['movies'][1])
        self.qbit.torrent_by_hash.return_value = dict(progress=1)
        with patch('linkcheck.qui_search_manager.MAX_JOB_CANDIDATES', 1):
            row = self.due()
        self.assertIn('1 vorhanden, 1 übersprungen', row['last_report'])
        self.qbit.torrent_by_hash.assert_called_once()
        self.write.assert_not_called()

    def test_missing_sidecars_are_never_scheduled_for_import(self):
        self.assertFalse(ScheduledImports._eligible(dict(verification=dict(
            status='matched', film_complete=True, complete=False, missing_nfo_count=1))))


class ScheduledSeriesTests(unittest.TestCase):
    join = series.SeriesFlowTests.join

    def test_real_scan_and_verified_pack_use_one_queue_and_link_all_episodes(self):
        series.SeriesFlowTests.setUp(self)
        self.import_scheduled_pack()
        self.search.search_tv.assert_called_once()

    def test_scheduled_season_pack_links_uncovered_special_once_without_episode_fallback(self):
        series.SeriesFlowTests.setUp(self)
        series.SeriesFlowTests.season_with_special(self)
        self.search.search_tv.side_effect = lambda show, indexers, season, episode: (
            deepcopy(self.search.response) if (season, episode) == (1, None)
            else dict(complete=True, candidates=[]))
        self.import_scheduled_pack()
        requests = [c.args[2:] for c in self.search.search_tv.call_args_list]
        self.assertIn((1, None), requests)
        self.assertTrue(all(episode is None for season, episode in requests), requests)

    def import_scheduled_pack(self):
        self.app.extensions['linkcheck_qui_search'].save_mappings({'tracker.example': [11]})
        self.store.set_preferences(['tracker.example'], 'any')
        destination = self.torrents / 'TV'
        self.qbit.import_options.return_value = dict(categories=[dict(name='TV', save_path=str(destination))],
                                                      tags=['serie'])
        meta = parse_torrent(self.search.data)
        self.qbit.files.return_value = [dict(name=f['relative_path'], size=f['length'], progress=1, priority=1)
                                        for f in meta['files']]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/announce')]
        checking = False

        def recheck(*args, **kwargs):
            nonlocal checking
            checking = True

        def lookup(infohash):
            nonlocal checking
            if not self.qbit.add_torrent_stopped.called:
                return None
            state = 'checkingUP' if checking else 'stalledUP' if self.qbit.start_import.called else 'stoppedUP'
            checking = False
            return dict(hash=infohash, state=state, save_path=str(destination), download_path='',
                        auto_tmm=False, category='TV', tags='serie', progress=1, amount_left=0,
                        total_size=meta['total_length'])
        self.qbit.torrent_by_hash.side_effect = lookup
        self.qbit.recheck.side_effect = recheck
        self.enterContext(patch('linkcheck.torrent_import_fs._RECHECK_TIMEOUT', 2))
        row = schedule(self.app, 'sonarr:default', 'TV', ['serie'])
        self.assertIn('1 hinzugefügt', row['last_report'], row)
        self.qbit.add_torrent_stopped.assert_called_once()
        self.qbit.start_import.assert_called_once_with(meta['infohash'])
        for file, item in zip(self.files, meta['files']):
            self.assertTrue(Path(file['movieFile']['path']).samefile(destination / item['relative_path']))
        self.assertEqual(self.store.snapshot(), self.previous)
