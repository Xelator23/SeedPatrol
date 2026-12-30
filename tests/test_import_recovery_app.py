"""Recovery is an explicit, serialized background job for an existing receipt."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.config import Config
from linkcheck.store import Store
from linkcheck.torrent_import_fs import ImportError
from tests.test_automatic_import import write_pending


class ImportRecoveryApplicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'key',
            'http://qbit.example', '', '', str(root), str(root / 'movies'),
            str(root / 'torrents'), str(root / 'config'), repair_enabled=True)
        for folder in (self.config.movie_root, self.config.torrent_root, self.config.config_dir):
            Path(folder).mkdir()
        self.store = Store(root / 'state.sqlite3')
        self.source = str(Path(self.config.movie_root) / 'Film.mkv')
        self.plan = dict(movie_id=1, infohash='a' * 40, save_path=self.config.torrent_root,
                        files=[dict(source=self.source, target=str(Path(self.config.torrent_root) / 'Original.mkv'))])
        self.path, self.receipt = write_pending(self.config, self.plan)
        self.receipt.update(phase='import_verify_final', reason='Dateimerkmale während der Prüfung verändert.')
        self.save_receipt()
        self.store.set_snapshot(dict(scanned_at='previous', complete=True, movies=[
            dict(id=1, title='Film', path=self.source, statuses={})]))
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {})
        self.client = self.app.test_client()
        self.headers = {'X-LinkCheck-Request': '1'}
        self.manager = self.app.extensions['linkcheck_imports']
        self.scans = self.app.extensions['linkcheck_manager']
        self.result = dict(verified=True, recovered=True, started=True, stopped=False, complete=True,
            progress=1.0, linked_count=0, already_linked_count=1, category='Movies', tags=[],
            save_path=self.config.torrent_root, tracker_domains=['tracker.example'], torrent_name='Original',
            already_started=False, message='Vorhandener Torrent geprüft und gestartet.')
        self.patcher = patch('linkcheck.torrent_import_manager.recover_import', side_effect=self.success)
        self.executor = self.patcher.start()

    def save_receipt(self):
        self.path.write_text(json.dumps(self.receipt), encoding='utf-8')

    def success(self, *args):
        self.path.unlink()
        return deepcopy(self.result)

    def tearDown(self):
        self.scans.stop()
        self.join()
        self.patcher.stop()
        self.store.close()
        self.tmp.cleanup()

    def join(self):
        if self.scans.thread:
            self.scans.thread.join(3)
            self.assertFalse(self.scans.thread.is_alive())

    def recover(self, **kwargs):
        response = self.client.post('/api/torrent-import/recover',
            json=kwargs.pop('json', {'journal_id': self.receipt['id']}),
            headers=kwargs.pop('headers', self.headers), **kwargs)
        self.join()
        return response

    def switch(self, identity, library='radarr'):
        response = self.client.post('/api/instances/switch', headers=self.headers,
                                    json={'library': library, 'id': identity})
        if response.status_code == 200:
            self.headers['X-SeedPatrol-Revision'] = response.json['instance_revision']
        return response.status_code

    def inactive_receipt(self):
        # A scheduled scan of the default library finishes while 4K is open.
        self.path.unlink()
        other = Path(self.config.data_root) / '4k'
        other.mkdir()
        rows = [dict(id='default', name='HD'),
                dict(name='4K', radarr_url='http://4k.example', radarr_public_url='',
                     radarr_api_key='4k-secret', movie_root=str(other))]
        saved = self.client.put('/api/settings', headers=self.headers, json={'instances': {'radarr': rows}})
        self.assertEqual(saved.status_code, 200, saved.json)
        self.headers['X-SeedPatrol-Revision'] = saved.json['instance_revision']
        other_id = saved.json['instances']['radarr'][1]['id']
        self.assertEqual(self.switch(other_id), 200)
        self.save_receipt()
        return other_id

    def test_switch_to_the_inactive_owner_before_explicit_recovery(self):
        other_id = self.inactive_receipt()
        state = self.manager.public()
        self.assertTrue(state['blocked'])
        self.assertIn('Radarr-Instanz', state['error'])
        self.assertEqual(state['pending_imports'], [])
        self.assertEqual(self.recover().status_code, 409)
        self.assertEqual(self.switch(other_id), 409)
        self.assertEqual(self.switch('default'), 200)
        state = self.manager.public()
        self.assertFalse(state['blocked'])
        self.assertEqual([r['id'] for r in state['pending_imports']], [self.receipt['id']])
        self.assertEqual(self.switch(other_id), 409)
        self.executor.assert_not_called()
        self.assertEqual(self.recover().status_code, 202)
        self.assertEqual(self.executor.call_args.args[0].movie_root, self.config.movie_root)
        self.assertEqual(self.switch(other_id), 200)

    def test_instance_switch_revalidates_all_receipts_and_preserves_real_blocks(self):
        other_id = self.inactive_receipt()
        with patch.object(self.manager, '_blocked', True):
            self.assertEqual(self.switch('default'), 409)
        with patch.object(self.manager.repairs, 'public', return_value={'blocked': True}):
            self.assertEqual(self.switch('default'), 409)
        second = self.path.with_name('b' * 32 + '.json')
        for change in [dict(connection_id='b' * 64), dict(files=[]), dict(global_blocked=True),
                       dict(state='start_pending', global_blocked=True)]:
            with self.subTest(change=change):
                second.write_text(json.dumps(dict(self.receipt, id=second.stem, **change)), encoding='utf-8')
                # Restart with the other library selected to test each failure independently.
                self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {})
                self.client = self.app.test_client()
                self.assertEqual(self.switch('default'), 409)
                self.assertEqual(self.store.active_instance('radarr'), other_id)
        self.executor.assert_not_called()

    def test_sonarr_receipt_when_the_selected_profile_has_no_series_root(self):
        self.path.unlink()
        series = Path(self.config.data_root) / 'anime'
        series.mkdir()
        rows = [dict(id='default', name='Standard'),
                dict(name='Anime', sonarr_url='http://anime.example', sonarr_public_url='',
                     sonarr_api_key='anime-secret', series_root=str(series))]
        saved = self.client.put('/api/settings', headers=self.headers, json={'instances': {'sonarr': rows}})
        self.assertEqual(saved.status_code, 200, saved.json)
        self.headers['X-SeedPatrol-Revision'] = saved.json['instance_revision']
        plan = dict(self.plan, library='sonarr', files=[dict(self.plan['files'][0], source=str(series / 'E01.mkv'))])
        self.path, self.receipt = write_pending(replace(self.config, series_root=str(series)), plan)
        self.receipt['phase'] = 'import_recheck'
        self.save_receipt()
        self.assertTrue(self.manager.public()['blocked'])
        self.assertEqual(self.switch(saved.json['instances']['sonarr'][1]['id'], 'sonarr'), 200)
        self.assertFalse(self.manager.public()['blocked'])
        self.assertEqual(self.manager.public()['pending_imports'][0]['library'], 'sonarr')
        self.executor.assert_not_called()

    def test_explicit_recovery_updates_pending_history_and_exact_movie(self):
        with patch('linkcheck.torrent_import_manager.execute_import') as add:
            self.assertEqual(self.recover().status_code, 202)
            add.assert_not_called()
        self.assertEqual(self.executor.call_args.args[1], self.receipt['id'])
        state = self.manager.public()
        self.assertFalse(state['blocked'])
        self.assertEqual(state['pending_imports'], [])
        self.assertTrue(state['result']['recovered'])
        history = self.store.list_history()['items'][0]
        self.assertEqual(history['status'], 'success')
        self.assertEqual(history['details']['stage'], 'recovery')
        self.assertTrue(history['details']['recovered'])
        self.assertIn('erneut vollständig geprüft und gestartet', history['summary'])
        self.assertNotIn(self.source, json.dumps(history))
        movie = self.store.snapshot()['movies'][0]
        self.assertEqual(movie['statuses']['tracker.example']['status'], 'linked')
        self.assertEqual(self.store.snapshot()['scanned_at'], 'previous')
        self.assertEqual(self.recover().status_code, 404)

    def test_request_requires_auth_csrf_origin_and_only_exact_journal_id(self):
        for value in ({}, {'journal_id': []}, {'journal_id': '../' + 'a' * 29},
                      {'journal_id': 'A' * 32}, {'journal_id': 'a' * 32, 'start': True}):
            self.assertEqual(self.recover(json=value).status_code, 400)
        self.assertEqual(self.recover(headers={}).status_code, 403)
        self.assertEqual(self.recover(headers=dict(self.headers, Origin='http://elsewhere.example')).status_code, 403)
        protected = create_app(replace(self.config, app_password='secret'), self.store).test_client()
        self.assertEqual(protected.post('/api/torrent-import/recover',
            json={'journal_id': self.receipt['id']}, headers=self.headers).status_code, 401)
        self.executor.assert_not_called()

    def test_busy_disabled_early_phase_and_changed_connection_do_not_start(self):
        self.scans.state['running'] = True
        self.assertEqual(self.recover().status_code, 409)
        self.scans.state['running'] = False
        with patch.object(self.manager, 'config', replace(self.config, repair_enabled=False)):
            self.assertEqual(self.recover().status_code, 403)
        self.receipt['phase'] = 'import_add'
        self.save_receipt()
        self.assertEqual(self.recover().status_code, 409)
        self.receipt['phase'] = 'import_verify_final'
        self.receipt['connection_id'] = 'f' * 64
        self.save_receipt()
        self.assertEqual(self.recover().status_code, 409)
        self.executor.assert_not_called()

    def test_overlapping_second_journal_is_rejected(self):
        other_path, other = write_pending(self.config, self.plan)
        self.assertEqual(self.recover().status_code, 409)
        self.assertTrue(other_path.exists())
        self.executor.assert_not_called()

    def test_recheck_timeout_is_eligible_for_explicit_recovery(self):
        self.receipt['phase'] = 'import_recheck'
        self.save_receipt()
        self.assertEqual(self.recover().status_code, 202)
        self.assertEqual(self.executor.call_args.args[1], self.receipt['id'])
        self.assertEqual(self.manager.public()['pending_imports'], [])
        self.assertTrue(self.manager.public()['result']['recovered'])

    def test_scoped_failure_remains_pending_without_blocking_others(self):
        self.executor.side_effect = ImportError('Inhalt stimmt nicht überein.', uncertain=True,
            blocked=False, movie_blocked=True, safe_to_continue=True)
        self.assertEqual(self.recover().status_code, 202)
        self.assertFalse(self.manager.public()['blocked'])
        self.assertEqual(len(self.manager.public()['pending_imports']), 1)
        self.assertIsNone(self.manager.public()['result'])
        history = self.store.list_history()['items'][0]
        self.assertEqual(history['status'], 'error')
        self.assertTrue(history['details']['movie_blocked'])
        self.assertIn('Inhalt stimmt nicht', history['details']['error'])

    def test_unconfirmed_result_never_claims_recovery(self):
        self.executor.side_effect = lambda *a: dict(self.result, verified=False)
        self.assertEqual(self.recover().status_code, 202)
        self.assertTrue(self.manager.public()['blocked'])
        self.assertIsNone(self.manager.public()['result'])

    def test_background_recovery_survives_browser_close_and_live_journal_poll(self):
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            self.receipt.update(state='start_pending', global_blocked=True)
            self.save_receipt()
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Test worker not released')
            self.assertFalse(args[-1].is_set())
            return self.success(*args)
        self.executor.side_effect = delayed
        try:
            with self.app.test_client() as original:
                response = original.post('/api/torrent-import/recover',
                    json={'journal_id': self.receipt['id']}, headers=self.headers)
                self.assertEqual(response.status_code, 202)
                self.assertTrue(entered.wait(2))
            del original
            reopened = self.app.test_client()
            state = reopened.get('/api/state').json
            self.assertTrue(state['scan']['running'])
            self.assertEqual(state['scan']['kind'], 'import_recover')
            self.assertFalse(state['torrent_import']['blocked'])
            self.assertEqual(reopened.post('/api/torrent-import/recover',
                json={'journal_id': self.receipt['id']}, headers=self.headers).status_code, 409)
        finally:
            release.set()
            self.join()
        self.assertFalse(self.manager.public()['blocked'])
        self.assertEqual(self.store.list_history()['items'][0]['status'], 'success')

    def test_already_started_is_reported_as_verified_without_claiming_new_start(self):
        self.result['already_started'] = True
        self.assertEqual(self.recover().status_code, 202)
        history = self.store.list_history()['items'][0]
        self.assertIn('war bereits gestartet', history['summary'])
        self.assertTrue(history['details']['already_started'])

    def test_changed_snapshot_path_is_not_marked_linked(self):
        snapshot = self.store.snapshot()
        snapshot['movies'][0]['path'] = str(Path(self.config.movie_root) / 'Replacement.mkv')
        self.store.set_snapshot(snapshot)
        self.assertEqual(self.recover().status_code, 202)
        self.assertEqual(self.store.snapshot()['movies'][0]['statuses'], {})
        self.assertIn('normalen Scan', self.manager.public()['result']['message'])
