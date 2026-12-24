"""The release replacement adapter never delegates ownership to a download client."""

from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch

from linkcheck.clients import ClientError
from linkcheck import release_arr as arr


def response(**values):
    return Mock(json=Mock(return_value=values))


class ReleaseArrTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=['_list', '_request'])
        self.folder = Path.cwd() / 'sample-torrent'
        self.file = self.folder / 'Example.S01E02.1080p.EAC3.5.1.x265-NEW.mkv'
        self.quality = dict(quality=dict(id=7, name='Bluray-1080p', resolution=1080),
                            revision=dict(version=1, real=0))
        self.row = dict(path=str(self.file), series={'id': 42}, seasonNumber=1, size=530,
                        episodes=[dict(id=11, seriesId=42, seasonNumber=1)], customFormatScore=-10,
                        quality=self.quality, releaseGroup='NEW', languages=[dict(id=4, name='German')],
                        indexerFlags=0, releaseType='singleEpisode', folderName=self.folder.name,
                        rejections=[], downloadId='never-attach', episodeFileId=555)
        self.client._list.return_value = [self.row]

    def inspect(self):
        return arr.inspect_import(self.client, 'sonarr', self.folder, 42)

    def test_sonarr_uses_real_owner_ids_and_only_selected_file_in_copy_mode(self):
        self.row['episodes'].append(dict(id=9, seriesId=42))
        item, = self.inspect()
        self.client._request.assert_not_called()
        self.client._list.assert_called_once_with('api/v3/manualimport',
            params={'folder': str(self.folder), 'filterExistingFiles': 'false'})
        self.assertEqual(item['episode_ids'], [9, 11])
        self.assertEqual(item['score'], -10)
        self.assertEqual(item['quality'], 'Bluray-1080p')
        self.assertEqual(item['group'], 'NEW')
        self.assertEqual(item['size'], 530)
        self.assertEqual(item['video'], 'HEVC (Dateiname)')
        self.assertEqual(item['audio'], 'EAC3 5.1 (Dateiname)')
        payload = dict(path=str(self.file), seriesId=42, episodeIds=[9, 11], quality=self.quality,
                       languages=self.row['languages'], releaseGroup='NEW', indexerFlags=0,
                       folderName=self.folder.name, releaseType='singleEpisode')
        self.assertEqual(item['payload'], payload)
        self.client._request.return_value = response(id=90, name='ManualImport')
        self.assertEqual(arr.submit(self.client, 'sonarr', item['payload']), 90)
        self.client._request.assert_called_once_with('POST', 'api/v3/command',
            json={'name': 'ManualImport', 'importMode': 'copy', 'files': [payload]})

    def test_radarr_single_file_read_and_import(self):
        row = dict(self.row, movie={'id': 13}, movieFileId=117, customFormatScore=0)
        self.client._list.return_value = [row]
        item, = arr.inspect_import(self.client, 'radarr', self.file, 13)
        self.assertEqual(self.client._list.call_args.kwargs['params']['folder'], str(self.file))
        self.assertEqual(item['owner_id'], 13)
        self.assertEqual(item['score'], 0)
        self.assertEqual(item['episode_ids'], [])
        self.client._request.return_value = response(id=9)
        self.assertEqual(arr.submit(self.client, 'radarr', item['payload']), 9)
        command = self.client._request.call_args.kwargs['json']
        self.assertEqual(command['importMode'], 'copy')
        file, = command['files']
        self.assertEqual(file['movieId'], 13)
        self.assertTrue(set(file).isdisjoint({'downloadId', 'movieFileId', 'seriesId', 'episodeIds', 'releaseType'}))
        self.assertEqual(arr.inspect_import(self.client, 'radarr', self.file, 14), [])

    def test_ambiguous_malformed_or_unmatched_arr_rows_never_authorize_import(self):
        for changes in (dict(series=None), dict(series={'id': 1}), dict(episodes=[]),
                        dict(episodes=[dict(id=True)]), dict(episodes=[dict(id=11), dict(id=11)]),
                        dict(episodes=[dict(id=11, seriesId=5)]), dict(episodes=[dict(id=11, seasonNumber=2)]),
                        dict(path=str(self.folder.parent / 'other.mkv')),
                        dict(path=str(self.folder / '..' / 'escape.mkv')), dict(path='relative.mkv'),
                        dict(languages=[{}]), dict(quality={'quality': {'id': 0}})):
            with self.subTest(changes=changes):
                self.client._list.return_value = [dict(self.row, **changes)]
                self.assertEqual(self.inspect(), [])
        self.client._list.return_value = [self.row, dict(self.row, series={'id': 99})]
        self.assertEqual(self.inspect(), [])
        self.client._request.assert_not_called()

    def test_only_known_existing_release_rejections_may_be_overridden(self):
        reasons = ['Not an upgrade for existing episode file(s). Existing quality: Bluray. New Quality WEB.',
                   'Not a quality revision upgrade for existing episode file(s)',
                   'Not a Custom Format upgrade for existing movie file(s). New: [a] (0) do not improve on Existing: [b] (1)',
                   'Movie file already imported at 11:30']
        self.row['rejections'] = [dict(reason=reason) for reason in reasons]
        self.assertEqual(len(self.inspect()), 1)
        for objection in [dict(reason='Sample'), dict(reason='Unknown series'), {}, 'unknown',
                          dict(reason='Existing file has more episodes'), dict(reason='Unable to parse')]:
            self.row['rejections'] = [dict(reason=reasons[0]), objection]
            self.assertEqual(self.inspect(), [])

    def test_describe_uses_measured_values_first_and_preserves_unknown_score(self):
        media = dict(resolution='1920x1080', scanType='Progressive', videoCodec='AVC', audioCodec='DTS-HD MA',
                     audioChannels=2)
        current = arr.describe(dict(self.row, customFormatScore=False, mediaInfo=media))
        self.assertEqual((current['resolution'], current['video'], current['audio']), ('1080p', 'AVC', 'DTS-HD MA 2'))
        self.assertIsNone(current['score'])
        self.assertNotIn('never-attach', str(current))

    def test_requires_hardlinks_and_uses_the_library_naming_setting(self):
        for library, flag in [('sonarr', 'renameEpisodes'), ('radarr', 'renameMovies')]:
            with self.subTest(library=library):
                self.client._request.side_effect = [response(copyUsingHardlinks=True), response(**{flag: False})]
                self.assertEqual(arr.validate_settings(self.client, library), {flag: False})
                self.assertEqual(self.client._request.call_args_list[-2:], [
                    call('GET', 'api/v3/config/mediamanagement'), call('GET', 'api/v3/config/naming')])
                for bad in ([response(copyUsingHardlinks='true')], [response(copyUsingHardlinks=False)],
                            [response(copyUsingHardlinks=True), response()]):
                    self.client._request.side_effect = bad
                    with self.assertRaises(ClientError):
                        arr.validate_settings(self.client, library)

    def test_no_retry_after_unknown_submission_or_injection_of_an_import_mode(self):
        item, = self.inspect()
        for changes in (dict(downloadId='x'), dict(importMode='move'), dict(episodeIds=[True])):
            with self.assertRaises(ClientError):
                arr.submit(self.client, 'sonarr', dict(item['payload'], **changes))
        self.client._request.assert_not_called()
        self.client._request.return_value = Mock(json=Mock(side_effect=ValueError('private diagnostic')))
        with self.assertRaises(ClientError) as error:
            arr.submit(self.client, 'sonarr', item['payload'])
        self.assertNotIn('private diagnostic', str(error.exception))
        self.assertEqual(self.client._request.call_count, 1)

    @patch('linkcheck.release_arr.time.sleep')
    def test_only_successful_completion_for_exact_command_is_accepted(self, sleep):
        self.client._request.side_effect = [response(id=18, status='started'),
                                            response(id=18, status='completed', result='successful')]
        arr.wait_for_command(self.client, 18)
        self.client._request.assert_called_with('GET', 'api/v3/command/18')
        sleep.assert_called_once()
        for changes in [dict(id=19), dict(name='RescanSeries'), dict(status='failed'), dict(result='unsuccessful'),
                        dict(status='aborted'), dict(result='indeterminate')]:
            state = dict(id=18, status='completed', message='private diagnostic')
            self.client._request.side_effect = [response(**{**state, **changes})]
            with self.assertRaises(ClientError) as error:
                arr.wait_for_command(self.client, 18)
            self.assertNotIn('private diagnostic', str(error.exception))
        self.client._request.side_effect = [response(id=18, status='queued')]
        with patch('linkcheck.release_arr.time.monotonic', side_effect=[0, 130]), self.assertRaises(ClientError):
            arr.wait_for_command(self.client, 18)
