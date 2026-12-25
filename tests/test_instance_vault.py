"""SeedVault shares source categories but keeps each Arr target independent."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask

from linkcheck import instances
from linkcheck.app import ScanManager
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.seedvault_manager import register_seedvault
from linkcheck.store import Store
from linkcheck.torrent_import_manager import TorrentImportManager


class InstanceVaultTests(unittest.TestCase):
    def setUp(self):
        store = Store(':memory:')
        self.addCleanup(store.close)
        self.config = Config(qbit_url='http://client.example', qbit_username='', qbit_password='',
                             radarr_url='http://movies.example', radarr_public_url='', radarr_api_key='movie-key',
                             sonarr_url='http://series.example', sonarr_api_key='series-key',
                             data_root='/data', movie_root='/data/movies', series_root='/data/shows',
                             torrent_root='/data/torrents', config_dir='/config', repair_enabled=True)
        self.registry = instances.initial(self.config)
        self.defaults = self.registry['active_instances'].copy()
        for library, identity in [('radarr', '4k'), ('radarr', 'anime'), ('sonarr', 'anime')]:
            rows = self.registry['instances'][library]
            rows.append(dict(rows[0], id=identity, name=identity, **{library + '_api_key': 'test-' + identity}))
        store.set_settings({}, instance_registry=self.registry)
        app = Flask(__name__)
        imports = SimpleNamespace(_check_enabled=Mock(), _preference_connection=TorrentImportManager._preference_connection)
        self.vault = register_seedvault(app, ScanManager(self.config, store, None), imports)
        self.client = app.test_client()
        self.initial = dict(enabled=True, categories=['Archive'], radarr_category='Movies',
                            sonarr_category='Series', presets=[self.preset('radarr', 'Movies'),
                                                              self.preset('sonarr', 'Series')])
        with store.lock, store.db:
            store._put(self.vault.settings_key, self.initial)

    @staticmethod
    def preset(library, name):
        return dict(library=library, name=name, profile_id=1, root='/data/' + name,
                    series_type='standard')

    def switch(self, **changes):
        targets = {**self.vault.targets, **changes}
        with patch('linkcheck.seedvault_manager._options', return_value={}):
            options = self.client.get('/api/seedvault/options', query_string=targets).get_json()
        data = dict(self.vault.settings(), targets=targets, presets=options['presets'])
        response = self.client.post('/api/seedvault/settings', json=data)
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def test_targets_follow_each_service_separately_and_preserve_legacy_settings(self):
        data = self.switch(radarr='4k')
        self.assertEqual(data, dict(self.initial, targets=dict(self.defaults, radarr='4k'),
                                    presets=[self.initial['presets'][1]]))
        data['presets'].append(self.preset('radarr', 'Movies-4K'))
        self.vault.configure(data)
        data = self.switch(sonarr='anime')
        self.assertEqual(data['radarr_category'], 'Movies')
        self.assertEqual(data['sonarr_category'], 'Series')
        self.assertEqual(data['presets'], [self.preset('radarr', 'Movies-4K')])
        data['presets'].append(self.preset('sonarr', 'Anime'))
        data['categories'].append('Rare')
        self.vault.configure(data)
        mixed = self.switch(radarr='default')
        self.assertEqual(mixed['radarr_category'], 'Movies')
        self.assertEqual(mixed['sonarr_category'], 'Series')
        self.assertCountEqual(mixed['presets'], [self.preset('radarr', 'Movies'), self.preset('sonarr', 'Anime')])
        restored = self.switch(sonarr='default')
        self.assertEqual(restored, dict(self.initial, targets=self.defaults, categories=['Archive', 'Rare']))
        self.assertEqual(self.switch(radarr='4k', sonarr='anime'), data)

    def test_defaults_independent_of_sidebar_and_fallback_when_deleted(self):
        self.switch(radarr='4k')
        self.registry['active_instances']['radarr'] = 'anime'
        self.vault.scans.config = instances.resolve(self.config, self.vault.registry, self.registry['active_instances'])
        self.vault.store.set_settings({}, instance_registry=self.registry)
        self.vault.reset()
        self.assertEqual(self.vault.config.radarr_api_key, 'test-4k')
        self.assertEqual(self.vault.scans.config.radarr_api_key, 'test-anime')
        del self.registry['instances']['radarr'][1]
        self.vault.store.set_settings({}, instance_registry=self.registry)
        self.vault.reset()
        self.assertEqual(self.vault.settings()['targets'], self.defaults)
        self.assertEqual(self.vault.config.radarr_api_key, 'movie-key')
        self.assertEqual(self.client.get('/api/seedvault/options?radarr=4k').status_code, 400)
        self.assertEqual(self.client.post('/api/seedvault/settings',
                                         json=dict(self.initial, targets={'radarr': 'anime'})).status_code, 400)

    def test_identical_endpoints_do_not_share_snapshots_metadata_or_plans(self):
        for key in ('snapshot', 'metadata'):
            self.vault._save(key, {'record': 'default'})
        self.vault.plan = {'old': True}
        self.switch(sonarr='anime')
        self.assertIsNone(self.vault.plan)
        self.assertEqual(self.vault.pending, {})
        self.assertIsNone(self.vault._get('snapshot'))
        self.assertIsNone(self.vault._get('metadata'))
        self.vault._save('snapshot', {'record': 'anime'})
        self.switch(radarr='anime', sonarr='default')
        self.assertIsNone(self.vault._get('snapshot'))
        self.switch(radarr='default')
        for key in ('snapshot', 'metadata'):
            self.assertEqual(self.vault._get(key), {'record': 'default'})

    def test_local_poster_cache_separates_instances_but_keeps_default_keys(self):
        source = ('radarr', 12, '', 'artwork')
        revisions = []
        with patch('linkcheck.seedvault_manager.load_poster', return_value=(b'poster', 'image/jpeg')) as load:
            for identity in ('default', '4k', 'anime', 'default'):
                self.switch(radarr=identity)
                self.vault.covers = SimpleNamespace(posters={'token': source}, config=self.vault.scans.config,
                                                    retire=lambda: None)
                self.assertEqual(self.client.get('/api/seedvault/posters/token').status_code, 200)
                revisions.append(load.call_args.kwargs['revision'])
        self.assertEqual(revisions[0], revisions[-1])
        self.assertEqual(revisions[0], 'artwork')
        self.assertEqual(len(set(revisions)), 3)

    def job(self, action, data):
        response = self.client.post('/api/seedvault/' + action, json=data)
        self.assertEqual(response.status_code, 202, response.get_json())
        self.vault.scans.thread.join(3)
        self.assertFalse(self.vault.scans.thread.is_alive())
        return self.vault.status()

    def alternate(self, *, changed=False):
        original = dict(id='sample', hash='digest', source='/data/torrents/sample.mkv', source_signature='sig',
                        size=123, library='radarr', title='Movie', category='Archive', episodes=[], season=None,
                        status='other', arr_id=42, ready=False, key='radarr:42')
        self.vault._save('snapshot', dict(items=[original], discs=[], categories=['Archive'], scanned_at='yesterday'))
        alternate = dict(original, status='unlisted', arr_id=None, key='radarr:new', ready=True,
                         source_signature='changed' if changed else 'sig')
        self.scan = self.enterContext(patch('linkcheck.seedvault_manager.inventory.scan',
                                            return_value=dict(items=[alternate], warnings=[])))
        self.enterContext(patch('linkcheck.seedvault_manager.create_torrent_client'))
        self.preview = self.enterContext(patch('linkcheck.seedvault_manager.transfer.preview',
                                              return_value=({}, ([], {'title': original}))))
        return self.job('preview', dict(targets=dict(self.defaults, radarr='4k'), items=[dict(id='sample')]))

    def test_alternate_rechecks_source_before_preview(self):
        status = self.alternate(changed=True)
        self.assertIn('geändert', status['error'])
        self.preview.assert_not_called()
        self.assertIsNone(status['plan'])

    def test_existing_pending_transfer_stays_with_its_original_instance(self):
        proof = dict(title=dict(title='Movie', library='radarr'), destination='Movies', message='Retry')
        self.vault._save('pending', {'receipt': proof})
        self.vault.reset()
        self.switch(radarr='4k')
        entry, = self.vault.status()['pending']
        self.assertEqual(entry['targets'], self.defaults)
        self.enterContext(patch('linkcheck.seedvault_manager.create_torrent_client'))
        self.enterContext(patch('linkcheck.seedvault_manager.inventory.scan', return_value=dict(items=[], warnings=[])))
        with patch('linkcheck.seedvault_manager.transfer.finish') as finish:
            status = self.job('retry', dict(retry_id=entry['retry_id']))
            self.assertEqual(finish.call_args.args[0].config.radarr_api_key, 'movie-key')
        self.assertEqual(status['pending'], [])
        self.switch(radarr='default')
        self.assertEqual(self.vault.status()['pending'], [])

    def test_alternate_transfer_target_is_pinned_through_apply_and_retry(self):
        plan = self.alternate()['plan']
        self.assertEqual(plan['targets'], dict(self.defaults, radarr='4k'))
        self.assertEqual(self.scan.call_args.args[0].radarr_api_key, 'test-4k')
        self.assertEqual(self.scan.call_args.kwargs, {'torrent_hashes': {'digest'}})
        context, _, _, rows, *_ = self.preview.call_args.args
        self.assertEqual(context.config.radarr_api_key, 'test-4k')
        self.assertIsNone(rows[0][0]['arr_id'])
        self.assertEqual(self.vault._get('snapshot')['items'][0]['arr_id'], 42)
        proof = dict(title=dict(title='Movie', library='radarr'), destination='Movies', auto_tmm=False)
        with patch('linkcheck.seedvault_manager.transfer.apply', return_value=proof) as apply, \
                patch('linkcheck.seedvault_manager.transfer.finish', side_effect=ClientError('Retry')) as finish:
            result = self.job('apply', dict(token=plan['token']))
            self.assertEqual(apply.call_args.args[0].config.radarr_api_key, 'test-4k')
            self.assertEqual(finish.call_args.args[0].config.radarr_api_key, 'test-4k')
            self.assertEqual(self.scan.call_args.args[0].radarr_api_key, 'movie-key')
            self.assertNotIn('torrent_hashes', self.scan.call_args.kwargs)
            pending, = result['pending']
            self.assertEqual(pending['targets'], plan['targets'])
            self.switch(radarr='anime')
            retry = dict(retry_id=pending['retry_id'])
            self.job('retry', retry)
            self.assertEqual(finish.call_count, 2)
            self.assertEqual(finish.call_args.args[0].config.radarr_api_key, 'test-4k')
            self.assertEqual(self.scan.call_args.args[0].radarr_api_key, 'test-anime')
            self.registry['instances']['radarr'][1]['radarr_api_key'] = 'changed'
            self.vault.store.set_settings({}, instance_registry=self.registry)
            self.vault.reset()
            self.assertEqual(self.client.post('/api/seedvault/retry', json=retry).status_code, 400)
            del self.registry['instances']['radarr'][1]
            self.vault.store.set_settings({}, instance_registry=self.registry)
            self.vault.reset()
            self.assertEqual(self.client.post('/api/seedvault/retry', json=retry).status_code, 400)
            self.assertEqual(finish.call_count, 2)
