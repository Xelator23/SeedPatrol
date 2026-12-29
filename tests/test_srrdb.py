import json
import unittest
from unittest.mock import Mock, patch
import zlib

import requests

from linkcheck.clients import ClientError
from linkcheck.srrdb import download_nfo, lookup_nfos, release_title


RELEASE = 'Lichter.am.Hafen.2004.German.DL.1080p.BluRay.x264-DemoHD'
NFO = 'demohd-hafen-1080p.nfo'
BASE = 'https://www.srrdb.com/download/file/' + RELEASE + '/'
LISTING = {'release': RELEASE, 'nfo': [NFO], 'nfolink': [BASE + NFO]}
FILE = {'name': NFO, 'size': 6146, 'crc': 'E1C2A3B4'}
DETAILS = {'name': RELEASE, 'files': [{'name': 'other.sfv'}, FILE], 'archived-files': [], 'adds': []}


def response(data, status=200, **headers):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    result = Mock(status_code=status, headers=headers)
    result.iter_content.return_value = [body[:17], body[17:]]
    return result


class SrrdbTests(unittest.TestCase):
    def setUp(self):
        sessions = patch('linkcheck.srrdb.requests.Session')
        self.session = sessions.start()
        self.addCleanup(sessions.stop)

    def queue(self, *responses):
        clients = [Mock() for _ in responses]
        for client, result in zip(clients, responses):
            client.get.return_value = result
        self.session.side_effect = clients
        return clients

    def test_exact_lookup_only_makes_isolated_metadata_requests(self):
        listing, details = response(LISTING), response(DETAILS)
        first, second = self.queue(listing, details)
        self.assertEqual(lookup_nfos('  ' + RELEASE.replace('.', '  ') + ' '),
                         {'release': RELEASE, 'files': [dict(FILE, url=BASE + NFO)]})
        for client, endpoint, reply in ((first, 'nfo', listing), (second, 'details', details)):
            self.assertIs(client.trust_env, False)
            client.get.assert_called_once_with(
                'https://api.srrdb.com/v1/' + endpoint + '/' + RELEASE,
                timeout=(3, 5), allow_redirects=False, stream=True,
                headers={'Accept': 'application/json', 'Accept-Encoding': 'identity'})
            client.close.assert_called_once()
            reply.close.assert_called_once()

    def test_release_case_and_multiple_files(self):
        name, url = 'other file.NFO', BASE + 'other%20file.NFO'
        extra = {'name': name, 'size': 200, 'crc': 'abcdef01'}
        self.queue(response(dict(LISTING, nfo=[name, NFO], nfolink=[BASE + NFO, url])),
                   response(dict(DETAILS, files=[FILE, extra])))
        self.assertEqual(lookup_nfos(RELEASE.lower()),
                         {'release': RELEASE, 'files': [dict(extra, crc='ABCDEF01', url=url),
                                                        dict(FILE, url=BASE + NFO)]})

    def test_no_hits_no_details_request(self):
        for release in (None, RELEASE):
            with self.subTest(release=release):
                self.queue(response({'release': release, 'nfo': [], 'nfolink': []}))
                self.assertEqual(lookup_nfos(RELEASE), {'release': RELEASE, 'files': []})

    def test_display_title_normalization(self):
        self.assertEqual(release_title('Winterhafen 2024 GERMAN DL 1080p BluRay DDP 7.1 x265-EXAMPLE'),
                         'Winterhafen.2024.GERMAN.DL.1080p.BluRay.DDP.7.1.x265-EXAMPLE')
        self.assertEqual(release_title('Serie.S02E01-Team'), 'Serie.S02E01-Team')

    def test_invalid_or_sensitive_titles_do_not_leave_client(self):
        for title in (None, [], '', 'Movie', 'Movie-Group', 'Movie.2004', '1080p-Group', RELEASE + '.mkv',
                      'a' * 255 + RELEASE, RELEASE + '\n', 'C:\\data\\' + RELEASE, '/data/' + RELEASE,
                      'https://user:pass@example.com/' + RELEASE, 'token.' + RELEASE,
                      'A..B.' + RELEASE, 'A%2FB.' + RELEASE, 'A?B.' + RELEASE, 'A#B.' + RELEASE,
                      'A\tB.' + RELEASE, 'abc' * 14 + '.' + RELEASE):
            with self.subTest(title=title), self.assertRaises(ClientError):
                lookup_nfos(title)
        self.session.assert_not_called()

    def test_reject_foreign_or_ambiguous_listing(self):
        for listing in ({}, dict(LISTING, release=RELEASE + '2'), dict(LISTING, nfo=NFO),
                        dict(LISTING, nfolink=['https://example.com/' + NFO]),
                        dict(LISTING, nfo=[NFO, NFO], nfolink=[BASE + NFO] * 2),
                        *(dict(LISTING, nfo=[name], nfolink=[BASE + name])
                          for name in ('../bad.nfo', 'sub/bad.nfo', 'bad%2Fn.nfo', 'a.mkv', 'a.nfo?b.nfo'))):
            with self.subTest(listing=listing), self.assertRaises(ClientError):
                self.queue(response(listing))
                lookup_nfos(RELEASE)

    def test_details_must_unambiguously_confirm_files_and_crc(self):
        for details in (dict(DETAILS, name='Other'), dict(DETAILS, files=[]),
                        dict(DETAILS, files=[FILE, FILE]), dict(DETAILS, files=[None]),
                        *(dict(DETAILS, files=[dict(FILE, **diff)]) for diff in
                          ({'size': True}, {'size': 0}, {'crc': 'XYZ'}, {'crc': None}, {'name': 'other.nfo'}))):
            with self.subTest(details=details), self.assertRaises(ClientError):
                self.queue(response(LISTING), response(details))
                lookup_nfos(RELEASE)

    def test_bad_status_encoding_body_or_length_fails_closed(self):
        for reply in (response({}, 302), response({}, 429), response(b'<html>'), response([]),
                      response(LISTING, **{'Content-Encoding': 'gzip'}),
                      response(LISTING, **{'Content-Length': '20'}),
                      response(LISTING, **{'Content-Length': '70000'}),
                      response(b' ' * 65536 + json.dumps(LISTING).encode())):
            with self.subTest(reply=reply), self.assertRaises(ClientError):
                self.queue(reply)
                lookup_nfos(RELEASE)
            reply.close.assert_called_once()

    def test_connection_errors_are_redacted(self):
        self.session.return_value.get.side_effect = requests.Timeout('private detail')
        with self.assertRaises(ClientError) as error:
            lookup_nfos(RELEASE)
        self.assertNotIn('private detail', str(error.exception))

    def test_download_rechecks_the_exact_selected_file_and_preserves_binary_data(self):
        body = b'\xda\xc4\xbf\r\n' * 40
        crc = f'{zlib.crc32(body):08x}'
        extra = dict(name='other file.NFO', size=len(body), crc=crc)
        url = BASE + 'other%20file.NFO'
        listing = dict(LISTING, nfo=[NFO, extra['name']], nfolink=[url, BASE + NFO])
        content = response(body, **{'Content-Length': str(len(body))})
        _, _, download = self.queue(response(listing), response(dict(DETAILS, files=[FILE, extra])), content)
        self.assertEqual(download_nfo(RELEASE.lower(), extra['name'], len(body), crc), body)
        self.assertIs(download.trust_env, False)
        download.get.assert_called_once_with(url, timeout=(3, 5), allow_redirects=False, stream=True,
                                             headers={'Accept': '*/*', 'Accept-Encoding': 'identity'})
        download.close.assert_called_once()
        content.close.assert_called_once()

    def test_invalid_download_inputs_do_not_start_network_requests(self):
        for field in (dict(title='https://invalid.example'), dict(filename='../file.nfo'),
                      dict(filename=None), dict(filename='other.sfv'), dict(filename=BASE + NFO),
                      dict(expected_size=True), dict(expected_size=0), dict(expected_size=1024**2 + 1),
                      dict(expected_crc=None), dict(expected_crc='12345xyz')):
            with self.subTest(field=field), self.assertRaises(ClientError):
                args = dict(title=RELEASE, filename=NFO, expected_size=FILE['size'], expected_crc=FILE['crc'])
                download_nfo(**dict(args, **field))
        self.session.assert_not_called()

    def test_changed_listing_stops_before_download(self):
        for field in (dict(name=NFO.upper()), dict(size=FILE['size'] + 1), dict(crc='00000000')):
            with self.subTest(field=field), self.assertRaises(ClientError):
                self.queue(response(LISTING), response(DETAILS))
                entry = dict(FILE, **field)
                download_nfo(RELEASE, entry['name'], entry['size'], entry['crc'])

    def test_download_rejects_redirects_encoding_and_wrong_size_or_crc(self):
        body = b'123456789'
        expected = dict(FILE, size=9, crc='CBF43926')
        for content in (response(body, 302), response(body, **{'Content-Encoding': 'gzip'}),
                        response(body, **{'Content-Length': '10'}), response(body[:-1]),
                        response(body + b'\n'), response(body[::-1])):
            with self.subTest(content=content), self.assertRaises(ClientError):
                self.queue(response(LISTING), response(dict(DETAILS, files=[expected])), content)
                download_nfo(RELEASE, NFO, expected['size'], expected['crc'])
            content.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
