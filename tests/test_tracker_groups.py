from copy import deepcopy
import unittest

from linkcheck.tracker_groups import project_snapshot


def evidence(status, *names):
    return {"status": status, "reason": "raw evidence", "torrent_names": list(names)}


class TrackerGroupTests(unittest.TestCase):
    def setUp(self):
        self.groups = [{"id": "rocket", "name": "Rocket", "ignored": False,
                        "hosts": ["tracker4.example", "tracker6.example"]}]
        self.snapshot = {
            "movies": [{"id": 7, "title": "Film", "statuses": {
                "tracker4.example": evidence("missing"),
                "tracker6.example": evidence("missing"),
            }}],
            "tracker_counts": {"tracker4.example": 2, "tracker6.example": 2},
            "tracker_torrents": {"tracker4.example": ["abc", "def"],
                                 "tracker6.example": ["abc", "ghi"]},
            "warnings": [], "complete": True, "scanned_at": "2026-12-09T00:00:00+00:00",
            "library_count": 8, "excluded_no_file": 7,
        }

    def projected_status(self):
        return project_snapshot(self.snapshot, self.groups)["movies"][0]["statuses"]["rocket"]

    def test_ipv4_ipv6_aliases_deduplicate_the_same_torrent(self):
        result = project_snapshot(self.snapshot, self.groups)
        self.assertEqual(result["tracker_counts"], {"rocket": 3})
        self.assertNotIn("tracker_torrents", result)
        self.assertFalse(result["requires_rescan"])

    def test_positive_link_wins_over_unknown_and_combines_positive_names(self):
        self.snapshot["movies"][0]["statuses"] = {
            "tracker4.example": evidence("linked", "Release B", "Release B"),
            "tracker6.example": evidence("unknown", "Unrelated candidate"),
        }
        status = self.projected_status()
        self.assertEqual(status["status"], "linked")
        self.assertEqual(status["torrent_names"], ["Release B"])

    def test_shared_positive_wins_but_is_not_mislabeled_as_hardlink(self):
        self.snapshot["movies"][0]["statuses"]["tracker4.example"] = evidence("shared", "Release")
        self.snapshot["movies"][0]["statuses"]["tracker6.example"] = evidence("unknown")
        self.assertEqual(self.projected_status()["status"], "shared")

    def test_linked_takes_precedence_over_shared(self):
        self.snapshot["movies"][0]["statuses"] = {
            "tracker4.example": evidence("linked", "Release A"),
            "tracker6.example": evidence("shared", "Release B", "Release A"),
        }
        status = self.projected_status()
        self.assertEqual(status["status"], "linked")
        self.assertEqual(status["torrent_names"], ["Release A", "Release B"])

    def test_missing_and_unknown_remain_unknown(self):
        self.snapshot["movies"][0]["statuses"]["tracker6.example"] = evidence("unknown")
        self.assertEqual(self.projected_status()["status"], "unknown")

    def test_missing_member_status_requires_rescan_even_when_another_is_positive(self):
        del self.snapshot["movies"][0]["statuses"]["tracker6.example"]
        result = project_snapshot(self.snapshot, self.groups)
        self.assertEqual(result["movies"][0]["statuses"]["rocket"]["status"], "unknown")
        self.assertTrue(result["requires_rescan"])
        self.snapshot["movies"][0]["statuses"]["tracker4.example"] = evidence("linked", "Release")
        result = project_snapshot(self.snapshot, self.groups)
        self.assertEqual(result["movies"][0]["statuses"]["rocket"]["status"], "linked")
        self.assertTrue(result["requires_rescan"])

    def test_copy_and_missing_are_copy_but_copy_and_unknown_are_unknown(self):
        self.snapshot["movies"][0]["statuses"]["tracker4.example"] = evidence("copy", "Release")
        self.assertEqual(self.projected_status()["status"], "copy")
        self.snapshot["movies"][0]["statuses"]["tracker6.example"] = evidence("unknown")
        status = self.projected_status()
        self.assertEqual(status["status"], "unknown")
        self.assertIn("Kopie", status["reason"])

    def test_copy_precedes_candidate_and_candidate_precedes_missing(self):
        self.snapshot["movies"][0]["statuses"]["tracker4.example"] = evidence("candidate", "Possible")
        self.assertEqual(self.projected_status()["status"], "candidate")
        self.snapshot["movies"][0]["statuses"]["tracker6.example"] = evidence("copy", "Confirmed")
        self.assertEqual(self.projected_status()["status"], "copy")

    def test_all_missing_is_missing(self):
        self.assertEqual(self.projected_status()["status"], "missing")

    def test_legacy_merged_count_is_unknown_instead_of_summed(self):
        del self.snapshot["tracker_torrents"]
        result = project_snapshot(self.snapshot, self.groups)
        self.assertIsNone(result["tracker_counts"]["rocket"])
        self.assertTrue(result["requires_rescan"])

    def test_legacy_singleton_preserves_old_count(self):
        del self.snapshot["tracker_torrents"]
        self.groups[0]["hosts"] = ["tracker4.example"]
        result = project_snapshot(self.snapshot, self.groups)
        self.assertEqual(result["tracker_counts"]["rocket"], 2)
        self.assertFalse(result["requires_rescan"])

    def test_singleton_keeps_original_file_diagnostic(self):
        self.groups[0]['hosts'] = ['tracker4.example']
        original = dict(status='unknown', reason='Datei nicht erreichbar oder keine Leseberechtigung.', torrent_names=[])
        self.snapshot['movies'][0]['statuses']['tracker4.example'] = original
        self.assertEqual(self.projected_status(), original)

    def test_group_unknown_retains_which_host_failed(self):
        self.snapshot['movies'][0]['statuses']['tracker6.example'] = dict(
            status='unknown', reason='Datei nicht erreichbar.', torrent_names=[])
        self.assertIn('tracker6.example: Datei nicht erreichbar.', self.projected_status()['reason'])

    def test_missing_inventory_member_cannot_be_counted_as_zero(self):
        del self.snapshot["tracker_torrents"]["tracker6.example"]
        result = project_snapshot(self.snapshot, self.groups)
        self.assertIsNone(result["tracker_counts"]["rocket"])
        self.assertTrue(result["requires_rescan"])

    def test_empty_inventories_are_a_known_zero(self):
        self.snapshot["tracker_torrents"] = {"tracker4.example": [], "tracker6.example": []}
        self.assertEqual(project_snapshot(self.snapshot, self.groups)["tracker_counts"]["rocket"], 0)

    def test_input_and_nested_evidence_are_not_mutated(self):
        before = deepcopy(self.snapshot)
        groups_before = deepcopy(self.groups)
        result = project_snapshot(self.snapshot, self.groups)
        self.assertEqual(self.snapshot, before)
        self.assertEqual(self.groups, groups_before)
        result["movies"][0]["title"] = "Changed"
        result["warnings"].append("Changed")
        self.assertEqual(self.snapshot, before)
        self.assertEqual(result["library_count"], 8)
        self.assertEqual(result["excluded_no_file"], 7)

    def test_ignored_group_has_no_status_and_safe_torrent_name_shapes(self):
        self.groups[0]["ignored"] = True
        self.assertEqual(project_snapshot(self.snapshot, self.groups)["movies"][0]["statuses"], {})
        self.groups[0]["ignored"] = False
        self.snapshot["movies"][0]["statuses"]["tracker4.example"] = evidence("linked")
        self.snapshot["movies"][0]["statuses"]["tracker4.example"]["torrent_names"] = [None, "", "  Release  ", 3]
        self.assertEqual(self.projected_status()["torrent_names"], ["Release"])

    def test_null_snapshot(self):
        self.assertIsNone(project_snapshot(None, self.groups))
