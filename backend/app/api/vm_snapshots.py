"""Administrator routes for platform-owned Windows asset snapshots."""

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import and_, or_, select

from app.api.admin_access import AccessWriter, AdminUser, DBSession, _no_store
from app.api.schema import ApiModel
from app.db.models import VmSnapshotOperation, VmSnapshotScopeBinding, utcnow
from app.workspaces.snapshot_scope import SET_SCOPE, snapshot_scope
from app.workspaces.vm_power import dedicated_scope, power_control
from app.workspaces.vm_snapshots import (
    availability,
    request_snapshot,
    snapshot_asset,
    snapshot_operation,
)

router = APIRouter(
    prefix="/api/v1/admin/workspace-instances",
    tags=["vm-snapshots"],
    dependencies=[Depends(_no_store)],
)
PATH = "/{instance_id}/snapshots"


class CreateSnapshot(ApiModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    purpose: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]

    @field_validator("purpose")
    @classmethod
    def valid_purpose(cls, value: str) -> str:
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("Control characters are not allowed")
        return value


class RestoreSnapshot(ApiModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    confirmed: bool = Field(strict=True)

    @field_validator("confirmed")
    @classmethod
    def confirmed_restore(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Restoring requires explicit confirmation")
        return True


class SnapshotView(ApiModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    purpose: str
    created_at: datetime


class OperationView(ApiModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    snapshot_id: UUID
    action: Literal["CREATE", "RESTORE"]
    state: Literal["QUEUED", "ISSUING", "TRACKING", "VERIFYING", "SUCCEEDED", "FAILED", "UNKNOWN"]
    created_at: datetime
    finished_at: datetime | None
    error_code: str | None


class AssetSnapshots(ApiModel):
    snapshots: list[SnapshotView]
    operations: list[OperationView]
    active_operation_id: UUID | None
    can_operate: bool
    reason_code: str | None


@router.get(PATH)
def list_snapshots(instance_id: UUID, session: DBSession, _admin: AdminUser) -> AssetSnapshots:
    asset = snapshot_asset(session, instance_id)
    scope = snapshot_scope(session, asset)
    reason = availability(session, asset, utcnow(), scope)
    active = snapshot_operation(session, instance_id)
    q = (
        select(VmSnapshotOperation)
        .where(VmSnapshotOperation.instance_id == instance_id)
        .order_by(VmSnapshotOperation.created_at.desc(), VmSnapshotOperation.id.desc())
    )
    legacy_owner = dedicated_scope(session, asset)
    ctl = power_control(session, asset.id)
    available = q.outerjoin(
        VmSnapshotScopeBinding, VmSnapshotScopeBinding.operation_id == VmSnapshotOperation.id
    ).where(
        VmSnapshotOperation.action == "CREATE",
        VmSnapshotOperation.state == "SUCCEEDED",
        VmSnapshotOperation.target_digest == (ctl.target_digest if ctl else ""),
        or_(
            and_(
                VmSnapshotOperation.environment_id == SET_SCOPE,
                VmSnapshotScopeBinding.scope_fingerprint == scope.fingerprint,
            ),
            and_(
                VmSnapshotOperation.environment_id == legacy_owner,
                VmSnapshotOperation.environment_id != SET_SCOPE,
                VmSnapshotScopeBinding.operation_id.is_(None),
            ),
        ),
    )
    return AssetSnapshots(
        snapshots=[
            SnapshotView(
                id=op.id,
                purpose=op.purpose,
                created_at=datetime.fromtimestamp(op.pve_snapshot_time, timezone.utc),
            )
            for op in session.scalars(available)
            if op.finished_at is not None and op.pve_snapshot_time is not None
        ],
        operations=[OperationView.model_validate(op) for op in session.scalars(q.limit(30))],
        active_operation_id=active.id if active else None,
        can_operate=reason is None,
        reason_code=reason,
    )


@router.post(PATH, status_code=202)
def create_snapshot(
    instance_id: UUID, data: CreateSnapshot, session: DBSession, admin: AccessWriter
) -> OperationView:
    return OperationView.model_validate(
        request_snapshot(session, instance_id, admin.id, data.request_id, purpose=data.purpose)
    )


@router.post(PATH + "/{snapshot_id}/restore", status_code=202)
def restore_snapshot(
    instance_id: UUID,
    snapshot_id: UUID,
    data: RestoreSnapshot,
    session: DBSession,
    admin: AccessWriter,
) -> OperationView:
    return OperationView.model_validate(
        request_snapshot(session, instance_id, admin.id, data.request_id, restore=snapshot_id)
    )
