# P2-003 controlled runtime

This directory contains the repaired implementation after the previous company
execution exposed runtime defects. The previous ZIP and any company-side
temporary Compose edits are invalid evidence. ADR-0038/D-038 is accepted and
local gates have passed. The project manager freezes a commit and generates the
single final ZIP only after the release checklist is complete; this README is
the runtime reference included in that package.

## Runtime boundaries

- `app-mysql` and `gateway-db` are separate MySQL 8.4 databases.
- `guac-db` is a separate MySQL 8.0 compatibility database for Guacamole 1.6.0;
  it is not the V1 business database.
- API, sync-worker and revoke-worker use only their explicitly declared secrets.
  The revoke-worker receives the read-only Proxmox API token and CA bundle needed
  by its expiry/release finalization path; it does not receive API/control/event
  secrets or any write-capable Proxmox credential.
- `frontend` is a static-only Vue image. It has no Secret and joins only the
  single-member `frontend-ingress` network; the host Nginx `/` location is its
  only supported browser entry. `FRONTEND_IMAGE` is built and pinned together
  with API/Gateway on the personal build host.
- Gateway and gateway-worker use the three distinct direction keys:
  launch/revoke (`gateway_key`), control (`control_key`) and lifecycle events
  (`event_key`).
- Gateway joins the controlled `remote-ops-control` plane, its private
  `gateway-db` data plane and its dedicated `gateway-ingress` host-entry network;
  it never joins `operator-ingress`, `guac-backend`, `rdp-egress`, or any
  Guacamole backend network. API similarly uses a dedicated `api-ingress` network and
  the separate controlled `proxmox-egress` network; only API and revoke-worker may
  join the latter.
  These ingress networks (API, Gateway and Guacamole operator) are single-service,
  non-internal Docker bridges solely
  to make loopback-only host publishing observable. Their bridge options disable
  IP masquerading and ICC, but non-internal Docker networks are not automatically
  no-egress boundaries; company host firewall/DOCKER-USER evidence is still required.
  The design is proposed in ADR-0038 and remains subject to company runtime verification.
- `feishu-egress`, `rdp-egress` and `proxmox-egress` are separate non-internal bridge
  networks with masquerading enabled and ICC disabled; `feishu-egress` and `rdp-egress`
  have exactly one functional member (`sync-worker` and `guacd`), while
  `proxmox-egress` has exactly two (`api` and `revoke-worker`). Docker membership is not the
  Proxmox/Feishu/RDP target allowlist, so company IT/host firewall evidence is mandatory.
- Guacamole and guacd have no published host ports except the loopback-only
  operator port for the web application; database and guacd ports are internal.
- The frontend host port is loopback-only (`FRONTEND_BIND_PORT`, default 8088).
  It is not a browser-facing port; browser access must use the selected Nginx
  origin.  The current company baseline is HTTP until internal DNS and a
  browser-trusted certificate are approved; the HTTPS template remains
  available for the later migration.
- `GATEWAY_HANDOFF_ALLOWED_PATHS=[]` is the default fail-closed value. The company
  `.env` may set only the approved `/guacamole/` path after the extension JAR,
  reverse-proxy route and browser evidence are reviewed.
- `guac-extension-control` is an internal network containing only Gateway and
  Guacamole. The extension key, Gateway CA and connection catalog are mounted
  read-only only into those two services.
- `gateway-migrate` receives the minimum database and direction Secret set required
  by the Gateway image entrypoint and waits for a healthy Gateway database. The
  one-shot `guac-schema` service uses `network_mode: none`, initializes its named
  volume deterministically and is consumed read-only by `guac-db-init`; no manual
  Compose edits are allowed.

## Controlled inputs

1. Copy `.env.example` to `.env` on the execution host.
   `API_IMAGE` and `GATEWAY_IMAGE` are already bound by the package builder to
   the same frozen ImageTag recorded in the offline Manifest. Do not edit these
   values and do not create manual Docker tags.
2. Create the secret and certificate files named by `.env`; never put their
   contents in Git or send them back to the development workstation.
3. Place the approved, version-bound Guacamole extension JAR at the controlled
   path and set its SHA-256 in `.env`.
4. Import the offline image TARs produced on the independent Docker build host.

### Docker 29+ offline archive contract

