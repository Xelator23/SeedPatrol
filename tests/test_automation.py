import tempfile
import threading
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from linkcheck.app import create_app
from linkcheck.automation import _next
from linkcheck.config import Config
from linkcheck.scan_actions import _targets
from linkcheck.store import Store


class AutomationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for folder in ('movies', 'tv', 'torrents'):
            (root / folder).mkdir()
        self.config = Config('http://films', '', 'film-secret', 'http://qbit', '', '', tmp.name,
                             str(root / 'movies'), str(root / 'torrents'), tmp.name, sonarr_url='http://tv',
                             sonarr_api_key='tv-secret', series_root=str(root / 'tv'))
        self.store = Store(root / 'automation.sqlite3')
        self.addCleanup(self.store.close)
        self.scanner = Mock(return_value=dict(movies=[], complete=True))
        self.now = datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc)
        self.headers = {'X-LinkCheck-Request': '1'}
        self.launch()

    def launch(self):
        app = create_app(self.config, self.store, self.scanner)
        self.client = app.test_client()
        self.manager = app.extensions['linkcheck_manager']
        self.vault = app.extensions['linkcheck_seedvault']
        self.scheduler = app.extensions['linkcheck_automation']
        self.addCleanup(self.scheduler.stop)

    def draft(self):
        data = self.scheduler.public()
        fields = ('id', 'mode', 'hours', 'time', 'enabled', 'deep', 'auto_search', 'auto_repair')
        return dict(timezone='Europe/Berlin', schedules=[{k: row[k] for k in fields}
                                                        for row in data['schedules']])

    def join(self):
        self.manager.thread.join(5)
        self.assertFalse(self.manager.thread.is_alive())

    def actions_setup(self, **flags):
        self.config = replace(self.config, repair_enabled=True, qui_url='http://qui',
                              qui_api_key='qui-secret', qui_instance_id=1)
        self.launch()
        self.store.register_trackers(['one', 'two'])
        self.store.set_preferences(['one', 'two'], 'any')
        with self.store.lock, self.store.db:
            self.store._put(self.scheduler.actions.search._key('mappings'), dict(one=[1], two=[2]))
        draft = self.draft()
        draft['schedules'][0].update(enabled=True, mode='interval', hours=1, **flags)
        self.scheduler.configure(draft, self.now)
        self.scanner.return_value = dict(complete=True, movies=[
            dict(id=1, path='/a.mkv', statuses=dict(one=dict(status='copy', torrent_names=['A']),
                                                     two=dict(status='missing'))),
            dict(id=2, path='/b.mkv', statuses=dict(one=dict(status='linked'), two=dict(status='missing'))),
        ])
        return draft

    def run_due(self):
        due = self.now + timedelta(hours=1)
        self.scheduler.tick(due)
        self.join()
        self.scheduler.tick(due)
        return self.scheduler.public()['schedules'][0]

    def test_auto_import_is_opt_in_per_instance_and_bound_to_the_torrent_connection(self):
        draft = self.actions_setup(auto_search=True)
        default = self.client.get('/api/automation').json['schedules'][0]
        self.assertFalse(default['auto_import'])
        self.assertEqual(default['import_category'], '')
        self.assertEqual(default['import_tags'], [])
        self.assertEqual(default['tag_rules'], {'add_tags': [], 'remove_tags': []})
        draft['schedules'][0].update(auto_import=True, import_category='cross-seed',
                                     import_tags=['SeedPatrol', '1080p'])
        draft['schedules'][1].update(enabled=True, mode='interval', hours=12)
        self.scheduler.configure(draft, self.now)
        draft['schedules'][1].update(auto_search=True, auto_import=True, import_category='series', import_tags=[])
        result = self.client.put('/api/automation', headers=self.headers, json=draft)
        self.assertEqual(result.status_code, 200, result.json)
        self.launch()
        movies, tv, vault = self.client.get('/api/automation').json['schedules']
        self.assertTrue(movies['auto_import'] and tv['auto_import'])
        self.assertEqual((movies['import_category'], movies['import_tags']), ('cross-seed', ['SeedPatrol', '1080p']))
        self.assertEqual((tv['import_category'], tv['import_tags']), ('series', []))
        self.assertEqual(movies['next_run'], default['next_run'])
        self.assertFalse(vault['auto_import'])
        self.assertNotIn('import_connection', movies)
        self.config = replace(self.config, qbit_url='http://other')
        self.launch()
        movies, tv, _ = self.scheduler.public()['schedules']
        self.assertFalse(movies['auto_import'] or tv['auto_import'])
        self.assertEqual(movies['import_tags'], ['SeedPatrol', '1080p'])
        self.assertEqual(movies['import_category'], 'cross-seed')
        with patch.object(self.scheduler.actions, 'prepare', return_value=None) as prepare:
            self.run_due()
            self.assertFalse(prepare.call_args.args[3]['auto_import'])
        self.scheduler.configure(draft, self.now)
        self.assertTrue(self.scheduler.public()['schedules'][0]['auto_import'])
        # A previous version of the settings form cannot authorize unattended imports.
        self.scheduler.configure(self.draft(), self.now)
        movies = self.scheduler.public()['schedules'][0]
        self.assertFalse(movies['auto_import'])
        self.assertEqual(movies['import_category'], 'cross-seed')

    def test_auto_import_rejects_bad_options_and_missing_permissions_atomically(self):
        draft = self.actions_setup(auto_search=True)
        before = self.scheduler.public()
        valid = dict(draft['schedules'][0], auto_import=True, import_category='cross-seed', import_tags=['Films'])
        for field, value in [
                ('enabled', False), ('auto_search', False), ('auto_import', 1), ('import_connection', 'fake'),
                ('import_category', None), ('import_category', ''), ('import_category', '    '),
                ('import_category', 'bad\nname'), ('import_category', 'x' * 201),
                ('import_tags', 'tag'), ('import_tags', [1]), ('import_tags', ['a', 'a']),
                ('import_tags', ['a,b']), ('import_tags', [' x ']), ('import_tags', ['x' * 129]),
                ('import_tags', [str(i) for i in range(101)]),
                ('import_tags', ['x' * 100 + str(i) for i in range(90)])]:
            with self.subTest(field=field, value=value):
                draft['schedules'][0] = {**valid, field: value}
                self.assertEqual(self.client.put('/api/automation', headers=self.headers, json=draft).status_code, 400)
        self.assertEqual(self.scheduler.public(), before)
        draft['schedules'][0] = valid
        self.config = replace(self.config, repair_enabled=False)
        self.launch()
        self.assertTrue(self.scheduler.public()['schedules'][0]['import_hint'])
        self.assertEqual(self.client.put('/api/automation', headers=self.headers, json=draft).status_code, 400)
        valid['auto_import'] = False
        self.assertEqual(self.client.put('/api/automation', headers=self.headers, json=draft).status_code, 200)

    def test_scheduled_import_permission_can_only_narrow_during_a_run(self):
        draft = self.actions_setup(auto_search=True, auto_import=True, import_category='films', import_tags=['HD'])
        for hour, edit in enumerate([dict(auto_import=False), dict(import_tags=['4K']), dict(import_category='new')], 1):
            with self.subTest(edit=edit), patch.object(self.scheduler.actions, 'prepare', return_value=None) as prepare:
                due = self.now + timedelta(hours=hour)
                self.scheduler.tick(due)
                self.join()
                enabled = prepare.call_args.args[-1]
                self.assertTrue(enabled('auto_import'))
                draft['schedules'][1].update(import_category='tv')
                self.scheduler.configure(draft, due)
                self.assertTrue(enabled('auto_import'))
                changes = [dict(draft['schedules'][0], **edit), *draft['schedules'][1:]]
                self.scheduler.configure(dict(draft, schedules=changes), due)
                self.assertFalse(enabled('auto_import'))
                self.assertTrue(enabled('auto_search'))
                self.scheduler.configure(draft, due)
                self.assertFalse(enabled('auto_import'))
                self.scheduler.tick(due)

    def test_followups_require_explicit_permission_and_can_always_be_disabled(self):
        draft = self.draft()
        for flag in ('auto_repair', 'auto_search'):
            draft['schedules'][0][flag] = True
            self.assertEqual(self.client.put('/api/automation', headers=self.headers, json=draft).status_code, 400)
            draft['schedules'][0][flag] = False
        draft = self.actions_setup(auto_search=True, auto_repair=True)
        self.launch()
        row = self.client.get('/api/automation').json['schedules'][0]
        self.assertTrue(row['auto_repair'] and row['auto_search'])
        self.assertFalse(row['repair_hint'] or row['search_hint'])
        self.store.set_preferences([], 'any')
        for flag in ('auto_repair', 'auto_search'):
            draft['schedules'][0][flag] = False
            response = self.client.put('/api/automation', headers=self.headers, json=draft)
            self.assertEqual(response.status_code, 200)
            saved = response.json['schedules'][0]
            self.assertFalse(saved[flag])
            self.assertTrue(saved['repair_hint'] and saved['search_hint'])
            self.assertEqual(saved['next_run'], row['next_run'])

    def test_tracker_filters_use_each_file_once_and_protect_other_hardlinks(self):
        groups = dict(one=['a', 'b'], two=['c'])
        def file(identity, **statuses):
            return dict(id=identity, path=f'/{identity}.mkv', statuses={
                host: dict(status=status, torrent_names=['Demo']) for host, status in statuses.items()})
        snapshot = dict(movies=[
            file(1, a='missing', b='linked', c='candidate'),
            file(2, a='missing', b='copy', c='missing'),
            file(3, a='copy', b='missing', c='missing', other='shared'),
            file(4, a='copy', b='missing', c='copy'),
            file(5, a='missing', b='unknown', c='linked'),
            file(6, a='missing', b='missing', c='missing'),
            file(6, a='copy', b='missing', c='missing'),
        ])
        for mode, expected in [('all', [2, 3]), ('any', [1, 2, 3])]:
            repairs, searches = _targets(snapshot, groups, mode)
            self.assertEqual(repairs, [(2, 'one')])
            self.assertEqual(searches, {('two',): expected})

    @patch('linkcheck.scan_actions.run_scheduled_search')
    def test_search_only_queries_missing_trackers_and_keeps_overall_progress(self, search):
        self.actions_setup(auto_search=True)
        self.scanner.return_value['movies'][0]['statuses']['one'] = dict(status='missing')
        search.return_value = dict(searched=1, matches=1, failed=0)
        row = self.run_due()
        self.assertIn('2 bestätigte Treffer', row['last_report'])
        self.assertEqual([(call.args[4:], call.kwargs) for call in search.call_args_list], [
            (([1], ['one', 'two']), dict(offset=0, total=2)),
            (([2], ['two']), dict(offset=1, total=2)),
        ])

    @patch('linkcheck.scan_actions.run_scheduled_search')
    @patch('linkcheck.scan_actions.run_scheduled_repairs')
    def test_worker_stays_reserved_and_search_uses_post_repair_snapshot(self, repair, search):
        self.actions_setup(auto_repair=True, auto_search=True)
        def link(repairs, config, store, library, candidates, enabled):
            self.assertTrue(enabled())
            self.assertEqual(candidates, [(1, 'one')])
            self.assertFalse(self.manager.start())
            search.assert_not_called()
            updated = store.snapshot(library)
            updated['movies'][0]['statuses']['two']['status'] = 'linked'
            store.set_snapshot(updated, library)
            return dict(repaired=1, skipped=0, failed=0)
        repair.side_effect = link
        search.return_value = dict(searched=1, matches=1, failed=0)
        row = self.run_due()
        self.assertEqual(row['last_status'], 'success')
        self.assertIn('1 Hardlink erstellt', row['last_report'])
        self.assertIn('Cross-Seed', row['last_report'])
        search.assert_called_once()
        self.assertEqual(search.call_args.args[3:], ('radarr', [2], ['two']))
        self.assertFalse(self.manager.state['running'])

    @patch('linkcheck.scan_actions.run_scheduled_search')
    @patch('linkcheck.scan_actions.run_scheduled_repairs')
    def test_scan_only_manual_cancelled_and_incomplete_never_run_followups(self, repair, search):
        draft = self.actions_setup()
        self.assertEqual(self.run_due()['last_report'], '')
        draft['schedules'][0].update(auto_search=True, auto_repair=True)
        self.scheduler.configure(draft, self.now)
        self.assertTrue(self.manager.start())
        self.join()
        for hours, snapshot, status in [(2, dict(complete=False), 'partial'),
                                        (3, dict(cancelled=True), 'cancelled'),
                                        (4, OSError(), 'error')]:
            self.scanner.side_effect = [snapshot]
            due = self.now + timedelta(hours=hours)
            self.scheduler.tick(due)
            self.join()
            self.scheduler.tick(due)
            self.assertEqual(self.scheduler.public()['schedules'][0]['last_status'], status)
        repair.assert_not_called()
        search.assert_not_called()

    @patch('linkcheck.scan_actions.run_scheduled_search')
    @patch('linkcheck.scan_actions.run_scheduled_repairs')
    def test_disable_one_during_scan_and_keep_other(self, repair, search):
        draft = self.actions_setup(auto_repair=True, auto_search=True)
        def scan(*args, **kwargs):
            draft['schedules'][0].update(auto_repair=False)
            self.scheduler.configure(draft, self.now)
            return self.scanner.return_value
        self.scanner.side_effect = scan
        search.return_value = dict(searched=2, matches=0, failed=0)
        self.assertEqual(self.run_due()['last_status'], 'partial')
        repair.assert_not_called()
        search.assert_called_once()
        self.assertEqual(search.call_args.args[3:], ('radarr', [1, 2], ['two']))

    @patch('linkcheck.scan_actions.run_scheduled_search')
    @patch('linkcheck.scan_actions.run_scheduled_repairs')
    def test_search_only_can_be_stopped_while_running(self, repair, search):
        draft = self.actions_setup(auto_search=True)
        def disable(*args, **kwargs):
            draft['schedules'][0].update(auto_search=False)
            self.scheduler.configure(draft, self.now)
            self.assertTrue(self.manager.cancel.is_set())
            raise RuntimeError('private diagnostic')
        search.side_effect = disable
        row = self.run_due()
        self.assertEqual(row['last_status'], 'cancelled')
        self.assertNotIn('private diagnostic', str(row))
        self.assertNotIn('repair_evidence', self.scanner.call_args.kwargs)
        repair.assert_not_called()
        search.assert_called_once()

    @patch('linkcheck.scan_actions.run_scheduled_search')
    @patch('linkcheck.scan_actions.run_scheduled_repairs')
    def test_repair_only_waits_for_manual_previews_and_tracker_changes(self, repair, search):
        self.actions_setup(auto_repair=True)
        self.vault.plan = dict(expires=time.monotonic() + 60)
        self.assertEqual(self.run_due()['last_status'], 'partial')
        self.vault.plan = None
        def changed(*args, **kwargs):
            self.store.set_preferences(['one'], 'any')
            return self.scanner.return_value
        self.scanner.side_effect = changed
        due = self.now + timedelta(hours=2)
        self.scheduler.tick(due)
        self.join()
        self.scheduler.tick(due)
        self.assertEqual(self.scheduler.public()['schedules'][0]['last_status'], 'partial')
        repair.assert_not_called()
        search.assert_not_called()

    @patch('linkcheck.scan_actions.run_scheduled_search', side_effect=RuntimeError('qui-secret'))
    def test_followup_failure_preserves_scan_and_redacts_errors(self, search):
        self.actions_setup(auto_search=True)
        row = self.run_due()
        search.assert_called_once()
        self.assertEqual(row['last_status'], 'partial')
        self.assertNotIn('qui-secret', str(row))
        self.assertEqual(self.store.snapshot(), self.scanner.return_value)
        self.assertEqual([(i['kind'], i['status']) for i in self.store.list_history()['items']],
                         [('qui', 'error'), ('scan', 'success')])

    def test_api_defaults_off_and_rejects_bad_rules_atomically(self):
        before = self.client.get('/api/automation').json
        self.assertNotIn('secret', str(before))
        self.assertEqual([r['id'] for r in before['schedules']], ['radarr:default', 'sonarr:default', 'seedvault'])
        self.assertTrue(all(not r['enabled'] and not r['auto_search'] and not r['auto_repair']
                            and r['next_run'] is None for r in before['schedules']))
        self.assertIsNone(self.scheduler.tick(self.now))
        self.assertEqual(self.client.put('/api/automation', json=self.draft()).status_code, 403)
        for field, value in [('hours', True), ('hours', 0), ('hours', 169), ('time', '24:00'),
                             ('time', '7:30'), ('id', 'radarr:default'), ('deep', True),
                             ('enabled', 1), ('mode', 'weekly'), ('action', 'apply'),
                             ('auto_search', True), ('auto_repair', True), ('auto_repair', 'false'),
                             ('auto_import', True), ('import_category', 'films'), ('import_tags', ['Test'])]:
            with self.subTest(field=field, value=value):
                draft = self.draft()
                draft['schedules'][-1][field] = value
                result = self.client.put('/api/automation', headers=self.headers, json=draft)
                self.assertEqual(result.status_code, 400)
        for timezone_name in ('Invalid/City', '../UTC', None):
            draft = dict(self.draft(), timezone=timezone_name)
            self.assertEqual(self.client.put('/api/automation', headers=self.headers, json=draft).status_code, 400)
        self.assertEqual(self.client.get('/api/automation').json, before)
        draft = self.draft()
        draft['schedules'][0].update(enabled=True, time='04:15')
        response = self.client.put('/api/automation', headers=self.headers, json=draft)
        self.assertEqual(response.status_code, 200)
        saved = response.json
        self.assertEqual(saved['timezone'], 'Europe/Berlin')
        self.assertIsNotNone(saved['schedules'][0]['next_run'])
        self.launch()
        self.assertEqual(self.client.get('/api/automation').json, saved)
        self.scanner.assert_not_called()

    def test_daily_wall_clock_and_elapsed_intervals_across_dst(self):
        zone = ZoneInfo('Europe/Berlin')
        daily = dict(time='02:30', mode='daily')
        spring = datetime(2026, 3, 29, tzinfo=timezone.utc)
        self.assertEqual(_next(daily, spring, zone), spring + timedelta(hours=1, minutes=30))
        fall = datetime(2026, 10, 25, tzinfo=timezone.utc)
        first = _next(daily, fall, zone)
        self.assertEqual(first, fall + timedelta(minutes=30))
        self.assertEqual(_next(daily, first, zone), first + timedelta(hours=25))
        self.assertEqual(_next(dict(mode='interval', hours=4), first, zone), first + timedelta(hours=4))

    def test_overdue_jobs_wait_then_run_once_in_sequence(self):
        draft = self.draft()
        draft['schedules'][0].update(enabled=True, deep=True, time='02:00')
        draft['schedules'][1].update(enabled=True, mode='interval', hours=2)
        self.scheduler.configure(draft, self.now)
        self.scheduler.tick(self.now)
        self.scanner.assert_not_called()
        later = self.now + timedelta(days=2)
        self.manager.state['running'] = True
        self.scheduler.tick(later)
        self.scanner.assert_not_called()
        self.manager.state['running'] = False
        for library in ('radarr', 'sonarr'):
            self.scheduler.tick(later)
            self.join()
            self.assertEqual(self.manager.state['library'], library)
            self.assertEqual(self.scanner.call_args.kwargs['deep'], library == 'radarr')
        self.scheduler.tick(later)
        self.assertEqual(self.scanner.call_count, 2)
        film, series = self.scheduler.public()['schedules'][:2]
        self.assertEqual((film['last_status'], series['last_status']), ('success', 'success'))
        self.assertEqual(datetime.fromisoformat(series['next_run']), later + timedelta(hours=2))
        self.assertEqual(datetime.fromisoformat(film['next_run']), later + timedelta(hours=1))

    def test_changes_preserve_other_timers_and_disable_immediately(self):
        draft = self.draft()
        draft['schedules'][0].update(enabled=True, mode='interval', hours=3)
        self.scheduler.configure(draft, self.now)
        draft['schedules'][1].update(enabled=True, time='07:30')
        self.scheduler.configure(draft, self.now + timedelta(minutes=35))
        film, series = self.scheduler.public()['schedules'][:2]
        self.assertEqual(datetime.fromisoformat(film['next_run']), self.now + timedelta(hours=3))
        self.assertEqual(datetime.fromisoformat(series['next_run']), self.now + timedelta(hours=6, minutes=30))
        for row in draft['schedules']:
            row['enabled'] = False
        self.scheduler.configure(draft, self.now)
        self.assertIsNone(self.scheduler.tick(self.now + timedelta(days=1)))
        self.scanner.assert_not_called()

    def test_interrupted_slot_is_not_replayed_on_restart(self):
        draft = self.draft()
        draft['schedules'][0].update(enabled=True, mode='interval', hours=1)
        self.scheduler.configure(draft, self.now)
        due = self.now + timedelta(hours=1)
        self.scheduler.tick(due)
        self.join()
        # Simulate shutdown after claiming the slot, before collecting the result.
        self.launch()
        self.scheduler.tick(due)
        self.assertEqual(self.scheduler.public()['schedules'][0]['last_status'], 'interrupted')
        self.scanner.assert_called_once()

    def test_scan_can_be_disabled_during_a_run_and_failure_is_reported(self):
        release = threading.Event()
        def wait_then_cancel(*args, **kwargs):
            release.wait(5)
            return dict(cancelled=True)
        self.scanner.side_effect = wait_then_cancel
        draft = self.draft()
        draft['schedules'][0].update(enabled=True, mode='interval', hours=1)
        self.scheduler.configure(draft, self.now)
        due = self.now + timedelta(hours=1)
        self.scheduler.tick(due)
        try:
            draft['schedules'][0]['enabled'] = False
            self.scheduler.configure(draft, due)
            self.assertTrue(self.manager.state['running'])
            self.assertFalse(self.manager.cancel.is_set())
        finally:
            release.set()
        self.join()
        self.assertIsNone(self.scheduler.tick(due))
        self.assertEqual(self.scheduler.public()['schedules'][0]['last_status'], 'cancelled')
        draft['schedules'][0]['enabled'] = True
        self.scheduler.configure(draft, due)
        self.scanner.side_effect = OSError('private diagnostic')
        self.scheduler.tick(due + timedelta(hours=1))
        self.join()
        self.scheduler.tick(due + timedelta(hours=1))
        status = self.scheduler.public()
        self.assertEqual(status['schedules'][0]['last_status'], 'error')
        self.assertNotIn('private diagnostic', str(status))

    def test_due_jobs_use_configured_instance_instead_of_current_view(self):
        extra = dict(name='4K', radarr_url='http://films4k', radarr_public_url='',
                     radarr_api_key='4k-secret', movie_root=self.config.movie_root, add_tags=['4K'])
        payload = dict(instances={'radarr': [dict(id='default', name='HD'), extra]})
        saved = self.client.put('/api/settings', headers=self.headers, json=payload)
        self.assertEqual(saved.status_code, 200, saved.json.get('error'))
        draft = self.draft()
        extra_id = saved.json['instances']['radarr'][1]['id']
        row = next(item for item in draft['schedules'] if item['id'] == 'radarr:' + extra_id)
        rules = {s['id']: s['tag_rules'] for s in self.scheduler.public()['schedules'] if s['library'] == 'radarr'}
        self.assertEqual(rules[row['id']]['add_tags'], ['4K'])
        self.assertEqual(rules['radarr:default']['add_tags'], [])
        row.update(enabled=True, mode='interval', hours=1)
        self.assertEqual(self.client.put('/api/automation', headers=self.headers, json=draft).status_code, 409)
        self.headers['X-SeedPatrol-Revision'] = saved.json['instance_revision']
        result = self.client.put('/api/automation', headers=self.headers, json=draft)
        self.assertEqual(result.status_code, 200)
        self.assertNotIn('secret', result.get_data(as_text=True))
        self.scheduler.tick(datetime.now(timezone.utc) + timedelta(hours=2))
        self.join()
        self.assertEqual(self.scanner.call_args.args[0].radarr_url, 'http://films4k')
        self.assertIsNone(self.store.snapshot())
        self.assertEqual(self.store.active_instance('radarr'), 'default')

    def test_seedvault_never_imports_and_respects_open_preview(self):
        draft = self.draft()
        draft['schedules'][2].update(enabled=True, mode='interval', hours=1)
        self.scheduler.configure(draft, self.now)
        self.scheduler.tick(self.now + timedelta(hours=1))
        self.assertEqual(self.scheduler.public()['schedules'][2]['last_status'], 'unavailable')
        self.vault.configure(dict(enabled=True, categories=['Demo'], radarr_category='', sonarr_category='', presets=[]))
        self.vault.plan = dict(expires=time.monotonic() + 120)
        due = self.now + timedelta(hours=2)
        self.scheduler.tick(due)
        self.assertFalse(self.vault.job['running'])
        self.vault.plan = None
        with patch('linkcheck.seedvault_manager.inventory.scan',
                   return_value=dict(items=[], discs=[], torrents=[], warnings=[])) as scan:
            self.scheduler.tick(due)
            self.join()
            self.scheduler.tick(due)
            scan.assert_called_once()
            self.assertEqual(scan.call_args.args[2], ['Demo'])
        self.assertEqual(self.vault.job['action'], 'scan')
        self.assertEqual(self.scheduler.public()['schedules'][2]['last_status'], 'success')
        self.assertIn('Automatik', self.store.list_history()['items'][0]['title'])

    def test_worker_wakes_on_save_without_browser_and_shuts_down(self):
        started = threading.Event()
        self.scanner.side_effect = lambda *a, **kw: started.set() or dict(movies=[], complete=True)
        self.scheduler.start()
        draft = self.draft()
        draft['schedules'][0].update(enabled=True, mode='interval', hours=1)
        self.scheduler.configure(draft, datetime.now(timezone.utc) - timedelta(hours=2))
        self.assertTrue(started.wait(5))
        self.join()
        self.scheduler.stop()
        self.assertFalse(self.scheduler.thread.is_alive())
        self.scanner.assert_called_once()
