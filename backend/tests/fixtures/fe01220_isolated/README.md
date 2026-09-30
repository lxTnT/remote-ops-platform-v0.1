# FE-012-20 R1 isolated validation assets

These assets belong to the PM-authorized, local-only R1 implementation for frozen source `7263ab32b2875415fcbd53b3f635941f3577707a`. The approved task book is v1.2 (SHA-256 `D89B875DD20F6A0CEDE317A92662F9DAB944C2D0A3286AD206C8E340F3F5BF5E`); its design review passed. This README describes the eventual isolated Linux/MySQL run contract. It does not authorize a run, Docker launch, database connection, company-host action, deployment, or acceptance.

## Explicit entrypoint filesystem capability policy (2026-09-30)

The default remains the original no-added-capability policy. Profile A and existing
MySQL-only runs do not inherit the entrypoint policy. A separate frozen Profile B
entrypoint run may explicitly set
`FE01220_R1_CAPABILITY_PROFILE=entrypoint-filesystem-v1`. Its fixed input,
read-only proof and actual launcher inspection must agree; the environment
variable alone does not authorize a launch.

This policy requires `cap_drop=["ALL"]` and exactly `CHOWN` and `DAC_OVERRIDE`,
without duplicates or additional capabilities. UID 0, non-privileged execution,
no-new-privileges, private PID/init, limits and the original three mount boundaries
still apply. The proof additionally declares `capability_profile` and
`process_capabilities`: PID 1 and the launcher's in-container probe must each
actually report `CapEff=0000000000000003`, `CapBnd=0000000000000003` and
`NoNewPrivs=1`. Missing, unknown or inconsistent observations fail closed.
PID 1, the probe and the preparation process have actual observations retained
by the fixed canary/run materials. Nginx inherits their capability bounding-set
and no-new-privileges limits; no instantaneous capability sample is claimed for
the short-lived Nginx process. Its real `nginx -t` exit/stdout/stderr and unchanged
original configuration hashes are retained separately. Docker configuration
intent is not an actual process observation.

The two capabilities allow file ownership changes and DAC access inside the
container, including its writable evidence bind. They are not a guarantee that
the container cannot affect host files. Source/proof stay read-only; no socket,
device, business directory or host PID/network is permitted. Original Nginx
configuration and real `nginx -t` are retained. The fixed 600-second preparation
canary and the fifteen entrypoint cases are governed by their separate PM tasks
and accepted run identities; completed guarantees are not reopened by this
README. Any future run follows its explicit frozen task and preparation gates.
Default zero-added-capability results, Profile A results and the explicit
Profile B entrypoint results cannot substitute for one another. No service
startup, deployment or run authorization is granted by this README.

## Assets and coverage

- `test_fe01220_linux_entrypoints.py` contains pure guard and archive checks; Profile A L1-L3 and covered L4 nodes; a Profile B enable-success node; and the L5 deploy/rollback response matrix. Profile B nodes execute the real read-only SQLAlchemy backend/gateway schema preflight where the selected entrypoint includes it. Every Docker call is answered only by the strict static adapter. Synthetic OCI/Docker-save archives pass through the unchanged image-provenance validator. The synthetic egress evidence is explicitly `R1-SYNTHETIC-TEST-ONLY`; it is not company approval or egress acceptance.
- L5 nodes cover successful `load-images`/`deploy`, standalone `ubuntu-validate.sh` through all runtime checks, and full rollback through previous-package validation, `down`, nested deploy/load/up, status, runtime validation, and the empty-database probe. Rollback barriers verify that nested deploy/status/validate preserve the parent marker and lock until outer completion. Negative nodes cover standalone first-load failure, top-level deploy-up failure, previous Manifest/JAR digest rejection before kill-switch or `down`, and the existing rollback failure points at kill-switch, `down`, nested deploy load/up, nested status, and nested validation. Failure nodes check retained markers and lock release. All Docker behavior remains synthetic, host TLS checks use loopback-only package certificates, and local PASS does not establish live Docker, Linux/MySQL field acceptance, company egress, deployment, or release acceptance.
- Each Profile B L4/L5 matrix node must run alone in a fresh disposable Linux container. Its synthetic package `.env` contains the two proof-bound host database URLs and is written only beneath root-owned mode-0700 `/run/fe01220-r1-packages`; do not copy it into `/evidence` or print it. Evidence records only redacted Docker command traces and fixed result labels. Destroy the container after each node; never clear or reuse a retained product marker.
- `test_fe01220_mysql_recovery.py` contains Profile B cases M2 and M3a–M3e. M1 keeps the nodeid `test_fe01220_control.py::test_mysql84_versioned_control_concurrency_asset`; its migration-seed assertion belongs to the test-fixture hash set.
- `docker_adapter.py` is a test-only executable. It accepts only the next exact or regular-expression argv vector from a protected plan, records a redacted trace, and returns a fixed denial for every other command. It never executes or forwards a command to Docker.
- `guard.py` fails closed unless all explicit profile, Linux, root, mount, proof, hash, and opt-in checks pass.
- `source_sha256.json` binds 99 product inputs to exact Git blob bytes from the fixed product commit. The proof's `source_hashes` must equal the manifest map; the 8 `fixture_hashes` entries include exactly the three tests (M1, Linux entrypoints, and MySQL recovery), this README, and the fixture Python files. M1 is classified as a fixture instead of claiming unchanged product bytes. The manifest is bound separately to avoid a self-referential hash. The final runnable `/source` tree must be a byte-preserving Git-object export of the committed R1 harness revision, so it includes the tests and fixtures as well as the product tree. The product-only Git-object tar currently recorded under ignored `evidence/fe01220-r1/` verifies the source-input hashes; it is not a complete runnable R1 tree. Do not prepare `/source` from a Windows worktree or normalize line endings: with `core.autocrlf=true`, even `git archive` can produce CRLF bytes that fail this manifest. The input verification report classifies worktree differences as CRLF-only or content drift and compares every archive member directly with its fixed Git blob.

