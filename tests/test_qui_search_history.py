import json
import unittest

from linkcheck.history import sanitize_candidate_verification, sanitize_event, sanitize_qui_search_result


class QuiSearchHistoryTests(unittest.TestCase):
    def test_isolated_import_flag_is_boolean_and_distinct_from_global_block(self):
        event = sanitize_event(dict(kind='import', status='error', details=dict(movie_blocked=True, blocked=False)))
        self.assertEqual(event['details'], dict(movie_blocked=True, blocked=False))
        invalid = sanitize_event(dict(kind='import', status='error', details=dict(movie_blocked='true')))
        self.assertNotIn('movie_blocked', invalid['details'])

    def test_manual_review_outcome_survives_history_without_private_recovery_data(self):
        value = dict(status='completed', complete=True, candidate_count=1, candidates=[
            dict(title='Film', auto_import=dict(status='needs_review', reason='secret https://private.example/token',
                checked_at='2026-12-12T12:34:56Z', journal='/private/recovery.json', infohash='private-hash',
                movie_blocked=True))])
        result = sanitize_qui_search_result(value, ['secret'])
        outcome = result['candidates'][0]['auto_import']
        self.assertEqual(set(outcome), {'status', 'reason', 'checked_at'})
        self.assertEqual(outcome['status'], 'needs_review')
        self.assertEqual(sanitize_qui_search_result(result), result)
        for private in ('secret', 'private.example', 'recovery.json', 'private-hash', 'movie_blocked'):
            self.assertNotIn(private, json.dumps(result))

    def test_verification_keeps_evidence_and_drops_every_private_field(self):
        verdict = dict(status='matched', reason='Film secret http://tracker.example/?apikey=private token=other-secret',
            checked_at='2026-12-12T12:34:56.123456+00:00', verified_bytes=123,
            missing_nfo_count=1, missing_subtitle_count=2, film_complete=True, complete=False,
            source='/private/media/Film.mkv', target='/private/torrents', sha256='private-digest',
            infohash='private-infohash', torrent_bytes='private-metainfo', download_url='https://private.example')
        result = sanitize_candidate_verification(verdict, ['secret'])
        self.assertEqual(set(result), {'status', 'reason', 'checked_at', 'verified_bytes',
            'missing_nfo_count', 'missing_subtitle_count', 'film_complete', 'complete'})
        self.assertEqual(result['status'], 'matched')
        self.assertEqual(result['checked_at'], verdict['checked_at'])
        self.assertTrue(result['film_complete'])
        self.assertFalse(result['complete'])
        for value in ('secret', 'tracker.example', 'private/media', 'private/torrents',
                      'private-digest', 'private-infohash', 'private-metainfo', 'private.example'):
            self.assertNotIn(value, json.dumps(result))
        report = sanitize_qui_search_result(dict(status='completed', complete=True, candidate_count=1,
            candidates=[dict(title='Film', indexer_name='Tracker', size=123, seeders=1, verification=verdict)]), ['secret'])
        self.assertEqual(report['candidates'][0]['verification'], result)
        self.assertEqual(sanitize_qui_search_result(report), report)

    def test_legacy_candidates_remain_without_inferred_verification(self):
        report = sanitize_qui_search_result(dict(status='completed', complete=True, candidate_count=1,
            candidates=[dict(title='Film', size=123, seeders=1)]))
        self.assertNotIn('verification', report['candidates'][0])
        self.assertIsNone(sanitize_candidate_verification(None))
        self.assertIsNone(sanitize_candidate_verification('matched'))

    def test_invalid_verification_cannot_claim_a_match_or_complete_film(self):
        for value in ({}, {'status': []}, {'status': 'added'}, {'status': 'matched', 'film_complete': 'true'},
                      {'status': 'matched', 'film_complete': True, 'verified_bytes': True},
                      {'status': 'matched', 'film_complete': True, 'verified_bytes': -1},
                      {'status': 'matched', 'film_complete': True, 'verified_bytes': 123, 'missing_nfo_count': 1},
                      {'status': 'matched', 'film_complete': True, 'verified_bytes': 123, 'missing_subtitle_count': 1}):
            with self.subTest(value=value):
                result = sanitize_candidate_verification(dict(value, complete=True, checked_at='secret-token'))
                self.assertEqual(result['status'], 'unverifiable')
                self.assertFalse(result['film_complete'])
                self.assertFalse(result['complete'])
                self.assertIsNone(result['checked_at'])
        for status in ('pending', 'checking', 'mismatch', 'unverifiable', 'cancelled'):
            result = sanitize_candidate_verification(dict(status=status, film_complete=True, complete=True,
                verified_bytes=1, missing_nfo_count=True, missing_subtitle_count=-1))
            self.assertEqual(result['status'], status)
            self.assertFalse(result['film_complete'])
            self.assertFalse(result['complete'])
            self.assertEqual((result['missing_nfo_count'], result['missing_subtitle_count']), (0, 0))

    def test_long_verification_reports_stay_bounded_and_cancelled_remains_cancelled(self):
        raw = dict(status='cancelled', complete=False, candidate_count=100, candidates=[
            dict(title='ä' * 240, indexer_name='ö' * 240, size=1, seeders=0,
                 verification=dict(status='cancelled', reason='ü' * 2000, checked_at='2026-12-12T00:00:00Z'))] * 100)
        report = sanitize_qui_search_result(raw)
        self.assertEqual(report['status'], 'cancelled')
        self.assertFalse(report['complete'])
        self.assertTrue(report['details_truncated'])
        self.assertLessEqual(len(json.dumps(report, ensure_ascii=False).encode()), 48 * 1024)
        self.assertEqual(report['candidates'][0]['verification']['status'], 'cancelled')
        self.assertLessEqual(len(report['candidates'][0]['verification']['reason']), 600)

    def test_candidates_are_distinct_from_verified_injections_and_private_fields_are_dropped(self):
        value = dict(status='completed', complete=True, candidate_count=1, candidates=[
            dict(title='Film secret http://tracker.example/?apikey=private', indexer_name='Example',
                 size=123, seeders=7, download_url='http://private.example', guid='private-guid',
                 id='live-import-reference', status='added')])
        event = sanitize_event(dict(kind='qui', status='success', details={'qui_search_result': value}), ['secret'])
        result = event['details']['qui_search_result']
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(result['complete'])
        self.assertEqual(result['candidates'][0]['size'], 123)
        serialized = json.dumps(event)
        for private in ('tracker.example', 'private.example', 'private-guid', 'live-import-reference', 'secret', '"added"'):
            self.assertNotIn(private, serialized)
        self.assertNotIn('qui_result', event['details'])

    def test_partial_failed_unknown_and_invalid_counts_never_turn_into_success(self):
        for status in ('partial', 'failed', 'cancelled'):
            result = sanitize_qui_search_result(dict(status=status, complete=False, candidate_count=True,
                candidates=[dict(title='Film', size=True, seeders=-1)]))
            self.assertEqual(result['status'], status)
            self.assertFalse(result['complete'])
            self.assertIsNone(result['candidate_count'])
            self.assertIsNone(result['candidates'][0]['size'])
            self.assertIsNone(result['candidates'][0]['seeders'])
        self.assertEqual(sanitize_qui_search_result({'status': 'added'})['status'], 'unknown')
        self.assertFalse(sanitize_qui_search_result({'complete': True})['complete'])

    def test_reports_are_bounded_and_truncation_survives_repeated_sanitizing(self):
        raw = dict(status='completed', complete=True, candidate_count=500,
                   candidates=[dict(title='ä' * 240, indexer_name='ö' * 240, size=1, seeders=1)] * 500)
        result = sanitize_qui_search_result(raw)
        self.assertTrue(result['details_truncated'])
        self.assertLessEqual(len(result['candidates']), 100)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False).encode()), 48 * 1024)
        self.assertTrue(sanitize_qui_search_result(result)['details_truncated'])
