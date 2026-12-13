"""Scoped Sonarr imports across the HTTP boundary, worker and filesystem."""

from copy import deepcopy
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from linkcheck.app import create_app
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.torrent_import_plan import verify_import_plan
from linkcheck.torrent_meta import parse_torrent
from tests.test_qui_search_manager import bencode


def release(items):
    data = b''.join(payload for path, payload in items)
    return bencode({b'announce': b'https://tracker.example/announce', b'info': {
        b'name': b'Nordlicht',
        b'piece length': 8,
        b'pieces': b''.join(hashlib.sha1(data[i:i + 8]).digest() for i in range(0, len(data), 8)),
        b'files': [{b'length': len(payload), b'path': path.encode().split(b'/')} for path, payload in items],
    }})


class ScopedImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        self.root = data / 'tv' / 'Nordlicht'
        self.save = data / 'torrents' / 'Series'
        self.save.parent.mkdir()
        (data / 'movies').mkdir()
        self.cfg = Config('http://radarr.example', 'http://radarr.example', 'secret',
            'http://qbit.example', '', '', str(data), str(data / 'movies'), str(self.save.parent),
            str(data / 'config'), repair_enabled=True, sonarr_url='http://sonarr.example',
            sonarr_api_key='example', series_root=str(self.root.parent))
        self.rows, self.items, saved = [], [], []
        for i, (season, number) in enumerate([(1, 1), (2, 1), (2, 2), (0, 1)], 1):
            payload = b'contents-' + bytes([i])
            video = self.root / f'Season {season}' / f'Sonarr episode {i}.mkv'
            video.parent.mkdir(parents=True, exist_ok=True)
            video.write_bytes(payload)
            self.items.append((f'S{season:02d}/Original.S{season:02d}E{number:02d}.mkv', payload))
            episode = dict(id=i, series_id=88, season=season, series_title='Nordlicht', tvdb_id=991,
                           episodes=[dict(number=number, season=season, id=i, title='Episode')])
            self.rows.append(dict(episode, hasFile=True, path=str(self.root),
                                  movieFile=dict(id=i, path=str(video), size=len(payload))))
            saved.append(dict(deepcopy(episode), path=str(video), statuses={}))
        self.api = MagicMock()
        self.api.series_files.side_effect = lambda sid: deepcopy(self.rows) if sid == 88 else []
        self.enterContext(patch('linkcheck.torrent_import_plan.SonarrClient', return_value=self.api))
        self.qbit = MagicMock()
        self.qbit.import_options.return_value = dict(categories=[dict(name='TV', save_path='')], tags=['ready'])
        self.qbit.torrent_by_hash.return_value = None
        for module in ('torrent_import_manager', 'torrent_import_fs'):
            self.enterContext(patch(f'linkcheck.{module}.QbitClient', return_value=self.qbit))
        self.enterContext(patch('linkcheck.torrent_import_fs._POLL_SECONDS', 0))
        app = create_app(self.cfg)
        self.client = app.test_client()
        self.store = app.extensions['linkcheck_store']
        self.worker = app.extensions['linkcheck_manager']
        self.manager = app.extensions['linkcheck_imports']
        self.addCleanup(self.store.close)
        self.addCleanup(self.join)
        self.store.set_snapshot(dict(movies=saved), 'sonarr')
        self.store.set_snapshot(dict(movies=[dict(id=1, title='Film')]))
        self.headers = {'X-LinkCheck-Request': '1'}

    def join(self):
        if self.worker.thread:
            self.worker.thread.join(10)
            self.assertFalse(self.worker.thread.is_alive())

    def preview(self, scope, items, code=202, **extra):
        data = dict(library='sonarr', series_scope=json.dumps(scope), category='TV', tags='["ready"]',
                    save_path=str(self.save), torrent=(BytesIO(release(items)), 'example.torrent'))
        response = self.client.post('/api/torrent-import/plan', headers=self.headers, data={**data, **extra})
        self.assertEqual(response.status_code, code, response.json)
        self.join()
        return self.manager.public()['plan']

    def apply(self, plan):
        response = self.client.post('/api/torrent-import/apply', headers=self.headers, json={'plan_id': plan['id']})
        self.assertEqual(response.status_code, 202, response.json)
        self.join()

    def test_season_does_not_need_first_episode_and_supports_specials(self):
        for season, index in ((2, 2), (0, 3)):
            scope = dict(series_id=88, season=season)
            plan = self.preview(scope, [self.items[index]])
            self.assertIsNotNone(plan, self.worker.state)
            self.assertEqual(plan['title'], f'Nordlicht · Staffel {season}')
            self.assertEqual(plan['movie_id'], index + 1)
            self.assertEqual(plan['series_scope'], scope)
            self.assertEqual(plan['files'][0]['source'], self.rows[index]['movieFile']['path'])
        self.assertFalse(self.save.exists())
        self.qbit.add_torrent_stopped.assert_not_called()

    def test_rejects_bad_or_mixed_scope_before_reading_sonarr(self):
        scope = dict(series_id=88, season=2)
        for value, extra in [(scope, {'library': 'radarr'}), (scope, {'movie_id': 1}),
                             ({**scope, 'season': True}, {}), ({**scope, 'path': str(self.root)}, {})]:
            self.assertIsNone(self.preview(value, self.items, 400, **extra))
        self.assertIsNone(self.preview({'series_id': 99}, self.items, 409))
        self.api.series_files.assert_not_called()

    def test_block_cross_season_and_unscanned_sibling(self):
        scope = dict(series_id=88, season=2)
        self.assertIsNone(self.preview(scope, self.items[:2]))
        self.assertEqual(self.worker.state['phase'], 'error')
        saved = self.store.snapshot('sonarr')
        del saved['movies'][2]
        self.store.set_snapshot(saved, 'sonarr')
        self.assertIsNone(self.preview(scope, self.items[1:3]))
        self.assertEqual(self.worker.state['phase'], 'error')
        self.assertFalse(self.save.exists())
        self.qbit.add_torrent_stopped.assert_not_called()

    def test_secondary_reassignment_invalidates_plan(self):
        plan = self.preview(dict(series_id=88), self.items[:3])
        self.assertIsNotNone(plan, self.worker.state)
        self.rows[2]['episodes'][0]['id'] = 999
        self.apply(plan)
        self.assertEqual(self.worker.state['phase'], 'error')
        self.assertFalse(self.save.exists())
        self.qbit.add_torrent_stopped.assert_not_called()

    def test_series_folder_cannot_be_widened_to_entire_library(self):
        self.assertIsNotNone(self.preview(dict(series_id=88), self.items[:3]), self.worker.state)
        plan = deepcopy(self.manager._plan)
        plan['series_folder'] = self.cfg.series_root
        with self.assertRaises(ClientError):
            verify_import_plan(self.cfg, plan, None, None)

    def test_multi_season_import_rechecks_and_links_all_matched_episodes(self):
        scope, items = dict(series_id=88), self.items[:3]
        plan = self.preview(scope, items)
        self.assertIsNotNone(plan, self.worker.state)
        self.assertEqual(plan['title'], 'Nordlicht · Serie')
        self.assertIn('Serienpack mit 3 Videodateien aus 2 Staffeln', plan['warnings'][0])
        self.assertEqual(plan['tags'], ['ready'])
        self.assertFalse(self.save.exists())
        meta = parse_torrent(release(items))
        self.qbit.files.return_value = [dict(name=f['relative_path'], size=f['length'], progress=1, priority=1)
                                        for f in meta['files']]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/announce')]
        state = {'phase': None}
        self.qbit.add_torrent_stopped.side_effect = lambda *a, **k: state.update(phase='stoppedUP')
        self.qbit.recheck.side_effect = lambda *_: state.update(phase='checkingUP')
        self.qbit.start_import.side_effect = lambda *_: state.update(phase='stalledUP')

        def torrent(infohash):
            if state['phase'] is None:
                return None
            value = dict(hash=infohash, state=state['phase'], save_path=str(self.save), download_path='',
                         auto_tmm=False, category='TV', tags='ready', progress=1, amount_left=0,
                         total_size=meta['total_length'])
            if state['phase'] == 'checkingUP':
                state['phase'] = 'stoppedUP'
            return value

        self.qbit.torrent_by_hash.side_effect = torrent
        self.apply(plan)
        self.assertEqual(self.worker.state['phase'], 'complete', self.worker.state)
        self.assertEqual(self.manager.public()['result']['series_scope'], scope)
        self.qbit.start_import.assert_called_once_with(meta['infohash'])
        saved = self.store.snapshot('sonarr')['movies']
        for original, file in zip(saved, meta['files']):
            self.assertTrue(Path(original['path']).samefile(self.save / file['relative_path']))
            self.assertEqual(original['statuses']['tracker.example']['status'], 'linked')
        self.assertEqual(saved[3]['statuses'], {})
        self.assertEqual(self.store.snapshot(), dict(movies=[dict(id=1, title='Film')]))