## Proof and container requirements

The launcher supplies a root-owned, read-only regular JSON file at `/proof/inspect.json`. It must be generated from verified host-side Docker inspect results and include exactly the fields validated by `validate_proof_document`: schema `fe01220-r1-isolation-proof-v1`, profile, run and container identity, hostname, immutable image ID and digest, frozen source commit, both hash maps, source-manifest SHA-256, UTC observation time, network and mount evidence, the host-inspect verification flag, and `mysql_target`. Profile A requires `mysql_target=null`. Profile B requires a structured target containing the MySQL container ID, immutable image ID and digest, `@@server_uuid`, internal network ID, run ID, alias `fe01220-mysql`, port `3306`, and the sorted nine-schema allowlist.

Both profiles require a private PID namespace, Docker `HostConfig.Init=true`, no published ports, `Privileged=false`, no added capabilities by default (except the explicit Profile B policy above), and exactly three unique mounts: `/source` and `/proof` read-only, `/evidence` writable. The source, proof, and evidence host paths must be distinct absolute paths. Never mount the Docker socket, `/`, `/run`, or `/var/lib`. The container ID must match its runtime hostname prefix. The init requirement is the orphan-reaper policy: after a controlled child is terminated, PID 1 must reap it within the five-second bounded cleanup window; an unreaped zombie blocks the case.

Profile A has `network_mode=none`, no networks, and no MySQL target or refused endpoint. It is for Linux entrypoint tests that do not need a database. Profile B has exactly one verified internal network, the proof-bound MySQL target at `fe01220-mysql:3306`, and the fixed refused endpoint `fe01220-refused:3306`. It is for disposable MySQL cases; it has no published ports or external network route. The refused endpoint is used only for injected connection-failure cases.

Required in-container mount variables are exact and have no defaults:

```text
FE01220_R1_OPT_IN=1
FE01220_R1_PROFILE=A or B
FE01220_R1_SOURCE_ROOT=/source
FE01220_R1_EVIDENCE_DIR=/evidence
FE01220_R1_ISOLATION_PROOF=/proof/inspect.json
```

Profile B additionally requires both `RUN_FE01220_MYSQL=1` and `FE01220_MYSQL_DISPOSABLE=1`. Supply separate, dedicated `mysql+pymysql` URLs for `FE01220_R1_MYSQL_URL_M2`, `FE01220_R1_MYSQL_URL_M3A`, `FE01220_R1_MYSQL_URL_M3B`, `FE01220_R1_MYSQL_URL_M3C`, `FE01220_R1_MYSQL_URL_M3D`, and `FE01220_R1_MYSQL_URL_M3E`; also provide unchanged M1 `FE01220_MYSQL_URL` and the backend/gateway preflight URLs. Every URL must use `fe01220-mysql:3306`, a distinct role-prefixed schema in the proof allowlist, and a unique schema user. Only no query options or `charset=utf8mb4` are allowed; socket, failover, host/port overrides, and other connection redirection options fail closed. The two preflight schemas must already be at backend Alembic head `20260913_0023` and gateway head `0003_fe01221_event_contract`; they are not cleaned up by M1 or the case fixtures. Do not put these URLs or passwords in evidence or logs.

