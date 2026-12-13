import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from linkcheck.store import Store


class StoreTrackerGroupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.sqlite3'
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def groups(self):
        return {row['id']: row for row in self.store.list_trackers()}

    def hosts(self):
        return {row['id']: row for row in self.store.list_tracker_hosts()}

    def persisted_state(self):
        return [tuple(row) for row in self.store.db.execute('SELECT * FROM trackers ORDER BY id')], [
            tuple(row) for row in self.store.db.execute('SELECT * FROM settings ORDER BY key')]

    def test_old_schema_migration_preserves_preferences_snapshot_and_hashes(self):
        self.store.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DROP TABLE trackers')
            db.execute('CREATE TABLE trackers (id TEXT PRIMARY KEY, name TEXT NOT NULL, '
                       'ignored INTEGER NOT NULL DEFAULT 0)')
            db.executemany('INSERT INTO trackers VALUES (?,?,?)', [
                ('rocket.example', 'Rocket HD', 0), ('hidden.example', 'Hidden', 1)])
            prefs = {'selected_trackers': [], 'missing_mode': 'all'}
            snapshot = {'movies': [{'trackers': {'rocket.example': {'state': 'linked'}}}]}
            db.executemany('INSERT INTO settings VALUES (?,?)', [
                ('preferences', json.dumps(prefs)), ('snapshot', json.dumps(snapshot))])
            db.execute('INSERT INTO hashes(signature,digest) VALUES (?,?)', ('signature', 'digest'))
        self.store = Store(self.path)
        self.assertIn('group_id', {row['name'] for row in self.store.db.execute('PRAGMA table_info(trackers)')})
        self.assertEqual(self.store.preferences(), prefs)
        self.assertEqual(self.store.snapshot(), snapshot)
        self.assertEqual(self.store.hash_get('signature'), 'digest')
        self.assertEqual(self.groups()['rocket.example'], {
            'id': 'rocket.example', 'name': 'Rocket HD', 'ignored': False, 'hosts': ['rocket.example']})
        self.assertTrue(self.groups()['hidden.example']['ignored'])
        self.store.register_trackers(['rocket.example', 'hidden.example'])
        self.assertEqual(self.store.preferences(), prefs)
        self.assertEqual(self.groups()['rocket.example']['name'], 'Rocket HD')
        self.assertTrue(self.hosts()['hidden.example']['ignored'])

    def test_merge_existing_groups_preserves_all_hosts_names_and_raw_snapshot(self):
        self.store.register_trackers(['a.example', 'b.example', 'c.example', 'd.example'])
        self.store.update_tracker('b.example', name='Alternate tracker')
        self.store.set_preferences(['b.example', 'd.example', 'a.example'], 'all')
        raw_snapshot = {'tracker_counts': {'a.example': 2, 'b.example': 3, 'c.example': 1},
                        'movies': [{'trackers': {'b.example': {'state': 'linked'}}}]}
        self.store.set_snapshot(raw_snapshot)
        self.store.merge_trackers('a.example', ['b.example'])
        self.store.merge_trackers('c.example', ['d.example'])
        self.store.merge_trackers('a.example', ['c.example'])
        self.store.update_tracker('a.example', name='Combined tracker')
        self.assertEqual(self.store.list_trackers(), [{
            'id': 'a.example', 'name': 'Combined tracker', 'ignored': False,
            'hosts': ['a.example', 'b.example', 'c.example', 'd.example']}])
        self.assertEqual(self.store.preferences(), {'selected_trackers': ['a.example'], 'missing_mode': 'all'})
        self.assertEqual(self.hosts()['b.example']['name'], 'Alternate tracker')
        self.assertEqual({row['group_id'] for row in self.store.db.execute(
            'SELECT group_id FROM trackers WHERE group_id IS NOT NULL')}, {'a.example'})
        self.assertEqual(self.store.snapshot(), raw_snapshot)

    def test_group_ignore_rediscovery_and_restart_preserve_state(self):
        self.store.register_trackers(['rocket.example', 'announce.example'])
        self.store.merge_trackers('rocket.example', ['announce.example'])
        self.store.update_tracker('rocket.example', name='Rocket HD', ignored=True)
        self.store.register_trackers(['announce.example', 'rocket.example', 'new.example'])
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.groups()['rocket.example'], {
            'id': 'rocket.example', 'name': 'Rocket HD', 'ignored': True,
            'hosts': ['announce.example', 'rocket.example']})
        self.assertTrue(self.hosts()['rocket.example']['ignored'])
        self.assertTrue(self.hosts()['announce.example']['ignored'])
        self.assertFalse(self.hosts()['new.example']['ignored'])
        self.assertEqual(self.store.preferences()['selected_trackers'], [])
        self.store.update_tracker('rocket.example', ignored=False)
        self.assertFalse(any(row['ignored'] for row in self.store.list_tracker_hosts()))
        self.assertEqual(self.store.preferences()['selected_trackers'], [])

    def test_merge_keeps_intentionally_empty_selection(self):
        self.store.register_trackers(['a.example', 'b.example'])
        self.store.set_preferences([], 'all')
        self.store.merge_trackers('a.example', ['b.example'])
        self.store.register_trackers(['a.example', 'b.example'])
        self.assertEqual(self.store.preferences(), {'selected_trackers': [], 'missing_mode': 'all'})

    def test_merge_preserves_uninitialized_selection(self):
        self.store.register_trackers(['a.example', 'b.example'])
        with self.store.db:
            self.store._put('preferences', {'selected_trackers': None, 'missing_mode': 'any'})
        self.store.merge_trackers('a.example', ['b.example'])
        self.assertIsNone(self.store.preferences()['selected_trackers'])

    def test_split_restores_original_host_names_and_only_root_selection(self):
        self.store.register_trackers(['a.example', 'b.example', 'c.example', 'other.example'])
        self.store.update_tracker('a.example', name='Original A')
        self.store.update_tracker('b.example', name='Original B')
        self.store.update_tracker('c.example', name='Original C')
        self.store.merge_trackers('b.example', ['c.example'])
        self.store.merge_trackers('a.example', ['b.example'])
        self.store.update_tracker('a.example', name='Group name')
        self.store.set_preferences(['a.example', 'other.example'], 'any')
        self.store.split_tracker('a.example')
        self.assertEqual({key: row['name'] for key, row in self.groups().items()}, {
            'a.example': 'Group name', 'b.example': 'Original B', 'c.example': 'Original C',
            'other.example': 'other.example'})
        for key, row in self.groups().items():
            self.assertEqual(row['hosts'], [key])
            self.assertFalse(row['ignored'])
        self.assertEqual(self.store.preferences()['selected_trackers'], ['a.example', 'other.example'])

    def test_split_ignored_group_keeps_every_host_ignored(self):
        self.store.register_trackers(['a.example', 'b.example', 'c.example'])
        self.store.merge_trackers('a.example', ['b.example', 'c.example'])
        self.store.update_tracker('a.example', ignored=True)
        self.store.split_tracker('a.example')
        self.assertEqual(len(self.groups()), 3)
        self.assertTrue(all(row['ignored'] for row in self.groups().values()))
        self.store.register_trackers(['a.example', 'b.example', 'c.example'])
        self.assertTrue(all(row['ignored'] for row in self.hosts().values()))
        self.assertEqual(self.store.preferences()['selected_trackers'], [])

    def test_invalid_merge_requests_do_not_partially_change_groups_or_preferences(self):
        self.store.register_trackers(['a.example', 'b.example', 'c.example', 'hidden.example'])
        self.store.merge_trackers('b.example', ['c.example'])
        self.store.update_tracker('hidden.example', ignored=True)
        self.store.set_preferences(['a.example', 'b.example'], 'all')
        self.store.set_snapshot({'tracker_counts': {'b.example': 1}})
        before = self.persisted_state()
        invalid = [
            ('a.example', [], ValueError),
            ('a.example', ['b.example', 'b.example'], ValueError),
            ('a.example', ['b.example', 'a.example'], ValueError),
            ('a.example', 'b.example', ValueError),
            ('a.example', ['b.example', 'missing.example'], KeyError),
            ('missing.example', ['b.example'], KeyError),
            ('a.example', ['c.example'], KeyError),
            ('c.example', ['a.example'], KeyError),
            ('hidden.example', ['b.example'], ValueError),
            ('a.example', ['b.example', 'hidden.example'], ValueError),
        ]
        for target, sources, error in invalid:
            with self.subTest(target=target, sources=sources):
                with self.assertRaises(error):
                    self.store.merge_trackers(target, sources)
                self.assertEqual(self.persisted_state(), before)

    def test_aliases_cannot_be_updated_or_split_directly(self):
        self.store.register_trackers(['a.example', 'b.example'])
        self.store.merge_trackers('a.example', ['b.example'])
        before = self.persisted_state()
        for tracker_id in ['b.example', 'missing.example']:
            with self.subTest(tracker_id=tracker_id):
                with self.assertRaises(KeyError):
                    self.store.update_tracker(tracker_id, ignored=True, name='Changed')
                with self.assertRaises(KeyError):
                    self.store.split_tracker(tracker_id)
                self.assertEqual(self.persisted_state(), before)

    def test_singleton_split_is_rejected_without_changing_preferences(self):
        self.store.register_trackers(['a.example'])
        before = self.persisted_state()
        with self.assertRaises(ValueError):
            self.store.split_tracker('a.example')
        self.assertEqual(self.persisted_state(), before)


if __name__ == '__main__':
    unittest.main()
