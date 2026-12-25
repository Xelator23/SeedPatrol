import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.config import Config
from linkcheck.store import Store


class InstanceApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ('movies', '4k', 'tv', 'anime', 'torrents'):
            (self.root / folder).mkdir()
        self.base = Config('http://films', 'http://films', 'old-film-secret',
                           'http://torrent', '', '', tmp.name, str(self.root / 'movies'),
                           str(self.root / 'torrents'), tmp.name, sonarr_url='http://tv',
                           sonarr_api_key='old-tv-secret', series_root=str(self.root / 'tv'))
        self.store = Store(self.root / 'state.sqlite3')
        self.addCleanup(self.store.close)
        self.app = create_app(self.base, self.store)
        self.client = self.app.test_client()
        self.headers = {'X-LinkCheck-Request': '1'}
        self.rows = {
            'radarr': [dict(id='default', name='1080p'),
                       dict(name='4K', radarr_url='http://films4k', radarr_public_url='https://films4k.example',
                            radarr_api_key='new-film-secret', movie_root=str(self.root / '4k'))],
            'sonarr': [dict(id='default', name='Serien'),
                       dict(name='Anime', sonarr_url='http://anime', sonarr_public_url='',
                            sonarr_api_key='new-tv-secret', series_root=str(self.root / 'anime'))]}

    def save(self, data=None, code=200):
        result = self.client.put('/api/settings', json=data or {'instances': self.rows}, headers=self.headers)
        self.assertEqual(result.status_code, code, result.json.get('error'))
        if code == 200:
            self.headers['X-SeedPatrol-Revision'] = result.json['instance_revision']
        return result.json

    def switch(self, library, identity, code=200):
        response = self.client.post('/api/instances/switch', json=dict(library=library, id=identity),
                                    headers=self.headers)
        self.assertEqual(response.status_code, code, response.json.get('error'))
        if code == 200:
            self.headers['X-SeedPatrol-Revision'] = response.json['instance_revision']
        return response.json

    def test_select_independent_instances_and_restore_on_restart(self):
        original = dict(movies=[dict(id=13, title='HD')], scanned_at='yesterday')
        self.store.set_snapshot(original)
        self.store.set_snapshot(dict(movies=[], series_count=7), 'sonarr')
        saved = self.save()
        self.assertFalse(saved['requires_rescan'])
        films = saved['instances']['radarr'][1]['id']
        anime = saved['instances']['sonarr'][1]['id']
        data = self.switch('radarr', films)
        self.assertEqual(Path(data['settings']['movie_root']), self.root / '4k')
        self.assertEqual(data['settings']['sonarr_url'], 'http://tv')
        self.assertIsNone(self.store.snapshot())
        self.assertEqual(self.store.sonarr_summary()['series_count'], 7)
        self.store.set_snapshot(dict(movies=[dict(id=13, title='4K')]))
        self.switch('sonarr', anime)
        self.assertIsNone(self.store.sonarr_summary())
        self.assertEqual(self.store.snapshot()['movies'][0]['title'], '4K')
        restarted = create_app(self.base, self.store)
        current = restarted.extensions['linkcheck_config']
        self.assertEqual(current.radarr_api_key, 'new-film-secret')
        self.assertEqual(current.sonarr_api_key, 'new-tv-secret')
        self.assertEqual(current.radarr_public_url, 'https://films4k.example')
        self.client = restarted.test_client()
        self.switch('radarr', 'default')
        self.assertEqual(self.store.snapshot(), original)
        self.assertEqual(restarted.extensions['linkcheck_config'].radarr_api_key, 'old-film-secret')
        for result in (saved, data, self.client.get('/api/state').json, self.client.get('/api/settings').json):
            self.assertNotIn('-secret', str(result))

    def test_cannot_reuse_an_old_tab_or_cross_a_running_job(self):
        saved = self.save()
        identity = saved['instances']['radarr'][1]['id']
        manager = self.app.extensions['linkcheck_manager']
        manager.state['running'] = True
        self.switch('radarr', identity, 409)
        manager.state['running'] = False
        stale = self.headers.copy()
        self.switch('radarr', identity)
        for headers in [stale, {'X-LinkCheck-Request': '1'}]:
            response = self.client.post('/api/scan', json={}, headers=headers)
            self.assertEqual(response.status_code, 409)
            self.assertTrue(response.json['instance_changed'])
        self.assertFalse(manager.state['running'])
        self.switch('sonarr', identity, 400)
        self.switch('radarr', '../wrong', 400)
        self.assertEqual(self.store.active_instance('radarr'), identity)

    def test_poster_id_collisions_and_invalidating_inactive_credentials(self):
        saved = self.save()
        identity = saved['instances']['radarr'][1]['id']
        self.store.set_snapshot({'movies': [{'id': 42}]})
        self.switch('radarr', identity)
        self.store.set_snapshot({'movies': [{'id': 42}]})
        with patch('linkcheck.clients.RadarrClient') as client:
            client.return_value.poster.return_value = (b'image', 'image/png')
            self.assertEqual(self.client.get('/api/posters/42?instance=' + saved['instance_revision']).status_code, 404)
            client.assert_not_called()
            url = '/api/posters/42?instance=' + self.headers['X-SeedPatrol-Revision']
            self.assertEqual(self.client.get(url).status_code, 200)
            self.assertEqual(client.call_args.args[0].radarr_url, 'http://films4k')
        self.switch('radarr', 'default')
        row = self.rows['radarr'][1]
        row.update(id=identity, name='UHD', radarr_api_key='')
        self.save({'instances': {'radarr': self.rows['radarr']}})
        self.switch('radarr', identity)
        self.assertIsNotNone(self.store.snapshot())
        self.assertEqual(self.app.extensions['linkcheck_config'].radarr_api_key, 'new-film-secret')
        self.switch('radarr', 'default')
        row.update(radarr_api_key='edited')
        self.save({'instances': {'radarr': self.rows['radarr']}})
        self.assertIsNotNone(self.store.snapshot())
        self.switch('radarr', identity)
        self.assertIsNone(self.store.snapshot())
        self.assertEqual(self.app.extensions['linkcheck_config'].radarr_api_key, 'edited')

    def test_reject_invalid_inactive_drafts_and_active_removal_atomically(self):
        for change in (dict(name='1080P'), dict(radarr_api_key=''), dict(name=' '), dict(id='injected'),
                       dict(movie_root=str(self.root / 'anime')), dict(name='x' * 49), dict(radarr_url='bad')):
            with self.subTest(change=change):
                rows = [self.rows['radarr'][0], dict(self.rows['radarr'][1], **change)]
                self.save({'instances': dict(self.rows, radarr=rows)}, 400)
                self.assertIsNone(self.store.instance_registry())
        saved = self.save()
        identity = saved['instances']['radarr'][1]['id']
        self.save({'instances': {'radarr': []}}, 400)
        row = dict(self.rows['radarr'][1], id=identity, radarr_url='http://wrong', radarr_api_key='')
        self.save({'instances': {'radarr': [self.rows['radarr'][0], row]}}, 400)
        self.save({'instances': {'radarr': [self.rows['radarr'][0]]}})
        self.switch('radarr', identity, 400)
        self.assertNotIn('new-film-secret', str(self.store.instance_registry()))

    def test_draft_tests_every_server_without_saving_or_echoing_keys(self):
        with patch('linkcheck.clients.RadarrClient') as radarr, patch('linkcheck.sonarr.SonarrClient') as sonarr, \
                patch('linkcheck.clients.create_torrent_client'):
            result = self.client.post('/api/settings/test', json={'instances': self.rows}, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json['sonarr_1']['service'], 'Sonarr · Anime')
        self.assertEqual(result.json['radarr_1']['service'], 'Radarr · 4K')
        self.assertNotIn('-secret', result.get_data(as_text=True))
        self.assertEqual(radarr.call_args.args[0].radarr_api_key, 'new-film-secret')
        self.assertEqual(sonarr.call_args.args[0].sonarr_api_key, 'new-tv-secret')
        self.assertIsNone(self.store.instance_registry())

    def test_pending_vault_target_cannot_be_removed(self):
        identity = self.save()['instances']['radarr'][1]['id']
        vault = self.app.extensions['linkcheck_seedvault']
        vault.pending['retry'] = dict(title=dict(library='radarr'), targets=dict(radarr=identity))
        self.save({'instances': {'radarr': [self.rows['radarr'][0]]}}, 409)
        self.assertEqual(self.store.instance_registry()['instances']['radarr'][1]['id'], identity)

    def test_shared_changes_drop_inactive_proofs_and_keep_qui_indexer_mappings(self):
        identity = self.save()['instances']['radarr'][1]['id']
        search = self.app.extensions['linkcheck_qui_search']
        original_job, mappings = search._key('job'), search._key('mappings')
        self.store.set_snapshot({'movies': []})
        self.switch('radarr', identity)
        self.assertNotEqual(search._key('job'), original_job)
        self.assertEqual(search._key('mappings'), mappings)
        self.store.set_snapshot({'movies': []})
        self.save({'qbit_password': 'replaced'})
        self.assertIsNone(self.store.snapshot())
        self.switch('radarr', 'default')
        self.assertIsNone(self.store.snapshot())
