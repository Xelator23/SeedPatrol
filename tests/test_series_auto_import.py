"""Sonarr opt-in, real Qui search worker and piece checks, no live clients."""

from copy import deepcopy
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from linkcheck.torrent_import_manager import AutomaticImportError
from linkcheck.torrent_meta import parse_torrent
from tests import test_series_flow as fixtures


class SeriesAutoImportTests(unittest.TestCase):
    join = fixtures.SeriesFlowTests.join
    post = fixtures.SeriesFlowTests.post
    scan = fixtures.SeriesFlowTests.scan
    start_search = fixtures.SeriesFlowTests.start_search

    def setUp(self):
        fixtures.SeriesFlowTests.setUp(self)
        for module in ('qui_search_manager', 'torrent_import_plan'):
            radarr = self.enterContext(patch(f'linkcheck.{module}.RadarrClient'))
            self.addCleanup(radarr.assert_not_called)
        self.manager = self.app.extensions['linkcheck_qui_search']
        self.save = self.torrents / 'TV'
        self.qbit.import_options.return_value = dict(categories=[dict(name='TV', save_path=str(self.save))],
                                                     tags=['serie'])
        self.options = dict(category='TV', tags=['serie'], connection_id=self.client.get(
            '/api/torrent-import/options').json['import_preferences']['connection_id'])
        self.offers, self.payloads = {}, {}
        self.search.search_tv.side_effect = self.lookup
        self.search.download = lambda candidate, indexer, cancel=None: self.payloads[candidate['guid']]

    def offer(self, season, episode, key, data, indexer=11):
        # Identical display titles are intentional. Only the verified files determine coverage.
        raw = dict(self.search.response['candidates'][0], title='Nordlicht', guid=key, indexer_id=indexer)
        self.offers.setdefault((season, episode), []).append(raw)
        self.payloads[key] = data
        return data

    def lookup(self, show, indexers, season, episode):
        return dict(complete=True, candidates=[deepcopy(row) for row in self.offers.get((season, episode), [])
                                               if row['indexer_id'] in indexers])

    def arm(self, job, status=202):
        self.post('/api/qui/search/auto-import', dict(job_id=job['job_id'], **self.options), status)
        return self.client.get('/api/qui/search').json

    def executor(self, first_error=None):
        def execute(*args, **kwargs):
            kwargs['prewrite_guard']()
            if first_error and mock.call_count == 1:
                raise first_error
            return dict(status='imported', verified=True, started=True, stopped=False, history_saved=True)
        mock = self.enterContext(patch.object(self.manager.imports, 'execute_automatic', side_effect=execute))
        return mock

    def assert_import(self, call, data, ids, scope=None):
        self.assertEqual(call.args[:5], (None if scope else ids[0], data, str(self.save), 'TV', ['serie']))
        self.assertEqual(call.kwargs['library'], 'sonarr')
        self.assertEqual(call.kwargs.get('series_scope'), scope)
        self.assertEqual(call.kwargs['verified_hash'], parse_torrent(data)['infohash'])
        self.assertCountEqual(call.kwargs['episode_files'], ids)

    def add_seventh(self):
        video = Path(self.files[0]['movieFile']['path']).with_name('episode7.mkv')
        video.write_bytes(b'episode-seven')
        self.files.append(dict(self.files[0], id=3, title='Nordlicht S02E07',
            episodes=[dict(id=7, number=7, title='Siebte', season=2)],
            movieFile=dict(id=3, path=str(video), size=video.stat().st_size)))
        return fixtures.season_torrent([self.content[1], video.read_bytes()],
            [b'Original.S02E05E06.mkv', b'Original.S02E07.mkv'])

    def move_first_to_season_one(self):
        first = self.files[0]
        first.update(season=1, title='Nordlicht S01E01', episodes=[dict(season=1, id=1, number=1, title='Pilot')])
        old = Path(first['movieFile']['path'])
        new = old.parent.parent / 'Season 01' / 'pilot.mkv'
        new.parent.mkdir()
        old.rename(new)
        first['movieFile']['path'] = str(new)

    def test_packs_only_counts_both_seasons_when_one_release_already_covers_them(self):
        self.move_first_to_season_one()
        self.offer(1, None, 'both', fixtures.season_torrent(
            self.content, [b'Original.S01E01.mkv', b'Original.S02E05E06.mkv'], name=b'Nordlicht.TV'))
        job = self.start_search([1, 2], series_scope=dict(series_id=88), packs_only=True)
        self.search.search_tv.assert_called_once_with({'title': 'Nordlicht'}, [11], 1, None)
        self.assertEqual(job['series_progress'], dict(kind='pack', current=2, total=2))
        self.assertEqual(job['movies'][0]['pack_title'], 'Nordlicht · Serie')
        self.assertEqual(self.client.get('/api/history?kind=qui&library=sonarr').json['total'], 1)

    def test_packs_only_imports_only_the_verified_pack_and_leaves_the_gap(self):
        pack = self.offer(2, None, 'pack', self.add_seventh())
        self.offer(2, 3, 'single', fixtures.season_torrent(self.content[:1]))
        self.offer(2, None, 'mismatch', fixtures.season_torrent([b'!' * len(self.content[0]), self.content[1]]))
        execute = self.executor()
        scope = dict(series_id=88)
        job = self.start_search([1, 2, 3], series_scope=scope, packs_only=True)
        self.search.search_tv.assert_called_once_with({'title': 'Nordlicht'}, [11], 2, None)
        candidates = job['movies'][0]['candidates']
        self.assertEqual([row['search_kind'] for row in candidates], ['pack', 'pack'])
        self.assertEqual([row['verification']['status'] for row in candidates], ['matched', 'mismatch'])
        self.assertFalse(candidates[1]['import_available'])
        result = self.arm(job)
        self.assertEqual(result['auto_import']['added'], 1, result)
        execute.assert_called_once()
        self.assert_import(execute.call_args, pack, [2, 3], scope)

    def test_partial_pack_and_single_share_a_result_row_but_cover_different_files(self):
        pack = self.offer(2, None, 'pack', self.add_seventh())
        self.offer(2, None, 'alternative', pack.replace(b'Original', b'VersionB'))
        single = self.offer(2, 3, 'single', fixtures.season_torrent(self.content[:1]))
        self.offer(2, 3, 'bad', fixtures.season_torrent([b'!' * len(self.content[0])]))
        scope = dict(series_id=88, season=2)
        execute = self.executor()
        job = self.start_search([1, 2, 3], series_scope=scope)
        execute.assert_not_called()
        self.assertEqual(len(job['movies'][0]['candidates']), 4)
        result = self.arm(job)
        self.assertEqual(result['auto_import']['added'], 2, result)
        self.assertEqual(execute.call_count, 2)
        self.assert_import(execute.call_args_list[0], pack, [2, 3], scope)
        self.assert_import(execute.call_args_list[1], single, [1])
        self.arm(job)
        self.assertEqual(execute.call_count, 2)

    def test_arm_during_search_runs_later_season_pack_before_first_episode(self):
        pack = self.offer(2, None, 'pack', self.add_seventh())
        self.move_first_to_season_one()
        single = self.offer(1, 1, 'pilot', fixtures.season_torrent(self.content[:1], [b'Pilot.S01E01.mkv'],
                                                                 name=b'Nordlicht.S01'))
        waiting, release = threading.Event(), threading.Event()

        def lookup(show, indexers, season, episode):
            if episode == 1:
                waiting.set()
                release.wait(10)
            return self.lookup(show, indexers, season, episode)

        self.search.search_tv.side_effect = lookup
        execute = self.executor()
        self.scan()
        self.manager.save_mappings({'tracker.example': [11]})
        scope = dict(series_id=88)
        preview = self.manager.preview([1, 2, 3], ['tracker.example'], 'sonarr', series_scope=scope)
        self.manager.start(preview['preview_id'])
        worker = self.worker.thread
        try:
            self.assertTrue(waiting.wait(5))
            response = self.client.post('/api/qui/search/auto-import', headers=self.headers,
                json=dict(job_id=self.manager.status()['job_id'], **self.options))
            self.assertEqual(response.status_code, 202, response.json)
            self.assertEqual(self.manager.status()['auto_import']['status'], 'armed')
            execute.assert_not_called()
        finally:
            release.set()
            self.join()
        self.assertIs(worker, self.worker.thread)
        self.assertEqual(execute.call_count, 2, self.manager.status())
        self.assert_import(execute.call_args_list[0], pack, [2, 3], scope)
        self.assert_import(execute.call_args_list[1], single, [1])

    def test_unresolved_partial_pack_reserves_only_its_actual_files(self):
        pack = self.offer(2, None, 'partial', self.add_seventh())
        self.offer(2, None, 'duplicate', pack.replace(b'Original', b'VersionB'))
        single = self.offer(2, 3, 'single', fixtures.season_torrent(self.content[:1]))
        execute = self.executor(AutomaticImportError('Gesicherte Einzelprüfung', safe_to_continue=True,
                                                     uncertain=True, blocked=False, movie_blocked=True))
        result = self.arm(self.start_search([1, 2, 3], series_scope=dict(series_id=88, season=2)))
        self.assertEqual(result['auto_import']['needs_review'], 1, result)
        self.assertEqual(result['auto_import']['added'], 1)
        self.assertEqual(execute.call_count, 2)
        self.assert_import(execute.call_args_list[1], single, [1])

    def test_duplicate_coverage_is_per_tracker(self):
        a = self.offer(2, None, 'first', fixtures.season_torrent(self.content))
        self.offer(2, None, 'duplicate', a.replace(b'Original', b'VersionB'))
        b = self.offer(2, None, 'other', a.replace(b'tracker.example', b'another.example')
                       .replace(b'Original', b'VersionC'), 22)
        execute = self.executor()
        scope = dict(series_id=88, season=2)
        result = self.arm(self.start_search([1, 2], series_scope=scope,
                          mappings={'tracker.example': [11], 'another.example': [22]}))
        self.assertEqual(result['auto_import']['added'], 2, result)
        self.assertEqual(execute.call_count, 2)
        self.assertCountEqual([c.args[1] for c in execute.call_args_list], [a, b])
        for call in execute.call_args_list:
            self.assert_import(call, call.args[1], [1, 2], scope)

    def test_equal_overlapping_packs_leave_one_episode_for_single_lookup_and_import(self):
        first = self.offer(2, None, 'first-two', fixtures.season_torrent(self.content))
        self.offer(2, None, 'last-two', self.add_seventh())
        last = self.offer(2, 7, 'last', fixtures.season_torrent([b'episode-seven'], [b'Original.S02E07.mkv']))
        scope = dict(series_id=88, season=2)
        execute = self.executor()
        job = self.start_search([1, 2, 3], series_scope=scope)
        self.assertEqual([c.args[2:] for c in self.search.search_tv.call_args_list], [(2, None), (2, 7)])
        self.assertEqual([c['verification']['video_count'] for c in job['movies'][0]['candidates']], [2, 2])
        result = self.arm(job)
        self.assertEqual(result['auto_import']['added'], 2)
        self.assertEqual(execute.call_count, 2)
        self.assert_import(execute.call_args_list[0], first, [1, 2], scope)
        self.assert_import(execute.call_args_list[1], last, [3])

    def test_larger_pack_wins_even_when_the_smaller_release_arrives_first(self):
        self.offer(2, None, 'small', self.add_seventh())
        large = self.offer(2, None, 'large', fixtures.season_torrent(self.content + [b'episode-seven']))
        scope = dict(series_id=88, season=2)
        execute = self.executor()
        job = self.start_search([1, 2, 3], series_scope=scope)
        self.assertEqual([c.args[2:] for c in self.search.search_tv.call_args_list], [(2, None)])
        self.assertEqual([c['verification']['video_count'] for c in job['movies'][0]['candidates']], [2, 3])
        result = self.arm(job)
        self.assertEqual(result['auto_import']['added'], 1)
        self.assertEqual(execute.call_count, 1)
        self.assert_import(execute.call_args, large, [1, 2, 3], scope)

    def test_existing_link_or_shared_path_skips_an_episode_on_the_same_tracker(self):
        self.offer(2, 3, 'episode', fixtures.season_torrent(self.content[:1]))
        execute = self.executor()
        for status in ('linked', 'shared'):
            with self.subTest(status=status):
                job = self.start_search([1], episode_only=True)
                self.assertEqual(job['movies'][0]['candidates'][0]['verification']['status'], 'matched')
                snapshot = self.store.snapshot('sonarr')
                row = next(item for item in snapshot['movies'] if item['id'] == 1)
                row['statuses']['tracker.example']['status'] = status
                self.store.set_snapshot(snapshot, 'sonarr')
                result = self.arm(job)
                self.assertEqual(result['auto_import']['skipped'], 1)
                self.assertEqual(result['auto_import']['added'], 0)
                execute.assert_not_called()

    def test_explicit_double_episode_never_adds_pack_or_unconfirmed_release(self):
        self.offer(2, 5, 'pack', fixtures.season_torrent(self.content))
        self.offer(2, 5, 'broken', fixtures.season_torrent([b'bad'], [b'Original.S02E05E06.mkv']))
        single = self.offer(2, 6, 'episode', fixtures.season_torrent(self.content[1:], [b'Original.S02E05E06.mkv']))
        execute = self.executor()
        result = self.arm(self.start_search([2], episode_only=True))
        self.assertEqual(result['auto_import']['added'], 1, result)
        self.assertEqual(execute.call_count, 1)
        self.assert_import(execute.call_args, single, [2])

    def test_no_opt_in_for_failed_verification_or_incomplete_search(self):
        self.offer(2, 3, 'bad', fixtures.season_torrent([b'?' * len(self.content[0])]))
        execute = self.executor()
        self.arm(self.start_search([1], episode_only=True), 409)
        self.offer(2, 3, 'good', fixtures.season_torrent(self.content[:1]))
        self.search.search_tv.side_effect = [dict(complete=False, candidates=[]), self.lookup({}, [11], 2, 3)]
        job = self.start_search([1], series_scope=dict(series_id=88, season=2))
        self.assertEqual(job['status'], 'partial')
        self.arm(job, 409)
        execute.assert_not_called()

    def test_changed_release_after_verification_cannot_be_added(self):
        data = self.offer(2, None, 'pack', fixtures.season_torrent(self.content))
        job = self.start_search([1, 2], series_scope=dict(series_id=88, season=2))
        # Same videos, same indexer and candidate, but a different infohash.
        self.payloads['pack'] = data.replace(b'Original', b'VersionB')
        self.qbit.torrent_by_hash.return_value = None
        result = self.arm(job)
        self.assertEqual(result['auto_import']['added'], 0)
        self.qbit.add_torrent_stopped.assert_not_called()
        self.assertFalse(self.save.exists())

    def test_series_pack_round_trip_through_real_automatic_importer(self):
        self.move_first_to_season_one()
        data = self.offer(1, None, 'both', fixtures.season_torrent(self.content,
            [b'Original.S01E01.mkv', b'Original.S02E05E06.mkv'], name=b'Nordlicht.TV'))
        meta = parse_torrent(data)
        job = self.start_search([1, 2], series_scope=dict(series_id=88))
        self.assertFalse(self.save.exists())
        self.qbit.add_torrent_stopped.assert_not_called()
        state = None

        def transition(value):
            def change(*args, **kwargs):
                nonlocal state
                state = value
            return change

        def torrent(infohash):
            nonlocal state
            if state is None:
                return None
            result = dict(hash=infohash, state=state, save_path=str(self.save), download_path='',
                          auto_tmm=False, category='TV', tags='serie', progress=1, amount_left=0,
                          total_size=meta['total_length'])
            if state == 'checkingUP':
                state = 'stoppedUP'
            return result

        self.qbit.torrent_by_hash.side_effect = torrent
        self.qbit.files.return_value = [dict(name=f['relative_path'], size=f['length'], progress=1, priority=1)
                                        for f in meta['files']]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/announce')]
        self.qbit.add_torrent_stopped.side_effect = transition('stoppedUP')
        self.qbit.recheck.side_effect = transition('checkingUP')
        self.qbit.start_import.side_effect = transition('stalledUP')
        result = self.arm(job)
        self.assertEqual(result['auto_import']['added'], 1, result['auto_import'])
        self.qbit.add_torrent_stopped.assert_called_once()
        self.qbit.recheck.assert_called_once_with(meta['infohash'])
        self.qbit.start_import.assert_called_once_with(meta['infohash'])
        for row, item in zip(self.files, meta['files']):
            self.assertTrue(Path(row['movieFile']['path']).samefile(self.save / item['relative_path']))
        for row in self.store.snapshot('sonarr')['movies']:
            self.assertEqual(row['statuses']['tracker.example']['status'], 'linked')
        self.assertEqual(self.store.snapshot(), self.previous)
