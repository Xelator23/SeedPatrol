import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from linkcheck.history import record_history
from linkcheck.store import Store


def registry(radarr='default', sonarr='default'):
    return {
        'active_instances': {'radarr': radarr, 'sonarr': sonarr},
        'revision': 'one',
        'instances': {
            'radarr': [{'id': 'default', 'name': 'Standard', 'radarr_api_key': 'radarr-secret'},
                       {'id': 'extra', 'name': '4K', 'radarr_api_key': 'other-movie-key'}],
            'sonarr': [{'id': 'default', 'name': 'Standard', 'sonarr_api_key': 'sonarr-secret'},
                       {'id': 'extra', 'name': 'Anime', 'sonarr_api_key': 'other-show-key'}],
        },
    }


class InstanceStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'settings.sqlite3'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())

    def open_series(self):
        return self.store.sonarr_open_count(self.store.list_trackers(), self.store.preferences())

    def test_sonarr_badge_uses_each_file_before_counting_distinct_series(self):
        self.store.register_trackers(['a', 'b'])
        files = [dict(id=i, series_id=series, season=1, episodes=[{}], statuses={host: dict(status='shared')})
                 for i, (series, host) in enumerate([(1, 'a'), (1, 'b'), (2, 'b'), (3, 'b')], 1)]
        self.store.set_snapshot(dict(movies=files), 'sonarr')
        with patch.object(self.store, 'snapshot', side_effect=AssertionError('unexpected full snapshot read')):
            self.store.set_preferences(['a', 'b'], 'all')
            self.assertEqual(self.open_series(), 0)
            self.store.set_preferences(['a', 'b'], 'any')
            self.assertEqual(self.open_series(), 3)
            self.store.set_preferences(['a'], 'any')
            self.assertEqual(self.open_series(), 3)
            self.store.merge_trackers('a', ['b'])
            self.assertEqual(self.open_series(), 0)
            self.store.split_tracker('a')
            self.assertEqual(self.open_series(), 3)
            self.store.update_tracker('a', ignored=True)
            self.assertIsNone(self.open_series())

    def test_sonarr_badge_upgrades_old_scan_once_and_tracks_instance_and_rescan(self):
        self.store.register_trackers(['a'])
        file = dict(id=1, series_id=7, season=1, episodes=[{}], statuses={})
        self.store.set_snapshot(dict(movies=[file]), 'sonarr')
        with self.store.db:
            self.store.db.execute("DELETE FROM settings WHERE key='sonarr_links'")
        with patch.object(self.store, 'snapshot', wraps=self.store.snapshot) as read:
            self.assertEqual(self.open_series(), 1)
            self.assertEqual(self.open_series(), 1)
            read.assert_called_once_with('sonarr')
        self.store.close()
        self.store = Store(self.path)
        with patch.object(self.store, 'snapshot', side_effect=AssertionError('unexpected full snapshot read')):
            self.assertEqual(self.open_series(), 1)
            self.store.set_settings({}, instance_registry=registry(sonarr='extra'))
            self.assertIsNone(self.open_series())
            self.store.set_snapshot(dict(movies=[]), 'sonarr')
            self.assertEqual(self.open_series(), 0)
            self.store.set_settings({}, instance_registry=registry())
            self.assertEqual(self.open_series(), 1)
            file['statuses'] = {'a': dict(status='linked')}
            self.store.set_snapshot(dict(movies=[file]), 'sonarr')
            self.assertEqual(self.open_series(), 0)
            self.store.set_settings({}, invalidate_sonarr=True)
            self.assertIsNone(self.open_series())

    def test_scans_summaries_and_poster_allowlists_follow_each_selection_independently(self):
        self.assertIsNone(self.store.instance_registry())
        self.assertEqual(self.store.active_instance('sonarr'), 'default')
        self.store.set_snapshot({'movies': [{'id': 42}]})
        self.store.set_snapshot({'movies': [{'series_id': 73}], 'episode_count': 99}, 'sonarr')
        self.assertTrue(self.store.has_poster('radarr', 42))
        self.assertTrue(self.store.has_poster('sonarr', 73))
        self.store.set_settings({}, instance_registry=registry(radarr='extra'))
        self.assertIsNone(self.store.snapshot())
        self.assertFalse(self.store.has_poster('radarr', 42))
        self.assertTrue(self.store.has_poster('sonarr', 73))
        self.assertEqual(self.store.sonarr_summary()['episode_count'], 99)
        self.store.set_snapshot({'movies': [{'id': 7}]})
        self.store.set_settings({}, instance_registry=registry('extra', 'extra'))
        self.assertTrue(self.store.has_poster('radarr', 7))
        self.assertIsNone(self.store.sonarr_summary())
        self.assertFalse(self.store.has_poster('sonarr', 73))
        self.store.set_snapshot({'movies': [{'series_id': 73}], 'episode_count': 10}, 'sonarr')
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.instance_registry(), registry('extra', 'extra'))
        self.assertEqual(self.store.settings(), {})
        self.assertEqual(self.store.sonarr_summary()['episode_count'], 10)
        self.store.set_settings({}, instance_registry=registry(), discard_instances=[('sonarr', 'extra')])
        self.assertTrue(self.store.has_poster('radarr', 42))
        self.assertFalse(self.store.has_poster('radarr', 7))
        self.assertEqual(self.store.sonarr_summary()['episode_count'], 99)
        self.store.set_settings({}, instance_registry=registry('extra', 'extra'))
        self.assertTrue(self.store.has_poster('radarr', 7))
        self.assertIsNone(self.store.snapshot('sonarr'))
        self.assertIsNone(self.store.sonarr_summary())

    def test_qui_receipts_and_batches_stay_with_their_radarr(self):
        self.store.set_qui_job({'id': 'original'})
        self.store.set_qui_batch({'id': 'original'})
        self.store.set_settings({}, instance_registry=registry(radarr='extra'))
        self.assertIsNone(self.store.qui_job())
        self.assertIsNone(self.store.qui_batch())
        self.store.set_qui_job({'id': 'second'})
        self.store.set_qui_batch({'id': 'second'})
        self.store.set_settings({}, instance_registry=registry('extra', 'extra'))
        self.assertEqual(self.store.qui_job()['id'], 'second')
        self.assertEqual(self.store.qui_batch()['id'], 'second')
        self.store.set_qui_job(None)
        self.store.set_qui_batch(None)
        self.store.set_settings({}, instance_registry=registry())
        self.assertEqual(self.store.qui_job()['id'], 'original')
        self.assertEqual(self.store.qui_batch()['id'], 'original')

    def test_failed_save_rolls_back_registry_flat_settings_and_snapshots_together(self):
        self.store.set_settings({'radarr_url': 'old'}, instance_registry=registry())
        self.store.set_snapshot({'movies': [{'id': 1}]})
        self.store.db.execute("CREATE TRIGGER reject_snapshot_delete BEFORE DELETE ON settings "
                              "WHEN OLD.key='snapshot' BEGIN SELECT RAISE(ABORT, 'blocked'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.set_settings({'radarr_url': 'new'}, instance_registry=registry('extra'),
                                    discard_instances=[('radarr', 'default')])
        self.assertEqual(self.store.instance_registry(), registry())
        self.assertEqual(self.store.settings()['radarr_url'], 'old')
        self.assertTrue(self.store.has_poster('radarr', 1))

    def test_seedvault_history_is_attached_to_the_actual_target(self):
        self.store.set_settings({}, instance_registry=registry())
        event = dict(kind='seedvault', status='success', instance_id='extra', library='sonarr')
        identity = record_history(self.store, event)
        self.assertIsNotNone(identity)
        self.assertIsNone(self.store.get_history(identity))
        self.store.set_settings({}, instance_registry=registry(sonarr='extra'))
        self.assertEqual(self.store.get_history(identity)['library'], 'sonarr')

    def test_legacy_history_migration_isolates_details_and_deletion_by_instance(self):
        self.store.close()
        db = sqlite3.connect(self.path)
        with db:
            db.execute('DROP TABLE history')
            db.execute('CREATE TABLE history(id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, event TEXT)')
            db.execute('INSERT INTO history(created_at,event) VALUES (?,?)', ('old', '{"kind":"import"}'))
        db.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.get_history(1)['kind'], 'import')
        self.store.set_settings({}, instance_registry=registry(radarr='extra'))
        self.assertIsNone(self.store.get_history(1))
        self.assertFalse(self.store.delete_history(1))
        movie = self.store.append_history({'kind': 'import', 'status': 'success', 'movie_id': 7,
                                           'title': 'Film radarr-secret other-show-key'})
        show = self.store.append_history({'kind': 'scan', 'library': 'sonarr', 'status': 'success'})
        title = self.store.get_history(movie)['title']
        self.assertNotIn('radarr-secret', title)
        self.assertNotIn('other-show-key', title)
        self.assertEqual(self.store.list_history()['total'], 2)
        self.store.set_settings({}, instance_registry=registry(sonarr='extra'))
        self.assertIsNone(self.store.get_history(show))
        self.assertEqual(self.store.list_history(library='radarr', kind='import')['items'][0]['id'], 1)
        self.assertEqual(self.store.clear_history(), 1)
        self.store.set_settings({}, instance_registry=registry(radarr='extra'))
        self.assertEqual([x['id'] for x in self.store.list_history()['items']], [show, movie])
