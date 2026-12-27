"""Scheduled repairs consume a fresh, unambiguous in-memory SHA claim only."""

import os
from dataclasses import replace
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from linkcheck import instances
from linkcheck.app import ScanManager
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.repair_manager import RepairManager, run_scheduled_repairs
from linkcheck.scan_actions import ScanActions
from linkcheck.scanner import scan
from linkcheck.store import Store


class ScheduledRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd() if os.name == 'nt' else None)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for directory in ('movies', 'series', 'torrents', 'config'):
            (self.root / directory).mkdir()
        self.config = Config('http://movies.example', '', 'movie-key', 'http://client.example', '', '',
                             str(self.root), str(self.root / 'movies'), str(self.root / 'torrents'),
                             str(self.root / 'config'), sonarr_url='http://series.example',
                             sonarr_api_key='series-key', series_root=str(self.root / 'series'), repair_enabled=True)
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.scans = ScanManager(self.config, self.store, scan)
        self.scans.state.update(running=True, scheduled_instance='default')
        self.repairs = RepairManager(self.config, self.store, self.scans)
        self.tracker = 'tracker.example'
        self.source = self.root / 'torrents' / 'Release.mp4'
        self.source.write_bytes(b'identical source and library video')
        self.target = self.root / 'movies' / 'Film.mp4'
        self.target.write_bytes(self.source.read_bytes())
        self.sidecar = self.target.with_suffix('.nfo')
        self.sidecar.write_bytes(b'existing library metadata')
        self.source.with_suffix('.nfo').write_bytes(b'torrent nfo')
        self.source.with_suffix('.de.srt').write_bytes(b'subtitles')
        self.live = dict(id=14, year=2020, title='Film', hasFile=True,
                         movieFile=dict(path=str(self.target), size=self.target.stat().st_size))
        self.radarr = self.enterContext(patch('linkcheck.scanner.RadarrClient')).return_value
        self.radarr.movies.return_value = [self.live]
        self.live_radarr = self.enterContext(patch('linkcheck.repair_plan.RadarrClient')).return_value
        self.live_radarr._request.return_value.json.return_value = self.live
        self.qbit = self.enterContext(patch('linkcheck.scanner.QbitClient')).return_value
        self.enterContext(patch('linkcheck.repair_plan.QbitClient', return_value=self.qbit))
        self.torrent = dict(hash='a' * 40, name='Release', save_path=str(self.source.parent),
                            progress=1, state='stalledUP')
        self.qbit.torrents.return_value = [self.torrent]
        self.qbit.torrent_by_hash.return_value = self.torrent
        self.qbit.trackers.return_value = [dict(url=f'https://{self.tracker}/private/announce')]
        self.qbit.files.return_value = [dict(name=p.name, size=p.stat().st_size, progress=1)
                                        for p in self.source.parent.iterdir()]

    def scan(self, library='radarr', deep=True):
        self.store.repair_evidence = {}
        snapshot = scan(self.config, self.store, self.scans.progress, self.scans.cancel, deep=deep,
                        library=library, repair_evidence=self.store.repair_evidence)
        self.assertTrue(snapshot['complete'], snapshot['warnings'])
        self.store.set_snapshot(snapshot, library)
        return snapshot

    def repair(self, library='radarr', enabled=lambda: True, config=None):
        return run_scheduled_repairs(self.repairs, config or self.config, self.store, library,
                                     [(14, self.tracker)], enabled)

    def test_scheduled_worker_repairs_and_records_only_its_inactive_instance(self):
        registry = instances.initial(self.config)
        rows = registry['instances']['radarr']
        rows.append(dict(rows[0], id='extra', name='Extra', radarr_api_key='extra-key'))
        self.store.set_settings({}, instance_registry=registry)
        config = instances.resolve(self.config, registry, dict(registry['active_instances'], radarr='extra'))
        self.store.register_trackers([self.tracker])
        self.store.set_preferences([self.tracker], 'any')
        idle = Mock()
        idle.public.return_value = dict(blocked=False, plan=None, pending_imports=[])
        actions = ScanActions(self.scans, self.repairs, idle, None, idle, SimpleNamespace(pending=[], plan=None))
        followup = actions.prepare(config, 'radarr', 'extra', dict(auto_repair=True), lambda flag: True)
        self.scans.state.update(running=False)
        with patch.object(self.scans, 'progress', wraps=self.scans.progress) as updates:
            self.assertTrue(self.scans.start(deep=True, scheduled_instance='extra',
                                             scheduled_config=config, followup=followup))
            self.scans.thread.join(10)
        self.assertFalse(self.scans.thread.is_alive())
        self.assertEqual(self.scans.status()['kind'], 'scan')
        steps = [call.args[0] for call in updates.call_args_list if call.args[0]['phase'] == 'automation_repair']
        self.assertEqual({step.get('cancellable') for step in steps}, {True, False})
        self.assertTrue(self.source.samefile(self.target))
        self.assertIsNone(self.store.snapshot())
        self.assertEqual(self.store.list_history()['total'], 0)
        snapshot = self.store.snapshot(instance_id='extra')
        self.assertEqual(snapshot['movies'][0]['statuses'][self.tracker]['status'], 'linked')
        self.assertNotIn('sha256:', repr(snapshot))
        registry['active_instances']['radarr'] = 'extra'
        self.store.set_settings({}, instance_registry=registry)
        self.assertEqual([e['kind'] for e in self.store.list_history()['items']], ['repair', 'sha'])

    def test_quick_scan_reuses_sha_then_links_only_video(self):
        self.scan()
        self.scan(deep=False)
        self.assertEqual(self.repair(), dict(repaired=1, skipped=0, failed=0))
        self.assertTrue(self.target.samefile(self.source))
        self.assertEqual(self.sidecar.read_bytes(), b'existing library metadata')
        self.assertEqual(set(self.target.parent.iterdir()), {self.target, self.sidecar})
        self.qbit.add_tags.assert_not_called()
        self.qbit.remove_tags.assert_not_called()
        self.live_radarr._request.assert_called_once_with('GET', 'api/v3/movie/14')
        self.qbit.torrent_by_hash.assert_called_once_with('a' * 40)
        movie, = self.store.snapshot()['movies']
        self.assertEqual(movie['statuses'][self.tracker]['status'], 'linked')
        event, = self.store.list_history()['items']
        self.assertIn('Automatik', event['title'])
        self.assertTrue(event['details']['verified'])
        self.assertNotIn('private', repr(event))
        self.assertTrue(self.scans.state['running'])

    def test_sonarr_checks_episode_assignment_and_keeps_radarr_snapshot(self):
        saved = self.scan()
        self.target = self.root / 'series' / 'Episode.mp4'
        self.target.write_bytes(self.source.read_bytes())
        episode = dict(self.live, series_id=18, series_title='Show', tvdb_id=23, season=2, sonarr_url='',
                       episodes=[dict(id=5, season=2, number=5)], movieFile=dict(path=str(self.target)))
        sonarr = self.enterContext(patch('linkcheck.sonarr.SonarrClient')).return_value
        sonarr.library.return_value = dict(files=[episode], series_count=1, episode_count=1,
                                           excluded_no_file=0, no_file_episodes=[])
        live = self.enterContext(patch('linkcheck.repair_plan.SonarrClient')).return_value
        self.scan('sonarr')
        live.series_files.return_value = [dict(episode, season=3)]
        self.assertEqual(self.repair('sonarr')['skipped'], 1)
        self.assertFalse(self.target.samefile(self.source))
        live.series_files.return_value = [episode]
        self.assertEqual(self.repair('sonarr')['repaired'], 1)
        self.assertTrue(self.target.samefile(self.source))
        self.assertEqual(self.store.snapshot(), saved)
        self.assertEqual(self.store.snapshot('sonarr')['movies'][0]['statuses'][self.tracker]['status'], 'linked')

    def test_ambiguous_source_and_plain_size_candidates_never_repair(self):
        self.scan(deep=False)
        self.assertEqual(self.repair()['skipped'], 1)
        self.qbit.torrents.return_value.append(dict(self.torrent, hash='b' * 40))
        self.scan()
        self.assertEqual(self.repair()['skipped'], 1)
        self.assertFalse(self.source.samefile(self.target))
        self.qbit.torrent_by_hash.assert_not_called()

    def test_digest_cache_alone_cannot_authorize_a_replacement(self):
        self.scan()
        target_sig, _, source_sig, _, _ = self.store.repair_evidence[(14, self.tracker)]
        for signature in (target_sig, source_sig):
            self.store.hash_put(signature, '0' * 64)
        self.scan(deep=False)
        self.assertEqual(self.repair(), dict(repaired=0, failed=1, skipped=0))
        self.assertFalse(self.source.samefile(self.target))
        self.assertEqual(self.store.list_history()['items'][0]['status'], 'error')
        self.assertEqual(self.store.snapshot()['movies'][0]['statuses'][self.tracker]['status'], 'copy')

    def test_duplicate_library_path_is_not_repaired(self):
        self.radarr.movies.return_value.append(dict(self.live, id=15))
        self.scan()
        self.assertEqual(self.repair()['skipped'], 1)
        self.assertFalse(self.source.samefile(self.target))
        self.qbit.torrent_by_hash.assert_not_called()

    def test_changed_source_or_target_after_scan_is_not_replanned(self):
        self.scan()
        self.torrent['state'] = 'moving'
        self.assertEqual(self.repair()['skipped'], 1)
        self.torrent['state'] = 'uploading'
        self.qbit.torrent_by_hash.return_value = dict(self.torrent, hash='b' * 40)
        self.assertEqual(self.repair()['skipped'], 1)
        self.qbit.torrent_by_hash.return_value = self.torrent
        for path in (self.source, self.target):
            replacement = path.with_suffix('.new')
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
            self.assertEqual(self.repair()['skipped'], 1)
        self.assertFalse(self.source.samefile(self.target))

    def test_no_global_permission_cancel_or_pending_manual_plan(self):
        self.scan()
        with self.assertRaises(ClientError):
            self.repair(config=replace(self.config, repair_enabled=False))
        self.scans.cancel.set()
        self.assertEqual(self.repair()['skipped'], 1)
        self.assertTrue(self.scans.cancel.is_set())
        self.scans.cancel.clear()
        plan = self.repairs._plan = dict(id='manual')
        self.repairs._expires = time.monotonic() + 60
        self.assertEqual(self.repair()['skipped'], 1)
        self.assertIs(self.repairs._plan, plan)
        self.assertFalse(self.source.samefile(self.target))
        self.qbit.torrent_by_hash.assert_not_called()

    def test_disabled_during_sha_rolls_back_staging(self):
        self.scan()
        before = self.target.stat().st_ino

        def enabled():
            state = self.scans.status()
            return state['phase'] != 'automation_repair' or not state.get('bytes_done')

        self.assertEqual(self.repair(enabled=enabled)['skipped'], 1)
        self.assertEqual(self.target.stat().st_ino, before)
        self.assertFalse(self.source.samefile(self.target))
        self.assertFalse(list(self.target.parent.glob('.linkcheck-*')))
        self.assertFalse(list((self.root / 'config' / 'repairs').glob('*.json')))

    def test_pending_journal_blocks_following_repairs(self):
        self.scan()
        (self.root / 'config' / 'repairs' / ('a' * 32 + '.json')).write_text('{}')
        with self.assertRaises(ClientError):
            self.repair()
        self.assertTrue(self.repairs.public()['blocked'])
        event, = self.store.list_history()['items']
        self.assertEqual(event['status'], 'error')
        self.assertTrue(event['details']['blocked'])
        self.assertFalse(self.source.samefile(self.target))
