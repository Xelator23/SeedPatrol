import json
import os
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from linkcheck.app import ScanManager
from linkcheck.clients import ClientError
from linkcheck.config import Config
from linkcheck.repair_fs import RepairError, execute_repair, recover_repairs
from linkcheck.repair_manager import RepairManager
from linkcheck.store import Store


class SonarrRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for sub in ('movies', 'torrents', 'series', 'config'):
            (self.root / sub).mkdir()
        self.config = Config('http://radarr.example', 'http://radarr.example', 'movie-key',
                             'http://qbit.example', '', '', str(self.root), str(self.root / 'movies'),
                             str(self.root / 'torrents'), str(self.root / 'config'), sonarr_url='https://sonarr.example',
                             sonarr_api_key='series-secret', series_root=str(self.root / 'series'), repair_enabled=True)
        self.store = Store(self.root / 'state.sqlite3')
        self.addCleanup(self.store.close)
        self.store.register_trackers(['tracker.example'])
        self.movie = self.root / 'movies' / 'Film.mkv'
        self.movie.write_bytes(b'film')
        self.source = self.root / 'torrents' / 'Release.E05E06.mkv'
        self.source.write_bytes(b'episode')
        self.target = self.root / 'series' / 'Nordlicht' / 'S02' / 'Nordlicht - S02E05E06.mkv'
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(self.source.read_bytes())
        self.sidecars = ['serie.nfo', 'Release.E05E06.de.srt', 'Release.E07.mkv']
        for name in self.sidecars:
            (self.source.parent / name).write_bytes(b'torrent')
            (self.target.parent / name).write_bytes(b'unrelated file')
        self.originals = {p: p.stat().st_ino for p in self.target.parent.iterdir()}
        self.episodes = [dict(id=i, number=i, season=2, title=f'Folge {i}') for i in (5, 6)]
        self.live = dict(id=14, series_id=18, tvdb_id=23, season=2, episodes=self.episodes, hasFile=True,
                         title='Nordlicht · S02E05E06', movieFile={'path': str(self.target)})
        self.tracker = 'tracker.example'
        statuses = {self.tracker: dict(status='copy', reason='SHA', torrent_names=['Release'])}
        self.radarr = dict(movies=[dict(id=14, path=str(self.movie), title='Film', statuses=statuses)])
        self.store.set_snapshot(self.radarr)
        saved = dict(self.live, statuses=statuses, path=str(self.target))
        self.store.set_snapshot(dict(library='sonarr', movies=[saved]), 'sonarr')
        self.scans = ScanManager(self.config, self.store, None)
        self.repairs = RepairManager(self.config, self.store, self.scans)
        self.sonarr = self.enterContext(patch('linkcheck.repair_plan.SonarrClient')).return_value
        self.sonarr.series_files.return_value = [self.live]
        self.radarr_client = self.enterContext(patch('linkcheck.repair_plan.RadarrClient'))
        self.qbit = self.enterContext(patch('linkcheck.repair_plan.QbitClient')).return_value
        self.qbit.torrents.return_value = [dict(hash='torrent-hash', name='Release', save_path=str(self.source.parent),
                                               progress=1, state='stalledUP')]
        self.qbit.trackers.return_value = [dict(url='https://tracker.example/secret/announce')]
        self.qbit.files.return_value = [dict(name=p.name, size=p.stat().st_size, progress=1)
                                        for p in self.source.parent.iterdir()]

    def wait(self):
        self.scans.thread.join(10)
        self.assertFalse(self.scans.thread.is_alive())
        self.assertEqual(self.scans.status()['library'], 'sonarr')

    def plan(self):
        self.assertTrue(self.repairs.start_plan(14, self.tracker, 'sonarr'))
        self.wait()
        public = self.repairs.public()
        self.assertIsNone(public['error'])
        self.assertEqual(public['plan']['library'], 'sonarr')
        self.assertEqual(public['plan']['files'], [dict(source=str(self.source), target=str(self.target),
                                                      kind='video', action='replace')])
        self.assertNotIn('secret', json.dumps(public))
        self.sonarr.series_files.assert_called_once_with(18)
        self.radarr_client.assert_not_called()
        return public['plan']['id']

    def test_only_selected_video_is_replaced_and_only_series_snapshot_changes(self):
        identifier = self.plan()
        self.assertEqual(self.target.stat().st_ino, self.originals[self.target])
        self.assertTrue(self.repairs.start_apply(identifier))
        self.wait()
        public = self.repairs.public()
        self.assertIsNone(public['error'])
        self.assertEqual(public['result']['library'], 'sonarr')
        self.assertEqual(self.sonarr.series_files.call_count, 2)
        self.assertTrue(self.source.samefile(self.target))
        for name in self.sidecars:
            target = self.target.parent / name
            self.assertEqual(target.stat().st_ino, self.originals[target])
            self.assertEqual(target.read_bytes(), b'unrelated file')
        self.assertEqual(self.store.snapshot(), self.radarr)
        self.assertEqual(self.movie.read_bytes(), b'film')
        self.assertEqual(self.store.snapshot('sonarr')['movies'][0]['statuses'][self.tracker]['status'], 'linked')
        self.assertFalse(list(self.target.parent.glob('.linkcheck-*')))

    def test_stale_double_episode_mapping_cannot_apply(self):
        identifier = self.plan()
        self.live['episodes'] = self.episodes[:1]
        self.assertTrue(self.repairs.start_apply(identifier))
        self.wait()
        self.assertIn('Episodenzuordnung', self.repairs.public()['error'])
        self.assertEqual(self.target.stat().st_ino, self.originals[self.target])
        self.assertEqual(self.store.snapshot(), self.radarr)

    def test_journal_rejects_another_library_or_sidecar_injection(self):
        with self.assertRaises(ClientError):
            self.repairs.start_plan(14, self.tracker, 'unknown')
        self.plan()
        valid = self.repairs._plan
        for changes in (dict(library='radarr'), dict(library='other'), dict(files=valid['files'] * 2),
                        dict(remove_files=[dict(kind='nfo')]),
                        dict(files=[dict(valid['files'][0], target=str(self.target.parent / 'serie.nfo'))])):
            with self.subTest(changes=list(changes)), self.assertRaises(RepairError):
                execute_repair(self.config, dict(valid, **changes), None, None)
        self.assertEqual(self.target.stat().st_ino, self.originals[self.target])

    def test_interrupted_repair_is_bound_to_the_original_series_root(self):
        self.plan()
        class Crash(BaseException):
            pass
        replace_file = os.replace

        def crash_on_replace(source, target, **kwargs):
            result = replace_file(source, target, **kwargs)
            if str(source).endswith('.new'):
                raise Crash()
            return result

        with patch.object(os, 'replace', crash_on_replace), self.assertRaises(Crash):
            execute_repair(self.config, deepcopy(self.repairs._plan), None, None)
        path, = list((self.root / 'config' / 'repairs').glob('*.json'))
        self.assertEqual(json.loads(path.read_text())['library'], 'sonarr')
        self.assertTrue(self.target.samefile(self.source))
        different = replace(self.config, series_root=str(self.root / 'series' / 'Nordlicht'))
        self.assertTrue(recover_repairs(different)['blocked'])
        self.assertTrue(path.exists())
        self.assertTrue(self.target.samefile(self.source))
        self.assertEqual(recover_repairs(self.config), dict(recovered=1, blocked=False, warnings=[]))
        self.assertEqual(self.target.stat().st_ino, self.originals[self.target])
        self.assertFalse(path.exists())
