"""Exercise the real upload, planner, piece verifier, hardlinks and manager."""

from copy import deepcopy
from dataclasses import replace
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from linkcheck.app import create_app
from linkcheck.config import Config
from linkcheck.clients import create_torrent_client
from linkcheck.store import Store
from tests.test_qui_torrents import Response


def _bencode(value):
    if isinstance(value, bytes):
        return str(len(value)).encode() + b':' + value
    if isinstance(value, int):
        return b'i' + str(value).encode() + b'e'
    if isinstance(value, list):
        return b'l' + b''.join(_bencode(item) for item in value) + b'e'
    return b'd' + b''.join(_bencode(key) + _bencode(value[key]) for key in sorted(value)) + b'e'


class TorrentImportIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.movies = self.root / 'movies'
        self.torrents = self.root / 'torrents'
        self.config_dir = self.root / 'config'
        for directory in (self.movies, self.torrents, self.config_dir):
            directory.mkdir()
        self.film = self.movies / 'Radarr Film (2024)'
        self.film.mkdir()
        self.save_path = self.torrents / 'explicit-user-choice' / 'nested'
        self.source = self.film / 'Exact Radarr Name (2024).mkv'
        self.source.write_bytes(b'Video bytes cross into the subtitle piece.')
        self.subtitle = self.film / 'Exact Radarr Name (2024).de.forced.srt'
        self.subtitle.write_bytes(b'1\n00:00:00,000 --> 00:00:02,000\nHallo!')
        self.nfo = self.film / 'Original.Release.NFO'
        self.nfo.write_bytes(b'Original release NFO content')
        self.config = Config('http://radarr', 'http://radarr', 'private-key',
                             'http://qbit', 'user', 'private-password', str(self.root),
                             str(self.movies), str(self.torrents), str(self.config_dir), repair_enabled=True)
        self.store = Store(self.config_dir / 'state.sqlite3')
        self.snapshot = dict(scanned_at='previous-full-scan', complete=True, warnings=[],
                             movies=[dict(id=7, title='Radarr Film', path=str(self.source), statuses={})])
        self.store.set_snapshot(self.snapshot)
        self.expected_files = []
        self.expected_missing = []
        self.torrent_bytes = b''
        self.infohash = ''
        self.submissions = []
        self.qbit_calls = []
        self.added = False
        self.started = False
        self.checking_polls = 0
        self.radarr_reads = 0
        self.headers = {'X-LinkCheck-Request': '1'}
        owner = self

        class Radarr:
            def movies(self):
                owner.radarr_reads += 1
                return [dict(id=7, title='Radarr Film', hasFile=True, movieFile=dict(path=str(owner.source)))]

            def close(self):
                pass

        class Qbit:
            def login(self):
                owner.qbit_calls.append('login')

            def import_preflight(self):
                owner.qbit_calls.append('preflight')

            def import_options(self):
                return dict(categories=[dict(name='Archive', save_path='/category/default/must/not/be/used')],
                            tags=['seed', 'verified'])

            def torrent_by_hash(self, infohash):
                owner.assertEqual(infohash, owner.infohash)
                if not owner.added:
                    return None
                left = sum(row['length'] for row in owner.expected_missing)
                total = sum(len(content) for _, _, content in owner.expected_files) + left
                state = ('checkingUP' if owner.checking_polls else
                         ('downloading' if left else 'uploading') if owner.started else
                         'stoppedDL' if left else 'stoppedUP')
                if owner.checking_polls:
                    owner.checking_polls -= 1
                return dict(hash=infohash, state=state, save_path=str(owner.save_path), download_path='',
                            auto_tmm=False, category='Archive', tags='seed, verified', progress=(total-left)/total,
                            amount_left=left, total_size=total)

            def add_torrent_stopped(self, data, save_path, category, tags):
                owner.qbit_calls.append('add_stopped')
                owner.submissions.append(dict(data=data, save_path=save_path, category=category, tags=tags))
                # The actual filesystem work must finish before qBit receives the upload.
                for source, relative, _ in owner.expected_files:
                    owner.assertTrue(os.path.samefile(source, owner.save_path / relative))
                for missing in owner.expected_missing:
                    owner.assertFalse((owner.save_path / missing['relative_path']).exists())
                owner.added = True

            def recheck(self, infohash):
                owner.assertEqual(infohash, owner.infohash)
                owner.qbit_calls.append('recheck')
                owner.checking_polls = 1

            def start_import(self, infohash):
                owner.assertEqual(infohash, owner.infohash)
                owner.assertEqual(owner.checking_polls, 0)
                owner.qbit_calls.append('start')
                owner.started = True

            def files(self, infohash):
                owner.assertEqual(infohash, owner.infohash)
                return ([dict(name=relative, size=len(content), progress=1, priority=1)
                        for _, relative, content in owner.expected_files] +
                        [dict(name=row['relative_path'], size=row['length'], progress=0, priority=1) for row in owner.expected_missing])

            def trackers(self, infohash):
                owner.assertEqual(infohash, owner.infohash)
                return [dict(url='https://announce.rocket.example/private-passkey/announce')]

            def stop_import(self, infohash):
                owner.qbit_calls.append('stop')

            def close(self):
                owner.qbit_calls.append('close')

        self.patches = [patch('linkcheck.torrent_import_plan.RadarrClient', return_value=Radarr()),
                        patch('linkcheck.torrent_import_manager.QbitClient', side_effect=lambda config: Qbit()),
                        patch('linkcheck.torrent_import_fs.QbitClient', side_effect=lambda config: Qbit()),
                        patch('linkcheck.torrent_import_fs._POLL_SECONDS', 0)]
        for item in self.patches:
            item.start()
        self.app = create_app(self.config, self.store, scanner=lambda *args, **kwargs: self.snapshot)
        self.client = self.app.test_client()
        self.scans = self.app.extensions['linkcheck_manager']

    def tearDown(self):
        self.scans.stop()
        self.join()
        for item in reversed(self.patches):
            item.stop()
        self.store.close()
        self.tmp.cleanup()

    def join(self):
        if self.scans.thread:
            self.scans.thread.join(timeout=10)
            self.assertFalse(self.scans.thread.is_alive(), 'Import worker did not finish')

    def run_import(self, single, missing_kind=None):
        source_nfo_name = self.nfo.name
        if missing_kind:
            self.source.write_bytes(b'v' * 396)
            self.subtitle.unlink()
            self.nfo.unlink()
            torrent_name = 'Original.Release'
            self.expected_files = [(self.source, torrent_name + '/Release.Video.mkv', self.source.read_bytes())]
            relative = torrent_name + ('/Release.NFO' if missing_kind == 'nfo' else '/Release.fr.srt')
            self.expected_missing = [dict(relative_path=relative, length=4, kind=missing_kind)]
        elif single:
            torrent_name = 'Unchanged.Original.mkv'
            self.expected_files = [(self.source, torrent_name, self.source.read_bytes())]
        else:
            torrent_name = 'Original.Release'
            self.expected_files = [(self.source, torrent_name + '/Release.Video.mkv', self.source.read_bytes()),
                                   (self.subtitle, torrent_name + '/Subs/Release.Video.de.forced.srt', self.subtitle.read_bytes()),
                                   (self.nfo, torrent_name + '/Metadata/Original.Release.NFO', self.nfo.read_bytes())]
        all_bytes = b''.join(content for _, _, content in self.expected_files) + b'nfo!' * len(self.expected_missing)
        # A piece boundary deliberately crosses the MKV/subtitle boundary.
        piece_length = 4 if missing_kind else len(self.source.read_bytes()) + 3
        info = {b'name': torrent_name.encode(), b'piece length': piece_length,
                b'pieces': b''.join(hashlib.sha1(all_bytes[index:index + piece_length]).digest()
                                   for index in range(0, len(all_bytes), piece_length))}
        if single:
            info[b'length'] = len(all_bytes)
        else:
            info[b'files'] = [{b'path': [part.encode() for part in relative.split('/')[1:]], b'length': len(content)}
                              for _, relative, content in self.expected_files]
            info[b'files'].extend({b'path': [part.encode() for part in row['relative_path'].split('/')[1:]], b'length': row['length']}
                                 for row in self.expected_missing)
        self.infohash = hashlib.sha1(_bencode(info)).hexdigest()
        self.torrent_bytes = _bencode({b'announce': b'https://announce.rocket.example/private-passkey/announce', b'info': info})
        originals = {path: (path.read_bytes(), path.stat()) for path in (self.source, self.subtitle, self.nfo) if path.exists()}
        before_snapshot = deepcopy(self.store.snapshot())
        before_media_paths = sorted(str(path) for directory in (self.movies, self.torrents) for path in directory.rglob('*'))
        response = self.client.post('/api/torrent-import/plan', headers=self.headers,
            data=dict(movie_id='7', category='Archive', tags=json.dumps(['verified', 'seed']),
                      save_path=str(self.save_path), torrent=(BytesIO(self.torrent_bytes), 'selected.torrent')),
            content_type='multipart/form-data')
        self.assertEqual(response.status_code, 202, response.json)
        self.join()
        response = self.client.get('/api/state')
        state = response.json
        self.assertEqual(state['scan']['phase'], 'complete', state['torrent_import'])
        preview = state['torrent_import']['plan']
        self.assertIsNotNone(preview, state['torrent_import'])
        self.assertEqual(preview['save_path'], str(self.save_path))
        self.assertEqual(preview['category'], 'Archive')
        self.assertEqual(preview['tags'], ['seed', 'verified'])
        self.assertEqual(preview['tracker_domains'], ['announce.rocket.example'])
        self.assertEqual(len(preview['files']), len(self.expected_files))
        self.assertEqual(preview['missing_files'], self.expected_missing)
        self.assertEqual([(item['source'], item['target']) for item in preview['files']],
                         [(str(source), str(self.save_path / relative)) for source, relative, _ in self.expected_files])
        self.assertTrue(all(item['action'] == 'link' for item in preview['files']))
        self.assertNotIn('private-passkey', response.get_data(as_text=True))
        self.assertNotIn('torrent_bytes', preview)
        self.assertEqual(self.submissions, [])
        self.assertFalse(self.save_path.exists())
        self.assertEqual(self.store.snapshot(), before_snapshot)
        self.assertEqual(sorted(str(path) for directory in (self.movies, self.torrents) for path in directory.rglob('*')),
                         before_media_paths)
        for path, (content, original) in originals.items():
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual((path.stat().st_ino, path.stat().st_nlink), (original.st_ino, original.st_nlink))

        response = self.client.post('/api/torrent-import/apply', json={'plan_id': preview['id']}, headers=self.headers)
        self.assertEqual(response.status_code, 202, response.json)
        self.join()
        state = self.client.get('/api/state').json
        self.assertEqual(state['scan']['phase'], 'complete', state['torrent_import'])
        self.assertIsNone(state['torrent_import']['error'])
        self.assertIsNone(state['torrent_import']['plan'])
        result = state['torrent_import']['result']
        self.assertTrue(result['verified'])
        self.assertFalse(result['stopped'])
        self.assertTrue(result['started'])
        self.assertEqual(result['complete'], not bool(missing_kind))
        self.assertEqual(result['progress'], .99 if missing_kind else 1.0)
        self.assertEqual(result['missing_nfo_count'], int(missing_kind == 'nfo'))
        self.assertEqual(result['missing_subtitle_count'], int(missing_kind == 'subtitle'))
        self.assertEqual(result['linked_count'], len(self.expected_files))
        self.assertEqual(result['save_path'], str(self.save_path))
        self.assertEqual(result['category'], 'Archive')
        self.assertEqual(result['tags'], ['seed', 'verified'])
        self.assertEqual(self.submissions, [dict(data=self.torrent_bytes, save_path=str(self.save_path),
                                                category='Archive', tags=['seed', 'verified'])])
        self.assertEqual(self.qbit_calls.count('add_stopped'), 1)
        self.assertEqual(self.qbit_calls.count('recheck'), 1)
        self.assertEqual(self.qbit_calls.count('start'), 1)
        self.assertNotIn('stop', self.qbit_calls)
        self.assertGreaterEqual(self.radarr_reads, 2)  # preview plus fresh live validation on apply
        for source, relative, content in self.expected_files:
            target = self.save_path / relative
            self.assertTrue(os.path.samefile(source, target))
            self.assertEqual(target.read_bytes(), content)
            self.assertEqual((target.stat().st_dev, target.stat().st_ino),
                             (source.stat().st_dev, source.stat().st_ino))
            self.assertEqual(source.stat().st_nlink, originals[source][1].st_nlink + 1)
        for path, (content, original) in originals.items():
            current = path.stat()
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual((current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_mode),
                             (original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns, original.st_mode))
        self.assertEqual(self.source.name, 'Exact Radarr Name (2024).mkv')
        self.assertEqual(self.nfo.name, source_nfo_name)
        self.assertEqual(list((self.config_dir / 'imports').glob('*.json')), [])
        saved = self.store.snapshot()
        self.assertEqual(saved['scanned_at'], 'previous-full-scan')
        self.assertEqual(saved['movies'][0]['statuses']['announce.rocket.example']['status'], 'linked')
        self.assertEqual(saved['movies'][0]['path'], str(self.source))
        self.assertNotIn('gestoppt', saved['movies'][0]['statuses']['announce.rocket.example']['reason'])
        for missing in self.expected_missing:
            self.assertFalse((self.save_path / missing['relative_path']).exists())

    def test_multi_file_upload_preview_and_apply_real_hardlinks_then_start(self):
        self.run_import(single=False)

    def test_single_file_upload_keeps_direct_original_target_then_start(self):
        self.run_import(single=True)

    def test_aligned_missing_nfo_is_downloaded_only_after_99_percent_and_complete_video(self):
        self.run_import(single=False, missing_kind='nfo')

    def test_aligned_missing_subtitle_is_downloaded_only_after_99_percent_and_complete_video(self):
        self.run_import(single=False, missing_kind='subtitle')

    def test_multi_file_upload_links_renamed_radarr_nfo_under_original_torrent_name(self):
        renamed = self.source.with_suffix('.nfo')
        self.nfo.rename(renamed)
        self.nfo = renamed
        self.run_import(single=False)
        target = self.save_path / 'Original.Release/Metadata/Original.Release.NFO'
        self.assertTrue(os.path.samefile(renamed, target))
        self.assertEqual(target.name, 'Original.Release.NFO')
        self.assertEqual(renamed.name, 'Exact Radarr Name (2024).nfo')
        self.assertTrue(renamed.exists())


