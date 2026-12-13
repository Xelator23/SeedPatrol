"""Read-only .torrent exports for existing Sonarr entries, without live services."""

import unittest
from unittest.mock import patch

import requests

from linkcheck.clients import ClientError, create_torrent_client
from linkcheck.qui import QuiError
from tests.test_qui_torrents import Response, Session, config


HASH = 'a' * 40
MIME = 'application/x-bittorrent'
PAYLOAD = b'd1:a1:\xffe'


def client_for(backend, *responses):
    settings = config(torrent_backend=backend, qbit_url='https://qbit.example/prefix')
    return create_torrent_client(settings, session=Session(responses))


class TorrentExportTests(unittest.TestCase):
    def test_only_reads_configured_backend_and_returns_original_bytes(self):
        for backend in ('qui', 'qbit'):
            with self.subTest(backend=backend):
                response = Response(raw=PAYLOAD, headers={'Content-Type': MIME.upper() + '; charset=binary',
                                                         'Content-Length': str(len(PAYLOAD))})
                client = client_for(backend, response)
                with patch('linkcheck.torrent_meta.MAX_TORRENT_BYTES', len(PAYLOAD)):
                    result = client.export_torrent(HASH)
                self.assertIsInstance(result, bytes)
                self.assertEqual(result, PAYLOAD)
                self.assertTrue(response.closed)
                self.assertFalse(client.session.trust_env)
                call, = client.session.calls
                self.assertEqual(call['method'], 'GET')
                self.assertTrue(call['stream'])
                self.assertFalse(call['allow_redirects'])
                self.assertEqual(call['timeout'], 5)
                if backend == 'qui':
                    self.assertEqual(call['url'], f'https://qui.example/base/api/instances/3/torrents/{HASH}/export')
                    self.assertIsNone(call.get('params'))
                    self.assertEqual(call['headers']['X-API-Key'], 'private-qui-key')
                else:
                    self.assertEqual(call['url'], 'https://qbit.example/prefix/api/v2/torrents/export')
                    self.assertEqual(call['params'], {'hash': HASH})
                    self.assertNotIn('X-API-Key', call['headers'])

    def test_invalid_hash_does_not_make_a_request(self):
        for backend in ('qui', 'qbit'):
            client = client_for(backend)
            for value in (None, '', HASH + '/../../', 'g' * 40, '1' * 64):
                with self.subTest(backend=backend, value=value), self.assertRaises(ClientError):
                    client.export_torrent(value)
            self.assertEqual(client.session.calls, [])

    def assert_rejected(self, reply):
        for backend, error in (('qbit', ClientError), ('qui', QuiError)):
            with self.subTest(backend=backend):
                client = client_for(backend, reply)
                with self.assertRaises(error) as caught:
                    client.export_torrent(HASH)
                message = str(caught.exception)
                self.assertNotIn('private', message)
                self.assertNotIn('https://', message)
                self.assertNotIn(HASH, message)
                self.assertEqual(len(client.session.calls), 1)
                if isinstance(reply, Response):
                    self.assertTrue(reply.closed)
                    reply.closed = False

    def test_bad_status_type_or_length_rejected_before_stream(self):
        for status in (206, 302, 401, 403, 404, 409, 500):
            with self.subTest(status=status):
                reply = Response(status=status, headers={'Content-Type': MIME, 'Location': 'https://private.example/'},
                                 raw=b'private error')
                with patch.object(reply, 'iter_content', side_effect=AssertionError):
                    self.assert_rejected(reply)
        with patch('linkcheck.torrent_meta.MAX_TORRENT_BYTES', 8):
            for headers in ([{'Content-Type': mime} for mime in ('text/html', 'application/json')] +
                            [{'Content-Type': MIME, 'Content-Length': n} for n in ('-1', '0', '+8', '9', 'private')]):
                with self.subTest(headers=headers):
                    reply = Response(headers=headers, raw=b'private')
                    with patch.object(reply, 'iter_content', side_effect=AssertionError):
                        self.assert_rejected(reply)

    def test_stream_limit_empty_and_truncated_body(self):
        with patch('linkcheck.torrent_meta.MAX_TORRENT_BYTES', 8):
            self.assert_rejected(Response(raw=b'', headers={'Content-Type': MIME}))
            self.assert_rejected(Response(raw=b'private', headers={'Content-Type': MIME, 'Content-Length': '8'}))
            for extra in ({}, {'Content-Length': '4', 'Content-Encoding': 'gzip'}):
                reply = Response(headers={'Content-Type': MIME, **extra})
                with patch.object(reply, 'iter_content', return_value=[b'private', b'ab']):
                    self.assert_rejected(reply)

    def test_connection_and_stream_timeouts_are_sanitized(self):
        self.assert_rejected(requests.Timeout('https://private.example/'))
        reply = Response(raw=PAYLOAD, headers={'Content-Type': MIME})
        with patch.object(reply, 'iter_content', side_effect=requests.ConnectionError('private-qui-key')):
            self.assert_rejected(reply)
        with patch('linkcheck.clients.time.monotonic', side_effect=[0, 6, 0, 6]):
            self.assert_rejected(reply)
