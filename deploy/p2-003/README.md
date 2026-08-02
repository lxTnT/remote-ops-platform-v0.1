# P2-003D controlled runtime (temporary pre-freeze implementation)

This directory is the **pre-freeze** implementation of the P2-003 runtime. It is
not an approved company delivery package yet. Do not copy it to the company
Ubuntu host until the final single ZIP is generated from a frozen commit.

## Runtime boundaries

- `app-mysql` and `gateway-db` are separate MySQL 8.4 databases.
- `guac-db` is a separate MySQL 8.0 compatibility database for Guacamole 1.6.0;
  it is not the V1 business database.
- API, sync-worker and revoke-worker use only their explicitly declared secrets.
- Gateway and gateway-worker use the three distinct direction keys:
  launch/revoke (`gateway_key`), control (`control_key`) and lifecycle events
  (`event_key`).
- Gateway joins only the controlled `remote-ops-control` plane and its private
  `gateway-db` data plane; it never joins `guac-backend`, `rdp-egress`, or any
  Guacamole backend network. This realization is tracked by ADR-0035.
- Guacamole and guacd have no published host ports except the loopback-only
  operator port for the web application; database and guacd ports are internal.
- `GATEWAY_HANDOFF_ALLOWED_PATHS=[]` is the default fail-closed value. A real
  path may be entered only after P2-003B production extension evidence freezes it.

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

P2-003C still uses `DeferredGuacamoleAdapter` and P2-003B currently contains a
source-only POC. Therefore this temporary runtime can prove Compose, secret,
network, migration and worker boundaries, but it cannot be called a real browser
handoff until the production extension/adapter and company evidence are complete.
