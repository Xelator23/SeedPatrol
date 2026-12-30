import json
import unittest

from linkcheck.history import (sanitize_candidate_diagnostics, sanitize_candidate_verification,
                               sanitize_qui_search_result)


def report(videos=1):
    rows = [dict(kind='video', length=999, verified_bytes=999, status='verified', candidates=1,
                 source='library', path='/data/private/episode.mkv') for _ in range(videos)]
    rows.append(dict(kind='nfo', length=1, verified_bytes=0, status='ambiguous', candidates=2,
                     source='none', names=['/data/private/episode.nfo']))
    return dict(total_bytes=999 * videos + 1, checked_bytes=999 * videos, files=rows, token='private')


class CandidateDiagnosticsHistoryTests(unittest.TestCase):
    def test_nfo_conflict_requires_an_explicit_allowed_verdict(self):
        data = report()
        data['files'][-1].update(status='size_mismatch', candidates=1)
        verdict = dict(status='unverifiable', nfo_conflict='confirmed', diagnostics=data,
                       srrdb_release='Movie 1989 1080p-TEAM')
        clean = sanitize_candidate_verification(verdict)
        self.assertEqual(clean['nfo_conflict'], 'confirmed')
        self.assertEqual(clean['srrdb_release'], 'Movie.1989.1080p-TEAM')
        self.assertEqual(sanitize_candidate_verification(clean), clean)
        for changes in (dict(status='matched', film_complete=True, complete=True, verified_bytes=1000),
                        dict(status='matched'), dict(status='checking'), dict(status='cancelled'),
                        dict(status='unknown'), dict(nfo_conflict=['confirmed']), dict(nfo_conflict='private'),
                        dict(nfo_conflict=None), dict(missing_nfo_count=1), dict(missing_subtitle_count=1)):
            with self.subTest(changes=changes):
                clean = sanitize_candidate_verification(dict(verdict, **changes))
                self.assertNotIn('nfo_conflict', clean)
                self.assertNotIn('srrdb_release', clean)
        for status in ('missing', 'ambiguous', 'unchecked'):
            data['files'][-1].update(status=status)
            self.assertNotIn('nfo_conflict', sanitize_candidate_verification(verdict))

    def test_rejects_unsafe_truncated_or_redacted_release_names_without_changing_verdict(self):
        verdict = dict(status='mismatch', nfo_conflict='probable')
        release = 'Movie 1989 1080p-TEAM'
        for raw, secrets in (('/data/private/' + release, []), ('https://example.org/' + release, []),
                             ('Movie.1989.token.1080p-TEAM', []), ('x' * 255 + release, []),
                             (release, ['Movie 1989']), (release, ['Movie.1989']), ([release], []), (None, [])):
            with self.subTest(raw=raw, secrets=secrets):
                clean = sanitize_candidate_verification(dict(verdict, srrdb_release=raw), secrets)
                self.assertNotIn('srrdb_release', clean)
                self.assertEqual(clean['nfo_conflict'], 'probable')

    def test_nfo_conflict_survives_history_file_detail_budget(self):
        data = report(80)
        data['files'][-1].update(status='mismatch', candidates=1, source='library')
        data['files'][0].update(status='mismatch', verified_bytes=997)
        data['checked_bytes'] -= 2
        verdict = dict(status='mismatch', nfo_conflict='probable', diagnostics=data,
                       srrdb_release='Movie.1989.1080p-TEAM')
        result = sanitize_qui_search_result(dict(status='completed', candidates=[dict(verification=verdict)] * 60))
        self.assertTrue(result['details_truncated'])
        self.assertNotIn('diagnostics', result['candidates'][-1]['verification'])
        self.assertTrue(all(c['verification']['nfo_conflict'] == 'probable' for c in result['candidates']))
        self.assertTrue(all(c['verification']['srrdb_release'] == 'Movie.1989.1080p-TEAM' for c in result['candidates']))
        self.assertEqual(sanitize_qui_search_result(result), result)

    def test_only_allowlisted_display_data_and_no_change_to_verdict(self):
        raw = dict(status='unverifiable', film_complete=True, complete=True, diagnostics=report())
        clean = sanitize_candidate_verification(raw)
        self.assertNotIn('private', json.dumps(clean))
        self.assertEqual(clean['diagnostics']['files'][1],
                         dict(kind='nfo', length=1, verified_bytes=0, status='ambiguous',
                              candidates=2, source='none', ordinal=1))
        self.assertEqual(clean['status'], 'unverifiable')
        self.assertFalse(clean['film_complete'])
        self.assertFalse(clean['complete'])
        self.assertEqual(sanitize_candidate_verification(clean), clean)
        self.assertNotIn('diagnostics', sanitize_candidate_verification(dict(raw, status='checking')))

    def test_only_bounded_numeric_episode_labels_survive_on_videos(self):
        raw = report()
        baseline = sanitize_candidate_diagnostics(raw)
        for season, numbers in ((None, [1]), (False, [1]), (-1, [1]), (10000, [1]), (2, []), (2, 1),
                                (2, [1, True]), (2, [1, 1]), (2, [-1]), (2, [1000000]),
                                (2, ['private']), (2, [{}]), (2, list(range(257)))):
            with self.subTest(season=season, numbers=numbers):
                raw['files'][0].update(season=season, episode_numbers=numbers)
                self.assertEqual(sanitize_candidate_diagnostics(raw), baseline)
        for row in raw['files']:
            row.update(season=0, episode_numbers=[3, 0])
        clean = sanitize_candidate_diagnostics(raw)
        self.assertEqual(clean['files'][0], dict(baseline['files'][0], season=0, episode_numbers=[0, 3]))
        self.assertEqual(clean['files'][1], baseline['files'][1])
        self.assertEqual(sanitize_candidate_diagnostics(clean), clean)

    def test_rejects_unknown_labels_invalid_counts_and_inconsistent_totals(self):
        for key, value in (('kind', '/data/example'), ('status', ['verified']), ('source', 'secret'),
                           ('candidates', True), ('length', -1), ('verified_bytes', 998)):
            with self.subTest(key=key):
                raw = report()
                raw['files'][0][key] = value
                self.assertIsNone(sanitize_candidate_diagnostics(raw))
        for key, value in (('files', []), ('checked_bytes', 1000), ('total_bytes', 9999),
                           ('total_bytes', False), ('checked_bytes', '1')):
            with self.subTest(key=key):
                self.assertIsNone(sanitize_candidate_diagnostics(dict(report(), **{key: value})))

    def test_truncated_pack_keeps_totals_and_problem_after_limit(self):
        raw = report(80)
        raw['files'][73].update(status='partial', verified_bytes=998, season=2, episode_numbers=[80])
        raw['checked_bytes'] -= 1
        clean = sanitize_candidate_diagnostics(raw)
        self.assertTrue(clean['truncated'])
        self.assertEqual(len(clean['files']), 32)
        self.assertEqual(clean['files'][-1]['kind'], 'nfo')
        self.assertEqual(clean['files'][-2]['ordinal'], 74)
        self.assertEqual(clean['files'][-2]['episode_numbers'], [80])
        self.assertEqual(clean['total_bytes'], raw['total_bytes'])
        self.assertEqual(clean['checked_bytes'], raw['checked_bytes'])
        self.assertEqual(sanitize_candidate_diagnostics(clean), clean)

    def test_large_reports_keep_verdicts_before_file_details(self):
        candidates = [dict(title='Prüfung', verification=dict(status='unverifiable', diagnostics=report(80)))
                      for _ in range(60)]
        result = sanitize_qui_search_result(dict(status='completed', candidates=candidates))
        self.assertTrue(result['details_truncated'])
        self.assertEqual(len(result['candidates']), 60)
        self.assertIn('diagnostics', result['candidates'][0]['verification'])
        self.assertNotIn('diagnostics', result['candidates'][-1]['verification'])
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), 48 * 1024)
        self.assertEqual(sanitize_qui_search_result(result), result)
