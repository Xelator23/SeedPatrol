"""Use the existing local Arr/Client fixtures to exercise the actual worker boundaries."""

from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch

from linkcheck import instances
from linkcheck.clients import ClientError
from linkcheck.repair_fs import execute_repair
from linkcheck.scanner import scan
from linkcheck.torrent_meta import parse_torrent
from tests import test_automatic_sonarr as automatic
from tests import test_qui_search_auto_import as search
from tests import test_release_flow as releases
from tests import test_series_repairs as repairs
from tests import test_torrent_import_integration as imports
from tests.test_torrent_import_plan import bencode, metainfo


def configure(store, config, library, add, remove):
    registry = instances.initial(config)
    registry['instances'][library][0].update(add_tags=add, remove_tags=remove)
    store.set_settings({}, instance_registry=registry)


class TaggedExistingTorrents(TestCase):
    open = releases.ReleaseFlow.open
    add = releases.ReleaseFlow.add
    post = releases.ReleaseFlow.post
    preview = releases.ReleaseFlow.preview
    selection = releases.ReleaseFlow.selection

    def setUp(self):
        releases.ReleaseFlow.setUp(self)
        self.download.update(category='Shared', tags='source, HD')
        self.tag_writes = []
        self.available = ['source', 'HD', 'done']

    def api(self, client, method, path, **kwargs):
        if path == 'api/v3/movie':
            return Mock(json=Mock(return_value=[self.movie]))
        if path == 'api/v2/torrents/info' and not kwargs.get('params') and hasattr(self, 'repairs'):
            return Mock(json=Mock(return_value=[self.download]))
        if path == 'api/v2/torrents/tags':
            return Mock(json=Mock(return_value=self.available))
        if path in ('api/v2/torrents/addTags', 'api/v2/torrents/removeTags'):
            data = kwargs['data']
            self.assertEqual(data['hashes'], self.download['hash'])
            if not hasattr(self, 'repairs'):
                self.assertEqual(self.scanner.call_count, 1)
            self.assertIsNone(self.store._get('release_pending'))
            self.tag_writes.append((path.split('/')[-1], data['tags']))
            self.download['tags'] = 'source, HD, done' if path.endswith('addTags') else 'HD, done'
            return Mock(status_code=200, text='')
        return releases.ReleaseFlow.api(self, client, method, path, **kwargs)

    def prepare_movie_copy(self):
        target, source = self.add(movie=True, new=b'old')
        self.rows[0]['statuses'] = {'tracker.test': dict(status='copy', torrent_names=[self.download['name']])}
        self.store.set_snapshot(dict(movies=self.rows))
        configure(self.store, self.config, 'radarr', ['done'], ['source'])
        self.repairs = self.app.extensions['linkcheck_repairs']
        self.assertTrue(self.repairs.start_plan(7, 'tracker.test'))
        self.scans.thread.join(timeout=5)
        public = self.repairs.public()
        self.assertIsNone(public['error'])
        self.assertIn('done', str(public['plan']['warnings']))
        self.assertFalse(self.tag_writes)
        self.assertFalse(target.samefile(source))
        return public['plan']['id'], target, source

    def test_confirmed_movie_repair_applies_rules(self):
        plan_id, target, source = self.prepare_movie_copy()
        self.assertTrue(self.repairs.start_apply(plan_id))
        self.scans.thread.join(timeout=5)
        public = self.repairs.public()
        self.assertTrue(target.samefile(source), public)
        self.assertEqual(self.tag_writes, [('addTags', 'done'), ('removeTags', 'source')], public)
        self.assertIn('qBittorrent', public['result']['message'])

    def test_changed_rule_aborts_movie_repair_before_writes(self):
        plan_id, target, source = self.prepare_movie_copy()
        configure(self.store, self.config, 'radarr', [], ['source'])
        self.assertTrue(self.repairs.start_apply(plan_id))
        self.scans.thread.join(timeout=5)
        self.assertTrue(self.repairs.public()['error'])
        self.assertFalse(target.samefile(source))
        self.assertFalse(self.tag_writes)

    def test_radarr_changes_only_selected_torrent_after_rescan(self):
        configure(self.store, self.config, 'radarr', ['done'], ['source'])
        self.add(movie=True)
        plan = self.preview(library='radarr', movie_id=7)
        self.assertIn('source', plan['tag_notice'])
        self.assertFalse(self.tag_writes)
        result = self.post('apply', self.selection(plan))
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertEqual(self.tag_writes, [('addTags', 'done'), ('removeTags', 'source')], result)
        self.assertTrue(result['tag_result'])

    def test_sonarr_multiple_episodes_one_torrent_one_write_per_action(self):
        configure(self.store, self.config, 'sonarr', ['done'], ['source'])
        self.add()
        self.add(2)
        result = self.post('apply', self.selection(self.preview()))
        self.assertEqual(self.tag_writes, [('addTags', 'done'), ('removeTags', 'source')], result)

    def test_one_unconfirmed_episode_prevents_retagging_the_pack(self):
        configure(self.store, self.config, 'sonarr', ['done'], ['source'])
        self.add()
        self.add(2)
        plan = self.preview()

        def partial_refresh(*args, **kwargs):
            result = scan(*args, **kwargs)
            result['verified_links'].pop(602)
            return result

        self.scanner.side_effect = partial_refresh
        with patch('linkcheck.library_tags.apply_linked') as apply:
            result = self.post('apply', self.selection(plan))
            self.assertEqual([r['status'] for r in result['results']], ['completed', 'uncertain'])
            apply.assert_not_called()

    def test_missing_tag_does_not_reverse_a_verified_replacement(self):
        configure(self.store, self.config, 'radarr', ['done'], ['source'])
        self.add(movie=True)
        plan = self.preview(library='radarr', movie_id=7)
        self.available.remove('done')
        result = self.post('apply', self.selection(plan))
        self.assertFalse(self.tag_writes)
        self.assertEqual(result['results'][0]['status'], 'completed', result)
        self.assertTrue(result['tag_result'])


