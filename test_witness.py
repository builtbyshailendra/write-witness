import json
from pathlib import Path
import unittest
from unittest.mock import patch
from http.client import IncompleteRead

from witness import InvalidEvidence, drill, main, verdict
from live_pair import check_pair


class CheckEvidence(unittest.TestCase):
    def setUp(self):
        self.examples = Path(__file__).resolve().parent / "examples"
        self.trace = json.loads((self.examples / "after.json").read_text())

    def expect(self, outcome):
        self.assertEqual(verdict(self.trace)["outcome"], outcome)

    def test_patched_service(self):
        self.expect("PASS")

    def test_either_process_can_win_the_race(self):
        for pair in ([(200, 5), (201, 5)], [(201, 5), (200, 5)]):
            self.assertEqual(check_pair(pair, True), {5})
        self.assertEqual(check_pair([(201, 5), (201, 6)], False), {5, 6})

    def test_two_creations_or_two_different_ids_are_not_valid_replays(self):
        for pair in ([(201, 5), (201, 5)], [(200, 5), (201, 6)], [(201, 5)]):
            with self.subTest(pair=pair), self.assertRaises(RuntimeError):
                check_pair(pair, True)
        with self.assertRaises(RuntimeError):
            check_pair([(201, 1), (200, 1)], False)

    def test_restore_negative_control_is_explicit(self):
        report = json.loads((self.examples / "recovery.json").read_text())
        self.assertEqual(report["live_retries"], "PASS")
        self.assertEqual(len(report["restores"]), 2)
        by_case = {row["case"]: row for row in report["restores"]}
        for name, count in (("complete", 1), ("missing_keys", 2)):
            row = by_case[name]
            self.assertTrue(row["tickets_and_events_match_before"])
            self.assertEqual((row["tickets_after"], row["events_after"]), (count, count))
            self.assertEqual(row["original_id"] == row["returned_id"], count == 1)
            self.assertEqual(row["keys_before"], int(count == 1))
            self.assertEqual(row["retry_http"], 200 if count == 1 else 201)

    def test_version_matrix_covers_both_directions(self):
        rows = json.loads((self.examples / "compatibility.json").read_text())
        self.assertEqual(len(rows), 4)
        self.assertEqual({(r["first"], r["retry"]) for r in rows},
                         {(a, b) for a in ("old", "new") for b in ("old", "new")})
        for row in rows:
            supported = row["first"] == row["retry"] == "new"
            count = 1 if supported else 2
            self.assertEqual((row["tickets"], row["creation_events"]), (count, count))
            self.assertEqual(row["same_ticket"], supported)
            self.assertEqual(row["retry_http"], 200 if supported else 201)

    def test_baseline_readiness_succeeds_while_writes_duplicate(self):
        self.trace = json.loads((self.examples / "before.json").read_text())
        self.assertEqual(self.trace["ready"], [200, 200])
        self.expect("FAIL")

    def test_omitted_observation(self):
        self.trace["attempts"].pop()
        self.expect("INCOMPLETE")

    def test_non_integer_ticket(self):
        self.trace["attempts"][0]["id"] = True
        self.expect("INCOMPLETE")

    def test_missing_record(self):
        self.trace["rows"].clear()
        self.expect("FAIL")

    def test_changed_content(self):
        self.trace["rows"][0]["matches"] = False
        self.expect("FAIL")

    def test_unexpected_event(self):
        self.trace["rows"][0]["events"].append("created")
        self.expect("FAIL")

    def test_inconsistent_response(self):
        self.trace["attempts"][1]["id"] += 1
        self.expect("FAIL")

    def test_repeated_row_in_observation(self):
        self.trace["rows"] *= 2
        self.expect("INCOMPLETE")

    def test_changed_intent_accepted(self):
        self.trace["conflict"] = 201
        self.expect("FAIL")

    def test_bad_summary(self):
        for doc in [None, {}, {"schema": 2}, {"schema": 1}, "text", {"schema": True}]:
            self.assertEqual(verdict(doc)["outcome"], "INCOMPLETE")

    def test_disallowed_bounds(self):
        for port, n in ((43, 1), (70000, 1), (8282, -1), (8282, 17)):
            with self.assertRaises(InvalidEvidence):
                drill(port, n)

    @patch("builtins.print")
    def test_cli_exit_codes(self, output):
        for path, expected in (("after", 0), ("before", 1), ("missing", 2)):
            self.assertEqual(main(["check", str(self.examples / (path + ".json"))]), expected)

    @patch("builtins.print")
    @patch("witness.drill", side_effect=IncompleteRead(b""))
    def test_incomplete_network_reply(self, mock_drill, output):
        self.assertEqual(main(["drill", "--port", "8123", "--write-test-data"]), 2)


if __name__ == "__main__":
    unittest.main()
