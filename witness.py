"""Did one logical submission leave one durable, audited ticket?

Run a lab probe on loopback, or check a previously collected JSON trace offline.
The adapter deliberately suppresses the first response at the client boundary.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import sys
from threading import Barrier
from uuid import uuid4


class InvalidEvidence(ValueError):
    pass


def require(test, message):
    if not test:
        raise InvalidEvidence(message)


def valid_id(n):
    return type(n) is int and n > 0


def valid_status(method, code):
    return type(code) is int and (200 <= code < 300 or (method == "POST" and code == 409))


def verdict(trace):
    """A missing observation is different from an observed contract violation."""
    try:
        require(isinstance(trace, dict) and type(trace.get("schema")) is int and trace["schema"] == 1,
                "unknown trace format")
        require(trace["fault"] == "discard_first_ack", "unknown fault")
        retries = trace["retries"]
        require(type(retries) is int and 1 <= retries <= 16, "invalid retry count")
        observed = trace["attempts"]
        require(isinstance(observed, list) and len(observed) == 1 + retries, "incomplete attempt set")
        require(all(isinstance(a, dict) and valid_status("POST", a["http"]) and valid_id(a["id"]) for a in observed),
                "invalid response evidence")
        require(isinstance(trace["ready"], list) and len(trace["ready"]) == 2
                and all(valid_status("GET", x) for x in trace["ready"]), "invalid readiness sample")
        rows = trace["rows"]
        require(isinstance(rows, list) and all(
            isinstance(r, dict) and valid_id(r["id"]) and type(r["matches"]) is bool
            and isinstance(r["events"], list) and all(isinstance(e, str) for e in r["events"])
            for r in rows), "malformed readback")
        require(len({r["id"] for r in rows}) == len(rows), "ambiguous duplicate readback IDs")
        require(valid_status("POST", trace["conflict"]), "invalid changed-payload result")
    except (InvalidEvidence, TypeError, KeyError) as error:
        return {"outcome": "INCOMPLETE", "reasons": [str(error)]}

    issues = []
    if trace["ready"] != [200, 200]:
        issues.append("readiness failed at a sample")
    if observed[0]["http"] != 201 or any(a["http"] != 200 for a in observed[1:]):
        issues.append("expected one creation followed by replays")
    if len({a["id"] for a in observed}) != 1:
        issues.append("one intent returned different ticket IDs")
    if len(rows) != 1:
        issues.append(f"found {len(rows)} tickets for one intent")
    elif rows[0]["id"] != observed[0]["id"] or not rows[0]["matches"]:
        issues.append("persisted ticket differs from the original")
    if any(r["events"] != ["created"] for r in rows):
        issues.append("unexpected audit events")
    if trace["conflict"] != 409:
        issues.append("changed input was not rejected as a conflict")
    return {"outcome": "FAIL" if issues else "PASS", "reasons": issues}


def drill(port, retries):
    if not 1 <= retries <= 16 or not 1024 <= port <= 65535:
        raise InvalidEvidence("use a local port >=1024 and 1 to 16 retries")
    token = uuid4().hex
    payload = {"title": f"Disposable test {token}", "category": "access", "description": "Read only"}
    base = "/api/requests"

    def call(method, path, body=None):
        # Direct loopback, no ambient proxies, credentials or automatic redirects.
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        headers = {"X-Acting-As": "asha", "Content-Type": "application/json"}
        if body is not None:
            headers["Idempotency-Key"] = token
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, headers)
            reply = conn.getresponse()
            data = reply.read(2_000_001)
            require(len(data) <= 2_000_000, "response too large for this lab")
            # Bounded reads can return a valid JSON prefix even after an early EOF.
            require(reply.length in (None, 0), "truncated response")
            require(valid_status(method, reply.status), f"unexpected HTTP {reply.status} from {path}")
            return reply.status, json.loads(data)
        finally:
            conn.close()

    def send():
        status, data = call("POST", base, payload)
        require(valid_id(data.get("id")), "no valid ticket ID")
        return {"http": status, "id": data["id"]}

    # A test observer records the first reply. The callers retry without using it.
    before = call("GET", "/api/ready")[0]
    first = send()
    gate = Barrier(retries, timeout=12)

    def retry(_):
        gate.wait()
        return send()

    with ThreadPoolExecutor(max_workers=retries) as pool:
        attempts = [first, *pool.map(retry, range(retries))]
    conflict = call("POST", base, {**payload, "description": "Changed input"})[0]
    code, tickets = call("GET", base)
    require(code == 200 and isinstance(tickets, list), "expected complete request list")
    rows = []
    for ticket in tickets:
        if ticket["title"] != payload["title"]:
            continue
        ticket_id = ticket["id"]
        require(valid_id(ticket_id), "invalid ticket ID in list")
        path = f"{base}/{ticket_id}"
        _, detail = call("GET", path)
        _, history = call("GET", path + "/events")
        require(isinstance(detail, dict) and valid_id(detail.get("id")), "invalid detail ID")
        require(isinstance(history, list) and all(
            isinstance(e, dict) and valid_id(e.get("request_id")) for e in history), "invalid event ID")
        rows.append({"id": ticket_id,
                     "matches": all(r.get("requested_by") == "asha" and r.get("id") == ticket_id
                                     and all(r.get(k) == v for k, v in payload.items()) for r in (ticket, detail))
                                and all(e["request_id"] == ticket_id and e["actor"] == "asha" for e in history),
                     "events": [event["action"] for event in history]})
    return {"schema": 1, "fault": "discard_first_ack", "retries": retries,
            "ready": [before, call("GET", "/api/ready")[0]], "attempts": attempts,
            "rows": rows, "conflict": conflict}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    live = sub.add_parser("drill", help="write synthetic tickets to disposable ServiceOps only")
    live.add_argument("--port", type=int, required=True)
    live.add_argument("--write-test-data", action="store_true", required=True)
    live.add_argument("--retries", type=int, default=7)
    live.add_argument("--save", type=Path)
    check = sub.add_parser("check", help="offline, no network")
    check.add_argument("file", type=Path)
    try:
        if argv is None:
            argv = sys.argv[1:]
        args = parser.parse_args(argv)
        if args.action == "drill":
            if args.save and args.save.exists():
                raise InvalidEvidence("output exists, choose a fresh filename")
            trace = drill(args.port, args.retries)
            if args.save:
                with args.save.open("x", encoding="utf8") as stream:
                    json.dump(trace, stream, indent=2)
                    stream.write("\n")
        else:
            trace = json.loads(args.file.read_text(encoding="utf8"))
        result = verdict(trace)
        if result["outcome"] != "INCOMPLETE":
            result.update(attempts=len(trace["attempts"]), tickets=len(trace["rows"]),
                          creation_events=sum(r["events"].count("created") for r in trace["rows"]),
                          changed_payload_http=trace["conflict"], readiness=trace["ready"])
    except (TypeError, ValueError, KeyError, OSError, AttributeError, RuntimeError, HTTPException) as error:
        result = {"outcome": "INCOMPLETE", "reasons": [str(error)]}
    print(json.dumps(result, indent=2))
    return {"PASS": 0, "FAIL": 1, "INCOMPLETE": 2}[result["outcome"]]


if __name__ == "__main__":
    sys.exit(main())
