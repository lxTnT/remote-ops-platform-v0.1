# FE-012-20 R1 isolated validation assets

These assets belong to the PM-authorized, local-only R1 implementation for frozen source `6c8b93742ebac97f3dd01ed4f1fea7b5cac965f4`. The approved task book is v1.2 (SHA-256 `D89B875DD20F6A0CEDE317A92662F9DAB944C2D0A3286AD206C8E340F3F5BF5E`); its design review passed. This README describes the eventual isolated Linux/MySQL run contract. It does not authorize a run, Docker launch, database connection, company-host action, deployment, or acceptance.

## Assets and coverage

- `test_fe01220_linux_entrypoints.py` contains pure guard checks and Profile A cases for L1, L2, L3, plus one L4 fail-first enable node. The broader L4 matrix remains `HARNESS_BLOCKED`: successful Profile B enable, disable health-independence, worker-identity-unknown, and deadline cases are not implemented. Its L5 assertion proves only that the command adapter has no real-command fallback. Full L5 remains `HARNESS_BLOCKED`: the complete `ubuntu-validate` and nested rollback response matrix has not been built or reviewed.
- `test_fe01220_mysql_recovery.py` contains Profile B cases M2 and M3a–M3e. M1 remains the unchanged `test_fe01220_control.py::test_mysql84_versioned_control_concurrency_asset`.
- `docker_adapter.py` is a test-only executable. It accepts only the next exact or regular-expression argv vector from a protected plan, records a redacted trace, and returns a fixed denial for every other command. It never executes or forwards a command to Docker.
- `guard.py` fails closed unless all explicit profile, Linux, root, mount, proof, hash, and opt-in checks pass.
- `source_sha256.json` binds the exact source input bytes and source commit. The launcher must provide its SHA-256 in the proof. The proof's `source_hashes` must equal the manifest map; `fixture_hashes` must include exactly the two tests, this README, and the fixture Python files. The manifest is bound separately to avoid a self-referential hash. Preserve these raw checkout bytes when preparing `/source`; do not normalize line endings or silently substitute a Git export if its byte hashes differ.

## Proof and container requirements

The launcher supplies a root-owned, read-only regular JSON file at `/proof/inspect.json`. It must be generated from verified host-side Docker inspect results and include exactly the fields validated by `validate_proof_document`: schema `fe01220-r1-isolation-proof-v1`, profile, run and container identity, hostname, immutable image ID and digest, frozen source commit, both hash maps, source-manifest SHA-256, UTC observation time, network and mount evidence, and the host-inspect verification flag.

Both profiles require a private PID namespace, Docker `HostConfig.Init=true`, no published ports, `Privileged=false`, no added capabilities, and exactly three unique mounts: `/source` and `/proof` read-only, `/evidence` writable. The source, proof, and evidence host paths must be distinct absolute paths. Never mount the Docker socket, `/`, `/run`, or `/var/lib`. The container ID must match its runtime hostname prefix. The init requirement is the orphan-reaper policy: after a controlled child is terminated, PID 1 must reap it within the five-second bounded cleanup window; an unreaped zombie blocks the case.

Profile A has `network_mode=none`, no networks, and no refused endpoint. It is for Linux entrypoint tests that do not need a database. Profile B has exactly one verified internal network and the fixed refused endpoint name `fe01220-refused` with a verified port. It is for disposable MySQL cases; it has no published ports or external network route. The proof endpoint is used only for the injected connection-failure cases.

Required in-container mount variables are exact and have no defaults:

```text
FE01220_R1_OPT_IN=1
FE01220_R1_PROFILE=A or B
FE01220_R1_SOURCE_ROOT=/source
FE01220_R1_EVIDENCE_DIR=/evidence
FE01220_R1_ISOLATION_PROOF=/proof/inspect.json
```

Profile B additionally requires both `RUN_FE01220_MYSQL=1` and `FE01220_MYSQL_DISPOSABLE=1`. Supply separate, dedicated URLs for `FE01220_R1_MYSQL_URL_M2`, `FE01220_R1_MYSQL_URL_M3A`, `FE01220_R1_MYSQL_URL_M3B`, `FE01220_R1_MYSQL_URL_M3C`, `FE01220_R1_MYSQL_URL_M3D`, and `FE01220_R1_MYSQL_URL_M3E`; also provide the unchanged M1 `FE01220_MYSQL_URL`, `FE01220_R1_BACKEND_PREFLIGHT_URL`, and `FE01220_R1_GATEWAY_PREFLIGHT_URL`. Every schema must be distinct, initially empty, disposable, and use a unique schema user. The tests skip unless every peer URL is supplied, and fail if hosts/schemas or usernames are reused. Do not put these URLs in evidence or logs.

