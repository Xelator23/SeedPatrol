from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.store import Store


class QuiSearchApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = Store(root / 'state.sqlite3')
        self.config = Config('http://radarr.example', 'http://radarr.example', 'secret-radarr',
                             'http://qbit.example', '', '', str(root), str(root / 'movies'),
                             str(root / 'torrents'), str(root), qui_url='http://qui.example',
                             qui_api_key='secret-qui', qui_instance_id=3, repair_enabled=True)
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {})
        self.client = self.app.test_client()
        self.search = self.app.extensions['linkcheck_qui_search']
        self.imports = self.app.extensions['linkcheck_imports']
        self.worker = self.app.extensions['linkcheck_manager']
        self.headers = {'X-LinkCheck-Request': '1'}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def post(self, action, payload):
        return self.client.post('/api/qui/search/' + action, json=payload, headers=self.headers)

    def test_preview_keeps_exact_film_and_tracker_scope_without_directory_scan(self):
        with patch.object(self.search, 'preview', return_value={'preview_id': 'p', 'total': 2}) as call, \
                patch.object(self.app.extensions['linkcheck_qui'], 'preview') as legacy:
            response = self.post('preview', {'movie_ids': [3, 1], 'tracker_ids': ['qui:4', 'rocket.example']})
        self.assertEqual(response.status_code, 200)
        call.assert_called_once_with([3, 1], ['qui:4', 'rocket.example'])
        legacy.assert_not_called()

    def test_unscoped_or_malformed_preview_is_rejected_before_io(self):
        invalid = [{}, [], {'movie_ids': [1]}, {'movie_ids': [1], 'tracker_ids': []},
                   {'movie_ids': [], 'tracker_ids': ['a']}, {'movie_ids': [True], 'tracker_ids': ['a']},
                   {'movie_ids': [1, 1], 'tracker_ids': ['a']}, {'movie_ids': [1], 'tracker_ids': ['a', 'a']},
                   {'movie_ids': [1], 'tracker_ids': [True]}, {'movie_ids': [1], 'tracker_ids': [{}]},
                   {'movie_ids': [1], 'tracker_ids': ['a\n']},
                   {'movie_ids': [1], 'tracker_ids': ['a'], 'indexer_ids': [4]}]
        with patch.object(self.search, 'preview') as call:
            for body in invalid:
                with self.subTest(body=body):
                    self.assertEqual(self.post('preview', body).status_code, 400)
            call.assert_not_called()

    def test_start_stop_and_mapping_routes_keep_their_explicit_ids(self):
        cases = [('start', 'start', {'preview_id': 'p-1'}, ('p-1',), 202),
                 ('stop', 'stop', {'job_id': 'j_2'}, ('j_2',), 200),
                 ('mappings', 'save_mappings', {'mappings': {'qui:7': [8]}}, ({'qui:7': [8]},), 200)]
        for action, method, data, args, code in cases:
            with self.subTest(action=action), patch.object(self.search, method, return_value={'ok': True}) as call:
                self.assertEqual(self.post(action, data).status_code, code)
                call.assert_called_once_with(*args)
        for action, data in [('start', {}), ('stop', {}), ('start', {'preview_id': '../other'}),
                             ('mappings', {'mappings': []}), ('stop', {'job_id': 'a', 'all': True})]:
            self.assertEqual(self.post(action, data).status_code, 400)

    def test_read_only_status_and_indexer_catalog(self):
        for route, method in [('', 'status'), ('/indexers', 'indexers')]:
            with patch.object(self.search, method, return_value={'example': True}) as call:
                response = self.client.get('/api/qui/search' + route)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                call.assert_called_once_with()

    def test_search_configuration_does_not_require_legacy_directory_scan_access(self):
        with patch('linkcheck.app.QuiClient') as client:
            client.return_value.instances.return_value = [{'id': 3, 'name': 'Example'}]
            client.return_value.directories.side_effect = ClientError('No Dir Scan rights')
            response = self.client.post('/api/qui/test', json={}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['directories'], [])
        self.assertIn('Such-Indexer', response.json['message'])

    def test_cross_origin_and_missing_request_header_cannot_start_search(self):
        with patch.object(self.search, 'start') as call:
            self.assertEqual(self.client.post('/api/qui/search/start', json={'preview_id': 'p'}).status_code, 403)
            self.assertEqual(self.client.post('/api/qui/search/start', json={'preview_id': 'p'},
                headers={**self.headers, 'Origin': 'http://outside.example'}).status_code, 403)
            call.assert_not_called()

    @patch('linkcheck.srrdb.lookup_nfos')
    def test_srrdb_uses_only_the_selected_current_or_archived_release(self, lookup):
        film = dict(id='film', title='Film 2024 1080p-GROUP',
                    verification=dict(status='mismatch', nfo_conflict='confirmed'))
        episode = dict(id='episode', title='Serie.S01E01.720p-GROUP',
                       verification=dict(status='unverifiable', nfo_conflict='probable'))
        job = dict(job_id='job', movies=[dict(candidates=[episode]), dict(candidates=[film])])
        report = dict(candidates=[film, episode], status='partial')
        event_id = self.store.append_history(dict(kind='qui', status='error', library='sonarr',
                                                details=dict(qui_search_result=report)))
        lookup.return_value = dict(release='Film.2024.1080p-GROUP', files=[])
        with patch.object(self.search, 'status', return_value=job) as status:
            response = self.post('srrdb', dict(job_id='job', candidate_id='film'))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json, lookup.return_value)
            lookup.assert_called_once_with(film['title'])
            lookup.reset_mock()
            response = self.post('srrdb', dict(history_id=event_id, position=1))
            self.assertEqual(response.status_code, 200)
            lookup.assert_called_once_with(episode['title'])
            status.assert_called_once_with()
        self.assertEqual(self.store.get_history(event_id)['details']['qui_search_result']['candidates'][1]
                         ['verification']['nfo_conflict'], 'probable')

    @patch('linkcheck.srrdb.lookup_nfos')
    def test_srrdb_prefers_the_torrent_name_and_allows_a_one_off_correction_for_old_results(self, lookup):
        title = 'Nebel am 13. Teil VIII - Der Leuchtturm 1989 UNCUT GERMAN DL 1080p BluRay DTS 2.0 x264-DEMOHD'
        original = 'Nebel.Am.13.Teil.8.Der.Leuchtturm.GERMAN.1989.UNCUT.DL.1080p.BluRay.x264-DEMOHD'
        row = dict(id='ref', title=title, verification=dict(status='unverifiable', nfo_conflict='probable',
                                                           srrdb_release=original))
        job = dict(job_id='job', movies=[dict(candidates=[row])])
        report = dict(candidates=[row], status='completed')
        event_id = self.store.append_history(dict(kind='qui', status='success', library='radarr',
                                                details=dict(qui_search_result=report)))
        current = dict(job_id='job', candidate_id='ref')
        lookup.return_value = dict(release=original, files=[])
        with patch.object(self.search, 'status', return_value=job):
            for body in (current, dict(history_id=event_id, position=0)):
                self.assertEqual(self.post('srrdb', body).status_code, 200)
                lookup.assert_called_once_with(original)
                lookup.reset_mock()
            del row['verification']['srrdb_release']
            self.assertEqual(self.post('srrdb', dict(current, release=original)).status_code, 200)
            lookup.assert_called_once_with(original)
            self.assertEqual(row['title'], title)
            self.assertNotIn('srrdb_release', row['verification'])

    @patch('linkcheck.srrdb.lookup_nfos')
    def test_srrdb_correction_must_be_a_safe_release_in_the_selected_group(self, lookup):
        row = dict(id='ref', title='Film 1989-DEMOHD',
                   verification=dict(status='unverifiable', nfo_conflict='probable'))
        job = dict(job_id='job', movies=[dict(candidates=[row])])
        with patch.object(self.search, 'status', return_value=job):
            for name in ('Film.1989-OTHER', 'https://example.org/Film.1989-DEMOHD', 'Film.1989.passkey-DEMOHD'):
                with self.subTest(name=name):
                    body = dict(job_id='job', candidate_id='ref', release=name)
                    self.assertEqual(self.post('srrdb', body).status_code, 409)
            row['verification'] = dict(status='matched')
            body = dict(job_id='job', candidate_id='ref', release='Film.1989-DEMOHD')
            self.assertEqual(self.post('srrdb', body).status_code, 409)
        lookup.assert_not_called()

    @patch('linkcheck.srrdb.lookup_nfos')
    def test_srrdb_rejects_malformed_and_untrusted_selectors_before_resolution(self, lookup):
        current = dict(job_id='job', candidate_id='result')
        archive = dict(history_id=1, position=0)
        invalid = [[], {}, dict(**current, **archive), dict(current, title='Chosen.2024-GROUP'),
                   dict(archive, url='https://outside.example'), dict(current, candidate_id='../wrong'),
                   dict(current, job_id=True), dict(current, candidate_id=3),
                   dict(archive, history_id=True), dict(archive, history_id=0), dict(archive, history_id=1 << 63),
                   dict(archive, position=False), dict(archive, position=-1), dict(archive, position=100),
                   dict(archive, position='0'), dict(archive, position=0.0)]
        invalid.extend(dict(current, release=value) for value in (None, '', True, 'x' * 256, []))
        with patch.object(self.search, 'status') as status, patch.object(self.store, 'get_history') as history:
            for body in invalid:
                with self.subTest(body=body):
                    self.assertEqual(self.post('srrdb', body).status_code, 400)
            self.assertEqual(self.post('srrdb?title=override', current).status_code, 400)
            self.assertEqual(self.client.post('/api/qui/search/srrdb', json=current).status_code, 403)
            self.assertEqual(self.client.post('/api/qui/search/srrdb', json=current,
                headers={**self.headers, 'Origin': 'http://outside.example'}).status_code, 403)
            history.assert_not_called()
            status.assert_not_called()
        lookup.assert_not_called()

    @patch('linkcheck.srrdb.lookup_nfos')
    def test_srrdb_rejects_expired_duplicate_and_unverified_results(self, lookup):
        row = dict(id='candidate', title='Film.2024-GROUP',
                   verification=dict(status='mismatch', nfo_conflict='confirmed'))
        payload = dict(job_id='job', candidate_id='candidate')
        with patch.object(self.search, 'status') as status:
            for identity, rows in (('other', [row]), ('job', []), ('job', [row, row])):
                status.return_value = dict(job_id=identity, movies=[dict(candidates=rows)])
                self.assertEqual(self.post('srrdb', payload).status_code, 404)
            for verdict in (None, dict(status='matched', nfo_conflict='confirmed'),
                            dict(status='mismatch'), dict(status='checking', nfo_conflict='probable'),
                            dict(status='unverifiable', nfo_conflict='maybe'),
                            dict(status='unverifiable', nfo_conflict='probable', missing_nfo_count=1)):
                status.return_value = dict(job_id='job', movies=[dict(candidates=[dict(row, verification=verdict)])])
                self.assertEqual(self.post('srrdb', payload).status_code, 409)
        with patch.object(self.store, 'get_history') as history:
            for event in (None, dict(kind='scan'), dict(kind='qui', details={}),
                          dict(kind='qui', details=dict(qui_search_result=dict(candidates=[row])))):
                history.return_value = event
                self.assertEqual(self.post('srrdb', dict(history_id=5, position=1)).status_code, 404)
        lookup.assert_not_called()

    def test_srrdb_replace_passes_the_exact_selection_and_preserves_write_guards(self):
        body = dict(job_id='job-1', candidate_id='result_2', release='Film.1989.1080p-DEMOHD',
                    filename='demo-nebel08-1080.nfo', size=7638, crc='1234ABCD')
        with patch.object(self.search, 'replace_nfo', create=True, return_value={'started': True}) as start:
            response = self.post('srrdb/replace', body)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json, {'started': True})
            start.assert_called_once_with(**body)
            for error, code in ((PermissionError('gesperrt'), 403), (ClientError('Hardlink'), 409)):
                start.side_effect = error
                self.assertEqual(self.post('srrdb/replace', body).status_code, code)

    def test_srrdb_replace_rejects_foreign_paths_archived_results_and_malformed_requests_before_io(self):
        file = dict(release='Film.1989-GROUP', filename='film.nfo', size=7638, crc='1234ABCD')
        current = dict(file, job_id='job', candidate_id='result')
        invalid = [[], {}, dict(file, history_id=1, position=0), dict(current, history_id=1),
                   dict(current, path='/data/film.nfo'), dict(current, url='https://outside.example/film.nfo'),
                   dict(current, candidate_id='../other'), dict(current, job_id=True), dict(current, release=''),
                   dict(current, release='x' * 256), dict(current, release=None)]
        invalid.extend(dict(current, filename=name) for name in ('../film.nfo', '/tmp/film.nfo', r'..\film.nfo', 'film.mkv'))
        invalid.extend(dict(current, size=size) for size in (True, 0, -1, 1.5, '7638', 1024**2 + 1))
        invalid.extend(dict(current, crc=crc) for crc in (None, 12345678, '1234567', '123456789', 'XXXXC03F'))
        with patch.object(self.search, 'replace_nfo', create=True) as start:
            for body in invalid:
                with self.subTest(body=body):
                    self.assertEqual(self.post('srrdb/replace', body).status_code, 400)
            self.assertEqual(self.post('srrdb/replace?path=other', current).status_code, 400)
            url = '/api/qui/search/srrdb/replace'
            self.assertEqual(self.client.post(url, json=current).status_code, 403)
            self.assertEqual(self.client.post(url, json=current,
                headers={**self.headers, 'Origin': 'http://outside.example'}).status_code, 403)
            start.assert_not_called()

    def test_import_only_prepares_existing_review_flow_with_explicit_options(self):
        data = dict(job_id='job', candidate_id='candidate', save_path='/data/torrents/chosen',
                    category='movies', tags=['cross-seed'])
        with patch.object(self.search, 'candidate_torrent', return_value=(7, b'torrent')) as download, \
                patch.object(self.imports, 'start_plan', return_value=True) as plan, \
                patch.object(self.imports, 'start_apply') as apply:
            response = self.post('import', data)
        self.assertEqual(response.status_code, 202)
        download.assert_called_once_with('job', 'candidate')
        plan.assert_called_once_with(7, b'torrent', '/data/torrents/chosen', 'movies', ['cross-seed'])
        apply.assert_not_called()
        for bad in [{**data, 'save_path': ''}, {**data, 'tags': ['a', 'a']},
                    {**data, 'tags': [['nested']]}, {**data, 'download_url': 'http://outside.example'},
                    {**data, 'category': 'a\n'}]:
            with patch.object(self.search, 'candidate_torrent') as download:
                self.assertEqual(self.post('import', bad).status_code, 400)
                download.assert_not_called()

    def test_disabled_import_never_downloads_a_torrent(self):
        self.imports.config = replace(self.config, repair_enabled=False)
        with patch.object(self.search, 'candidate_torrent') as download:
            response = self.post('import', dict(job_id='job', candidate_id='candidate',
                save_path='/data/torrents/chosen', category='', tags=[]))
            self.assertEqual(response.status_code, 403)
            download.assert_not_called()

    def test_auto_import_requires_explicit_job_connection_and_options(self):
        data = dict(job_id='job-1', category='cross-seed', tags=['verified'], connection_id='a' * 64)
        with patch.object(self.search, 'configure_auto_import', return_value={'auto_import': {'enabled': True}}) as call:
            self.assertEqual(self.post('auto-import', data).status_code, 202)
            call.assert_called_once_with('job-1', 'cross-seed', ['verified'], 'a' * 64)
            call.reset_mock()
            for bad in [{}, {**data, 'job_id': '../other'}, {**data, 'category': ''},
                        {**data, 'connection_id': 'other'}, {**data, 'category': 'bad\n'},
                        {**data, 'tags': ['a', 'a']}, {**data, 'tags': ['a,b']},
                        {**data, 'tags': [False]}, {**data, 'save_path': '/arbitrary'}]:
                self.assertEqual(self.post('auto-import', bad).status_code, 400)
            self.assertEqual(self.client.post('/api/qui/search/auto-import', json=data).status_code, 403)
            self.assertEqual(self.client.post('/api/qui/search/auto-import', json=data,
                headers={**self.headers, 'Origin': 'http://outside.example'}).status_code, 403)
            call.assert_not_called()

    def test_auto_import_rejects_disabled_or_conflicting_backend_without_retry(self):
        data = dict(job_id='job', category='cross-seed', tags=[], connection_id='b' * 64)
        for error, code in [(PermissionError('Import deaktiviert'), 403),
                            (ClientError('Suchauftrag nicht mehr aktuell'), 409),
                            (OSError('secret-qui'), 502)]:
            with patch.object(self.search, 'configure_auto_import', side_effect=error) as call:
                response = self.post('auto-import', data)
                self.assertEqual(response.status_code, code)
                self.assertNotIn('secret-qui', response.get_data(as_text=True))
                call.assert_called_once()

    def test_connection_change_between_download_and_plan_requires_fresh_review(self):
        def downloaded(*args):
            response = self.client.put('/api/settings', json={'qui_url': 'http://other-qui.example'}, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            return 7, b'torrent'
        with patch.object(self.search, 'candidate_torrent', side_effect=downloaded), \
                patch.object(self.imports, 'start_plan') as plan:
            response = self.post('import', dict(job_id='job', candidate_id='candidate',
                save_path='/data/torrents/chosen', category='', tags=[]))
        self.assertEqual(response.status_code, 409)
        plan.assert_not_called()

    def test_general_cancel_stops_only_current_scoped_search(self):
        self.worker.state.update(kind='qui_search', running=True)
        with patch.object(self.search, 'status', return_value={'job_id': 'current'}), \
                patch.object(self.search, 'stop', return_value={'running': True, 'status': 'stopping'}) as stop:
            response = self.client.post('/api/scan/cancel', json={}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        stop.assert_called_once_with('current')

    def test_unexpected_error_is_redacted_and_conflict_is_actionable(self):
        for error, code in [(OSError('secret-qui secret-radarr'), 502), (ClientError('Zuordnung fehlt.'), 409)]:
            with patch.object(self.search, 'preview', side_effect=error):
                response = self.post('preview', {'movie_ids': [1], 'tracker_ids': ['a']})
                self.assertEqual(response.status_code, code)
                self.assertNotIn('secret-', response.get_data(as_text=True))
                if code == 409:
                    self.assertIn('Zuordnung', response.json['error'])
