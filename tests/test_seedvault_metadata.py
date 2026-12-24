"""Metadata lookups use Arr's catalog only and do not authorize a transfer."""

import unittest
from unittest.mock import Mock

from linkcheck.clients import ClientError
from linkcheck.seedvault_arr import _lookup
from linkcheck.seedvault_metadata import lookup


class SeedVaultMetadataTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock(spec=['_list'])
        self.movie = dict(library='radarr', title='Black November', year=2012)
        self.series = dict(library='sonarr', title='Lena Lorenz', year=None)

    def test_movie_matches_exact_name_or_alias_and_year_deduplicating_external_ids(self):
        remote = 'https://image.tmdb.org/t/p/w500/poster.jpg'
        row = dict(tmdbId=12, title='Katalogtitel', year=2012, overview='private', path='/library',
                   alternateTitles=[dict(title='Black.November')], remotePoster=remote)
        self.client._list.return_value = [
            dict(row, tmdbId=13, year=2020), dict(row, tmdbId=14, alternateTitles=[]),
            dict(row, originalTitle='BLACK NOVEMBER', alternateTitles=None), row,
        ]
        result = lookup(self.client, self.movie)
        self.client._list.assert_called_once_with('api/v3/movie/lookup', params={'term': 'Black November'})
        self.assertEqual(result, dict(status='matched', candidates=[
            dict(external_id=12, title='Katalogtitel', year=2012, url=remote)]))

    def test_series_uses_show_title_and_treats_remakes_as_ambiguous(self):
        self.client._list.return_value = [
            dict(tvdbId=34, title='Lena Lorenz', year=2015),
            dict(tvdbId=35, title='Lena Lorenz', year=2024),
            dict(tvdbId=36, title='Lena Lorenz Spezial', year=2015),
        ]
        result = lookup(self.client, dict(self.series, season=12, episodes=[1]))
        self.client._list.assert_called_once_with('api/v3/series/lookup', params={'term': 'Lena Lorenz'})
        self.assertEqual(result['status'], 'ambiguous')
        self.assertEqual([r['external_id'] for r in result['candidates']], [34, 35])
        self.assertEqual(lookup(self.client, dict(self.series, year=2015))['status'], 'matched')
        with self.assertRaisesRegex(ClientError, 'nicht eindeutig'):
            _lookup(self.client, self.series)

    def test_id_lookup_can_return_translated_title_but_rejects_wrong_id_and_year(self):
        for item, field, route in [(self.movie, 'tmdbId', 'movie'), (self.series, 'tvdbId', 'series')]:
            with self.subTest(field=field):
                self.client.reset_mock()
                self.client._list.return_value = [
                    {field: 10, 'title': 'Lokalisierter Titel', 'year': 2012},
                    {field: 11, 'title': item['title'], 'year': 2012},
                ]
                result = lookup(self.client, dict(item, external_id=10))
                self.client._list.assert_called_once_with('api/v3/' + route + '/lookup',
                                                          params={'term': field[:-2] + ':10'})
                self.assertEqual(result['status'], 'matched')
                self.assertEqual(result['candidates'][0]['external_id'], 10)
                self.assertEqual(lookup(self.client, dict(item, external_id=10, year=2013))['status'], 'missing')
                self.assertEqual(lookup(self.client, dict(item, external_id=14))['status'], 'missing')

    def test_unknown_image_or_year_keeps_title_but_cannot_bypass_existing_entry_check(self):
        row = dict(id=45, tvdbId=123, title='Serie', year=0, originalTitle='Lena Lorenz')
        self.client._list.return_value = [row]
        self.assertEqual(lookup(self.client, self.series), dict(status='matched', candidates=[
            dict(title='Serie', year=None, external_id=123, url='')]))
        with self.assertRaisesRegex(ClientError, 'bereits gelistet'):
            _lookup(self.client, self.series)

    def test_malformed_entries_and_unrelated_titles_do_not_produce_posters(self):
        for item in [dict(self.series, external_id=True), dict(self.movie, title='...')]:
            self.assertEqual(lookup(self.client, item), dict(status='missing', candidates=[]))
        self.client._list.assert_not_called()
        self.client._list.return_value = [
            {}, dict(tvdbId=True, title='Lena Lorenz'), dict(tvdbId=1, title='Lena', alternateTitles=123),
            dict(tvdbId=2, title='Lena\x00Lorenz'), dict(tvdbId=3, title=' ', originalTitle='Lena Lorenz')]
        self.assertEqual(lookup(self.client, self.series), dict(status='missing', candidates=[]))

    def test_spelled_umlauts_match_complete_titles_at_the_same_year(self):
        for release, title in [('alle moerder sind schon da', 'Alle Mörder sind schon da'),
                               ('Brieftraeger Mueller', 'Briefträger Müller'),
                               ('Cocktail fuer eine Leiche', 'Cocktail für eine Leiche'),
                               ('Die neue Hoelle', 'Die neue Hölle')]:
            with self.subTest(release):
                item = dict(self.movie, title=release)
                row = dict(title=title, tmdbId=12, year=2012, remotePoster='https://image.tmdb.org/t/p/w500/demo.jpg')
                self.client._list.side_effect = lambda route, params: (
                    [row] if params['term'].casefold() == title.casefold() else [])
                result = lookup(self.client, item)
                self.assertEqual(result['status'], 'matched')
                self.assertEqual(_lookup(self.client, item), row)
                self.assertEqual(self.client._list.call_count, 4)
                self.client.reset_mock()

    def test_spelling_variants_find_artwork_without_authorizing_an_import(self):
        for release, title in [('Alice in den Stadten', 'Alice in den Städten'),
                               ('Abbott und Costello', 'Abbott & Costello')]:
            with self.subTest(release):
                item = dict(self.movie, title=release)
                self.client._list.return_value = [dict(title=title, tmdbId=12, year=2012,
                                                       remotePoster='https://image.tmdb.org/t/p/w500/demo.jpg')]
                result = lookup(self.client, item)
                self.assertEqual(result['status'], 'artwork')
                self.assertTrue(result['candidates'][0]['url'])
                with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
                    _lookup(self.client, item)

    def test_translated_title_requires_full_match_and_known_year(self):
        row = dict(tvdbId=9, title='Awkward.', year=2021,
                   translations=[None, {}, dict(title='Awkward – Mein sogenanntes Leben')])
        self.client._list.return_value = [row]
        item = dict(self.series, title='Awkward Mein sogenanntes Leben')
        self.assertEqual(lookup(self.client, dict(item, year=2021))['status'], 'matched')
        self.assertEqual(_lookup(self.client, dict(item, year=2021)), row)
        for year in (None, 2020):
            with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
                _lookup(self.client, dict(item, year=year))

    def test_sonarr_uses_subtitles_and_year_suffixes_for_artwork(self):
        for release, title in [('acapulco', 'Acapulco (2021)'),
                               ('American Greed - Die Gier nach Geld', 'American Greed')]:
            with self.subTest(release):
                self.client._list.return_value = [dict(tvdbId=9, title=title, year=2021)]
                result = lookup(self.client, dict(self.series, title=release, year=2021))
                self.assertEqual(result['status'], 'artwork')
        self.client._list.return_value = [dict(tvdbId=9, title='Acapulco (2019)', year=2021)]
        self.assertEqual(lookup(self.client, dict(self.series, title='Acapulco', year=2021))['status'], 'missing')
        self.client._list.return_value = [dict(tvdbId=9, title='Lena Lorenz: Die Vorgeschichte')]
        self.assertEqual(lookup(self.client, self.series)['status'], 'missing')

    def test_german_retry_is_bounded_and_compares_to_the_original_series(self):
        self.client._list.side_effect = [[], [dict(tvdbId=99, title='Series',
            remotePoster='https://artworks.thetvdb.com/banners/posters/show.jpg',
            translations=[dict(title='Anwälte der Toten – Rechtsmediziner decken auf')])]]
        result = lookup(self.client, dict(self.series, title='Anwaelte der Toten Rechtsmediziner decken auf'))
        self.assertEqual(result['status'], 'artwork')
        self.assertEqual(self.client._list.call_count, 2)
        self.client._list.assert_called_with('api/v3/series/lookup',
            params={'term': 'Anwälte der Toten Rechtsmediziner decken auf', 'language': 4})

    def test_cover_german_result_without_poster_can_use_same_id_and_season_only(self):
        item = dict(self.series, title='Anwaelte der Toten Rechtsmediziner decken auf', season=8)
        row = dict(tvdbId=99, title='Anwälte der Toten – Rechtsmediziner decken auf', year=2008)
        url = 'https://artworks.thetvdb.com/banners/seasons/show.jpg'
        details = dict(row, seasons=[dict(seasonNumber=8, images=[dict(coverType='poster', remoteUrl=url)])])
        for result, expected in [(details, url), (dict(details, tvdbId=100), ''),
                                 (dict(details, year=2020), ''),
                                 (dict(details, seasons=[dict(seasonNumber=1)], remotePoster=url), '')]:
            with self.subTest(result=result):
                self.client.reset_mock()
                self.client._list.side_effect = [[], [row], [result]]
                response = lookup(self.client, item)
                self.assertEqual(response['status'], 'artwork')
                self.assertEqual(response['candidates'][0]['url'], expected)
                self.assertEqual(self.client._list.call_count, 3)
                self.client._list.assert_called_with('api/v3/series/lookup', params={'term': 'tvdb:99'})

    def test_cover_season_poster_is_only_used_for_a_single_matching_season(self):
        url = 'https://artworks.thetvdb.com/banners/seasons/season2.jpg'
        row = dict(tvdbId=3, title='Das Haus Anubis', seasons=[
            dict(seasonNumber=1), dict(seasonNumber=2, remotePoster=url)])
        self.client._list.return_value = [row]
        for seasons, expected in [([1], ''), ([2], url), ([1, 2], '')]:
            item = dict(self.series, title=row['title'], cover_seasons=seasons)
            self.assertEqual(lookup(self.client, item)['candidates'][0]['url'], expected)

    def test_cover_nearby_year_requires_same_series_and_confirmed_season(self):
        item = dict(self.series, title='Abandoned Engineering', year=2016, season=6)
        row = dict(tvdbId=9, title=item['title'], year=2017, seasons=[dict(seasonNumber=6)],
                   remotePoster='https://artworks.thetvdb.com/banners/posters/demo.jpg')
        for year in (2015, 2017):
            with self.subTest(year=year):
                self.client._list.return_value = [dict(row, year=year)]
                result = lookup(self.client, item)
                self.assertEqual(result['status'], 'artwork')
                self.assertEqual(result['candidates'][0]['url'], row['remotePoster'])
                with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
                    _lookup(self.client, item)
        for request, candidate in [
                (item, dict(row, year=2018)), (item, dict(row, seasons=None)),
                (item, dict(row, seasons=[dict(seasonNumber=5)])),
                (item, dict(row, title='Abandoned Engineering Special')),
                (dict(item, external_id=10), dict(row, year=2016)),
                (dict(item, library='radarr'), dict(row, tmdbId=9))]:
            with self.subTest(request=request, candidate=candidate):
                self.client._list.return_value = [candidate]
                self.assertEqual(lookup(self.client, request), dict(status='missing', candidates=[]))

    def test_cover_rejects_exact_title_without_requested_season(self):
        item = dict(self.series, title='Avengers Assemble', season=5)
        other = dict(tvdbId=1, title='Avengers Assemble!', seasons=[dict(seasonNumber=n) for n in (1, 2, 3)],
                     remotePoster='https://artworks.thetvdb.com/banners/posters/other.jpg')
        series = dict(tvdbId=2, title="Marvel's Avengers Assemble", seasons=[dict(seasonNumber=5)],
                      remotePoster='https://artworks.thetvdb.com/banners/posters/series.jpg')
        self.client._list.return_value = [other]
        self.assertEqual(lookup(self.client, item), dict(status='missing', candidates=[]))
        self.client._list.return_value = [other, series]
        result = lookup(self.client, item)
        self.assertEqual(result['status'], 'artwork')
        self.assertEqual(result['candidates'][0]['url'], series['remotePoster'])

    def test_cover_short_queries_are_bounded_and_checked_against_full_release(self):
        for release, season, title, aliases in [
                ('Awkward Mein sogenanntes Leben', 3, 'Awkward.', []),
                ('Billy und Dom Zwei Gefaehrten auf kulinarischer Mission', 1, 'Billy and Dom Eat the World', []),
                ('city of god der kampf geht weiter', 1, 'City of God: The Fight Rages On',
                 [dict(title='City of God – Der Kampf geht weiter')])]:
            with self.subTest(release):
                self.client.reset_mock()
                row = dict(tvdbId=7, title=title, alternateTitles=aliases, seasons=[dict(seasonNumber=season)],
                           remotePoster='https://artworks.thetvdb.com/banners/posters/demo.jpg')
                self.client._list.side_effect = lambda route, params: (
                    [row] if len(params['term'].split()) < len(release.split()) else [])
                result = lookup(self.client, dict(self.series, title=release, season=season))
                self.assertLessEqual(self.client._list.call_count, 3)
                self.assertEqual(result['status'], 'artwork')
                self.assertEqual(result['candidates'][0]['url'], row['remotePoster'])

    def test_cover_first_word_alone_cannot_identify_a_series(self):
        self.client._list.return_value = [dict(tvdbId=1, title='Abandoned', seasons=[dict(seasonNumber=1)])]
        item = dict(self.series, title='Abandoned Places Across Europe', season=1)
        self.assertEqual(lookup(self.client, item), dict(status='missing', candidates=[]))
        self.assertLessEqual(self.client._list.call_count, 3)

    def test_three_titles_only_authorize_a_movie_when_two_names_confirm_the_same_id_and_year(self):
        item = dict(self.movie, title='Der blaue Himmel - Blue Skies - Il cielo blu')
        english = dict(tmdbId=14, title='Blue Skies', year=2012, posterPath='/example.jpg')
        italian = dict(english, title='Il cielo blu')
        self.client._list.return_value = [english, dict(italian, year=2013)]
        result = lookup(self.client, item)
        self.assertEqual(result['status'], 'artwork')
        self.assertEqual(self.client._list.call_count, 3)
        with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
            _lookup(self.client, item)
        self.client._list.return_value = [english, dict(italian, tmdbId=17)]
        self.assertEqual(lookup(self.client, item)['status'], 'missing')
        with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
            _lookup(self.client, item)
        self.client._list.side_effect = lambda route, params: {
            'Blue Skies': [english], 'Il cielo blu': [italian]}.get(params['term'], [])
        self.assertEqual(lookup(self.client, item)['status'], 'matched')
        self.assertEqual(_lookup(self.client, item)['tmdbId'], 14)

    def test_multiple_title_search_respects_supplied_id_and_single_subtitles(self):
        item = dict(self.movie, title='Der blaue Himmel - Blue Skies - Il cielo blu', external_id=43)
        row = dict(tmdbId=43, title='Blue Skies', year=2012, posterPath='/demo.jpg')
        self.client._list.return_value = [row]
        self.assertEqual(lookup(self.client, item)['status'], 'matched')
        self.client._list.assert_called_once_with('api/v3/movie/lookup', params={'term': 'tmdb:43'})
        for subtitle in ('Spider-Man - Ein neuer Anfang', 'Die Reise - Kapitel VIII - Die Rückkehr'):
            self.client._list.reset_mock()
            self.client._list.return_value = [dict(row, title=subtitle)]
            self.assertEqual(lookup(self.client, dict(self.movie, title=subtitle))['status'], 'matched')
            self.client._list.assert_called_once_with('api/v3/movie/lookup', params={'term': subtitle})

    def test_cover_movie_subtitle_requires_year_and_cannot_authorize_import(self):
        item = dict(self.movie, title='Das Biest', year=1959)
        self.client._list.return_value = [dict(tmdbId=8, title='Das Biest - The Bat', year=1959,
                                               remotePoster='https://image.tmdb.org/t/p/w500/demo.jpg')]
        self.assertEqual(lookup(self.client, item)['status'], 'artwork')
        with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
            _lookup(self.client, item)
        for year in (None, 1960):
            self.assertEqual(lookup(self.client, dict(item, year=year))['status'], 'missing')

    def test_same_id_can_supply_missing_poster_but_another_title_cannot(self):
        for key in (12, 13):
            movie = dict(tmdbId=12, title='Black November', year=2012)
            self.client._list.side_effect = [[movie], [dict(movie, tmdbId=key,
                remotePoster='https://image.tmdb.org/t/p/w500/demo.jpg')]]
            result = lookup(self.client, self.movie)
            self.assertEqual(bool(result['candidates'][0]['url']), key == 12)
            self.client._list.assert_called_with('api/v3/movie/lookup', params={'term': 'tmdb:12'})

    def test_year_and_shorter_queries_still_check_the_movie_title(self):
        for title, year, term, alias in [
                ('Attila Der Hunne', 2001, 'Attila (2001)', 'Attila – Der Hunne'),
                ('Das Biest', 1959, 'Das Biest (1959)', 'Das Biest'),
                ('Backduell um die Krone und das Herz des Prinzen', 2023,
                 'Backduell um die Krone und das Herz des Prinzen (2023)',
                 'Das Backduell um die Krone und das Herz des Prinzen'),
                ('Die Liebeshexen vom Rio Cannibale', 1980, 'Liebeshexen vom Rio Cannibale (1980)',
                 'Liebeshexen vom Rio Cannibale')]:
            with self.subTest(title=title):
                self.client.reset_mock()
                item = dict(self.movie, title=title, year=year)
                row = dict(tmdbId=12, title='Original', year=year, translations=[dict(title=alias)],
                           remotePoster='https://image.tmdb.org/t/p/w500/demo.jpg')
                self.client._list.side_effect = lambda route, params: [row] if params['term'] == term else []
                result = lookup(self.client, item)
                self.assertEqual(result['status'], 'artwork')
                self.assertTrue(result['candidates'][0]['url'])
                self.assertLessEqual(self.client._list.call_count, 3)
                row['translations'] = [dict(title='Anderes Werk')]
                self.assertEqual(lookup(self.client, item)['status'], 'missing')

    def test_year_hit_needs_a_confirmed_translation_from_the_same_movie(self):
        item = dict(self.movie, title='Das Biest', year=1959)
        row = dict(tmdbId=12, title='Original', year=1959, posterPath='/example.jpg')
        detail = dict(tmdbId=12, title='Original', year=1959, alternateTitles=[dict(title='Das Biest')])
        for result in (detail, row, dict(detail, tmdbId=99), dict(detail, year=1960)):
            self.client.reset_mock()
            self.client._list.side_effect = [[row], [row], [result]]
            entry = lookup(self.client, item)
            self.assertEqual(entry['status'], 'artwork' if result == detail else 'missing')
            self.client._list.assert_called_with('api/v3/movie/lookup', params={'term': 'tmdb:12'})
            if result == detail:
                self.assertTrue(entry['candidates'][0]['url'])
        self.client._list.side_effect = [[row, dict(row, tmdbId=13)], [], []]
        self.assertEqual(lookup(self.client, item)['status'], 'missing')
        self.client._list.assert_called_with('api/v3/movie/lookup', params={'term': 'Biest (1959)'})

    def test_movie_number_variant_is_for_display_only_and_never_just_a_franchise_match(self):
        name = 'Der Magier mit den Silberschwingen'
        item = dict(self.movie, title='Detektiv Conan Film 08 ' + name, year=2004)
        row = dict(tmdbId=9, title='Detektiv Conan – ' + name, year=2004, posterPath='/example.jpg')
        self.client._list.side_effect = lambda route, params: (
            [row] if params['term'] == 'Detektiv Conan ' + name + ' (2004)' else [])
        self.assertEqual(lookup(self.client, item)['status'], 'artwork')
        self.client._list.side_effect = None
        self.client._list.return_value = [row]
        with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
            _lookup(self.client, item)
        for other in (dict(row, year=2005), dict(row, title=name),
                      dict(row, title='Detektiv Conan Film 09 ' + name),
                      dict(row, title='Detektiv Conan Film 08 Ein anderer Film')):
            self.client._list.return_value = [other]
            self.assertEqual(lookup(self.client, item)['status'], 'missing')
        self.client._list.return_value = [row, dict(row, tmdbId=10)]
        self.assertEqual(lookup(self.client, item)['status'], 'missing')

    def test_movie_without_poster_retries_by_year_and_checks_same_id(self):
        item = dict(self.movie, title='Bademeister-Report', year=1973)
        row = dict(tmdbId=19, title='Bademeister-Report', year=1973)
        poster = dict(row, posterPath='/cover.jpg')
        for result in (poster, dict(poster, tmdbId=20), dict(poster, year=1974)):
            self.client.reset_mock()
            self.client._list.side_effect = [[row], [row], [result]]
            candidate, = lookup(self.client, item)['candidates']
            self.assertEqual(bool(candidate['url']), result == poster)
            self.assertEqual(self.client._list.call_count, 3)
            self.client._list.assert_called_with('api/v3/movie/lookup', params={'term': 'Bademeister Report (1973)'})
        self.client.reset_mock()
        self.client._list.side_effect = [[poster, row]]
        self.assertTrue(lookup(self.client, item)['candidates'][0]['url'])
        self.assertEqual(self.client._list.call_count, 1)

    def test_nfo_hint_only_accepts_confirmed_ids_and_consistent_year(self):
        item = dict(self.movie, title='Das Biest', year=1959, cover_hint={'imdbId': 'tt1234567', 'tmdbId': 12})
        row = dict(tmdbId=12, title='Original', year=1959, imdbId='tt1234567', posterPath='/cover.jpg')
        for response in ([row], [dict(row, tmdbId=13)], [dict(row, imdbId='tt7654321')], [dict(row, year=1960)]):
            self.client.reset_mock()
            self.client._list.return_value = response
            result = lookup(self.client, item)
            self.assertEqual(result['status'], 'artwork' if response == [row] else 'missing')
            self.assertLessEqual(self.client._list.call_count, 3)
        self.client._list.return_value = [row]
        self.assertEqual(lookup(self.client, dict(item, external_id=77))['status'], 'missing')
        self.assertEqual(lookup(self.client, dict(item, cover_hint={'imdbId': 'tt1234567?private'}))['status'], 'missing')
        self.assertNotIn('private', str(self.client._list.call_args_list))

    def test_umlaut_ambiguity_wrong_year_and_exact_title_precedence(self):
        item = dict(self.movie, title='Brieftraeger Mueller')
        alias = dict(title='Briefträger Müller', tmdbId=2, year=2012)
        self.client._list.return_value = [alias, dict(alias, tmdbId=3)]
        self.assertEqual(lookup(self.client, item)['status'], 'ambiguous')
        with self.assertRaisesRegex(ClientError, '2 passende Treffer'):
            _lookup(self.client, item)
        self.client._list.return_value = [dict(alias, year=2013)]
        self.assertEqual(lookup(self.client, item)['status'], 'missing')
        with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
            _lookup(self.client, item)
        self.client._list.return_value = [alias, dict(alias, title=item['title'], tmdbId=4)]
        result = lookup(self.client, item)
        self.assertEqual(result['status'], 'matched')
        self.assertEqual(result['candidates'][0]['external_id'], 4)
        self.assertEqual(_lookup(self.client, item)['tmdbId'], 4)

    def test_competing_ids_across_queries_require_a_still_valid_choice(self):
        item = dict(self.movie, title='Devil Fahrstuhl Zur Hoelle', year=2010)
        row = dict(tmdbId=14, title='Devil', year=2010, alternateTitles=[dict(title='Devil – Fahrstuhl zur Hölle')])
        self.client._list.side_effect = lambda route, params: (
            [row] if params['term'] == item['title'] else [dict(row, tmdbId=15)])
        self.assertEqual(lookup(self.client, item)['status'], 'ambiguous')
        with self.assertRaisesRegex(ClientError, '2 passende Treffer'):
            _lookup(self.client, item)
        self.assertEqual(_lookup(self.client, dict(item, chosen_id=15))['tmdbId'], 15)
        with self.assertRaisesRegex(ClientError, 'gewählte Zuordnung'):
            _lookup(self.client, dict(item, chosen_id=16))

    def test_explicit_id_never_falls_back_to_spelling_or_a_different_year(self):
        item = dict(self.movie, title='Hoelle', external_id=31)
        self.client._list.return_value = [dict(tmdbId=32, title='Hölle', year=2012),
                                          dict(tmdbId=31, title='Hölle', year=2011)]
        with self.assertRaisesRegex(ClientError, 'keinen passenden Treffer'):
            _lookup(self.client, item)
        self.client._list.assert_called_once_with('api/v3/movie/lookup', params={'term': 'tmdb:31'})

    def test_many_exact_candidates_are_bounded_and_transport_errors_propagate(self):
        self.client._list.return_value = [dict(tvdbId=n, title='Lena Lorenz') for n in range(1, 21)]
        result = lookup(self.client, self.series)
        self.assertEqual(result['status'], 'ambiguous')
        self.assertEqual(len(result['candidates']), 8)
        self.client._list.side_effect = ClientError('Sonarr nicht erreichbar.')
        with self.assertRaises(ClientError):
            lookup(self.client, self.series)
