from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.store import Store


class QuiBatchApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for folder in ('movies', 'torrents'):
            (root / folder).mkdir()
        self.store = Store(root / 'state.sqlite3')
        self.config = Config('http://radarr.example', 'http://radarr.example', 'secret-radarr',
                             'http://qbit.example', '', '', str(root), str(root / 'movies'),
                             str(root / 'torrents'), str(root), qui_url='http://qui.example',
                             qui_api_key='secret-qui', qui_instance_id=3)
        self.app = create_app(self.config, self.store, scanner=lambda *a, **k: {})
        self.client = self.app.test_client()
        self.manager = self.app.extensions['linkcheck_manager']
        self.qui = self.app.extensions['linkcheck_qui']
        self.headers = {'X-LinkCheck-Request': '1'}

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def post(self, action, payload):
        if payload is None:
            return self.client.post('/api/qui/batch/' + action, data='null', content_type='application/json', headers=self.headers)
        return self.client.post('/api/qui/batch/' + action, json=payload, headers=self.headers)

    def test_preview_reserves_operation_slot_and_routes_selection_or_resume_id(self):
        original = deepcopy(self.manager.state)
        observed = []
        def preview(batch_id=None, *, movie_ids=None):
            observed.append((batch_id, movie_ids))
            self.assertTrue(self.manager.status()['running'])
            self.assertEqual(self.manager.status()['kind'], 'qui_preview')
            return {'preview_id': 'example-preview', 'batch_id': batch_id, 'eligible': 3}
        with patch.object(self.qui, 'preview_batch', side_effect=preview, create=True):
            self.assertEqual(self.post('preview', {'movie_ids': [3, 1, 2]}).json['eligible'], 3)
            self.assertEqual(self.post('preview', {'batch_id': 'example-batch'}).json['batch_id'], 'example-batch')
        self.assertEqual(observed, [(None, [3, 1, 2]), ('example-batch', None)])
        self.assertEqual(self.manager.state, original)

    def test_active_operation_prevents_preview_and_restores_state_on_errors(self):
        self.manager.state['running'] = True
        with patch.object(self.qui, 'preview_batch', create=True) as preview:
            self.assertEqual(self.post('preview', {'movie_ids': [1]}).status_code, 409)
            preview.assert_not_called()
        self.manager.state['running'] = False
        original = deepcopy(self.manager.state)
        with patch.object(self.qui, 'preview_batch', side_effect=ClientError('No available films'), create=True):
            self.assertEqual(self.post('preview', {'movie_ids': [1]}).status_code, 409)
        self.assertEqual(self.manager.state, original)

    def test_start_resume_and_stop_only_call_the_scoped_manager_method(self):
        for route, method, payload, expected, code in [
                ('start', 'start_batch', {'preview_id': 'p-123'}, ('p-123',), 202),
                ('resume', 'continue_batch', {'batch_id': 'b_456', 'preview_id': 'p-123'}, ('b_456', 'p-123'), 202),
                ('stop', 'stop_batch', {'batch_id': 'b_456'}, ('b_456',), 200)]:
            with self.subTest(route=route), patch.object(self.qui, method, return_value={'batch': {'id': 'b_456'}}, create=True) as call:
                response = self.post(route, payload)
                self.assertEqual(response.status_code, code)
                self.assertEqual(response.json['batch']['id'], 'b_456')
                call.assert_called_once_with(*expected)

    def test_invalid_or_unscoped_requests_are_rejected(self):
        for action in ('preview', 'start', 'resume', 'stop'):
            for body in (None, [], {'batch_id': 3}, {'preview_id': 'x', 'extra': True},
                         {'batch_id': '../other'}, {'batch_id': 'x' * 129}):
                with self.subTest(action=action, body=body):
                    self.assertEqual(self.post(action, body).status_code, 400)
        self.assertEqual(self.client.post('/api/qui/batch/start', json={'preview_id': 'x'}).status_code, 403)

    def test_new_preview_never_defaults_to_library_or_changes_resume_selection(self):
        original = deepcopy(self.manager.state)
        invalid = [{}, {'movie_ids': None}, {'movie_ids': []}, {'movie_ids': '1'},
                   {'movie_ids': [True]}, {'movie_ids': [0]}, {'movie_ids': [-1]},
                   {'movie_ids': [1.0]}, {'movie_ids': ['1']}, {'movie_ids': [[1]]},
                   {'movie_ids': [1, 1]}, {'movie_ids': [1000000000000]},
                   {'batch_id': 'existing', 'movie_ids': []},
                   {'batch_id': 'existing', 'movie_ids': [1]},
                   {'batch_id': 'existing', 'movie_ids': None}]
        with patch.object(self.qui, 'preview_batch') as preview:
            for body in invalid:
                with self.subTest(body=str(body)[:100]):
                    self.assertEqual(self.post('preview', body).status_code, 400)
            # The existing HTTP body cap rejects a full oversized selection even
            # before its semantic limit is checked by the manager.
            self.assertEqual(self.post('preview', {'movie_ids': list(range(1, 20002))}).status_code, 413)
            with patch('linkcheck.qui_batch.MAX_ENTRIES', 2):
                self.assertEqual(self.post('preview', {'movie_ids': [1, 2, 3]}).status_code, 400)
            preview.assert_not_called()
        self.assertEqual(self.manager.state, original)

    def test_outside_snapshot_selection_rejects_before_remote_connections(self):
        self.store.set_snapshot({'movies': [{'id': 1, 'title': 'Present', 'path': '/movies/a.mkv'}]})
        with patch('linkcheck.qui_manager.RadarrClient') as radarr, patch('linkcheck.qui_manager.QuiClient') as qui:
            response = self.post('preview', {'movie_ids': [2]})
        self.assertEqual(response.status_code, 409)
        radarr.assert_not_called()
        qui.assert_not_called()
        self.assertFalse(self.manager.state['running'])

    def test_errors_do_not_reflect_unexpected_service_response_or_credentials(self):
        for action, method, payload in [('preview', 'preview_batch', {'movie_ids': [1]}),
                                       ('start', 'start_batch', {'preview_id': 'p'}),
                                       ('resume', 'continue_batch', {'batch_id': 'b', 'preview_id': 'p'}),
                                       ('stop', 'stop_batch', {'batch_id': 'b'})]:
            with self.subTest(action=action), patch.object(self.qui, method, side_effect=OSError('secret-qui secret-radarr'), create=True):
                response = self.post(action, payload)
                self.assertEqual(response.status_code, 502)
                self.assertNotIn('secret-', response.get_data(as_text=True))

    def test_durable_queue_storage_is_bounded_and_independent_of_receipt_and_history(self):
        queue = {'id': 'batch', 'entries': [{'movie_id': 7, 'title': 'Film', 'status': 'pending'}]}
        self.store.set_qui_batch(queue)
        self.store.set_qui_job({'id': 'single-receipt'})
        other = Store(self.store.path)
        try:
            self.assertEqual(other.qui_batch(), queue)
            self.assertEqual(other.qui_job(), {'id': 'single-receipt'})
        finally:
            other.close()
        for invalid in ([], {'data': float('nan')}, {'data': 'ä' * (2 * 1024 * 1024)}):
            with self.assertRaises((ValueError, TypeError)):
                self.store.set_qui_batch(invalid)
            self.assertEqual(self.store.qui_batch(), queue)
        self.store.clear_history()
        self.assertEqual(self.store.qui_batch(), queue)
        self.store.set_qui_batch(None)
        self.assertIsNone(self.store.qui_batch())
        self.assertEqual(self.store.qui_job(), {'id': 'single-receipt'})
