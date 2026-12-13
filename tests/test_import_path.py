from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.import_path import category_suggestion, tracker_folder, tracker_suggestion
from linkcheck.store import Store
from tests.test_torrent_import_plan import bencode, metainfo


class ImportPathRulesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.cwd() / 'test-torrent-root'
        self.config = SimpleNamespace(torrent_root=str(self.root), torrent_backend='qui', qui_instance_id=3)
        self.layout = dict(instance_id=3, enabled=True, base_dirs=[str(self.root / 'cross-seed')],
                           dir_preset='by-tracker', customizations=[
                               dict(id=1, name='Tracker', hosts=['rocket.example', 'v6.rocket.example']),
                               dict(id=2, name='Other', hosts=['other.example'])])

    def suggest(self, **kwargs):
        return tracker_suggestion(self.config, 'cross-seed-link', 'a' * 64, self.layout, **kwargs)

    def test_exact_qui_sanitizer_preserves_leading_spaces_and_handles_device_names(self):
        for value, expected in [('Tra:cker / test?. ', 'Tracker  test'), ('  Keep left ', '  Keep left'),
                                ('<:>\x00', '_'), ('CON.txt', '_CON.txt'), ('con .nfo', '_con .nfo'),
                                ('COM¹', '_COM¹'), ('LPT².log', '_LPT².log'), ('CONOUT$', '_CONOUT$'),
                                ('COM0', 'COM0'), ('COM10', 'COM10'), ('..', '_')]:
            with self.subTest(value=value):
                self.assertEqual(tracker_folder(value), expected)

    def test_alias_domains_map_to_one_fresh_customization(self):
        response = self.suggest(hosts=['rocket.example', 'v6.rocket.example'])
        self.assertEqual(response['source'], 'qui_tracker')
        self.assertEqual(response['save_path'], str(self.root / 'cross-seed' / 'Tracker'))
        self.assertEqual(response['tracker_name'], 'Tracker')
        self.assertNotIn('rocket.example', json.dumps(response))

    def test_unknown_mixed_and_no_domains_do_not_guess_a_tracker(self):
        for hosts in ([], ['unknown.example'], ['rocket.example', 'other.example'], ['rocket.example', 'unknown.example']):
            with self.subTest(hosts=hosts):
                response = self.suggest(hosts=hosts)
                self.assertEqual((response['source'], response['save_path']), ('none', ''))

    def test_candidate_requires_exact_single_group_id_and_host_set(self):
        good = dict(id='qui:1', name='Never use this UI name', hosts=['rocket.example', 'v6.rocket.example'])
        self.assertEqual(self.suggest(groups=[good])['tracker_name'], 'Tracker')
        for groups in ([], [good, dict(id='qui:2', hosts=['other.example'])],
                       [dict(good, id='qui:99')], [dict(good, hosts=['rocket.example'])]):
            with self.subTest(groups=groups):
                self.assertEqual(self.suggest(groups=groups)['source'], 'none')

    def test_disabled_different_instance_missing_or_multiple_roots_never_guess(self):
        for changes in (dict(enabled=False), dict(instance_id=4), dict(dir_preset='flat'),
                        dict(base_dirs=[]), dict(base_dirs=[str(self.root / 'one'), str(self.root / 'two')]),
                        dict(base_dirs=['relative']), dict(base_dirs=[str(self.root.parent)]),
                        dict(base_dirs=[str(self.root / '..' / 'outside')])):
            with self.subTest(changes=changes):
                layout = dict(self.layout, **changes)
                result = tracker_suggestion(self.config, 'cross-seed-link', 'a' * 64, layout, hosts=['rocket.example'])
                self.assertEqual((result['source'], result['save_path']), ('none', ''))

    def test_sanitized_tracker_collision_is_not_automatically_selected(self):
        self.layout['customizations'][1]['name'] = 'Tra:cker'
        self.assertEqual(self.suggest(hosts=['rocket.example'])['source'], 'none')

    def test_category_path_has_priority_and_invalid_nonempty_path_does_not_fallback(self):
        options = dict(categories=[dict(name='chosen', save_path=str(self.root / 'category'))])
        response = category_suggestion(self.config, 'chosen', 'a' * 64, options)
        self.assertEqual(response['source'], 'category')
        self.assertEqual(response['save_path'], str(self.root / 'category'))
        for path in ('relative', str(self.root.parent), str(self.root / '..' / 'outside'), None):
            options['categories'][0]['save_path'] = path
            self.assertEqual(category_suggestion(self.config, 'chosen', 'a' * 64, options)['source'], 'none')
        options['categories'][0]['save_path'] = ''
        self.assertIsNone(category_suggestion(self.config, 'chosen', 'a' * 64, options))
        self.assertEqual(category_suggestion(self.config, '', 'a' * 64, options)['source'], 'none')
        self.assertEqual(category_suggestion(self.config, 'deleted', 'a' * 64, options)['source'], 'none')


class ImportPathApplicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
            '', '', '', str(root), str(root / 'movies'), str(root / 'torrents'), str(root / 'config'),
            repair_enabled=True, torrent_backend='qui', qui_url='http://qui.example', qui_api_key='qui-secret', qui_instance_id=3)
        for directory in (self.config.movie_root, self.config.torrent_root, self.config.config_dir):
            Path(directory).mkdir()
        self.store = Store(root / 'state.sqlite3')
        self.app = create_app(self.config, self.store, scanner=lambda *args: {})
        self.client = self.app.test_client()
        self.manager = self.app.extensions['linkcheck_imports']
        self.search = self.app.extensions['linkcheck_qui_search']
        self.worker = self.app.extensions['linkcheck_manager']
        self.connection_id = self.manager._preference_connection(self.config)
        self.headers = {'X-LinkCheck-Request': '1'}
        self.factory_patch = patch('linkcheck.torrent_import_manager.QbitClient')
        self.factory = self.factory_patch.start()
        self.backend = self.factory.return_value
        self.catalog = dict(categories=[dict(name='cross-seed-link', save_path='')], tags=[])
        self.backend.import_options.side_effect = lambda: deepcopy(self.catalog)
        self.layout = dict(instance_id=3, enabled=True, base_dirs=[str(root / 'torrents' / 'cross-seed')],
            dir_preset='by-tracker', customizations=[dict(id=1, name='Tracker', hosts=['rocket.example']),
                                                    dict(id=2, name='Other', hosts=['other.example'])])
        self.backend.import_link_layout.side_effect = lambda: deepcopy(self.layout)

    def tearDown(self):
        self.factory_patch.stop()
        self.store.close()
        self.tmp.cleanup()

    def upload(self, hosts=None, category='cross-seed-link', connection_id=None, extra=None):
        metadata = metainfo([('Film.mkv', b'abc')])
        domains = ['rocket.example'] if hosts is None else hosts
        metadata.pop(b'announce', None)
        metadata[b'announce-list'] = [[f'https://{host}/secret-passkey/announce'.encode()] for host in domains]
        data = dict(category=category, connection_id=connection_id or self.connection_id,
                    torrent=(io.BytesIO(bencode(metadata)), 'private.torrent'))
        data.update(extra or {})
        return self.client.post('/api/torrent-import/path', data=data, headers=self.headers)

    def test_manual_metadata_only_resolves_tracker_without_media_download_or_mutation(self):
        state = deepcopy(self.worker.state)
        with patch('linkcheck.torrent_import_manager.prepare_import') as prepare, \
                patch('linkcheck.torrent_import_plan.RadarrClient') as radarr:
            response = self.upload()
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json, dict(save_path=str(Path(self.config.torrent_root) / 'cross-seed' / 'Tracker'),
                source='qui_tracker', category='cross-seed-link', connection_id=self.connection_id,
                tracker_name='Tracker', message=response.json['message']))
            prepare.assert_not_called()
            radarr.assert_not_called()
        self.backend.import_preflight.assert_not_called()
        for method in ('add_torrent_stopped', 'recheck', 'start_import', 'stop_import'):
            getattr(self.backend, method).assert_not_called()
        self.assertEqual(self.worker.state, state)
        self.assertIsNone(self.worker.thread)
        self.assertFalse((Path(self.config.torrent_root) / 'cross-seed').exists())
        self.assertEqual(self.store.import_preferences(self.connection_id)['category'], '')
        self.assertNotIn(b'secret-passkey', response.data)
        self.assertNotIn(b'rocket.example', response.data)

    def test_two_bound_search_candidates_use_different_tracker_paths_for_same_category(self):
        @contextmanager
        def context(job_id, candidate_id):
            self.assertEqual(job_id, 'job')
            identity, host = (1, 'rocket.example') if candidate_id == 'one' else (2, 'other.example')
            yield [dict(id=f'qui:{identity}', name='irrelevant', hosts=[host])]
        with patch.object(self.search, 'candidate_path_context', side_effect=context), \
                patch.object(self.search, 'candidate_torrent') as download:
            for candidate, folder in [('one', 'Tracker'), ('two', 'Other')]:
                response = self.client.post('/api/torrent-import/path', json=dict(category='cross-seed-link',
                    connection_id=self.connection_id, job_id='job', candidate_id=candidate), headers=self.headers)
                self.assertEqual(response.status_code, 200, response.json)
                self.assertEqual(response.json['save_path'], str(Path(self.config.torrent_root) / 'cross-seed' / folder))
            download.assert_not_called()

    def test_explicit_category_path_wins_without_reading_qui_layout(self):
        self.catalog['categories'][0]['save_path'] = str(Path(self.config.torrent_root) / 'explicit')
        response = self.upload()
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['source'], 'category')
        self.backend.import_link_layout.assert_not_called()

    def test_unknown_tracker_or_unconfirmed_layout_returns_empty_suggestion(self):
        self.assertEqual(self.upload(['unknown.example']).json['source'], 'none')
        self.backend.import_link_layout.side_effect = ClientError('unconfirmed layout')
        response = self.upload()
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual((response.json['save_path'], response.json['source']), ('', 'none'))

    def test_stale_connection_and_extra_browser_tracker_fields_reject_before_service_reads(self):
        for response in (self.upload(connection_id='a' * 64), self.upload(extra={'tracker_name': 'ChosenByBrowser'})):
            self.assertIn(response.status_code, (400, 409))
        self.factory.assert_not_called()

    def test_stale_search_context_is_not_replaced_by_a_generic_path(self):
        with patch.object(self.search, 'candidate_path_context', side_effect=ClientError('Freigabe abgelaufen')):
            response = self.client.post('/api/torrent-import/path', json=dict(category='cross-seed-link',
                connection_id=self.connection_id, job_id='old-job', candidate_id='old-result'), headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.factory.assert_not_called()

    def test_config_change_during_layout_fetch_rejects_stale_suggestion(self):
        def changed():
            self.manager.reconfigure(replace(self.config, qui_instance_id=4))
            return deepcopy(self.layout)
        self.backend.import_link_layout.side_effect = changed
        response = self.upload()
        self.assertEqual(response.status_code, 409)

    def test_upload_limits_and_csrf_remain_enforced(self):
        response = self.client.post('/api/torrent-import/path', data=dict(category='cross-seed-link',
            connection_id=self.connection_id, torrent=(io.BytesIO(b'x' * (16 * 1024 * 1024 + 1)), 'big.torrent')),
            headers=self.headers)
        self.assertEqual(response.status_code, 413)
        response.request.environ['wsgi.input'].close()
        response.close()
        response = self.client.post('/api/torrent-import/path', json=dict(category='cross-seed-link',
            connection_id=self.connection_id, job_id='job', candidate_id='one'))
        self.assertEqual(response.status_code, 403)
        self.factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
