import json
from pathlib import Path
import unittest
from unittest.mock import patch
from http.client import IncompleteRead

from witness import InvalidEvidence, drill, main, verdict


class CheckEvidence(unittest.TestCase):
    def setUp(self):
        self.examples = Path(__file__).resolve().parent / "examples"
        self.trace = json.loads((self.examples / "after.json").read_text())

    def expect(self, outcome):
        self.assertEqual(verdict(self.trace)["outcome"], outcome)

    def test_patched_service(self):
        self.expect("PASS")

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
