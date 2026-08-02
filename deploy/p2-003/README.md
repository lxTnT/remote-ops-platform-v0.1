# P2-003 controlled runtime (frozen delivery candidate)

This directory is the source tree included in the single P2-003 delivery
candidate. The ZIP is bound to one frozen Git commit and passes local package
checks; it is not evidence of company acceptance. Transfer and execute it only
through `docs/delivery/P2-003-DELIVERY-TO-COMPANY.md`.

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
  Guacamole backend network. This realization is frozen by accepted ADR-0035 and
  remains subject to company runtime verification.
- Guacamole and guacd have no published host ports except the loopback-only
  operator port for the web application; database and guacd ports are internal.
- `GATEWAY_HANDOFF_ALLOWED_PATHS=[]` is the default fail-closed value. The company
  `.env` may set only the approved `/guacamole/` path after the extension JAR,
  reverse-proxy route and browser evidence are reviewed.
- `guac-extension-control` is an internal network containing only Gateway and
  Guacamole. The extension key, Gateway CA and connection catalog are mounted
  read-only only into those two services.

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
