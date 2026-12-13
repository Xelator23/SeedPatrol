from dataclasses import replace
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import requests

from linkcheck.config import Config
from linkcheck.qui import ACTIVE_STATUSES, MAX_JSON_BYTES, QuiClient, QuiError
from linkcheck.settings import apply_settings, proof_changed, public_settings, settings_values


FOLDER = '/data/media/movies/Movie (2024)'


def config():
    return Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
                  'http://qbit.example', '', 'qbit-secret', '/data', '/data/media/movies',
                  '/data/torrents', '/config', qui_url='https://qui.example/base',
                  qui_api_key='qui-secret', qui_instance_id=3)


def instance(**overrides):
    return dict(dict(id=3, name='qBit', isActive=True, capabilities={'read': True}, filesystemMode='local',
                    useHardlinks=True, useReflinks=False, fallbackToRegularMode=False,
                    hardlinkBaseDir='/data/torrents/links', host='http://user:password@qbit.example',
                    username='private-user', recentErrors=['private-token']), **overrides)


def directory(**overrides):
    return dict(dict(id=7, path='/data/media/movies', enabled=True, targetInstanceId=3,
                    category='movies', tags=['directory', 'shared'], qbitPathPrefix='/data/media/movies'), **overrides)


def settings(**overrides):
    return dict(dict(enabled=False, matchMode='strict', allowPartial=False, startPaused=True,
                    skipPieceBoundarySafetyCheck=False, downloadMissingFiles=False,
                    sizeTolerancePercent=5, minPieceRatio=98, maxSearcheesPerRun=0, maxSearcheeAgeDays=0,
                    category='global', tags=['global', 'shared']), **overrides)


def run(**overrides):
    return dict(dict(id=42, directoryId=7, status='success', triggeredBy='webhook', scanRoot=FOLDER,
                    filesFound=1, filesSkipped=0, matchesFound=2, torrentsAdded=1,
                    startedAt='2026-12-11T12:00:00Z', completedAt='2026-12-11T12:00:05Z'), **overrides)


class Response:
    def __init__(self, value=None, *, status=200, body=None, mime='application/json', headers=None, chunks=None):
        self.status_code, self.closed, self.read = status, False, False
        self.body = json.dumps(value).encode() if body is None else body
        self.headers = {'Content-Type': mime, **(headers or {})}
        self.chunks = chunks

    def iter_content(self, chunk_size):
        self.read = True
        yield from self.chunks if self.chunks is not None else [self.body]

    def close(self):
        self.closed = True


