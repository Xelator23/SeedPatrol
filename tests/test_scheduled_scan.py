"""Scheduled scans must never change the instance selected in the dashboard."""

import unittest
from unittest.mock import Mock, patch

from linkcheck import instances
from linkcheck.app import ScanManager
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.store import Store


class ScheduledScanTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.close)
        self.config = Config(qbit_url='http://client.example', qbit_username='', qbit_password='',
                             radarr_url='http://movies.example', radarr_public_url='', radarr_api_key='movie-key',
                             sonarr_url='http://series.example', sonarr_api_key='series-key',
                             data_root='/data', movie_root='/data/movies', series_root='/data/shows',
                             torrent_root='/data/torrents', config_dir='/config')
        self.registry = instances.initial(self.config)
        for library in ('radarr', 'sonarr'):
            rows = self.registry['instances'][library]
            rows.append(dict(rows[0], id='extra', name='Extra', **{library + '_api_key': 'private-' + library}))
        self.store.set_settings({}, instance_registry=self.registry)
        self.scanner = Mock()
        self.manager = ScanManager(self.config, self.store, self.scanner)

    def run_scheduled(self, library, deep=False):
        targets = {**self.registry['active_instances'], library: 'extra'}
        config = instances.resolve(self.config, self.registry, targets)
        self.assertTrue(self.manager.start(library=library, deep=deep, scheduled_instance='extra',
                                           scheduled_config=config))
        self.manager.thread.join(5)
        self.assertFalse(self.manager.thread.is_alive())
        self.assertEqual(self.scanner.call_args.args[0], config)
        self.assertEqual(self.scanner.call_args.kwargs.get('library', 'radarr'), library)
        self.assertEqual(self.scanner.call_args.kwargs['deep'], deep)
        self.assertIs(self.manager.config, self.config)
        self.assertEqual(self.store.active_instance(library), 'default')
        self.assertNotIn('private-', repr(self.manager.status()))

    def test_scheduled_snapshot_and_history_follow_the_target(self):
        previous = dict(movies=[], series_count=42)
        for library in ('radarr', 'sonarr'):
            self.store.set_snapshot(previous, library)
            self.scanner.return_value = dict(movies=[], complete=True, series_count=5, library=library)
            self.run_scheduled(library, deep=library == 'sonarr')
            self.assertEqual(self.manager.status()['phase'], 'complete')
            self.assertEqual(self.store.snapshot(library), previous)
        self.assertEqual(self.store.sonarr_summary()['series_count'], 42)
        self.assertEqual(self.store.list_history()['total'], 0)
        self.registry['active_instances'] = dict(radarr='extra', sonarr='extra')
        self.store.set_settings({}, instance_registry=self.registry)
        self.assertEqual(self.store.sonarr_summary()['series_count'], 5)
        for library, kind in [('radarr', 'scan'), ('sonarr', 'sha')]:
            self.assertEqual(self.store.snapshot(library)['library'], library)
            event, = self.store.list_history(library=library)['items']
            self.assertEqual((event['kind'], event['status']), (kind, 'success'))
            self.assertIn('Automatik', event['title'])

    def test_failure_and_cancellation_leave_previous_snapshot_in_place(self):
        previous = dict(movies=[], series_count=3)
        self.store.set_snapshot(previous, 'sonarr', instance_id='extra')
        self.scanner.side_effect = [ClientError('Testfehler'), dict(cancelled=True)]
        for phase in ('error', 'cancelled'):
            self.run_scheduled('sonarr')
            self.assertEqual(self.manager.status()['phase'], phase)
        self.assertIsNone(self.store.snapshot('sonarr'))
        self.assertEqual(self.store.list_history()['total'], 0)
        self.registry['active_instances']['sonarr'] = 'extra'
        self.store.set_settings({}, instance_registry=self.registry)
        self.assertEqual(self.store.snapshot('sonarr'), previous)
        self.assertEqual([x['status'] for x in self.store.list_history()['items']], ['cancelled', 'error'])

    def test_rejects_mismatched_target_and_partial_scans(self):
        for job in (dict(scheduled_instance='extra'), dict(scheduled_instance='missing'),
                    dict(scheduled_instance='default', movie_id=42),
                    dict(scheduled_instance='default', library='sonarr', series_scope={'series_id': 9})):
            with self.assertRaises(ValueError):
                self.manager.start(**job, deep=True, scheduled_config=self.config)
        self.scanner.assert_not_called()
        self.assertFalse(self.manager.status()['running'])

    def test_worker_start_failure_releases_scan_slot(self):
        with patch('linkcheck.app.threading.Thread.start', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.manager.start(scheduled_instance='default', scheduled_config=self.config)
        self.assertFalse(self.manager.status()['running'])
        self.assertEqual(self.manager.status()['phase'], 'error')
