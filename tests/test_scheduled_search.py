"""Exercise scheduled searches with real local files and simulated Arr/Qui clients."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from linkcheck.clients import ClientError
from linkcheck.qui_search_manager import run_scheduled_search
from linkcheck.scan_actions import _InstanceStore
from linkcheck.scanner import _Cancelled
from tests import test_qui_search_manager as films, test_series_flow as series


class ScheduledSearchTests(unittest.TestCase):
    preview = films.QuiSearchManagerTests.preview
    start = films.QuiSearchManagerTests.start
    tearDown = films.QuiSearchManagerTests.tearDown

    def setUp(self):
        films.QuiSearchManagerTests.setUp(self)
        self.worker.cancel = threading.Event()
        self.worker.progress = lambda data: self.worker.state.update(data)
        self.client.data = films.torrent(content=b'local film')

    def search(self, ids, *, config=None, trackers=None):
        self.worker.state.update(running=True, kind='scan')
        return run_scheduled_search(config or self.config, self.store, self.worker, 'radarr',
                                    ids, trackers or ['rocket.example'])

    def test_verified_history_without_import_or_changing_manual_receipts(self):
        self.start()
        self.preview([3])
        preview = self.manager._preview
        manual = deepcopy(self.store._get(self.manager._key('job')))
        state, thread = self.worker.state, self.worker.thread
        self.client.searches.clear()
        with patch('linkcheck.clients.QbitClient') as qbit, \
                patch('linkcheck.torrent_import_fs.execute_import') as execute, \
                patch('linkcheck.qui_search_manager.threading.Thread') as create_thread:
            result = self.search([1, 2])
        self.assertEqual(result, dict(searched=2, matches=2, failed=0))
        self.assertEqual([(row['id'], ids) for row, ids in self.client.searches], [(1, [11]), (2, [11])])
        self.assertIs(self.manager._preview, preview)
        self.assertEqual(self.store._get(self.manager._key('job')), manual)
        self.assertIs(self.worker.thread, thread)
        self.assertIs(self.worker.state, state)
        self.assertTrue(state['running'])
        self.assertEqual((state['kind'], state['phase'], state['current'], state['total']),
                         ('scan', 'automation_search', 2, 2))
        create_thread.assert_not_called()
        execute.assert_not_called()
        qbit.assert_not_called()
        self.assertFalse(Path(self.config.torrent_root).exists())
        self.assertEqual(self.store.snapshot(), self.snapshot)
        history = self.store.list_history(kind='qui')['items']
        scheduled = [item for item in history if 'Automatik' in item['title']]
        self.assertEqual(len(history), 3)
        self.assertEqual({item['movie_id'] for item in scheduled}, {1, 2})
        for item in scheduled:
            verdict = item['details']['qui_search_result']['candidates'][0]['verification']
            self.assertEqual((verdict['status'], verdict['verified_bytes']), ('matched', 10))
        self.assertNotIn('private-key', str(history))

    def test_partial_and_unverifiable_results_are_not_successful_misses(self):
        def reply(movie):
            self.client.response['complete'] = movie['id'] != 1
            self.client.data = films.torrent(host='wrong.example' if movie['id'] == 2 else 'rocket.example')
        self.client.search_hook = reply
        with patch('linkcheck.qui_search_manager.MAX_JOB_CANDIDATES', 1):
            result = self.search([1, 2, 3])
        self.assertEqual(result, dict(searched=3, matches=0, failed=2))
        self.assertEqual(self.worker.state['current'], 3)
        reports = {item['movie_id']: item['details']['qui_search_result']
                   for item in self.store.list_history(kind='qui')['items']}
        self.assertEqual([reports[i]['status'] for i in [1, 2, 3]], ['partial', 'partial', 'completed'])
        self.assertEqual(reports[2]['candidates'][0]['verification']['status'], 'unverifiable')
        self.assertEqual(reports[3]['candidates'][0]['verification']['status'], 'mismatch')

    def test_configuration_and_all_mappings_are_mandatory(self):
        with self.assertRaises(ClientError):
            self.search([1], config=replace(self.config, qui_api_key=''))
        with self.assertRaises(ClientError):
            self.search([1], trackers=['rocket.example', 'missing'])
        self.client_factory.assert_not_called()
        self.client.catalog[0]['enabled'] = False
        with self.assertRaises(ClientError):
            self.search([1])
        self.assertEqual(self.client.searches, [])

    def test_aborted_before_or_during_search_never_clears_cancellation(self):
        self.worker.cancel.set()
        with self.assertRaises(_Cancelled):
            self.search([1, 2])
        self.client_factory.assert_not_called()
        self.worker.cancel.clear()
        self.client.download_hook = self.worker.cancel.set
        with self.assertRaises(_Cancelled):
            self.search([1, 2])
        self.assertTrue(self.worker.cancel.is_set())
        self.assertEqual(len(self.client.searches), 1)
        self.assertEqual(self.store.list_history(kind='qui')['items'][0]['status'], 'cancelled')

    def test_live_file_changed_aborts_before_search(self):
        self.library[0]['movieFile']['path'] = self.library[1]['movieFile']['path']
        with self.assertRaises(ClientError):
            self.search([1])
        self.assertEqual(self.client.searches, [])

    def test_history_failure_stops_before_next_search(self):
        with patch.object(self.store, 'append_history', return_value=None):
            with self.assertRaisesRegex(ClientError, 'History'):
                self.search([1, 2])
        self.assertEqual(len(self.client.searches), 1)
        self.assertIsNone(self.store._get(self.manager._key('job')))


class ScheduledSeriesSearchTests(unittest.TestCase):
    join = series.SeriesFlowTests.join
    post = series.SeriesFlowTests.post
    scan = series.SeriesFlowTests.scan

    def test_verified_pack_covers_two_files_without_redundant_queries(self):
        series.SeriesFlowTests.setUp(self)
        self.scan()
        self.app.extensions['linkcheck_qui_search'].save_mappings({'tracker.example': [11]})
        self.worker.state.update(kind='scan', running=True)
        self.qbit.reset_mock()
        scoped = _InstanceStore(self.store, 'sonarr', self.store.active_instance('sonarr'), None)
        result = run_scheduled_search(self.cfg, scoped, self.worker, 'sonarr', [1, 2], ['tracker.example'])
        self.assertEqual(result, dict(searched=2, matches=1, failed=0))
        self.assertEqual([call.args[2:] for call in self.search.search_tv.call_args_list], [(2, None)])
        self.assertEqual(self.qbit.mock_calls, [])
        history = self.store.list_history(kind='qui', library='sonarr')['items']
        self.assertEqual(len(history), 1)
        self.assertIn('Automatik', history[0]['title'])
        self.assertEqual(history[0]['details']['qui_search_result']['pack_title'], 'Nordlicht · Staffel 2')
        result = history[0]['details']['qui_search_result']['candidates'][0]['verification']
        self.assertEqual(result['diagnostics']['checked_bytes'], sum(map(len, self.content)))
        self.assertEqual([row['status'] for row in result['diagnostics']['files']], ['verified', 'verified'])
