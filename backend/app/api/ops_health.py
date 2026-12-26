"""Administrator health summary from existing operational observations."""

from datetime import datetime, timedelta
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, load_only

from app.api.admin_workspaces import _lease_select, _release_delivery, _snapshot_state
from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.proxmox_refresh import RuntimeStatusResponse
from app.api.schema import ApiModel
from app.core.config import Settings, get_settings
from app.db.models import (
    FileTransferSetting,
    SyncRun,
    SyncRunStatus,
    User,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.proxmox.runtime_status import read_status
from app.sync.service import FeishuHospitalSyncService
from app.workspaces.asset_overview import asset_issue_counts
from app.workspaces.file_transfer import GLOBAL_SETTING_ID, FileTransferService

router = APIRouter(prefix="/api/v1/admin", tags=["ops-health"])
DETAIL_LIMIT = 20
SYNC_REASON_CODES = {"SYNC_SOURCE_UNAVAILABLE", "SYNC_DATABASE_ERROR", "SYNC_FAILED"}
RELEASE_REASON_CODES = {
    "GUACAMOLE_DISCONNECT_PENDING",
    "GUACAMOLE_DISCONNECT_TIMEOUT",
    "GUACAMOLE_REVOKE_PERMANENT_FAILURE",
    "GUACAMOLE_REVOKE_RETRY_EXHAUSTED",
    "GUACAMOLE_REVOKE_RETRY_PENDING",
}
ReleaseStatus = Literal["FAILED", "WAITING_FOR_DISCONNECT", "REVOKE_PENDING"]


class SyncHealth(ApiModel):
    state: SyncRunStatus | Literal["UNKNOWN"]
    run_id: UUID | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_success_at: datetime | None = None
    reason_code: str | None = None


class AssetObservation(ApiModel):
    asset_id: UUID
    vm_name: str
    vm_id: int
    state: Literal["MISSING", "STALE", "ERROR"]
    observed_at: datetime | None


class PveHealth(ApiModel):
    state: str
    reason_code: str | None
    last_success_at: datetime | None
    missing_count: int
    stale_count: int
    error_count: int
    items: list[AssetObservation]


class ReleaseObservation(ApiModel):
    lease_id: UUID
    vm_name: str
    environment_name: str
    status: ReleaseStatus
    reason_code: str | None
    since: datetime


class ReleaseHealth(ApiModel):
    total: int
    items: list[ReleaseObservation]


class TransferHealth(ApiModel):
    enabled: bool
    kill_switch_enabled: bool | None
    active_count: int
    capacity_status: Literal["OK", "BLOCKED", "UNKNOWN", "DISABLED"]
    reason_code: str | None = None


class OpsHealthResponse(ApiModel):
    server_time: datetime
    sync: SyncHealth
    pve: PveHealth
    releases: ReleaseHealth
    transfer: TransferHealth


class AttentionResponse(ApiModel):
    network: int = 0
    unavailable: int
    operations: int
    power: int
    release_timeouts: int


@router.get("/ops-health/attention", response_model=AttentionResponse)
def attention(
    response: Response,
    session: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AttentionResponse:
    response.headers["Cache-Control"] = "no-store"
    cutoff = utcnow() - timedelta(seconds=settings.guacamole_disconnect_alert_seconds)
    timeouts = session.scalar(
        select(func.count(WorkspaceLease.id)).where(
            WorkspaceLease.status == WorkspaceLeaseStatus.RELEASING,
            func.coalesce(WorkspaceLease.last_activity_at, WorkspaceLease.started_at) <= cutoff,
        )
    )
    from app.workspaces.network import AssetNetwork
    from app.db.models import ProxmoxStatus

    count = session.scalar(select(func.count()).select_from(AssetNetwork)
        .join(WorkspaceInstance, WorkspaceInstance.id == AssetNetwork.instance_id)
        .where(AssetNetwork.mode == "AUTO", or_(
            AssetNetwork.failures >= 3,
            AssetNetwork.connection_id != WorkspaceInstance.guacamole_connection_id,
            AssetNetwork.node != WorkspaceInstance.proxmox_node,
            AssetNetwork.vm_id != WorkspaceInstance.proxmox_vm_id,
            (AssetNetwork.reason.is_not(None)) & (AssetNetwork.reason != "VM_OFFLINE")
            & (WorkspaceInstance.proxmox_status != ProxmoxStatus.STOPPED),
        )))
    return AttentionResponse(network=count or 0, release_timeouts=timeouts or 0,
                             **asset_issue_counts(session))


def _sync_health(session: Session) -> SyncHealth:
    runs = select(SyncRun).where(SyncRun.provider == FeishuHospitalSyncService.provider_name)
    latest = session.scalars(
        runs.order_by(
            (SyncRun.status == SyncRunStatus.RUNNING).desc(),
            SyncRun.started_at.desc(),
            SyncRun.id.desc(),
        ).limit(1)
    ).first()
    if latest is None:
        return SyncHealth(state="UNKNOWN")
    last_success_at = session.scalar(
        select(func.max(SyncRun.finished_at)).where(
            SyncRun.provider == FeishuHospitalSyncService.provider_name,
            SyncRun.status == SyncRunStatus.SUCCEEDED,
        )
    )
    return SyncHealth(
        state=latest.status,
        run_id=latest.id,
        started_at=latest.started_at,
        finished_at=latest.finished_at,
        last_success_at=last_success_at,
        reason_code=latest.error_code if latest.error_code in SYNC_REASON_CODES else None,
    )


def _pve_health(session: Session, settings: Settings) -> PveHealth:
    try:
        status = RuntimeStatusResponse.model_validate(read_status(session))
    except AppError as exc:
        if exc.code != "PVE_REFRESH_STATE_UNAVAILABLE":
            raise
        status = None

    counts = {"MISSING": 0, "STALE": 0, "ERROR": 0}
    items: list[AssetObservation] = []
    # Classify with the same rules as the workspace view while reading only observation fields.
    observations = (
        select(WorkspaceInstance)
        .options(
            load_only(
                WorkspaceInstance.id,
                WorkspaceInstance.vm_name,
                WorkspaceInstance.proxmox_vm_id,
                WorkspaceInstance.proxmox_last_synced_at,
                WorkspaceInstance.proxmox_last_error_at,
            )
        )
        .order_by(WorkspaceInstance.vm_name, WorkspaceInstance.id)
        .execution_options(yield_per=100)
    )
    for asset in session.scalars(observations):
        state = _snapshot_state(asset, settings)
        if state == "FRESH":
            continue
        counts[state] += 1
        if len(items) < DETAIL_LIMIT:
            items.append(
                AssetObservation(
                    asset_id=asset.id,
                    vm_name=asset.vm_name,
                    vm_id=asset.proxmox_vm_id,
                    state=state,
                    observed_at=(
                        asset.proxmox_last_error_at
                        if state == "ERROR"
                        else asset.proxmox_last_synced_at
                    ),
                )
            )
    return PveHealth(
        state=status.state if status else "UNAVAILABLE",
        reason_code=status.reason_code if status else "PVE_REFRESH_STATE_UNAVAILABLE",
        last_success_at=status.last_success_at if status else None,
        missing_count=counts["MISSING"],
        stale_count=counts["STALE"],
        error_count=counts["ERROR"],
        items=items,
    )


def _release_health(session: Session, settings: Settings) -> ReleaseHealth:
    condition = WorkspaceLease.status == WorkspaceLeaseStatus.RELEASING
    total = session.scalar(select(func.count(WorkspaceLease.id)).where(condition)) or 0
    items: list[ReleaseObservation] = []
    if total:
        rows = session.execute(
            _lease_select([condition])
            .order_by(
                func.coalesce(WorkspaceLease.last_activity_at, WorkspaceLease.started_at),
                WorkspaceLease.id,
            )
            .limit(DETAIL_LIMIT)
        )
        for row in rows:
            lease, asset, environment = row[:3]
            delivery = _release_delivery(
                lease,
                settings,
                revoke_count=int(row.revoke_count or 0),
                revoke_succeeded=int(row.revoke_succeeded or 0),
                revoke_failed=int(row.revoke_failed or 0),
                revoke_failure_code=row.revoke_failure_code,
                revoke_error_code=row.revoke_error_code,
            )
            reason = delivery["release_error_code"]
            items.append(
                ReleaseObservation(
                    lease_id=lease.id,
                    vm_name=asset.vm_name,
                    environment_name=environment.name,
                    status=cast(ReleaseStatus, delivery["release_delivery_status"]),
                    reason_code=reason if reason in RELEASE_REASON_CODES else None,
                    since=lease.last_activity_at or lease.started_at,
                )
            )
    return ReleaseHealth(total=total, items=items)


def _transfer_health(session: Session, settings: Settings) -> TransferHealth:
    setting = session.get(FileTransferSetting, GLOBAL_SETTING_ID)
    enabled = settings.file_transfer_enabled
    active_count = FileTransferService(session, transfer_root=None).active_count()
    kill_switch_enabled = setting.kill_switch_enabled if setting is not None else None
    if not enabled:
        return TransferHealth(
            enabled=False,
            kill_switch_enabled=kill_switch_enabled,
            active_count=active_count,
            capacity_status="DISABLED",
        )

    try:
        service = FileTransferService(
            session,
            transfer_root=settings.file_transfer_directory_root,
            volume_limit_ratio=settings.file_transfer_volume_limit_ratio,
            host_min_free_bytes=settings.file_transfer_host_min_free_bytes,
        )
        reason = service.capacity_protection_reason()
    except (OSError, RuntimeError, ValueError):
        reason = "TRANSFER_DISK_STATE_UNAVAILABLE"
    return TransferHealth(
        enabled=True,
        kill_switch_enabled=kill_switch_enabled,
        active_count=active_count,
        capacity_status=(
            "OK"
            if reason is None
            else "UNKNOWN"
            if reason == "TRANSFER_DISK_STATE_UNAVAILABLE"
            else "BLOCKED"
        ),
        reason_code=reason,
    )


@router.get("/ops-health", response_model=OpsHealthResponse)
def ops_health(
    response: Response,
    session: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> OpsHealthResponse:
    response.headers["Cache-Control"] = "no-store"
    with session.no_autoflush:
        return OpsHealthResponse(
            server_time=utcnow(),
            sync=_sync_health(session),
            pve=_pve_health(session, settings),
            releases=_release_health(session, settings),
            transfer=_transfer_health(session, settings),
        )
