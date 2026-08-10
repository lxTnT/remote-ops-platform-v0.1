# Phase 2 application runtime

This package provides the controlled Ubuntu 24.04 runtime for Phase 2 and the
previous INT-001/INT-002 capabilities: MySQL 8.4, FastAPI API, a single
long-running Feishu sync worker, Proxmox read-only status gates, and the
Guacamole launch/session boundary.
It does not contain real Feishu credentials, hospital data, VPN configuration,
Guacamole assets or a frontend. The worker uses the existing sync service and
keeps the last successful local cache when the source is unavailable.

## Guacamole gateway boundary

The application does not call the Guacamole administration API. When both
`APP_GUACAMOLE_GATEWAY_URL` and `APP_GUACAMOLE_GATEWAY_KEY` are configured, the
API calls one fixed HTTPS endpoint, `/v1/launches`, with `POST` and a narrow
JSON contract:

```json
{
  "connection_id": "<configured-connection-id>",
  "lease_id": "<lease-uuid>",
  "launch_reference": "remote-launch:<intent-uuid>",
  "expires_at": "<utc-iso8601>"
}
```

The gateway must return exactly `{"launch_reference":"<same-reference>"}`.
It is responsible for mapping the configured connection to the already
deployed Guacamole workspace and for calling the authenticated connect and
disconnect event endpoints. The API does not accept caller-selected URLs or
methods, expose Guacamole tokens, or proxy the Guacamole console. A missing
gateway configuration keeps the default provider fail-closed.

The gateway is a separate controlled component and is not provided by the P0
Guacamole Compose project. It must be reviewed and deployed by the company
infrastructure owner before P2-003 field validation.

For a private gateway certificate, set
`GUACAMOLE_GATEWAY_CA_CERT_HOST_PATH` to a protected host-side CA bundle. The
API reads the read-only mount at
`/run/secrets/guacamole-gateway-ca-bundle.crt`; the sync worker does not receive
this mount.

## Proxmox CA injection

The API container reads the Proxmox CA bundle from the fixed container path
`/run/secrets/proxmox-ca-bundle.crt`. The Compose file mounts the host-side
path from `PROXMOX_CA_CERT_HOST_PATH` read-only. The default path is the Ubuntu
system bundle (`/etc/ssl/certs/ca-certificates.crt`), which is suitable only
when the controlled PVE CA has been installed into that bundle through the
company's approved certificate procedure. Alternatively, set
`PROXMOX_CA_CERT_HOST_PATH` to a protected, host-local bundle that contains the
PVE CA. Only the path belongs in `.env`; never paste PEM content, a private key,
or a real CA into this package, Git, or the image.

The sync worker does not use Proxmox and does not receive this mount. A missing
or invalid CA fails closed when a configured Proxmox refresh is attempted; the
provider never falls back to disabled certificate verification. If Proxmox is
not configured, ordinary application startup remains available.

## Company Ubuntu execution

Copy the outer delivery ZIP to the company work machine, verify its outer
SHA-256, then extract it into a new version directory. Copy a controlled `.env`
from `deploy/app-runtime/.env.example`, replace placeholders in the protected
file only, and run:

```bash
chmod 600 .env
bash deploy/app-runtime/scripts/ubuntu-deploy.sh preflight
bash deploy/app-runtime/scripts/ubuntu-deploy.sh deploy
bash deploy/app-runtime/scripts/ubuntu-deploy.sh validate
bash deploy/app-runtime/scripts/ubuntu-deploy.sh status
```

Do not run `docker pull`, `docker build`, or install Python/Node on Ubuntu.
The package imports its `linux/amd64` image TARs. Do not run `down -v`; the
`app-mysql84-data` volume is preserved. Per D-031, local account login is the
initial authentication path; real Feishu OAuth and domain login are deferred.
Controlled Base synchronization remains in scope and is `PENDING`
until the controlled values and network evidence are supplied. Proxmox and
Guacamole real-provider checks remain `FOLLOW_UP` until their controlled
environment evidence is collected.

After the first successful deployment and migration, create the first admin
only once on an empty database. A human must run this from a company Ubuntu
terminal with a real TTY on both stdin and stdout. The host script fails closed
before Compose for pipes, redirects, CI jobs, or AI/automation executors;
automation may only run preflight or display the instruction and must not
receive or enter the password:

```bash
bash deploy/app-runtime/scripts/ubuntu-deploy.sh bootstrap-admin
```

The script explicitly allocates an interactive TTY for `docker compose exec`.
The command prompts for the password twice and never accepts or stores it in a
command-line argument, environment variable, `.env`, shell history, Git,
ordinary logs, or returned evidence. If the database already has users, do not
delete the database/volume or repeat bootstrap. Return only redacted
`RESULT`/`REASON` diagnostics. The first login must change the temporary
password.

Rollback is intentionally explicit and destructive to schema state:

```bash
ROLLBACK_TARGET=20260801_0007 bash deploy/app-runtime/scripts/ubuntu-deploy.sh rollback
```

Take a controlled database backup and obtain project-manager approval before a
downgrade. Stopping services alone does not delete data.
