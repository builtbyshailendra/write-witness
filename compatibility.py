"""Run two trusted ServiceOps revisions against one disposable DB per pair."""
import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path

from recovery_demo import cluster, ensure, serve
import subprocess


@contextmanager
def pending_post(port, key):
    """Send a request and let the caller choose when to read the response."""
    http = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        http.request("POST", "/api/requests", json.dumps({"title": "Upgrade drill", "category": "access"}),
                     {"Content-Type": "application/json", "X-Acting-As": "asha",
                      "Idempotency-Key": key})
        yield http
    finally:
        http.close()


def read_reply(http):
    response = http.getresponse()
    return response.status, json.loads(response.read())["id"]


def post(port, key="deployment-window"):
    with pending_post(port, key) as http:
        return read_reply(http)


def exercise(old, new):
    builds = {"old": old, "new": new}
    results = []
    with cluster() as (env, _):
        for writer in builds:
            for retrier in builds:
                name = f"demo_{writer}_{retrier}"
                subprocess.run(["createdb", name], env=env, check=True, timeout=20)
                with serve(builds[writer], env, name) as first:
                    code, original_id = post(first)
                    ensure(code == 201, "original ticket was not accepted")
                with serve(builds[retrier], env, name) as second:
                    replay, returned_id = post(second)
                query = ("SELECT count(*), (SELECT count(*) FROM audit_events WHERE action='created') "
                         "FROM service_requests")
                counts = subprocess.check_output(["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", name,
                                                  "-c", query], env=env, timeout=20).decode().strip()
                tickets, events = map(int, counts.split("|"))
                ensure(tickets == events, "creation events do not match the tickets")
                same = returned_id == original_id
                if writer == retrier == "new":
                    ensure((replay, same, tickets) == (200, True, 1), "new writers broke retry identity")
                else:
                    ensure((replay, same, tickets) == (201, False, 2), "old-writer negative control changed")
                results.append({"first": writer, "retry": retrier, "retry_http": replay,
                                "same_ticket": same, "tickets": tickets, "creation_events": events})
    return results


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("old", type=Path)
    p.add_argument("new", type=Path)
    args = p.parse_args()
    print(json.dumps(exercise(args.old.resolve(), args.new.resolve()), indent=2))
