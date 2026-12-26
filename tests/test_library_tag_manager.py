import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from linkcheck.app import create_app
from linkcheck.config import Config
from linkcheck import library_tags
from linkcheck.clients import ClientError
from linkcheck.store import Store


class TagWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        for folder in ('movies', 'tv', '4k', 'torrents'):
            (root / folder).mkdir()
        self.base = Config('http://films', 'http://films', 'secret-movie-key',
                           'http://torrent', '', '', tmp.name, str(root / 'movies'),
                           str(root / 'torrents'), tmp.name, sonarr_url='http://tv',
                           sonarr_api_key='secret-series-key', series_root=str(root / 'tv'), repair_enabled=True)
        self.store = Store(root / 'state.sqlite3')
        self.addCleanup(self.store.close)
        self.app = create_app(self.base, self.store)
        self.scans = self.app.extensions['linkcheck_manager']
        self.client = self.app.test_client()
        self.headers = {'X-LinkCheck-Request': '1'}
        self.rules = dict(radarr=[dict(id='default', name='Movies', add_tags=['Movie'], remove_tags=['old'])],
                          sonarr=[dict(id='default', name='Series', add_tags=['Series'], remove_tags=['old'])])
        self.qbit = Mock()
        self.qbit.tags.return_value = ['Movie', 'Series', 'old', 'Other Tag', 'UHD']
        self.torrent = dict(name='Example', save_path=str(root / 'torrents'), hash='b' * 40, category='Common',
                            tags='Other Tag, old', progress=1, state='stalledUP')
        self.qbit.torrents.return_value = [self.torrent]
        self.qbit.torrent_by_hash.return_value = self.torrent
        self.qbit.files.return_value = [dict(name='film.mp4', size=4, priority=1, progress=1)]
        self.source = root / 'torrents' / 'film.mp4'
        self.source.write_bytes(b'film')
        self.writes = []

        def change(action, infohash, names):
            self.assertEqual(infohash, self.torrent['hash'])
            self.writes.append((action, names))
            current = set(self.torrent['tags'].split(', '))
            self.torrent['tags'] = ', '.join(sorted(current.union(names) if action == 'add' else current.difference(names)))

        self.qbit.add_tags.side_effect = lambda *a: change('add', *a)
        self.qbit.remove_tags.side_effect = lambda *a: change('remove', *a)
        self.enterContext(patch('linkcheck.library_tag_manager.create_torrent_client', return_value=self.qbit))
        self.enterContext(patch('linkcheck.library_tags.create_torrent_client', return_value=self.qbit))

    def settings(self, code=200, **values):
        data = values or dict(instances=self.rules)
        response = self.client.put('/api/settings', json=data, headers=self.headers)
        self.assertEqual(response.status_code, code, response.json)
        if code == 200:
            self.headers['X-SeedPatrol-Revision'] = response.json['instance_revision']
        return response.json

    def linked(self, library='radarr'):
        target = self.root / ('movies' if library == 'radarr' else 'tv') / 'renamed.mp4'
        os.link(self.source, target)
        status = {'tracker.example': dict(status='linked', torrent_names=['Example'])}
        self.store.set_snapshot(dict(movies=[dict(id=1, path=str(target), size=4, statuses=status)]), library)
        return target

    def post(self, action, data):
        return self.client.post('/api/library-tags/' + action, json=data, headers=self.headers)

    def job(self, action, status=200, **data):
        response = self.post(action, data)
        self.assertEqual(response.status_code, 202, response.json)
        self.scans.thread.join(5)
        self.assertFalse(self.scans.thread.is_alive())
        result = self.client.get('/api/library-tags/status?job=' + response.json['job'], headers=self.headers)
        self.assertEqual(result.status_code, status, result.json)
        return result.json

    def test_explicit_preview_then_confirm_per_library_and_no_duplicate_writes(self):
        self.settings()
        for library, tag in [('radarr', 'Movie'), ('sonarr', 'Series')]:
            self.linked(library)
            self.torrent['tags'] = 'Other Tag, old'
            plan = self.job('preview', library=library)
            self.assertNotIn(str(self.root), str(plan))
            self.assertNotIn('secret', str(plan))
            self.assertEqual(plan['entries'], [dict(name='Example', hash=self.torrent['hash'],
                                                    add_tags=[tag], remove_tags=['old'])])
            self.assertFalse(self.writes)
            self.assertEqual(self.post('apply', dict(token=plan['token'], hash='a' * 40)).status_code, 409)
            result = self.job('apply', token=plan['token'])
            self.assertEqual(result['applied'], 1)
            self.assertEqual(self.writes, [('add', [tag]), ('remove', ['old'])])
            self.assertEqual(set(self.torrent['tags'].split(', ')), {tag, 'Other Tag'})
            self.qbit.set_category.assert_not_called()
            self.assertEqual(self.post('apply', dict(token=plan['token'])).status_code, 409)
            self.assertEqual(self.job('preview', library=library)['unchanged'], 1)
            self.assertEqual(self.store.list_history(kind='tags', library=library)['total'], 1)
            self.writes.clear()

    def test_rules_are_optional_and_validation_is_atomic(self):
        self.assertEqual(self.post('preview', dict(library='sonarr')).status_code, 409)
        self.assertEqual(self.post('preview', dict(library=[])).status_code, 409)
        self.assertEqual(self.client.get('/api/library-tags/options').json['tags'], self.qbit.tags.return_value)
        self.settings()
        for invalid in (['old'], ['a,b'], [' a'], [''], 'Movie', [None], ['a', 'a'], ['x' * 129], [str(i) for i in range(101)]):
            self.rules['radarr'][0]['add_tags'] = invalid
            self.settings(400)
        self.assertEqual(library_tags.rules(self.scans, 'radarr')['add_tags'], ['Movie'])
        self.assertEqual(library_tags.import_tags(self.scans, 'radarr', ['old', 'Other Tag']), ['Other Tag', 'Movie'])
        self.assertFalse(self.writes)

    def test_rules_follow_instance_and_survive_unrelated_edits_and_restart(self):
        self.rules['radarr'].append(dict(name='4K', radarr_url='http://uhd', radarr_public_url='',
                                         radarr_api_key='secret-uhd', movie_root=str(self.root / '4k'),
                                         add_tags=['UHD'], remove_tags=[]))
        saved = self.settings()
        self.linked()
        token = self.job('preview', library='radarr')['token']
        self.settings(qbit_username='demo')
        self.assertEqual(self.post('apply', dict(token=token)).status_code, 409)
        self.assertEqual(library_tags.rules(self.scans, 'radarr')['add_tags'], ['Movie'])
        changed = self.client.post('/api/instances/switch', json=dict(library='radarr',
                                   id=saved['instances']['radarr'][1]['id']), headers=self.headers)
        self.assertEqual(changed.status_code, 200, changed.json)
        restarted = create_app(self.base, self.store)
        self.assertEqual(library_tags.rules(restarted.extensions['linkcheck_manager'], 'radarr')['add_tags'], ['UHD'])
        self.assertNotIn('secret-uhd', str(restarted.test_client().get('/api/settings').json))
        self.assertFalse(self.writes)

    def test_changed_tags_snapshot_or_missing_link_invalidates_review(self):
        self.settings()
        target = self.linked()
        token = self.job('preview', library='radarr')['token']
        self.torrent['tags'] += ', Manual'
        self.assertEqual(self.job('apply', token=token)['skipped'], 1)
        token = self.job('preview', library='radarr')['token']
        self.store.set_snapshot(dict(self.store.snapshot(), scanned_at='new'))
        self.job('apply', status=409, token=token)
        token = self.job('preview', library='radarr')['token']
        target.unlink()
        self.assertEqual(self.job('apply', token=token)['skipped'], 1)
        self.assertFalse(self.writes)

    def test_automatic_tags_require_complete_hardlinks_and_skip_open_transfers(self):
        self.settings()
        target = self.linked()
        pairs = [dict(hash=self.torrent['hash'], source=str(self.source), target=str(target))]
        vault = self.app.extensions['linkcheck_seedvault']
        vault.pending['x'] = dict(infohash=self.torrent['hash'])
        self.assertIn('übersprungen', library_tags.apply_linked(self.scans, 'radarr', pairs))
        self.assertFalse(self.writes)
        vault.pending.clear()
        self.assertIn('1 geändert', library_tags.apply_linked(self.scans, 'radarr', pairs))
        self.assertEqual(len(self.writes), 2)

    def test_lost_add_response_is_resumable_and_never_blindly_removes(self):
        self.settings()
        self.linked()
        token = self.job('preview', library='radarr')['token']
        self.qbit.add_tags.side_effect = ClientError('Antwort fehlt.')
        result = self.job('apply', token=token)
        self.assertEqual(result['errors'], [dict(name='Example', message='Antwort fehlt.')])
        self.qbit.remove_tags.assert_not_called()
        self.torrent['tags'] += ', Movie'
        plan = self.job('preview', library='radarr')
        self.assertEqual(plan['entries'][0]['add_tags'], [])
        self.assertEqual(self.job('apply', token=plan['token'])['applied'], 1)
        self.assertEqual(self.writes, [('remove', ['old'])])

    def test_read_only_can_preview_without_writing(self):
        self.settings(instances=self.rules, repair_enabled=False)
        self.linked()
        token = self.job('preview', library='radarr')['token']
        self.assertEqual(self.post('apply', dict(token=token)).status_code, 403)
        self.assertFalse(self.writes)

    def test_preexisting_required_tag_must_still_be_present_before_removal(self):
        self.rules['radarr'][0]['add_tags'].append('UHD')
        self.settings()
        self.linked()
        self.torrent['tags'] = 'old, UHD'
        token = self.job('preview', library='radarr')['token']
        self.qbit.add_tags.side_effect = lambda *_: self.torrent.update(tags='Movie, old')
        result = self.job('apply', token=token)
        self.assertEqual(result['skipped'], 1)
        self.qbit.remove_tags.assert_not_called()
