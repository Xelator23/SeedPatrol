import base64
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.scanner import scan
from linkcheck.store import Store
from linkcheck.tracker_groups import project_snapshot
from linkcheck.tracker_sources import sync_qui_trackers


GROUPS = [{'id': 12, 'name': 'Rocket Example', 'hosts': ['rocket.example', 'v6.rocket.example']}]
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0coAAAAASUVORK5CYII=')
ICONS = {'rocket.example': 'data:image/png;base64,' + base64.b64encode(PNG).decode()}


class QuiTrackerSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for folder in ('movies', 'torrents'):
            (self.root / folder).mkdir()
        self.config = Config('http://radarr.example:7878', 'http://radarr.example:7878', 'radarr-secret',
                             'http://qbit.example:8080', 'user', 'qbit-secret', str(self.root),
                             str(self.root / 'movies'), str(self.root / 'torrents'), str(self.root),
                             qui_url='http://qui.example:7476', qui_api_key='qui-secret', qui_instance_id=3,
                             torrent_backend='qui', repair_enabled=True)
        self.store = Store(self.root / 'state.sqlite3')
        self.store.configure_torrent_backend(self.config)
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {})
        self.client = self.app.test_client()
        self.headers = {'X-LinkCheck-Request': '1'}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def catalog(self, groups=GROUPS, icons=ICONS):
        self.store.set_qui_tracker_catalog(groups, icons)

    def test_qbit_groups_and_preferences_survive_backend_switch_and_restart(self):
        direct = replace(self.config, torrent_backend='qbit')
        self.store.configure_torrent_backend(direct)
        self.store.register_trackers(['one.example', 'two.example'])
        self.store.update_tracker('one.example', name='My local group')
        self.store.merge_trackers('one.example', ['two.example'])
        self.store.set_preferences(['one.example'], 'all')
        original = self.store.list_trackers(), self.store.preferences()
        self.store.configure_torrent_backend(self.config)
        self.catalog()
        self.store.update_tracker('qui:12', ignored=True)
        self.store.configure_torrent_backend(direct)
        self.assertEqual((self.store.list_trackers(), self.store.preferences()), original)
        self.store.configure_torrent_backend(self.config)
        self.assertTrue(self.store.list_trackers()[0]['ignored'])
        other = Store(self.root / 'state.sqlite3')
        try:
            other.configure_torrent_backend(self.config)
            self.assertEqual(other.list_trackers(), self.store.list_trackers())
            self.assertEqual(other.preferences(), self.store.preferences())
        finally:
            other.close()

    def test_instance_and_server_scope_are_isolated(self):
        self.catalog()
        for changed in (replace(self.config, qui_instance_id=4), replace(self.config, qui_url='https://other.example')):
            self.store.configure_torrent_backend(changed)
            self.assertEqual(self.store.list_trackers(), [])
            self.assertIsNone(self.store.preferences()['selected_trackers'])
        self.store.configure_torrent_backend(self.config)
        self.assertEqual(self.store.list_trackers()[0]['id'], 'qui:12')

    def test_selections_follow_domains_through_qui_id_changes_merge_and_split(self):
        self.catalog()
        self.store.set_preferences(['qui:12'], 'all')
        split = [{'id': 25, 'name': 'V4', 'hosts': ['rocket.example']},
                 {'id': 26, 'name': 'V6', 'hosts': ['v6.rocket.example']}]
        self.catalog(split)
        self.assertEqual(set(self.store.preferences()['selected_trackers']), {'qui:25', 'qui:26'})
        self.catalog()
        self.assertEqual(self.store.preferences(), {'selected_trackers': ['qui:12'], 'missing_mode': 'all'})
        self.store.set_preferences([], 'any')
        self.catalog(split)
        self.assertEqual(self.store.preferences()['selected_trackers'], [])

    def test_ignore_survives_refresh_split_and_inactive_tracker_disappearance(self):
        self.catalog()
        self.store.update_tracker('qui:12', ignored=True)
        self.catalog([])
        self.assertEqual(len(self.store.list_trackers()), 2)
        self.assertTrue(all(group['ignored'] for group in self.store.list_trackers()))
        self.catalog()
        self.assertTrue(self.store.list_trackers()[0]['ignored'])
        self.store.update_tracker('qui:12', ignored=False)
        self.assertFalse(self.store.list_trackers()[0]['ignored'])
        self.assertEqual(self.store.preferences()['selected_trackers'], [])

    def test_inactive_configured_domains_are_scanned_and_duplicate_torrents_count_once(self):
        self.catalog()
        self.store.register_trackers(['rocket.example', 'extra.example'])
        self.assertEqual({row['id'] for row in self.store.list_tracker_hosts()},
                         {'rocket.example', 'v6.rocket.example', 'extra.example'})
        snapshot = {'movies': [], 'tracker_torrents': {'rocket.example': ['a', 'b'],
                    'v6.rocket.example': ['a'], 'extra.example': []}, 'tracker_counts': {}, 'warnings': []}
        projected = project_snapshot(snapshot, self.store.list_trackers())
        self.assertEqual(projected['tracker_counts']['qui:12'], 2)

    def test_icons_are_local_cache_only_and_scoped(self):
        self.catalog()
        group = self.client.get('/api/state').json['trackers'][0]
        self.assertEqual(group['managed_by'], 'qui')
        self.assertTrue(group['icon_url'].startswith('/api/tracker-icons/qui%3A12?v='))
        with patch('requests.sessions.Session.request', side_effect=AssertionError('No network for icons')):
            response = self.client.get(group['icon_url'])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, PNG)
        self.assertEqual(response.content_type, 'image/png')
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(self.client.get('/api/tracker-icons/not-found').status_code, 404)
        public = self.client.get('/api/state').get_data(as_text=True)
        self.assertNotIn('base64', public)
        for secret in ('qui-secret', 'qbit-secret', 'radarr-secret'):
            self.assertNotIn(secret, public)
        self.store.configure_torrent_backend(replace(self.config, qui_instance_id=5))
        self.assertEqual(self.client.get(group['icon_url']).status_code, 404)

    def test_optional_icon_failure_preserves_cache_but_group_failure_preserves_catalog(self):
        self.catalog()
        client = Mock()
        client.tracker_customizations.return_value = GROUPS
        client.tracker_icons.side_effect = ClientError('Icons unavailable')
        sync_qui_trackers(client, self.store)
        self.assertEqual(self.store.tracker_icon('qui:12'), PNG)
        client.tracker_customizations.side_effect = ClientError('Groups unavailable')
        with self.assertRaises(ClientError):
            sync_qui_trackers(client, self.store)
        self.assertEqual(self.store.list_trackers()[0]['name'], 'Rocket Example')

    def test_routes_allow_local_selection_and_ignore_but_not_qui_group_edits(self):
        self.catalog()
        for method, route, payload in [('patch', '/api/trackers/qui:12', {'name': 'changed'}),
                                      ('post', '/api/trackers/merge', {'target_id': 'qui:12', 'source_ids': ['other']}),
                                      ('post', '/api/trackers/qui:12/split', {})]:
            self.assertEqual(getattr(self.client, method)(route, json=payload, headers=self.headers).status_code, 409)
        response = self.client.patch('/api/trackers/qui:12', json={'ignored': True}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['trackers'][0]['ignored'])
        self.assertEqual(response.json['preferences']['selected_trackers'], [])
        with self.assertRaises(ValueError):
            self.store.merge_trackers('qui:12', ['other'])
        with self.assertRaises(ValueError):
            self.store.split_tracker('qui:12')

    def test_sync_reserves_worker_and_never_uses_direct_qbit(self):
        client = Mock()
        client.tracker_customizations.return_value = GROUPS
        client.tracker_icons.return_value = ICONS
        manager = self.app.extensions['linkcheck_manager']
        def verify_reservation():
            self.assertTrue(manager.status()['running'])
            return GROUPS
        client.tracker_customizations.side_effect = verify_reservation
        with patch('linkcheck.clients.create_torrent_client', return_value=client) as factory:
            response = self.client.post('/api/trackers/qui-sync', json={}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(factory.call_args.args[0].torrent_backend, 'qui')
        self.assertFalse(manager.status()['running'])
        client.close.assert_called_once()
        with patch('linkcheck.clients.create_torrent_client') as factory:
            manager.state['running'] = True
            self.assertEqual(self.client.post('/api/trackers/qui-sync', json={}, headers=self.headers).status_code, 409)
            factory.assert_not_called()
            manager.state['running'] = False

    def test_save_switch_invalidates_old_proof_and_restores_direct_registry(self):
        self.catalog()
        self.store.set_snapshot({'movies': []})
        response = self.client.put('/api/settings', json={'torrent_backend': 'qbit'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['requires_rescan'])
        self.assertIsNone(self.store.snapshot())
        self.assertEqual(self.store.list_trackers(), [])
        response = self.client.put('/api/settings', json={'torrent_backend': 'qui'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.list_trackers()[0]['id'], 'qui:12')

    def test_manual_import_uses_selected_qui_instance_and_keeps_runtime_preflight(self):
        imports = self.app.extensions['linkcheck_imports']
        remote = Mock()
        remote.import_options.return_value = {'categories': [], 'tags': []}
        with patch('linkcheck.torrent_import_manager.QbitClient', return_value=remote) as client:
            options = imports.options()
            self.assertEqual(options['torrent_backend'], 'qui')
            self.assertEqual(options['qui_instance_id'], 3)
            self.assertEqual(client.call_args.args[0], self.config)
            remote.login.assert_called_once()
            remote.import_preflight.assert_called_once()
            remote.close.assert_called_once()
            remote.import_preflight.side_effect = ClientError('Unsichere Einstellungen')
            with self.assertRaisesRegex(ClientError, 'Unsichere Einstellungen'):
                imports.options()
        self.assertFalse(self.app.extensions['linkcheck_manager'].status()['running'])

    def test_instance_picker_does_not_require_cross_seed_permission_for_read_only_backend(self):
        remote = Mock()
        remote.instances.return_value = [{'id': 3, 'name': 'My instance'}]
        remote.directories.side_effect = ClientError('No DirScan permission')
        with patch('linkcheck.app.QuiClient', return_value=remote):
            response = self.client.post('/api/qui/test', json={}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['instances'], [{'id': 3, 'name': 'My instance'}])
        self.assertEqual(response.json['directories'], [])
        self.assertIn('Dir-Scan-Berechtigung', response.json['message'])
        self.assertFalse(self.app.extensions['linkcheck_manager'].status()['running'])

    def test_draft_connection_test_labels_and_uses_qui_without_saving(self):
        remote, radarr = Mock(), Mock()
        remote.torrents.return_value = []
        radarr.movies.return_value = []
        with patch('linkcheck.clients.create_torrent_client', return_value=remote) as factory, \
                patch('linkcheck.clients.RadarrClient', return_value=radarr):
            response = self.client.post('/api/settings/test', json={'torrent_backend': 'qui'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['qbit']['service'], 'Qui')
        self.assertTrue(response.json['qbit']['ok'])
        self.assertEqual(factory.call_args.args[0].torrent_backend, 'qui')
        self.assertEqual(self.store.settings(), {})

    def test_scan_syncs_group_hosts_even_without_active_torrents(self):
        movie = self.root / 'movies' / 'Film.mkv'
        movie.write_bytes(b'local film')
        radarr, qui = Mock(), Mock()
        radarr.movies.return_value = [{'id': 7, 'title': 'Film', 'hasFile': True,
                                      'movieFile': {'path': str(movie), 'size': movie.stat().st_size}}]
        qui.torrents.return_value = []
        qui.tracker_customizations.return_value = GROUPS
        qui.tracker_icons.return_value = ICONS
        with patch('linkcheck.scanner.RadarrClient', return_value=radarr), patch('linkcheck.scanner.QbitClient', return_value=qui):
            result = scan(self.config, self.store, lambda *args: None, threading.Event())
        self.assertTrue(result['complete'])
        self.assertEqual(set(result['movies'][0]['statuses']), set(GROUPS[0]['hosts']))
        projected = project_snapshot(result, self.store.list_trackers())
        self.assertEqual(projected['movies'][0]['statuses']['qui:12']['status'], 'missing')
        self.assertEqual(projected['tracker_counts']['qui:12'], 0)
        self.assertFalse(projected['requires_rescan'])
