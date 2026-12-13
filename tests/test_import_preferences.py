from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.config import Config
from linkcheck.store import Store


class ImportPreferencesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
                             'http://qbit.example/base', 'private-user', 'private-password',
                             str(root), str(root / 'movies'), str(root / 'torrents'), str(root / 'config'),
                             repair_enabled=True)
        for directory in (self.config.movie_root, self.config.torrent_root, self.config.config_dir):
            Path(directory).mkdir()
        self.path = root / 'state.sqlite3'
        self.store = Store(self.path)
        self.catalog = dict(categories=[dict(name='upload', save_path='/data/torrents/upload'),
                                       dict(name='Movies', save_path='/data/torrents/movies')], tags=['mine'])
        self.client_patch = patch('linkcheck.torrent_import_manager.QbitClient')
        self.factory = self.client_patch.start()
        self.backend = self.factory.return_value
        self.backend.import_options.side_effect = lambda: deepcopy(self.catalog)
        self.headers = {'X-LinkCheck-Request': '1'}
        self.open_app()

    def open_app(self):
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {})
        self.client = self.app.test_client()
        self.manager = self.app.extensions['linkcheck_imports']
        self.scans = self.app.extensions['linkcheck_manager']

    def tearDown(self):
        self.client_patch.stop()
        self.store.close()
        self.tmp.cleanup()

    def options(self):
        response = self.client.get('/api/torrent-import/options')
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def save(self, category, connection_id=None, **extra):
        connection_id = connection_id or self.options()['import_preferences']['connection_id']
        return self.client.put('/api/torrent-import/preferences', json=dict(
            category=category, connection_id=connection_id, **extra), headers=self.headers)

    def test_explicit_category_persists_across_restart_without_path_or_tags(self):
        initial = self.options()
        self.assertEqual(initial['import_preferences']['category'], '')
        connection_id = initial['import_preferences']['connection_id']
        self.assertRegex(connection_id, r'^[0-9a-f]{64}$')
        saved = self.save('Movies', connection_id)
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual(saved.json, dict(import_preferences=dict(category='Movies', connection_id=connection_id)))
        rows = self.store.db.execute('SELECT key,value FROM settings WHERE key LIKE ?',
                                     ('torrent_import_preferences:%',)).fetchall()
        self.assertEqual([(row['key'], row['value']) for row in rows],
                         [('torrent_import_preferences:' + connection_id, '{"category": "Movies"}')])
        self.store.close()
        self.store = Store(self.path)
        self.open_app()
        self.catalog['categories'][1]['save_path'] = '/data/torrents/new-current-path'
        result = self.options()
        self.assertEqual(result['import_preferences'], saved.json['import_preferences'])
        self.assertEqual(result['categories'][1]['save_path'], '/data/torrents/new-current-path')
        self.assertNotIn('save_path', result['import_preferences'])
        self.assertNotIn('tags', result['import_preferences'])

    def test_connection_scope_isolates_backends_urls_and_qui_instances(self):
        original = self.options()['import_preferences']['connection_id']
        self.assertEqual(self.save('Movies', original).status_code, 200)
        variants = [replace(self.config, qbit_url='http://other-qbit.example'),
                    replace(self.config, torrent_backend='qui', qui_url='http://qui.example/base',
                            qui_api_key='qui-secret', qui_instance_id=1),
                    replace(self.config, torrent_backend='qui', qui_url='http://qui.example/base',
                            qui_api_key='qui-secret', qui_instance_id=2),
                    replace(self.config, torrent_backend='qui', qui_url='http://other-qui.example',
                            qui_api_key='qui-secret', qui_instance_id=1)]
        identifiers = {original}
        for config in variants:
            with self.subTest(backend=config.torrent_backend, instance=config.qui_instance_id):
                self.manager.reconfigure(config)
                prefs = self.options()['import_preferences']
                self.assertEqual(prefs['category'], '')
                self.assertNotIn(prefs['connection_id'], identifiers)
                identifiers.add(prefs['connection_id'])
                self.assertEqual(self.save('upload', prefs['connection_id']).status_code, 200)
        self.manager.reconfigure(self.config)
        self.assertEqual(self.options()['import_preferences'], dict(category='Movies', connection_id=original))

    def test_credentials_and_inactive_connection_do_not_change_scope(self):
        for config in (self.config, replace(self.config, torrent_backend='qui', qui_url='http://qui.example',
                                            qui_api_key='original-key', qui_instance_id=7)):
            with self.subTest(backend=config.torrent_backend):
                self.manager.reconfigure(config)
                prefs = self.options()['import_preferences']
                self.assertEqual(self.save('Movies', prefs['connection_id']).status_code, 200)
                changed = replace(config, qbit_password='new-password', qbit_username='new-user',
                                  qui_api_key='new-key', radarr_api_key='new-radarr-key')
                if config.torrent_backend == 'qui':
                    changed = replace(changed, qbit_url='http://unused-qbit.example')
                else:
                    changed = replace(changed, qui_url='http://unused-qui.example', qui_instance_id=100)
                self.manager.reconfigure(changed)
                self.assertEqual(self.options()['import_preferences'], dict(category='Movies', connection_id=prefs['connection_id']))

    def test_deleted_category_is_visible_but_cannot_be_saved_and_get_does_not_mutate(self):
        prefs = self.options()['import_preferences']
        self.assertEqual(self.save('Movies', prefs['connection_id']).status_code, 200)
        self.catalog['categories'] = []
        before = self.store.import_preferences(prefs['connection_id'])
        self.assertEqual(self.options()['import_preferences'], before)
        self.assertEqual(self.save('Movies', prefs['connection_id']).status_code, 409)
        self.assertEqual(self.store.import_preferences(prefs['connection_id']), before)
        self.assertEqual(self.save('', prefs['connection_id']).status_code, 200)
        self.assertEqual(self.options()['import_preferences']['category'], '')

    def test_stale_connection_is_rejected_before_service_request(self):
        original = self.options()['import_preferences']['connection_id']
        self.manager.reconfigure(replace(self.config, qbit_url='http://other.example'))
        self.factory.reset_mock()
        response = self.save('Movies', original)
        self.assertEqual(response.status_code, 409)
        self.factory.assert_not_called()
        self.assertEqual(self.store.import_preferences(original)['category'], '')

    def test_connection_change_during_options_or_save_rejects_stale_response(self):
        original = self.options()['import_preferences']['connection_id']
        def changed():
            self.manager.reconfigure(replace(self.manager.config, qbit_password='rotated-secret'))
            return deepcopy(self.catalog)
        self.backend.import_options.side_effect = changed
        self.assertEqual(self.save('Movies', original).status_code, 409)
        self.assertEqual(self.store.import_preferences(original)['category'], '')
        self.assertEqual(self.client.get('/api/torrent-import/options').status_code, 409)

    def test_preference_does_not_start_or_mutate_scan_plan_history_or_snapshot(self):
        prefs = self.options()['import_preferences']
        self.store.set_snapshot({'movies': [{'id': 42}], 'complete': True})
        self.manager._plan = {'private': 'reviewed-plan'}
        self.scans.state.update(running=True, kind='scan', phase='hash', current=3, total=9)
        before = deepcopy(self.scans.state)
        response = self.save('Movies', prefs['connection_id'])
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(self.scans.state, before)
        self.assertIsNone(self.scans.thread)
        self.assertEqual(self.manager._plan, {'private': 'reviewed-plan'})
        self.assertEqual(self.store.snapshot(), {'movies': [{'id': 42}], 'complete': True})
        self.assertEqual(self.store.list_history()['total'], 0)
        for method in ('add_torrent_stopped', 'recheck', 'start_import', 'stop_import'):
            getattr(self.backend, method).assert_not_called()

    def test_invalid_payloads_and_csrf_are_rejected_without_service_access(self):
        connection_id = self.options()['import_preferences']['connection_id']
        bodies = [None, [], {}, {'category': 'Movies'},
                  {'category': True, 'connection_id': connection_id},
                  {'category': 'bad\nname', 'connection_id': connection_id},
                  {'category': 'x' * 256, 'connection_id': connection_id},
                  {'category': 'Movies', 'connection_id': 'not-an-identity'},
                  {'category': 'Movies', 'connection_id': connection_id, 'save_path': '/private/path'},
                  {'category': 'Movies', 'connection_id': connection_id, 'tags': ['private']}]
        self.factory.reset_mock()
        for body in bodies:
            with self.subTest(body=body):
                response = self.client.put('/api/torrent-import/preferences', json=body,
                                           content_type='application/json', headers=self.headers)
                self.assertEqual(response.status_code, 400)
        body = dict(category='Movies', connection_id=connection_id)
        self.assertEqual(self.client.put('/api/torrent-import/preferences', json=body).status_code, 403)
        self.assertEqual(self.client.put('/api/torrent-import/preferences', json=body,
                         headers=dict(self.headers, Origin='http://foreign.example')).status_code, 403)
        self.factory.assert_not_called()

    def test_store_failure_does_not_reflect_exception_secrets(self):
        connection_id = self.options()['import_preferences']['connection_id']
        with patch.object(self.store, 'set_import_preferences', side_effect=OSError('private-password /private/path')):
            response = self.save('Movies', connection_id)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn(b'private-password', response.data)
        self.assertNotIn(b'/private/path', response.data)
        self.assertEqual(self.store.import_preferences(connection_id)['category'], '')

    def test_store_rejects_invalid_scope_and_returns_only_category(self):
        for scope in ('', 'bad', 'A' * 64, ['a' * 64]):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                self.store.set_import_preferences(scope, 'Movies')
        scope = 'a' * 64
        with self.store.lock, self.store.db:
            self.store._put('torrent_import_preferences:' + scope,
                            dict(category=['malformed'], save_path='/private/path', tags=['private']))
        self.assertEqual(self.store.import_preferences(scope), dict(category='', connection_id=scope))


if __name__ == '__main__':
    unittest.main()
