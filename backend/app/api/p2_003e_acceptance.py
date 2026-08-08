"""Controlled same-origin browser acceptance aid for P2-003E.

This is a company-only acceptance aid, enabled explicitly and never presented
as the product UI.  It uses an authenticated local session and a server-side,
short-lived readiness gate.  No caller supplies an environment, workspace,
operator, target address, credential, bearer token, or Gateway ticket.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi import Path as FastAPIPath
from fastapi.responses import FileResponse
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
from app.workspaces.service import acquire_lease, compensate_unreturned_acceptance_lease

router = APIRouter(tags=["p2-003e-acceptance"])
DBSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]

_STATIC_ROOT = Path(__file__).resolve().parents[1] / "static"
_PAGE_FILE = _STATIC_ROOT / "p2-003e-acceptance.html"
_STATIC_ASSETS = {
    "p2-003e-acceptance.css": "text/css; charset=utf-8",
    "p2-003e-acceptance.js": "application/javascript; charset=utf-8",
}


class AcceptanceLaunchResponse(BaseModel):
    lease_id: UUID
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


@router.get("/p2-003e/acceptance", response_class=FileResponse)
def acceptance_page(
    settings: Annotated[Settings, Depends(get_settings)],
) -> FileResponse:
    _require_enabled(settings)
    return FileResponse(_PAGE_FILE, media_type="text/html", headers=_response_headers())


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
    try:
        result = launch_lease(
            session,
            lease_id=lease.id,
            user_id=user.id,
            idempotency_key=f"p2-003e-launch:{request_id}",
            provider=provider,
            source_ip=_source_ip(request),
            catalog_digest=gate.catalog_digest,
        )
    except Exception as exc:
        safe_error = (
            exc
            if isinstance(exc, AppError)
            else AppError("GUACAMOLE_UNAVAILABLE", "Guacamole is temporarily unavailable", 503)
        )
        try:
            compensate_unreturned_acceptance_lease(
                session,
                lease_id=lease.id,
                user_id=user.id,
                error_code=safe_error.code,
                source_ip=_source_ip(request),
            )
        except AppError as compensation_error:
            raise compensation_error from exc
        raise safe_error from exc
    for key, value in _response_headers().items():
        response.headers[key] = value
    return AcceptanceLaunchResponse(
        lease_id=lease.id,
        launch_reference=result.intent.launch_reference,
    )


__all__ = ["router"]
