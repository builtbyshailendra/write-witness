import json
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from http.client import HTTPResponse, IncompleteRead

from witness import InvalidEvidence, drill, main, verdict
from live_pair import check_pair, delayed_reply, stored_ids


class CheckEvidence(unittest.TestCase):
    def setUp(self):
        self.examples = Path(__file__).resolve().parent / "examples"
        self.trace = json.loads((self.examples / "after.json").read_text())

    def expect(self, outcome):
        self.assertEqual(verdict(self.trace)["outcome"], outcome)

    def test_patched_service(self):
        self.expect("PASS")

    def test_live_capture_includes_both_controls(self):
        cases = json.loads((self.examples / "live_pair.json").read_text())
        self.assertEqual([c["writers"] for c in cases], ["new_new", "new_old"])
        for case in cases:
            safe = case["writers"] == "new_new"
            race = case["simultaneous"]
            self.assertEqual(race["requests"], 2 * race["intents"])
            self.assertEqual(race["tickets"], race["intents"] if safe else race["requests"])
            self.assertEqual(race["creation_events"], race["tickets"])
            held = case["delayed_reply"]
            self.assertEqual(held["original_id"] == held["retry_id"], safe)
            self.assertEqual(held["retry_http"], 200 if safe else 201)

    @patch("live_pair.subprocess.check_output")
    def test_reject_missing_or_extra_history(self, query):
        for row in ("1|0|0", "1|1|0", "1|2|1"):
            query.return_value = row
            with self.subTest(row=row), self.assertRaisesRegex(RuntimeError, "history"):
                stored_ids({}, "test")

    @patch("live_pair.pending_post")
    def test_retry_only_after_commit_and_before_reading_first_reply(self, pending):
        order = []
        def lookup():
            order.append("check")
            return {4}
        with patch("live_pair.post", side_effect=lambda *_: order.append("retry") or (200, 4)), \
             patch("live_pair.read_reply", side_effect=lambda *_: order.append("read") or (201, 4)):
            delayed_reply(1, 2, "held", lookup, set(), True)
        self.assertEqual(order, ["check", "retry", "read", "check"])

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

    def test_offline_protocol_errors_are_incomplete(self):
        for field in ("attempts", "ready", "conflict"):
            with self.subTest(field=field):
                trace = json.loads(json.dumps(self.trace))
                if field == "attempts":
                    trace[field][1]["http"] = 503
                elif field == "ready":
                    trace[field][1] = 503
                else:
                    trace[field] = 503
                self.assertEqual(verdict(trace)["outcome"], "INCOMPLETE")

    @patch("witness.HTTPConnection")
    def test_truncated_response_can_still_contain_valid_json(self, connection):
        sock = Mock()
        sock.makefile.return_value = BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: 123\r\n\r\n{"id":1}')
        reply = HTTPResponse(sock)
        reply.begin()
        connection.return_value.getresponse.return_value = reply
        with self.assertRaisesRegex(InvalidEvidence, "truncated"):
            drill(8123, 1)

    @patch("witness.uuid4")
    @patch("witness.HTTPConnection")
    def test_readback_ids_must_be_integers(self, connection, uid):
        uid.return_value.hex = "abc"
        ticket = {"id": 1, "requested_by": "asha", "title": "Disposable test abc",
                  "category": "access", "description": "Read only"}
        for detail_id, event_id in ((True, 1), (1, True), (1.0, 1)):
            data = [(200, {}), (201, ticket), (200, ticket), (409, {}), (200, [ticket]),
                    (200, dict(ticket, id=detail_id)),
                    (200, [{"request_id": event_id, "actor": "asha", "action": "created"}]), (200, {})]
            connection.return_value.getresponse.side_effect = [
                Mock(status=status, length=0, read=Mock(return_value=json.dumps(body).encode()))
                for status, body in data]
            with self.subTest(detail=detail_id, event=event_id), self.assertRaises(InvalidEvidence):
                drill(8123, 1)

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