Every Profile B pytest invocation that can run MySQL tests, including M1, must load `fixtures.fe01220_isolated.profile_b_gate` with `-p`. From `/source/backend`, include `PYTHONPATH=tests` so pytest can import the plugin; for example, the unchanged M1 node is invoked as `PYTHONPATH=tests python -m pytest -p fixtures.fe01220_isolated.profile_b_gate tests/test_fe01220_control.py::test_mysql84_versioned_control_concurrency_asset`. Before test execution the plugin validates all nine URLs, then opens read-only connections and checks their schema, server UUID, server port, and MySQL 8.4 version against the proof. A bad URL prevents all target probes. M2/M3 fixtures repeat the URL checks and verify the actual Alembic connection's identity before its first migration statement. Do not run these Profile B commands from the Windows worktree.

Each M2/M3 context validates its pre-created exclusive schema is empty, verifies MySQL 8.4 and Alembic head `20260913_0023`, binds `APP_DATABASE_URL` to the proof-checked case URL, clears `get_settings()` before and after migration, confirms the effective settings URL, verifies `@@server_uuid`, `DATABASE()`, and `@@port` on Alembic's actual connection before DDL, then runs one case. Teardown checks quiescence and re-verifies identity on the same connection used for table drops. If any worker or DB connection remains active, cleanup fails, writes a pending-cleanup record, skips schema DDL, and stops the test group for outer container cleanup. Runs must be serial; pytest-xdist is rejected. Do not point these variables at shared, company, or non-disposable databases.

## Case intent and time bounds

| Case | Intended check | Bounded behavior |
| --- | --- | --- |
| L1 | Real control wrapper lock contention, fd 9 inheritance, competitor rejection, and lock reacquisition; Docker commands are stubbed. | `status` production deadline 15 s plus 5 s cleanup; barrier 12 s; competitor 5 s. |
| L2 | Actual trusted-reader helper rejects hardlinks, symlinks, and an untrusted ancestor, and preserves the opened inode across path replacement. | In-process filesystem checks only. |
| L3 | Marker creation before apply, failure-result update, malformed/residual handling, read-only status, exact parent/Python interruption, and retry refusal. | Each marker-writing or malformed-marker node gets its own fresh Profile A container. For the process-interruption node, set `FE01220_R1_L3_TARGET=bash-term` or `python-kill` and run only that node. Immediately after the target signal and before waiting, barrier release, or cleanup, the harness writes raw marker bytes plus parsed state, the complete pre-signal descendant inventory, post-signal snapshots for every inventoried PID generation, lock holders, and a timestamp to `/evidence`. Signalable owned identities remain a separate list from the observation ledger; an unowned child is never signaled, remains a cleanup blocker even if the owner-tree rescan loses it, and requires outer exact-container cleanup. Missing/malformed markers remain explicit observations. TERM is bounded to 5 s before exact-PID KILL; PID 1 reaping is bounded to 5 s. No process-group or global kill is permitted. Destroy each container after its case; never clear or reuse its marker. |
| L4 | Profile A covers fail-first enable preflight, unknown worker identity, disable health-independence, and the separately opted-in status timeout. Profile B success uses actual host-schema SQLAlchemy reads, then a fixed Docker response plan for admin preflight, worker recreation/identity, and fence apply. | The control operation and host preflight remain bounded by the production scripts; status timeout is a separate opt-in (`FE01220_R1_L4_TIMEOUT=1`). Synthetic egress evidence carries no company approval. Local harness PASS is not Profile B/company acceptance. |
| L5 | Synthetic current/previous packages include valid JAR checksum manifests and six content-addressed OCI/Docker-save archives. The real `ubuntu-deploy.sh`, `rollback.sh`, and `ubuntu-validate.sh` paths are driven by exact static Docker responses; host health checks use loopback-only TLS listeners. Nodes cover standalone full validation, full rollback success with parent-guard barriers, previous Manifest/JAR digest rejection before `down`, standalone load failure, deploy-up failure, the existing successful deploy/load paths, and the existing rollback failure matrix. | Each matrix node runs alone in a fresh Profile B container. L5 test assets still require their separately authorized isolated run; collection or pure/static checks do not execute them. Synthetic Docker and egress responses do not establish live Docker, MySQL/company acceptance, deployment, or release acceptance. |
| M1 | Existing unchanged MySQL 8.4 control/concurrency asset. | Existing task bounds apply. |
| M2 | Actual server COMMIT succeeds, client return boundary raises, writer engine is disposed, and a fresh connection confirms false; stale-owner recovery preserves the changed owner. | CLI engine uses pool timeout 2 s, connect timeout 3 s, read/write timeout 5 s, and MySQL lock-wait 2 s. |
| M3a | Writer connection is redirected to the proof-bound refused endpoint before commit. | Evidence requires exactly the expected PyMySQL `OperationalError(2003)` and an underlying `ECONNREFUSED` cause at factory 1. Timeout, authentication failure, generic CLI error, or missing driver evidence does not count as refused. Connect timeout 3 s. |
| M3b | A second SQLAlchemy connection holds the control-row lock; the writer reaches the SQL barrier and records MySQL 1205. | Database lock wait 2 s, with a 5 s cleanup margin (7 s total case deadline). |
| M3c | Commit raises before sending COMMIT; a fresh connection confirms true. | Same bounded engine timeouts as M2. |
| M3d | A database lock barrier is installed before fresh post-commit verification; 1205 leaves the primary result `CONTROL_COMMIT_UNKNOWN`. | Database lock wait 2 s, with a 5 s cleanup margin (7 s total case deadline). No sleep is used as the barrier. |
| M3e | Only the verification connection is redirected to the proof-bound refused endpoint; the result remains unknown. | The first factory must connect and commit; the second factory must produce the expected PyMySQL refusal plus underlying `ECONNREFUSED`. Timeout, authentication failure, generic CLI error, or the wrong factory sequence does not count. Connect timeout 3 s. |

