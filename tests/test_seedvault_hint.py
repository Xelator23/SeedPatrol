import unittest

from linkcheck.seedvault_hint import suggestion


class SeedVaultHintTests(unittest.TestCase):
    def test_movie_from_explicit_release_tags_without_inventing_channels_or_formats(self):
        title = dict(library='radarr', title='Beispiel - Film', year=1998)
        video = dict(source='/archive/Beispiel.Film.1998.German.DL.EAC3.1080p.DSNP.WEB.H264-Team.mkv')
        pattern = ('{Movie CleanTitle} ({Release Year}) - {[Custom Formats]}{[Quality Full]}'
                   '{[MediaInfo AudioCodec}{ MediaInfo AudioChannels]}{[MediaInfo VideoCodec]}{-Release Group}')
        self.assertEqual(suggestion(title, video, pattern),
                         'Beispiel - Film (1998) - […][WEB-1080p][EAC3 …][h264]-Team.mkv')

    def test_multi_episode_name_and_technical_tags(self):
        title = dict(library='sonarr', title='Nordlicht', year=2018)
        video = dict(source='Nordlicht.S01E02E03.2160p.WEB-DL.DV.HDR10.DDP.5.1.x265-Team.mkv',
                     season=1, episodes=[2, 3], episode_titles=['Zwei', 'Drei'])
        pattern = ('{Series TitleYear} - S{season:00}E{episode:00} - {Episode Title} '
                   '{[Quality Title]}{[MediaInfo VideoDynamicRangeType]}{[MediaInfo AudioCodec}'
                   '{ MediaInfo AudioChannels]}{[MediaInfo VideoCodec]}{-Release Group}')
        self.assertEqual(suggestion(title, video, pattern),
                         'Nordlicht (2018) - S01E02E03 - Zwei + Drei [WEBDL-2160p][DV HDR10][EAC3 5.1][x265]-Team.mkv')

    def test_anime_no_absolute_number_or_episode_name_guess(self):
        title = dict(library='sonarr', title='Die Serie', series_type='anime')
        video = dict(source='Episode.mkv', season=0, episodes=[7], year=2010)
        pattern = '{Series.CleanTitle}.{Release Year}.{absolute:000}.S{season:00}E{episode:00}.{Episode Title}'
        self.assertEqual(suggestion(title, video, pattern), 'Die.Serie.2010.….S00E07.….mkv')

    def test_conflicting_codecs_and_missing_details(self):
        title = dict(library='radarr', title='Beispiel')
        video = dict(source='C:\\2160p.AAC\\HD.2002.AC3.FLAC.720p.1080p.x264.x265.WEB-DL.mkv')
        pattern = '{Quality Full} {MediaInfo AudioCodec} {MediaInfo VideoCodec} {Release Group}'
        self.assertEqual(suggestion(title, video, pattern), 'WEBDL-… … … ….mkv')

    def test_original_filename_uses_basename_without_duplicate_extension(self):
        title = dict(library='radarr', title='Beispiel')
        video = dict(source='C:\\Archive\\Beispiel.mkv')
        self.assertEqual(suggestion(title, video, '{Original Filename}.mkv'), 'Beispiel.mkv')
        self.assertEqual(suggestion(title, video, None), '….mkv')

    def test_mp4_preview_keeps_source_extension_even_with_a_literal_suffix(self):
        movie = dict(library='radarr', title='Beispiel')
        source = dict(source='C:\\Archive\\Beispiel.2021.1080p.mp4')
        for pattern in ('{Movie Title}', '{Movie Title}.mkv', '{Movie Title}.MP4'):
            self.assertEqual(suggestion(movie, source, pattern), 'Beispiel.mp4')
        show = dict(library='sonarr', title='Serie')
        episode = dict(source='/shows/Serie.S02E03.MP4', season=2, episodes=[3])
        self.assertEqual(suggestion(show, episode, '{Series Title} S{season:00}E{episode:00}'), 'Serie S02E03.MP4')

    def test_codec_is_not_a_release_group(self):
        title = dict(library='radarr', title='Beispiel')
        video = dict(source='Beispiel.1998.1080p.BluRay-x265.mkv')
        self.assertEqual(suggestion(title, video, '{MediaInfo VideoCodec}{-Release Group}'), 'x265-….mkv')