Each M2/M3 context validates its pre-created exclusive schema is empty, verifies MySQL 8.4 and Alembic head `20260913_0023`, applies that revision, runs one case, and drops only the tables it created on exit. Runs must be serial; pytest-xdist is rejected. Do not point these variables at shared, company, or non-disposable databases.

## Case intent and time bounds

| Case | Intended check | Bounded behavior |
| --- | --- | --- |
| L1 | Real control wrapper lock contention, fd 9 inheritance, competitor rejection, and lock reacquisition; Docker commands are stubbed. | `status` production deadline 15 s plus 5 s cleanup; barrier 12 s; competitor 5 s. |
| L2 | Actual trusted-reader helper rejects hardlinks, symlinks, and an untrusted ancestor, and preserves the opened inode across path replacement. | In-process filesystem checks only. |
| L3 | Marker creation before apply, failure-result update, malformed/residual handling, read-only status, exact parent/Python interruption, and retry refusal. | Each marker-writing or malformed-marker node gets its own fresh Profile A container. For the process-interruption node, set `FE01220_R1_L3_TARGET=bash-term` or `python-kill` and run only that node. TERM is bounded to 5 s before exact-PID KILL; PID 1 reaping is bounded to 5 s. No process-group or global kill is permitted. Destroy each container after its case; never clear or reuse its marker. |
| L4 | One Profile A node proves real `enable` fails at the real fail-first preflight before worker recreate/apply; Docker commands are stubbed. The broader L4 matrix is `HARNESS_BLOCKED`. | This node uses missing synthetic host-schema inputs and is bounded by the wrapper's 180 s operation deadline plus 5 s cleanup (185 s total). The frozen wrapper passes a nominal 300 s preflight cap to `run_external`, but its overall 180 s deadline clamps that call. Profile B successful enable, disable health-independence, worker-identity-unknown, and deadline cases are not implemented. |
| L5 | Current guard checks deny unlisted Docker commands and prove there is no adapter fallback. | Full positive validate/rollback matrix remains `HARNESS_BLOCKED`; no acceptance result is inferred. |
| M1 | Existing unchanged MySQL 8.4 control/concurrency asset. | Existing task bounds apply. |
| M2 | Actual server COMMIT succeeds, client return boundary raises, writer engine is disposed, and a fresh connection confirms false; stale-owner recovery preserves the changed owner. | CLI engine uses pool timeout 2 s, connect timeout 3 s, read/write timeout 5 s, and MySQL lock-wait 2 s. |
| M3a | Writer connection is redirected to the proof-bound refused endpoint before commit. | Connect timeout 3 s. |
| M3b | A second SQLAlchemy connection holds the control-row lock; the writer reaches the SQL barrier and records MySQL 1205. | Database lock wait 2 s, with a 5 s cleanup margin (7 s total case deadline). |
| M3c | Commit raises before sending COMMIT; a fresh connection confirms true. | Same bounded engine timeouts as M2. |
| M3d | A database lock barrier is installed before fresh post-commit verification; 1205 leaves the primary result `CONTROL_COMMIT_UNKNOWN`. | Database lock wait 2 s, with a 5 s cleanup margin (7 s total case deadline). No sleep is used as the barrier. |
| M3e | Only the verification connection is redirected to the proof-bound refused endpoint; the result remains unknown. | Connect timeout 3 s. |

The production wrapper has a 180 s control-operation deadline. Long-running validation commands with an 1800 s cap are not part of the default/current authorized checks.

## Safe local checks

The present implementation authorization permits only syntax/import checks, collection, and pure guard tests. Keep all test artifacts under ignored repository `evidence/`; do not install packages. From `backend/`, for example:

```powershell
$env:COVERAGE_FILE = "..\evidence\fe01220-r1\.coverage"
$env:PYTHONPYCACHEPREFIX = "..\evidence\fe01220-r1\pycache"
python -m pytest --collect-only -q tests/test_fe01220_linux_entrypoints.py tests/test_fe01220_mysql_recovery.py -o "cache_dir=..\evidence\fe01220-r1\pytest-cache" --basetemp="..\evidence\fe01220-r1\pytest-temp" --junitxml="..\evidence\fe01220-r1\collect.xml"
python -m pytest -q tests/test_fe01220_linux_entrypoints.py -k guard -o "cache_dir=..\evidence\fe01220-r1\pytest-cache" --basetemp="..\evidence\fe01220-r1\guard-temp" --junitxml="..\evidence\fe01220-r1\guard.xml"
```

These commands do not set the Linux or MySQL opt-ins. Do not run the L1–L4 or M1–M3 tests in this Windows worktree. Later isolated execution requires its own PM authorization, an independently checked proof, fixed dependencies, and a disposable Linux container/database window. Static/guard PASS does not establish Linux, Docker, MySQL, company-environment, or release acceptance.
