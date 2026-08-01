# Phase 2 application runtime

This package provides the controlled Ubuntu 24.04 runtime for Phase 2 and the
previous INT-001/INT-002 capabilities: MySQL 8.4, FastAPI API, a single
long-running Feishu sync worker, Proxmox read-only status gates, and the
Guacamole launch/session boundary.
It does not contain real Feishu credentials, hospital data, VPN configuration,
Guacamole assets or a frontend. The worker uses the existing sync service and
keeps the last successful local cache when the source is unavailable.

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
`app-mysql84-data` volume is preserved. Per D-030, real Feishu OAuth login is
deferred; controlled Base synchronization remains in scope and is `PENDING`
until the controlled values and network evidence are supplied. Proxmox and
Guacamole real-provider checks remain `FOLLOW_UP` until their controlled
environment evidence is collected.

Rollback is intentionally explicit and destructive to schema state:

```bash
ROLLBACK_TARGET=20260801_0007 bash deploy/app-runtime/scripts/ubuntu-deploy.sh rollback
```

Take a controlled database backup and obtain project-manager approval before a
downgrade. Stopping services alone does not delete data.
