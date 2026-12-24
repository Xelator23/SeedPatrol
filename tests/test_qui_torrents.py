import base64
from copy import deepcopy
import json
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import requests

from linkcheck.clients import ClientError, QbitClient, create_torrent_client
from linkcheck.qui_torrents import QuiTorrentClient


HASH = '1' * 40
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZlWQAAAAASUVORK5CYII=')


def config(**values):
    return SimpleNamespace(**dict(dict(torrent_backend='qui', qui_url='https://qui.example/base',
        qui_api_key='private-qui-key', qui_instance_id=3, request_timeout=5,
        qbit_url='https://must-not-contact.example', qbit_username='private-user', qbit_password='private-password'), **values))


def torrent(identity=HASH, **values):
    return dict(dict(hash=identity, name='Film.Release', save_path='/data/torrents',
                     state='stoppedUP', progress=1, total_size=42, amount_left=0), **values)


def page(rows, total=None, more=False, **values):
    return dict(dict(torrents=rows, total=len(rows) if total is None else total, hasMore=more,
        cacheMetadata={'source': 'fresh', 'isStale': False, 'age': 0}, partialResults=False,
        isCrossInstance=False), **values)


def import_preflight_responses():
    return [Response({'version': 'v5.0.0', 'webAPIVersion': '2.11.0'}), Response([
        {'key': 'incomplete_files_ext', 'value': False},
        {'key': 'autorun_enabled', 'value': False},
        {'key': 'autorun_on_torrent_added_enabled', 'value': False}])]


def link_instance(**values):
    return dict(dict(id=3, name='My  qBit', isActive=True, hasDecryptionError=False,
        useHardlinks=True, useReflinks=False, fallbackToRegularMode=False,
        hardlinkBaseDir='/data/torrents/cross-seed', hardlinkDirPreset='by-tracker',
        host='https://private-user:private-password@qbit.example', username='private-user',
        recentErrors=['private-qui-key'], sshUsername='private-user'), **values)


class Response:
    def __init__(self, value=None, *, status=200, headers=None, raw=None):
        self.status_code = status
        self.headers = {'Content-Type': 'application/json', 'X-Data-Source': 'fresh', **(headers or {})}
        self.raw = raw if raw is not None else json.dumps(value).encode()
        self.closed = False

    def iter_content(self, chunk_size):
        for offset in range(0, len(self.raw), chunk_size):
            yield self.raw[offset:offset + chunk_size]

    def close(self):
        self.closed = True


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.trust_env = True
        self.calls = []
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls.append(dict(method=method, url=url, headers=dict(self.headers), **kwargs))
        if not self.responses:
            raise AssertionError('Unexpected HTTP request')
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        self.closed = True


