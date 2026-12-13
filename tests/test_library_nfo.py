"""Torrent -> library NFO repair, using real temporary files and mocked upstream APIs."""

from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from linkcheck.app import create_app
from linkcheck.clients import QbitClient
from linkcheck.config import Config
from linkcheck.torrent_meta import parse_torrent
from tests.test_qui_search_manager import bencode


TRACKER = 'tracker.example'
HEADERS = {'X-LinkCheck-Request': '1'}


class LibraryNfoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.tv, self.movies, self.save = (self.root / p for p in ('tv', 'movies', 'torrents'))
        for folder in (self.tv, self.movies, self.save):
            folder.mkdir()
        self.radarr, self.sonarr, self.qbit = MagicMock(), MagicMock(), MagicMock(spec=QbitClient)
        for name, client in [('RadarrClient', self.radarr), ('SonarrClient', self.sonarr),
                             ('create_torrent_client', self.qbit)]:
            self.enterContext(patch('linkcheck.library_nfo.' + name, return_value=client))
        for method in ('add_torrent_stopped', 'stop_import', 'recheck', 'start_import'):
            self.addCleanup(getattr(self.qbit, method).assert_not_called)
        self.torrents, self.items, self.exports = {}, {}, {}
        self.qbit.torrents.side_effect = lambda: deepcopy(list(self.torrents.values()))
        self.qbit.torrent_by_hash.side_effect = lambda h: deepcopy(self.torrents.get(h))
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/secret-passkey/announce')]
        self.qbit.files.side_effect = lambda h: deepcopy(self.items[h])
        self.qbit.export_torrent.side_effect = self.export
        self.phases = []
        self.rows, self.sources, self.targets, self.videos = [], [], [], []

    def export(self, infohash):
        state = self.worker.status()
        self.phases.append((state['kind'], state['phase']))
        return self.exports[infohash]

    def register_torrent(self, folder, files):
        entries, data = [], b''
        for path in files:
            parts = path.relative_to(folder).parts
            entries.append({b'length': path.stat().st_size, b'path': [p.encode() for p in parts]})
            data += path.read_bytes()
        pieces = b''.join(hashlib.sha1(data[i:i + 16]).digest() for i in range(0, len(data), 16))
        raw = bencode({b'announce': b'https://tracker.example/secret-passkey/announce',
                       b'info': {b'name': folder.name.encode(), b'files': entries,
                                 b'piece length': 16, b'pieces': pieces}})
        meta = parse_torrent(raw)
        h = meta['infohash']
        self.exports[h] = raw
        self.torrents[h] = dict(hash=h, name=folder.name, save_path=str(self.save),
                                state='stalledUP', progress=1, total_size=len(data), amount_left=0)
        self.items[h] = [dict(index=i, name=f['relative_path'], size=f['length'], priority=1, progress=1)
                         for i, f in enumerate(meta['files'])]
        return h

    def prepare(self, library='radarr', *, enabled=True, copy=False, shared_nfo=None):
        series = library == 'sonarr'
        self.title = 'Nordlicht' if series else 'Komet'
        self.folder = self.tv / self.title / 'Staffel 02' if series else self.movies / 'Komet (2025)'
        self.folder.mkdir(parents=True)
        release = self.save / ('Nordlicht.S02.German-GRP' if series else 'Komet.2025.German-GRP')
        torrent_files, snapshot = [], []
        for i in range(1, 3 if series else 2):
            sub = release / f'Folge {i}' if series else release
            sub.mkdir(parents=True)
            title = f'Nordlicht S02E0{i}' if series else self.title
            stem = f'Nordlicht.S02E0{i}-GRP' if series else 'Komet.2025-GRP'
            source_video = sub / (stem + '.mkv')
            source_video.write_bytes(f'Video Folge {i}'.encode())
            torrent_files.append(source_video)
            if not shared_nfo:
                # The film NFO is also named differently from the torrent's MKV.
                nfo = sub / (stem.lower() + ('.NfO' if series else '(2025).NfO'))
                nfo.write_bytes(f'NFO {i}'.encode())
                torrent_files.append(nfo)
                self.sources.append(nfo)
            video = self.folder / (title + ' [HD].mkv')
            if copy:
                video.write_bytes(source_video.read_bytes())
            else:
                video.hardlink_to(source_video)
            self.videos.append(video)
            fields = dict(id=i, title=title)
            if series:
                fields.update(series_id=88, series_title=self.title, season=2,
                              episodes=[dict(id=10 + i, number=i, season=2)])
            self.rows.append(dict(fields, path=str(self.folder.parent if series else self.folder), hasFile=True,
                                  movieFile=dict(id=i, path=str(video), size=video.stat().st_size)))
            status = dict(status='copy' if copy else 'linked', torrent_names=[release.name])
            snapshot.append(dict(fields, path=str(video), statuses={TRACKER: status}))
        if shared_nfo:
            nfo = release / shared_nfo
            nfo.parent.mkdir(exist_ok=True)
            nfo.write_bytes(b'Original release NFO')
            self.sources.append(nfo)
            torrent_files.append(nfo)
        self.targets = [self.folder / src.name for src in self.sources]
        self.infohash = self.register_torrent(release, torrent_files)
        self.radarr.movies.side_effect = lambda: deepcopy(self.rows)
        self.sonarr.series_files.side_effect = lambda _: deepcopy(self.rows)
        self.scope = dict(library=library, tracker_ids=[TRACKER])
        self.scope.update(dict(series_id=88) if series else dict(movie_id=1))
        cfg = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
                     'http://qbit.example', '', '', str(self.root), str(self.movies), str(self.save),
                     str(self.root / 'config'), repair_enabled=enabled, sonarr_url='http://sonarr.example',
                     sonarr_api_key='sonarr-secret', series_root=str(self.tv))
        app = create_app(cfg)
        self.client = app.test_client()
        self.worker = app.extensions['linkcheck_manager']
        self.store = app.extensions['linkcheck_store']
        self.addCleanup(self.store.close)
        self.addCleanup(self.join)
        self.store.register_trackers([TRACKER, 'other.example'])
        self.store.set_preferences([TRACKER], 'any')
        self.store.set_snapshot(dict(movies=snapshot), library)

    def join(self):
        if self.worker.thread:
            self.worker.thread.join(10)
            self.assertFalse(self.worker.thread.is_alive())

    def post(self, action, body, status=202, headers=HEADERS):
        response = self.client.post('/api/nfo/' + action, json=body, headers=headers)
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        if status != 202:
            return
        self.assertTrue(response.json['started'])
        self.join()
        state = self.client.get('/api/state')
        self.assertEqual(state.status_code, 200)
        self.assertNotIn(b'secret-passkey', state.data)
        self.assertNotIn(self.infohash.encode(), state.data)
        self.assertEqual(state.json['scan']['kind'], 'nfo_repair_' + action)
        return state.json['nfo_repair']

    def assert_scope(self, value):
        self.assertEqual(value['library'], self.scope['library'])
        self.assertEqual(value['movie_id'], self.scope.get('movie_id'))
        self.assertEqual(value['series_id'], self.scope.get('series_id'))
        self.assertEqual(value['title'], self.title)

    def plan(self):
        state = self.post('plan', self.scope)
        self.assertIsNone(state['error'], state)
        self.assertIsNone(state['result'])
        plan = state['plan']
        self.assert_scope(state)
        self.assert_scope(plan)
        self.assertEqual(plan['tracker_ids'], [TRACKER])
        self.assertTrue(plan['expires_at'])
        return plan

    def apply(self, plan):
        state = self.post('apply', dict(plan_id=plan['id']))
        self.assertIsNone(state['plan'])
        self.assert_scope(state)
        return state['result']

    def assert_success(self):
        contents = [f.read_bytes() for f in self.sources]
        before = [f.stat().st_ino for f in self.videos]
        plan = self.plan()
        self.assertEqual(plan['warnings'], [])
        self.assertEqual([(f['source'], f['target']) for f in plan['files']],
                         [(str(a), str(b)) for a, b in zip(self.sources, self.targets)])
        self.assertTrue(all(f['title'] for f in plan['files']))
        self.assertFalse(any(f.exists() for f in self.targets))
        self.assertIn(('nfo_repair_plan', 'nfo_repair_plan'), self.phases)
        self.assertEqual(self.apply(plan), dict(linked=len(self.sources), skipped=0, warnings=[]))
        self.assertIn(('nfo_repair_apply', 'nfo_repair_apply'), self.phases)
        self.assertEqual([f.stat().st_ino for f in self.videos], before)
        self.assertEqual([f.read_bytes() for f in self.sources], contents)
        for src, dst in zip(self.sources, self.targets):
            self.assertTrue(src.samefile(dst))
        self.assertCountEqual([f.name for f in self.folder.iterdir() if f.suffix.lower() == '.nfo'],
                              [f.name for f in self.sources])
        self.post('apply', dict(plan_id=plan['id']), 409)

    def test_radarr_links_original_release_nfo_only_after_confirmation(self):
        self.prepare()
        self.assert_success()
        self.sonarr.series_files.assert_not_called()

    def test_radarr_links_release_nfo_from_subdirectory(self):
        self.prepare(shared_nfo='NFO/Komet.Original-GRP.NFO')
        self.assert_success()
        self.assertFalse((self.folder / 'NFO').exists())

    def test_one_original_pack_nfo_is_linked_once_in_season_folder(self):
        self.prepare('sonarr', shared_nfo='Nordlicht.S02.Complete-GRP.NfO')
        self.assert_success()
        self.assertTrue((self.folder / 'Nordlicht.S02.Complete-GRP.NfO').samefile(self.sources[0]))

    def test_pack_nfo_requires_every_episode_to_match(self):
        self.prepare('sonarr', shared_nfo='Nordlicht.S02.Complete-GRP.NfO', copy=True)
        self.videos[1].write_bytes(b'Video Folge X')
        self.assertFalse(self.plan()['files'])
        self.assertFalse(self.targets[0].exists())

    def test_pack_nfo_for_different_season_is_rejected(self):
        self.prepare('sonarr', shared_nfo='Nordlicht.S03.Complete-GRP.NfO')
        self.assertFalse(self.plan()['files'])
        self.assertFalse(self.targets[0].exists())

    def test_sonarr_links_matching_episode_nfos_from_nested_pack(self):
        self.prepare('sonarr')
        self.assert_success()
        self.radarr.movies.assert_not_called()
        self.sonarr.library.assert_not_called()
        self.assertTrue(all(c.args == (88,) for c in self.sonarr.series_files.call_args_list))

    def test_identical_video_copy_can_supply_nfo_after_verification(self):
        self.prepare(copy=True)
        self.assert_success()

    def test_different_video_with_same_size_is_rejected(self):
        self.prepare(copy=True)
        self.videos[0].write_bytes(b'Video Folge X')
        self.assertFalse(self.plan()['files'])
        self.assertFalse(self.targets[0].exists())

    def test_wrong_nfo_bytes_fail_even_with_video_hardlink(self):
        self.prepare()
        self.sources[0].write_bytes(b'other')
        self.assertFalse(self.plan()['files'])
        self.assertFalse(self.targets[0].exists())

    def test_unselected_torrent_file_is_not_linked(self):
        self.prepare()
        self.items[self.infohash][1]['priority'] = 0
        self.assertFalse(self.plan()['files'])

    def test_incomplete_download_is_not_touched(self):
        self.prepare()
        self.torrents[self.infohash].update(state='stalledDL', progress=0.99, amount_left=1)
        self.assertFalse(self.plan()['files'])

    def test_existing_radarr_nfo_is_preserved(self):
        self.prepare()
        old = self.videos[0].with_suffix('.nfo')
        old.write_bytes(b'keep me')
        self.assertFalse(self.plan()['files'])
        self.assertEqual(old.read_bytes(), b'keep me')
        self.assertFalse(self.targets[0].exists())

    def test_existing_episode_nfo_skips_only_that_episode(self):
        self.prepare('sonarr')
        old = self.videos[0].with_suffix('.nfo')
        old.write_bytes(b'keep me')
        plan = self.plan()
        self.assertEqual([f['target'] for f in plan['files']], [str(self.targets[1])])
        self.assertEqual(self.apply(plan)['linked'], 1)
        self.assertTrue(self.targets[1].samefile(self.sources[1]))
        self.assertFalse(self.targets[0].exists())
        self.assertEqual(old.read_bytes(), b'keep me')

    def test_changed_source_after_preview_is_not_linked(self):
        self.prepare()
        plan = self.plan()
        self.sources[0].write_bytes(b'other')
        result = self.apply(plan)
        self.assertEqual((result['linked'], result['skipped']), (0, 1))
        self.assertFalse(self.targets[0].exists())

    def test_new_target_after_preview_is_not_overwritten(self):
        self.prepare()
        plan = self.plan()
        self.targets[0].write_bytes(b'keep me')
        self.assertEqual(self.apply(plan)['linked'], 0)
        self.assertEqual(self.targets[0].read_bytes(), b'keep me')
        self.assertEqual(self.sources[0].read_bytes(), b'NFO 1')
        self.assertFalse(self.targets[0].samefile(self.sources[0]))

    def test_foreign_tracker_never_exports_or_links(self):
        self.prepare()
        self.qbit.trackers.return_value = [dict(url='https://other.example/announce')]
        self.assertFalse(self.plan()['files'])
        self.qbit.export_torrent.assert_not_called()

    def test_changed_tracker_blocks_application(self):
        self.prepare()
        plan = self.plan()
        self.qbit.trackers.return_value = [dict(url='https://other.example/announce')]
        self.assertEqual(self.apply(plan)['linked'], 0)
        self.assertFalse(self.targets[0].exists())

    def test_conflicting_torrents_do_not_pick_a_release_arbitrarily(self):
        self.prepare()
        folder = self.save / 'Komet.2025.German-OTHER'
        folder.mkdir()
        video = folder / 'Komet.2025-OTHER.mkv'
        video.hardlink_to(self.videos[0])
        nfo = video.with_suffix('.nfo')
        nfo.write_bytes(b'other release')
        self.register_torrent(folder, [video, nfo])
        snapshot = self.store.snapshot()
        snapshot['movies'][0]['statuses'][TRACKER]['torrent_names'].append(folder.name)
        self.store.set_snapshot(snapshot)
        self.assertFalse(self.plan()['files'])
        self.assertFalse(self.targets[0].exists())
        self.assertFalse((self.folder / nfo.name).exists())

    def test_wrong_movie_from_radarr_cannot_supply_a_plan(self):
        self.prepare()
        self.rows[0]['id'] = 99
        state = self.post('plan', self.scope)
        self.assertFalse((state['plan'] or {}).get('files'))
        self.qbit.export_torrent.assert_not_called()

    def test_wrong_series_from_sonarr_cannot_supply_a_plan(self):
        self.prepare('sonarr')
        for row in self.rows:
            row['series_id'] = 99
        state = self.post('plan', self.scope)
        self.assertFalse((state['plan'] or {}).get('files'))
        self.qbit.export_torrent.assert_not_called()

    def test_read_only_permits_plan_but_blocks_confirmation(self):
        self.prepare(enabled=False)
        plan = self.plan()
        self.assertEqual(len(plan['files']), 1)
        self.post('apply', dict(plan_id=plan['id']), 403)
        self.assertFalse(self.targets[0].exists())

    def test_scope_and_origin_rejected_before_upstream_reads(self):
        self.prepare()
        for invalid in (dict(movie_id=True), dict(movie_id=0), dict(movie_id='1'), dict(library='other'),
                        dict(library='sonarr'), dict(series_id=88), dict(tracker_ids=[])):
            self.post('plan', {**self.scope, **invalid}, 400)
        self.post('plan', self.scope, 403, headers={**HEADERS, 'Origin': 'http://other.example'})
        self.post('plan', dict(self.scope, movie_id=42), 409)
        self.post('plan', dict(self.scope, tracker_ids=['unknown.example']), 409)
        self.radarr.movies.assert_not_called()
        self.qbit.torrents.assert_not_called()

    def test_confirmation_does_not_accept_target_overrides(self):
        self.prepare()
        plan = self.plan()
        self.post('apply', dict(plan_id=plan['id'], target='evil.nfo'), 400)
        self.post('apply', dict(plan_id='wrong'), 409)
        self.post('apply', dict(plan_id=plan['id']), 403, headers={})
        self.assertFalse(self.targets[0].exists())

    def test_plan_tokens_are_bound_to_their_direction(self):
        self.prepare('sonarr')
        library_plan = self.plan()
        self.assertEqual(len(library_plan['files']), 2)
        # Switch the fixture to missing torrent-side NFOs and obtain a real
        # second plan, leaving the first plan pending on its own endpoint.
        for src, dst in zip(self.sources, self.targets):
            dst.write_bytes(src.read_bytes())
            src.unlink()
        for item in self.items[self.infohash]:
            if item['name'].lower().endswith('.nfo'):
                item['progress'] = 0
        self.torrents[self.infohash].update(state='stoppedDL', progress=0.97, amount_left=10)
        with patch('linkcheck.sonarr_nfo.SonarrClient', return_value=self.sonarr), \
                patch('linkcheck.sonarr_nfo.create_torrent_client', return_value=self.qbit):
            response = self.client.post('/api/sonarr/nfo/plan', headers=HEADERS,
                                        json=dict(series_id=88, tracker_ids=[TRACKER]))
            self.assertEqual(response.status_code, 202)
            self.join()
        state = self.client.get('/api/state').json
        torrent_plan = state['nfo']['plan']
        self.assertEqual(len(torrent_plan['files']), 2)
        self.assertEqual(state['nfo_repair']['plan']['id'], library_plan['id'])
        self.post('apply', dict(plan_id=torrent_plan['id']), 409)
        response = self.client.post('/api/sonarr/nfo/apply', headers=HEADERS, json=dict(plan_id=library_plan['id']))
        self.assertEqual(response.status_code, 409)
        self.assertFalse(any(f.exists() for f in self.sources))
        self.assertTrue(all(f.exists() for f in self.targets))