The production wrapper has a 180 s control-operation deadline. Long-running validation commands with an 1800 s cap are not part of the default/current authorized checks.

## Safe local checks

The present implementation authorization permits only syntax/import checks, collection, and pure guard/logic tests. Keep all test artifacts under ignored repository `evidence/`; do not install packages. Set `FE01220_R1_SOURCE_ROOT` to the extracted fixed-commit Git-object tree (never the developer worktree). From `backend/`, for example:

```powershell
$run = [guid]::NewGuid().ToString("N")
$evidence = "..\evidence\fe01220-r1\local-$run"
New-Item -ItemType Directory -Path $evidence | Out-Null
$env:COVERAGE_FILE = "$evidence\.coverage"
$env:PYTHONPYCACHEPREFIX = "$evidence\pycache"
$env:FE01220_R1_SOURCE_ROOT = "..\evidence\fe01220-r1\source-root"
python -m pytest --collect-only -q tests/test_fe01220_linux_entrypoints.py tests/test_fe01220_mysql_recovery.py -o "cache_dir=$evidence\pytest-cache" --basetemp="$evidence\pytest-temp" --junitxml="$evidence\collect.xml"
python -m pytest -q tests/test_fe01220_linux_entrypoints.py -k "guard or process_cleanup" -o "cache_dir=$evidence\pytest-cache" --basetemp="$evidence\pure-logic-temp" --junitxml="$evidence\pure-logic.xml"
python -m pytest -q tests/test_fe01220_mysql_recovery.py -k test_r1 -o "cache_dir=$evidence\pytest-cache" --basetemp="$evidence\mysql-guard-temp" --junitxml="$evidence\mysql-guard.xml"
```

These commands do not set the Linux or MySQL opt-ins. Do not run the L1–L5 or M1–M3 integration cases in this Windows worktree. Later isolated execution requires its own PM authorization, an independently checked proof, fixed dependencies, and a disposable Linux container/database window. Static/guard PASS does not establish Linux, Docker, MySQL, company-environment, or release acceptance.

For a future Profile B collection check from `/source/backend`, use the plugin import path explicitly. Collection mode returns before URL probing or database connections:

```sh
PYTHONPATH=tests python -m pytest --collect-only -p fixtures.fe01220_isolated.profile_b_gate \
  tests/test_fe01220_linux_entrypoints.py tests/test_fe01220_mysql_recovery.py \
  tests/test_fe01220_control.py::test_mysql84_versioned_control_concurrency_asset
```
