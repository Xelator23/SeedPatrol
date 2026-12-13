import unittest

import requests

from linkcheck.clients import ClientError, QbitClient
from tests.test_clients import Response, Session, make_config


SAFE = dict(incomplete_files_ext=False, autorun_enabled=False, autorun_on_torrent_added_enabled=False)
HASH = 'a' * 40


class QbitImportTests(unittest.TestCase):
    def test_reads_real_categories_tags_and_one_exact_infohash(self):
        session = Session([Response(data={'Movies': {'name': 'Movies', 'savePath': '/other/default'}}),
                           Response(data=['seed', 'checked']), Response(data=[{'hash': HASH}])])
        client = QbitClient(make_config(), session)
        self.assertEqual(client.import_options(), {'categories': [{'name': 'Movies', 'save_path': '/other/default'}],
                                                   'tags': ['checked', 'seed']})
        self.assertEqual(client.torrent_by_hash(HASH), {'hash': HASH})
        self.assertEqual(session.calls[-1][2]['params'], {'hashes': HASH})
        self.assertTrue(all(call[0] == 'GET' for call in session.calls))

    def test_upload_has_explicit_path_and_stopped_original_layout_with_checking(self):
        for version, key in [('2.11.0', 'skip_checking'), ('2.16.0', 'seedMode')]:
            with self.subTest(version=version):
                session = Session([Response(text=version), Response(data=SAFE), Response(text='Ok.')])
                client = QbitClient(make_config(), session)
                client.add_torrent_stopped(b'd4:infodee', '/data/torrents/chosen', 'Movies', ['checked', 'seed'])
                method, url, kwargs = session.calls[-1]
                self.assertEqual(method, 'POST')
                self.assertTrue(url.endswith('/api/v2/torrents/add'))
                data = kwargs['data']
                self.assertEqual(data['savepath'], '/data/torrents/chosen')
                self.assertEqual(data['category'], 'Movies')
                self.assertEqual(data['tags'], 'checked,seed')
                self.assertEqual(data['stopped'], 'true')
                self.assertEqual(data['stopCondition'], 'FilesChecked')
                self.assertEqual(data['contentLayout'], 'Original')
                self.assertEqual(data['autoTMM'], 'false')
                self.assertEqual(data['useDownloadPath'], 'false')
                self.assertEqual(data[key], 'false')
                self.assertNotIn('seedMode' if key == 'skip_checking' else 'skip_checking', data)
                self.assertNotIn('rename', data)
                self.assertEqual(kwargs['files']['torrents'], ('import.torrent', b'd4:infodee', 'application/x-bittorrent'))
                self.assertFalse(kwargs['allow_redirects'])

    def test_unsupported_version_or_unsafe_global_hooks_fail_before_upload(self):
        cases = [('2.10.0', SAFE), ('3.0', SAFE), ('<html>secret</html>', SAFE),
                 ('2.11', dict(SAFE, incomplete_files_ext=True)),
                 ('2.11', dict(SAFE, autorun_enabled=True)),
                 ('2.11', dict(SAFE, autorun_on_torrent_added_enabled=True)), ('2.11', {})]
        for version, settings in cases:
            with self.subTest(version=version, settings=settings):
                session = Session([Response(text=version), Response(data=settings)])
                with self.assertRaises(ClientError):
                    QbitClient(make_config(), session).add_torrent_stopped(b'de', '/data/torrents', '', [])
                self.assertTrue(all(call[0] == 'GET' for call in session.calls))

    def test_recheck_and_emergency_stop_are_scoped_without_starting(self):
        session = Session([Response(), Response()])
        client = QbitClient(make_config(), session)
        client.recheck(HASH)
        client.stop_import(HASH)
        self.assertEqual([call[1].split('/')[-1] for call in session.calls], ['recheck', 'stop'])
        self.assertTrue(all(call[0] == 'POST' and call[2]['data'] == {'hashes': HASH} for call in session.calls))
        with self.assertRaises(ClientError):
            client.recheck('all')
        self.assertEqual(len(session.calls), 2)

    def test_start_import_posts_once_for_only_the_verified_hash_without_force_options(self):
        session = Session([Response()])
        self.assertIsNone(QbitClient(make_config(), session).start_import(HASH))
        self.assertEqual(len(session.calls), 1)
        method, url, kwargs = session.calls[0]
        self.assertEqual(method, 'POST')
        self.assertEqual(url, 'http://qbit:8080/api/v2/torrents/start')
        self.assertEqual(kwargs['data'], {'hashes': HASH})
        self.assertFalse(kwargs['allow_redirects'])
        self.assertNotIn('params', kwargs)
        self.assertNotIn('json', kwargs)

    def test_start_import_rejects_all_multiple_malformed_or_non_v1_hashes_without_io(self):
        for value in ('all', '', HASH + '|' + 'b' * 40, HASH + '&force=true',
                      HASH + '\n', HASH.upper(), 'a' * 64, 'g' * 40, None, True, [HASH]):
            session = Session([])
            with self.subTest(value=value), self.assertRaises(ClientError):
                QbitClient(make_config(), session).start_import(value)
            self.assertEqual(session.calls, [])

    def test_start_import_unknown_response_or_transport_failure_is_uncertain_without_retry(self):
        responses = [Response(text=value) for value in ('Ok.', 'Fails.', 'false', '{}',
            ' ', '<html>PASSWORD-SECRET</html>')]
        responses += [Response(status=status) for status in (201, 202, 204, 302, 401, 403, 404, 500)]
        responses += [requests.Timeout('http://PASSWORD-SECRET/private'),
                      requests.ConnectionError('API-SECRET')]
        for response in responses:
            session = Session([response])
            with self.subTest(response=response), self.assertRaises(ClientError) as caught:
                QbitClient(make_config(), session).start_import(HASH)
            self.assertTrue(caught.exception.uncertain)
            self.assertNotIn('SECRET', str(caught.exception))
            self.assertNotIn('http', str(caught.exception))
            self.assertEqual(len(session.calls), 1)

    def test_duplicate_hash_mismatches_and_malformed_options_are_rejected(self):
        for response in ([{'hash': 'b' * 40}], [{'hash': HASH}, {'hash': HASH}]):
            with self.subTest(response=response), self.assertRaises(ClientError):
                QbitClient(make_config(), Session([Response(data=response)])).torrent_by_hash(HASH)
        session = Session([Response(data=[]), Response(data=['tag'])])
        with self.assertRaises(ClientError):
            QbitClient(make_config(), session).import_options()
        self.assertIsNone(QbitClient(make_config(), Session([Response(data=[])])).torrent_by_hash(HASH))

    def test_api_failure_never_exposes_tracker_passkeys_or_credentials(self):
        session = Session([Response(text='2.16.0'), Response(data=SAFE),
                           requests.ConnectionError('http://password-secret/private/passkey')])
        with self.assertRaises(ClientError) as error:
            QbitClient(make_config(), session).add_torrent_stopped(b'passkey-secret', '/data/torrents', '', [])
        self.assertNotIn('secret', str(error.exception).lower())
        self.assertNotIn('http', str(error.exception).lower())


if __name__ == '__main__':
    unittest.main()
