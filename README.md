# Write Witness

[![Checks and live recovery](https://github.com/builtbyshailendra/write-witness/actions/workflows/check.yml/badge.svg)](https://github.com/builtbyshailendra/write-witness/actions/workflows/check.yml)

**Would a retry create another ticket after a restore?** Both restored PostgreSQL databases contained exactly the original support ticket and its audit event. Only one remembered the submission key.

[Explore the three experiments](https://builtbyshailendra.github.io/write-witness/lab.html) · [Read the five-panel walkthrough](https://builtbyshailendra.github.io/write-witness/)

The browser reads saved JSON from this repository. Switch between a restore, a rolling deployment and parallel requests. Each option shows one measured outcome. The browser never starts a database. For local use, serve this directory with `python -m http.server --bind 127.0.0.1 8080` and open `http://127.0.0.1:8080/lab.html`.

The optional browser check uses Playwright with Chromium installed. Run `python browser_check.py` to compare the eight choices with the expected measurements, simulate an unavailable capture and verify recovery. It serves the fixtures in memory. The PostgreSQL CI job runs the actual experiments separately.

| Disposable PostgreSQL 16.15 restore | Original ID | Returned ID | HTTP | Final tickets | Final creation events |
|---|---:|---:|---:|---:|---:|
| Complete | 1 | 1 | 200 | 1 | 1 |
| Intentionally omitted intake key data | 1 | 2 | 201 | 2 | 2 |

[Captured restore results](examples/recovery.json) · [Run the experiment](recovery_demo.py)

## Replay offline in 30 seconds

Use Python 3.10 or later. No installation, database or network required for these commands.

```sh
python -m unittest -q
python witness.py check examples/before.json
python witness.py check examples/after.json
```

The first trace deliberately exits 1. The second exits 0. Missing or inconsistent observations exit 2. Keep a broken run separate from a failed assertion. The checker evaluates the observations you supply. It cannot authenticate a trace or prove it includes a complete database.

The two JSON traces above cover a **different test** from the two restores. One initial POST is followed by seven concurrent same-input retries, then one changed-input submission under the same key. The observer sees the first reply but the retries do not use it. Both readiness probes passed in both runs.

| ServiceOps version | IDs across 8 same-input calls | Changed-input HTTP | Tickets after all 9 calls |
|---|---:|---:|---:|
| Original 6f4f945 | 8 | 201 | 9 |
| Patched 07cab4a | 1 | 409 | 1 |

The tests use a single lab actor, an isolated API with an unpaginated request list, no other writers and synthetic records. A valid replay must return the original ticket ID, one matching record, one creation event, and refuse changed input. A different API contract needs its own adapter. Failed HTTP observations outside the expected protocol are incomplete evidence.

## Reproduce with PostgreSQL

From a fresh checkout of this project, use the pinned [ServiceOps Workbench backend](https://github.com/builtbyshailendra/serviceops-workbench/commit/07cab4aae4adf6311fbf2735e2c7fe9c4c43901d). Prepare a separate Python 3.12 virtual environment and put PostgreSQL 16 client and server tools on PATH. Run as an unprivileged user. Use fresh sibling directories for both revisions.

```sh
git clone https://github.com/builtbyshailendra/serviceops-workbench.git ../serviceops-workbench
git -C ../serviceops-workbench switch --detach 07cab4aae4adf6311fbf2735e2c7fe9c4c43901d
git -C ../serviceops-workbench worktree add --detach ../serviceops-original 6f4f9455dbcd175553ee3ac08762c44ea9c97d1c
python -m pip install -r ../serviceops-workbench/backend/requirements.txt
python recovery_demo.py ../serviceops-workbench/backend
```

The demonstration creates a password-protected temporary loopback cluster, runs a live retry drill, seeds a separate database, makes two dumps and restores into fresh databases. The second dump uses `--exclude-table-data=public.intake_keys` as a deliberate fault. The script compares the original ticket and audit rows before replay and checks both outcomes. A successful demonstration requires the negative control to duplicate the ticket. It stops its processes and removes the generated test cluster on normal completion. Only run a checkout you trust. No cloud infrastructure is required.

For a separate, explicitly disposable local server only, use:

```sh
python witness.py drill --port 8000 --write-test-data --save new-trace.json
```

The live drill leaves synthetic tickets in that server. It is loopback-only and bounded. The initial HTTP response is deliberately disregarded, not lost in transit. The companion ServiceOps Playwright tests actually interrupt the browser response after commit. This small lab covers no regional failover, sustained load, cloud databases or external payments. It makes no exactly-once guarantee beyond the observed service contract.

## Can one old writer break a retry?

Yes, in this lab. Start the old and patched backends **in sequence** on the same disposable database. Give each of the four pairs its own database. Send a POST to the first server, stop it and retry the same payload and key on the second server. Run with the original and patched backend directories as separate arguments.

```sh
python compatibility.py ../serviceops-original/backend ../serviceops-workbench/backend
```

| Original writer | Retry writer | Retry HTTP | Tickets / creation events |
|---|---|---:|---:|
| Old | Old | 201 | 2 / 2 |
| Old | New | 201 | 2 / 2 |
| New | Old | 201 | 2 / 2 |
| New | New | 200 | 1 / 1 |

[Captured matrix](examples/compatibility.json). The old server ignores the key. It can either miss recording it or fail to look it up. Upgrade every writer first, including rollback candidates. Verify a keyed replay through each version before enabling client retries. Treat pre-upgrade submissions without stored keys as unresolved and reconcile them before replaying. If a rollback requires the original server, hold keyed retries until a compatible writer is available. Retain the mapping when backing up and restoring. Never deduplicate by title alone.

## What if two servers receive the same submission?

Start two API processes against the same disposable PostgreSQL database. For each of five distinct keys, release two clients from a barrier together, one per server. Compare the HTTP responses and check every returned ID against the ticket and audit tables.

```sh
python live_pair.py ../serviceops-original/backend ../serviceops-workbench/backend
```

| Live writers | Distinct keys | Requests | Tickets | Creation events |
|---|---:|---:|---:|---:|
| New + new | 5 | 10 | 5 | 5 |
| New + old | 5 | 10 | 10 | 10 |

[Captured results](examples/live_pair.json). Either updated process can win the race. The other must return the same ID. The mixed pair shows how leaving a single incompatible writer in rotation can break retries. Synchronizing the clients does not guarantee any particular ordering inside PostgreSQL.

The script then submits a **separate** ticket and deliberately leaves the first HTTP response unread. Once an independent PostgreSQL connection sees the ticket and its creation event, the client retries through the other server. Only then does it read the original response. With two new servers, both responses identified ticket #11. With an old server handling the retry, the client saw #12 before it read #11. The script checks identity and stored history, so the actual sequence numbers can vary. This is a client-side delay, with no simulated network outage.

## What happened during a Kubernetes rollback?

The separate [Deploy Baseline drill](https://github.com/builtbyshailendra/deploy-baseline/actions/runs/52895012310) tested a failed rollout with a compatible serving version. During that run, 33 keyed retries and a final replay kept ticket #2 and one creation event. The restore drill then detected a changed title despite unchanged row counts, restored all four tickets and ten events, and verified that a replay returned the existing ID. These observations are from one isolated kind cluster. The mixed-version failure above remains a separate test.
