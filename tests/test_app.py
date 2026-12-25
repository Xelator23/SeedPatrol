import base64
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from linkcheck import __version__
from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.store import Store


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config = Config('http://radarr:7878', 'http://radarr:7878', 'private-radarr-key',
                             'http://qbit:8080', 'admin', 'private-qbit-password',
                             str(root), str(root), str(root), str(root))
        self.store = Store(root / 'state.sqlite3')
        self.store.register_trackers(['rocket.example', 'second.example'])
        self.headers = {'X-LinkCheck-Request': '1'}
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {
            'movies': [], 'warnings': [], 'scanned_at': 'now', 'complete': True})
        self.client = self.app.test_client()

    def tearDown(self):
        manager = self.app.extensions['linkcheck_manager']
        manager.stop()
        if manager.thread:
            manager.thread.join(timeout=3)
        self.store.close()
        self.tmp.cleanup()

    def test_api_never_exposes_credentials(self):
        result = self.client.get('/api/state')
        self.assertEqual(result.status_code, 200)
        self.assertNotIn(b'private-radarr-key', result.data)
        self.assertNotIn(b'private-qbit-password', result.data)
        self.assertEqual(result.headers['Cache-Control'], 'no-store')
        self.assertIsNone(result.json['snapshot'])

    def test_state_enriches_legacy_media_from_saved_filename_without_rescan_or_writes(self):
        filename = 'Sixty Minutes (2024) - [German DL NF][WEBDL-1080p][DV HDR10][EAC3 Atmos 5.1][h265]-ZeroTwo.mkv'
        statuses = {
            'rocket.example': dict(status='missing', reason='No local match', torrent_names=[]),
            'second.example': dict(status='linked', reason='Hardlink', torrent_names=['Sixty Minutes']),
        }
        raw = dict(movies=[dict(id=3340, title='60 Minuten', path='/data/media/movies/' + filename,
                               media_info=None, media_info_sources=None, statuses=statuses)],
                   scanned_at='2026-12-09T16:28:17+01:00', complete=True,
                   warnings=['Existing scan warning'], tracker_counts={'rocket.example': 0, 'second.example': 1})
        self.store.set_snapshot(raw)
        changes_before = self.store.db.total_changes
        manager = self.app.extensions['linkcheck_manager']
        # Config.public already checks mount directories; isolate that existing
        # behavior so this regression rejects any media I/O from enrichment.
        public_config = self.config.public()
        with patch.object(manager, 'start', side_effect=AssertionError('No scan on read')), \
                patch.object(manager, 'scanner', side_effect=AssertionError('No scanner on read')), \
                patch.object(self.store, 'set_snapshot', side_effect=AssertionError('No snapshot write on read')), \
                patch('linkcheck.clients.RadarrClient.movies', side_effect=AssertionError('No Radarr request on read')), \
                patch('linkcheck.clients.QbitClient.torrents', side_effect=AssertionError('No qBittorrent request on read')), \
                patch.object(Config, 'public', return_value=public_config), \
                patch('pathlib.Path.stat', side_effect=AssertionError('No file inspection on read')), \
                patch('pathlib.Path.open', side_effect=AssertionError('No media read on read')):
            response = self.client.get('/api/state')
        self.assertEqual(response.status_code, 200)
        snapshot = response.json['snapshot']
        info = snapshot['movies'][0]['media_info']
        self.assertEqual(info, {'resolution': '1080p', 'video_codec': 'HEVC',
                               'dynamic_range': 'Dolby Vision / HDR10',
                               'audio_codec': 'EAC3 Atmos', 'audio_channels': '5.1'})
        self.assertEqual(snapshot['movies'][0]['media_info_sources'], dict.fromkeys(info, 'filename'))
        self.assertEqual(snapshot['movies'][0]['statuses'], statuses)
        for field in ('scanned_at', 'complete', 'warnings', 'tracker_counts'):
            self.assertEqual(snapshot[field], raw[field])
        self.assertEqual(self.store.db.total_changes, changes_before)
        self.assertEqual(self.store.snapshot(), raw)
        self.assertFalse(response.json['scan']['running'])
        self.assertEqual(self.client.get('/api/state').json['snapshot'], snapshot)

    def test_state_preserves_existing_radarr_media_and_filename_provenance(self):
        filename = '/data/media/movies/Film (2024) [1080p][DV HDR10][EAC3 Atmos 5.1][h265].mkv'
        measured = {'resolution': '4K', 'video_codec': 'AV1', 'dynamic_range': 'SDR',
                    'audio_codec': 'TrueHD', 'audio_channels': '7.1'}
        partial = {'resolution': '1920×804', 'video_codec': 'AVC', 'dynamic_range': '',
                   'audio_codec': '', 'audio_channels': ''}
        prior_sources = {'resolution': 'radarr', 'video_codec': 'filename'}
        raw = dict(movies=[dict(id=1, path=filename, media_info=measured),
                           dict(id=2, path=filename, media_info=partial, media_info_sources=prior_sources)])
        self.store.set_snapshot(raw)
        movies = self.client.get('/api/state').json['snapshot']['movies']
        self.assertEqual(movies[0]['media_info'], measured)
        self.assertEqual(movies[0]['media_info_sources'], dict.fromkeys(measured, 'radarr'))
        self.assertEqual(movies[1]['media_info'], dict(partial, dynamic_range='Dolby Vision / HDR10',
                                                    audio_codec='EAC3 Atmos', audio_channels='5.1'))
        self.assertEqual(movies[1]['media_info_sources'], dict(prior_sources, dynamic_range='filename',
                                                            audio_codec='filename', audio_channels='filename'))
        self.assertEqual(self.store.snapshot(), raw)

    def test_state_missing_or_malformed_media_stays_empty_without_filename_tags(self):
        raw = dict(movies=[dict(id=1, title='HDR10 Atmos 1080p',
                               path='/data/media/movies/Dolby.Vision/Plain.mkv', media_info='HDR'),
                           dict(id=2, path=None, media_info=[], media_info_sources='filename'),
                           dict(id=3)])
        self.store.set_snapshot(raw)
        response = self.client.get('/api/state')
        self.assertEqual(response.status_code, 200)
        blank = dict.fromkeys(('resolution', 'video_codec', 'dynamic_range', 'audio_codec', 'audio_channels'), '')
        for movie in response.json['snapshot']['movies']:
            self.assertEqual(movie['media_info'], blank)
            self.assertEqual(movie['media_info_sources'], blank)
        self.assertEqual(self.store.snapshot(), raw)

    def test_removal_persists_through_rediscovery_and_restore_not_selected(self):
        self.client.put('/api/preferences', json={'selected_trackers': ['rocket.example'],
                        'missing_mode': 'any'}, headers=self.headers)
        response = self.client.patch('/api/trackers/rocket.example', json={'ignored': True}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.store.register_trackers(['rocket.example'])
        self.assertTrue(next(t for t in self.store.list_trackers() if t['id'] == 'rocket.example')['ignored'])
        self.assertEqual(self.store.preferences()['selected_trackers'], [])
        self.client.patch('/api/trackers/rocket.example', json={'ignored': False}, headers=self.headers)
        self.assertEqual(self.store.preferences()['selected_trackers'], [])
        second = Store(Path(self.tmp.name) / 'state.sqlite3')
        try:
            self.assertEqual(second.preferences()['selected_trackers'], [])
        finally:
            second.close()

    def test_cross_origin_and_missing_csrf_header_rejected(self):
        self.assertEqual(self.client.post('/api/scan', json={}).status_code, 403)
        headers = dict(self.headers, Origin='http://elsewhere.example')
        self.assertEqual(self.client.post('/api/scan', json={}, headers=headers).status_code, 403)
        self.assertEqual(self.client.post('/api/scan', json={}, headers=dict(self.headers, Origin='http://[')).status_code, 403)

    def test_invalid_settings_rejected(self):
        self.assertEqual(self.client.put('/api/preferences', json={'selected_trackers': 'rocket',
                         'missing_mode': 'any'}, headers=self.headers).status_code, 400)
        self.assertEqual(self.client.patch('/api/trackers/rocket.example', json={'ignored': 'false'},
                         headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post('/api/scan', json={'deep': 'yes'}, headers=self.headers).status_code, 400)

    def test_scan_busy_and_cancel_preserves_last_snapshot(self):
        entered = threading.Event()
        def wait_scan(config, store, progress, cancel, deep=False):
            entered.set()
            cancel.wait(2)
            return dict(movies=[], cancelled=True, complete=False)
        self.app.extensions['linkcheck_manager'].scanner = wait_scan
        previous = dict(movies=[dict(id=123)], complete=True)
        self.store.set_snapshot(previous)
        self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 202)
        self.assertTrue(entered.wait(1))
        self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 409)
        self.assertEqual(self.client.patch('/api/trackers/rocket.example', json={'name': 'Rocket'},
                         headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post('/api/trackers/merge', json={'target_id': 'rocket.example',
                         'source_ids': ['second.example']}, headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post('/api/trackers/rocket.example/split', json={},
                         headers=self.headers).status_code, 409)
        self.client.post('/api/scan/cancel', json={}, headers=self.headers)
        self.app.extensions['linkcheck_manager'].thread.join(2)
        self.assertEqual(self.store.snapshot(), previous)

    @staticmethod
    def _single_scan_fixture():
        return dict(movies=[
            dict(id=123, title='Dune: Part Two', path='/data/media/movies/Dune.mkv',
                 size=100, quality='1080p', custom_saved_field='retain', statuses={
                     'rocket.example': dict(status='candidate', reason='Same size', torrent_names=['Dune'])}),
            dict(id=456, title='Arrival', path='/data/media/movies/Arrival.mkv', statuses={
                'rocket.example': dict(status='linked', reason='Hardlink', torrent_names=['Arrival'])}),
        ], scanned_at='2026-12-09T12:00:00+00:00', complete=False, deep=False,
            library_count=4, excluded_no_file=2, tracker_counts={'rocket.example': 2},
            tracker_torrents={'rocket.example': ['hash-a', 'hash-b']},
            warnings=['Existing library warning'])

    @staticmethod
    def _single_scan_result():
        return dict(partial=True, movie_id=123, movies=[dict(id=123, title='Dune: Part Two',
            size=100, media_info={'video_codec': 'HEVC'}, statuses={
                'rocket.example': dict(status='copy', reason='SHA confirmed', torrent_names=['Dune'])})],
            scanned_at='2026-12-09T15:00:00+00:00', complete=True, deep=True,
            library_count=1, excluded_no_file=0, tracker_counts={'rocket.example': 999},
            tracker_torrents={'rocket.example': ['different-inventory']}, warnings=[])

    def test_single_movie_sha_updates_only_target_and_keeps_full_scan_context(self):
        previous, result = self._single_scan_fixture(), self._single_scan_result()
        result['warnings'] = ['New scoped warning', 'New scoped warning', 'Existing library warning']
        self.store.set_snapshot(previous)
        entered, release = threading.Event(), threading.Event()
        seen = []

        def targeted_scan(config, store, progress, cancel, deep=False, movie_id=None):
            seen.append((deep, movie_id))
            progress(dict(phase='hashing', detail='Datei wird gelesen', current=1, total=1))
            entered.set()
            release.wait(3)
            return result

        manager = self.app.extensions['linkcheck_manager']
        manager.scanner = targeted_scan
        try:
            started = self.client.post('/api/scan', json=dict(deep=True, movie_id=123), headers=self.headers)
            self.assertEqual(started.status_code, 202)
            self.assertTrue(entered.wait(1))
            scan_state = self.client.get('/api/state').json['scan']
            self.assertTrue(scan_state['running'])
            self.assertEqual(scan_state['movie_id'], 123)
            self.assertIn('Dune: Part Two', scan_state['detail'])
        finally:
            release.set()
            if manager.thread:
                manager.thread.join(3)
        self.assertFalse(manager.thread.is_alive())
        self.assertEqual(seen, [(True, 123)])
        merged = self.store.snapshot()
        self.assertEqual(merged['movies'][1], previous['movies'][1])
        expected_movie = dict(previous['movies'][0], **result['movies'][0], sha_scanned_at=result['scanned_at'])
        self.assertEqual(merged['movies'][0], expected_movie)
        for key in previous.keys() - {'movies', 'warnings'}:
            self.assertEqual(merged[key], previous[key], key)
        self.assertEqual(merged['warnings'], ['Existing library warning', 'SHA-Prüfung Dune: Part Two: New scoped warning'])
        self.assertNotIn('partial', merged)
        self.assertNotIn('sha_scanned_at', result['movies'][0])
        self.assertEqual(manager.status()['phase'], 'complete')
        self.assertFalse(manager.status()['running'])
        self.assertIn('Dune: Part Two', manager.status()['detail'])
        # Rechecking the same film must not accumulate identical scoped warnings.
        self.assertEqual(self.client.post('/api/scan', json=dict(deep=True, movie_id=123),
                                         headers=self.headers).status_code, 202)
        manager.thread.join(3)
        self.assertEqual(self.store.snapshot()['warnings'], merged['warnings'])

    def test_incomplete_single_movie_sha_does_not_claim_complete_library(self):
        previous, result = self._single_scan_fixture(), self._single_scan_result()
        previous['complete'] = True
        result['complete'] = False
        result['warnings'] = ['Tracker metadata unavailable']
        result['movies'][0]['statuses']['rocket.example'] = dict(status='unknown', reason='Incomplete evidence')
        self.store.set_snapshot(previous)
        manager = self.app.extensions['linkcheck_manager']
        manager.scanner = lambda *args, **kwargs: result
        self.assertEqual(self.client.post('/api/scan', json=dict(deep=True, movie_id=123),
                                         headers=self.headers).status_code, 202)
        manager.thread.join(3)
        merged = self.store.snapshot()
        self.assertFalse(merged['complete'])
        self.assertEqual(merged['scanned_at'], previous['scanned_at'])
        self.assertEqual(merged['movies'][1], previous['movies'][1])
        self.assertEqual(merged['movies'][0]['statuses']['rocket.example']['status'], 'unknown')
        self.assertIn('SHA-Prüfung Dune: Part Two: Tracker metadata unavailable', merged['warnings'])

    def test_single_movie_sha_failure_or_ambiguous_result_preserves_snapshot(self):
        previous, valid = self._single_scan_fixture(), self._single_scan_result()
        self.store.set_snapshot(previous)
        manager = self.app.extensions['linkcheck_manager']
        invalid_results = [
            ClientError('Target file unavailable'),
            dict(valid, movies=[]),
            dict(valid, movies=[dict(id=456)]),
            dict(valid, movies=valid['movies'] + [dict(id=456)]),
            dict(valid, movie_id=456),
            dict(valid, partial=False),
            dict(valid, scanned_at=None),
        ]
        for result in invalid_results:
            with self.subTest(result=result):
                def scanner(*args, **kwargs):
                    if isinstance(result, Exception):
                        raise result
                    return result
                manager.scanner = scanner
                self.assertEqual(self.client.post('/api/scan', json=dict(deep=True, movie_id=123),
                                                 headers=self.headers).status_code, 202)
                manager.thread.join(3)
                self.assertFalse(manager.thread.is_alive())
                self.assertEqual(manager.status()['phase'], 'error')
                self.assertTrue(manager.status()['error'])
                self.assertEqual(self.store.snapshot(), previous)

    def test_single_movie_sha_cancel_and_busy_leave_previous_snapshot_untouched(self):
        previous, result = self._single_scan_fixture(), self._single_scan_result()
        self.store.set_snapshot(previous)
        entered = threading.Event()
        manager = self.app.extensions['linkcheck_manager']

        def wait_for_cancel(config, store, progress, cancel, deep=False, movie_id=None):
            entered.set()
            cancel.wait(3)
            # Even a complete scanner result must not commit after cancellation.
            return result

        manager.scanner = wait_for_cancel
        self.assertEqual(self.client.post('/api/scan', json=dict(deep=True, movie_id=123),
                                         headers=self.headers).status_code, 202)
        self.assertTrue(entered.wait(1))
        for payload in ({}, {'deep': True}, {'deep': True, 'movie_id': 456}):
            self.assertEqual(self.client.post('/api/scan', json=payload, headers=self.headers).status_code, 409)
        cancelled = self.client.post('/api/scan/cancel', json={}, headers=self.headers)
        self.assertEqual(cancelled.status_code, 200)
        self.assertTrue(cancelled.json['cancel_requested'])
        manager.thread.join(3)
        self.assertEqual(manager.status()['phase'], 'cancelled')
        self.assertEqual(manager.status()['movie_id'], 123)
        self.assertEqual(self.store.snapshot(), previous)

    def test_single_movie_sha_validates_target_without_starting_scan(self):
        previous = self._single_scan_fixture()
        self.store.set_snapshot(previous)
        invalid = [dict(deep=True, movie_id=value) for value in (True, False, 0, -1, 123.0, '123', None, [], {})]
        invalid += [dict(movie_id=123), dict(deep=False, movie_id=123),
                    dict(deep='true', movie_id=123), dict(deep=True, movieId=123)]
        manager = self.app.extensions['linkcheck_manager']
        with patch.object(manager, 'scanner', side_effect=AssertionError('Invalid request must not scan')):
            for payload in invalid:
                with self.subTest(payload=payload):
                    self.assertEqual(self.client.post('/api/scan', json=payload, headers=self.headers).status_code, 400)
            self.assertEqual(self.client.post('/api/scan', json=dict(deep=True, movie_id=999),
                                             headers=self.headers).status_code, 404)
            self.assertEqual(self.store.snapshot(), previous)
            self.store.set_snapshot(None)
            self.assertEqual(self.client.post('/api/scan', json=dict(deep=True, movie_id=123),
                                             headers=self.headers).status_code, 404)
        self.assertIsNone(manager.thread)
        self.assertFalse(manager.status()['running'])

    def test_global_scan_keeps_original_scanner_call_contract_and_replaces_snapshot(self):
        previous = self._single_scan_fixture()
        self.store.set_snapshot(previous)
        result = dict(movies=[dict(id=999)], complete=True, scanned_at='new', deep=True)
        seen = []
        def original_scanner(config, store, progress, cancel, deep=False):
            seen.append(deep)
            return result
        manager = self.app.extensions['linkcheck_manager']
        manager.scanner = original_scanner
        self.assertEqual(self.client.post('/api/scan', json=dict(deep=True), headers=self.headers).status_code, 202)
        manager.thread.join(3)
        self.assertEqual(seen, [True])
        self.assertEqual(self.store.snapshot(), result)
        self.assertIsNone(manager.status()['movie_id'])

    def test_cancel_after_commit_before_worker_cleanup_is_not_accepted(self):
        result = dict(movies=[], complete=True, scanned_at='new')
        manager = self.app.extensions['linkcheck_manager']
        manager.scanner = lambda *args, **kwargs: result
        report_progress = manager.progress
        terminal_cancellations = []

        def cancel_at_completion(data):
            report_progress(data)
            if data.get('phase') == 'complete':
                # The result is committed but _run's finally has not run yet.
                self.assertTrue(manager.status()['running'])
                manager.stop()
                terminal_cancellations.append(manager.status()['cancel_requested'])

        manager.progress = cancel_at_completion
        self.assertEqual(self.client.post('/api/scan', json={}, headers=self.headers).status_code, 202)
        manager.thread.join(3)
        self.assertEqual(terminal_cancellations, [False])
        self.assertFalse(manager.cancel.is_set())
        self.assertEqual(manager.status()['phase'], 'complete')
        self.assertEqual(self.store.snapshot(), result)

    def test_tracker_group_api_projects_existing_results_and_deduplicates_counts(self):
        raw = dict(movies=[dict(id=123, statuses={
            'rocket.example': dict(status='missing', reason='No local match', torrent_names=[]),
            'second.example': dict(status='linked', reason='Hardlink', torrent_names=['Film']),
        })], tracker_counts={'rocket.example': 2, 'second.example': 2},
            tracker_torrents={'rocket.example': ['both', 'one'], 'second.example': ['both', 'two']},
            complete=True)
        self.store.set_snapshot(raw)
        self.store.set_preferences(['second.example'], 'any')
        renamed = self.client.patch('/api/trackers/rocket.example', json={'name': 'Mein Tracker'}, headers=self.headers)
        self.assertEqual(renamed.status_code, 200)
        merged = self.client.post('/api/trackers/merge', json={'target_id': 'rocket.example',
                                  'source_ids': ['second.example']}, headers=self.headers)
        self.assertEqual(merged.status_code, 200)
        self.assertEqual(merged.json['preferences']['selected_trackers'], ['rocket.example'])
        self.assertEqual(len(merged.json['trackers']), 1)
        self.assertEqual(merged.json['trackers'][0]['name'], 'Mein Tracker')
        self.assertEqual(set(merged.json['trackers'][0]['hosts']), {'rocket.example', 'second.example'})
        projected = self.client.get('/api/state').json['snapshot']
        self.assertEqual(projected['tracker_counts']['rocket.example'], 3)
        self.assertEqual(projected['movies'][0]['statuses']['rocket.example']['status'], 'linked')
        self.assertNotIn('tracker_torrents', projected)
        self.assertEqual(self.store.snapshot(), raw)
        split = self.client.post('/api/trackers/rocket.example/split', json={}, headers=self.headers)
        self.assertEqual(split.status_code, 200)
        self.assertEqual(len(split.json['trackers']), 2)
        self.assertEqual(split.json['preferences']['selected_trackers'], ['rocket.example'])

    def test_tracker_group_api_rejects_invalid_or_untrusted_changes(self):
        payload = {'target_id': 'rocket.example', 'source_ids': ['second.example']}
        self.assertEqual(self.client.post('/api/trackers/merge', json=payload).status_code, 403)
        before = self.store.list_trackers()
        invalid = [None, {}, {'target_id': 'rocket.example', 'source_ids': []},
                   {'target_id': 'rocket.example', 'source_ids': 'second.example'},
                   {'target_id': 'rocket.example', 'source_ids': [1]},
                   {'target_id': 'rocket.example', 'source_ids': ['rocket.example']},
                   {'target_id': 'rocket.example', 'source_ids': ['second.example', 'second.example']}]
        for value in invalid:
            result = self.client.post('/api/trackers/merge', json=value, headers=self.headers)
            self.assertIn(result.status_code, (400, 415))
            self.assertEqual(self.store.list_trackers(), before)
        missing = dict(target_id='rocket.example', source_ids=['second.example', 'missing.example'])
        self.assertEqual(self.client.post('/api/trackers/merge', json=missing, headers=self.headers).status_code, 404)
        self.assertEqual(self.store.list_trackers(), before)
        self.assertEqual(self.client.post('/api/trackers/rocket.example/split', json={}, headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post('/api/trackers/rocket.example/split', json={'unexpected': True},
                         headers=self.headers).status_code, 400)

    def test_orbit_loads_without_a_saved_appearance_or_theme_picker(self):
        with self.client.get('/') as page:
            html = page.get_data(as_text=True)
        self.assertIn('href="/static/orbit.css"', html)
        self.assertIn('src="/static/orbit-logo.png"', html)
        self.assertNotIn('appearance.js', html)
        self.assertNotIn('themes.css', html)
        self.assertNotIn('settings-appearance', html)
        for panel in ('connections', 'paths', 'vault'):
            self.assertIn(f'aria-controls="settings-{panel}"', html)
            self.assertIn(f'id="settings-{panel}"', html)
        with self.client.get('/static/orbit.css') as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'orbit-himmel.png', response.data)
            self.assertNotIn(b'[data-theme', response.data)
        for image in ('orbit-logo.png', 'orbit-himmel.png'):
            with self.subTest(image=image), self.client.get('/static/' + image) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, 'image/png')

    def test_optional_login_and_healthcheck(self):
        protected = create_app(replace(self.config, app_password='local-password'), self.store,
                               scanner=lambda *a, **k: {})
        client = protected.test_client()
        challenge = client.get('/api/state')
        self.assertEqual(challenge.status_code, 401)
        self.assertEqual(challenge.headers['WWW-Authenticate'], 'Basic realm="SeedPatrol"')
        self.assertEqual(client.get('/healthz').get_json(), {'status': 'ok', 'version': __version__})
        with client.get('/icon.png') as icon:
            self.assertEqual(icon.status_code, 200)
            self.assertEqual(icon.mimetype, 'image/png')
            self.assertTrue(icon.data.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertEqual(client.get('/static/banner.png').status_code, 401)
        self.assertEqual(client.get('/api/posters/123').status_code, 401)
        auth = base64.b64encode(b'linkcheck:local-password').decode()
        self.assertEqual(client.get('/api/state', headers={'Authorization': 'Basic ' + auth}).status_code, 200)

    def test_poster_proxy_uses_authenticated_radarr_api_and_returns_image(self):
        png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')
        seen = []

        class RadarrHandler(BaseHTTPRequestHandler):
            def do_GET(handler):
                seen.append((handler.path, handler.headers.get('X-Api-Key')))
                if handler.headers.get('X-Api-Key') != 'private-radarr-key':
                    handler.send_response(401)
                    handler.end_headers()
                    return
                if handler.path == '/radarr/api/v3/mediacover/123/poster.jpg':
                    handler.send_response(200)
                    handler.send_header('Content-Type', 'image/png')
                    handler.end_headers()
                    handler.wfile.write(png)
                elif handler.path == '/radarr/api/v3/mediacover/124/poster.jpg':
                    handler.send_response(200)
                    handler.send_header('Content-Type', 'text/html')
                    handler.end_headers()
                    handler.wfile.write(b'<html>Login</html>')
                else:
                    handler.send_response(302)
                    handler.send_header('Location', '/login')
                    handler.end_headers()

            def log_message(handler, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), RadarrHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            config = replace(self.config, radarr_url=f'http://127.0.0.1:{server.server_port}/radarr')
            client = create_app(config, self.store, scanner=lambda *a, **k: {}).test_client()
            self.store.set_snapshot(dict(movies=[dict(id=i) for i in (123, 124, 125)]))
            result = client.get('/api/posters/123')
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.data, png)
            self.assertEqual(result.mimetype, 'image/png')
            self.assertEqual(result.headers['Cache-Control'], 'private, max-age=3600')
            self.assertEqual(seen, [('/radarr/api/v3/mediacover/123/poster.jpg', 'private-radarr-key')])
            self.assertNotIn(b'private-radarr-key', result.data)
            self.assertEqual(client.get('/api/posters/999').status_code, 404)
            self.assertEqual(len(seen), 1)
            for ident in (124, 125):
                failure = client.get(f'/api/posters/{ident}')
                self.assertEqual(failure.status_code, 404)
                self.assertEqual(failure.headers['Cache-Control'], 'no-store')
                self.assertEqual(failure.data, b'')
            self.assertEqual(len(seen), 3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
