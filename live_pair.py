"""Two live API processes, one shared PostgreSQL database, one intent per round."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
from threading import Barrier
import time

from compatibility import pending_post, post, read_reply
from recovery_demo import cluster, ensure, serve


def check_pair(replies, compatible):
    codes = sorted(code for code, _ in replies)
    ids = {ticket for _, ticket in replies}
    ensure(all(type(t) is int and t > 0 for t in ids), "invalid ticket ID")
    if compatible:
        ensure(codes == [200, 201] and len(ids) == 1, "the two writers disagreed")
    else:
        ensure(codes == [201, 201] and len(ids) == 2, "old-writer control did not duplicate")
    return ids


def request_pair(ports, key, pool):
    # Neither client sees the other reply before deciding to submit.
    barrier = Barrier(2, timeout=10)

    def send(port):
        barrier.wait()
        return post(port, key)

    return list(pool.map(send, ports))


def stored_ids(env, database):
    sql = """SELECT r.id, count(e.id), count(e.id) FILTER (WHERE e.action='created')
             FROM service_requests r LEFT JOIN audit_events e ON e.request_id=r.id
             GROUP BY r.id ORDER BY r.id"""
    rows = subprocess.check_output(["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", database,
                                    "-c", sql], env=env, timeout=10, text=True).splitlines()
    ids = set()
    for row in rows:
        ticket, total, created = map(int, row.split("|"))
        ensure((total, created) == (1, 1), "missing or unexpected creation history")
        ids.add(ticket)
    return ids


def delayed_reply(first, second, key, readback, previous, compatible):
    # Leave the first socket unread. A different database connection must see
    # the committed ticket and its audit event before the retry is allowed.
    with pending_post(first, key) as http:
        deadline = time.monotonic() + 5
        while (current := readback()) == previous:
            ensure(time.monotonic() < deadline, "no committed ticket before retry")
            time.sleep(0.05)
        ensure(previous < current and len(current - previous) == 1, "unexpected change before retry")
        replay = post(second, key)
        original = read_reply(http)
    ensure(original[0] == 201 and original[1] in current - previous, "wrong original ticket")
    ids = check_pair([original, replay], compatible)
    ensure(previous.isdisjoint(ids) and readback() == (previous | ids), "unexpected rows after retry")
    return {"original_id": original[1], "retry_id": replay[1], "retry_http": replay[0]}


def run(old, new, rounds=5):
    results = []
    with cluster() as (env, _), ThreadPoolExecutor(max_workers=2) as pool:
        for label, peer in (("new_new", new), ("new_old", old)):
            database = "pair_" + label
            subprocess.run(["createdb", database], env=env, check=True, timeout=20)
            seen = set()
            with serve(new, env, database) as one, serve(peer, env, database) as two:
                for i in range(rounds):
                    replies = request_pair((one, two), f"pair-{i}", pool)
                    ids = check_pair(replies, label == "new_new")
                    ensure(seen.isdisjoint(ids), "two different intents shared a ticket")
                    seen.update(ids)

                def readback():
                    return stored_ids(env, database)

                ensure(readback() == seen, "stored rows do not match every returned ID")
                delayed = delayed_reply(one, two, "held", readback, seen, label == "new_new")
                results.append({"writers": label, "simultaneous": {
                    "intents": rounds, "requests": 2 * rounds,
                    "tickets": len(seen), "creation_events": len(seen)},
                    "delayed_reply": delayed})
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.old.resolve(), args.new.resolve()), indent=2))
