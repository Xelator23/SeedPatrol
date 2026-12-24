"""Transport contract for category reads and a single reviewed SeedVault move."""

from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from requests import Response

from linkcheck.clients import ClientError, QbitClient, create_torrent_client
from linkcheck.qui_torrents import QuiTorrentClient


HASH = 'abc012de' * 5
CATEGORY = 'Serien & Filme/Anime'
CATEGORIES = {CATEGORY: {'savePath': '/unused'}, 'Archiv': {'savePath': ''}}


def reply(value=None, status=200):
    response = Response()
    response.status_code = status
    response.headers['Content-Type'] = 'application/json'
    response.raw = BytesIO(json.dumps(value).encode())
    return response


def connection(backend, *responses):
    config = SimpleNamespace(torrent_backend=backend, request_timeout=5,
                             qbit_url='https://qbit.example/base', qbit_username='test', qbit_password='example',
                             qui_url='https://qui.example/base', qui_api_key='example-key', qui_instance_id=8)
    session = Mock(headers={})
    session.request.side_effect = responses
    return create_torrent_client(config, session=session), session


class SeedVaultClientTests(unittest.TestCase):
    def test_category_target_reads_only_current_instance_and_filters_preferences(self):
        categories = {CATEGORY: {'name': CATEGORY, 'savePath': 'anime'}}
        settings = {'torrent_changed_tmm_enabled': True, 'save_path': '/downloads', 'use_subcategories': True}
        raw = dict(settings, category_changed_tmm_enabled=False, proxy_password='secret')
        for backend, prefs, base, paths in [
            ('qbit', raw, 'https://qbit.example/base/api/v2/', ('torrents/categories', 'app/preferences')),
            ('qui', [dict(key=k, value=v) for k, v in raw.items()],
             'https://qui.example/base/api/instances/8/', ('categories', 'preferences')),
        ]:
            with self.subTest(backend=backend), patch('linkcheck.seedvault_paths.resolve_category_path',
                                                     return_value='/downloads/anime') as resolve:
                client, session = connection(backend, reply(categories), reply(prefs))
                self.assertEqual(client.category_target(CATEGORY), '/downloads/anime')
                resolve.assert_called_once_with(categories, settings, CATEGORY)
                self.assertEqual([call.args for call in session.request.call_args_list],
                                 [('GET', base + path) for path in paths])
                self.assertTrue(all(call.kwargs['allow_redirects'] is False for call in session.request.call_args_list))

    def test_qui_category_target_reloads_preferences_and_allows_omitted_subcategory_setting(self):
        base = Path.cwd() / 'downloads'
        prefs = [dict(key='torrent_changed_tmm_enabled', value=True), dict(key='save_path', value=str(base))]
        categories = {CATEGORY: {'savePath': 'anime'}}
        client, session = connection('qui', reply(categories), reply(prefs), reply(categories), reply(status=403))
        self.assertEqual(client.category_target(CATEGORY), str(base / 'anime'))
        with self.assertRaises(ClientError):
            client.category_target(CATEGORY)
        self.assertEqual(session.request.call_count, 4)
        self.assertTrue(all(call.args[0] == 'GET' for call in session.request.call_args_list))

    def test_category_target_rejects_missing_invalid_or_duplicate_preferences_without_disclosure(self):
        enabled = dict(key='torrent_changed_tmm_enabled', value=True)
        for backend, prefs in [
            ('qbit', {'category_changed_tmm_enabled': True, 'proxy_password': 'secret'}),
            ('qbit', {'torrent_changed_tmm_enabled': 1}),
            ('qui', {'torrent_changed_tmm_enabled': True}),
            ('qui', [dict(key='category_changed_tmm_enabled', value=True)]),
            ('qui', [enabled, enabled]),
            ('qui', [enabled, dict(key='save_path', value='secret'), dict(key='save_path', value='/other')]),
            ('qui', [enabled, dict(key='use_subcategories', value='secret')]),
            ('qui', [enabled, dict(key='save_path')]),
            ('qui', [enabled, dict(key=None, value='secret')]),
        ]:
            client, session = connection(backend, reply(CATEGORIES), reply(prefs))
            with self.subTest(backend=backend), self.assertRaises(ClientError) as error:
                client.category_target(CATEGORY)
            self.assertNotIn('secret', str(error.exception))
            self.assertTrue(all(call.args[0] == 'GET' for call in session.request.call_args_list))

    def test_direct_existing_v2_does_not_enable_v2_imports(self):
        digest = 'bc' * 32
        client, session = connection('qbit', reply([dict(hash=digest)]), reply())
        self.assertEqual(client.torrent_by_hash(digest), dict(hash=digest))
        client.set_category(digest, CATEGORY)
        self.assertEqual(session.request.call_args.kwargs['data']['hashes'], digest)
        with self.assertRaises(ClientError):
            client._import_hash(digest)

    def test_direct_reads_names_then_changes_one_torrent_by_form(self):
        client, session = connection('qbit', reply(status=204), reply(CATEGORIES), reply())
        self.assertIsInstance(client, QbitClient)
        client.login()
        self.assertEqual(client.categories(), ['Archiv', CATEGORY])
        client.set_category(HASH, CATEGORY)
        calls = session.request.call_args_list
        self.assertEqual([call.args for call in calls], [
            ('POST', 'https://qbit.example/base/api/v2/auth/login'),
            ('GET', 'https://qbit.example/base/api/v2/torrents/categories'),
            ('POST', 'https://qbit.example/base/api/v2/torrents/setCategory')])
        self.assertEqual(calls[-1].kwargs['data'], {'hashes': HASH, 'category': CATEGORY})
        self.assertNotIn('json', calls[-1].kwargs)
        self.assertNotIn('X-API-Key', session.headers)
        self.assertTrue(all(call.kwargs['allow_redirects'] is False for call in calls))

    def test_qui_reads_and_changes_only_the_selected_instance(self):
        client, session = connection('qui', reply([{'id': 1}, {'id': 8, 'isActive': True}]),
                                     reply(CATEGORIES), reply({'message': 'Bulk action completed successfully'}))
        self.assertIsInstance(client, QuiTorrentClient)
        client.login()
        self.assertEqual(client.categories(), ['Archiv', CATEGORY])
        client.set_category(HASH, CATEGORY)
        calls = session.request.call_args_list
        self.assertEqual([call.args for call in calls], [
            ('GET', 'https://qui.example/base/api/instances'),
            ('GET', 'https://qui.example/base/api/instances/8/categories'),
            ('POST', 'https://qui.example/base/api/instances/8/torrents/bulk-action')])
        self.assertEqual(calls[-1].kwargs['json'], {'action': 'setCategory', 'hashes': [HASH], 'category': CATEGORY})
        self.assertNotIn('data', calls[-1].kwargs)
        self.assertEqual(session.headers['X-API-Key'], 'example-key')
        self.assertTrue(all(call.kwargs['allow_redirects'] is False for call in calls))

    def test_invalid_or_multiple_hashes_are_rejected_before_transport(self):
        for backend in ('qbit', 'qui'):
            client, session = connection(backend)
            for value in (None, '', 'all', 'z' * 40, HASH[:-1], HASH + '|' + HASH, [HASH]):
                with self.subTest(backend=backend, value=value), self.assertRaises(ClientError):
                    client.set_category(value, CATEGORY)
            session.request.assert_not_called()

    def test_malformed_categories_never_trigger_fallback_or_writes(self):
        for backend in ('qbit', 'qui'):
            client, session = connection(backend, reply(['Archiv']))
            with self.subTest(backend=backend), self.assertRaises(ClientError):
                client.categories()
            self.assertEqual(session.request.call_count, 1)
            self.assertEqual(session.request.call_args.args[0], 'GET')

    def test_unconfirmed_category_change_is_not_replayed(self):
        for backend, response in [('qbit', reply(status=403)), ('qui', reply({'message': 'pending'}))]:
            client, session = connection(backend, response)
            with self.subTest(backend=backend), self.assertRaises(ClientError):
                client.set_category(HASH, CATEGORY)
            self.assertEqual(session.request.call_count, 1)
            self.assertEqual(session.request.call_args.args[0], 'POST')
