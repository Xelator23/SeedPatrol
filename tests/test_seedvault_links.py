import errno
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from linkcheck.clients import ClientError
from linkcheck.repair_fs import _Directory, _signature
from linkcheck.seedvault_links import add_sidecars, apply_links, plan_links, verify_links
from linkcheck.seedvault_naming import _proposals


class SeedVaultLinksTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.movies, self.tv, self.save = [self.root / name for name in ('movies', 'tv', 'torrents')]
        for folder in (self.movies, self.tv, self.save):
            folder.mkdir()
        self.config = SimpleNamespace(
            movie_root=str(self.movies), series_root=str(self.tv), torrent_root=str(self.save),
            data_root=str(self.root), config_dir=str(self.root), repair_enabled=True)
        self.cancel = threading.Event()
        self.files = []
        self.videos = []

    def file(self, name, data=b'file', progress=1.0):
        path = self.save / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.files.append(dict(name=name, progress=progress, size=len(data)))
        return path

    def video(self, name='Release/Film.mkv', target='Movie/New.mkv', episode=None):
        source = self.file(name, b'mkv')
        destination = (self.tv if episode else self.movies) / target
        self.videos.append(dict(source=str(source), target=str(destination), movie_id=42,
                                size=3, status='missing', library='sonarr' if episode else 'radarr',
                                season=1 if episode else None, episodes=[episode] if episode else [],
                                source_signature=_signature(source.stat())))
        return source, destination

    def plan(self):
        return plan_links(self.config, self.videos, self.files, str(self.save), self.cancel)

    def test_single_movie_keeps_original_names_and_subtitle_tree(self):
        source, target = self.video()
        nfo = self.file('Release/scene.nfo')
        forced = self.file('Release/Subs/de/forced.srt')
        idx = self.file('Release/Subs/Film.eng.sdh.idx')
        sub = self.file('Release/Subs/Film.eng.sdh.sub')
        self.file('Release/Sample/Sample.srt')
        self.file('Release/Sample/Sample.mkv')
        self.file('Release/NotInTorrent.nfo')
        self.files.pop()
        plan = json.loads(json.dumps(self.plan()))
        self.files.reverse()
        self.assertEqual(self.plan(), plan)
        self.assertFalse(target.parent.exists())
        self.assertEqual([item['action'] for item in plan], ['link'] * 5)
        apply_links(self.config, plan, self.cancel)
        self.assertTrue(source.samefile(target))
        for original in (nfo, forced, idx, sub):
            self.assertTrue(original.samefile(target.parent / original.relative_to(source.parent)))
        self.assertEqual({p.name for p in target.parent.iterdir()}, {'New.mkv', 'scene.nfo', 'Subs'})
        verify_links(self.config, plan)
        self.videos[0].update(status='linked', source_signature=_signature(source.stat()),
                              target_signature=_signature(target.stat()))
        self.assertEqual([item['action'] for item in self.plan()], ['linked'] * 5)
        target.unlink()
        target.write_bytes(source.read_bytes())
        with self.assertRaises(ClientError):
            verify_links(self.config, plan)

    def test_mp4_movie_links_original_nfo_and_subtitle_tree(self):
        source, target = self.video('Release/Original.mp4', 'Movie/Film.mp4')
        nfo = self.file('Release/scene.nfo')
        subtitle = self.file('Release/Subs/scene.de.srt')
        plan = self.plan()
        apply_links(self.config, plan, self.cancel)
        verify_links(self.config, plan)
        self.assertTrue(source.samefile(target))
        self.assertTrue(nfo.samefile(target.parent / 'scene.nfo'))
        self.assertTrue(subtitle.samefile(target.parent / 'Subs/scene.de.srt'))

    def test_mixed_season_preserves_formats_and_episode_sidecars(self):
        first, one = self.video('Show/Show.S01E01.MP4', 'Show/Season 01/E01.MP4', 1)
        second, two = self.video('Show/Show.S01E02.mkv', 'Show/Season 01/E02.mkv', 2)
        subtitle = self.file('Show/Show.S01E01.de.srt')
        apply_links(self.config, self.plan(), self.cancel)
        self.assertTrue(first.samefile(one))
        self.assertTrue(second.samefile(two))
        self.assertTrue(subtitle.samefile(one.with_suffix('.de.srt')))
        self.assertFalse(two.with_suffix('.de.srt').exists())

    def test_mismatched_and_unsupported_container_extensions_are_rejected(self):
        source, target = self.video('Release/Original.mp4', 'Movie/Film.mkv')
        with self.assertRaisesRegex(ClientError, 'Dateiart'):
            self.plan()
        self.assertFalse(target.exists())
        self.videos.clear()
        self.video('Release/Other.avi', 'Movie/Other.avi')
        with self.assertRaisesRegex(ClientError, 'Dateiart'):
            self.plan()

    def test_mp4_rename_cannot_change_container_type(self):
        source, target = self.video('Release/Film.MP4', 'Movie/Film.MP4')
        proof = dict(title=dict(library='radarr', arr_id=1, folder=str(target.parent)),
                     videos=self.videos, files=self.plan())
        row = dict(movieId=1, movieFileId=2, existingPath='Film.MP4', newPath='New.mp4')
        client = Mock()
        record = dict(movieId=1, id=2, path=str(target), relativePath=target.name, size=source.stat().st_size)
        client._list.side_effect = lambda path, **kwargs: [record] if path.endswith('/moviefile') else [row]
        self.assertEqual(_proposals(client, proof, {str(source): 2}), {str(source): 'New.MP4'})
        row['newPath'] = 'New.mkv'
        with self.assertRaisesRegex(ClientError, 'Dateiendung'):
            _proposals(client, proof, {str(source): 2})

    def test_season_nfo_once_only_selected_episodes(self):
        _, target = self.video('Show.S01/Show.S01E01/Show.S01E01.mkv', 'Show/Season 01/E01.mkv', 1)
        self.video('Show.S01/Show.S01E02/Show.S01E02.mkv', 'Show/Season 01/E02.mkv', 2)
        self.file('Show.S01/Show.S01E03/Show.S01E03.mkv')
        self.file('Show.S01/Show.S01E03/Show.S01E03.nfo')
        self.file('Show.S01/Show.S01E01/show.s01e01.nfo')
        self.file('Show.S01/Show.S01E02/Subs/en.srt')
        self.file('Show.S01/Show.S01.nfo')
        self.file('Show.S01/Subs/de.srt')
        plan = self.plan()
        skipped = [item for item in plan if item['action'] == 'skip']
        self.assertEqual(len(skipped), 1)
        self.assertTrue(skipped[0]['source'].endswith('de.srt'))
        self.assertTrue(skipped[0]['reason'])
        apply_links(self.config, plan, self.cancel)
        self.assertEqual({p.name for p in target.parent.iterdir()}, {
            'E01.mkv', 'E02.mkv', 'show.s01e01.nfo', 'Show.S01.nfo', 'E02.en.srt'})

    def test_release_name_and_episode_number_outrank_nearest_folder(self):
        source, target = self.video('Pack/Show.S01E01.DE.mkv', 'Show/Season 01/E01.mkv', 1)
        self.file('Pack/Else/Show.S01E02.DE.mkv')
        self.file('Pack/Show.S01E02.DE.nfo')
        self.file('Pack/Show.S01E02.DE.forced.srt')
        self.file('Pack/Subs/S01E01.de.sdh.srt')
        self.file('Pack/Subs/en/Show.S01E01.DE.forced.srt')
        plan = self.plan()
        self.assertEqual({Path(item['target']).name for item in plan}, {
            'E01.mkv', 'E01.de.sdh.srt', 'E01.en.forced.srt'})
        self.assertFalse(target.exists())
        self.assertTrue(source.exists())

    def test_season_nfo_shared_by_copied_and_missing_episodes(self):
        source, target = self.video('Show.S01/Show.S01E01.mkv', 'Show/Season 01/E01.mkv', 1)
        target.parent.mkdir(parents=True)
        target.write_bytes(source.read_bytes())
        self.videos[0].update(key='sonarr:5', status='copy', movie_id=42,
                              target_signature=_signature(target.stat()),
                              sha256=hashlib.sha256(source.read_bytes()).hexdigest())
        self.video('Show.S01/Show.S01E02.mkv', 'Show/Season 01/E02.mkv', 2)
        self.videos[1].update(key='sonarr:5', movie_id=None)
        nfo = self.file('Show.S01/Show.S01.nfo')
        plan = self.plan()
        self.assertEqual([item['action'] for item in plan], ['replace', 'link', 'link'])
        self.assertEqual(plan[0]['movie_id'], 42)
        apply_links(self.config, plan, self.cancel)
        self.assertTrue(nfo.samefile(target.parent / nfo.name))
        self.assertTrue(source.samefile(target))

    def test_release_named_movie_nfo_belongs_to_unselected_film(self):
        self.video('Pack/Movie.mkv')
        self.file('Pack/Folder/Other.mkv')
        self.file('Pack/Other.nfo')
        self.assertEqual([item['kind'] for item in self.plan()], ['video'])

    def test_collection_only_the_selected_season_and_matching_title(self):
        self.video('Show.S01-S03/Show.S01E01.mkv', 'Show/Season 01/E01.mkv', 1)
        self.file('Show.S01-S03/Show.S03E01.mkv')
        self.file('Show.S01-S03/Show.S01.nfo')
        self.file('Show.S01-S03/Show.S03.nfo')
        self.file('Show.S01-S03/Other.Show.S01E01.nfo')
        plan = self.plan()
        self.assertEqual({Path(item['source']).name: item['action'] for item in plan}, {
            'Show.S01E01.mkv': 'link', 'Show.S01.nfo': 'link', 'Other.Show.S01E01.nfo': 'skip'})

    def test_existing_nfo_and_partial_sub_pair_left_alone(self):
        source, target = self.video()
        self.file('Release/Film.nfo')
        self.file('Release/Film.en.idx')
        self.file('Release/Film.en.sub', progress=0)
        target.parent.mkdir()
        existing = target.parent / 'Film.nfo'
        existing.write_bytes(b'local')
        plan = self.plan()
        self.assertEqual([item['action'] for item in plan], ['link', 'skip', 'skip', 'skip'])
        apply_links(self.config, plan, self.cancel)
        self.assertEqual(existing.read_bytes(), b'local')
        self.assertTrue(source.samefile(target))
        self.assertFalse((target.parent / 'Film.en.idx').exists())
        self.assertFalse((target.parent / 'Film.en.sub').exists())

    def test_distinct_subtitle_folders_do_not_collide(self):
        _, target = self.video()
        subs = [self.file('Release/' + name) for name in
                ('version.srt', 'sUbS/version.srt', 'sUbS/de/version.srt', 'Subtitles/en/version.srt')]
        plan = self.plan()
        self.assertEqual([item['action'] for item in plan], ['link'] * 5)
        apply_links(self.config, plan, self.cancel)
        for original in subs:
            self.assertTrue(original.samefile(target.parent / original.relative_to(self.save / 'Release')))

    def test_deferred_subtitle_retry_keeps_existing_files_and_links(self):
        _, target = self.video()
        original = self.file('Release/Subs/de/Scene.srt')
        video, subtitle = self.plan()
        apply_links(self.config, [video], self.cancel)
        destination = target.parent / 'Subs/de/Scene.srt'
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b'other')
        with self.assertRaises(ClientError):
            add_sidecars(self.config, [subtitle])
        self.assertEqual(destination.read_bytes(), b'other')
        destination.unlink()
        add_sidecars(self.config, [subtitle])
        add_sidecars(self.config, [subtitle])
        self.assertTrue(original.samefile(destination))
        verify_links(self.config, [video, subtitle])

    def test_single_episode_still_uses_episode_naming(self):
        _, target = self.video('Pack/Show.S01E01.mkv', 'Show/Season 01/E01.mkv', 1)
        self.file('Pack/Subs/Show.S01E01.de.srt')
        self.file('Pack/Show.S01E02.nfo')
        plan = {Path(i['source']).name: i for i in self.plan()}
        self.assertEqual(plan['Show.S01E02.nfo']['action'], 'skip')
        self.assertEqual(plan['Show.S01E01.de.srt']['target'], str(target.with_suffix('.de.srt')))

    def test_conflicting_subtitles_not_overwritten(self):
        _, target = self.video()
        self.file('Release/Subs/version.idx')
        self.file('Release/Subs/version.sub')
        existing = target.parent / 'Subs/version.idx'
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b'local')
        plan = self.plan()
        self.assertEqual([item['action'] for item in plan], ['link', 'skip', 'skip'])
        apply_links(self.config, plan, self.cancel)
        self.assertEqual(existing.read_bytes(), b'local')
        self.assertFalse(existing.with_suffix('.sub').exists())

    def test_one_selected_movie_in_a_pack_keeps_strict_matching(self):
        self.video('Release/Film.2010.mkv')
        self.file('Release/Other.2020.mp4', progress=0)
        self.file('Release/unrelated.2010.nfo')
        self.file('Release/Subs/unrelated.2010.srt')
        self.assertEqual([item['action'] for item in self.plan()], ['link', 'skip', 'skip'])

    def test_disc_in_torrent_prevents_single_movie_fallback(self):
        self.video('Release/Film.2010.mkv')
        self.file('Release/Other.iso')
        self.file('Release/BDMV/Film.nfo')
        self.file('Release/Other.2020.nfo')
        self.file('Release/Subs/Other.2020.de.srt')
        plan = self.plan()
        self.assertEqual([item['action'] for item in plan], ['link', 'skip', 'skip'])

    def test_copy_requires_confirmed_signature_and_live_sha(self):
        source, target = self.video()
        target.parent.mkdir()
        target.write_bytes(b'bad')
        self.videos[0].update(status='copy', target_signature=_signature(target.stat()))
        with self.assertRaises(ClientError):
            self.plan()
        self.videos[0].update(sha256=hashlib.sha256(source.read_bytes()).hexdigest())
        with self.assertRaises(ClientError):
            apply_links(self.config, self.plan(), self.cancel)
        self.assertEqual(target.read_bytes(), b'bad')
        target.write_bytes(source.read_bytes())
        self.videos[0].update(target_signature=_signature(target.stat()))
        plan = self.plan()
        self.assertEqual(plan[0]['action'], 'replace')
        apply_links(self.config, plan, self.cancel)
        self.assertTrue(source.samefile(target))
        self.assertEqual(list((self.root / 'repairs').glob('*.json')), [])

    def test_no_overwrite_of_unlisted_or_multiply_linked_target(self):
        source, target = self.video()
        target.parent.mkdir()
        target.write_bytes(source.read_bytes())
        self.videos[0].update(status='unlisted')
        with self.assertRaises(ClientError):
            self.plan()
        os.link(target, target.with_suffix('.second'))
        self.videos[0].update(status='copy', target_signature=_signature(target.stat()),
                              sha256=hashlib.sha256(source.read_bytes()).hexdigest())
        with self.assertRaises(ClientError):
            self.plan()

    def test_stale_source_or_target_cancelled_or_disabled(self):
        original, target = self.video()
        plan = self.plan()
        self.config.repair_enabled = False
        with self.assertRaises(ClientError):
            apply_links(self.config, plan, self.cancel)
        self.config.repair_enabled = True
        self.cancel.set()
        with self.assertRaises(ClientError):
            apply_links(self.config, plan, self.cancel)
        self.cancel.clear()
        self.assertFalse(target.parent.exists())
        target.parent.mkdir()
        target.write_bytes(b'new')
        with self.assertRaises(ClientError):
            apply_links(self.config, plan, self.cancel)
        self.assertEqual(target.read_bytes(), b'new')
        target.unlink()
        original.write_bytes(b'changed')
        with self.assertRaises(ClientError):
            apply_links(self.config, plan, self.cancel)
        self.assertFalse(target.exists())

    def test_stale_subtitle_is_detected_before_first_write(self):
        _, target = self.video()
        subtitle = self.file('Release/Film.de.srt')
        plan = self.plan()
        subtitle.write_bytes(b'changed')
        with self.assertRaises(ClientError):
            apply_links(self.config, plan, self.cancel)
        self.assertFalse(target.parent.exists())

    def test_reject_traversal_incomplete_and_outside_target(self):
        self.video()
        self.files[0]['progress'] = .99
        with self.assertRaises(ClientError):
            self.plan()
        self.files[0]['progress'] = 1
        self.files.append(dict(name='Release/../unsafe.nfo', size=1, progress=1))
        with self.assertRaises(ClientError):
            self.plan()
        self.files.pop()
        self.videos[0]['target'] = str(self.root / 'outside.mkv')
        with self.assertRaises(ClientError):
            self.plan()

    def test_symlink_to_other_target_directory_refused(self):
        _, target = self.video()
        plan = self.plan()
        try:
            target.parent.symlink_to(self.tv, target_is_directory=True)
        except OSError:
            self.skipTest('Creating symlinks requires elevated Windows permissions')
        with self.assertRaises(ClientError):
            apply_links(self.config, plan, self.cancel)
        self.assertEqual(list(self.tv.iterdir()), [])

    def test_failed_second_link_rolls_back_first_and_new_directories(self):
        source, target = self.video(target='Nested/Movie/Film.mkv')
        self.file('Release/Film.nfo')
        plan = self.plan()
        link = _Directory.link

        def fail_second(directory, src, name, destination):
            if name.endswith('.nfo'):
                raise OSError(errno.EXDEV, 'EXDEV')
            link(directory, src, name, destination)

        with patch.object(_Directory, 'link', fail_second), self.assertRaisesRegex(ClientError, 'Dateisystem'):
            apply_links(self.config, plan, self.cancel)
        self.assertEqual(list(self.movies.iterdir()), [])
        self.assertEqual(source.read_bytes(), b'mkv')
        self.assertFalse(target.exists())

    def test_new_target_appearing_at_last_moment_is_never_replaced(self):
        source, target = self.video()
        target.parent.mkdir()
        plan = self.plan()
        link = _Directory.link

        def race(directory, src, name, destination):
            target.write_bytes(b'foreign')
            link(directory, src, name, destination)

        with patch.object(_Directory, 'link', race), self.assertRaises(ClientError):
            apply_links(self.config, plan, self.cancel)
        self.assertEqual(source.read_bytes(), b'mkv')
        self.assertEqual(target.read_bytes(), b'foreign')