class Session:
    def __init__(self, responses):
        self.responses, self.calls, self.headers = list(responses), [], {}
        self.trust_env, self.closed = True, False

    def request(self, method, url, **kwargs):
        self.calls.append(dict(method=method, url=url, headers=dict(self.headers), **kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        self.closed = True


def preflight_responses(*, dirs=None, runs=None, inst=None, options=None):
    return [Response([inst or instance()]), Response(options or settings()),
            Response(dirs if dirs is not None else [directory()]), Response({'runs': runs if runs is not None else [run()]})]


class QuiClientTests(unittest.TestCase):
    def test_instances_are_allowlisted_and_key_never_enters_url_or_environment_proxy(self):
        response = Response([instance(name='Qui qui-secret https://tracker.example/private')])
        session = Session([response])
        client = QuiClient(config(), session)
        result = client.instances()
        self.assertEqual(set(result[0]), {'id', 'name'})
        for value in ('qui-secret', 'private-user', 'private-token', 'https://'):
            self.assertNotIn(value, json.dumps(result))
        self.assertEqual(session.calls[0]['url'], 'https://qui.example/base/api/instances')
        self.assertEqual(session.calls[0]['headers'], {'X-API-Key': 'qui-secret'})
        self.assertFalse(session.trust_env)
        self.assertFalse(session.calls[0]['allow_redirects'])
        self.assertTrue(response.closed)
        client.close()
        self.assertTrue(session.closed)

    def test_preflight_supports_disabled_scheduler_and_last_terminal_status(self):
        session = Session(preflight_responses())
        result = QuiClient(config(), session).preflight(FOLDER)
        self.assertEqual(result['scan_root'], FOLDER)
        self.assertEqual(result['directory_id'], 7)
        self.assertEqual(result['instance']['id'], 3)
        self.assertFalse(result['settings']['enabled'])
        self.assertEqual(result['settings']['category'], 'movies')
        self.assertEqual(result['settings']['tags'], ['global', 'shared', 'directory'])
        self.assertEqual(result['global_settings']['category'], 'global')
        self.assertEqual(result['directory']['qbit_path_prefix'], '/data/media/movies')
        self.assertTrue(result['instance']['use_hardlinks'])
        self.assertTrue(all(call['method'] == 'GET' for call in session.calls))

    def test_preflight_selects_longest_enabled_prefix_on_selected_instance(self):
        dirs = [directory(id=8, path='/data'), directory(id=9, path='/data/media/movies/Movie (2024)'),
                directory(id=10, path=FOLDER, targetInstanceId=4), directory(id=11, path=FOLDER, enabled=False)]
        session = Session(preflight_responses(dirs=dirs, runs=[]))
        result = QuiClient(config(), session).preflight(FOLDER)
        self.assertEqual(result['directory_id'], 9)
        self.assertTrue(session.calls[-1]['url'].endswith('/directories/9/status'))

    def test_preflight_blocks_broad_sibling_relative_and_traversal_paths_without_http(self):
        for path in ('/data/media/movies', '/data/media/movies-other/Movie', '/data/media/movies/../secret',
                     'Movie', 'https://evil.example/film', '//server/share/film'):
            session = Session([])
            with self.assertRaises(QuiError):
                QuiClient(config(), session).preflight(path)
            self.assertEqual(session.calls, [])

    def test_preflight_blocks_no_match_ambiguous_disabled_and_wrong_instance(self):
        for dirs in ([directory(enabled=False)], [directory(targetInstanceId=4)],
                     [directory(path='/data/media/movies-other')], [directory(), directory(id=8)]):
            session = Session(preflight_responses(dirs=dirs))
            with self.assertRaises(QuiError) as caught:
                QuiClient(config(), session).preflight(FOLDER)
            self.assertFalse(caught.exception.uncertain)
            self.assertTrue(all(call['method'] == 'GET' for call in session.calls))

    def test_preflight_blocks_each_active_run_without_cancel_or_reset(self):
        for status in ACTIVE_STATUSES:
            session = Session(preflight_responses(runs=[run(status=status)]))
            with self.assertRaises(QuiError):
                QuiClient(config(), session).trigger(FOLDER)
            self.assertEqual(len(session.calls), 4)
            self.assertTrue(all(call['method'] == 'GET' for call in session.calls))

    def test_preflight_rejects_missing_inactive_or_unreadable_instance(self):
        for inst in (instance(id=9), instance(isActive=False), instance(capabilities={'read': False}),
                     instance(capabilities=None), instance(hasDecryptionError=True)):
            session = Session(preflight_responses(inst=inst))
            with self.assertRaises(QuiError):
                QuiClient(config(), session).preflight(FOLDER)
            self.assertEqual(len(session.calls), 1)

    def test_trigger_posts_once_exact_folder_and_selected_instance_then_reports_only_accepted(self):
        accepted = Response({'runId': 42, 'directoryId': 7, 'directoryPath': '/data/media/movies', 'scanRoot': FOLDER}, status=202)
        session = Session(preflight_responses() + [accepted])
        result = QuiClient(config(), session).trigger(FOLDER)
        self.assertTrue(result['accepted'])
        self.assertEqual(result['status'], 'accepted')
        self.assertEqual(result['run_id'], 42)
        self.assertFalse(result['scope_changed'])
        posts = [call for call in session.calls if call['method'] == 'POST']
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]['url'], 'https://qui.example/base/api/dir-scan/webhook/scan')
        self.assertEqual(posts[0]['params'], {'instanceId': 3})
        self.assertEqual(posts[0]['json'], {'path': FOLDER})
        self.assertNotIn('apiKey', posts[0]['url'])

    def test_skip_and_noop_do_not_claim_run_or_additions(self):
        for response in (Response({'skipped': True, 'reason': 'private-error qui-secret'}), Response(status=204)):
            session = Session(preflight_responses() + [response])
            result = QuiClient(config(), session).trigger(FOLDER)
            self.assertFalse(result['accepted'])
            self.assertTrue(result['skipped'])
            self.assertIsNone(result['run_id'])
            self.assertNotIn('private-error', json.dumps(result))

    def test_trigger_requires_unchanged_reviewed_preflight_before_post(self):
        expected = QuiClient(config(), Session(preflight_responses())).preflight(FOLDER)
        for key in expected:
            changed = dict(expected)
            changed[key] = None
            session = Session(preflight_responses())
            with self.assertRaises(QuiError) as caught:
                QuiClient(config(), session).trigger(FOLDER, expected=changed)
            self.assertFalse(caught.exception.uncertain)
            self.assertTrue(all(call['method'] == 'GET' for call in session.calls))
        accepted = Response({'runId': 42, 'directoryId': 7, 'directoryPath': '/data/media/movies',
                             'scanRoot': FOLDER}, status=202)
        session = Session(preflight_responses() + [accepted])
        # Manager-specific movie metadata may be present alongside the complete fingerprint.
        self.assertTrue(QuiClient(config(), session).trigger(FOLDER, expected=dict(expected, movie_id=17))['accepted'])

    def test_changed_returned_scope_is_flagged_without_cancel_or_retry(self):
        response = Response({'runId': 42, 'directoryId': 7, 'directoryPath': '/data/media/movies',
                             'scanRoot': '/data/media/movies'}, status=202)
        session = Session(preflight_responses() + [response])
        result = QuiClient(config(), session).trigger(FOLDER)
        self.assertTrue(result['scope_changed'])
        self.assertEqual(sum(call['method'] == 'POST' for call in session.calls), 1)

    def test_timeout_server_error_bad_json_and_mismatched_receipt_are_uncertain_never_retried(self):
        failures = [requests.Timeout('https://qui.example/?apiKey=qui-secret'), Response(status=500),
                    Response(body=b'HTML qui-secret', mime='text/html', status=202),
                    Response(body=b'bad JSON', status=202), Response({'runId': 42, 'directoryId': 99}, status=202),
                    Response({'ok': True}), Response(status=302, headers={'Location': 'https://evil.example'})]
        for failure in failures:
            session = Session(preflight_responses() + [failure])
            with self.assertRaises(QuiError) as caught:
                QuiClient(config(), session).trigger(FOLDER)
            self.assertTrue(caught.exception.uncertain)
            self.assertNotIn('qui-secret', str(caught.exception))
            self.assertEqual(sum(call['method'] == 'POST' for call in session.calls), 1)

    def test_definite_upstream_rejections_are_not_uncertain(self):
        for status in (400, 401, 403, 404, 409, 429):
            session = Session(preflight_responses() + [Response(status=status, body=b'private secret')])
            with self.assertRaises(QuiError) as caught:
                QuiClient(config(), session).trigger(FOLDER)
            self.assertFalse(caught.exception.uncertain)
            self.assertNotIn('private secret', str(caught.exception))

    def test_status_and_history_preserve_real_phases_counts_and_scope_without_raw_errors(self):
        session = Session([Response({'runs': [run(status='queued', completedAt=None)]}),
                           Response([run(status='failed', errorMessage='https://tracker.example/?passkey=secret')])])
        client = QuiClient(config(), session)
        queued = client.status(7)['runs'][0]
        self.assertEqual(queued['status'], 'queued')
        self.assertEqual(queued['scan_root'], FOLDER)
        self.assertEqual(queued['matches_found'], 2)
        self.assertEqual(queued['torrents_added'], 1)
        self.assertIsNone(queued['completed_at'])
        failed = client.runs(7)[0]
        self.assertEqual(failed['status'], 'failed')
        self.assertNotIn('tracker.example', json.dumps(failed))
        self.assertNotIn('errorMessage', failed)
        self.assertEqual(session.calls[-1]['params'], {'limit': 20})

    def test_injections_are_bound_to_run_and_directory_with_safe_allowlist(self):
        item = {'id': 8, 'runId': 42, 'directoryId': 7, 'status': 'added', 'torrentName': 'Movie qui-secret',
                'searcheeName': 'Movie', 'trackerDomain': 'rocket.example', 'trackerDisplayName': 'Rocket',
                'infoHash': 'private-hash', 'savePath': '/sensitive/path', 'category': 'movies', 'tags': ['tag'],
                'linkMode': 'hardlink', 'errorMessage': 'passkey=private', 'downloadUrl': 'http://secret.example'}
        session = Session([Response([item]), Response([dict(item, runId=43)])])
        client = QuiClient(config(), session)
        result = client.run_results(7, 42)[0]
        self.assertEqual(result['status'], 'added')
        self.assertEqual(result['link_mode'], 'hardlink')
        self.assertEqual(result['tracker_domain'], 'rocket.example')
        for private in ('infoHash', 'savePath', 'downloadUrl', 'qui-secret', 'private-hash'):
            self.assertNotIn(private, json.dumps(result))
        with self.assertRaises(QuiError):
            client.run_results(7, 42)

    def test_malformed_runs_never_turn_into_completed_or_empty_success(self):
        for value in ({}, {'runs': [run(directoryId=9)]}, {'runs': [run(status='new-future-phase')]}, {'runs': [None]}):
            with self.assertRaises(QuiError):
                QuiClient(config(), Session([Response(value)])).status(7)

    def test_response_bounds_redirects_and_html_are_rejected_without_leaking_keys(self):
        values = [Response([], headers={'Content-Length': str(MAX_JSON_BYTES + 1)}),
                  Response(chunks=[b'x' * (1024 * 1024)] * 5), Response(body=b'<html>qui-secret</html>', mime='text/html'),
                  Response(status=302, headers={'Location': 'https://evil.example'}),
                  requests.ConnectionError('https://qui.example/?apiKey=qui-secret')]
        for value in values:
            session = Session([value])
            with self.assertRaises(QuiError) as caught:
                QuiClient(config(), session).instances()
            self.assertFalse(caught.exception.uncertain)
            self.assertNotIn('qui-secret', str(caught.exception))
            self.assertEqual(len(session.calls), 1)
            if isinstance(value, Response):
                self.assertTrue(value.closed)

    def test_bad_ids_and_limits_are_rejected_before_network(self):
        session = Session([])
        client = QuiClient(config(), session)
        for identity in (None, True, 0, '7', -1):
            with self.assertRaises(QuiError):
                client.status(identity)
        with self.assertRaises(QuiError):
            client.run_results(7, 42, limit=257)
        with self.assertRaises(QuiError):
            client.runs(7, limit=0)
        self.assertEqual(session.calls, [])


class QuiSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = replace(config(), data_root=self.tmp.name, movie_root=self.tmp.name, torrent_root=self.tmp.name)

    def test_optional_blank_url_and_instance_do_not_invalidate_hardlink_proofs(self):
        updated = apply_settings(self.config, {'qui_url': '', 'qui_api_key': '', 'qui_instance_id': None})
        self.assertEqual(updated.qui_api_key, 'qui-secret')
        self.assertFalse(updated.public()['qui_configured'])
        self.assertFalse(proof_changed(self.config, updated))
        updated = apply_settings(self.config, {'qui_url': 'https://new.example/qui/', 'qui_api_key': 'new-key', 'qui_instance_id': 9})
        self.assertTrue(updated.public()['qui_configured'])
        self.assertFalse(proof_changed(self.config, updated))
        self.assertEqual(public_settings(updated)['settings']['qui_instance_id'], 9)
        self.assertNotIn('new-key', json.dumps(public_settings(updated)))
        self.assertNotIn('new-key', json.dumps(updated.public()))
        restored = apply_settings(self.config, settings_values(updated), stored=True)
        self.assertEqual(restored.qui_instance_id, 9)
        self.assertEqual(restored.qui_api_key, 'new-key')

    def test_secret_clear_and_invalid_instance_ids(self):
        for identity in ('3', [], [3], True, 0, -1, 2147483648):
            with self.assertRaises(ValueError):
                apply_settings(self.config, {'qui_instance_id': identity})
        self.assertEqual(apply_settings(self.config, {'clear_qui_api_key': True}).qui_api_key, '')
        self.assertEqual(apply_settings(self.config, {'clear_qui_api_key': False, 'qui_api_key': ''}).qui_api_key, 'qui-secret')

    def test_environment_bootstrap_does_not_choose_an_instance_implicitly(self):
        with patch.dict(os.environ, {'CONFIG_DIR': self.tmp.name, 'QUI_URL': '', 'QUI_API_KEY': '', 'QUI_INSTANCE_ID': ''}):
            self.assertIsNone(Config.from_env().qui_instance_id)
            self.assertFalse(Config.from_env().public()['qui_configured'])
        with patch.dict(os.environ, {'CONFIG_DIR': self.tmp.name, 'QUI_URL': 'http://qui.example',
                                   'QUI_API_KEY': 'env-secret', 'QUI_INSTANCE_ID': '3'}):
            self.assertEqual(Config.from_env().qui_instance_id, 3)
            self.assertTrue(Config.from_env().public()['qui_configured'])
        with patch.dict(os.environ, {'QUI_INSTANCE_ID': 'wrong'}):
            with self.assertRaises(ValueError):
                Config.from_env()


if __name__ == '__main__':
    unittest.main()