class QuiTorrentAdapterTests(unittest.TestCase):
    def test_import_layout_reads_only_selected_instance_and_exact_customization_names(self):
        customs = [{'id': 8, 'displayName': 'Tracker', 'domains': ['tracker.example'],
                    'private': 'private-qui-key'},
                   {'id': 9, 'displayName': '  Film  Tracker. ', 'domains': ['film.example']}]
        responses = [Response([link_instance(id=4, hardlinkBaseDir='/wrong'), link_instance()]), Response(customs)]
        session = Session(responses)
        result = QuiTorrentClient(config(), session).import_link_layout()
        self.assertEqual(result, dict(instance_id=3, instance_name='My  qBit', enabled=True,
            use_hardlinks=True, use_reflinks=False, base_dirs=['/data/torrents/cross-seed'],
            dir_preset='by-tracker', fallback_to_regular_mode=False,
            customizations=[{'id': 8, 'name': 'Tracker', 'hosts': ['tracker.example']},
                            {'id': 9, 'name': '  Film  Tracker. ', 'hosts': ['film.example']}]))
        self.assertEqual([(call['method'], call['url']) for call in session.calls], [
            ('GET', 'https://qui.example/base/api/instances'),
            ('GET', 'https://qui.example/base/api/tracker-customizations')])
        self.assertTrue(all(not call['allow_redirects'] and call['json'] is None for call in session.calls))
        self.assertTrue(all(response.closed for response in responses))
        for secret in ('private-user', 'private-password', 'private-qui-key', 'sshUsername', '"host":'):
            self.assertNotIn(secret, json.dumps(result))

    def test_import_layout_preserves_multiple_roots_for_resolver_and_refreshes_every_call(self):
        first = link_instance(hardlinkBaseDir=' /data/torrents/first, , /data/torrents/second ,')
        second = link_instance(hardlinkBaseDir='/data/torrents/new', useHardlinks=False, useReflinks=True)
        session = Session([Response([first]), Response(None), Response([second]), Response([])])
        client = QuiTorrentClient(config(), session)
        self.assertEqual(client.import_link_layout()['base_dirs'], ['/data/torrents/first', '/data/torrents/second'])
        result = client.import_link_layout()
        self.assertEqual(result['base_dirs'], ['/data/torrents/new'])
        self.assertTrue(result['enabled'])
        self.assertTrue(result['use_reflinks'])
        self.assertEqual(len(session.calls), 4)

    def test_import_layout_reports_disabled_mode_without_inventing_default_paths(self):
        for preset in ('flat', 'by-instance', 'by-tracker'):
            session = Session([Response([link_instance(useHardlinks=False, hardlinkBaseDir='', hardlinkDirPreset=preset)]), Response([])])
            result = QuiTorrentClient(config(), session).import_link_layout()
            self.assertFalse(result['enabled'])
            self.assertEqual(result['base_dirs'], [])
            self.assertEqual(result['dir_preset'], preset)

    def test_import_layout_blocks_missing_ambiguous_disabled_and_malformed_instance(self):
        invalid = [[], [link_instance(id=4)], [link_instance(), link_instance()],
            [link_instance(isActive=False)], [link_instance(isActive=None)], [link_instance(hasDecryptionError=True)]]
        for field in ('useHardlinks', 'useReflinks', 'fallbackToRegularMode'):
            invalid.extend([[link_instance(**{field: value})] for value in (None, 'true', 1)])
        invalid.extend([[link_instance(hardlinkDirPreset=value)] for value in (None, '', 'unknown', [])])
        for rows in invalid:
            session = Session([Response(rows)])
            with self.subTest(rows=rows), self.assertRaises(ClientError):
                QuiTorrentClient(config(), session).import_link_layout()
            self.assertEqual(len(session.calls), 1)

    def test_import_layout_rejects_unsafe_paths_and_secret_bearing_names_without_leaking(self):
        invalid = [dict(hardlinkBaseDir=value) for value in (None, 'relative', '/data/../secret',
            '//host/share', '/data/torrents\\wrong', '/data/\npath', 'https://evil.example',
            '/data/private-qui-key', '/data/' + 'a' * 4096)]
        invalid += [dict(name=value) for value in ('private-password', 'token=secret', 'https://evil.example', None)]
        for fields in invalid:
            session = Session([Response([link_instance(**fields)])])
            with self.subTest(fields=fields), self.assertRaises(ClientError) as caught:
                QuiTorrentClient(config(), session).import_link_layout()
            self.assertNotIn('private-qui-key', str(caught.exception))
            self.assertNotIn('private-password', str(caught.exception))
            self.assertEqual(len(session.calls), 1)

    def test_import_layout_rejects_secret_or_invalid_exact_customization_instead_of_renaming(self):
        for name in ('private-qui-key', 'https://tracker.example/passkey', 'token=secret', '', 'A\nB', None, 'a' * 4097):
            session = Session([Response([link_instance()]), Response([
                {'id': 8, 'displayName': name, 'domains': ['tracker.example']}])])
            with self.subTest(name=name), self.assertRaises(ClientError) as caught:
                QuiTorrentClient(config(), session).import_link_layout()
            self.assertNotIn('private-qui-key', str(caught.exception))
            self.assertTrue(all(call['method'] == 'GET' for call in session.calls))

    def test_import_layout_permission_failure_is_not_a_blank_rule_or_a_fallback_request(self):
        session = Session([Response([link_instance()]), Response({'error': 'private-qui-key'}, status=403)])
        with self.assertRaises(ClientError) as caught:
            QuiTorrentClient(config(), session).import_link_layout()
        self.assertNotIn('private-qui-key', str(caught.exception))
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(all(call['method'] == 'GET' for call in session.calls))

    def test_factory_uses_only_selected_backend_and_never_authenticates_direct_qbit(self):
        session = Session([Response([{'id': 3, 'isActive': True, 'name': 'Target', 'username': 'private'}])])
        client = create_torrent_client(config(), session)
        self.assertIsInstance(client, QuiTorrentClient)
        client.login()
        self.assertFalse(session.trust_env)
        self.assertEqual(len(session.calls), 1)
        call = session.calls[0]
        self.assertEqual(call['url'], 'https://qui.example/base/api/instances')
        self.assertEqual(call['method'], 'GET')
        self.assertEqual(call['headers'], {'X-API-Key': 'private-qui-key'})
        self.assertFalse(call['allow_redirects'])
        self.assertNotIn('private-user', json.dumps(call))
        self.assertNotIn('private-password', json.dumps(call))
        client.close()
        self.assertTrue(session.closed)
        self.assertIsInstance(create_torrent_client(config(torrent_backend='qbit'), Session([])), QbitClient)
        default = config()
        del default.torrent_backend
        self.assertIsInstance(create_torrent_client(default, Session([])), QbitClient)
        with self.assertRaises(ClientError):
            create_torrent_client(config(torrent_backend='other'), Session([]))

    def test_invalid_quiconfig_and_inaccessible_instance_cannot_fall_back(self):
        for values in ({'qui_instance_id': None}, {'qui_instance_id': True}, {'qui_instance_id': -1},
                       {'qui_url': 'https://user:password@qui.example'}, {'qui_url': 'https://qui.example/?apikey=key'}):
            session = Session([])
            with self.subTest(values=values), self.assertRaises(ClientError):
                create_torrent_client(config(**values), session)
            self.assertEqual(session.calls, [])
        for rows in ([], [{'id': 9}], [{'id': 3, 'isActive': False}], [{'id': 3, 'hasDecryptionError': True}],
                     [{'id': 3}, {'id': 3}]):
            session = Session([Response(rows)])
            with self.subTest(rows=rows), self.assertRaises(ClientError):
                QuiTorrentClient(config(), session).login()
            self.assertTrue(all(call['url'].startswith('https://qui.example/base/') for call in session.calls))

    def test_inventory_preserves_swarm_and_connected_counts_independently(self):
        session = Session([Response(page([torrent(num_complete=4, num_seeds=0),
                                          torrent('2' * 40, num_complete=0, num_seeds=0),
                                          torrent('3' * 40, num_complete=None, num_seeds=True)]))])
        first, second, third = QuiTorrentClient(config(), session).torrents()
        self.assertEqual((first['num_complete'], first['num_seeds']), (4, 0))
        self.assertEqual(second['num_complete'], 0)
        self.assertNotIn('num_complete', third)
        self.assertNotIn('num_seeds', third)
        self.assertEqual(len(session.calls), 1)

    def test_inventory_reads_every_page_without_state_filters_and_checks_consistency(self):
        rows = [torrent(f'{index:040x}') for index in range(1, 4)]
        session = Session([Response(page(rows[:2], total=3, more=True)), Response(page(rows[2:], total=3))])
        with patch('linkcheck.qui_torrents.PAGE_SIZE', 2):
            result = QuiTorrentClient(config(), session).torrents()
        self.assertEqual([row['hash'] for row in result], [row['hash'] for row in rows])
        self.assertEqual([call['params']['page'] for call in session.calls], [0, 1])
        self.assertTrue(all(call['params'] == {'limit': 2, 'page': i, 'sort': 'hash', 'order': 'asc',
                                             'groupCopies': 'false'} for i, call in enumerate(session.calls)))
        for second in (page([rows[2]], total=4, more=True), page([rows[1]], total=3),
                       page([], total=3), page([rows[2]], total=3, more=True)):
            session = Session([Response(page(rows[:2], total=3, more=True)), Response(second)])
            with patch('linkcheck.qui_torrents.PAGE_SIZE', 2), self.subTest(second=second), self.assertRaises(ClientError):
                QuiTorrentClient(config(), session).torrents()

    def test_freshness_polls_cached_reads_but_never_turns_stale_partial_into_absence(self):
        stale = page([], cacheMetadata={'source': 'cache', 'isStale': True})
        session = Session([Response(stale, headers={'X-Data-Source': 'cache'}), Response(page([torrent()]))])
        with patch('linkcheck.qui_torrents.time.sleep') as sleep:
            self.assertEqual(len(QuiTorrentClient(config(), session).torrents()), 1)
        sleep.assert_called_once()
        for invalid in (stale, page([], cacheMetadata=None), page([], partialResults=True),
                        page([], isCrossInstance=True), page([], total=True), page([], total=100001)):
            session = Session([Response(invalid), Response(invalid)])
            with patch('linkcheck.qui_torrents.FRESH_ATTEMPTS', 2), patch('linkcheck.qui_torrents.time.sleep'), \
                    self.subTest(invalid=invalid), self.assertRaises(ClientError):
                QuiTorrentClient(config(), session).torrents()
        self.assertEqual(QuiTorrentClient(config(), Session([Response(page([]))])).torrents(), [])
        null_page = page([], torrents=None)
        client = QuiTorrentClient(config(), Session([Response(null_page), Response(null_page)]))
        self.assertEqual(client.torrents(), [])
        self.assertIsNone(client.torrent_by_hash(HASH))
        missing_rows = page([])
        del missing_rows['torrents']
        for invalid in (missing_rows, dict(null_page, total=1), dict(null_page, hasMore=True)):
            with self.subTest(invalid=invalid), self.assertRaises(ClientError):
                QuiTorrentClient(config(), Session([Response(invalid)])).torrents()

    def test_exact_hash_lookup_rejects_mismatched_results_and_invalid_route_input(self):
        session = Session([Response(page([torrent()])), Response(page([]))])
        client = QuiTorrentClient(config(), session)
        self.assertEqual(client.torrent_by_hash(HASH)['hash'], HASH)
        self.assertIsNone(client.torrent_by_hash(HASH))
        self.assertEqual(json.loads(session.calls[0]['params']['filters']), {'hashes': [HASH]})
        with self.assertRaises(ClientError):
            QuiTorrentClient(config(), Session([Response(page([torrent('2' * 40)]))])).torrent_by_hash(HASH)
        for invalid in ('../files', HASH + '?passkey=x', None, 'g' * 40):
            session = Session([])
            with self.subTest(value=invalid), self.assertRaises(ClientError):
                QuiTorrentClient(config(), session).files(invalid)
            self.assertEqual(session.calls, [])

    def test_files_are_refreshed_and_full_tracker_origins_keep_no_announce_passkeys(self):
        original_files = [{'index': 0, 'name': 'Release/renamed.mkv', 'size': 42, 'progress': 1, 'priority': 1}]
        session = Session([Response(original_files), Response([
            {'url': '** [DHT] **'}, {'url': 'https://user:private-password@Tracker.Example:443/secret/announce?passkey=private'},
            {'url': 'udp://ipv6.example:6969/announce'}, {'url': 'https://[2001:db8::1]/private'}])])
        client = QuiTorrentClient(config(), session)
        self.assertEqual(client.files(HASH), original_files)
        self.assertEqual(session.calls[0]['params'], {'refresh': '1'})
        self.assertEqual(client.trackers(HASH), [{'url': 'https://tracker.example/'},
            {'url': 'https://ipv6.example/'}, {'url': 'https://[2001:db8::1]/'}])
        self.assertTrue(all('/instances/3/torrents/' + HASH in call['url'] for call in session.calls))
        for rows in ([{'name': 'file', 'size': -1}], [{'name': 'file', 'size': True}], original_files * 2,
                     [{'name': 'file', 'size': 1, 'progress': float('nan')}], None):
            with self.subTest(rows=rows), self.assertRaises(ClientError):
                QuiTorrentClient(config(), Session([Response(rows)])).files(HASH)

    def test_categories_and_tags_are_read_without_any_write(self):
        session = Session([Response({'movies': {'name': 'movies', 'savePath': '/data/torrents'}}), Response(['z', 'a', 'z'])])
        client = QuiTorrentClient(config(), session)
        self.assertEqual(client.import_options(), {'categories': [{'name': 'movies', 'save_path': '/data/torrents'}], 'tags': ['a', 'z']})
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(all(call['method'] == 'GET' for call in session.calls))

    def test_import_preflight_reads_native_appinfo_and_field_array_and_clears_failed_proof(self):
        session = Session(import_preflight_responses() + [Response({'version': 'v4.6.7', 'webAPIVersion': '2.11'})]
                          + import_preflight_responses() + [Response({'added': 1, 'failed': 0}, status=201)])
        client = QuiTorrentClient(config(), session)
        self.assertEqual(client.import_preflight(), (2, 11, 0))
        self.assertEqual([call['url'] for call in session.calls], [
            'https://qui.example/base/api/instances/3/app-info',
            'https://qui.example/base/api/instances/3/preferences'])
        with self.assertRaises(ClientError):
            client.import_preflight()
        self.assertIsNone(client._import_api_version)
        client.add_torrent_stopped(b'torrent bytes', '/data/torrents/chosen', '', [])
        self.assertEqual([call['method'] for call in session.calls], ['GET'] * 5 + ['POST'])

    def test_import_preflight_blocks_missing_unsafe_and_ambiguous_preferences(self):
        safe = [{'key': key, 'value': False} for key in (
            'incomplete_files_ext', 'autorun_enabled', 'autorun_on_torrent_added_enabled')]
        invalid = [None, {}, safe[:-1], safe + [safe[0]], safe + [{'key': []}]]
        for key in range(3):
            for value in (True, 'false', 0, None):
                rows = deepcopy(safe)
                rows[key]['value'] = value
                invalid.append(rows)
        for rows in invalid:
            session = Session([Response({'version': 'v5.1.4', 'webAPIVersion': '2.11.4'}), Response(rows)])
            client = QuiTorrentClient(config(), session)
            with self.subTest(rows=rows), self.assertRaises(ClientError):
                client.add_torrent_stopped(b'torrent bytes', '/data/torrents/chosen', '', [])
            self.assertIsNone(client._import_api_version)
            self.assertTrue(all(call['method'] == 'GET' for call in session.calls))

    def test_import_preflight_rejects_unknown_or_old_version_without_any_post(self):
        for app in (None, {}, {'version': 'v5.0.0'}, {'version': 'v4.6.7', 'webAPIVersion': '2.11'},
                    {'version': 'v5.0.0beta1', 'webAPIVersion': '2.11'},
                    {'version': 'v5.0.0', 'webAPIVersion': '2.10.0'},
                    {'version': 'v5.0.0', 'webAPIVersion': '3.0'},
                    {'version': 'v5.0.0', 'webAPIVersion': 2.11},
                    {'version': 'v5.0.0', 'webAPIVersion': '9' * 10000}):
            session = Session([Response(app)])
            with self.subTest(app=app), self.assertRaises(ClientError):
                QuiTorrentClient(config(), session).add_torrent_stopped(b'torrent bytes', '/data/torrents/chosen', '', [])
            self.assertEqual(len(session.calls), 1)
            self.assertEqual(session.calls[0]['method'], 'GET')

    def test_native_add_sends_one_bounded_multipart_torrent_stopped_with_exact_options(self):
        response = Response({'added': 1, 'failed': 0, 'message': 'Torrent added successfully'}, status=201)
        session = Session(import_preflight_responses() + [response])
        client = QuiTorrentClient(config(), session)
        self.assertEqual(client.import_preflight(), (2, 11, 0))
        client.add_torrent_stopped(b'private torrent bytes', '/data/torrents/chosen', 'Filme', ['imported', '4K'])
        self.assertEqual(len(session.calls), 3)
        call = session.calls[-1]
        self.assertEqual(call['method'], 'POST')
        self.assertEqual(call['url'], 'https://qui.example/base/api/instances/3/torrents')
        self.assertEqual(call['data'], {'savepath': '/data/torrents/chosen', 'category': 'Filme', 'tags': 'imported,4K',
            'paused': 'true', 'autoTMM': 'false', 'contentLayout': 'Original', 'useDownloadPath': 'false'})
        self.assertEqual(call['files'], {'torrent': ('import.torrent', b'private torrent bytes', 'application/x-bittorrent')})
        self.assertNotIn('json', call)
        self.assertFalse(call['allow_redirects'])
        self.assertTrue(call['stream'])
        self.assertEqual(call['headers'], {'X-API-Key': 'private-qui-key'})
        self.assertTrue(response.closed)

    def test_native_add_rejects_invalid_input_without_network(self):
        valid = dict(torrent_bytes=b'torrent bytes', save_path='/data/torrents/chosen', category='', tags=[])
        for change in ({'torrent_bytes': b''}, {'torrent_bytes': 'text'}, {'torrent_bytes': b'x' * (16 * 1024 * 1024 + 1)},
                       {'save_path': ' '}, {'save_path': '/data/\npath'}, {'category': None},
                       {'category': 'bad\rname'}, {'tags': 'not-list'}, {'tags': [True]}, {'tags': ['']},
                       {'tags': ['a,b']}, {'tags': ['a\nb']}):
            session = Session([])
            with self.subTest(fields=list(change)), self.assertRaises(ClientError):
                QuiTorrentClient(config(), session).add_torrent_stopped(**dict(valid, **change))
            self.assertEqual(session.calls, [])

    def test_native_add_ambiguous_result_is_uncertain_redacted_and_never_retried(self):
        responses = [Response(value, status=201) for value in (None, {}, {'added': True, 'failed': 0},
            {'added': 0, 'failed': 0}, {'added': 2, 'failed': 0}, {'added': 1, 'failed': False},
            {'added': 1, 'failed': 1}, {'added': 1, 'failed': 0, 'failedFiles': ['private-qui-key']},
            {'added': 1, 'failed': 0, 'failedURLs': ['https://tracker/private-qui-key']})]
        responses += [requests.Timeout('private-qui-key'), Response(status=500),
            Response({'added': 1, 'failed': 0}), Response(status=302, headers={'Location': 'https://private-qui-key'}),
            Response(raw=b'private-qui-key', status=201),
            Response({}, status=201, headers={'Content-Length': str(17 * 1024 * 1024)}),
            Response(status=201, headers={'Content-Type': 'text/html'})]
        for response in responses:
            session = Session(import_preflight_responses() + [response])
            with self.subTest(response=response), self.assertRaises(ClientError) as caught:
                QuiTorrentClient(config(), session).add_torrent_stopped(b'torrent bytes', '/data/torrents/chosen', '', [])
            self.assertTrue(caught.exception.uncertain)
            self.assertNotIn('private-qui-key', str(caught.exception))
            self.assertEqual([call['method'] for call in session.calls], ['GET', 'GET', 'POST'])
            if isinstance(response, Response):
                self.assertTrue(response.closed)

    def test_native_add_permission_failure_is_safe_and_does_not_retry(self):
        for status in (401, 403, 409):
            session = Session(import_preflight_responses() + [Response({'error': 'private-qui-key'}, status=status)])
            with self.subTest(status=status), self.assertRaises(ClientError) as caught:
                QuiTorrentClient(config(), session).add_torrent_stopped(b'torrent bytes', '/data/torrents/chosen', '', [])
            self.assertNotIn('private-qui-key', str(caught.exception))
            self.assertEqual([call['method'] for call in session.calls], ['GET', 'GET', 'POST'])

    def test_safety_stop_and_recheck_address_only_one_hash_and_never_resume(self):
        session = Session([Response({'message': 'Bulk action completed successfully'}) for _ in range(2)])
        client = QuiTorrentClient(config(), session)
        client.stop_import(HASH)
        client.recheck(HASH)
        self.assertEqual([call['json'] for call in session.calls],
                         [{'action': 'pause', 'hashes': [HASH]}, {'action': 'recheck', 'hashes': [HASH]}])
        self.assertTrue(all(call['url'].endswith('/instances/3/torrents/bulk-action') for call in session.calls))
        for response in (Response({'message': 'ambiguous'}), requests.Timeout('private-qui-key')):
            session = Session([response])
            with self.subTest(response=response), self.assertRaises(ClientError) as caught:
                QuiTorrentClient(config(), session).stop_import(HASH)
            self.assertTrue(caught.exception.uncertain)
            self.assertEqual(len(session.calls), 1)
            self.assertNotIn('private-qui-key', str(caught.exception))

    def test_start_import_normally_resumes_only_one_hash_in_the_configured_instance(self):
        response = Response({'message': 'Bulk action completed successfully'})
        session = Session([response])
        self.assertIsNone(QuiTorrentClient(config(), session).start_import(HASH))
        self.assertEqual(len(session.calls), 1)
        call = session.calls[0]
        self.assertEqual(call['method'], 'POST')
        self.assertEqual(call['url'], 'https://qui.example/base/api/instances/3/torrents/bulk-action')
        self.assertEqual(call['json'], {'action': 'resume', 'hashes': [HASH]})
        self.assertFalse(call['allow_redirects'])
        self.assertEqual(call['headers'], {'X-API-Key': 'private-qui-key'})
        self.assertTrue(response.closed)

    def test_start_import_rejects_all_multiple_malformed_or_non_v1_hashes_without_io(self):
        for value in ('all', '', HASH + '|' + 'b' * 40, HASH + '?action=forceStart',
                      HASH + '\n', 'A' * 40, 'a' * 64, 'g' * 40, None, True, [HASH]):
            session = Session([])
            with self.subTest(value=value), self.assertRaises(ClientError):
                QuiTorrentClient(config(), session).start_import(value)
            self.assertEqual(session.calls, [])

    def test_start_import_unknown_ack_http_or_transport_failure_never_retries(self):
        responses = [Response(value) for value in (None, {}, [], {'message': 'unknown'},
            {'message': 'Bulk action completed successfully', 'error': 'private-qui-key'},
            {'message': 'Bulk action completed successfully', 'failed': 1})]
        responses += [Response(status=status) for status in (201, 202, 204, 302, 401, 403, 409, 500)]
        responses += [requests.Timeout('private-qui-key'),
            Response(raw=b'private-qui-key'), Response({}, headers={'Content-Type': 'text/html'}),
            Response({}, headers={'Content-Length': str(17 * 1024 * 1024)})]
        for response in responses:
            session = Session([response])
            with self.subTest(response=response), self.assertRaises(ClientError) as caught:
                QuiTorrentClient(config(), session).start_import(HASH)
            self.assertNotIn('private-qui-key', str(caught.exception))
            self.assertEqual(len(session.calls), 1)
            if not isinstance(response, Response) or response.status_code not in (401, 403, 409):
                self.assertTrue(caught.exception.uncertain)
            if isinstance(response, Response):
                self.assertTrue(response.closed)

    def test_customizations_preserve_primary_host_order_and_block_overlapping_groups(self):
        rows = [{'id': 7, 'displayName': 'Rocket private-qui-key', 'domains': ['V6.Example', 'v4.example', 'V6.Example']},
                {'id': 8, 'displayName': 'Other', 'domains': ['other.example']}]
        before = deepcopy(rows)
        session = Session([Response(rows)])
        result = QuiTorrentClient(config(), session).tracker_customizations()
        self.assertEqual(rows, before)
        self.assertEqual(result[0], {'id': 7, 'name': 'Rocket [verborgen]', 'hosts': ['v6.example', 'v4.example']})
        self.assertEqual(session.calls[0]['url'], 'https://qui.example/base/api/tracker-customizations')
        self.assertEqual(QuiTorrentClient(config(), Session([Response(None)])).tracker_customizations(), [])
        for invalid in ([rows[0], dict(rows[1], domains=['v4.example'])], [rows[0], dict(rows[1], id=7)],
                        [dict(rows[0], domains=['https://tracker.example/private'])], [dict(rows[0], domains=[])],
                        [dict(rows[0], id=True)]):
            with self.subTest(rows=invalid), self.assertRaises(ClientError):
                QuiTorrentClient(config(), Session([Response(invalid)])).tracker_customizations()

    def test_icons_only_accept_bounded_png_data_and_never_fetch_external_urls(self):
        encoded = 'data:image/png;base64,' + base64.b64encode(PNG).decode()
        oversized_dimensions = PNG[:16] + struct.pack('>II', 2048, 1) + PNG[24:]
        values = {'tracker.example': encoded, 'foreign.example': 'https://evil.example/icon.png',
                  'svg.example': 'data:image/svg+xml;base64,' + base64.b64encode(b'<svg onload="alert(1)">').decode(),
                  'invalid.example': 'data:image/png;base64,invalid',
                  'big.example': 'data:image/png;base64,' + base64.b64encode(oversized_dimensions).decode(),
                  'https://secret.example/private': encoded}
        session = Session([Response(values)])
        self.assertEqual(QuiTorrentClient(config(), session).tracker_icons(), {'tracker.example': encoded})
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0]['url'], 'https://qui.example/base/api/tracker-icons')

    def test_transport_bounds_redirects_and_safe_errors_close_responses(self):
        for response in (Response(status=302, headers={'Location': 'https://evil.example/?key=private-qui-key'}),
                         Response(status=403), Response(status=500), Response(raw=b'private-qui-key', headers={'Content-Type': 'text/html'}),
                         Response(raw=b'bad JSON private-qui-key'), Response({}, headers={'Content-Length': str(17 * 1024 * 1024)}),
                         requests.Timeout('https://qui.example/?apikey=private-qui-key')):
            session = Session([response])
            with self.subTest(response=response), self.assertRaises(ClientError) as caught:
                QuiTorrentClient(config(), session).login()
            self.assertNotIn('private-qui-key', str(caught.exception))
            self.assertNotIn('evil.example', str(caught.exception))
            self.assertEqual(len(session.calls), 1)
            if isinstance(response, Response):
                self.assertTrue(response.closed)
        response = Response(raw=b' ' * 128)
        with self.assertRaises(ClientError):
            QuiTorrentClient(config(), Session([response]))._json_request('GET', 'api/instances', maximum=64)
        self.assertTrue(response.closed)


if __name__ == '__main__':
    unittest.main()
