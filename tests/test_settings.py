import os
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config, default_config_dir
from linkcheck.settings import apply_settings
from linkcheck.store import Store


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in ('movies', 'torrents'):
            (self.root / name).mkdir()
        self.config = Config('http://radarr.example:7878', 'http://radarr.example:7878', 'old-key',
                             'http://qbit.example:8080', 'old-user', 'old-password', str(self.root),
                             str(self.root / 'movies'), str(self.root / 'torrents'), str(self.root),
                             port=8123, app_username='bootstrap-user')
        self.store = Store(self.root / 'state.sqlite3')
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {
            'movies': [], 'complete': True, 'scanned_at': 'now'})
        self.client = self.app.test_client()
        self.headers = {'X-LinkCheck-Request': '1'}

    def tearDown(self):
        manager = self.app.extensions['linkcheck_manager']
        manager.stop()
        if manager.thread:
            manager.thread.join(3)
        self.store.close()
        self.tmp.cleanup()

    def save(self, data):
        if data is None:
            return self.client.put('/api/settings', data='null', content_type='application/json', headers=self.headers)
        return self.client.put('/api/settings', json=data, headers=self.headers)

    def current(self):
        return self.app.extensions['linkcheck_config']

    def test_masked_get_and_persisted_overrides_survive_restart(self):
        result = self.save({'radarr_url': 'https://radarr-new.example/base/',
                            'radarr_api_key': 'new-key', 'qbit_password': 'new-password'})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.json['requires_rescan'])
        for route in ('/api/settings', '/api/state'):
            response = self.client.get(route)
            for secret in ('old-key', 'new-key', 'old-password', 'new-password'):
                self.assertNotIn(secret, response.get_data(as_text=True))
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        public = self.client.get('/api/settings').json
        self.assertEqual(public['secrets'], {'radarr_api_key_configured': True, 'qbit_password_configured': True,
                                             'qui_api_key_configured': False, 'sonarr_api_key_configured': False})
        other_store = Store(self.root / 'state.sqlite3')
        try:
            restarted = create_app(replace(self.config, radarr_api_key='changed-env'), other_store)
            loaded = restarted.extensions['linkcheck_config']
            self.assertEqual(loaded.radarr_api_key, 'new-key')
            self.assertEqual(loaded.qbit_password, 'new-password')
            self.assertEqual(loaded.radarr_url, 'https://radarr-new.example/base')
            self.assertEqual(loaded.port, 8123)
            self.assertEqual(loaded.config_dir, str(self.root))
            self.assertEqual(loaded.app_username, 'bootstrap-user')
        finally:
            other_store.close()

    def test_blank_or_missing_secrets_keep_values_and_false_clear_flags_do_not_clear(self):
        self.assertEqual(self.save({'qbit_username': 'other-user', 'radarr_api_key': '',
                                   'qbit_password': '', 'clear_radarr_api_key': False,
                                   'clear_qbit_password': False}).status_code, 200)
        self.assertEqual(self.current().radarr_api_key, 'old-key')
        self.assertEqual(self.current().qbit_password, 'old-password')
        self.assertEqual(self.save({'qbit_username': 'again'}).status_code, 200)
        self.assertEqual(self.current().radarr_api_key, 'old-key')
        self.assertEqual(self.current().qbit_password, 'old-password')

    def test_explicit_clear_survives_env_fallback_on_restart(self):
        response = self.save({'clear_radarr_api_key': True, 'clear_qbit_password': True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['secrets'], {'radarr_api_key_configured': False, 'qbit_password_configured': False,
                                                   'qui_api_key_configured': False, 'sonarr_api_key_configured': False})
        restarted = create_app(self.config, self.store)
        self.assertEqual(restarted.extensions['linkcheck_config'].radarr_api_key, '')
        self.assertEqual(restarted.extensions['linkcheck_config'].qbit_password, '')
        self.assertEqual(self.save({'clear_radarr_api_key': True, 'radarr_api_key': 'contradiction'}).status_code, 400)

    def test_hot_reload_updates_every_worker_and_invalidates_old_proof_and_plans(self):
        previous = {'movies': [{'id': 42, 'path': '/old/path'}], 'complete': True}
        self.store.set_snapshot(previous)
        repairs = self.app.extensions['linkcheck_repairs']
        imports = self.app.extensions['linkcheck_imports']
        repairs._plan = {'id': 'old-repair'}
        imports._plan = {'id': 'old-import'}
        imports._result = {'verified': True}
        changed = self.save({'radarr_url': 'https://new.example'})
        self.assertEqual(changed.status_code, 200)
        self.assertIsNone(self.store.snapshot())
        self.assertIsNone(self.client.get('/api/state').json['snapshot'])
        self.assertIsNone(repairs._plan)
        self.assertIsNone(imports._plan)
        self.assertIsNone(imports._result)
        for name in ('linkcheck_manager', 'linkcheck_repairs', 'linkcheck_imports'):
            self.assertIs(self.app.extensions[name].config, self.current())
        seen = []
        def scanner(config, *args, **kwargs):
            seen.append(config.radarr_url)
            return {'movies': [], 'complete': True, 'scanned_at': 'new'}
        self.app.extensions['linkcheck_manager'].scanner = scanner
        self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 202)
        self.app.extensions['linkcheck_manager'].thread.join(2)
        self.assertEqual(seen, ['https://new.example'])

    def test_changed_credentials_or_paths_invalidate_but_write_toggle_preserves_snapshot(self):
        for update in ({'qbit_password': 'new'}, {'movie_root': str(self.root / 'next-movies')}):
            self.store.set_snapshot({'movies': [], 'complete': True})
            self.assertTrue(self.save(update).json['requires_rescan'])
            self.assertIsNone(self.store.snapshot())
        snapshot = {'movies': [], 'complete': True}
        self.store.set_snapshot(snapshot)
        with patch('linkcheck.repair_manager.recover_repairs', return_value={'blocked': False, 'warnings': []}):
            saved = self.save({'repair_enabled': True})
        self.assertEqual(saved.status_code, 200)
        self.assertFalse(saved.json['requires_rescan'])
        self.assertEqual(self.store.snapshot(), snapshot)

    def test_busy_rejects_settings_during_all_shared_operation_types(self):
        manager = self.app.extensions['linkcheck_manager']
        before = self.current()
        for kind in ('scan', 'repair_plan', 'repair_apply', 'import_plan', 'import_apply'):
            manager.state.update(running=True, kind=kind)
            self.assertEqual(self.save({'qbit_username': 'changed'}).status_code, 409)
            self.assertEqual(self.client.post('/api/settings/test', json={}, headers=self.headers).status_code, 409)
            self.assertIs(self.current(), before)
            self.assertEqual(self.store.settings(), {})
        manager.state['running'] = False

    def test_busy_real_thread_never_switches_config_in_flight(self):
        entered, release = threading.Event(), threading.Event()
        observed = []
        def scanner(config, *args, **kwargs):
            observed.append(config)
            entered.set()
            release.wait(2)
            observed.append(config)
            return {'movies': [], 'complete': True}
        manager = self.app.extensions['linkcheck_manager']
        manager.scanner = scanner
        self.client.post('/api/scan', json={}, headers=self.headers)
        self.assertTrue(entered.wait(1))
        self.assertEqual(self.save({'radarr_url': 'http://changed.example'}).status_code, 409)
        release.set()
        manager.thread.join(2)
        self.assertEqual(observed, [self.config, self.config])

    def test_invalid_urls_paths_types_and_bootstrap_fields_do_not_write(self):
        invalid = [
            {'radarr_url': 'file:///tmp/data'}, {'qbit_url': 'http://user:secret@example'},
            {'radarr_url': 'https://host.example/?apikey=secret'}, {'qbit_url': 'http://x:99999'},
            {'qbit_url': 'http://['}, {'movie_root': 'relative'}, {'torrent_root': str(self.root.parent)},
            {'movie_root': str(self.root / '..' / 'escape')}, {'repair_enabled': 'true'},
            {'qbit_password': 'line\nbreak'}, {'clear_qbit_password': 'true'},
            {'port': 1111}, {'config_dir': '/tmp/other'}, {'app_password': 'secret'}, [], None]
        for update in invalid:
            with self.subTest(update=update):
                response = self.save(update)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.store.settings(), {})
                self.assertIs(self.current(), self.config)

    def test_failed_storage_does_not_change_live_config_or_snapshot(self):
        snapshot = {'movies': [{'id': 1}]}
        self.store.set_snapshot(snapshot)
        with patch.object(self.store, 'set_settings', side_effect=OSError('secret disk detail')):
            response = self.save({'qbit_username': 'new'})
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('secret disk detail', response.get_data(as_text=True))
        self.assertIs(self.current(), self.config)
        self.assertEqual(self.store.snapshot(), snapshot)

    def test_draft_connection_test_uses_unsaved_secrets_without_persisting_or_disclosing(self):
        observed = []
        class Fake:
            def __init__(self, config):
                observed.append(config)
            def movies(self):
                return [{}, {}]
            def login(self):
                pass
            def torrents(self):
                raise ClientError('draft-secret old-password')
            def close(self):
                pass
        draft = {'radarr_api_key': 'draft-secret', 'qbit_password': '', 'clear_qbit_password': False,
                 'radarr_url': 'http://draft.example'}
        with patch('linkcheck.clients.RadarrClient', Fake), patch('linkcheck.clients.QbitClient', Fake):
            response = self.client.post('/api/settings/test', json=draft, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['radarr']['ok'])
        self.assertFalse(response.json['qbit']['ok'])
        self.assertEqual(len(observed), 2)
        self.assertTrue(all(config.radarr_api_key == 'draft-secret' and config.qbit_password == 'old-password' for config in observed))
        for secret in ('draft-secret', 'old-password'):
            self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertEqual(self.store.settings(), {})
        self.assertIs(self.current(), self.config)

    def test_origin_header_and_json_rules_also_protect_new_settings_routes(self):
        for route, method in (('/api/settings', self.client.put), ('/api/settings/test', self.client.post)):
            self.assertEqual(method(route, json={}).status_code, 403)
            self.assertEqual(method(route, json={}, headers=dict(self.headers, Origin='http://elsewhere.example')).status_code, 403)
            self.assertEqual(method(route, data='{}', headers=self.headers).status_code, 415)

    def test_native_config_directory_is_absolute_and_env_still_overrides(self):
        with patch.dict(os.environ, {'LOCALAPPDATA': str(self.root), 'XDG_CONFIG_HOME': str(self.root)}, clear=True):
            self.assertTrue(Path(default_config_dir()).is_absolute())
            self.assertTrue(Path(default_config_dir()).is_relative_to(self.root))
            self.assertEqual(Config.from_env().config_dir, default_config_dir())
        with patch.dict(os.environ, {'CONFIG_DIR': str(self.root / 'explicit')}):
            self.assertEqual(Config.from_env().config_dir, str(self.root / 'explicit'))


if __name__ == '__main__':
    unittest.main()