class TaggedRepairs(TestCase):
    tracker = repairs.SeriesRepairTests.tracker
    headers = repairs.SeriesRepairTests.headers
    setUp = repairs.SeriesRepairTests.setUp
    request = repairs.SeriesRepairTests.request
    finish = repairs.SeriesRepairTests.finish
    plan = repairs.SeriesRepairTests.plan
    apply = repairs.SeriesRepairTests.apply
    linked = repairs.SeriesRepairTests.linked

    def test_pair_batch_after_verified_series_repair(self):
        configure(self.store, self.config, 'sonarr', ['done'], ['source'])
        with patch('linkcheck.library_tags.apply_linked', return_value='Tag-Test') as apply:
            plan = self.plan()
            self.assertIn('done', str(plan['warnings']))
            apply.assert_not_called()
            result = self.apply(plan)
            self.assertIn('Tag-Test', result['result']['message'])
            self.assertEqual(self.linked(), {12, 13})
            apply.assert_called_once_with(self.scans, 'sonarr', [
                dict(hash='internal-torrent-hash', source=str(self.sources[n]), target=str(self.targets[n]))
                for n in (12, 13)])

    def test_cancelled_batch_never_retags(self):
        configure(self.store, self.config, 'sonarr', ['done'], ['source'])
        plan = self.plan()

        def cancel_after_first(*args):
            result = execute_repair(*args)
            self.scans.cancel.set()
            return result

        with patch('linkcheck.library_tags.apply_linked') as apply, \
                patch('linkcheck.repair_manager.execute_repair', side_effect=cancel_after_first):
            self.apply(plan)
            self.assertEqual(len(self.linked()), 1)
            apply.assert_not_called()


class TaggedMovieImports(TestCase):
    tearDown = imports.TorrentImportIntegrationTests.tearDown
    join = imports.TorrentImportIntegrationTests.join

    def setUp(self):
        imports.TorrentImportIntegrationTests.setUp(self)
        self.manager = self.app.extensions['linkcheck_imports']
        self.expected_files = [(self.source, 'Release/Original.mkv', self.source.read_bytes())]
        self.torrent_bytes = bencode(metainfo([('Original.mkv', self.source.read_bytes())]))
        self.infohash = parse_torrent(self.torrent_bytes)['infohash']
        configure(self.store, self.config, 'radarr', ['verified'], ['old'])

    def plan(self):
        response = self.client.post('/api/torrent-import/plan', headers=self.headers,
            data=dict(movie_id='7', category='Archive', tags='["seed","old"]',
                      save_path=str(self.save_path), torrent=(BytesIO(self.torrent_bytes), 'selected.torrent')))
        self.assertEqual(response.status_code, 202, response.json)
        self.join()
        plan = self.manager.public()['plan']
        self.assertIsNotNone(plan, self.manager.public())
        self.assertEqual(plan['tags'], ['seed', 'verified'])
        self.assertFalse(self.submissions)
        return plan['id']

    def test_manual_import_merges_tags_into_preview_and_submission(self):
        self.manager.start_apply(self.plan())
        self.join()
        self.assertTrue(self.started, self.manager.public())
        self.assertEqual(self.submissions[0]['tags'], ['seed', 'verified'])

    def test_rule_change_invalidates_reviewed_import(self):
        identity = self.plan()
        configure(self.store, self.config, 'radarr', [], [])
        with self.assertRaises(ClientError):
            self.manager.start_apply(identity)
        self.assertFalse(self.submissions)


class TaggedSeriesImports(TestCase):
    setUp = automatic.AutomaticSonarrTests.setUp
    join = automatic.AutomaticSonarrTests.join
    configure = automatic.AutomaticSonarrTests.configure
    execute = automatic.AutomaticSonarrTests.execute

    def test_sonarr_automatic_import_merges_tags_for_added_torrent_only(self):
        configure(self.store, self.cfg, 'sonarr', ['ready'], ['old'])
        result = self.execute(tags=['old'], expected_binding=self.manager._binding())
        self.assertEqual(result['status'], 'imported', result)
        self.qbit.add_torrent_stopped.assert_called_once_with(self.args['torrent_bytes'], str(self.save), 'TV', ['ready'])
        result = self.execute(tags=['old'], expected_binding=self.manager._binding())
        self.assertEqual(result['status'], 'already_exists')
        self.qbit.add_torrent_stopped.assert_called_once()
        self.qbit.add_tags.assert_not_called()
        self.qbit.remove_tags.assert_not_called()


class TaggedSearch(TestCase):
    setUp = search.QuiSearchAutoImportTests.setUp
    tearDown = search.QuiSearchAutoImportTests.tearDown
    start = search.QuiSearchAutoImportTests.start
    preview = search.QuiSearchAutoImportTests.preview
    arm = search.QuiSearchAutoImportTests.arm
    finished = search.QuiSearchAutoImportTests.finished

    def test_armed_search_records_effective_tags(self):
        self.worker.store = self.store
        configure(self.store, self.config, 'radarr', ['verified'], ['cross'])
        self.arm(self.start())
        job = self.finished()
        self.assertEqual(job['auto_import']['tags'], ['verified'])
        self.assertEqual(self.imports.calls[0]['tags'], ['verified'])