The builder saves each business image by immutable Image ID and records the
final RepoTag in the archive before writing `MANIFEST.json`. A supported Docker
29+ archive contains both a single-image `manifest.json` and an OCI
`index.json`; the root OCI descriptor, config blob, layer blobs and their
digests must remain one complete graph. For the Docker 29.7.2 archive shape
used by the local regression, the root descriptor digest is the Manifest image
ID; the config descriptor digest is a separate blob identity and must match
`manifest.json` `Config`, not be substituted for the root image ID. `load-images` loads these archives
directly and validates the final tag, Image ID, `linux/amd64`, revision,
build mode and archive SHA. No manual `docker tag`, pull or build is allowed.
Before staging or building, the Windows builder rejects an existing final API,
Gateway, or optional Frontend tag; it repeats absent/unchanged checks directly
before publication. The builder lock is keyed by the normalized absolute output
directory, so different ImageTag values targeting one directory serialize while
unrelated output directories can proceed in parallel. It covers cooperating
builders only; Docker CLI has no cross-command CAS, so direct external tag/rm
races are detected by those checks where observable, but no stronger atomic
no-clobber guarantee is claimed. Failure cleanup removes only tags and
directories owned by the current transaction and never re-tags an older image.
The requested output path and every existing ancestor must be free of junctions,
symlinks, and other reparse points; the builder fails closed instead of resolving
an alias to a different lock key. Staging and backup directories are created
under the output parent with an exact transaction owner marker and recursive
reparse guard. Staging image tags are removed only when their current immutable
Image ID still equals the ID captured after this transaction's build; an external
replacement, disappearance, or removal failure is `BLOCKED`.
Offline rebase `docker create` output is recorded as an immutable full
container ID; start, exec, cp, commit and rm use that ID, while the generated
name is only a create-time collision guard. If the ID cannot be recorded or rm
fails, the transaction is `BLOCKED` and no same-name replacement is touched.
In loaded mode, a custom image must expose the final RepoTag; a developer
daemon may retain at most one exact source alias in the form
`remote-ops/<component>:source-<full-lowercase-40-character-source-commit>`.
Any cross-component, same-suffix wrong-prefix, or other alias (including an old
release tag) is rejected. A clean company daemon has only the final package tag
after load.

The rewriter intentionally rejects a legacy `manifest.json`-only archive.
Such an archive is not silently accepted as a successful export; rebuild it
with the Docker 29+ OCI archive contract before transferring the package.
Docker may emit an untouched single-platform official image with a direct OCI
image-manifest descriptor in `index.json`; the loaded validator accepts that
form only when its complete config/layer graph and final reference validate.
Business-image rewrites still require the indexed Docker 29+ form above.

The real archive regression covers the default eight-image FE-012 set (API,
Gateway, Frontend, MySQL 8.4/8.0, Guacamole, guacd and nginx). Set
`REMOTE_OPS_TEST_INCLUDE_FRONTEND=0` only for the historical six-image P2-003
compatibility path. Every archive is graph-validated; business archives are
loaded one at a time. Official-image native reload is an explicit opt-in
(`REMOTE_OPS_TEST_NATIVE_LOAD_OFFICIAL=1`); when it is skipped the test emits
only `PACKAGE_PENDING`/`COMPANY_PENDING`, never `GREEN_COMPLETE`. The opt-in
official path saves each target image first, creates a disposable source alias,
removes and verifies absence of the target tag, then requires the native load to
recreate the exact target RepoTag with the captured immutable image ID. Any
replacement, load, or cleanup anomaly is `BLOCKED`; teardown restores each
original target tag from its ID-checked alias before removing test-owned tags.
A local Docker resource failure is not evidence of a successful company load.
The formal FE-012 package builder requires a validated, external official native-load
sidecar before it can publish a package; without a compliant sidecar the package
remains `PACKAGE_PENDING` and the builder stops `BLOCKED`. The sidecar must bind the
eight-image set, source commit, image tag, Manifest SHA-256, image IDs, native
`docker-load` method and exact Docker `29.1.3` daemon version. After transfer, the
company execution state is determined by that sidecar together with the redacted
company report; this README does not predeclare a field-site PASS, and absent
company reporting remains `COMPANY_PENDING`.

The current browser edge uses HTTP only between the company work-machine
browser and host Nginx.  The default runtime still uses internal HTTPS between
API and Gateway. The API and Gateway certificates must be signed by the CA
mounted through read-only files.  `BROWSER_TRANSPORT_MODE`, the three browser
origins, Cookie security attributes and the selected Nginx template must agree;
the current `.env.example` uses `http` and the HTTP template.
The API and revoke-worker use the canonical `APP_PROXMOX_API_BASE_URL`,
`/run/secrets/proxmox_api_token`, `/run/secrets/proxmox_ca_bundle.crt`, and
bounded timeout/budget/freshness settings from `.env`; the provider only issues
authenticated HTTPS GET requests and fails closed for missing or invalid inputs.

