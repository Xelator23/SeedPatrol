from copy import deepcopy
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.store import Store
from linkcheck.torrent_import_fs import ImportError
from tests import test_automatic_import as automatic_fixtures


class ImportApplicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Config('http://radarr', 'http://radarr', 'private-key', 'http://qbit', '', '',
                             str(root), str(root / 'movies'), str(root / 'torrents'), str(root / 'config'),
                             repair_enabled=True)
        for folder in (self.config.movie_root, self.config.torrent_root, self.config.config_dir):
            Path(folder).mkdir()
        self.store = Store(root / 'state.sqlite3')
        self.path = str(Path(self.config.movie_root) / 'Film.mkv')
        self.previous = dict(scanned_at='previous', complete=False, warnings=['prior warning'], movies=[
            dict(id=1, title='Film', path=self.path, statuses={'other.example': dict(status='linked')}),
            dict(id=2, title='Other', path='other.mkv', statuses={})])
        self.store.set_snapshot(self.previous)
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {})
        self.client = self.app.test_client()
        self.headers = {'X-LinkCheck-Request': '1'}
        self.manager = self.app.extensions['linkcheck_imports']
        self.scans = self.app.extensions['linkcheck_manager']
        self.plan = dict(movie_id=1, movie_title='Film', torrent_name='Original', infohash='a' * 40,
                         tracker_domains=['rocket.example'], torrent_bytes=b'private-passkey',
                         save_path=str(Path(self.config.torrent_root) / 'chosen'), category='Movies', tags=['mine'],
                         files=[dict(source=self.path, target=str(Path(self.config.torrent_root) / 'chosen' / 'Original.mkv'),
                                     relative_path='Original.mkv', length=4, kind='video', source_signature='sig',
                                     sha256='b' * 64, already_linked=False)], warnings=[])
        self.preparer = patch('linkcheck.torrent_import_manager.prepare_import', side_effect=lambda *a: deepcopy(self.plan)).start()
        self.qbit_class = patch('linkcheck.torrent_import_manager.QbitClient').start()
        self.qbit = self.qbit_class.return_value
        self.qbit.import_options.return_value = dict(categories=[dict(name='Movies', save_path='/data/torrents/category')], tags=['mine'])
        self.qbit.torrent_by_hash.return_value = None
        self.executor = patch('linkcheck.torrent_import_manager.execute_import', return_value=dict(
            verified=True, stopped=False, started=True, complete=True, progress=1.0, missing_nfo_count=0, missing_subtitle_count=0, linked_count=1, already_linked_count=0,
            save_path=self.plan['save_path'], category='Movies', tags=['mine'], message='Verified',
            tracker_domains=['rocket.example'])).start()

    def tearDown(self):
        self.scans.stop()
        self.join()
        patch.stopall()
        self.store.close()
        self.tmp.cleanup()

    def join(self):
        if self.scans.thread:
            self.scans.thread.join(3)
            self.assertFalse(self.scans.thread.is_alive())

    def payload(self, **changes):
        return dict(movie_id='1', category='Movies', tags='["mine"]', save_path=self.plan['save_path'],
                    torrent=(io.BytesIO(b'private-passkey'), 'film.torrent'), **changes)

    def post_plan(self, data=None, headers=None):
        response = self.client.post('/api/torrent-import/plan', data=self.payload() if data is None else data,
                                    headers=self.headers if headers is None else headers)
        self.join()
        return response

    def apply(self, plan_id=None, extra=None):
        plan_id = plan_id or self.manager.public()['plan']['id']
        response = self.client.post('/api/torrent-import/apply', json=dict(plan_id=plan_id, **(extra or {})), headers=self.headers)
        self.join()
        return response

    def select_qui(self):
        response = self.client.put('/api/settings', json=dict(torrent_backend='qui', qbit_url='',
            qui_url='http://qui.example/base', qui_api_key='private-qui-key', qui_instance_id=3), headers=self.headers)
        self.assertEqual(response.status_code, 200, response.json)
        self.config = self.app.extensions['linkcheck_config']
        self.store.set_snapshot(self.previous)

    def test_explicit_choices_flow_to_review_then_apply_without_default(self):
        response = self.client.get('/api/torrent-import/options')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['torrent_root'], self.config.torrent_root)
        self.assertNotIn('save_path', response.json)
        self.assertEqual(self.post_plan().status_code, 202)
        self.executor.assert_not_called()
        call = self.preparer.call_args.args
        self.assertEqual(call[2:7], (1, b'private-passkey', self.plan['save_path'], 'Movies', ['mine']))
        state = self.client.get('/api/state')
        self.assertNotIn(b'private-passkey', state.data)
        self.assertNotIn(b'private-key', state.data)
        self.assertNotIn(b'source_signature', state.data)
        self.assertNotIn(b'torrent_bytes', state.data)
        plan_id = state.json['torrent_import']['plan']['id']
        self.assertEqual(self.apply(plan_id).status_code, 202)
        result = self.manager.public()['result']
        self.assertFalse(result['stopped'])
        self.assertTrue(result['started'])
        self.assertEqual(result['category'], 'Movies')
        snapshot = self.store.snapshot()
        self.assertEqual(snapshot['movies'][1], self.previous['movies'][1])
        for key in ('scanned_at', 'complete', 'warnings'):
            self.assertEqual(snapshot[key], self.previous[key])
        self.assertEqual(snapshot['movies'][0]['statuses']['other.example']['status'], 'linked')
        self.assertEqual(snapshot['movies'][0]['statuses']['rocket.example']['status'], 'linked')
        self.assertEqual(self.apply(plan_id).status_code, 409)

    def test_empty_destination_rejected_without_worker_or_default(self):
        data = self.payload()
        data['save_path'] = ''
        self.assertEqual(self.post_plan(data).status_code, 400)
        self.preparer.assert_not_called()

    def test_no_category_or_tags_is_explicitly_valid(self):
        self.plan.update(category='', tags=[])
        data = self.payload()
        data.update(category='', tags='[]')
        self.assertEqual(self.post_plan(data).status_code, 202)
        self.assertEqual(self.manager.public()['plan']['category'], '')
        self.assertEqual(self.manager.public()['plan']['tags'], [])

    def test_upload_requires_csrf_origin_auth_and_multipart(self):
        self.assertEqual(self.post_plan(headers={}).status_code, 403)
        self.assertEqual(self.post_plan(headers=dict(self.headers, Origin='http://elsewhere')).status_code, 403)
        self.assertEqual(self.client.post('/api/torrent-import/plan', json={}, headers=self.headers).status_code, 415)
        self.assertEqual(self.client.post('/api/scan', data=self.payload(), headers=self.headers).status_code, 415)
        protected = create_app(replace(self.config, app_password='secret'), self.store).test_client()
        self.assertEqual(protected.post('/api/torrent-import/plan', data=self.payload(), headers=self.headers).status_code, 401)
        self.preparer.assert_not_called()

    def test_upload_rejects_duplicate_fields_invalid_tags_and_unknown_options(self):
        for change in ({'save_path': ' '}, {'movie_id': '-1'}, {'movie_id': 'true'}, {'tags': '{}'},
                       {'tags': '["mine", "mine"]'}, {'tags': '["one,two"]'}, {'tags': '[3]'},
                       {'category': 'bad\nname'}, {'extra': 'untrusted'}):
            with self.subTest(change=change):
                data = self.payload()
                data.update(change)
                self.assertEqual(self.post_plan(data).status_code, 400)
        data = MultiDict(self.payload())
        data.add('save_path', '/data/torrents/upload')
        self.assertEqual(self.post_plan(data).status_code, 400)
        self.preparer.assert_not_called()

    def test_uploaded_bytes_limit_and_normal_request_limit(self):
        data = self.payload()
        data['torrent'] = (io.BytesIO(b'x' * (16 * 1024 * 1024 + 1)), 'big.torrent')
        response = self.post_plan(data)
        self.assertEqual(response.status_code, 413)
        self.assertIsNotNone(response.json)
        self.assertEqual(self.client.post('/api/scan', json={'deep': False, 'large': 'x' * 70000}, headers=self.headers).status_code, 413)
        data = self.payload()
        data['torrent'] = (io.BytesIO(b'x' * 70000), 'normal.torrent')
        self.assertEqual(self.post_plan(data).status_code, 202)

    def test_disabled_missing_movie_and_busy_are_rejected(self):
        with patch.object(self.manager, 'config', replace(self.config, repair_enabled=False)):
            self.assertEqual(self.post_plan().status_code, 403)
        self.scans.state['running'] = True
        try:
            self.assertEqual(self.post_plan().status_code, 409)
        finally:
            self.scans.state['running'] = False
        data = self.payload()
        data['movie_id'] = '999'
        self.assertEqual(self.post_plan(data).status_code, 404)
        self.preparer.assert_not_called()

    def test_stale_choices_duplicate_torrent_and_preflight_error_prevent_plan(self):
        cases = [lambda: setattr(self.qbit.import_options, 'return_value', dict(categories=[], tags=['mine'])),
                 lambda: setattr(self.qbit.import_options, 'return_value', dict(categories=[dict(name='Movies')], tags=[])),
                 lambda: setattr(self.qbit.torrent_by_hash, 'return_value', dict(hash='a' * 40)),
                 lambda: setattr(self.qbit.import_preflight, 'side_effect', ClientError('Unsupported qBit'))]
        for setup in cases:
            self.qbit.import_options.return_value = dict(categories=[dict(name='Movies')], tags=['mine'])
            self.qbit.torrent_by_hash.return_value = None
            self.qbit.import_preflight.side_effect = None
            setup()
            self.assertEqual(self.post_plan().status_code, 202)
            self.assertIsNone(self.manager.public()['plan'])
            self.assertIsNotNone(self.manager.public()['error'])
        self.executor.assert_not_called()

    def test_apply_accepts_only_review_token_and_rejects_expired_or_changed_plan(self):
        self.post_plan()
        token = self.manager.public()['plan']['id']
        self.assertEqual(self.apply('wrong-token').status_code, 409)
        self.assertEqual(self.apply(token, {'save_path': '/another'}).status_code, 400)
        self.manager._expires = 0
        self.assertEqual(self.apply(token).status_code, 409)
        self.post_plan()
        self.plan['files'][0]['sha256'] = 'c' * 64
        self.assertEqual(self.apply().status_code, 202)
        self.assertIsNotNone(self.manager.public()['error'])
        self.executor.assert_not_called()

    def test_cancelled_preview_cannot_leave_usable_plan(self):
        entered = threading.Event()
        def delayed(*args):
            entered.set()
            args[-1].wait(2)
            return deepcopy(self.plan)
        self.preparer.side_effect = delayed
        response = self.client.post('/api/torrent-import/plan', data=self.payload(), headers=self.headers)
        self.assertEqual(response.status_code, 202)
        self.assertTrue(entered.wait(1))
        self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 409)
        self.client.post('/api/scan/cancel', json={}, headers=self.headers)
        self.join()
        self.assertIsNone(self.manager.public()['plan'])
        self.assertEqual(self.scans.status()['phase'], 'cancelled')
        self.assertEqual(self.store.snapshot(), self.previous)

    def test_uncertain_import_error_never_reports_success(self):
        self.post_plan()
        self.executor.side_effect = ClientError('Links retained; inspect qBit')
        self.apply()
        self.assertIsNone(self.manager.public()['result'])
        self.assertEqual(self.manager.public()['error'], 'Links retained; inspect qBit')
        self.assertTrue(self.manager.public()['blocked'])
        self.assertEqual(self.store.snapshot(), self.previous)

    def test_polling_active_executor_journal_does_not_latch_global_block(self):
        self.post_plan()
        success = deepcopy(self.executor.return_value)

        def execute(config, plan, progress, cancel):
            path, receipt = automatic_fixtures.write_pending(config, plan)
            receipt.update(state='add_pending', global_blocked=True)
            path.write_text(json.dumps(receipt), encoding='utf-8')
            try:
                self.assertTrue(self.manager._executing)
                with self.app.test_client() as another_browser:
                    state = another_browser.get('/api/state').json
                    self.assertTrue(state['scan']['running'])
                    self.assertFalse(state['torrent_import']['blocked'])
            finally:
                path.unlink()
            return success

        self.executor.side_effect = execute
        self.apply()
        self.assertFalse(self.manager._executing)
        self.assertFalse(self.manager.public()['blocked'])
        self.assertTrue(self.manager.public()['result']['verified'])

    def test_unknown_executor_return_blocks_without_claiming_success(self):
        for result in (None, [], {'verified': False, 'started': False}):
            with self.subTest(result=result):
                self.manager._blocked = False
                self.post_plan()
                self.executor.return_value = result
                self.apply()
                self.assertIsNone(self.manager.public()['result'])
                self.assertTrue(self.manager.public()['blocked'])
                self.assertFalse(self.manager._executing)

    def test_uncertain_import_blocks_further_plans_and_options(self):
        self.post_plan()
        self.executor.side_effect = ImportError('Inspect retained links', uncertain=True)
        self.apply()
        self.assertTrue(self.manager.public()['blocked'])
        self.assertEqual(self.client.get('/api/torrent-import/options').status_code, 409)
        self.assertEqual(self.post_plan().status_code, 409)

    def test_restart_with_import_journal_blocks_writes_without_deleting_it(self):
        directory = Path(self.config.config_dir) / 'imports'
        directory.mkdir()
        journal = directory / 'unfinished.json'
        journal.write_text('{"state":"uncertain"}', encoding='utf-8')
        restarted = create_app(self.config, self.store)
        self.assertTrue(restarted.extensions['linkcheck_imports'].public()['blocked'])
        self.assertEqual(restarted.test_client().get('/api/torrent-import/options').status_code, 409)
        self.assertTrue(journal.exists())

    def test_valid_pending_journal_survives_restart_and_settings_without_blocking_other_movies(self):
        journal, receipt = automatic_fixtures.write_pending(self.config, self.plan)
        restarted = create_app(self.config, self.store)
        client = restarted.test_client()
        manager = restarted.extensions['linkcheck_imports']
        state = client.get('/api/state').json['torrent_import']
        self.assertFalse(state['blocked'])
        self.assertEqual(state['pending_imports'][0]['movie_id'], 1)
        self.assertEqual(client.get('/api/torrent-import/options').status_code, 200)
        response = client.post('/api/torrent-import/plan', data=self.payload(), headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.preparer.assert_not_called()
        self.executor.assert_not_called()
        self.plan.update(movie_id=2, movie_title='Other', infohash='f' * 40)
        self.plan['files'][0].update(source=str(Path(self.config.movie_root) / 'Other.mkv'),
                                     target=str(Path(self.config.torrent_root) / 'chosen' / 'Other.mkv'))
        data = self.payload()
        data['movie_id'] = '2'
        response = client.post('/api/torrent-import/plan', data=data, headers=self.headers)
        self.assertEqual(response.status_code, 202)
        scans = restarted.extensions['linkcheck_manager']
        scans.thread.join(3)
        self.assertFalse(scans.thread.is_alive())
        self.assertEqual(manager.public()['plan']['movie_id'], 2)
        self.assertFalse(manager.public()['blocked'])
        self.executor.assert_not_called()
        result = client.put('/api/settings', json={'qbit_password': 'replacement-password'}, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(manager.public()['pending_imports'][0]['id'], receipt['id'])
        self.assertFalse(manager.public()['blocked'])
        self.assertIsNone(manager.public()['plan'])
        self.assertTrue(journal.exists())

    def test_startup_old_malformed_foreign_root_and_global_journals_remain_global(self):
        for mode in ('v1', 'malformed', 'foreign-root', 'global'):
            with self.subTest(mode=mode):
                path, receipt = automatic_fixtures.write_pending(self.config, self.plan)
                if mode == 'v1':
                    receipt['version'] = 1
                elif mode == 'foreign-root':
                    receipt['roots_id'] = 'f' * 64
                elif mode == 'global':
                    receipt['global_blocked'] = True
                path.write_text('{' if mode == 'malformed' else json.dumps(receipt), encoding='utf-8')
                try:
                    restarted = create_app(self.config, self.store)
                    client = restarted.test_client()
                    self.assertTrue(client.get('/api/state').json['torrent_import']['blocked'])
                    self.assertEqual(client.get('/api/torrent-import/options').status_code, 409)
                    self.assertEqual(client.post('/api/torrent-import/plan', data=self.payload(),
                                                 headers=self.headers).status_code, 409)
                    self.assertTrue(path.exists())
                    self.executor.assert_not_called()
                finally:
                    path.unlink()

    def test_manual_scoped_error_without_durable_journal_must_block_globally(self):
        self.post_plan()
        self.executor.side_effect = ImportError('Claimed isolation without durable proof', uncertain=True,
            blocked=False, movie_blocked=True, safe_to_continue=True)
        self.apply()
        self.assertTrue(self.manager.public()['blocked'])
        self.assertEqual(self.client.get('/api/torrent-import/options').status_code, 409)
        event = self.store.list_history(limit=1)['items'][0]
        self.assertTrue(event['details']['blocked'])
        self.assertFalse(event['details']['movie_blocked'])

    def test_manual_scoped_error_with_durable_journal_records_movie_error_without_global_block(self):
        self.post_plan()
        def uncertain(config, plan, progress, cancel):
            automatic_fixtures.write_pending(config, plan)
            raise ImportError('Inspect private-key https://private.example/token', uncertain=True,
                blocked=False, movie_blocked=True, safe_to_continue=True)
        self.executor.side_effect = uncertain
        self.apply()
        state = self.manager.public()
        self.assertFalse(state['blocked'])
        self.assertEqual(state['pending_imports'][0]['movie_id'], 1)
        self.assertEqual(self.client.get('/api/torrent-import/options').status_code, 200)
        self.assertEqual(self.post_plan().status_code, 409)
        event = self.store.list_history(limit=1)['items'][0]
        self.assertTrue(event['details']['movie_blocked'])
        self.assertFalse(event['details']['blocked'])
        self.assertEqual(event['status'], 'error')
        self.assertNotIn('private-key', str(event))
        self.assertNotIn('private.example', str(event))

    def test_snapshot_failure_does_not_hide_verified_started_import(self):
        self.post_plan()
        with patch.object(self.manager, '_update_movie', side_effect=OSError('disk error')):
            self.apply()
        self.assertTrue(self.manager.public()['result']['verified'])
        self.assertTrue(self.manager.public()['result']['started'])
        self.assertFalse(self.manager.public()['result']['stopped'])
        self.assertIn('normalen Scan', self.manager.public()['result']['message'])

    def test_missing_nfo_import_reports_partial_total_and_confirmed_start_in_history(self):
        self.executor.return_value.update(complete=False, progress=.995, missing_nfo_count=1, missing_subtitle_count=2)
        self.post_plan()
        self.apply()
        result = self.manager.public()['result']
        self.assertTrue(result['verified'])
        self.assertTrue(result['started'])
        self.assertFalse(result['complete'])
        self.assertEqual(result['progress'], .995)
        self.assertEqual(result['missing_nfo_count'], 1)
        self.assertEqual(result['missing_subtitle_count'], 2)
        event = self.store.list_history(limit=1)['items'][0]
        self.assertEqual(event['status'], 'success')
        self.assertFalse(event['details']['complete'])
        self.assertTrue(event['details']['started'])
        self.assertEqual(event['details']['missing_nfo_count'], 1)
        self.assertEqual(event['details']['missing_subtitle_count'], 2)
        self.assertIn('Fehlende NFOs', event['summary'])

    def test_missing_nfo_is_disclosed_and_changed_download_list_requires_new_review(self):
        self.plan['missing_files'] = [dict(kind='nfo', relative_path='Original.nfo', length=4)]
        self.post_plan()
        self.assertEqual(self.manager.public()['plan']['missing_files'], self.plan['missing_files'])
        self.plan['missing_files'].append(dict(kind='nfo', relative_path='Unexpected.nfo', length=4))
        self.apply()
        self.executor.assert_not_called()
        self.assertIn('geändert', self.manager.public()['error'])


    def test_only_observed_tracker_hosts_receive_link_evidence(self):
        self.plan['tracker_domains'].append('not-added.example')
        self.post_plan()
        self.apply()
        statuses = self.store.snapshot()['movies'][0]['statuses']
        self.assertIn('rocket.example', statuses)
        self.assertNotIn('not-added.example', statuses)
        self.assertNotIn('not-added.example', {row['id'] for row in self.store.list_trackers()})

    def test_unresolved_repair_blocks_options_and_plan(self):
        with patch.object(self.manager.repairs, 'public', return_value={'blocked': True}):
            self.assertEqual(self.client.get('/api/torrent-import/options').status_code, 409)
            self.assertEqual(self.post_plan().status_code, 409)
        self.preparer.assert_not_called()

    def test_native_qui_options_review_and_apply_keep_explicit_destination_and_choices(self):
        self.select_qui()
        self.assertTrue(self.client.get('/api/state').json['config']['manual_import_supported'])
        options = self.client.get('/api/torrent-import/options')
        self.assertEqual(options.status_code, 200)
        self.assertEqual(options.json['torrent_backend'], 'qui')
        self.assertEqual(options.json['qui_instance_id'], 3)
        self.assertNotIn('save_path', options.json)
        self.assertEqual(self.post_plan().status_code, 202)
        reviewed = self.manager.public()['plan']
        self.assertEqual((reviewed['torrent_backend'], reviewed['qui_instance_id']), ('qui', 3))
        self.assertEqual((reviewed['save_path'], reviewed['category'], reviewed['tags']),
                         (self.plan['save_path'], 'Movies', ['mine']))
        serialized = self.client.get('/api/state').get_data(as_text=True)
        for secret in ('private-qui-key', 'private-passkey', '_backend_binding', 'torrent_bytes'):
            self.assertNotIn(secret, serialized)
        self.executor.assert_not_called()
        self.assertEqual(self.apply(reviewed['id']).status_code, 202)
        result = self.manager.public()['result']
        self.assertEqual((result['torrent_backend'], result['qui_instance_id']), ('qui', 3))
        self.assertFalse(result['stopped'])
        self.assertTrue(result['started'])
        self.assertEqual(self.executor.call_args.args[0], self.config)
        self.assertTrue(all(call.args[0].torrent_backend == 'qui' and call.args[0].qui_instance_id == 3
                            for call in self.qbit_class.call_args_list))
        self.qbit.import_preflight.assert_called()
        self.assertEqual(self.apply(reviewed['id']).status_code, 409)

    def test_native_qui_preflight_failure_and_write_disable_still_block(self):
        self.select_qui()
        self.qbit.import_preflight.side_effect = ClientError('Qui: unsichere Torrent-Einstellungen.')
        self.assertEqual(self.client.get('/api/torrent-import/options').status_code, 409)
        self.assertEqual(self.post_plan().status_code, 202)
        self.assertIsNone(self.manager.public()['plan'])
        self.preparer.assert_not_called()
        self.executor.assert_not_called()
        self.qbit.import_preflight.side_effect = None
        response = self.client.put('/api/settings', json={'repair_enabled': False}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get('/api/torrent-import/options').status_code, 403)
        self.assertEqual(self.post_plan().status_code, 403)

    def test_settings_changes_discard_qui_review_before_any_new_connection(self):
        for changes in ({'qui_instance_id': 4}, {'qui_url': 'http://other-qui.example'},
                        {'qui_api_key': 'changed-private-key'},
                        {'torrent_backend': 'qbit', 'qbit_url': 'http://qbit.example'}):
            with self.subTest(changes=changes):
                self.select_qui()
                self.assertEqual(self.post_plan().status_code, 202)
                token = self.manager.public()['plan']['id']
                response = self.client.put('/api/settings', json=changes, headers=self.headers)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json['requires_rescan'])
                self.assertIsNone(self.manager.public()['plan'])
                calls = self.qbit_class.call_count
                self.assertEqual(self.apply(token).status_code, 409)
                self.assertEqual(self.qbit_class.call_count, calls)
        self.executor.assert_not_called()

    def test_private_plan_binding_also_rejects_replaced_config_without_reconfigure(self):
        self.select_qui()
        for changes in ({'qui_instance_id': 4}, {'qui_url': 'http://other.example'},
                        {'qui_api_key': 'changed-key'}, {'torrent_backend': 'qbit'}):
            with self.subTest(changes=changes):
                self.manager.config = self.config
                self.assertEqual(self.post_plan().status_code, 202)
                token = self.manager.public()['plan']['id']
                self.manager.config = replace(self.config, **changes)
                calls = self.qbit_class.call_count
                self.assertEqual(self.apply(token).status_code, 409)
                self.assertIsNone(self.manager.public()['plan'])
                self.assertEqual(self.qbit_class.call_count, calls)
        self.executor.assert_not_called()


if __name__ == '__main__':
    unittest.main()
