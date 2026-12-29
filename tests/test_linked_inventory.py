from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from linkcheck import import_journal, import_recovery, linked_inventory as linked, torrent_import_fs as fs
from linkcheck.clients import ClientError
from linkcheck.repair_fs import _signature
from linkcheck.scanner import _Cancelled, _inspect
from tests import test_torrent_import_fs as fixtures
from tests.test_import_recovery import ExistingTorrent


class LinkedInventoryTests(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = fixtures.TorrentImportFilesystemTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.config = fixture.config
        self.config.qbit_url = 'http://example.invalid'
        self.folder = fixture.torrents / 'seeding' / 'Release'
        self.folder.mkdir(parents=True)
        self.video, _, self.nfo = fixture.plan['files']
        self.movie = Path(self.video['source'])
        self.anchor = self.folder / 'original.mkv'
        self.anchor.hardlink_to(self.movie)
        self.video['source_signature'] = _signature(self.movie.stat())
        self.donor = dict(hash='a' * 40, name='Release', state='stalledUP', progress=1, amount_left=0,
                          save_path=str(self.folder.parent), content_path=str(self.folder), total_size=0)
        self.rows = []
        self.declare(self.anchor)
        sidecar = self.add('original.nfo', Path(self.nfo['source']).read_bytes())
        self.nfo.update(source=str(sidecar), torrent_anchor=str(self.anchor), source_signature=_signature(sidecar.stat()))
        self.client = Mock()
        self.client.torrents.return_value = [self.donor]
        self.client.files.return_value = self.rows
        factory = patch.object(linked, 'create_torrent_client', return_value=self.client)
        self.factory = factory.start()
        self.addCleanup(factory.stop)

    def declare(self, path):
        size = path.stat().st_size
        self.donor['total_size'] += size
        self.rows.append(dict(name=path.relative_to(self.folder.parent).as_posix(), size=size, priority=1, progress=1))

    def add(self, name, data=b'file'):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.declare(path)
        return path

    def videos(self):
        return [_inspect(self.movie, Path(self.config.data_root), (self.fixture.movie_root,))]

    def lookup(self):
        return linked.lookup(self.config, self.videos(), self.fixture.cancel)

    def with_live_donor(self):
        qbit = self.fixture.qbit
        original_files = qbit.files
        qbit.files = lambda key: self.rows if key == self.donor['hash'] else original_files(key)
        qbit.torrents = self.client.torrents

    def test_only_declared_safe_companions_returned_for_both_backends(self):
        self.add('Subs/de.srt')
        self.add('Subs/German/forced.srt')
        self.add('Subs/OtherRelease/unrelated.srt')
        self.add('Sample/preview.mkv')
        self.add('Proof/image.jpg')
        self.add('release.sfv')
        self.add('Unrelated/other.nfo')
        self.add('install.exe')
        (self.folder / 'not-declared.nfo').write_bytes(b'ignored')
        self.config.qui_url, self.config.qui_api_key, self.config.qui_instance_id = 'http://example.invalid', 'x', 1
        for self.config.torrent_backend in ('qbit', 'qui'):
            entries = self.lookup()
            self.assertEqual({source.path.name for source, _ in entries},
                             {'original.nfo', 'de.srt', 'forced.srt', 'preview.mkv', 'image.jpg', 'release.sfv'})
            self.assertEqual({anchor for _, anchor in entries}, {str(self.anchor)})
        self.assertEqual(self.client.close.call_count, 2)

    def test_no_network_without_configuration_or_hardlink_and_cancel_propagates(self):
        self.config.qbit_url = ''
        self.assertEqual(self.lookup(), [])
        self.config.qbit_url = 'http://example.invalid'
        self.anchor.unlink()
        self.assertEqual(self.lookup(), [])
        self.fixture.cancel.set()
        with self.assertRaises(_Cancelled):
            self.lookup()
        self.factory.assert_not_called()

    def test_failed_inventory_is_optional_and_scan_is_bounded(self):
        self.client.torrents.side_effect = ClientError('unavailable')
        self.assertEqual(self.lookup(), [])
        self.client.torrents.side_effect = None
        self.client.torrents.return_value = [dict(self.donor, hash=f'{n:040x}') for n in range(100)]
        self.client.files.return_value = []
        self.assertEqual(self.lookup(), [])
        self.assertEqual(self.client.files.call_count, linked._MAX_LOOKUPS)

    def test_title_and_size_narrow_requests_but_do_not_substitute_for_hardlinks(self):
        self.client.torrents.return_value = [dict(self.donor, hash=f'{n:040x}', name='Other')
                                             for n in range(100)]
        self.client.torrents.return_value.append(dict(self.donor, name='Radarr.Exact.Name'))
        self.client.files.side_effect = lambda key: self.rows if key == self.donor['hash'] else []
        self.assertEqual(len(self.lookup()), 1)
        self.assertEqual(self.client.files.call_args_list[0].args, (self.donor['hash'],))
        self.client.files.reset_mock()
        self.client.torrents.return_value = [dict(self.donor, total_size=1)]
        self.assertEqual(self.lookup(), [])
        self.client.files.assert_not_called()

    def test_incomplete_corrupt_and_mixed_releases_rejected(self):
        for change in (dict(progress=.999), dict(amount_left=1), dict(state='checkingUP'),
                       dict(content_path=str(self.folder.parent)), dict(total_size=9999)):
            with self.subTest(change=change), patch.dict(self.donor, change):
                self.assertEqual(self.lookup(), [])
        for change in (dict(progress=.997), dict(priority=0), dict(name='Release/../original.nfo'),
                       dict(name='Release/original.mkv'), dict(size=0)):
            with self.subTest(change=change), patch.dict(self.rows[-1], change):
                self.assertEqual(self.lookup(), [])
        self.add('Other/unrelated.mp4')
        self.assertEqual(self.lookup(), [])

    def test_sonarr_episode_directory_does_not_authorize_sibling_extras(self):
        self.config.series_root, self.config.movie_root = self.config.movie_root, str(self.fixture.root / 'data/movies2')
        episode = self.folder / 'S01E01'
        episode.mkdir()
        self.anchor.rename(episode / 'episode.mkv')
        self.rows[0]['name'] = 'Release/S01E01/episode.mkv'
        expected = self.add('S01E01/episode.nfo')
        self.add('S01E02/other.nfo')
        self.assertEqual([source.path for source, _ in self.lookup()], [expected])

    def test_copy_and_changed_anchor_do_not_prove_a_link(self):
        videos = self.videos()
        self.assertEqual(linked.checked_source(self.config, self.nfo, videos).path, Path(self.nfo['source']))
        self.anchor.unlink()
        self.anchor.write_bytes(self.movie.read_bytes())
        with self.assertRaises(ClientError):
            linked.checked_source(self.config, self.nfo, videos)
        with self.assertRaises(ClientError):
            fs._plan_paths(self.config, self.fixture.plan)

    def test_external_video_and_forged_paths_rejected(self):
        for fields in (dict(kind='video'), dict(torrent_anchor=self.video['source']),
                       dict(torrent_anchor=None), dict(source=str(self.movie)), dict(source_signature='stale')):
            with self.subTest(fields=fields), patch.dict(self.nfo, fields), self.assertRaises(ClientError):
                fs._plan_paths(self.config, self.fixture.plan)
        with patch.dict(self.video, dict(source=str(self.anchor), torrent_anchor=str(self.anchor))):
            with self.assertRaises(ClientError):
                fs._plan_paths(self.config, self.fixture.plan)

    def test_lost_membership_prevents_writes_even_when_bytes_match(self):
        self.with_live_donor()
        self.rows.pop()
        with self.assertRaisesRegex(ClientError, 'Begleitdatei'):
            self.fixture.execute()
        self.assertFalse(self.fixture.save.exists())
        self.assertNotIn('add', self.fixture.qbit.calls)

    def test_detached_anchor_after_link_rolls_back_before_add(self):
        self.with_live_donor()

        def detach(event):
            if event['phase'] == 'import_add':
                self.anchor.unlink()

        with self.assertRaises(ClientError):
            self.fixture.execute(detach)
        self.assertNotIn('add', self.fixture.qbit.calls)
        self.assertTrue(all(not Path(item['target']).exists() for item in self.fixture.plan['files']))
        self.assertTrue(self.movie.exists())
        self.assertTrue(Path(self.nfo['source']).exists())

    def test_real_link_and_recovery_with_revalidated_anchor(self):
        self.with_live_donor()
        self.fixture.qbit.bad_start = True
        with self.assertRaises(fs.ImportError):
            self.fixture.execute()
        self.fixture.assert_links()
        journal, = import_journal.read_pending_imports(self.config)
        self.assertEqual(journal['files'][-1]['torrent_anchor'], str(self.anchor))
        existing = ExistingTorrent(journal)
        with patch.object(import_recovery, 'QbitClient', return_value=existing):
            result = import_recovery.recover_import(self.config, journal['id'], None, self.fixture.cancel)
        self.assertTrue(result['recovered'])
        self.assertTrue(existing.started)
        self.assertEqual(self.fixture.journals(), [])

    def test_changed_anchor_blocks_pending_receipt(self):
        self.with_live_donor()
        self.fixture.qbit.bad_start = True
        with self.assertRaises(fs.ImportError):
            self.fixture.execute()
        journal, = import_journal.read_pending_imports(self.config)
        evidence = fs.verify_import_files(journal['files'])
        self.anchor.unlink()
        self.anchor.write_bytes(self.movie.read_bytes())
        with self.assertRaises(fs.ImportError):
            fs.guard_verified_import_files(evidence)
        with self.assertRaises(import_journal.JournalError):
            import_journal.read_pending_imports(self.config)
