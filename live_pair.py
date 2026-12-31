"""Two live API processes, one shared PostgreSQL database, one intent per round."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
from threading import Barrier

from compatibility import post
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
            sql = """SELECT r.id, count(e.id), count(e.id) FILTER (WHERE e.action='created')
                     FROM service_requests r LEFT JOIN audit_events e ON e.request_id=r.id
                     GROUP BY r.id ORDER BY r.id"""
            rows = subprocess.check_output(["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", database,
                                            "-c", sql], env=env, timeout=20, text=True).splitlines()
            ensure(rows == [f"{ticket}|1|1" for ticket in sorted(seen)],
                   "stored rows or creation history do not match every returned ID")
            results.append({"writers": label, "intents": rounds, "requests": 2 * rounds,
                            "tickets": len(rows), "creation_events": len(rows)})
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.old.resolve(), args.new.resolve()), indent=2))
