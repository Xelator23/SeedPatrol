from pathlib import PurePosixPath
import unittest

from linkcheck.seedvault_disc_names import disc_identity


class DiscNames(unittest.TestCase):
    def test_client_release_over_abbreviated_image(self):
        disc = disc_identity(PurePosixPath('grp-dgvn.2023.ISO'),
                             'Das.Geheimnis.von.Nordtal.2023.German.DL.COMPLETE.BLURAY-GRP')
        self.assertEqual((disc['title'], disc['year']), ('Das Geheimnis von Nordtal', 2023))
        self.assertEqual(disc['library'], 'radarr')
        self.assertRegex(disc['cover_key'], r'^disc:radarr:[0-9a-f]{64}$')
        self.assertTrue({'key', 'arr_id', 'id', 'ready'}.isdisjoint(disc))

    def test_one_artwork_key_per_movie_in_all_disc_formats(self):
        iso = disc_identity(PurePosixPath('Cinema.2020.Disc.01.iso'), 'Cinema.2020')
        dvd = disc_identity(PurePosixPath('Cinema.2020.DVD9/VIDEO_TS'), 'Cinema.2020.DVD9')
        bd = disc_identity(PurePosixPath('Cinema.2020/Disc_2/BDMV'), 'Cinema.2020.UHD.BD100')
        self.assertEqual((iso['disc_number'], bd['disc_number']), (1, 2))
        self.assertNotIn('disc_number', dvd)
        self.assertEqual(iso['cover_key'], dvd['cover_key'])
        self.assertEqual(iso['cover_key'], bd['cover_key'])
        remake = disc_identity(PurePosixPath('Cinema.2024.iso'), 'Cinema.2024')
        self.assertNotEqual(remake['cover_key'], iso['cover_key'])

    def test_season_disc_uses_sonarr_and_retains_series_year(self):
        for label in ('My.Show.2022.S03.D1.COMPLETE', 'My.Show.2022.S03E01.BluRay',
                      'My.Show.2022.Staffel.3', 'My.Show.2022.S01-S04'):
            with self.subTest(label=label):
                disc = disc_identity(PurePosixPath('Season 3/Disc_02/BDMV'), label)
                self.assertEqual((disc['title'], disc['year']), ('My Show', 2022))
                self.assertEqual((disc['library'], disc['season'], disc['disc_number']), ('sonarr', 3, 2))
                self.assertTrue(disc['cover_key'].startswith('disc:sonarr:'))

    def test_collections_use_the_release_in_the_subfolder(self):
        disc = disc_identity(PurePosixPath('Boxset/The.German.Doctor.2013/BDMV'), 'Movie.Collection.2020')
        self.assertEqual((disc['title'], disc['year']), ('The German Doctor', 2013))
        other = disc_identity(PurePosixPath('1917.2019.German.1080p.iso'), 'Boxset')
        self.assertEqual((other['title'], other['year']), ('1917', 2019))

    def test_compact_season_and_disc_tokens(self):
        disc = disc_identity(PurePosixPath('My_Show_S03D02_DVD9/VIDEO_TS'), 'Boxset')
        self.assertEqual((disc['title'], disc['library']), ('My Show', 'sonarr'))
        self.assertEqual((disc['season'], disc['disc_number']), (3, 2))
        whole = disc_identity(PurePosixPath('BDMV'), 'My.Show.S01-S03.COMPLETE')
        self.assertEqual((whole['title'], whole['library'], whole['season']), ('My Show', 'sonarr', None))

    def test_folder_and_plain_title_fallback(self):
        disc = disc_identity(PurePosixPath('Mein_Film.COMPLETE.BD50/BDMV'), 'Disc 01')
        self.assertEqual((disc['title'], disc['year']), ('Mein Film', None))
        plain = disc_identity(PurePosixPath('Zwei.Worte.iso'), '')
        self.assertEqual(plain['title'], 'Zwei Worte')

    def test_only_matching_explicit_ids_can_influence_artwork(self):
        movie = disc_identity(PurePosixPath('Film (2021) [tmdbid-12].iso'), 'Film.2021')
        self.assertEqual(movie['external_id'], 12)
        show = disc_identity(PurePosixPath('Show [tvdbid-34]/BDMV'), 'Show')
        self.assertEqual((show['library'], show['external_id']), ('sonarr', 34))
        self.assertFalse(disc_identity(PurePosixPath('Film [tmdbid-12].iso'), 'Film [tmdbid-34]'))
        self.assertFalse(disc_identity(PurePosixPath('Film [tmdbid-0].iso'), 'Film'))
        self.assertFalse(disc_identity(PurePosixPath('Film.2020.iso'), 'Film.1982'))

    def test_do_not_query_structural_names_or_paths(self):
        for relative, label in [
                ('BDMV', 'BDMV'), ('VIDEO_TS', 'DVD9'), ('Disc.2160p.iso', 'Mixed'),
                ('Staffel.03/Disc.02/BDMV', 'Unknown'), ('DVD1.iso', 'COMPLETE.UHD.BLURAY'),
                ('Disc.iso', '/private/Films'), ('Disc.iso', r'C:\private\Films'),
                ('Disc.iso', 'Private\nName'), ('/private/Film.2022.iso', ''), ('../Movie.iso', '')]:
            with self.subTest(relative=relative, label=label):
                self.assertEqual(disc_identity(PurePosixPath(relative), label), {})
