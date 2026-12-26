"""Transport contracts for changing only the selected tags on one torrent."""

import unittest

import requests

from linkcheck.clients import ClientError
from linkcheck.qui import QuiError
from tests.test_clients import Response
from tests.test_qui_torrents import page, torrent
from tests.test_seedvault_clients import HASH, connection, reply


V2_HASH = 'bc' * 32
TAGS = ['Öffentlich & privat', 'Film  HD + 4K', 'a' * 128]
QBIT = 'https://qbit.example/base/api/v2/torrents/'
QUI = 'https://qui.example/base/api/instances/8/'


class SeedVaultTagClientTests(unittest.TestCase):
    def test_reads_only_the_selected_catalog_and_preserves_exact_names(self):
        names = ['Seed', 'seed', 'Seed', 'x' * 201, *TAGS]
        for backend, base in [('qbit', QBIT), ('qui', QUI)]:
            with self.subTest(backend=backend):
                client, session = connection(backend, reply(names), reply([]))
                self.assertEqual(client.tags(), sorted(set(names)))
                self.assertEqual(client.tags(), [])
                self.assertEqual([call.args for call in session.request.call_args_list],
                                 [('GET', base + 'tags')] * 2)

    def test_rejects_malformed_catalog_without_exposing_upstream_data_or_writing(self):
        for backend in ('qbit', 'qui'):
            for value in (None, 'secret', {'tags': ['secret']}, ['secret', 1], [[]]):
                client, session = connection(backend, reply(value))
                with self.subTest(backend=backend, value=value), self.assertRaises(ClientError) as caught:
                    client.tags()
                self.assertNotIn('secret', str(caught.exception))
                self.assertEqual(session.request.call_count, 1)
                self.assertEqual(session.request.call_args.args[0], 'GET')

    def test_direct_posts_only_selected_tags_for_the_requested_hash(self):
        client, session = connection('qbit', Response(), Response(status=204))
        client.add_tags(HASH, TAGS)
        client.remove_tags(V2_HASH, TAGS[:1])
        calls = session.request.call_args_list
        self.assertEqual([call.args for call in calls], [('POST', QBIT + 'addTags'), ('POST', QBIT + 'removeTags')])
        self.assertEqual([call.kwargs['data'] for call in calls], [
            {'hashes': HASH, 'tags': ','.join(TAGS)}, {'hashes': V2_HASH, 'tags': TAGS[0]}])
        self.assertTrue(all('json' not in call.kwargs and not call.kwargs['allow_redirects'] for call in calls))
        self.assertEqual(session.headers, {'Referer': 'https://qbit.example/base/'})
        self.assertFalse(session.trust_env)

    def test_qui_uses_only_instance_bulk_actions_with_a_tags_string(self):
        ack = {'message': 'Bulk action completed successfully'}
        client, session = connection('qui', reply(ack), reply(ack))
        client.add_tags(V2_HASH, TAGS)
        client.remove_tags(HASH, TAGS[:1])
        calls = session.request.call_args_list
        self.assertEqual([call.args for call in calls], [('POST', QUI + 'torrents/bulk-action')] * 2)
        self.assertEqual([call.kwargs['json'] for call in calls], [
            {'action': 'addTags', 'hashes': [V2_HASH], 'tags': ','.join(TAGS)},
            {'action': 'removeTags', 'hashes': [HASH], 'tags': TAGS[0]}])
        self.assertTrue(all('data' not in call.kwargs and not call.kwargs['allow_redirects'] for call in calls))
        self.assertEqual(session.headers, {'X-API-Key': 'example-key'})
        self.assertFalse(session.trust_env)

    def test_qui_reads_long_tag_lists_for_verification_without_truncating(self):
        names = [str(n).zfill(126) for n in range(64)]
        tags = ', '.join(names) + 'ab'
        self.assertEqual(len(tags), 8192)
        responses = []
        for value in (tags, tags + 'x'):
            response = reply(page([torrent(HASH, tags=value)]))
            response.headers['X-Data-Source'] = 'fresh'
            responses.append(response)
        client, session = connection('qui', *responses)
        self.assertEqual(client.torrent_by_hash(HASH)['tags'], tags)
        with self.assertRaises(QuiError):
            client.torrent_by_hash(HASH)
        self.assertTrue(all(call.args == ('GET', QUI + 'torrents') for call in session.request.call_args_list))

    def test_never_posts_broad_hashes_or_empty_ambiguous_or_malformed_tags(self):
        hashes = (None, '', 'all', [HASH], HASH + '|' + V2_HASH, HASH + '\n', 'x' * 40, HASH[:-1])
        selections = (None, 'tag', ('tag',), [], [None], [1], [[]], [''], [' '], ['a', 'a'],
                      ['ok', ''], ['a,b'], [' start'], ['end '], ['a\tb'], ['a\nb'], ['a\x00b'],
                      ['a\x7fb'], ['a\x85b'], ['a\ud800b'], ['a' * 129])
        for backend, error in [('qbit', ClientError), ('qui', QuiError)]:
            client, session = connection(backend)
            for change in (client.add_tags, client.remove_tags):
                for digest in hashes:
                    with self.subTest(backend=backend, digest=digest), self.assertRaises(error):
                        change(digest, TAGS)
                for tags in selections:
                    with self.subTest(backend=backend, tags=tags), self.assertRaises(error):
                        change(HASH, tags)
            session.request.assert_not_called()

    def test_ambiguous_or_refused_writes_do_not_retry_or_leak_data(self):
        for backend, response in [('qbit', Response(text='secret')), ('qbit', Response(status=202)),
                                  ('qui', reply({'message': 'secret'})), ('qui', reply(status=403)),
                                  ('qbit', requests.Timeout('secret')), ('qui', requests.Timeout('secret'))]:
            client, session = connection(backend, response)
            with self.subTest(backend=backend), self.assertRaises(ClientError) as caught:
                client.remove_tags(HASH, TAGS)
            self.assertNotIn('secret', str(caught.exception))
            self.assertEqual(session.request.call_count, 1)
            self.assertEqual(session.request.call_args.args[0], 'POST')
