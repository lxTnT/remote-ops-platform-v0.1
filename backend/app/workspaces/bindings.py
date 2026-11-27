"""C3: same-assignment replacement and exact, bounded audit snapshot lookup.

No catalog, credential, configuration or provider writes belong to this module.
The GLOBAL row serializes commits with acquisition and onboarding reservations.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    GuacamoleMaintenanceFence,
    RemoteEnvironment,
    ResourceOnboardingOperation,
    User,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.proxmox.provider import ProxmoxProvider
from app.proxmox.service import invalidate_observation_binding
from app.registration_source import RegistrationSource, selection_marker
from app.workspaces.onboarding import (
    _activity_reason,
    assert_new_activity_allowed,
    lock_maintenance_fence,
)
from app.workspaces.registration import (
    _policy_assignment_allowed,
    bound_connection_ids,
    current_source,
    discover,
    validate_final_registration_policy,
)
from app.workspaces.reuse import binding_fingerprint

ACTION = "WORKSPACE_INSTANCE_REBOUND"
REASON = "RESOURCE_REPLACEMENT"
HISTORY_LOOKUP_LIMIT = 1000
_BINDING_FIELDS = (
    "proxmox_node",
    "proxmox_vm_id",
    "guacamole_connection_id",
    "pool_id",
    "dedicated_environment_id",
    "compatibility_key",
    "vm_name",
    "registration_source_marker",
    "observation_binding_revision",
)


def _digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _scalar(value: Any) -> Any:
    return str(value) if isinstance(value, UUID) else value


def binding_projection(instance: WorkspaceInstance) -> dict[str, Any]:
    return {key: _scalar(getattr(instance, key)) for key in _BINDING_FIELDS}


def binding_marker(instance: WorkspaceInstance, source: RegistrationSource) -> str:
    return _digest(
        {
            "instance_id": str(instance.id),
            "binding": binding_projection(instance),
            "current_source_marker": source.marker,
            "updated_at": instance.updated_at.isoformat() if instance.updated_at else None,
        }
    )


def _request_fingerprint(payload: Any) -> str:
    return _digest(payload.model_dump(mode="json", exclude={"idempotency_key"}))


def _prior_record(session: Session, instance_id: UUID, key_hash: str) -> AuditLog | None:
    return session.scalar(
        select(AuditLog)
        .where(
            AuditLog.object_type == "WORKSPACE_INSTANCE",
            AuditLog.object_id == instance_id,
            AuditLog.action == ACTION,
            AuditLog.change_summary["key_hash"].as_string() == key_hash,
        )
        .limit(1)
    )


def _replay(session: Session, instance_id: UUID, payload: Any) -> AuditLog | None:
    record = _prior_record(session, instance_id, _digest(payload.idempotency_key))
    if record is not None and (record.change_summary or {}).get(
        "request_fingerprint"
    ) != _request_fingerprint(payload):
        raise AppError(
            "REBIND_IDEMPOTENCY_CONFLICT", "Rebinding key was used with different input", 409
        )
    return record


def _require_declared(
    source: RegistrationSource, instance: WorkspaceInstance, payload: Any
) -> None:
    if source.marker != str(payload.rdp_source_version_marker):
        raise AppError(
            "RESOURCE_REGISTRATION_SOURCE_CHANGED", "Approved resource source changed", 409
        )
    if not source.permits(
        instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id or ""
    ):
        raise AppError(
            "REBIND_OLD_TARGET_NOT_DECLARED", "The old target requires controlled preparation", 409
        )
    if not source.permits(
        payload.proxmox_node, payload.proxmox_vm_id, payload.guacamole_connection_id
    ):
        raise AppError("REBIND_TARGET_NOT_APPROVED", "Replacement target is not approved", 409)
    if (instance.proxmox_node, instance.proxmox_vm_id) == (
        payload.proxmox_node,
        payload.proxmox_vm_id,
    ) or instance.guacamole_connection_id == payload.guacamole_connection_id:
        raise AppError(
            "REBIND_TARGET_NOT_APPROVED", "Replacement requires a different VM and connection", 409
        )


def _require_idle(session: Session, instance: WorkspaceInstance) -> None:
    from app.workspaces.wake_request import assert_power_edit_allowed

    assert_power_edit_allowed(session, instance.id)
    if instance.status != WorkspaceInstanceStatus.MAINTENANCE:
        raise AppError("INSTANCE_NOT_IN_MAINTENANCE", "Resource must remain in maintenance", 409)
    if _activity_reason(session, instance.id) is not None:
        raise AppError("WORKSPACE_IN_USE", "Resource has activity or incomplete release facts", 409)


def _old_policy_allowed(
    session: Session, source: RegistrationSource, instance: WorkspaceInstance
) -> bool:
    declaration = next(
        (
            x
            for x in source.declared
            if (x["proxmox_node"], x["proxmox_vm_id"], x["connection_id"])
            == (instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id)
        ),
        None,
    )
    return declaration is not None and _policy_assignment_allowed(
        session,
        certificate_policy=declaration["certificate_policy"],
        pool_id=instance.pool_id,
        dedicated_environment_id=instance.dedicated_environment_id,
        settings=get_settings(),
    )


def _snapshots(session: Session, instance: WorkspaceInstance) -> list[dict[str, Any]]:
    if instance.pool_id is not None:
        pool = session.get(WorkspacePool, instance.pool_id)
        environments = session.scalars(
            select(RemoteEnvironment)
            .where(
                RemoteEnvironment.workspace_pool_id == instance.pool_id,
                RemoteEnvironment.workspace_policy == WorkspacePolicy.POOL,
            )
            .order_by(RemoteEnvironment.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    else:
        pool = None
        environment = session.get(RemoteEnvironment, instance.dedicated_environment_id)
        environments = [environment] if environment is not None else []
    # Every fingerprint retains its environment dimension, including shared pools.
    snapshots = []
    for env in environments:
        context = {
            "environment_id": str(env.id),
            "workspace_policy": env.workspace_policy.value,
            "workspace_pool_id": str(env.workspace_pool_id) if env.workspace_pool_id else None,
            "pool_compatibility_key": pool.compatibility_key if pool else None,
            "instance_id": str(instance.id),
            "pool_id": _scalar(instance.pool_id),
            "dedicated_environment_id": _scalar(instance.dedicated_environment_id),
            "proxmox_node": instance.proxmox_node,
            "proxmox_vm_id": instance.proxmox_vm_id,
            "guacamole_connection_id": instance.guacamole_connection_id,
            "compatibility_key": instance.compatibility_key,
        }
        snapshots.append(
            {
                "instance_id": str(instance.id),
                "environment_id": str(env.id),
                "fingerprint": binding_fingerprint(env, instance, pool),
                "context": context,
                "binding": binding_projection(instance),
            }
        )
    return snapshots


def rebind_instance(
    session: Session,
    *,
    instance_id: UUID,
    actor_user_id: UUID,
    payload: Any,
    provider: ProxmoxProvider,
    source_ip: str | None = None,
) -> tuple[WorkspaceInstance, AuditLog, bool]:
    """Read-only PVE selection, then one fresh locked DB/audit transaction."""
    try:
        record = _replay(session, instance_id, payload)
        if record is not None:
            instance = session.get(WorkspaceInstance, instance_id)
            if instance is None:
                raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
            return instance, record, True
        instance = session.get(WorkspaceInstance, instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        source = current_source()
        _require_declared(source, instance, payload)
        if not _old_policy_allowed(session, source, instance):
            raise AppError("TARGET_CHANGED", "Resource policy changed", 409)
        _require_idle(session, instance)
        if binding_marker(instance, source) != payload.expected_binding_marker:
            raise AppError("RESOURCE_BINDING_CHANGED", "Resource binding changed", 409)
        session.rollback()  # No row locks or open discovery transaction across PVE IO.
        selected = next(
            (
                vm
                for vm in discover(provider)
                if (vm.node, vm.vm_id) == (payload.proxmox_node, payload.proxmox_vm_id)
            ),
            None,
        )
        if (
            selected is None
            or selection_marker(selected.node, selected.vm_id, selected.name, selected.status.value)
            != payload.pve_selection_marker
        ):
            raise AppError("RESOURCE_BINDING_CHANGED", "Replacement selection changed", 409)

        # GLOBAL first. Historical replay is not a new effect or current readiness witness.
        lock_maintenance_fence(session)
        record = _replay(session, instance_id, payload)
        if record is not None:
            session.expire_all()
            instance = session.get(WorkspaceInstance, instance_id)
            if instance is None:
                raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
            session.rollback()
            return instance, record, True
        session.expire_all()
        instance = session.get(WorkspaceInstance, instance_id)
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        assert_new_activity_allowed(
            session,
            target_instance_id=instance_id,
            proxmox_node=instance.proxmox_node,
            proxmox_vm_id=instance.proxmox_vm_id,
            connection_id=instance.guacamole_connection_id,
        )
        assert_new_activity_allowed(
            session,
            proxmox_node=payload.proxmox_node,
            proxmox_vm_id=payload.proxmox_vm_id,
            connection_id=payload.guacamole_connection_id,
        )
        source = current_source()
        _require_declared(source, instance, payload)
        if not _old_policy_allowed(session, source, instance):
            raise AppError("TARGET_CHANGED", "Resource policy changed", 409)
        validate_final_registration_policy(
            session,
            proxmox_node=payload.proxmox_node,
            proxmox_vm_id=payload.proxmox_vm_id,
            connection_id=payload.guacamole_connection_id,
            source_version_marker=source.marker,
            pool_id=instance.pool_id,
            dedicated_environment_id=instance.dedicated_environment_id,
            compatibility_key=instance.compatibility_key,
        )
        instance = session.scalar(
            select(WorkspaceInstance)
            .where(WorkspaceInstance.id == instance_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        if binding_marker(instance, source) != payload.expected_binding_marker:
            raise AppError("RESOURCE_BINDING_CHANGED", "Resource binding changed", 409)
        _require_declared(source, instance, payload)
        _require_idle(session, instance)
        original_union = bound_connection_ids(session) | source.connection_ids
        before = binding_projection(instance)
        before_snapshots = _snapshots(session, instance)
        instance.proxmox_node = selected.node
        instance.proxmox_vm_id = selected.vm_id
        instance.guacamole_connection_id = payload.guacamole_connection_id
        instance.registration_source_marker = source.marker
        instance.vm_ip = None
        invalidate_observation_binding(instance)
        # Keep the normal registration contract for both assignment types.
        # Dedicated members remain MAINTENANCE with an invalid observation,
        # so READY here cannot bypass refresh and administrator opening.
        instance.reuse_status = (
            WorkspaceReuseStatus.CLEANUP_REQUIRED
            if instance.pool_id is not None
            else WorkspaceReuseStatus.READY
        )
        instance.reuse_verified_at = None
        instance.reuse_verified_by = None
        instance.reuse_verification_key_hash = None
        instance.status = WorkspaceInstanceStatus.MAINTENANCE
        after_snapshots = _snapshots(session, instance)
        actor = session.get(User, actor_user_id)
        if actor is None:
            raise AppError("FORBIDDEN", "Administrator identity is unavailable", 403)
        record = AuditLog(
            actor_user_id=actor_user_id,
            action=ACTION,
            object_type="WORKSPACE_INSTANCE",
            object_id=instance.id,
            result="SUCCESS",
            source_ip=source_ip,
            change_summary={
                "schema_version": 1,
                "actor": {"id": str(actor.id), "name": actor.name},
                "reason": REASON,
                "key_hash": _digest(payload.idempotency_key),
                "request_fingerprint": _request_fingerprint(payload),
                "before": before,
                "after": binding_projection(instance),
                "snapshots": before_snapshots + after_snapshots,
                "binding_fingerprints": sorted(
                    {x["fingerprint"] for x in before_snapshots + after_snapshots}
                ),
            },
        )
        session.add(record)
        session.flush()
        if (
            bound_connection_ids(session) | source.connection_ids != original_union
            or current_source().marker != source.marker
        ):
            raise AppError(
                "RESOURCE_REGISTRATION_SOURCE_CHANGED", "Approved resource source changed", 409
            )
        session.commit()
        return instance, record, False
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "WORKSPACE_INSTANCE_CONFLICT", "Replacement target is already assigned", 409
        ) from exc
    except Exception:
        session.rollback()
        raise


def rebind_options(
    session: Session, instance: WorkspaceInstance, provider: ProxmoxProvider
) -> dict[str, Any]:
    source = current_source()
    marker = binding_marker(instance, source)
    if not source.permits(
        instance.proxmox_node, instance.proxmox_vm_id, instance.guacamole_connection_id or ""
    ):
        return {
            "expected_binding_marker": marker,
            "source_version_marker": source.marker,
            "availability": "UNAVAILABLE",
            "reason": "REBIND_OLD_TARGET_NOT_DECLARED",
            "items": [],
        }
    try:
        _require_idle(session, instance)
        if not _old_policy_allowed(session, source, instance):
            raise AppError("TARGET_CHANGED", "Resource policy changed", 409)
    except AppError as exc:
        return {
            "expected_binding_marker": marker,
            "source_version_marker": source.marker,
            "availability": "UNAVAILABLE",
            "reason": exc.code,
            "items": [],
        }
    fence = session.get(GuacamoleMaintenanceFence, "GLOBAL")
    if (fence is not None and fence.phase != "IDLE") or (
        fence is None and session.get_bind().dialect.name != "sqlite"
    ):
        return {
            "expected_binding_marker": marker,
            "source_version_marker": source.marker,
            "availability": "UNAVAILABLE",
            "reason": "WORKSPACE_CONFIGURATION_MAINTENANCE",
            "items": [],
        }
    table = ResourceOnboardingOperation.__table__
    reservations = session.execute(
        select(
            table.c.instance_id, table.c.proxmox_node, table.c.proxmox_vm_id, table.c.connection_id
        )
        .where(
            table.c.active_reservation.is_(True),
            or_(
                table.c.status.is_(None),
                cast(table.c.status, String).not_in(("COMPLETED", "FAILED")),
            ),
            or_(
                table.c.instance_id == instance.id,
                table.c.connection_id.in_(source.connection_ids),
                *(
                    (table.c.proxmox_node == x["proxmox_node"])
                    & (table.c.proxmox_vm_id == x["proxmox_vm_id"])
                    for x in source.declared
                ),
            ),
        )
        .limit(1000)
    ).all()
    if len(reservations) == 1000 or any(
        r.instance_id == instance.id
        or (r.proxmox_node, r.proxmox_vm_id) == (instance.proxmox_node, instance.proxmox_vm_id)
        or r.connection_id == instance.guacamole_connection_id
        for r in reservations
    ):
        return {
            "expected_binding_marker": marker,
            "source_version_marker": source.marker,
            "availability": "UNAVAILABLE",
            "reason": "RESOURCE_ONBOARDING_IN_PROGRESS",
            "items": [],
        }
    reserved_vms = {(r.proxmox_node, r.proxmox_vm_id) for r in reservations}
    reserved_cids = {r.connection_id for r in reservations}
    bound = bound_connection_ids(session)
    occupied_vms = set(
        session.execute(
            select(WorkspaceInstance.proxmox_node, WorkspaceInstance.proxmox_vm_id)
        ).all()
    )
    snapshots = {(vm.node, vm.vm_id): vm for vm in discover(provider)}
    items = []
    for declaration in source.declared:
        if not _policy_assignment_allowed(
            session,
            certificate_policy=declaration["certificate_policy"],
            pool_id=instance.pool_id,
            dedicated_environment_id=instance.dedicated_environment_id,
            settings=get_settings(),
        ):
            continue
        identity = (declaration["proxmox_node"], declaration["proxmox_vm_id"])
        vm = snapshots.get(identity)
        if (
            vm is None
            or identity in occupied_vms
            or identity in reserved_vms
            or declaration["connection_id"] in bound | reserved_cids
        ):
            continue
        items.append(
            {
                "proxmox_node": vm.node,
                "proxmox_vm_id": vm.vm_id,
                "vm_name": vm.name,
                "guacamole_connection_id": declaration["connection_id"],
                "pve_selection_marker": selection_marker(
                    vm.node, vm.vm_id, vm.name, vm.status.value
                ),
            }
        )
    items.sort(key=lambda x: (x["proxmox_node"], x["proxmox_vm_id"], x["guacamole_connection_id"]))
    return {
        "expected_binding_marker": marker,
        "source_version_marker": source.marker,
        "availability": "AVAILABLE",
        "reason": None if items else "NO_APPROVED_UNBOUND_TARGETS",
        "items": items,
    }


def record_projection(record: AuditLog) -> dict[str, Any]:
    summary = record.change_summary or {}
    # The directory name and FK may change later; replay the captured actor.
    actor = summary.get("actor")
    actor = actor if isinstance(actor, dict) else {}
    return {
        "id": record.id,
        "actor_user_id": actor.get("id"),
        "actor_name": actor.get("name"),
        "occurred_at": record.occurred_at,
        "reason": REASON,
        "before": {k: summary["before"].get(k) for k in _BINDING_FIELDS},
        "after": {k: summary["after"].get(k) for k in _BINDING_FIELDS},
    }


def binding_history(session: Session, instance_id: UUID, offset: int, limit: int) -> dict[str, Any]:
    conditions = (
        AuditLog.action == ACTION,
        AuditLog.object_type == "WORKSPACE_INSTANCE",
        AuditLog.object_id == instance_id,
        AuditLog.result == "SUCCESS",
    )
    total = session.scalar(select(func.count(AuditLog.id)).where(*conditions)) or 0
    rows = session.scalars(
        select(AuditLog)
        .where(*conditions)
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return {
        "items": [record_projection(row) for row in rows],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


def lease_binding_snapshots(session: Session, leases: list[Any]) -> dict[UUID, dict[str, Any]]:
    """Resolve technical identity by exact instance/environment/acquire fingerprint.

    Observation revisions, source markers and display names describe the later
    rebind action, not the lease's acquisition. Never project those as lease
    facts or treat their differences after an A/B/A round trip as a new target.
    """
    wanted = {x.release_binding_fingerprint for x in leases if x.release_binding_fingerprint}
    if not wanted:
        return {}
    ids = {x.workspace_instance_id for x in leases}
    rows = session.scalars(
        select(AuditLog)
        .where(
            AuditLog.action == ACTION,
            AuditLog.result == "SUCCESS",
            AuditLog.object_type == "WORKSPACE_INSTANCE",
            AuditLog.object_id.in_(ids),
            or_(
                *(
                    AuditLog.change_summary["binding_fingerprints"].as_string().contains(fp)
                    for fp in wanted
                )
            ),
        )
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
        .limit(HISTORY_LOOKUP_LIMIT)
    ).all()
    candidates: dict[tuple[str, str, str], dict[str, Any] | None] = {}
    for row in rows:
        summary = row.change_summary or {}
        if summary.get("schema_version") != 1:
            continue
        for snap in summary.get("snapshots", []):
            if not isinstance(snap, dict) or snap.get("instance_id") != str(row.object_id):
                continue
            context, binding = snap.get("context"), snap.get("binding")
            if not isinstance(context, dict) or not isinstance(binding, dict):
                continue
            if (
                set(context)
                != {
                    "environment_id",
                    "workspace_policy",
                    "workspace_pool_id",
                    "pool_compatibility_key",
                    "instance_id",
                    "pool_id",
                    "dedicated_environment_id",
                    "proxmox_node",
                    "proxmox_vm_id",
                    "guacamole_connection_id",
                    "compatibility_key",
                }
                or set(binding) != set(_BINDING_FIELDS)
                or binding not in (summary.get("before"), summary.get("after"))
            ):
                continue
            if (
                context.get("instance_id") != snap["instance_id"]
                or context.get("environment_id") != snap.get("environment_id")
                or hashlib.sha256(
                    json.dumps(context, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                != snap.get("fingerprint")
            ):
                continue
            identity_fields = (
                "proxmox_node",
                "proxmox_vm_id",
                "guacamole_connection_id",
                "pool_id",
                "dedicated_environment_id",
                "compatibility_key",
            )
            if any(context.get(k) != binding.get(k) for k in identity_fields):
                continue
            key = (str(snap["instance_id"]), str(snap["environment_id"]), str(snap["fingerprint"]))
            if snap.get("fingerprint") in wanted:
                projection = {k: binding.get(k) for k in identity_fields}
                if key in candidates and candidates[key] != projection:
                    candidates[key] = None  # Conflicting evidence is unknown, never latest-wins.
                else:
                    candidates.setdefault(key, projection)
    resolved = {}
    for lease in leases:
        candidate = candidates.get(
            (
                str(lease.workspace_instance_id),
                str(lease.remote_environment_id),
                lease.release_binding_fingerprint,
            )
        )
        if candidate is not None:
            resolved[lease.id] = candidate
    return resolved
