# P2-003F Nginx company-host ingress

This directory defines the only supported browser ingress for P2-003E and the
FE-004 product UI. It is not a public API publication mechanism. API, Gateway,
Guacamole and frontend Docker ports must remain `127.0.0.1` only.

## Inputs and their sources

| Placeholder or value | Company-side source | Where it is used | Verification / failure action |
| --- | --- | --- | --- |
| `__REMOTE_OPS_BROWSER_SERVER_NAME__` | Approved internal browser hostname or address | Nginx `server_name`; `.env` browser-origin values | It must appear in the browser certificate SAN. If it does not, stop and issue/approve the correct certificate. |
| Browser TLS cert/key | Company internal CA or approved certificate process | Nginx `ssl_certificate` and `ssl_certificate_key` | Private key mode `600` or approved `640`; browser must trust its issuer. |
| `__REMOTE_OPS_INTERNAL_CA_FILE__` | P2-003 API/Gateway internal CA file, already named by `API_TLS_CA_FILE` / `GATEWAY_TLS_CA_FILE` | Nginx upstream TLS verification | `nginx -t` and API/Gateway proxy health must pass; do not use `proxy_ssl_verify off`. |
| API/Gateway/Guacamole bind ports | `.env` `API_BIND_PORT`, `GATEWAY_BIND_PORT`, `GUACAMOLE_BIND_PORT` | Loopback upstreams only | `ss -lntp` must show `127.0.0.1:<port>`, never `0.0.0.0`. |
| Frontend bind port | `.env` `FRONTEND_BIND_PORT` | Nginx `/` upstream only | `ss -lntp` must show `127.0.0.1:<port>`, never `0.0.0.0`. |
| Browser origin | `https://<approved-name-or-address>` using exactly the cert SAN | `.env`: `APP_CORS_ORIGINS`, `GATEWAY_BROWSER_ALLOWED_ORIGINS`, `GATEWAY_GUACAMOLE_BROWSER_ORIGIN` | Every value must match exactly; scheme, host and port differences are rejected. |

Never enter a password, Token, hospital name, RDP target, CA body or key into
this template or an evidence file.

## Company-host installation

1. Copy the template to the Nginx include directory, preserving it as a local
   controlled configuration. Replace only the `__UPPERCASE_PLACEHOLDER__`
   values there. Do not edit Compose or publish container ports.

   ```bash
   sudo install -d -m 750 /etc/remote-ops/p2-003/browser-tls
   sudo install -m 640 deploy/p2-003/nginx/remote-ops-p2-003.conf.template \
     /etc/nginx/conf.d/remote-ops-p2-003.conf
   sudo editor /etc/nginx/conf.d/remote-ops-p2-003.conf
   ```

2. Place the browser certificate and key at the company-approved paths. The
   Nginx worker identity must be able to read them, while other users cannot.
   Place the API/Gateway internal CA at the exact read-only path referenced by
   the template. It may be the controlled file already used by the containers;
   do not duplicate its contents into the repository.

3. In `deploy/p2-003/.env`, set the three browser-origin settings to the exact
   `https://` origin served by this Nginx block and set
   `GATEWAY_HANDOFF_ALLOWED_PATHS=["/guacamole/"]`. Set
   `APP_P2_003E_ACCEPTANCE_UI_ENABLED=true` only during P2-003E; set it back to
   `false` after the acceptance run.

4. Validate and activate Nginx before a browser reaches it:

   ```bash
   sudo nginx -t
   sudo systemctl reload nginx
   sudo ss -lntp | grep ':443'
   ```

   `nginx -t` error for a missing certificate/CA means the path or permissions
   are wrong; correct those inputs and retry. A TLS name/issuer error in the
   browser means the browser certificate SAN or trust chain is wrong; do not
   weaken TLS checks. A 502 means the matching P2-003 loopback service is not
   healthy; run `ubuntu-deploy.sh status` and `validate` rather than exposing a
   container port.

## Supported browser paths

- `/p2-003e/acceptance` — explicitly enabled same-origin controlled test aid.
- `/api/` — API operations used by the test aid; no bearer token is accepted
  from a URL.
- `/v1/browser/` — fixed Gateway redeem and cookie-only handoff routes.
- `/guacamole/` — Guacamole including WebSocket tunnel upgrade. This
  location explicitly sets `client_max_body_size 0` because ADR-0066 accepts
  no platform single-file or lease quota. The server-level `client_max_body_size 1m`
  remains the bounded default for `/api/`, `/p2-003e/`, `/v1/browser/` and
  frontend requests; do not move the zero limit to `server` scope.
- `/` and SPA deep links — formal Vue frontend; fallback is handled only by
  the frontend container.

No other path is a supported browser entry. Do not browse directly to a ticket
or create arbitrary Gateway proxy URLs.

The `client_max_body_size 0` setting only removes the RemoteOps Nginx
single-file limit for the controlled Guacamole proxy location. An outer enterprise proxy
may still impose its own request-size limit and return 413
before this Nginx is reached; that response is outside this template and has
no Guacamole application audit. Do not attribute an outer-proxy 413 to the
RemoteOps Nginx configuration or promise a change to the upstream Guacamole
UI message.
