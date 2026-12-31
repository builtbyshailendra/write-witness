"""Counterexample using a real disposable PostgreSQL cluster and ServiceOps.

Run as a normal user. No external databases, no existing data directories.
PostgreSQL tools must be on PATH. Pass a trusted ServiceOps backend checkout.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time

from witness import drill, verdict


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def ensure(condition, why):
    if not condition:
        raise RuntimeError(why)


@contextmanager
def cluster():
    """Isolate the lab from any existing server or PG* environment settings."""
    for name in ("initdb", "pg_ctl", "createdb", "pg_dump", "pg_restore", "psql"):
        ensure(shutil.which(name), f"Missing {name} on PATH")
    with tempfile.TemporaryDirectory(prefix="witness-") as directory:
        root = Path(directory)
        cluster_path = root / "cluster"
        key = root / "init"
        password = secrets.token_hex(24)
        key.write_text(password + "\n", encoding="ascii")
        host, port = "127.0.0.1", str(free_port())
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("PG") and k.upper() != "DATABASE_URL"}
        env.update(PGHOST=host, PGPORT=port, PGUSER="witness", PGPASSWORD=password,
                   PGCONNECT_TIMEOUT="5", PGTZ="UTC")
        sp.run(["initdb", "--locale=C", "-E", "UTF8", "--no-sync", "-D", cluster_path,
                "-U", "witness", "-A", "scram-sha-256", f"--pwfile={key}"],
               env=env, check=True, stdout=sp.DEVNULL)
        key.unlink()
        ctl = ["pg_ctl", "-w", "-D", cluster_path]
        # Linux packages often default to a socket directory owned by postgres.
        # This private test cluster only needs TCP on the loopback interface.
        options = f"-h {host} -p {port}"
        if os.name != "nt":
            options += " -c unix_socket_directories="
        sp.run([*ctl, "-l", root / "log", "-o", options, "start"],
               env=env, check=True, stdout=sp.DEVNULL)
        try:
            yield env, root
        finally:
            sp.run([*ctl, "-m", "fast", "stop"], env=env, check=True, stdout=sp.DEVNULL)


@contextmanager
def serve(backend, env, database):
    port = free_port()
    url = "postgresql+psycopg://witness@127.0.0.1:" + env["PGPORT"] + "/" + database
    process = sp.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                        "--port", str(port), "--log-level", "error"],
                       cwd=backend, env={**env, "DATABASE_URL": url})
    try:
        for _ in range(180):
            ensure(process.poll() is None, "local API exited during startup")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError("API did not start")
        yield port
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=15)


def run(backend):
    from http.client import HTTPConnection
    with cluster() as (env, directory):
        def pg(*args):
            return sp.check_output(args, env=env, timeout=30).decode("utf8").strip()

        def snapshot(db):
            statement = """SELECT json_build_array(
                (SELECT json_agg(r ORDER BY r.id) FROM service_requests r),
                (SELECT json_agg(e ORDER BY e.id) FROM audit_events e),
                (SELECT count(*) FROM intake_keys))"""
            return json.loads(pg("psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", statement))

        def replay(port):
            conn = HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request("POST", "/api/requests", json.dumps({"title": "Lab request", "category": "access"}),
                             {"Content-Type": "application/json", "X-Acting-As": "asha",
                              "Idempotency-Key": "recovery-demo-01"})
                result = conn.getresponse()
                return result.status, json.loads(result.read())["id"]
            finally:
                conn.close()

        pg("createdb", "fresh")
        with serve(backend, env, "fresh") as port:
            trace = drill(port, retries=7)
        ensure(verdict(trace)["outcome"] == "PASS", "service does not meet the live retry contract")
        pg("createdb", "origin")
        with serve(backend, env, "origin") as port:
            status, first = replay(port)
        ensure(status == 201, "failed to seed the service")
        original = snapshot("origin")
        ensure([len(original[0]), len(original[1]), original[2]] == [1, 1, 1], "unexpected seed")
        report = {"database": pg("psql", "-XAt", "-d", "origin", "-c", "SHOW server_version"),
                  "live_retries": verdict(trace)["outcome"], "restores": []}
        for db, exclusion in (("complete", []), ("missing_keys", ["--exclude-table-data=public.intake_keys"])):
            dump = directory / f"{db}.dump"
            pg("pg_dump", "-Fc", "-f", dump, *exclusion, "origin")
            pg("createdb", db)
            pg("pg_restore", "--exit-on-error", "--single-transaction", "-d", db, dump)
            before = snapshot(db)
            ensure(before[:2] == original[:2] and before[2] == int(db == "complete"), "bad control snapshot")
            with serve(backend, env, db) as port:
                status, ticket = replay(port)
            after = snapshot(db)
            if db == "complete":
                ensure(status == 200 and ticket == first and after == original, "retry changed a complete restore")
            else:
                ensure(status == 201 and ticket != first and len(after[0]) == len(after[1]) == 2,
                       "fault injection did not reproduce a duplicate")
            report["restores"].append({"case": db, "tickets_and_events_match_before": True,
                                       "keys_before": before[2], "retry_http": status,
                                       "original_id": first, "returned_id": ticket,
                                       "same_ticket": ticket == first, "tickets_after": len(after[0]),
                                       "events_after": len(after[1])})
        return report


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("backend", type=Path, help="trusted local patched ServiceOps backend directory")
    backend = args.parse_args().backend.resolve()
    ensure((backend / "app/main.py").is_file(), "expected the ServiceOps backend folder")
    print(json.dumps(run(backend), indent=2))
