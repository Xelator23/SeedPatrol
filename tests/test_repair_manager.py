from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.store import Store


class RepairApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for directory in ('movies', 'torrents', 'config'):
            (self.root / directory).mkdir()
        self.config = Config('http://radarr', 'http://radarr', 'private-key',
                             'http://qbit', 'user', 'private-password', str(self.root),
                             str(self.root / 'movies'), str(self.root / 'torrents'),
                             str(self.root / 'config'), repair_enabled=True)
        self.store = Store(self.root / 'state.sqlite3')
        self.store.register_trackers(['rocket.example', 'second.example'])
        self.target = str(self.root / 'movies' / 'Exact Radarr Name.mkv')
        self.snapshot = dict(scanned_at='full-scan-time', complete=True, warnings=['prior warning'],
                             movies=[dict(id=1, title='Film', path=self.target, statuses={
                                 'rocket.example': dict(status='copy', reason='SHA', torrent_names=['Torrent']),
                                 'second.example': dict(status='linked', reason='old', torrent_names=['Other'])}),
                                     dict(id=2, title='Untouched', statuses={})])
        self.store.set_snapshot(self.snapshot)
        self.plan = dict(movie_id=1, tracker_id='rocket.example', movie_title='Film',
                         torrent_hash='private-torrent-hash', torrent_name='Torrent',
                         source_domains=['rocket.example'], warnings=[], files=[dict(
                             kind='video', source=str(self.root / 'torrents' / 'Release.mkv'),
                             target=self.target, source_signature='private-source-signature',
                             target_signature='private-target-signature', sha256='a' * 64,
                             already_linked=False)])
        self.headers = {'X-LinkCheck-Request': '1'}
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: self.snapshot)
        self.client = self.app.test_client()
        self.scans = self.app.extensions['linkcheck_manager']
        self.repairs = self.app.extensions['linkcheck_repairs']

    def tearDown(self):
        self.scans.stop()
        self.join()
        self.store.close()
        self.tmp.cleanup()

    def join(self):
        if self.scans.thread:
            self.scans.thread.join(timeout=5)
            self.assertFalse(self.scans.thread.is_alive())

    def start_plan(self):
        response = self.client.post('/api/repair/plan', json={'movie_id': 1, 'tracker_id': 'rocket.example'}, headers=self.headers)
        self.assertEqual(response.status_code, 202, response.json)
        self.join()
        return self.client.get('/api/state').json['repair']['plan']

    def apply(self, ident):
        return self.client.post('/api/repair/apply', json={'plan_id': ident}, headers=self.headers)

    def test_disabled_default_does_not_recover_or_prepare_or_write(self):
        with patch('linkcheck.repair_manager.recover_repairs') as recover, \
                patch('linkcheck.repair_manager.prepare_repair') as prepare, \
                patch('linkcheck.repair_manager.execute_repair') as execute:
            client = create_app(replace(self.config, repair_enabled=False), self.store).test_client()
            self.assertFalse(client.get('/api/state').json['config']['repair_enabled'])
            self.assertEqual(client.post('/api/repair/plan', json={'movie_id': 1, 'tracker_id': 'rocket.example'}, headers=self.headers).status_code, 403)
            self.assertEqual(client.post('/api/repair/apply', json={'plan_id': 'anything'}, headers=self.headers).status_code, 403)
            recover.assert_not_called()
            prepare.assert_not_called()
            execute.assert_not_called()

    def test_plan_requires_explicit_apply_and_public_plan_contains_no_internal_evidence(self):
        with patch('linkcheck.repair_manager.prepare_repair', return_value=self.plan), \
                patch('linkcheck.repair_manager.execute_repair') as execute:
            plan = self.start_plan()
            execute.assert_not_called()
            self.assertEqual(plan['files'], [dict(source=self.plan['files'][0]['source'], target=self.target, kind='video', action='replace')])
            response = self.client.get('/api/state')
            for secret in ('private-key', 'private-password', 'private-torrent-hash', 'private-source-signature', 'private-target-signature', 'a' * 64):
                self.assertNotIn(secret, response.get_data(as_text=True))
            self.assertEqual(self.store.snapshot(), self.snapshot)

    def test_success_updates_one_movie_only_and_consumes_plan(self):
        with patch('linkcheck.repair_manager.prepare_repair', return_value=self.plan), \
                patch('linkcheck.repair_manager.execute_repair', return_value=dict(verified=True, linked_count=3, already_linked_count=1)) as execute:
            plan = self.start_plan()
            self.assertEqual(self.apply(plan['id']).status_code, 202)
            self.join()
            state = self.client.get('/api/state').json
            self.assertEqual(state['scan']['phase'], 'complete')
            self.assertTrue(state['repair']['result']['verified'])
            self.assertEqual(state['repair']['result']['linked_count'], 3)
            self.assertEqual(state['repair']['result']['already_linked_count'], 1)
            self.assertIsNone(state['repair']['plan'])
            self.assertEqual(self.apply(plan['id']).status_code, 409)
            execute.assert_called_once()
        saved = self.store.snapshot()
        self.assertEqual(saved['movies'][1], self.snapshot['movies'][1])
        for key in ('scanned_at', 'complete', 'warnings'):
            self.assertEqual(saved[key], self.snapshot[key])
        self.assertEqual(saved['movies'][0]['path'], self.target)
        self.assertEqual(saved['movies'][0]['statuses']['rocket.example']['status'], 'linked')
        self.assertEqual(saved['movies'][0]['statuses']['second.example']['status'], 'unknown')

    def test_wrong_expired_and_unicode_ids_cannot_apply(self):
        with patch('linkcheck.repair_manager.prepare_repair', return_value=self.plan), \
                patch('linkcheck.repair_manager.execute_repair') as execute:
            plan = self.start_plan()
            for wrong in ('wrong', 'ä😀'):
                self.assertEqual(self.apply(wrong).status_code, 409)
            self.repairs._expires = time.monotonic() - 1
            self.assertEqual(self.apply(plan['id']).status_code, 409)
            execute.assert_not_called()

    def test_apply_revalidates_current_paths_and_torrent_before_writes(self):
        changed = deepcopy(self.plan)
        changed['files'][0]['target'] += '.renamed'
        with patch('linkcheck.repair_manager.prepare_repair', side_effect=[self.plan, changed]), \
                patch('linkcheck.repair_manager.execute_repair') as execute:
            plan = self.start_plan()
            self.assertEqual(self.apply(plan['id']).status_code, 202)
            self.join()
            self.assertIn('geändert', self.repairs.public()['error'])
            execute.assert_not_called()
            self.assertEqual(self.store.snapshot(), self.snapshot)

    def test_busy_repair_blocks_scans_group_changes_and_second_repair(self):
        entered, release = threading.Event(), threading.Event()
        def wait_prepare(*args):
            entered.set()
            release.wait(5)
            return self.plan
        with patch('linkcheck.repair_manager.prepare_repair', side_effect=wait_prepare):
            try:
                self.assertTrue(self.repairs.start_plan(1, 'rocket.example'))
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 409)
                self.assertFalse(self.repairs.start_plan(1, 'rocket.example'))
                self.assertEqual(self.client.patch('/api/trackers/rocket.example', json={'name': 'New'}, headers=self.headers).status_code, 409)
                self.scans.stop()
            finally:
                release.set()
                self.join()
            self.assertIsNone(self.repairs.public()['plan'])
            self.assertEqual(self.scans.status()['phase'], 'cancelled')

    def test_removal_requires_review_and_unchanged_separate_content_evidence(self):
        removal = dict(kind='nfo', target=str(Path(self.target).with_name('release.nfo')),
                       replacement_target=str(Path(self.target).with_suffix('.nfo')),
                       target_signature='private-nfo-signature', sha256='b' * 64)
        self.plan['remove_files'] = [removal]
        changed = deepcopy(self.plan)
        changed['remove_files'][0]['sha256'] = 'c' * 64
        with patch('linkcheck.repair_manager.prepare_repair', side_effect=[self.plan, changed]), \
                patch('linkcheck.repair_manager.execute_repair') as execute:
            plan = self.start_plan()
            self.assertEqual(plan['files'][-1], dict(kind='nfo', target=removal['target'],
                replacement_target=removal['replacement_target'], source=None, action='remove'))
            self.assertNotIn('private-nfo-signature', str(plan))
            self.assertNotIn('b' * 64, str(plan))
            execute.assert_not_called()
            self.assertEqual(self.apply(plan['id']).status_code, 202)
            self.join()
            execute.assert_not_called()
            self.assertIn('geändert', self.repairs.public()['error'])

    def test_cancellation_between_plan_creation_and_success_discards_plan(self):
        def finish_plan_then_cancel():
            self.repairs._plan = deepcopy(self.plan)
            self.scans.stop()
            return True
        self.scans.state.update(kind='repair_plan', running=True, phase='repair_prepare')
        self.repairs._run(finish_plan_then_cancel)
        self.assertIsNone(self.repairs.public()['plan'])
        self.assertEqual(self.scans.status()['phase'], 'cancelled')

    def test_commit_cannot_be_cancelled_and_result_is_kept(self):
        def commit(*args):
            self.repairs._progress(dict(phase='repair_commit'))
            self.scans.stop()
            self.assertFalse(self.scans.cancel.is_set())
            return dict(verified=True, linked_count=1)
        with patch('linkcheck.repair_manager.prepare_repair', return_value=self.plan), \
                patch('linkcheck.repair_manager.execute_repair', side_effect=commit):
            plan = self.start_plan()
            self.assertEqual(self.apply(plan['id']).status_code, 202)
            self.join()
        self.assertTrue(self.repairs.public()['result']['verified'])

    def test_failed_or_unverified_execution_never_changes_snapshot(self):
        for response in (ClientError('Konflikt bleibt erhalten'), dict(verified=False)):
            with self.subTest(response=response), \
                    patch('linkcheck.repair_manager.prepare_repair', return_value=self.plan), \
                    patch('linkcheck.repair_manager.execute_repair', side_effect=response if isinstance(response, Exception) else None, return_value=response):
                plan = self.start_plan()
                self.assertEqual(self.apply(plan['id']).status_code, 202)
                self.join()
                self.assertIsNone(self.repairs.public()['result'])
                self.assertTrue(self.repairs.public()['error'])
                self.assertEqual(self.store.snapshot(), self.snapshot)

    def test_blocked_recovery_prevents_new_repair(self):
        with patch('linkcheck.repair_manager.recover_repairs', return_value=dict(blocked=True, warnings=['Sicherung prüfen'])):
            blocked = create_app(self.config, self.store).test_client()
        self.assertTrue(blocked.get('/api/state').json['repair']['blocked'])
        self.assertEqual(blocked.post('/api/repair/plan', json={'movie_id': 1, 'tracker_id': 'rocket.example'}, headers=self.headers).status_code, 409)

    def test_unresolved_repair_blocks_ui_and_future_writes_even_when_cancel_requested(self):
        problem = ClientError('Sicherungen bleiben erhalten; Wiederherstellung gesperrt.')
        problem.blocked = True
        def fail(*args):
            self.scans.cancel.set()
            raise problem
        with patch('linkcheck.repair_manager.prepare_repair', return_value=self.plan), \
                patch('linkcheck.repair_manager.execute_repair', side_effect=fail):
            plan = self.start_plan()
            self.assertEqual(self.apply(plan['id']).status_code, 202)
            self.join()
        self.assertTrue(self.repairs.public()['blocked'])
        self.assertEqual(self.scans.status()['phase'], 'error')
        self.assertIn('Sicherungen', self.repairs.public()['error'])
        self.assertEqual(self.client.post('/api/repair/plan', json={'movie_id': 1, 'tracker_id': 'rocket.example'}, headers=self.headers).status_code, 409)

    def test_strict_requests_reject_paths_invalid_ids_and_cross_origin(self):
        for payload in ({}, {'movie_id': True, 'tracker_id': 'rocket.example'}, {'movie_id': 1, 'tracker_id': []},
                        {'movie_id': 1, 'tracker_id': 'rocket.example', 'target': self.target}):
            self.assertEqual(self.client.post('/api/repair/plan', json=payload, headers=self.headers).status_code, 400)
        for payload in ({}, {'plan_id': 1}, {'plan_id': 'id', 'target': self.target}):
            self.assertEqual(self.client.post('/api/repair/apply', json=payload, headers=self.headers).status_code, 400)
        for route, payload in (('/api/repair/plan', {'movie_id': 1, 'tracker_id': 'rocket.example'}),
                               ('/api/repair/apply', {'plan_id': 'id'})):
            self.assertEqual(self.client.post(route, json=payload).status_code, 403)
            self.assertEqual(self.client.post(route, json=payload, headers=dict(self.headers, Origin='https://foreign.example')).status_code, 403)

    def test_environment_flag_is_explicit_opt_in(self):
        with patch.dict(os.environ, {'CONFIG_DIR': str(self.root)}, clear=True):
            self.assertFalse(Config.from_env().repair_enabled)
        for value, expected in [('false', False), ('', False), ('TRUE', True), ('1', True), ('yes', True), ('oops', False)]:
            with patch.dict(os.environ, {'CONFIG_DIR': str(self.root), 'REPAIR_ENABLED': value}, clear=True):
                self.assertEqual(Config.from_env().repair_enabled, expected)

    def test_real_plan_and_apply_link_mkv_subtitles_and_nfo_at_exact_radarr_path(self):
        source_root = self.root / 'torrents' / 'Release'
        source_root.mkdir()
        source = source_root / 'Different.Release.Name.mkv'
        source.write_bytes(b'actual SHA identical movie' * 200)
        target = Path(self.target)
        target.write_bytes(source.read_bytes())
        old_inode = target.stat().st_ino
        subtitle = source.with_name(source.stem + '.de.forced.srt')
        subtitle.write_bytes(b'1\n00:00:01,000 --> 00:00:02,000\nSubtitle\n')
        nfo = source.with_name('Original.Release.NFO')
        nfo.write_bytes(b'NFO content')
        original_named_nfo = target.parent / nfo.name
        original_named_nfo.write_bytes(nfo.read_bytes())
        legacy_nfo = target.with_suffix('.nfo')
        legacy_nfo.write_bytes(b'Existing metadata remains untouched')
        # Windows sandbox can forbid the OS primitive; Linux CI must execute it.
        probe = source_root / 'probe'
        try:
            os.link(source, probe)
        except OSError as error:
            if os.name == 'nt' and getattr(error, 'winerror', None) in (5, 1314):
                self.skipTest('Windows sandbox does not permit hardlink creation')
            raise
        probe.unlink()
        before = {path: (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns) for path in (source, subtitle, nfo)}
        radarr, qbit = Mock(), Mock()
        radarr.movies.return_value = [dict(id=1, title='Film', hasFile=True,
                                          movieFile=dict(path=str(target), size=target.stat().st_size))]
        qbit.torrents.return_value = [dict(hash='torrent-hash', name='Release', save_path=str(source_root.parent), progress=1, state='stalledUP')]
        qbit.trackers.return_value = [dict(url='https://rocket.example/private-passkey/announce')]
        qbit.files.return_value = [dict(name='Release/' + path.name, size=path.stat().st_size, progress=1) for path in (source, subtitle, nfo)]
        with patch('linkcheck.repair_plan.RadarrClient', return_value=radarr), \
                patch('linkcheck.repair_plan.QbitClient', return_value=qbit):
            plan = self.start_plan()
            self.assertIsNotNone(plan, self.repairs.public())
            self.assertEqual(len(plan['files']), 3)
            self.assertFalse(any(item['action'] == 'remove' for item in plan['files']))
            self.assertEqual(next(item['target'] for item in plan['files'] if item['kind'] == 'nfo'), str(original_named_nfo))
            self.assertTrue(original_named_nfo.exists())
            self.assertEqual(target.stat().st_ino, old_inode)
            self.assertEqual(self.apply(plan['id']).status_code, 202)
            self.join()
        state = self.client.get('/api/state').json
        self.assertIsNone(state['repair']['error'])
        self.assertTrue(state['repair']['result']['verified'])
        self.assertEqual(state['repair']['result']['linked_count'], 3)
        self.assertEqual(state['repair']['result']['removed_count'], 0)
        self.assertTrue(original_named_nfo.exists())
        self.assertEqual(legacy_nfo.read_bytes(), b'Existing metadata remains untouched')
        self.assertEqual(state['snapshot']['movies'][0]['statuses']['rocket.example']['status'], 'linked')
        for item in plan['files']:
            if item['action'] == 'remove':
                continue
            src, dst = Path(item['source']), Path(item['target'])
            self.assertTrue(os.path.samefile(src, dst))
            self.assertEqual(dst.parent, target.parent)
            self.assertGreaterEqual(dst.stat().st_nlink, 2)
        self.assertEqual(next(row['target'] for row in plan['files'] if row['kind'] == 'video'), self.target)
        self.assertTrue(target.with_name(target.stem + '.de.forced.srt').is_file())
        for path, original in before.items():
            self.assertEqual((path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns), original)
        self.assertEqual(list(target.parent.glob('.linkcheck-*')), [])
        self.assertEqual(list((self.root / 'config' / 'repairs').glob('*.json')), [])
