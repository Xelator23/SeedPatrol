import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.store import Store


API = '/api/cross-repair'


class CrossRepairJobsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ('movies', 'tv', 'anime', 'torrents'):
            (self.root / folder).mkdir()
        self.config = Config('http://films', 'http://films', 'film-secret', 'http://qbit', '', '', tmp.name,
                             str(self.root / 'movies'), str(self.root / 'torrents'), tmp.name, repair_enabled=True,
                             sonarr_url='http://tv', sonarr_api_key='tv-secret', series_root=str(self.root / 'tv'))
        self.store = Store(self.root / 'state.sqlite3')
        self.addCleanup(self.store.close)
        self.store.register_trackers(['one', 'two'])
        self.store.set_preferences(['one'], 'any')
        self.headers = {'X-LinkCheck-Request': '1'}
        self.now = datetime(2026, 1, 2, tzinfo=timezone.utc)
        self.preview = self.enterContext(patch('linkcheck.cross_repair.preview', side_effect=self.candidates))
        self.apply = self.enterContext(patch('linkcheck.cross_repair.apply', return_value=dict(
            linked=1, rechecked=1, resumed=1, skipped=0, warnings=[])))
        self.launch()

    def launch(self):
        app = create_app(self.config, self.store)
        self.client = app.test_client()
        self.manager = app.extensions['linkcheck_manager']
        self.scheduler = app.extensions['linkcheck_automation']
        self.jobs = app.extensions['linkcheck_cross_repair']
        self.addCleanup(self.scheduler.stop)

    @staticmethod
    def candidates(config, library, hosts, options, progress, cancel):
        folder = config.movie_root if library == 'radarr' else config.series_root
        item = dict(source=str(Path(folder) / 'Film.nfo'), target=str(Path(config.torrent_root) / 'film-de.nfo'),
                    title='Film', movie_id=42, kind='nfo')
        return [dict(library=library, infohash='a' * 40, active=True, name='Film', progress=0.998,
                     save_path=config.torrent_root, files=[item])], []

    def state(self):
        return self.client.get(API).json

    def draft(self):
        fields = ('id', 'enabled', 'hours', 'min_progress', 'nfo', 'subtitles')
        return dict(schedules=[{k: row[k] for k in fields} for row in self.state()['schedules']])

    def join(self):
        self.manager.thread.join(5)
        self.assertFalse(self.manager.thread.is_alive())
        self.assertFalse(self.state()['running'])

    def submit(self, action, code=202, **data):
        response = self.client.post(API + '/' + action, json=data, headers=self.headers)
        self.assertEqual(response.status_code, code, response.json.get('error'))
        if code == 202:
            self.join()

    def test_api_defaults_off_and_rejects_invalid_schedules_atomically(self):
        before = self.state()
        self.assertNotIn('secret', str(before))
        self.assertEqual([row['id'] for row in before['schedules']], ['radarr:default', 'sonarr:default'])
        for row in before['schedules']:
            self.assertTrue(row['available'] and row['nfo'])
            self.assertFalse(row['enabled'] or row['subtitles'] or row['next_run'])
            self.assertEqual((row['hours'], row['min_progress']), (6, 99.7))
        self.assertIsNone(self.scheduler.tick(self.now))
        self.assertEqual(self.client.put(API, json=self.draft()).status_code, 403)
        for field, value in [('id', 'seedvault'), ('id', 'radarr:default'), ('hours', 0), ('hours', 169),
                             ('hours', True), ('min_progress', 89.9), ('min_progress', 100),
                             ('min_progress', 99.75), ('min_progress', '99.7'), ('enabled', 1),
                             ('nfo', False), ('subtitles', 'false'), ('target', '/tmp')]:
            with self.subTest(field=field, value=value):
                draft = self.draft()
                draft['schedules'][0]['enabled'] = True
                draft['schedules'][1][field] = value
                self.assertEqual(self.client.put(API, json=draft, headers=self.headers).status_code, 400)
        self.assertEqual(self.client.put(API, json={'schedules': []}, headers=self.headers).status_code, 400)
        self.assertEqual(self.state(), before)
        self.preview.assert_not_called()

    def test_manual_preview_is_read_only_and_confirmation_is_one_use(self):
        self.submit('plan', id='radarr:default')
        self.apply.assert_not_called()
        plan = self.state()['plan']
        self.assertEqual(plan['target_id'], 'radarr:default')
        self.assertEqual(Path(plan['files'][0]['target']), self.root / 'torrents' / 'film-de.nfo')
        self.assertNotIn('a' * 40, str(plan))
        self.assertNotIn('secret', str(plan))
        self.assertEqual(self.preview.call_args.args[1:4],
                         ('radarr', {'one'}, dict(min_progress=99.7, nfo=True, subtitles=False)))
        self.submit('apply', 400, plan_id=plan['id'], files=[])
        self.submit('apply', 409, plan_id='wrong')
        self.apply.assert_not_called()
        self.submit('apply', plan_id=plan['id'])
        result = self.state()['result']
        self.assertEqual((result['linked'], result['rechecked'], result['resumed']), (1, 1, 1))
        self.assertIsNone(self.state()['plan'])
        self.submit('apply', 409, plan_id=plan['id'])
        self.apply.assert_called_once()
        self.assertEqual(self.store.list_history(kind='repair')['items'][0]['details']['stage'], 'apply')

    def test_write_guard_rechecks_selection_while_applying(self):
        def guarded(config, library, hosts, options, plans, progress, cancel, check_write):
            check_write(plans[0])
            self.store.set_preferences(['two'], 'any')
            with self.assertRaises(ClientError):
                check_write(plans[0])
            return dict(linked=0, rechecked=0, resumed=0, skipped=1, warnings=['Tracker geändert'])

        self.apply.side_effect = guarded
        self.submit('plan', id='sonarr:default')
        self.submit('apply', plan_id=self.state()['plan']['id'])
        self.assertEqual(self.state()['result']['skipped'], 1)
        self.assertEqual(self.store.list_history(kind='repair')['items'][0]['status'], 'error')

    def test_subtitles_only_manual_preview_and_apply_use_saved_options(self):
        draft = self.draft()
        draft['schedules'][1].update(nfo=False, subtitles=True, min_progress=99.9)
        self.assertEqual(self.client.put(API, json=draft, headers=self.headers).status_code, 200)

        def subtitles(*args, **kwargs):
            plans, _ = self.candidates(*args, **kwargs)
            plans[0]['progress'] = 0.999
            item = plans[0]['files'][0]
            item.update(kind='subtitle', source=str(self.root / 'tv' / 'Show.de.srt'),
                        target=str(self.root / 'torrents' / 'Subs' / 'show.srt'))
            return plans, ['Andere Datei ist bereits vorhanden.']

        self.preview.side_effect = subtitles
        self.submit('plan', id='sonarr:default')
        plan = self.state()['plan']
        self.assertEqual(plan['files'][0]['kind'], 'subtitle')
        self.submit('apply', plan_id=plan['id'])
        self.assertEqual(self.state()['result']['warnings'], plan['warnings'])
        for call in (self.preview.call_args, self.apply.call_args):
            self.assertEqual(call.args[3], dict(min_progress=99.9, nfo=False, subtitles=True))

    def test_no_tracker_busy_worker_and_read_only_mode(self):
        self.manager.state['running'] = True
        self.submit('plan', 409, id='sonarr:default')
        self.manager.state['running'] = False
        self.store.set_preferences([], 'any')
        self.submit('plan', 409, id='sonarr:default')
        self.preview.assert_not_called()
        self.store.set_preferences(['one'], 'any')
        self.config = replace(self.config, repair_enabled=False)
        self.launch()
        draft = self.draft()
        draft['schedules'][1]['enabled'] = True
        self.assertEqual(self.client.put(API, json=draft, headers=self.headers).status_code, 400)
        self.submit('plan', id='sonarr:default')
        self.submit('apply', 403, plan_id=self.state()['plan']['id'])
        self.apply.assert_not_called()

    def test_changed_selection_or_settings_invalidate_confirmation(self):
        self.submit('plan', id='radarr:default')
        plan_id = self.state()['plan']['id']
        self.store.set_preferences(['two'], 'any')
        self.submit('apply', 409, plan_id=plan_id)
        self.submit('plan', id='radarr:default')
        plan_id = self.state()['plan']['id']
        draft = self.draft()
        draft['schedules'][0]['subtitles'] = True
        self.assertEqual(self.client.put(API, json=draft, headers=self.headers).status_code, 200)
        self.submit('apply', 409, plan_id=plan_id)
        self.apply.assert_not_called()

    def test_scheduled_repair_waits_for_manual_confirmation_to_expire(self):
        draft = self.draft()
        draft['schedules'][0]['enabled'] = True
        self.jobs.configure(draft, self.now)
        self.submit('plan', id='sonarr:default')
        plan_id = self.state()['plan']['id']
        due = self.now + timedelta(hours=6)
        self.scheduler.tick(due)
        self.preview.assert_called_once()
        self.apply.assert_not_called()
        with patch('time.monotonic', return_value=time.monotonic() + 3600):
            self.submit('apply', 409, plan_id=plan_id)
        self.scheduler.tick(due)
        self.join()
        self.scheduler.tick(due)
        self.apply.assert_called_once()
        self.assertEqual(self.apply.call_args.args[1], 'radarr')

    def test_disabling_automation_during_preview_prevents_writes(self):
        draft = self.draft()
        draft['schedules'][0]['enabled'] = True
        self.jobs.configure(draft, self.now)
        due = self.now + timedelta(hours=6)

        def disable(*args, **kwargs):
            draft['schedules'][0]['enabled'] = False
            self.jobs.configure(draft, due)
            return self.candidates(*args, **kwargs)

        self.preview.side_effect = disable
        self.scheduler.tick(due)
        self.join()
        self.scheduler.tick(due)
        self.preview.assert_called_once()
        self.apply.assert_not_called()
        self.assertIsNone(self.state()['schedules'][0]['next_run'])

    def test_automatic_repair_uses_inactive_sonarr_and_its_history_after_restart(self):
        extra = dict(name='Anime', sonarr_url='http://anime', sonarr_api_key='anime-secret',
                     sonarr_public_url='', series_root=str(self.root / 'anime'))
        payload = dict(instances={'sonarr': [dict(id='default', name='Serien'), extra]})
        saved = self.client.put('/api/settings', json=payload, headers=self.headers)
        self.assertEqual(saved.status_code, 200, saved.json.get('error'))
        identity = saved.json['instances']['sonarr'][1]['id']
        self.headers['X-SeedPatrol-Revision'] = saved.json['instance_revision']
        draft = self.draft()
        row = next(r for r in draft['schedules'] if r['id'] == 'sonarr:' + identity)
        row.update(enabled=True, subtitles=True, min_progress=99.5)
        self.jobs.configure(draft, self.now)
        self.launch()
        due = self.now + timedelta(hours=6)
        self.scheduler.tick(due - timedelta(seconds=1))
        self.preview.assert_not_called()
        self.scheduler.tick(due)
        self.join()
        self.scheduler.tick(due)
        self.preview.assert_called_once()
        self.apply.assert_called_once()
        for call in (self.preview.call_args, self.apply.call_args):
            self.assertEqual(call.args[0].sonarr_url, 'http://anime')
            self.assertEqual(call.args[1:4], ('sonarr', {'one'}, dict(min_progress=99.5, nfo=True, subtitles=True)))
        saved = next(r for r in self.state()['schedules'] if r['id'] == row['id'])
        self.assertEqual(saved['last_status'], 'success')
        self.assertEqual(datetime.fromisoformat(saved['next_run']), due + timedelta(hours=6))
        self.assertEqual(self.store.active_instance('sonarr'), 'default')
        self.assertEqual(self.store.list_history()['total'], 0)
        switched = self.client.post('/api/instances/switch', headers=self.headers, json=dict(library='sonarr', id=identity))
        self.assertEqual(switched.status_code, 200)
        event = self.store.list_history(kind='repair')['items'][0]
        self.assertEqual((event['library'], event['status']), ('sonarr', 'success'))
        self.assertNotIn('secret', str(event))
