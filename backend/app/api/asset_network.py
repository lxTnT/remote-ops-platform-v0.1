"""Administrator-only Windows management network settings and live checks."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.auth.admin_guard import lock_admin_guard, require_locked_admin
from app.core.config import Settings, get_settings
from app.db.models import User, WorkspaceInstance, utcnow
from app.proxmox.guest_network import AddressError, lookup, subnet
from app.proxmox.provider import HttpProxmoxProvider
from app.workspaces.network import (
    AssetNetwork,
    Binding,
    audit,
    conflict,
    inspect_address,
    network_state,
    record,
    state_for,
)
from app.workspaces.onboarding import _activity_reason, assert_new_activity_allowed
from app.workspaces.registration import discover
from app.workspaces.wake_request import assert_power_edit_allowed

router = APIRouter(prefix="/api/v1/admin", tags=["asset-network"])
Admin = Annotated[User, Depends(require_admin)]
Db = Annotated[Session, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]


class NetworkView(ApiModel):
    mode: Literal["MANUAL", "AUTO"] = "MANUAL"
    state: str = "MANUAL"
    ipv4: str | None = None
    subnet: str | None = None
    observed_at: datetime | None = None
    revision: int = 0
    failures: int = 0
    agent_enabled: bool | None = None
    reason: str | None = None


class NetworkUpdate(ApiModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["MANUAL", "AUTO"]
    revision: int = Field(ge=0, strict=True)


def view(asset: WorkspaceInstance, row: AssetNetwork | None) -> NetworkView:
    if row is None:
        return NetworkView()
    if not Binding.of(asset).matches(row):
        return NetworkView(
            mode=row.mode, state="CONFLICT", revision=row.revision, reason="IDENTITY_CHANGED"
        )
    return NetworkView(
        mode=row.mode,
        state=state_for(row, asset),
        ipv4=row.ipv4,
        observed_at=row.observed_at,
        revision=row.revision,
        failures=row.failures,
        agent_enabled=row.agent_enabled,
        reason=row.reason,
        subnet=row.subnet,
    )


@router.get("/workspace-network/discover")
def discover_address(
    response: Response,
    admin: Admin,
    settings: Config,
    node: Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")],
    vm_id: Annotated[int, Query(ge=100, le=999999999)],
) -> NetworkView:
    response.headers["Cache-Control"] = "no-store"
    if not any(
        (vm.node, vm.vm_id) == (node, vm_id) for vm in discover(HttpProxmoxProvider(settings))
    ):
        raise AppError("WORKSPACE_NOT_FOUND", "VM unavailable", 404)
    try:
        obs = lookup(settings, node, vm_id)
        return NetworkView(
            mode="AUTO",
            state="READY",
            ipv4=obs.ipv4,
            subnet=subnet(obs.ipv4),
            observed_at=utcnow(),
            agent_enabled=True,
        )
    except AddressError as exc:
        return NetworkView(
            mode="AUTO",
            state=network_state(exc.reason),
            reason=exc.reason,
            agent_enabled=False if exc.reason == "AGENT_DISABLED" else None,
        )


def change(
    db: Session, settings: Settings, actor: UUID, key: UUID, update: NetworkUpdate | None
) -> NetworkView:
    try:
        return _apply_change(db, settings, actor, key, update)
    except AppError as exc:
        # The verification can fail after row edits (e.g. a concurrent address
        # change). Never commit partial policy changes alongside the rejection.
        db.rollback()
        if update and exc.status_code == 409:
            audit(
                db,
                key,
                "VM_NETWORK_MODE_CHANGED",
                actor,
                mode=update.mode,
                revision=update.revision,
                reason=exc.code.removeprefix("VM_NETWORK_"),
            )
            db.commit()
        raise


def _apply_change(
    db: Session, settings: Settings, actor: UUID, key: UUID, update: NetworkUpdate | None
) -> NetworkView:
    from app.workspaces.network_wait import clear_recovery

    asset = db.get(WorkspaceInstance, key)
    if asset is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Asset unavailable", 404)
    binding = Binding.of(asset)
    policy = db.get(AssetNetwork, key)
    revision = policy.revision if policy else 0
    if policy:
        db.expunge(policy)
    db.rollback()
    check = None
    if not update or (update.revision == revision and update.mode == "AUTO"):
        check = inspect_address(binding, policy, settings, db)
    # Read the latest role and status only after the PVE/host I/O completes.
    # The shared guard serializes this write with administrator revocation.
    lock_admin_guard(db)
    require_locked_admin(db, actor)
    if update and update.revision != revision:
        raise AppError("VM_NETWORK_CHANGED", "Address policy changed", 409)
    if update and update.mode == "AUTO" and (check is None or check.reason or not check.guest):
        reason = (check.reason if check else None) or "PVE_UNAVAILABLE"
        raise AppError("VM_NETWORK_" + reason, "Network verification failed", 409)
    assert_new_activity_allowed(
        db,
        target_instance_id=key,
        proxmox_node=binding.node,
        proxmox_vm_id=binding.vm_id,
        connection_id=binding.connection,
    )
    asset = db.get(WorkspaceInstance, key, with_for_update=True, populate_existing=True)
    row = db.get(AssetNetwork, key, with_for_update=True, populate_existing=True)
    if (
        not asset
        or Binding.of(asset) != binding
        or (row.revision if row else 0) != revision
        or (row and row.reservation)
    ):
        raise AppError("VM_NETWORK_CHANGED", "Address policy changed", 409)
    if update:
        assert_power_edit_allowed(db, key)
        if _activity_reason(db, key):
            raise AppError("WORKSPACE_IN_USE", "Asset in use", 409)
    if not row:
        row = AssetNetwork(
            instance_id=key,
            mode="MANUAL",
            node=binding.node,
            vm_id=binding.vm_id,
            connection_id=binding.connection,
            revision=0,
            failures=0,
        )
        db.add(row)
    if update:
        row.mode, row.revision = update.mode, revision + 1
        row.node, row.vm_id, row.connection_id = binding.node, binding.vm_id, binding.connection
        if update.mode == "AUTO" and check and check.guest:
            if conflict(db, key, check.guest, check.proofs):
                raise AppError("VM_NETWORK_ADDRESS_CONFLICT", "Address in use", 409)
            row.vm_uuid, row.mac = check.guest.uuid, check.guest.mac
            row.subnet = subnet(check.guest.ipv4)
        else:
            row.vm_uuid = row.mac = row.subnet = row.ipv4 = None
            row.observed_at = row.agent_enabled = row.reason = None
            row.retry_at = row.cooldown_until = None
            row.failures = 0
            if row.recovery_start:
                clear_recovery(db, asset, row)
        audit(db, key, "VM_NETWORK_MODE_CHANGED", actor, mode=update.mode, revision=row.revision)
    if check:
        problem = record(db, row, check, actor=actor)
        if update and problem:
            raise AppError("VM_NETWORK_" + problem, "Network verification failed", 409)
        if not problem and check.guest and row.recovery_start:
            clear_recovery(db, asset, row)
        if not update:
            audit(db, key, "VM_NETWORK_CHECK", actor, reason=problem)
    result = view(asset, row)
    if not update and row.mode == "MANUAL" and check:
        result.state = network_state(row.reason)
    db.commit()
    return result


@router.post("/workspace-instances/{instance_id}/network/check")
def check_network(
    instance_id: UUID, db: Db, settings: Config, admin: Admin, response: Response
) -> NetworkView:
    response.headers["Cache-Control"] = "no-store"
    return change(db, settings, admin.id, instance_id, None)


@router.put("/workspace-instances/{instance_id}/network")
def update_network(
    instance_id: UUID,
    body: NetworkUpdate,
    db: Db,
    settings: Config,
    admin: Admin,
    response: Response,
) -> NetworkView:
    response.headers["Cache-Control"] = "no-store"
    return change(db, settings, admin.id, instance_id, body)