## Ubuntu commands

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh preflight
bash deploy/p2-003/scripts/ubuntu-deploy.sh load-images
bash deploy/p2-003/scripts/ubuntu-deploy.sh deploy
bash deploy/p2-003/scripts/ubuntu-deploy.sh status
bash deploy/p2-003/scripts/ubuntu-deploy.sh validate
```

The script never pulls images or builds on Ubuntu. `rollback` stops/removes
containers and networks but retains named volumes.
`validate` also creates a profile-only MySQL 8.4 instance backed by tmpfs,
migrates it from empty state, proves that a valid fixture descriptor cannot
pass without business rows, and removes the disposable containers. It never
uses or mutates the persistent `app-mysql` data volume.

Create the first admin only once, from a human-operated company Ubuntu terminal
with a real TTY on both stdin and stdout:

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh bootstrap-admin
```

The host script fails closed before Compose when called through a pipe,
redirect, CI job, or AI/automation executor. The `admin-cli` service explicitly
keeps stdin and TTY open, and the password is entered twice through hidden
prompts; it is never accepted as a command-line argument or environment
variable. Automation may run `preflight` or display the instruction only; it
must not receive or enter the password. If the database already has users, do
not delete the database/volume or repeat bootstrap. Return only redacted
`RESULT`/`REASON` diagnostics.

After atomically generating or replacing the company-only connection catalog,
and only after confirming there is no active acceptance session, reload the
catalog through the pinned deployment entrypoint:

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh reload-guacamole-catalog
```

This action recreates only `guacamole` with `--pull never --no-build --no-deps`,
waits for the loopback Guacamole endpoint, and never prints catalog values.
Run it before `p2-003e-precheck` and `p2-003e-record-readiness`.

For the temporary ADR-0046 certificate exception, the catalog generator may
write `parameter.ignore-cert=true`. Readiness accepts that exact value only
when the Fixture-bound database environment is `TEST`, `DEDICATED`, and
`ENABLED`, and only while `parameter.security=nla` remains present. Missing
classification, any other value, non-test/pool environments, or unknown keys
fail closed without printing catalog values. Any catalog change still requires
reload, fresh precheck, fresh readiness gate, and a new launch.

## P2-003E controlled test fixture

`validate` verifies the runtime boundary; it does not populate this Compose
project's business database. Before the real browser/Guacamole closure, sync
the hospital master data into this project's `app-mysql`, then have an
administrator create the approved de-identified `TEST` environment, dedicated
workspace instance and test operator through the platform API or controlled
administrator interface. Do not copy rows or volumes from another Compose
project and do not insert hospital master data directly into MySQL.

Copy `p2-003e-fixture.env.example` to the company-only path configured by
`P2_003E_FIXTURE_FILE` (default `runtime/p2-003e-fixture.env`), set its mode
to `600` or an approved `640`, and then run:

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh p2-003e-precheck
bash deploy/p2-003/scripts/ubuntu-deploy.sh p2-003e-record-readiness
```

The first command is read-only and checks a synced/enabled hospital, enabled
dedicated environment, available mapped instance, completed operator password
change, controlled catalog mapping and a recent safe `RUNNING` snapshot. The
second command repeats those checks and, only on success, records a short-lived
server-side gate bound to that exact `TEST`/`DEDICATED` environment, instance
and `OPERATOR`. It never accepts browser-selected environment or user values.
Any later failed gate run invalidates the previous record. `RESULT: PASS` is a
mandatory P2-003E precondition, not proof that the subsequent browser closure
has passed.

P2-003F is the authoritative company-side sequence for this setup:
`docs/development/P2-003F-公司Ubuntu受控闭环手册.md`. It adds the required
single-member Feishu/RDP/Proxmox egress evidence, the current Nginx HTTP browser
template (with the HTTPS template retained for migration),
local-account acceptance flow, API/CLI fixture creation, cookie-only handoff
and cleanup process. Do not substitute direct database queries or an old
Compose data volume for that sequence.

## Current limitation

The production extension source and Gateway extension endpoints require
P2-003F's executable company controls before a package may be accepted. The JAR
is checksum-bound; real company CA/catalog and browser closure evidence remain
controlled inputs. Local tests prove only the contract/build. P2-003E remains
`IN_PROGRESS / PENDING_COMPANY_REVALIDATION` until the single r10 package is
validated without package edits, patched mounts, or manual image tags.
