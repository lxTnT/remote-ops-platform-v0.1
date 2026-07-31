# Backend

FastAPI、SQLAlchemy 2、Alembic 和 PyMySQL 基础工程。从仓库根目录执行开发命令，详见 `docs/development/README.md`。

`/health` 仅表示 API 进程存活，不声称数据库或外部系统已就绪。

## Authentication

`GET /api/v1/auth/feishu/login` starts the Feishu OAuth flow and
`GET /api/v1/auth/feishu/callback` completes it. The backend stores only a
hashed one-time OAuth state and a hashed server-side session token. The
browser receives an `HttpOnly`, `SameSite=Lax` cookie; provider tokens are
never returned to the browser or written to logs. `GET /api/v1/auth/me` reads
the current user and `POST /api/v1/auth/logout` revokes the current session.

Set `APP_FEISHU_APP_ID`, `APP_FEISHU_APP_SECRET`, and
`APP_FEISHU_REDIRECT_URI` through the controlled runtime environment. Keep
real values out of `.env.example`, Git, tests, and delivery packages. The
allowed tenant and initial administrator ID lists are optional controlled
configuration; login never promotes an existing user to administrator.

## Hospital master-data sync

`POST /api/v1/sync/feishu` is an administrator-only, one-way sync from the
configured Feishu Base table. `GET /api/v1/hospitals` and
`GET /api/v1/hospitals/{id}` expose the local read-only cache; there is no
hospital master-data CRUD API. Configure the Base app/table IDs and the JSON
field mapping through controlled environment variables. The scheduled entry
point is `python -m app.tasks.feishu_sync`, intended for an hourly cron or
systemd timer. Ordinary users only see hospitals with at least one enabled
remote environment; administrators can see all cached hospitals and filter
the derived remote status. Provider tokens and source field values are never
logged.