class QuiTorrentImportIntegrationTests(TorrentImportIntegrationTests):
    """Same real file/plan/apply assertions through native Qui HTTP contracts."""

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, torrent_backend='qui', qui_url='https://qui.example/base',
                              qui_api_key='private-qui-key', qui_instance_id=3)
        self.initial_check_polls = 0
        self.last_observed_state = None
        owner = self

        class QuiSession:
            def __init__(self):
                self.headers = {}
                self.trust_env = True

            def close(self):
                pass

            def request(self, method, url, **kwargs):
                owner.assertFalse(self.trust_env)
                owner.assertEqual(self.headers, {'X-API-Key': 'private-qui-key'})
                owner.assertFalse(kwargs['allow_redirects'])
                prefix = 'https://qui.example/base/api/'
                owner.assertTrue(url.startswith(prefix), 'No direct qBit or tracker requests allowed')
                route = url[len(prefix):]
                if method == 'GET':
                    if route == 'instances':
                        return Response([{'id': 3, 'isActive': True}])
                    if route == 'instances/3/app-info':
                        return Response({'version': 'v5.0.0', 'webAPIVersion': '2.11.0'})
                    if route == 'instances/3/preferences':
                        return Response([{'key': key, 'value': False} for key in
                            ('incomplete_files_ext', 'autorun_enabled', 'autorun_on_torrent_added_enabled')])
                    if route == 'instances/3/categories':
                        return Response({'Archive': {'name': 'Archive', 'savePath': '/unused/category/default'}})
                    if route == 'instances/3/tags':
                        return Response(['seed', 'verified'])
                    if route == 'instances/3/torrents':
                        owner.assertEqual(json.loads(kwargs['params']['filters']), {'hashes': [owner.infohash]})
                        rows = []
                        if owner.added:
                            left = sum(row['length'] for row in owner.expected_missing)
                            total = sum(len(content) for _, _, content in owner.expected_files) + left
                            state = ('downloading' if left else 'uploading') if owner.started else ('stoppedDL' if left else 'stoppedUP')
                            if owner.initial_check_polls:
                                owner.initial_check_polls -= 1
                                state = 'checkingResumeData'
                            elif owner.checking_polls:
                                owner.checking_polls -= 1
                                state = 'checkingUP'
                            owner.last_observed_state = state
                            rows = [dict(hash=owner.infohash, name='Release', state=state,
                                save_path=str(owner.save_path), download_path='', auto_tmm=False,
                                category='Archive', tags='seed, verified', progress=(total-left)/total, amount_left=left,
                                total_size=total)]
                        return Response(dict(torrents=rows, total=len(rows), hasMore=False,
                            cacheMetadata={'source': 'fresh', 'isStale': False}, partialResults=False,
                            isCrossInstance=False))
                    if route == f'instances/3/torrents/{owner.infohash}/files':
                        owner.assertEqual(kwargs['params'], {'refresh': '1'})
                        return Response([dict(name=relative, size=len(content), progress=1, priority=1)
                            for _, relative, content in owner.expected_files] +
                            [dict(name=row['relative_path'], size=row['length'], progress=0, priority=1) for row in owner.expected_missing])
                    if route == f'instances/3/torrents/{owner.infohash}/trackers':
                        return Response([{'url': 'https://announce.rocket.example/private-passkey/announce'}])
                if method == 'POST' and route == 'instances/3/torrents':
                    form = kwargs['data']
                    owner.assertEqual(form['paused'], 'true')
                    owner.assertEqual(form['autoTMM'], 'false')
                    owner.assertEqual(form['contentLayout'], 'Original')
                    owner.assertEqual(form['useDownloadPath'], 'false')
                    owner.assertNotEqual(form.get('skip_checking'), 'true')
                    owner.assertNotEqual(form.get('seedMode'), 'true')
                    owner.assertEqual(set(kwargs['files']), {'torrent'})
                    data = kwargs['files']['torrent'][1]
                    owner.submissions.append(dict(data=data, save_path=form['savepath'],
                        category=form['category'], tags=form['tags'].split(',')))
                    for source, relative, _ in owner.expected_files:
                        owner.assertTrue(os.path.samefile(source, owner.save_path / relative))
                    owner.qbit_calls.append('add_stopped')
                    owner.added = True
                    owner.initial_check_polls = 2
                    return Response({'added': 1, 'failed': 0, 'message': 'Torrents added successfully'}, status=201)
                if method == 'POST' and route == 'instances/3/torrents/bulk-action':
                    action = kwargs['json']
                    owner.assertEqual(action['hashes'], [owner.infohash])
                    if action['action'] == 'recheck':
                        owner.assertEqual(owner.last_observed_state, 'stoppedDL' if owner.expected_missing else 'stoppedUP')
                        owner.qbit_calls.append('recheck')
                        owner.checking_polls = 1
                    elif action['action'] == 'pause':
                        owner.qbit_calls.append('stop')
                    elif action['action'] == 'resume':
                        owner.assertEqual(owner.last_observed_state, 'stoppedDL' if owner.expected_missing else 'stoppedUP')
                        owner.assertEqual(owner.checking_polls, 0)
                        owner.qbit_calls.append('start')
                        owner.started = True
                    else:
                        owner.fail('Only explicit normal start, recheck, and safety stop are allowed')
                    return Response({'message': 'Bulk action completed successfully'})
                owner.fail(f'Unexpected native Qui request: {method} {route}')

        factory = lambda config: create_torrent_client(config, session=QuiSession())
        for target in ('linkcheck.torrent_import_manager.QbitClient', 'linkcheck.torrent_import_fs.QbitClient'):
            item = patch(target, side_effect=factory)
            item.start()
            self.patches.append(item)
        self.app = create_app(self.config, self.store, scanner=lambda *args, **kwargs: self.snapshot)
        self.client = self.app.test_client()
        self.scans = self.app.extensions['linkcheck_manager']


if __name__ == '__main__':
    unittest.main()
