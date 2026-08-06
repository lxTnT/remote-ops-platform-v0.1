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
- Gateway and gateway-worker use the three distinct direction keys:
  launch/revoke (`gateway_key`), control (`control_key`) and lifecycle events
  (`event_key`).
- Gateway joins the controlled `remote-ops-control` plane, its private
  `gateway-db` data plane and its dedicated `gateway-ingress` host-entry network;
  it never joins `operator-ingress`, `guac-backend`, `rdp-egress`, or any
  Guacamole backend network. API similarly uses a dedicated `api-ingress` network.
  These ingress networks (API, Gateway and Guacamole operator) are single-service,
  non-internal Docker bridges solely
  to make loopback-only host publishing observable. Their bridge options disable
  IP masquerading and ICC, but non-internal Docker networks are not automatically
  no-egress boundaries; company host firewall/DOCKER-USER evidence is still required.
  The design is proposed in ADR-0038 and remains subject to company runtime verification.
- Guacamole and guacd have no published host ports except the loopback-only
  operator port for the web application; database and guacd ports are internal.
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
2. Create the secret and certificate files named by `.env`; never put their
   contents in Git or send them back to the development workstation.
3. Place the approved, version-bound Guacamole extension JAR at the controlled
   path and set its SHA-256 in `.env`.
4. Import the offline image TARs produced on the independent Docker build host.

The default runtime uses internal HTTPS between API and Gateway. The API and
Gateway certificates must be signed by the CA mounted through read-only files.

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

## Current limitation

The production extension source and Gateway extension endpoints are included in
the frozen candidate. The JAR in the ZIP is checksum-bound; real company
CA/catalog and browser closure evidence remain controlled inputs. Therefore
local tests can prove the contract and build, but P2-003 remains `FOLLOW_UP`
until P2-003E produces 脱敏的公司 Ubuntu/Guacamole evidence.
