"""Controlled same-origin browser acceptance aid for P2-003E.

This is a company-only acceptance aid, enabled explicitly and never presented
as the product UI.  It uses an authenticated local session and a server-side,
short-lived readiness gate.  No caller supplies an environment, workspace,
operator, target address, credential, bearer token, or Gateway ticket.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi import Path as FastAPIPath
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.auth import get_current_user
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.workspaces import GuacamoleProviderDependency
from app.core.config import Settings, get_settings
from app.db.models import User
from app.guacamole.service import launch_lease
from app.p2_003e_readiness import FixtureError, current_readiness_gate
from app.workspaces.service import acquire_lease

router = APIRouter(tags=["p2-003e-acceptance"])
DBSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]

_STATIC_ROOT = Path(__file__).resolve().parents[1] / "static"
_STATIC_ASSETS = {
    "p2-003e-acceptance.css": "text/css; charset=utf-8",
    "p2-003e-acceptance.js": "application/javascript; charset=utf-8",
}
_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="referrer" content="no-referrer">
  <meta http-equiv="Cache-Control" content="no-store">
  <title>P2-003E 受控验收</title>
  <link rel="stylesheet" href="/p2-003e/static/p2-003e-acceptance.css">
  <script src="/p2-003e/static/p2-003e-acceptance.js" defer></script>
</head>
<body>
  <main>
    <h1>P2-003E 受控浏览器验收</h1>
    <p>仅用于已审批的脱敏测试环境。本页不会显示医院地址、Bearer 或一次性票据；
      本地密码仅以同源 HTTPS POST 提交，不会写入 URL。</p>
    <section id="login">
      <h2>本地账号登录</h2>
      <form id="login-form">
        <label>用户名 <input id="username" autocomplete="username" required></label>
        <label>密码 <input id="password" type="password"
          autocomplete="current-password" required></label>
        <button type="submit">安全登录</button>
      </form>
    </section>
    <section id="change" class="hidden">
      <h2>首次改密</h2>
      <form id="change-form">
        <label>当前密码 <input id="current-password" type="password"
          autocomplete="current-password" required></label>
        <label>新密码 <input id="new-password" type="password"
          autocomplete="new-password" required></label>
        <button type="submit">修改并继续</button>
      </form>
    </section>
    <section id="workspace" class="hidden">
      <p>当前登录账号已绑定到唯一、短时效的 P2-003E 受控测试 Fixture。</p>
      <button id="start" type="button">创建受控会话并进入 Guacamole</button>
    </section>
    <p id="message" role="status"></p>
  </main>
</body>
</html>
"""


class AcceptanceLaunchResponse(BaseModel):
    launch_reference: str


def _require_enabled(settings: Settings) -> None:
    if not settings.p2_003e_acceptance_ui_enabled:
        raise AppError("RESOURCE_NOT_FOUND", "Resource not found", 404)


def _response_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        ),
    }


def _source_ip(request: Request) -> str | None:
    return request.client.host if request.client is not None else None


@router.get("/p2-003e/acceptance", response_class=HTMLResponse)
def acceptance_page(
    settings: Annotated[Settings, Depends(get_settings)],
) -> HTMLResponse:
    _require_enabled(settings)
    return HTMLResponse(_PAGE, headers=_response_headers())


@router.get("/p2-003e/static/{asset_name}")
def acceptance_asset(
    asset_name: Annotated[str, FastAPIPath(pattern="^p2-003e-acceptance\\.(css|js)$")],
    settings: Annotated[Settings, Depends(get_settings)],
) -> FileResponse:
    _require_enabled(settings)
    media_type = _STATIC_ASSETS.get(asset_name)
    path = _STATIC_ROOT / asset_name
    if media_type is None or not path.is_file():
        raise AppError("RESOURCE_NOT_FOUND", "Resource not found", 404)
    return FileResponse(path, media_type=media_type, headers=_response_headers())


@router.post(
    "/api/v1/p2-003e/acceptance/launch",
    response_model=AcceptanceLaunchResponse,
    summary="Launch the exact server-gated P2-003E acceptance fixture",
)
def launch_controlled_acceptance(
    request: Request,
    response: Response,
    session: DBSession,
    user: CurrentUser,
    provider: GuacamoleProviderDependency,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AcceptanceLaunchResponse:
    """Create a lease/launch only for the freshly proven test fixture.

    The endpoint intentionally accepts no environment, lease duration, reason,
    catalog key, or user identifier.  A gate binds the exact TEST/DEDICATED
    environment and OPERATOR after the controlled CLI passed all readiness
    checks.  Any missing, stale, changed, or mismatched condition is denied.
    """

    _require_enabled(settings)
    try:
        gate = current_readiness_gate(session, settings=settings, user=user)
    except FixtureError as exc:
        raise AppError(
            "P2_003E_READINESS_REQUIRED",
            "Controlled acceptance readiness is required",
            403,
        ) from exc

    request_id = str(uuid4())
    lease = acquire_lease(
        session,
        environment_id=gate.remote_environment_id,
        user_id=user.id,
        duration_minutes=60,
        reason="P2-003E controlled browser acceptance",
        idempotency_key=f"p2-003e-lease:{request_id}",
        ticket_no=None,
        source_ip=_source_ip(request),
    )
    result = launch_lease(
        session,
        lease_id=lease.id,
        user_id=user.id,
        idempotency_key=f"p2-003e-launch:{request_id}",
        provider=provider,
        source_ip=_source_ip(request),
    )
    for key, value in _response_headers().items():
        response.headers[key] = value
    return AcceptanceLaunchResponse(launch_reference=result.intent.launch_reference)


__all__ = ["router"]
