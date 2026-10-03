"""Administrator-only read model; no refresh or control action."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.schema import ApiModel
from app.db.models import User
from app.proxmox.runtime_status import read_status

router = APIRouter(prefix="/api/v1/admin/proxmox-refresh", tags=["proxmox-refresh"])


class RuntimeStatusResponse(ApiModel):
    schema_version: Literal[1]
    server_time: datetime
    state: Literal[
        "RUNNING",
        "WAITING",
        "DEGRADED",
        "PROTECTED",
        "STOPPED",
        "DRAINING",
        "DRAIN_BLOCKED",
        "UNAVAILABLE",
    ]
    reason_code: Literal[
        "STATE_INCONSISTENT",
        "TIME_INVALID",
        "DRAIN_IN_PROGRESS",
        "DRAIN_TIMEOUT",
        "OPERATIONS_OR_PROTECTION_STOPPED",
        "TIME_BLOCK",
        "CIRCUIT_OPEN",
        "NO_RUNTIME_REPORT",
        "HEARTBEAT_STALE",
        "REPORT_VERSION_UNSUPPORTED",
        "CAPABILITY_DISABLED",
        "REFRESH_FAILED",
        "METRICS_UNAVAILABLE",
        "SNAPSHOT_STALE",
        "NO_ELIGIBLE_TARGET",
        "WAITING_SCHEDULE",
        "NONE",
    ]
    admission_enabled: bool
    capability_reported: bool | None
    report_at: datetime | None
    report_fresh: bool
    last_success_at: datetime | None
    eligible_count: int | None
    stale_count: int | None
    pending_present: bool
    claim_active: bool
    target_seconds: Literal[300]
    snapshot_ttl_seconds: Literal[900]


@router.get("/status", response_model=RuntimeStatusResponse)
def runtime_status(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
    response: Response,
) -> RuntimeStatusResponse:
    response.headers["Cache-Control"] = "no-store"
    return RuntimeStatusResponse(**read_status(session))
