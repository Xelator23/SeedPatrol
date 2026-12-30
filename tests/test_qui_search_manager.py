from copy import deepcopy
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.qui_search_client import QuiRateLimitError
from linkcheck.qui_search_manager import QuiSearchManager, run_scheduled_search
from linkcheck.scanner import _Cancelled
from linkcheck.store import Store


def bencode(value):
    if isinstance(value, bytes):
        return str(len(value)).encode() + b':' + value
    if isinstance(value, int):
        return b'i' + str(value).encode() + b'e'
    if isinstance(value, list):
        return b'l' + b''.join(map(bencode, value)) + b'e'
    return b'd' + b''.join(bencode(key) + bencode(value[key]) for key in sorted(value)) + b'e'


def torrent(host='rocket.example', content=b'x'):
    return bencode({b'announce': f'https://{host}/secret-passkey/announce'.encode(),
                    b'info': {b'name': b'Film.mkv', b'length': len(content), b'piece length': 4,
                              b'pieces': b''.join(hashlib.sha1(content[i:i + 4]).digest()
                                                 for i in range(0, len(content), 4))}})


class SearchClient:
    def __init__(self):
        self.catalog = [dict(id=11, name='Rocket', enabled=True, backend='prowlarr',
                             base_url='https://prowlarr.example', indexer_id=7),
                        dict(id=22, name='Other', enabled=True, backend='prowlarr',
                             base_url='https://prowlarr.example', indexer_id=8)]
        self.reads, self.searches, self.downloads, self.closes = 0, [], [], 0
        self.auto_downloads = []
        self.search_hook = self.download_hook = self.close_hook = None
        self.allow_download = True
        self.data = torrent()
        self.response = dict(complete=True, message='', candidates=[dict(indexer_id=11, title='Film.Release',
            size=123, seeders=7, download_url='https://prowlarr.example/7/download?apikey=private-key', guid='private-guid')])

    def indexers(self):
        self.reads += 1
        return deepcopy(self.catalog)

    def search(self, movie, indexer_ids):
        self.searches.append((deepcopy(movie), list(indexer_ids)))
        if self.search_hook:
            self.search_hook(movie)
        return deepcopy(self.response)

    def download(self, candidate, indexer, cancel=None):
        (self.downloads if cancel is None else self.auto_downloads).append((candidate, indexer))
        if self.download_hook:
            self.download_hook()
        return self.data

    def can_download(self, candidate, indexer):
        return self.allow_download and bool(candidate.get('download_url'))

    def close(self):
        self.closes += 1
        if self.close_hook:
            self.close_hook()


class QuiSearchManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = Config('http://radarr.example', 'http://radarr.example', 'radarr-secret',
            'http://qbit.example', '', '', str(self.root), str(self.root / 'movies'),
            str(self.root / 'torrents'), str(self.root / 'config'),
            qui_url='http://qui.example', qui_api_key='qui-secret', qui_instance_id=3)
        self.store = Store(self.root / 'state.sqlite3')
        self.store.register_trackers(['rocket.example', 'other.example'])
        self.library, movies = [], []
        for identity in (1, 2, 3):
            folder = self.root / 'movies' / str(identity)
            folder.mkdir(parents=True)
            video = folder / 'Film.mkv'
            video.write_bytes(b'local film')
            self.library.append(dict(id=identity, title=f'Film {identity}', originalTitle=f'Original {identity}',
                year=2024, imdbId=f'tt{identity:07}', tmdbId=identity + 100, path=str(folder), hasFile=True,
                movieFile={'path': str(video)}))
            movies.append(dict(id=identity, title=f'Old title {identity}', path=str(video)))
        self.snapshot = dict(movies=movies, complete=False)
        self.store.set_snapshot(self.snapshot)
        self.worker = SimpleNamespace(lock=threading.RLock(), state={'running': False, 'kind': 'scan'}, thread=None)
        self.client = SearchClient()
        self.radarr = MagicMock()
        self.radarr.movies.side_effect = lambda: deepcopy(self.library)
        self.client_patch = patch('linkcheck.qui_search_manager.QuiSearchClient', return_value=self.client)
        self.radarr_patch = patch('linkcheck.qui_search_manager.RadarrClient', return_value=self.radarr)
        self.client_factory = self.client_patch.start()
        self.radarr_factory = self.radarr_patch.start()
        self.manager = QuiSearchManager(self.config, self.store, self.worker)
        self.manager.save_mappings({'rocket.example': [11], 'other.example': [22]})
        self.client_factory.reset_mock()
        self.radarr_factory.reset_mock()

    def tearDown(self):
        self.client.close_hook = self.client.search_hook = self.client.download_hook = None
        self.manager._stop.set()
        if self.manager.thread:
            self.manager.thread.join(3)
        self.client_patch.stop()
        self.radarr_patch.stop()
        self.store.close()
        self.tmp.cleanup()

    def preview(self, movies=None, trackers=None):
        return self.manager.preview(movies or [1], trackers or ['rocket.example'])

    def start(self, preview=None):
        preview = preview or self.preview()
        self.manager.start(preview['preview_id'])
        self.manager.thread.join(3)
        self.assertFalse(self.manager.thread.is_alive())
        return self.manager.status()

    def test_wait_uses_server_delay_or_backoff_and_keeps_same_job(self):
        states = []
        def capture(delay):
            job = self.manager.status()
            states.append((delay, job['rate_limit'], job['job_id'], self.worker.state['detail']))
        def pause(movie):
            for attempt in range(1, 4):
                self.client.on_rate_limit(None, attempt)
            self.client.on_rate_limit(67, 1)
        self.client.search_hook = pause
        with patch.object(self.manager._stop, 'wait', side_effect=capture):
            job = self.start()
        self.assertEqual(job['status'], 'completed')
        self.assertNotIn('rate_limit', job)
        self.assertEqual([delay for delay, *_ in states], [30, 60, 120, 67])
        for delay, limit, job_id, detail in states:
            self.assertEqual(limit['delay'], delay)
            self.assertEqual(limit['maximum'], 3)
            self.assertEqual(job_id, job['job_id'])
            self.assertIn('Suchlimit', detail)
            self.assertIn('retry_at', limit)

    def test_stop_interrupts_real_wait_and_never_issues_next_search(self):
        waiting = threading.Event()
        def pause(movie):
            waiting.set()
            self.client.on_rate_limit(900, 1)
        self.client.search_hook = pause
        preview = self.preview([1, 2])
        started = self.manager.start(preview['preview_id'])
        self.assertTrue(waiting.wait(2))
        deadline = time.monotonic() + 2
        while 'rate_limit' not in self.manager.status() and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertIn('rate_limit', self.manager.status())
        self.manager.stop(started['job_id'])
        self.manager.thread.join(2)
        self.assertFalse(self.manager.thread.is_alive())
        self.assertEqual(self.manager.status()['status'], 'stopped')
        self.assertNotIn('rate_limit', self.manager.status())
        self.assertEqual(len(self.client.searches), 1)
        self.assertFalse(self.client.auto_downloads)

    def test_persistent_limit_stops_queue_and_retry_revalidates_subset_including_after_restart(self):
        def throttle(movie):
            if movie['id'] == 2:
                raise QuiRateLimitError(1000)
        self.client.data = torrent(content=b'local film')
        self.client.search_hook = throttle
        job = self.start(self.preview([1, 2, 3]))
        self.assertEqual(job['status'], 'partial')
        self.assertTrue(job['rate_limit_exhausted'])
        self.assertEqual([m['complete'] for m in job['movies']], [True, False, False])
        self.assertEqual(len(self.client.searches), 2)
        first = job['movies'][0]
        self.assertEqual(first['candidates'][0]['verification']['status'], 'matched')
        self.client.search_hook = None
        self.manager = QuiSearchManager(self.config, self.store, self.worker)
        for ids, trackers, key in [([1, 2, 3], ['rocket.example'], job['job_id']),
                                   ([2], ['rocket.example'], job['job_id']),
                                   ([2, 3], ['other.example'], job['job_id']),
                                   ([2, 3], ['rocket.example'], 'stale')]:
            with self.assertRaises(ClientError):
                self.manager.preview(ids, trackers, retry_job_id=key)
        preview = self.manager.preview([2, 3], ['rocket.example'], retry_job_id=job['job_id'])
        self.assertEqual(preview['retry_job_id'], job['job_id'])
        result = self.start(preview)
        self.assertEqual(result['status'], 'completed')
        self.assertNotEqual(result['job_id'], job['job_id'])
        self.assertEqual([m['id'] for m, _ in self.client.searches], [1, 2, 2, 3])
        self.assertNotIn('auto_import', result)
        self.assertNotIn(first['candidates'][0]['id'], self.manager._refs)
        self.assertEqual(self.store.get_history(first['history_id'])['status'], 'success')

    def test_retry_rejects_replaced_receipt_and_changed_mapping(self):
        self.client.response = dict(candidates=[], complete=False)
        job = self.start()
        retry = self.manager.preview([1], ['rocket.example'], retry_job_id=job['job_id'])
        with patch.dict(self.manager._job, job_id='new-job'), self.assertRaises(ClientError):
            self.manager.start(retry['preview_id'])
        self.manager.save_mappings({'rocket.example': [22]})
        with self.assertRaises(ClientError):
            self.manager.preview([1], ['rocket.example'], retry_job_id=job['job_id'])
        self.assertEqual(len(self.client.searches), 1)

    def test_scheduled_limit_stops_later_batches(self):
        self.worker.cancel = threading.Event()
        self.worker.progress = lambda data: self.worker.state.update(data)
        self.client.search_hook = MagicMock(side_effect=QuiRateLimitError())
        with patch('linkcheck.qui_search_manager.MAX_JOB_CANDIDATES', 100), self.assertRaises(QuiRateLimitError):
            run_scheduled_search(self.config, self.store, self.worker, 'radarr', [1, 2, 3], ['rocket.example'])
        self.assertEqual(len(self.client.searches), 1)
        self.assertFalse(self.client.auto_downloads)

    def test_automatic_verification_uses_real_pieces_readonly_and_archives_the_verdict(self):
        self.client.data = torrent(content=b'local film')
        source = Path(self.snapshot['movies'][0]['path'])
        before = source.stat()
        with patch('linkcheck.clients.QbitClient') as qbit, \
                patch('linkcheck.torrent_import_fs.execute_import') as execute:
            result = self.start()
        check = result['movies'][0]['candidates'][0]['verification']
        self.assertIn('Ein Suchkandidat gefunden.', result['movies'][0]['message'])
        self.assertNotIn('ungeprüft', result['movies'][0]['message'])
        self.assertEqual((check['status'], check['film_complete'], check['complete'], check['verified_bytes']),
                         ('matched', True, True, 10))
        self.assertTrue(check['checked_at'])
        self.assertEqual(check['diagnostics']['checked_bytes'], 10)
        self.assertEqual(check['diagnostics']['files'][0]['status'], 'verified')
        self.assertEqual(len(self.client.auto_downloads), 1)
        self.assertEqual(self.client.downloads, [])
        self.assertFalse(self.config.repair_enabled)
        qbit.assert_not_called()
        execute.assert_not_called()
        self.assertFalse(Path(self.config.torrent_root).exists())
        after = source.stat()
        self.assertEqual((before.st_ino, before.st_size, before.st_mtime_ns),
                         (after.st_ino, after.st_size, after.st_mtime_ns))
        self.assertEqual(source.read_bytes(), b'local film')
        self.assertEqual(self.store.snapshot(), self.snapshot)
        history = self.store.get_history(result['movies'][0]['history_id'])
        self.assertEqual(history['details']['qui_search_result']['candidates'][0]['verification'], check)
        restored = QuiSearchManager(self.config, self.store, self.worker).status()
        self.assertEqual(restored['movies'][0]['candidates'][0]['verification'], check)
        self.assertFalse(restored['movies'][0]['candidates'][0]['import_available'])

    def test_exact_size_and_same_size_different_bytes_are_distinct_from_unverifiable(self):
        for content in (b'x', b'other film'):
            with self.subTest(content=content):
                self.client.data = torrent(content=content)
                job = self.start()
                check = job['movies'][0]['candidates'][0]['verification']
                self.assertEqual(check['status'], 'mismatch')
                self.assertFalse(check['film_complete'])
                self.assertFalse(check['complete'])
        self.client.allow_download = False
        self.client.auto_downloads.clear()
        with patch('linkcheck.qui_search_manager.verify_candidate') as verify:
            job = self.start()
        self.assertEqual(job['movies'][0]['candidates'][0]['verification']['status'], 'unverifiable')
        verify.assert_not_called()
        self.assertEqual(self.client.auto_downloads, [])

    def test_nfo_conflict_keeps_release_from_metainfo_and_original_indexer_title(self):
        release = 'Nebel.Am.13.Teil.8.Der.Leuchtturm.GERMAN.1989.UNCUT.DL.1080p.BluRay.x264-DEMOHD'
        title = ('Nebel am 13. Teil VIII - Der Leuchtturm 1989 UNCUT GERMAN DL 1080p '
                 'BluRay DTS 2.0 x264-DEMOHD')
        self.client.response['candidates'][0]['title'] = title
        source = Path(self.snapshot['movies'][0]['path'])
        source.with_name('demo-nebel08-1080.nfo').write_bytes(b'local')
        content = b'local film' + b'x' * 7638
        info = {b'name': release.encode(), b'files': [
                    {b'path': [b'demo-nebel08-1080.mkv'], b'length': 10},
                    {b'path': [b'demo-nebel08-1080.nfo'], b'length': 7638}],
                b'piece length': 10, b'pieces': b''.join(hashlib.sha1(content[i:i + 10]).digest()
                                                         for i in range(0, len(content), 10))}
        self.client.data = bencode({b'announce': b'https://rocket.example/secret-passkey/announce', b'info': info})
        with patch('linkcheck.srrdb._read') as lookup:
            movie = self.start()['movies'][0]
        lookup.assert_not_called()
        self.assertEqual(len(self.client.auto_downloads), 1)
        self.assertEqual(self.client.downloads, [])
        event = self.store.get_history(movie['history_id'])
        archived = event['details']['qui_search_result']['candidates'][0]
        restored = QuiSearchManager(self.config, self.store, self.worker).status()['movies'][0]['candidates'][0]
        for candidate in (movie['candidates'][0], archived, restored):
            self.assertEqual(candidate['title'], title)
            self.assertEqual(candidate['verification']['nfo_conflict'], 'confirmed')
            self.assertEqual(candidate['verification']['srrdb_release'], release)
            self.assertEqual(candidate['verification']['status'], 'unverifiable')
            self.assertNotIn('secret-passkey', json.dumps(candidate))

    def nfo_job(self, *, old=b'old', corrupt_video=False, linked=False):
        (self.root / 'torrents').mkdir(exist_ok=True)
        self.manager.config = replace(self.config, repair_enabled=True)
        self.manager.imports = MagicMock()
        self.video = Path(self.snapshot['movies'][0]['path'])
        self.nfo = self.video.with_suffix('.nfo')
        self.nfo.write_bytes(old)
        if linked:
            os.link(self.nfo, self.root / 'linked.nfo')
        self.video.write_bytes(b'v' * 10001)
        full = b'v' * 10000 + (b'x' if corrupt_video else b'v') + b'right'
        info = {b'name': b'Film.2024.1080p-GROUP', b'files': [
                    {b'path': [b'release.mkv'], b'length': 10001},
                    {b'path': [b'release.nfo'], b'length': 5}],
                b'piece length': 100, b'pieces': b''.join(hashlib.sha1(full[i:i + 100]).digest()
                                                          for i in range(0, len(full), 100))}
        self.client.data = bencode({b'announce': b'https://rocket.example/secret/announce', b'info': info})
        job = self.start()
        candidate = job['movies'][0]['candidates'][0]
        self.assertEqual(candidate['verification'].get('nfo_conflict'), 'probable', candidate)
        self.assertTrue(candidate.get('srrdb_available'))
        self.assertNotIn('_nfo_signature', json.dumps(job))
        return dict(job_id=job['job_id'], candidate_id=candidate['id'], release='Film.2024.1080p-GROUP',
                    filename='release.nfo', size=5, crc='AABBCCDD')

    def run_nfo(self, selection):
        started = self.manager.replace_nfo(**selection)
        self.assertTrue(started['running'])
        self.manager.thread.join(4)
        self.assertFalse(self.manager.thread.is_alive())
        self.assertFalse(self.worker.state['running'])
        job = self.manager.status()
        expected = self.nfo.with_name(selection['filename']) if job['srrdb_action']['status'] == 'success' else self.nfo
        self.assertEqual(set(self.nfo.parent.iterdir()), {expected, self.video})
        return job

    @patch('linkcheck.srrdb.download_nfo', return_value=b'right')
    def test_srrdb_applies_only_after_all_pieces_and_updates_live_and_archived_counts(self, download):
        selection = self.nfo_job()
        from linkcheck.torrent_import_plan import _verify
        observed = []

        def verify(*args, **kwargs):
            observed.append(self.nfo.read_bytes())
            result = _verify(*args, **kwargs)
            observed.append(self.nfo.read_bytes())
            return result

        with patch('linkcheck.srrdb_repair._verify', side_effect=verify):
            job = self.run_nfo(selection)
        self.assertEqual(observed, [b'old', b'old'])
        self.assertEqual(job['srrdb_action']['status'], 'success', job)
        self.assertIn('release.nfo', job['srrdb_action']['message'])
        self.assertFalse(self.nfo.exists())
        self.assertEqual(self.nfo.with_name('release.nfo').read_bytes(), b'right')
        self.assertEqual(self.video.read_bytes(), b'v' * 10001)
        movie = job['movies'][0]
        self.assertIn('1 passend', movie['message'])
        event = self.store.get_history(movie['history_id'])
        self.assertIn('1 passend', event['summary'])
        for item in (movie['candidates'][0], event['details']['qui_search_result']['candidates'][0]):
            self.assertNotIn('srrdb_available', item)
            self.assertNotIn('nfo_conflict', item['verification'])
            self.assertEqual(item['verification']['status'], 'matched')
            self.assertTrue(item['verification']['complete'])
            self.assertEqual(item['verification']['diagnostics']['checked_bytes'], 10006)
            self.assertEqual(item['verification']['diagnostics']['files'][1]['source'], 'library')
        with self.assertRaises(ClientError):
            self.manager.replace_nfo(**selection)
        download.assert_called_once_with('Film.2024.1080p-GROUP', 'release.nfo', 5, 'AABBCCDD')

    @patch('linkcheck.srrdb.download_nfo', return_value=b'right')
    def test_srrdb_keeps_original_name_while_import_uses_torrent_name(self, download):
        from linkcheck import torrent_import_plan as plan, torrent_import_fs as imp
        from tests.test_torrent_import_fs import FakeQbit

        selection = self.nfo_job()
        selection['filename'] = 'demo-nebel08-1080.nfo'
        job = self.run_nfo(selection)
        self.assertEqual(job['srrdb_action']['status'], 'success')
        verification = job['movies'][0]['candidates'][0]['verification']
        self.assertEqual(verification['diagnostics']['files'][1]['source'], 'renamed')
        original = self.nfo.with_name(selection['filename'])
        self.assertEqual(original.read_bytes(), b'right')
        self.assertFalse(self.nfo.exists())
        config = self.manager.config
        Path(config.config_dir).mkdir(exist_ok=True)
        with patch.object(plan, 'RadarrClient', return_value=self.radarr):
            prepared = plan.prepare_import(config, self.store, 1, self.client.data, str(self.root / 'torrents' / 'test'),
                                           'Movies', ['checked'], None, threading.Event())
        with patch.object(imp, 'QbitClient', return_value=FakeQbit(prepared)), patch.object(imp, '_POLL_SECONDS', 0):
            result = imp.execute_import(config, prepared, None, threading.Event())
        self.assertEqual(result['linked_count'], 2)
        self.assertTrue(result['complete'])
        torrent_nfo = Path(prepared['files'][1]['target'])
        self.assertEqual(torrent_nfo.name, 'release.nfo')
        self.assertTrue(torrent_nfo.samefile(original))
        self.assertEqual(set(original.parent.iterdir()), {original, self.video})

    @patch('linkcheck.srrdb.download_nfo', return_value=b'right')
    def test_srrdb_cleanup_warning_keeps_verified_candidate_and_history(self, download):
        selection = self.nfo_job()
        selection['filename'] = self.nfo.name

        def copy_without_removing_source(source, target):
            copy = self.nfo.parent / 'copy'
            copy.write_bytes((self.nfo.parent / source).read_bytes())
            copy.replace(self.nfo.parent / target)

        with patch('linkcheck.srrdb_stage._Directory.replace', side_effect=copy_without_removing_source), \
                patch('linkcheck.srrdb_stage._Directory.unlink', side_effect=PermissionError()):
            self.manager.replace_nfo(**selection)
            self.manager.thread.join(4)
        self.assertFalse(self.manager.thread.is_alive())
        job = self.manager.status()
        self.assertEqual(job['srrdb_action']['status'], 'warning')
        temp, = self.nfo.parent.glob('.seedpatrol-*.tmp')
        self.assertIn(temp.name, job['srrdb_action']['message'])
        self.assertEqual(self.nfo.read_bytes(), b'right')
        movie = job['movies'][0]
        event = self.store.get_history(movie['history_id'])
        for item in (movie['candidates'][0], event['details']['qui_search_result']['candidates'][0]):
            self.assertEqual(item['verification']['status'], 'matched')
            self.assertNotIn('nfo_conflict', item['verification'])

    @patch('linkcheck.srrdb.download_nfo', return_value=b'right')
    def test_srrdb_shared_piece_refuses_corrupt_video_even_with_right_nfo(self, download):
        job = self.run_nfo(self.nfo_job(corrupt_video=True))
        self.assertEqual(job['srrdb_action']['status'], 'failed')
        self.assertIn('nicht mit dem Torrent', job['srrdb_action']['message'])
        self.assertEqual(self.nfo.read_bytes(), b'old')
        self.assertEqual(job['movies'][0]['candidates'][0]['verification']['nfo_conflict'], 'probable')

    @patch('linkcheck.srrdb.download_nfo')
    def test_srrdb_never_writes_to_an_overlapping_torrent_root(self, download):
        selection = self.nfo_job()
        self.manager.config = replace(self.manager.config, torrent_root=str(self.video.parent))
        job = self.run_nfo(selection)
        self.assertIn('getrennt', job['srrdb_action']['message'])
        self.assertEqual(self.nfo.read_bytes(), b'old')
        download.assert_not_called()

    @patch('linkcheck.srrdb.download_nfo', return_value=b'right')
    def test_srrdb_invalidates_sibling_conflicts_for_same_old_nfo(self, download):
        entry = self.client.response['candidates'][0]
        self.client.response['candidates'].append(dict(entry, guid='second-result'))
        job = self.run_nfo(self.nfo_job())
        first, second = job['movies'][0]['candidates']
        self.assertEqual(first['verification']['status'], 'matched')
        self.assertNotIn('srrdb_available', second)
        self.assertNotIn('nfo_conflict', second['verification'])
        self.assertIn('erneut prüfen', second['verification']['reason'])

    @patch('linkcheck.srrdb.download_nfo', return_value=b'wrong')
    def test_srrdb_equal_size_is_not_confirmation(self, download):
        job = self.run_nfo(self.nfo_job(old=b'other'))
        self.assertEqual(job['srrdb_action']['status'], 'failed')
        download.assert_called_once()
        self.assertEqual(self.nfo.read_bytes(), b'other')

    @patch('linkcheck.srrdb.download_nfo')
    def test_srrdb_never_replaces_hardlinked_nfo(self, download):
        job = self.run_nfo(self.nfo_job(linked=True))
        self.assertEqual(job['srrdb_action']['status'], 'failed')
        self.assertIn('Hardlink', job['srrdb_action']['message'])
        self.assertTrue(self.nfo.samefile(self.root / 'linked.nfo'))
        self.assertEqual(self.nfo.read_bytes(), b'old')
        download.assert_not_called()

    @patch('linkcheck.srrdb.download_nfo')
    def test_srrdb_refuses_changes_to_nfo_or_torrent_since_search(self, download):
        selection = self.nfo_job()
        self.nfo.write_bytes(b'new local file')
        job = self.run_nfo(selection)
        self.assertIn('seit der Suche geändert', job['srrdb_action']['message'])
        self.client.data = torrent(content=self.video.read_bytes())
        job = self.run_nfo(selection)
        self.assertIn('Torrent hat sich', job['srrdb_action']['message'])
        self.assertEqual(self.nfo.read_bytes(), b'new local file')
        download.assert_not_called()

    @patch('linkcheck.srrdb.download_nfo', return_value=b'right')
    def test_srrdb_cancel_or_pending_import_before_commit_keeps_old_file(self, download):
        selection = self.nfo_job()
        original = self.manager._verification_library
        with patch.object(self.manager, '_verification_library') as library:
            def finish(*args):
                if library.call_count == 2:
                    self.manager.stop(selection['job_id'])
                return original(*args)
            library.side_effect = finish
            job = self.run_nfo(selection)
        self.assertEqual(job['srrdb_action']['status'], 'cancelled')
        self.assertEqual(self.nfo.read_bytes(), b'old')
        self.manager.imports._check_enabled.side_effect = [None, ClientError('Offener Import')]
        job = self.run_nfo(selection)
        self.assertEqual(job['srrdb_action']['status'], 'failed')
        self.assertIn('Offener Import', job['srrdb_action']['message'])
        self.assertEqual(self.nfo.read_bytes(), b'old')

    @patch('linkcheck.srrdb.download_nfo')
    def test_srrdb_requires_live_write_permission_and_conflict_reference(self, download):
        selection = self.nfo_job()
        for edit in (dict(release='Film.2024-OTHER'), dict(size=4), dict(job_id='wrong'), dict(candidate_id='wrong')):
            with self.assertRaises(ClientError):
                self.manager.replace_nfo(**dict(selection, **edit))
        self.manager.config = replace(self.config, repair_enabled=False)
        with self.assertRaises(PermissionError):
            self.manager.replace_nfo(**selection)
        restarted = QuiSearchManager(replace(self.config, repair_enabled=True), self.store, self.worker, MagicMock())
        with self.assertRaises(ClientError):
            restarted.replace_nfo(**selection)
        self.assertNotIn('srrdb_available', restarted.status()['movies'][0]['candidates'][0])
        download.assert_not_called()

    def test_nfo_conflict_rejects_release_names_containing_any_instance_credentials(self):
        with patch.object(self.store, 'instance_secrets', return_value=['other-secret']):
            for secret in ('radarr-secret', 'other-secret'):
                check = self.manager._verification('mismatch', nfo_conflict='probable',
                                                   srrdb_release=f'Film.1989.{secret}.1080p-TEAM')
                self.assertEqual(check['nfo_conflict'], 'probable')
                self.assertNotIn('srrdb_release', check)

    def test_nfo_conflict_visible_in_search_restart_and_scheduled_history_without_counting_a_match(self):
        verdict = dict(status='mismatch', nfo_conflict='confirmed', reason='NFO weicht ab.',
                       verified_bytes=0, missing_nfo_count=0, missing_subtitle_count=0,
                       film_complete=False, complete=False)
        with patch('linkcheck.qui_search_manager.verify_candidate', return_value=verdict):
            job = self.start()
            check = job['movies'][0]['candidates'][0]['verification']
            self.assertEqual(check['nfo_conflict'], 'confirmed')
            self.assertFalse(check['film_complete'])
            self.assertFalse(check['complete'])
            restored = QuiSearchManager(self.config, self.store, self.worker).status()
            self.assertEqual(restored['movies'][0]['candidates'][0]['verification'], check)
            self.worker.cancel = threading.Event()
            self.worker.progress = lambda data: self.worker.state.update(data)
            self.worker.state.update(running=True, kind='scan')
            result = run_scheduled_search(self.config, self.store, self.worker, 'radarr', [1], ['rocket.example'])
            self.assertEqual(result, dict(searched=1, matches=0, failed=0))
        events = self.store.list_history(kind='qui')['items']
        self.assertEqual(len(events), 2)
        for item in events:
            archived = item['details']['qui_search_result']['candidates'][0]['verification']
            self.assertEqual(archived['nfo_conflict'], 'confirmed')
            self.assertEqual(archived['status'], 'mismatch')
            self.assertFalse(archived['film_complete'])

    def test_automatic_checks_publish_candidate_and_byte_progress_and_read_radarr_once_per_film(self):
        self.client.response['candidates'] = [dict(self.client.response['candidates'][0], guid=str(i)) for i in range(2)]
        preview = self.preview([1, 2])
        self.radarr.movies.reset_mock()
        observed = []
        def verify(config, data, raw, library, expected_path, progress, cancel):
            progress(dict(bytes_done=4, bytes_total=10, detail='private path must not enter status'))
            job = self.manager.status()
            info = job['verification_progress']
            observed.append((raw['id'], info['current'], info['total']))
            self.assertEqual(info['phase'], 'content')
            self.assertEqual((info['bytes_done'], info['bytes_total']), (4, 10))
            self.assertEqual(self.worker.state['phase'], 'qui_verify')
            self.assertEqual(self.worker.state['bytes_done'], 4)
            self.assertNotIn('private path', self.worker.state['detail'])
            self.assertEqual(len(library), 3)
            self.assertEqual(expected_path, raw['movieFile']['path'])
            return dict(status='matched', reason='Passt', verified_bytes=10, missing_nfo_count=0,
                        missing_subtitle_count=0, film_complete=True, complete=True)
        with patch('linkcheck.qui_search_manager.verify_candidate', side_effect=verify):
            job = self.start(preview)
        self.assertEqual(observed, [(1, 1, 2), (1, 2, 2), (2, 1, 2), (2, 2, 2)])
        self.assertIn('2 Suchkandidaten gefunden.', job['movies'][0]['message'])
        self.assertEqual(self.radarr.movies.call_count, 3)  # Start proof, then one fresh library for each film.
        self.assertEqual((job['current'], job['total']), (2, 2))
        self.assertIsNone(job['verification_progress'])
        self.assertEqual(len(self.client.auto_downloads), 4)

    def test_metadata_scope_and_changed_indexer_block_local_reads(self):
        for mode in ('tracker', 'indexer'):
            with self.subTest(mode=mode):
                self.client.data = torrent('other.example' if mode == 'tracker' else 'rocket.example')
                if mode == 'indexer':
                    self.client.search_hook = lambda movie: self.client.catalog[0].update(base_url='https://changed.example')
                with patch('linkcheck.qui_search_manager.verify_candidate') as verify:
                    job = self.start()
                verify.assert_not_called()
                self.assertEqual(job['movies'][0]['candidates'][0]['verification']['status'], 'unverifiable')
                self.client.search_hook = None
                self.client.catalog[0]['base_url'] = 'https://prowlarr.example'

    def test_fresh_radarr_path_and_source_changes_never_publish_matched(self):
        self.client.search_hook = lambda movie: self.library[0]['movieFile'].update(path=str(self.root / 'other.mkv'))
        with patch('linkcheck.qui_search_manager.verify_candidate') as verify:
            job = self.start()
        verify.assert_not_called()
        self.assertEqual(self.client.auto_downloads, [])
        self.assertEqual(job['movies'][0]['candidates'][0]['verification']['status'], 'unverifiable')
        self.library[0]['movieFile']['path'] = self.snapshot['movies'][0]['path']
        self.client.search_hook = None
        def changed(*args):
            Path(self.snapshot['movies'][0]['path']).write_bytes(b'changed source')
            return dict(status='matched', reason='Passt', verified_bytes=10, missing_nfo_count=0,
                        missing_subtitle_count=0, film_complete=True, complete=True)
        with patch('linkcheck.qui_search_manager.verify_candidate', side_effect=changed):
            job = self.start()
        self.assertEqual(job['movies'][0]['candidates'][0]['verification']['status'], 'unverifiable')

    def test_stop_after_search_prevents_all_metadata_downloads(self):
        self.client.search_hook = lambda movie: self.manager._stop.set()
        job = self.start(self.preview([1, 2]))
        self.assertEqual(job['status'], 'stopped')
        self.assertEqual(job['movies'][0]['status'], 'cancelled')
        self.assertEqual(job['movies'][0]['candidates'][0]['verification']['status'], 'cancelled')
        self.assertEqual(job['movies'][1]['status'], 'pending')
        self.assertEqual(self.client.auto_downloads, [])
        self.assertEqual(self.store.get_history(job['movies'][0]['history_id'])['status'], 'cancelled')

    def test_stop_during_metadata_prevents_verifier_and_other_candidates(self):
        self.client.response['candidates'] = [dict(self.client.response['candidates'][0], guid=str(i)) for i in range(3)]
        self.client.download_hook = lambda: self.manager._stop.set()
        with patch('linkcheck.qui_search_manager.verify_candidate') as verify:
            job = self.start()
        verify.assert_not_called()
        self.assertEqual(len(self.client.auto_downloads), 1)
        self.assertEqual([row['verification']['status'] for row in job['movies'][0]['candidates']], ['cancelled'] * 3)
        self.assertEqual(job['status'], 'stopped')

    def test_stop_during_content_keeps_prior_verdict_and_cancels_remaining_candidates(self):
        self.client.response['candidates'] = [dict(self.client.response['candidates'][0], guid=str(i)) for i in range(3)]
        calls = []
        def verify(*args):
            calls.append(1)
            if len(calls) == 2:
                self.manager._stop.set()
                raise _Cancelled()
            return dict(status='matched', reason='Passt', verified_bytes=10, missing_nfo_count=1,
                        missing_subtitle_count=2, film_complete=True, complete=False)
        with patch('linkcheck.qui_search_manager.verify_candidate', side_effect=verify):
            job = self.start(self.preview([1, 2]))
        statuses = [row['verification']['status'] for row in job['movies'][0]['candidates']]
        self.assertEqual(statuses, ['matched', 'cancelled', 'cancelled'])
        self.assertEqual(len(self.client.auto_downloads), 2)
        self.assertEqual(len(self.client.searches), 1)
        report = self.store.get_history(job['movies'][0]['history_id'])['details']['qui_search_result']
        self.assertEqual(report['status'], 'cancelled')
        self.assertFalse(report['complete'])
        check = report['candidates'][0]['verification']
        self.assertTrue(check['film_complete'])
        self.assertFalse(check['complete'])
        self.assertEqual((check['missing_nfo_count'], check['missing_subtitle_count']), (1, 2))

    def test_verifier_error_is_redacted_and_import_still_revalidates_independently(self):
        with patch('linkcheck.qui_search_manager.verify_candidate', side_effect=ClientError(
                'qui-secret https://tracker.example/secret-passkey token=other-secret')):
            job = self.start()
        candidate = job['movies'][0]['candidates'][0]
        self.assertEqual(candidate['verification']['status'], 'unverifiable')
        saved = self.store.get_history(job['movies'][0]['history_id'])
        for secret in ('qui-secret', 'tracker.example', 'secret-passkey', 'other-secret'):
            self.assertNotIn(secret, json.dumps(saved))
        self.client.data = torrent('other.example')
        with self.assertRaises(ClientError):
            self.manager.candidate_torrent(job['job_id'], candidate['id'])

    def test_restart_cancels_pending_checks_without_replaying_downloads(self):
        self.start()
        with self.store.lock, self.store.db:
            value = self.store._get(self.manager._key('job'))
            value.update(running=True, status='running', verification_progress={'phase': 'content'})
            value['movies'][0].update(status='checking')
            value['movies'][0]['candidates'][0]['verification'] = dict(status='checking')
            self.store._put(self.manager._key('job'), value)
        count = len(self.client.auto_downloads)
        restored = QuiSearchManager(self.config, self.store, self.worker).status()
        self.assertEqual(restored['status'], 'interrupted')
        self.assertEqual(restored['movies'][0]['candidates'][0]['verification']['status'], 'cancelled')
        self.assertIsNone(restored['verification_progress'])
        self.assertEqual(len(self.client.auto_downloads), count)

    def test_preview_freezes_order_and_uses_fresh_radarr_without_searching(self):
        ids = [3, 1]
        result = self.manager.preview(ids, ['rocket.example'])
        ids.append(2)
        self.assertEqual(result['movie_ids'], [3, 1])
        self.assertEqual([row['title'] for row in result['movies']], ['Film 3', 'Film 1'])
        self.assertEqual(result['trackers'], [{'id': 'rocket.example', 'name': 'rocket.example'}])
        self.assertEqual(result['indexers'], [{'id': 11, 'name': 'Rocket'}])
        self.assertEqual(result['mode'], 'search')
        self.assertEqual(self.client.searches, [])
        self.assertEqual(self.client.downloads, [])
        self.assertNotIn('base_url', json.dumps(result))
        self.assertNotIn('api_key', json.dumps(result))
        self.assertFalse(self.worker.state['running'])

    def test_candidate_path_context_only_reads_catalog_without_download_or_movie_checks(self):
        job = self.start()
        candidate = job['movies'][0]['candidates'][0]['id']
        state = deepcopy(self.worker.state)
        prior_searches, prior_reads = deepcopy(self.client.searches), self.client.reads
        self.radarr_factory.reset_mock()
        with self.manager.candidate_path_context(job['job_id'], candidate) as groups:
            self.assertEqual(groups, [next(row for row in self.store.list_trackers() if row['id'] == 'rocket.example')])
        self.assertEqual(self.worker.state, state)
        self.assertEqual(self.client.reads, prior_reads + 1)
        self.assertEqual(self.client.searches, prior_searches)
        self.assertEqual(self.client.downloads, [])
        self.radarr_factory.assert_not_called()

    def test_candidate_path_context_rechecks_reference_after_path_resolution(self):
        job = self.start()
        candidate = job['movies'][0]['candidates'][0]['id']
        for mutation in ('mapping', 'expired'):
            with self.subTest(mutation=mutation):
                original = self.manager._refs[candidate]
                with self.assertRaises(ClientError):
                    with self.manager.candidate_path_context(job['job_id'], candidate):
                        if mutation == 'mapping':
                            # Saving even identical mappings explicitly invalidates refs.
                            self.manager._refs.clear()
                        else:
                            original['expires'] = time.monotonic() - 1
                self.manager._refs[candidate] = original
        self.assertEqual(self.client.downloads, [])

    def test_candidate_path_context_requires_fresh_unchanged_indexer_and_mappings(self):
        job = self.start()
        candidate = job['movies'][0]['candidates'][0]['id']
        self.client.catalog[0]['name'] = 'Changed indexer'
        with self.assertRaisesRegex(ClientError, 'Indexer wurde geändert'):
            with self.manager.candidate_path_context(job['job_id'], candidate):
                self.fail('Changed catalog must not yield path evidence')
        self.client.catalog[0]['name'] = 'Rocket'
        with self.store.lock, self.store.db:
            self.store._put(self.manager._key('mappings'), {'rocket.example': [22], 'other.example': [22]})
        with self.assertRaisesRegex(ClientError, 'Tracker-Zuordnung wurde geändert'):
            with self.manager.candidate_path_context(job['job_id'], candidate):
                self.fail('Changed mappings must not yield path evidence')
        self.assertEqual(self.client.downloads, [])

    def test_candidate_path_context_preserves_ambiguous_indexer_to_group_mapping(self):
        self.manager.save_mappings({'rocket.example': [11], 'other.example': [11]})
        job = self.start(self.preview(trackers=['rocket.example', 'other.example']))
        candidate = job['movies'][0]['candidates'][0]['id']
        with self.manager.candidate_path_context(job['job_id'], candidate) as groups:
            self.assertEqual([group['id'] for group in groups], ['rocket.example', 'other.example'])
        self.assertEqual(self.client.downloads, [])

    def test_completed_movies_persist_exact_history_ids_and_restart_keeps_readonly_binding(self):
        job = self.start(self.preview([1, 2]))
        history_ids = [movie['history_id'] for movie in job['movies']]
        self.assertEqual(len(set(history_ids)), 2)
        for movie in job['movies']:
            self.assertIs(type(movie['history_id']), int)
            event = self.store.get_history(movie['history_id'])
            self.assertEqual((event['kind'], event['movie_id']), ('qui', movie['movie_id']))
            self.assertEqual(event['details']['qui_search_result']['candidates'][0]['title'], movie['candidates'][0]['title'])
        restarted = QuiSearchManager(self.config, self.store, self.worker)
        restored = restarted.status()
        self.assertEqual([movie['history_id'] for movie in restored['movies']], history_ids)
        self.assertTrue(all(not candidate['import_available'] for movie in restored['movies']
                            for candidate in movie['candidates']))

    def test_repeated_search_for_same_movie_binds_to_new_history_entry_only(self):
        first = self.start()
        second = self.start()
        old_movie, current_movie = first['movies'][0], second['movies'][0]
        self.assertEqual(old_movie['movie_id'], current_movie['movie_id'])
        self.assertNotEqual(old_movie['history_id'], current_movie['history_id'])
        self.assertEqual(self.manager.status()['movies'][0]['history_id'], current_movie['history_id'])
        with self.assertRaises(ClientError):
            self.manager.candidate_torrent(first['job_id'], old_movie['candidates'][0]['id'])
        self.assertEqual(self.client.downloads, [])

    def test_history_deletion_cannot_rebind_last_candidates_to_another_entry(self):
        job = self.start()
        identity = job['movies'][0]['history_id']
        self.assertTrue(self.store.delete_history(identity))
        replacement = self.store.append_history(dict(kind='qui', status='success', title='Another search',
            movie_id=job['movies'][0]['movie_id'], movie_title=job['movies'][0]['title']))
        self.assertNotEqual(replacement, identity)
        self.assertIsNone(self.store.get_history(identity))
        movies = self.manager.status()['movies']
        self.assertFalse(any(movie.get('history_id') == replacement for movie in movies))
        self.assertEqual(movies[0]['history_id'], identity)

    def test_expired_or_invalidated_refs_keep_archive_id_without_import_availability(self):
        for invalidate in ('expiry', 'mapping'):
            with self.subTest(invalidate=invalidate):
                job = self.start()
                movie = job['movies'][0]
                if invalidate == 'expiry':
                    self.manager._refs[movie['candidates'][0]['id']]['expires'] = 0
                else:
                    self.manager.save_mappings({'rocket.example': [11], 'other.example': [22]})
                status = self.manager.status()
                self.assertEqual(status['movies'][0]['history_id'], movie['history_id'])
                self.assertFalse(status['movies'][0]['candidates'][0]['import_available'])
                with self.assertRaises(ClientError):
                    self.manager.candidate_torrent(job['job_id'], movie['candidates'][0]['id'])
        self.assertEqual(self.client.downloads, [])

    def test_legacy_job_without_history_id_does_not_infer_binding_from_same_movie(self):
        self.start()
        for movie in self.manager._job['movies']:
            movie.pop('history_id', None)
        self.manager._save()
        history_before = self.store.list_history()
        restarted = QuiSearchManager(self.config, self.store, self.worker)
        movie = restarted.status()['movies'][0]
        self.assertNotIn('history_id', movie)
        self.assertFalse(movie['candidates'][0]['import_available'])
        self.assertEqual(self.store.list_history(), history_before)

    def test_invalid_selection_rejected_before_remote_clients(self):
        for ids, trackers in [(None, ['rocket.example']), ([], ['rocket.example']), ([True], ['rocket.example']),
                ([1, 1], ['rocket.example']), ([99], ['rocket.example']), ([1], []),
                ([1], ['missing.example']), ([1], ['rocket.example', 'rocket.example'])]:
            with self.subTest(ids=ids, trackers=trackers), self.assertRaises(ClientError):
                self.manager.preview(ids, trackers)
        self.client_factory.assert_not_called()
        self.radarr_factory.assert_not_called()

    def test_every_tracker_needs_mapping_and_only_enabled_indexers_can_be_mapped(self):
        self.manager.save_mappings({'rocket.example': [11]})
        self.client_factory.reset_mock()
        with self.assertRaises(ClientError):
            self.preview(trackers=['rocket.example', 'other.example'])
        self.client_factory.assert_not_called()
        for mapping in [{'missing.example': [11]}, {'rocket.example': []}, {'rocket.example': [True]},
                        {'rocket.example': [11, 11]}, {'rocket.example': [99]}]:
            with self.subTest(mapping=mapping), self.assertRaises(ClientError):
                self.manager.save_mappings(mapping)
        self.client.catalog[0]['enabled'] = False
        with self.assertRaises(ClientError):
            self.manager.save_mappings({'rocket.example': [11]})
        with self.assertRaises(ClientError):
            self.preview()

    def test_mapping_is_persistent_and_scoped_by_qui_origin_and_instance(self):
        restarted = QuiSearchManager(self.config, self.store, self.worker)
        self.assertEqual(restarted.indexers()['mappings']['rocket.example'], [11])
        for changed in [replace(self.config, qui_instance_id=4), replace(self.config, qui_url='http://other.example')]:
            restarted.reconfigure(changed)
            self.assertEqual(restarted.indexers()['mappings'], {})
        restarted.reconfigure(self.config)
        self.assertEqual(restarted.indexers()['mappings']['rocket.example'], [11])

    def test_no_file_or_changed_radarr_path_cannot_be_searched(self):
        self.library[0]['hasFile'] = False
        with self.assertRaises(ClientError):
            self.preview()
        self.library[0]['hasFile'] = True
        self.library[0]['movieFile']['path'] += '.changed'
        with self.assertRaises(ClientError):
            self.preview()
        self.assertEqual(self.client.searches, [])

    def test_changed_indexer_mapping_file_or_config_invalidates_start(self):
        preview = self.preview()
        self.client.catalog[0]['indexer_id'] = 999
        with self.assertRaises(ClientError):
            self.manager.start(preview['preview_id'])
        self.client.catalog[0]['indexer_id'] = 7
        preview = self.preview()
        Path(self.snapshot['movies'][0]['path']).write_bytes(b'changed content')
        with self.assertRaises(ClientError):
            self.manager.start(preview['preview_id'])
        preview = self.preview()
        self.manager.save_mappings({'rocket.example': [22]})
        with self.assertRaises(ClientError):
            self.manager.start(preview['preview_id'])
        self.assertEqual(self.client.searches, [])

    def test_serial_search_only_uses_frozen_movie_and_indexer_ids_and_does_not_repeat(self):
        preview = self.preview([3, 1])
        result = self.start(preview)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual((result['current'], result['total']), (2, 2))
        self.assertEqual([movie['id'] for movie, ids in self.client.searches], [3, 1])
        self.assertTrue(all(ids == [11] for movie, ids in self.client.searches))
        self.assertEqual(self.client.searches[0][0]['imdbId'], 'tt0000003')
        self.manager.start(preview['preview_id'])
        self.assertEqual(len(self.client.searches), 2)
        self.assertEqual(self.store.list_history(kind='qui')['total'], 2)
        self.assertEqual(self.store.snapshot(), self.snapshot)
        self.assertFalse(self.worker.state['running'])

    def test_public_and_saved_results_never_contain_download_credentials_or_guids(self):
        self.client.response['candidates'][0]['title'] = 'Film qui-secret https://secret.example/path?apikey=abc'
        result = self.start()
        with self.store.lock:
            saved = self.store._get(self.manager._key('job'))
        for rendered in (json.dumps(result), json.dumps(saved)):
            for secret in ('qui-secret', 'private-key', 'private-guid', 'prowlarr.example', 'secret.example'):
                self.assertNotIn(secret, rendered)
            self.assertNotIn('download_url', rendered)
        self.assertTrue(result['movies'][0]['candidates'][0]['import_available'])
        restored = QuiSearchManager(self.config, self.store, self.worker)
        self.assertFalse(restored.status()['movies'][0]['candidates'][0]['import_available'])
        self.assertEqual(restored.status()['movies'][0]['candidates'][0]['title'], result['movies'][0]['candidates'][0]['title'])

    def test_download_is_movie_bound_and_checked_against_selected_tracker_hosts(self):
        result = self.start()
        candidate = result['movies'][0]['candidates'][0]
        with self.assertRaises(ClientError):
            self.manager.candidate_torrent('foreign-job', candidate['id'])
        self.assertEqual(self.client.downloads, [])
        movie_id, data = self.manager.candidate_torrent(result['job_id'], candidate['id'])
        self.assertEqual((movie_id, data), (1, torrent()))
        self.assertEqual(self.client.downloads[0][1]['id'], 11)
        self.client.data = torrent('other.example')
        with self.assertRaises(ClientError):
            self.manager.candidate_torrent(result['job_id'], candidate['id'])
        self.assertFalse(self.worker.state['running'])

    def test_expired_or_changed_catalog_download_does_not_fetch_torrent(self):
        result = self.start()
        candidate = result['movies'][0]['candidates'][0]
        self.client.catalog[0]['base_url'] = 'https://different.example'
        with self.assertRaises(ClientError):
            self.manager.candidate_torrent(result['job_id'], candidate['id'])
        self.assertEqual(self.client.downloads, [])
        self.client.catalog[0]['base_url'] = 'https://prowlarr.example'
        self.manager._refs[candidate['id']]['expires'] = 0
        with self.assertRaises(ClientError):
            self.manager.candidate_torrent(result['job_id'], candidate['id'])
        self.assertEqual(self.client.downloads, [])
        self.assertFalse(self.manager.status()['movies'][0]['candidates'][0]['import_available'])

    def test_expiry_during_download_rejects_returned_torrent(self):
        result = self.start()
        candidate = result['movies'][0]['candidates'][0]
        self.client.download_hook = lambda: self.manager._refs[candidate['id']].update(expires=0)
        with self.assertRaises(ClientError):
            self.manager.candidate_torrent(result['job_id'], candidate['id'])

    def test_identical_mapping_save_between_reference_lookup_and_reservation_revokes_download(self):
        result = self.start()
        candidate = result['movies'][0]['candidates'][0]
        original_reservation = self.manager._reservation
        @contextmanager
        def interleaved_mapping_save():
            with patch.object(self.manager, '_reservation', original_reservation):
                self.manager.save_mappings({'rocket.example': [11], 'other.example': [22]})
            with original_reservation():
                yield
        with patch.object(self.manager, '_reservation', interleaved_mapping_save):
            with self.assertRaises(ClientError):
                self.manager.candidate_torrent(result['job_id'], candidate['id'])
        self.assertEqual(self.client.downloads, [])
        self.assertFalse(self.worker.state['running'])

    def test_replaced_reference_or_changed_job_during_download_cannot_return_bytes(self):
        for mutation in ('reference', 'job'):
            with self.subTest(mutation=mutation):
                result = self.start()
                candidate_id = result['movies'][0]['candidates'][0]['id']
                def change():
                    if mutation == 'reference':
                        self.manager._refs[candidate_id] = dict(self.manager._refs[candidate_id])
                    else:
                        self.manager._job['job_id'] = 'another-completed-job'
                self.client.download_hook = change
                with self.assertRaises(ClientError):
                    self.manager.candidate_torrent(result['job_id'], candidate_id)
                self.assertFalse(self.worker.state['running'])
                self.client.download_hook = None

    def test_download_reference_lasts_up_to_24_hours_without_extending_preview(self):
        preview = self.preview()
        self.assertEqual(self.manager.PREVIEW_SECONDS, 300)
        self.assertTrue(any('24 Stunden' in warning for warning in preview['warnings']))
        result = self.start(preview)
        candidate = result['movies'][0]['candidates'][0]
        remaining = self.manager._refs[candidate['id']]['expires'] - time.monotonic()
        self.assertGreater(remaining, 23 * 60 * 60)
        self.assertLessEqual(remaining, 24 * 60 * 60 + 1e-6)  # float clock subtraction can round upward
        with patch('linkcheck.qui_search_manager.time.monotonic', return_value=time.monotonic() + 2 * 60 * 60):
            self.assertTrue(self.manager.status()['movies'][0]['candidates'][0]['import_available'])

    def test_stop_only_stops_future_requests_and_never_acts_on_another_job(self):
        entered, release = threading.Event(), threading.Event()
        def wait(movie):
            entered.set()
            release.wait(3)
        self.client.search_hook = wait
        preview = self.preview([1, 2])
        try:
            result = self.manager.start(preview['preview_id'])
            self.assertTrue(entered.wait(2))
            with self.assertRaises(ClientError):
                self.manager.stop('stale-job')
            self.manager.stop(result['job_id'])
            self.assertTrue(self.worker.state['running'])
            release.set()
            self.manager.thread.join(3)
        finally:
            release.set()
        result = self.manager.status()
        self.assertEqual((result['status'], result['current'], result['total']), ('stopped', 1, 2))
        self.assertEqual(len(self.client.searches), 1)
        self.assertEqual(result['movies'][1]['status'], 'pending')

    def test_restart_marks_active_job_interrupted_without_any_remote_call(self):
        result = self.start()
        with self.store.lock, self.store.db:
            value = self.store._get(self.manager._key('job'))
            value.update(running=True, status='running')
            value['movies'][0].update(status='searching', complete=False)
            self.store._put(self.manager._key('job'), value)
        self.client_factory.reset_mock()
        restored = QuiSearchManager(self.config, self.store, self.worker)
        self.assertEqual(restored.status()['status'], 'interrupted')
        self.assertFalse(restored.status()['running'])
        self.assertEqual(restored.status()['movies'][0]['status'], 'interrupted')
        self.client_factory.assert_not_called()
        self.assertIsNone(restored.thread)
        self.assertEqual(restored.status()['job_id'], result['job_id'])

    def test_failed_initial_persistence_never_searches_and_preserves_old_state(self):
        preview = self.preview()
        previous = deepcopy(self.worker.state)
        with patch.object(self.store, '_put', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                self.manager.start(preview['preview_id'])
        self.assertEqual(self.client.searches, [])
        self.assertEqual(self.worker.state, previous)
        self.assertIsNone(self.manager.thread)

    def test_partial_or_failed_response_is_not_reported_as_no_results_success(self):
        self.client.response = dict(complete=False, message='Indexer unavailable', candidates=[])
        result = self.start()
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(result['movies'][0]['complete'])
        self.assertIn('unvollständig', result['movies'][0]['message'])
        self.assertNotIn('Keine Suchkandidaten', result['movies'][0]['message'])
        self.assertEqual(self.store.list_history()['items'][0]['status'], 'error')

    def test_unselected_candidate_is_rejected_without_download_reference(self):
        self.client.response['candidates'][0]['indexer_id'] = 22
        result = self.start()
        self.assertEqual(result['movies'][0]['status'], 'error')
        self.assertEqual(result['movies'][0]['candidates'], [])
        self.assertEqual(len(self.manager._refs), 0)

    def test_result_caps_are_explicit_and_never_claim_complete(self):
        self.client.response['candidates'] *= 3
        for index, row in enumerate(self.client.response['candidates']):
            self.client.response['candidates'][index] = dict(row, guid=f'guid-{index}')
        with patch('linkcheck.qui_search_manager.MAX_CANDIDATES', 2):
            result = self.start()
        self.assertEqual(len(result['movies'][0]['candidates']), 2)
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(result['movies'][0]['complete'])

    def test_known_unsupported_downloads_are_not_offered_and_missing_ids_do_not_collapse_titles(self):
        self.client.allow_download = False
        result = self.start()
        self.assertFalse(result['movies'][0]['candidates'][0]['import_available'])
        self.assertEqual(len(self.manager._refs), 0)
        self.client.response['candidates'] = [dict(indexer_id=11, title=title, size=1, seeders=0)
                                               for title in ('First release', 'Second release')]
        result = self.start()
        self.assertEqual([row['title'] for row in result['movies'][0]['candidates']], ['First release', 'Second release'])
        self.assertTrue(result['movies'][0]['complete'])

    def test_thread_start_failure_releases_worker_slot_and_never_searches(self):
        preview = self.preview()
        with patch('linkcheck.qui_search_manager.threading.Thread.start', side_effect=RuntimeError('denied')):
            with self.assertRaises(ClientError):
                self.manager.start(preview['preview_id'])
        self.assertFalse(self.worker.state['running'])
        self.assertFalse(self.manager.status()['running'])
        self.assertEqual(self.manager.status()['status'], 'failed')
        self.assertIsNone(self.manager.thread)
        self.assertEqual(self.client.searches, [])
        self.manager.start(preview['preview_id'])
        self.assertEqual(self.client.searches, [])

    def test_client_close_failure_releases_worker_slot(self):
        preview = self.preview()
        def fail():
            if self.client.searches:
                raise OSError('close failure')
        self.client.close_hook = fail
        result = self.start(preview)
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(result['running'])
        self.assertFalse(self.worker.state['running'])
        self.assertTrue(result['movies'][0]['candidates'])

    def test_history_failure_stops_following_movies_but_preserves_result(self):
        with patch.object(self.store, 'append_history', side_effect=OSError('full')):
            with self.assertLogs('linkcheck.history', level='WARNING'):
                result = self.start(self.preview([1, 2]))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(len(self.client.searches), 1)
        self.assertTrue(result['movies'][0]['candidates'])
        self.assertNotIn('history_id', result['movies'][0])
        self.assertEqual(result['movies'][1]['status'], 'pending')

    def test_shared_worker_slot_remains_reserved_through_client_cleanup(self):
        entered, release = threading.Event(), threading.Event()
        preview = self.preview()
        def close():
            if self.client.searches:
                entered.set()
                release.wait(3)
        self.client.close_hook = close
        try:
            self.manager.start(preview['preview_id'])
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.worker.state['running'])
            with self.assertRaises(ClientError):
                self.manager.indexers()
            release.set()
            self.manager.thread.join(3)
        finally:
            release.set()
        self.assertFalse(self.worker.state['running'])

    def test_reconfigure_invalidates_previews_and_download_refs(self):
        result = self.start()
        preview = self.preview()
        self.manager.reconfigure(replace(self.config, qui_api_key='new-secret'))
        with self.assertRaises(ClientError):
            self.manager.start(preview['preview_id'])
        self.assertFalse(self.manager.status()['movies'][0]['candidates'][0]['import_available'])
        self.assertEqual(self.manager.status()['job_id'], result['job_id'])


if __name__ == '__main__':
    unittest.main()
