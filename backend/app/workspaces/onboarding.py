"""FE-013D durable operation state and the Guacamole maintenance fence.

This module is the shared backend seam for the API and the fixed domain CLI.
It deliberately accepts only non-secret operation metadata.  Credential
material is handed to :mod:`onboarding_rpc` and is never written to a model,
audit row, exception, or log.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import String, cast, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import (
    AuditLog,
    FileTransferRecord,
    LocalCredential,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    GuacamoleMaintenanceFence,
    RemoteSession,
    ResourceOnboardingMode,
    ResourceOnboardingOperation,
    ResourceOnboardingStage,
    ResourceOnboardingStatus,
    User,
    UserRole,
    UserStatus,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    WorkspacePool,
    WorkspacePolicy,
    RemoteEnvironment,
    TransferStatus,
)
from app.onboarding_contract import (
    ASSET_UPDATE_PROJECTION_FIELDS,
    CERTIFICATE_EXCEPTION_APPROVAL,
    CERTIFICATE_POLICIES,
    FENCE_SCOPE as CONTRACT_FENCE_SCOPE,
    PUBLIC_STATUSES,
    REASON_CODES,
    TERMINAL_STATUSES,
    OnboardingMode,
    OnboardingStage,
    OnboardingStatus,
)
from app.workspaces.onboarding_rpc import OnboardingRpcClient, OnboardingRpcError
from app.workspaces.registration import (
    EDITABLE_CONNECTION_STATES,
    connection_update_source,
    register_workspace_instance_in_transaction,
    pool_configuration_version,
    validate_frozen_registration_source,
    validate_final_registration_policy,
)

FENCE_SCOPE = CONTRACT_FENCE_SCOPE
FENCE_IDLE = "IDLE"
_NODE_RE = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")
_MARKER_RE = re.compile(r"[0-9a-f]{64}\Z")
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,255}\Z")
_DECLARATION_KEYS = frozenset(
    {"provider", "proxmox_node", "proxmox_vm_id", "connection_id", "certificate_policy"}
)
_CERTIFICATE_POLICIES = CERTIFICATE_POLICIES
_INSPECT_EVIDENCE_KEYS = frozenset(
    {
        "evidence_source",
        "evidence_operation_id",
        "evidence_generation",
        "caller_ended",
        "roles_verified",
        "current_verified",
        "effects_verified",
        "old_declarations",
        "new_declarations",
        "shadow_declarations",
        "active_declarations",
    }
)

ACTIVE_LEASE_STATUSES = {
    WorkspaceLeaseStatus.LEASED,
    WorkspaceLeaseStatus.IN_USE,
    WorkspaceLeaseStatus.DISCONNECTED,
    WorkspaceLeaseStatus.RELEASING,
}
_STATUS_ORDER = {
    OnboardingStatus.AWAITING_INPUT.value: 0,
    OnboardingStatus.QUEUED.value: 1,
    OnboardingStatus.WAITING_FOR_IDLE.value: 2,
    OnboardingStatus.APPLYING.value: 3,
    OnboardingStatus.REGISTERING.value: 4,
    OnboardingStatus.COMPLETED.value: 5,
    OnboardingStatus.FAILED.value: 5,
    OnboardingStatus.NEEDS_ATTENTION.value: 5,
}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _enum_value(value: object) -> str:
    return str(getattr(value, "value", value))


def _app_error(code: str, status_code: int = 409) -> AppError:
    messages = {
        "HOST_UNAVAILABLE": "Onboarding service is temporarily unavailable",
        "FEATURE_DISABLED": "Resource onboarding is unavailable",
        "OPERATION_NOT_FOUND": "Onboarding operation was not found",
        "TARGET_RESERVATION_CONFLICT": "The selected resource is already being onboarded",
        "RESOURCE_ONBOARDING_IN_PROGRESS": "Resource onboarding is already in progress",
        "WORKSPACE_CONFIGURATION_MAINTENANCE": "Workspace configuration is under maintenance",
        "CONFIRMATION_REQUIRED": "Onboarding operation requires confirmation",
        "REGISTRATION_CONFLICT": "Resource registration conflicts with existing state",
        "SOURCE_CHANGED": "Approved resource source changed; reload and retry",
        "TARGET_CHANGED": "The selected resource changed; reload and retry",
        "ACTOR_NOT_AUTHORIZED": "Administrator permission is required",
        "CREDENTIAL_INPUT_CONFLICT": "Operation input conflicts with the original request",
        "PROTOCOL_INVALID": "Onboarding service returned an invalid response",
    }
    return AppError(code, messages.get(code, "Onboarding operation failed"), status_code)


def _require_safe_text(value: str, *, maximum: int, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise AppError("INVALID_INPUT", f"Invalid {field}", 422)
    if any(ord(character) < 0x20 for character in value):
        raise AppError("INVALID_INPUT", f"Invalid {field}", 422)
    return value


def _require_node(value: str) -> str:
    if not isinstance(value, str) or not _NODE_RE.fullmatch(value):
        raise AppError("INVALID_INPUT", "Invalid Proxmox node", 422)
    return value


def _require_marker(value: str) -> str:
    if not isinstance(value, str) or not _MARKER_RE.fullmatch(value):
        raise AppError("INVALID_INPUT", "Invalid resource selection marker", 422)
    return value


def _require_uuid_text(value: str, *, field: str) -> str:
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise AppError("INVALID_INPUT", f"Invalid {field}", 422) from None
    if str(parsed) != value:
        raise AppError("INVALID_INPUT", f"Invalid {field}", 422)
    return value


def _operation_projection(operation: ResourceOnboardingOperation) -> dict[str, Any]:
    """Return only the public, non-secret operation projection."""

    return {
        "id": operation.id,
        "operation_key": operation.operation_key,
        "mode": _enum_value(operation.mode),
        "status": _enum_value(operation.status),
        "stage": _enum_value(operation.stage),
        "reason_code": operation.reason_code,
        "credentials_received": bool(operation.credentials_received),
        "proxmox_node": operation.proxmox_node,
        "proxmox_vm_id": operation.proxmox_vm_id,
        "pool_id": operation.pool_id,
        "dedicated_environment_id": operation.dedicated_environment_id,
        "instance_id": operation.instance_id,
        "result_instance_id": operation.result_instance_id,
        "retry_of": operation.retry_of,
        "last_host_sequence": operation.last_host_sequence,
        "created_at": operation.created_at,
        "updated_at": operation.updated_at,
    }


def authorization_projection(
    session: Session,
    operation: ResourceOnboardingOperation,
    *,
    for_update: bool = False,
) -> dict[str, Any] | None:
    """Return the immutable authorization bound at first durable accept.

    The additive FE-013D schema has no policy column.  The existing audit JSON
    is the durable, non-secret operation metadata store, and the root job
    keeps the same projection privately.  Missing rows are intentionally
    treated as legacy operations so old jobs retain their original flow.
    """

    query = (
        select(AuditLog)
        .where(
            AuditLog.object_type == "RESOURCE_ONBOARDING_OPERATION",
            AuditLog.object_id == operation.id,
            AuditLog.action == "RESOURCE_ONBOARDING_AUTHORIZED",
            AuditLog.result == "SUCCESS",
        )
        .order_by(AuditLog.occurred_at.asc(), AuditLog.id.asc())
        .limit(1)
    )
    if for_update:
        query = query.with_for_update()
    row = session.scalar(query)
    if row is None or not isinstance(row.change_summary, dict):
        return None
    summary = row.change_summary
    required = {
        "certificate_policy",
        "certificate_exception_approval",
        "company_test_rdp_certificate_exception_enabled",
        "source_version_marker",
        "configuration_identity",
        "operation_id",
        "actor_user_id",
        "proxmox_node",
        "proxmox_vm_id",
        "connection_id",
    }
    if set(summary) != required:
        raise _app_error("PROTOCOL_INVALID", 503)
    policy = summary["certificate_policy"]
    approval = summary["certificate_exception_approval"]
    if policy not in _CERTIFICATE_POLICIES:
        raise _app_error("PROTOCOL_INVALID", 503)
    expected_approval = (
        CERTIFICATE_EXCEPTION_APPROVAL
        if policy == "COMPANY_TEST_VM_EXCEPTION"
        else None
    )
    if approval != expected_approval:
        raise _app_error("PROTOCOL_INVALID", 503)
    if type(summary["company_test_rdp_certificate_exception_enabled"]) is not bool:
        raise _app_error("PROTOCOL_INVALID", 503)
    if summary["operation_id"] != str(operation.id):
        raise _app_error("TARGET_CHANGED", 503)
    if summary["actor_user_id"] != str(operation.actor_user_id):
        raise _app_error("TARGET_CHANGED", 503)
    if (
        summary["proxmox_node"] != operation.proxmox_node
        or summary["proxmox_vm_id"] != operation.proxmox_vm_id
        or summary["connection_id"] != operation.connection_id
    ):
        raise _app_error("TARGET_CHANGED", 503)
    from app.registration_source import configuration_identity as compute_configuration_identity

    try:
        expected_identity = compute_configuration_identity(
            summary["source_version_marker"],
            summary["company_test_rdp_certificate_exception_enabled"],
        )
    except ValueError:
        raise _app_error("PROTOCOL_INVALID", 503) from None
    if summary["configuration_identity"] != expected_identity:
        raise _app_error("PROTOCOL_INVALID", 503)
    return dict(summary)


def freeze_authorization(
    session: Session,
    *,
    operation_id: UUID,
    certificate_policy: str,
    certificate_exception_approval: str | None,
    company_test_rdp_certificate_exception_enabled: bool,
    source_version_marker: str,
    configuration_identity: str | None,
) -> dict[str, Any]:
    """Durably bind the first accepted policy under the operation row lock."""

    operation = _lock_operation(session, operation_id)
    if operation.active_reservation is not True:
        raise _app_error("TARGET_CHANGED")
    if certificate_policy not in _CERTIFICATE_POLICIES:
        raise _app_error("PROTOCOL_INVALID", 503)
    expected_approval = (
        CERTIFICATE_EXCEPTION_APPROVAL
        if certificate_policy == "COMPANY_TEST_VM_EXCEPTION"
        else None
    )
    if certificate_exception_approval != expected_approval:
        raise _app_error("PROTOCOL_INVALID", 503)
    if type(company_test_rdp_certificate_exception_enabled) is not bool:
        raise _app_error("PROTOCOL_INVALID", 503)
    if (
        certificate_policy == "COMPANY_TEST_VM_EXCEPTION"
        and not company_test_rdp_certificate_exception_enabled
    ):
        raise _app_error("SOURCE_CHANGED", 409)
    try:
        source_version_marker = _require_uuid_text(
            source_version_marker, field="source_version_marker"
        )
    except AppError:
        raise _app_error("SOURCE_CHANGED") from None
    from app.registration_source import configuration_identity as compute_configuration_identity

    if configuration_identity != compute_configuration_identity(
        source_version_marker,
        company_test_rdp_certificate_exception_enabled,
    ):
        raise _app_error("PROTOCOL_INVALID", 503)
    expected = {
        "certificate_policy": certificate_policy,
        "certificate_exception_approval": certificate_exception_approval,
        "company_test_rdp_certificate_exception_enabled": bool(
            company_test_rdp_certificate_exception_enabled
        ),
        "source_version_marker": source_version_marker,
        "configuration_identity": configuration_identity,
        "operation_id": str(operation.id),
        "actor_user_id": str(operation.actor_user_id),
        "proxmox_node": operation.proxmox_node,
        "proxmox_vm_id": operation.proxmox_vm_id,
        "connection_id": operation.connection_id,
    }
    existing = authorization_projection(session, operation, for_update=True)
    if existing is not None:
        if existing != expected:
            raise _app_error("TARGET_CHANGED", 409)
        return existing
    session.add(
        AuditLog(
            actor_user_id=operation.actor_user_id,
            action="RESOURCE_ONBOARDING_AUTHORIZED",
            object_type="RESOURCE_ONBOARDING_OPERATION",
            object_id=operation.id,
            result="SUCCESS",
            change_summary=expected,
        )
    )
    session.flush()
    return expected


def operation_projection(operation: ResourceOnboardingOperation) -> dict[str, Any]:
    """Public wrapper used by API and CLI serializers."""

    return _operation_projection(operation)


def _operation_identity(operation: ResourceOnboardingOperation) -> tuple[Any, ...]:
    """Freeze immutable operation/target primitives before an external RPC."""

    return (
        operation.id,
        operation.actor_user_id,
        operation.operation_key,
        _enum_value(operation.mode),
        operation.proxmox_node,
        operation.proxmox_vm_id,
        operation.pve_selection_marker,
        operation.pool_id,
        operation.dedicated_environment_id,
        operation.compatibility_key,
        operation.instance_id,
        operation.connection_id,
        operation.retry_of,
    )


def _require_operation_identity(
    operation: ResourceOnboardingOperation, expected: tuple[Any, ...]
) -> None:
    if _operation_identity(operation) != expected:
        raise _app_error("TARGET_CHANGED")


def _commit_loaded(session: Session) -> None:
    """End a transaction without expiring the primitive result we return."""

    previous = session.expire_on_commit
    session.expire_on_commit = False
    try:
        session.commit()
    finally:
        session.expire_on_commit = previous


def lock_maintenance_fence(session: Session) -> GuacamoleMaintenanceFence:
    """Lock the singleton fence, creating it for isolated local fixtures."""

    fence = session.scalar(
        select(GuacamoleMaintenanceFence)
        .where(GuacamoleMaintenanceFence.scope == FENCE_SCOPE)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if fence is not None:
        return fence
    if session.get_bind().dialect.name != "sqlite":
        # Production MySQL must receive this singleton from the additive
        # migration.  Recreating it here could silently release an orphaned
        # maintenance operation after a partial schema loss.
        raise _app_error("HOST_UNAVAILABLE", 503)
    fence = GuacamoleMaintenanceFence(scope=FENCE_SCOPE, generation=0, phase=FENCE_IDLE)
    session.add(fence)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise _app_error("HOST_UNAVAILABLE", 503) from exc
    return fence


def maintenance_fence_projection(fence: GuacamoleMaintenanceFence) -> dict[str, Any]:
    return {
        "scope": fence.scope,
        "holder_operation_id": fence.holder_operation_id,
        "generation": int(fence.generation),
        "phase": fence.phase,
        "acquired_at": fence.acquired_at,
        "released_at": fence.released_at,
    }


def assert_new_activity_allowed(
    session: Session,
    *,
    operation_id: UUID | None = None,
    target_instance_id: UUID | None = None,
    proxmox_node: str | None = None,
    proxmox_vm_id: int | None = None,
    connection_id: str | None = None,
    snapshot_operation_id: UUID | None = None,
) -> None:
    """Lock the fence and reject a new activity while maintenance owns it."""

    fence = lock_maintenance_fence(session)
    if fence.phase != FENCE_IDLE and fence.holder_operation_id != operation_id:
        raise _app_error("WORKSPACE_CONFIGURATION_MAINTENANCE")
    if target_instance_id is not None:
        from app.db.models import VmSnapshotOperation
        reserved_snapshot = session.scalar(select(VmSnapshotOperation.id).where(
            VmSnapshotOperation.active_instance_id == target_instance_id,
        ).with_for_update())
        if reserved_snapshot is not None and reserved_snapshot != snapshot_operation_id:
            raise AppError("SNAPSHOT_IN_PROGRESS", "This asset has a pending snapshot operation", 409)
    operation_table = ResourceOnboardingOperation.__table__
    operation_status = cast(operation_table.c.status, String)
    query = select(operation_table.c.id, operation_status).where(
        operation_table.c.active_reservation.is_(True),
        or_(
            operation_table.c.status.is_(None),
            operation_status.not_in(
                (
                    ResourceOnboardingStatus.COMPLETED.value,
                    ResourceOnboardingStatus.FAILED.value,
                )
            ),
        ),
    )
    targets = []
    if target_instance_id is not None:
        targets.append(ResourceOnboardingOperation.instance_id == target_instance_id)
    if proxmox_node is not None and proxmox_vm_id is not None:
        targets.append(
            (ResourceOnboardingOperation.proxmox_node == proxmox_node)
            & (ResourceOnboardingOperation.proxmox_vm_id == proxmox_vm_id)
        )
    if connection_id is not None:
        targets.append(ResourceOnboardingOperation.connection_id == connection_id)
    if not targets:
        return
    query = query.where(or_(*targets))
    if operation_id is not None:
        query = query.where(operation_table.c.id != operation_id)
    if session.execute(query.with_for_update()).first() is not None:
        raise _app_error("RESOURCE_ONBOARDING_IN_PROGRESS")


def _lock_operation(session: Session, operation_id: UUID) -> ResourceOnboardingOperation:
    operation = session.scalar(
        select(ResourceOnboardingOperation)
        .where(ResourceOnboardingOperation.id == operation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if operation is None:
        raise _app_error("OPERATION_NOT_FOUND", 404)
    return operation


def _require_effect_actor(
    session: Session, operation: ResourceOnboardingOperation
) -> None:
    actor = session.get(User, operation.actor_user_id)
    if actor is None or actor.role != UserRole.ADMIN or actor.status != UserStatus.ACTIVE:
        raise _app_error("ACTOR_NOT_AUTHORIZED", 403)
    credential = session.get(LocalCredential, actor.id)
    if credential is not None and credential.password_must_change:
        raise _app_error("ACTOR_NOT_AUTHORIZED", 403)


def _lock_fence_and_operation(
    session: Session, operation_id: UUID
) -> tuple[GuacamoleMaintenanceFence, ResourceOnboardingOperation]:
    # All maintenance transitions use fence -> operation order.  New activity
    # uses the fence before taking lease/instance locks, avoiding a COUNT-after-
    # lock race and keeping the high-level order stable.
    fence = lock_maintenance_fence(session)
    operation = _lock_operation(session, operation_id)
    return fence, operation


def _activity_reason(session: Session, instance_id: UUID | None = None) -> str | None:
    """Mirror the control-layer complement checks, including unknown states."""

    def current(query):
        return query.with_for_update(read=True) if instance_id is not None else query

    lease_table = WorkspaceLease.__table__
    lease_filter = lease_table.c.workspace_instance_id == instance_id if instance_id is not None else None
    known_lease_states = {status.value for status in WorkspaceLeaseStatus}
    active_lease_states = {status.value for status in ACTIVE_LEASE_STATUSES}
    # Select enum-backed columns through CAST(String).  A legacy/imported
    # value outside the mapped Enum must become UNKNOWN_ACTIVITY_STATE rather
    # than SQLAlchemy raising LookupError while materializing an ORM enum.
    lease_query = select(cast(lease_table.c.status, String))
    if lease_filter is not None:
        lease_query = lease_query.where(lease_filter)
    for value in session.scalars(current(lease_query)):
        value = value.value if isinstance(value, WorkspaceLeaseStatus) else value
        if value is None or value not in known_lease_states:
            return "UNKNOWN_ACTIVITY_STATE"
        if value in active_lease_states:
            return "ACTIVE_LEASE"

    slot_query = select(WorkspaceLeaseSlot.workspace_instance_id)
    if instance_id is not None:
        slot_query = slot_query.where(WorkspaceLeaseSlot.workspace_instance_id == instance_id)
    if session.scalar(current(slot_query.limit(1))) is not None:
        return "ACTIVE_LEASE_SLOT"

    session_query = select(RemoteSession.id).where(RemoteSession.disconnected_at.is_(None))
    if lease_filter is not None:
        session_query = session_query.join(WorkspaceLease, WorkspaceLease.id == RemoteSession.lease_id).where(lease_filter)
    if session.scalar(current(session_query.limit(1))) is not None:
        return "ACTIVE_REMOTE_SESSION"

    intent_table = GuacamoleLaunchIntent.__table__
    intent_query = select(cast(intent_table.c.status, String))
    if lease_filter is not None:
        intent_query = intent_query.join(
            lease_table, lease_table.c.id == intent_table.c.lease_id
        ).where(lease_filter)
    known_intent_states = {status.value for status in GuacamoleLaunchIntentStatus}
    for value in session.scalars(current(intent_query)):
        value = value.value if isinstance(value, GuacamoleLaunchIntentStatus) else value
        if value is None or value not in known_intent_states:
            return "UNKNOWN_ACTIVITY_STATE"
        if value in {GuacamoleLaunchIntentStatus.PENDING.value, GuacamoleLaunchIntentStatus.CONNECTED.value}:
            return "ACTIVE_LAUNCH_INTENT"

    transfer_table = FileTransferRecord.__table__
    transfer_query = select(cast(transfer_table.c.status, String)).join(
        lease_table, lease_table.c.id == transfer_table.c.lease_id
    )
    if lease_filter is not None:
        transfer_query = transfer_query.where(lease_filter)
    known_transfer_states = {status.value for status in TransferStatus}
    for value in session.scalars(current(transfer_query)):
        value = value.value if isinstance(value, TransferStatus) else value
        if value is None or value not in known_transfer_states:
            return "UNKNOWN_ACTIVITY_STATE"
        if value == TransferStatus.STARTED.value:
            return "ACTIVE_FILE_TRANSFER"

    claim_table = GuacamoleLaunchClaim.__table__
    claim_query = select(claim_table.c.state, claim_table.c.claim_expires_at).join(
        lease_table, lease_table.c.id == claim_table.c.lease_id
    )
    if lease_filter is not None:
        claim_query = claim_query.where(lease_filter)
    terminal_claims = {
        "CANCELLED",
        "CANCELED",
        "EXPIRED",
        "REJECTED",
        "FAILED",
        "RELEASED",
        "REVOKED",
    }
    for value, claim_expires_at in session.execute(current(claim_query)):
        if value is None:
            return "UNKNOWN_ACTIVITY_STATE"
        value = str(value)
        if value not in terminal_claims:
            if value in {"COMMITTED", "CONSUMED"}:
                return "ACTIVE_LAUNCH_CLAIM"
            if value == "AUTHORIZED":
                if claim_expires_at is None:
                    return "UNKNOWN_ACTIVITY_STATE"
                if claim_expires_at > _now():
                    return "ACTIVE_LAUNCH_CLAIM"
                continue
            return "UNKNOWN_ACTIVITY_STATE"

    revoke_table = GuacamoleRevokeOutbox.__table__
    revoke_query = select(
        revoke_table.c.required_for_release,
        revoke_table.c.release_generation,
        revoke_table.c.status,
        lease_table.c.release_generation,
    ).outerjoin(
        lease_table, lease_table.c.id == revoke_table.c.lease_id
    )
    if lease_filter is not None:
        revoke_query = revoke_query.where(lease_filter)
    terminal_revoke = {"DELIVERED", "CANCELLED", "SUCCEEDED", "FAILED"}
    known_revoke = terminal_revoke | {"READY", "IN_FLIGHT", "RETRYABLE", "DEAD_LETTER"}
    for required, release_generation, value, current_generation in session.execute(current(revoke_query)):
        if value is None or value not in known_revoke:
            return "UNKNOWN_ACTIVITY_STATE"
        if not required:
            continue
        # A required row is current only when its generation matches the
        # lease's current release generation.  A terminal row from an older
        # generation is historical housekeeping and must not block a new
        # maintenance window; a stale unfinished row remains unknown.
        if release_generation is None:
            return "UNKNOWN_ACTIVITY_STATE"
        if current_generation is None or release_generation != current_generation:
            if value in terminal_revoke:
                continue
            return "UNKNOWN_ACTIVITY_STATE"
        if value != "SUCCEEDED":
            return "UNKNOWN_ACTIVITY_STATE"
    return None


def _active_facts_for_instance(session: Session, instance_id: UUID) -> bool:
    return _activity_reason(session, instance_id) is not None


def require_connection_update_target(
    session: Session,
    instance: WorkspaceInstance,
    *,
    operation: ResourceOnboardingOperation | None = None,
) -> None:
    from app.workspaces.vm_power import matches, power_control
    from app.workspaces.network import AssetNetwork

    net = session.get(AssetNetwork, instance.id, with_for_update=True, populate_existing=True)
    if net and net.reservation:
        raise _app_error("RESOURCE_ONBOARDING_IN_PROGRESS")

    if not instance.guacamole_connection_id or (
        (instance.pool_id is None) == (instance.dedicated_environment_id is None)
    ):
        raise _app_error("TARGET_CHANGED")
    if operation is not None and (
        operation.active_reservation is not True
        or operation.mode != ResourceOnboardingMode.CREDENTIAL_UPDATE
        or operation.instance_id != instance.id
        or operation.proxmox_node != instance.proxmox_node
        or operation.proxmox_vm_id != instance.proxmox_vm_id
        or operation.connection_id != instance.guacamole_connection_id
        or operation.pool_id != instance.pool_id
        or operation.dedicated_environment_id != instance.dedicated_environment_id
        or operation.compatibility_key != instance.compatibility_key
    ):
        raise _app_error("TARGET_CHANGED")
    assert_new_activity_allowed(
        session,
        operation_id=operation.id if operation is not None else None,
        target_instance_id=instance.id,
        proxmox_node=instance.proxmox_node,
        proxmox_vm_id=instance.proxmox_vm_id,
        connection_id=instance.guacamole_connection_id,
    )
    if instance.status not in EDITABLE_CONNECTION_STATES or _active_facts_for_instance(
        session, instance.id
    ):
        raise _app_error("RESOURCE_ONBOARDING_IN_PROGRESS")
    if session.scalar(
        select(WorkspaceCollaboration.id)
        .where(
            WorkspaceCollaboration.instance_id == instance.id,
            or_(
                WorkspaceCollaboration.active_parent_id.is_not(None),
                WorkspaceCollaboration.state != "closed",
                WorkspaceCollaboration.release_after_close.is_(True),
                WorkspaceCollaboration.activated_at.is_not(None)
                & or_(
                    WorkspaceCollaboration.close_runtime_generation.is_(None),
                    WorkspaceCollaboration.close_witness_id.is_(None),
                    WorkspaceCollaboration.stop_operation_id.is_(None),
                    WorkspaceCollaboration.stop_generation.is_(None),
                ),
            ),
        )
        .limit(1)
        .with_for_update()
    ) is not None:
        raise _app_error("RESOURCE_ONBOARDING_IN_PROGRESS")
    control = power_control(session, instance.id, lock=True)
    if control and (
        control.wake_request_id is not None
        or control.phase not in {"ONLINE", "IDLE", "PARKED", "DORMANT"}
        or (control.phase in {"PARKED", "DORMANT"} and not matches(control, instance))
    ):
        raise AppError("INSTANCE_POWER_OPERATION", "Managed power operation is pending", 409)


def lock_connection_update_target(
    session: Session, operation: ResourceOnboardingOperation
) -> WorkspaceInstance:
    lock_maintenance_fence(session)
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == operation.instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if instance is None:
        raise _app_error("TARGET_CHANGED")
    require_connection_update_target(session, instance, operation=operation)
    return instance


def require_update_source(
    session: Session, operation: ResourceOnboardingOperation, instance: WorkspaceInstance
) -> str:
    source, policy = connection_update_source(session, instance)
    if operation.source_version_marker != source.marker:
        raise _app_error("SOURCE_CHANGED")
    frozen = authorization_projection(session, operation)
    if frozen is not None and (
        frozen["certificate_policy"] != policy or frozen["source_version_marker"] != source.marker
    ):
        raise _app_error("SOURCE_CHANGED")
    return policy


def _maintenance_has_active_facts(session: Session) -> bool:
    """Check all current activity after the singleton fence is locked."""

    from app.db.models import VmSnapshotOperation

    if session.scalar(
        select(ResourceOnboardingOperation.id)
        .join(AuditLog, AuditLog.object_id == ResourceOnboardingOperation.id)
        .where(
            ResourceOnboardingOperation.active_reservation.is_(True),
            AuditLog.object_type == "RESOURCE_ONBOARDING_OPERATION",
            AuditLog.action == _ASSET_BEGIN,
        )
        .limit(1)
        .with_for_update()
    ) is not None:
        return True
    return _activity_reason(session) is not None or session.scalar(select(VmSnapshotOperation.id).where(
        VmSnapshotOperation.active_instance_id.is_not(None)).limit(1).with_for_update()) is not None


def _assignment_check(
    session: Session,
    *,
    pool_id: UUID | None,
    dedicated_environment_id: UUID | None,
    compatibility_key: str | None,
    pool_config_version: str | None = None,
) -> str | None:
    if (pool_id is None) == (dedicated_environment_id is None):
        raise _app_error("INVALID_INPUT", 422)
    if pool_id is not None:
        # A versioned submission accepts the currently locked pool configuration.
        # Earlier authentication reads may already have opened a MySQL snapshot.
        pool = (
            session.scalar(
                select(WorkspacePool)
                .where(WorkspacePool.id == pool_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if pool_config_version is not None
            else session.get(WorkspacePool, pool_id)
        )
        if pool is None or not pool.compatibility_key or not pool.compatibility_key.strip():
            raise AppError(
                "WORKSPACE_COMPATIBILITY_UNAVAILABLE",
                "Workspace assignment is unavailable",
                422,
            )
        if (
            pool_config_version is not None
            and pool_config_version != pool_configuration_version(pool)
        ):
            raise AppError(
                "WORKSPACE_POOL_CONFIGURATION_CHANGED",
                "Workspace pool configuration changed; reload and retry",
                409,
            )
        if compatibility_key is not None and compatibility_key != pool.compatibility_key:
            raise AppError(
                "WORKSPACE_COMPATIBILITY_INVALID", "Workspace assignment is invalid", 422
            )
        return pool.compatibility_key
    else:
        if pool_config_version is not None:
            raise _app_error("INVALID_INPUT", 422)
        environment = session.get(RemoteEnvironment, dedicated_environment_id)
        if environment is None:
            raise AppError("REMOTE_ENVIRONMENT_NOT_FOUND", "Remote environment not found", 404)
        if environment.workspace_policy != WorkspacePolicy.DEDICATED:
            raise _app_error("INVALID_INPUT", 422)
    return compatibility_key


def _metadata_fingerprint(
    *,
    mode: OnboardingMode,
    proxmox_node: str | None,
    proxmox_vm_id: int | None,
    pve_selection_marker: str | None,
    pool_id: UUID | None,
    dedicated_environment_id: UUID | None,
    compatibility_key: str | None,
    instance_id: UUID | None,
    retry_of: UUID | None,
    pool_config_version: str | None = None,
    vm_power_enabled: bool = True,
    connection_revision: str | None = None,
) -> str:
    value = {
        "mode": mode.value,
        "proxmox_node": proxmox_node,
        "proxmox_vm_id": proxmox_vm_id,
        "pve_selection_marker": pve_selection_marker,
        "pool_id": str(pool_id) if pool_id else None,
        "dedicated_environment_id": str(dedicated_environment_id)
        if dedicated_environment_id
        else None,
        "compatibility_key": compatibility_key,
        "instance_id": str(instance_id) if instance_id else None,
        "retry_of": str(retry_of) if retry_of else None,
    }
    if pool_config_version is not None:
        value["pool_config_version"] = pool_config_version
    if connection_revision is not None:
        if mode != OnboardingMode.CREDENTIAL_UPDATE:
            raise _app_error("INVALID_INPUT", 422)
        value["connection_revision"] = _require_marker(connection_revision)
    # Preserve the existing replay key for older requests using the default.
    if not vm_power_enabled:
        value["vm_power_enabled"] = False
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _require_legacy_correction(session: Session, instance: WorkspaceInstance) -> None:
    edited = session.scalar(
        select(ResourceOnboardingOperation.id)
        .join(AuditLog, AuditLog.object_id == ResourceOnboardingOperation.id)
        .where(
            ResourceOnboardingOperation.connection_id == instance.guacamole_connection_id,
            ResourceOnboardingOperation.status == ResourceOnboardingStatus.COMPLETED,
            AuditLog.action == _ASSET_FINISH,
            AuditLog.result == "SUCCESS",
        )
        .limit(1)
        .with_for_update(read=True)
    )
    if edited:
        raise _app_error("SOURCE_CHANGED")
    if instance.status != WorkspaceInstanceStatus.MAINTENANCE or not session.scalar(
        select(ResourceOnboardingOperation.id)
        .where(
            ResourceOnboardingOperation.result_instance_id == instance.id,
            ResourceOnboardingOperation.mode == ResourceOnboardingMode.CREATE,
            ResourceOnboardingOperation.status == ResourceOnboardingStatus.COMPLETED,
        )
        .limit(1)
        .with_for_update(read=True)
    ):
        raise _app_error("SOURCE_CHANGED")


def verify_update_revision(
    session: Session, operation: ResourceOnboardingOperation, revision: str | None
) -> None:
    expected = _metadata_fingerprint(
        mode=OnboardingMode.CREDENTIAL_UPDATE,
        proxmox_node=operation.proxmox_node,
        proxmox_vm_id=operation.proxmox_vm_id,
        pve_selection_marker=operation.pve_selection_marker,
        pool_id=None,
        dedicated_environment_id=None,
        compatibility_key=None,
        instance_id=operation.instance_id,
        retry_of=operation.retry_of,
        connection_revision=revision,
    )
    if expected != operation.metadata_fingerprint:
        raise _app_error("CREDENTIAL_INPUT_CONFLICT")
    if revision is None:
        _require_legacy_correction(session, lock_connection_update_target(session, operation))


_ASSET_BEGIN = "RESOURCE_ONBOARDING_ASSET_UPDATE_STARTED"
_ASSET_FINISH = "RESOURCE_ONBOARDING_ASSET_UPDATE_FINISHED"


def _check_edit_assignment(session: Session, instance: WorkspaceInstance) -> None:
    from app.workspaces.assets import (
        WINDOWS_ASSET_INVENTORY_KEY,
        WINDOWS_ASSET_INVENTORY_NAME,
        WINDOWS_ASSET_INVENTORY_POOL_ID,
    )

    if instance.pool_id == WINDOWS_ASSET_INVENTORY_POOL_ID:
        pool = session.get(WorkspacePool, instance.pool_id, with_for_update=True, populate_existing=True)
        if (
            pool is None or pool.enabled or pool.pool_type != "SHARED"
            or pool.name != WINDOWS_ASSET_INVENTORY_NAME
            or pool.compatibility_key != WINDOWS_ASSET_INVENTORY_KEY
        ):
            raise _app_error("TARGET_CHANGED")
    elif instance.pool_id is not None:
        pool = session.get(WorkspacePool, instance.pool_id, with_for_update=True, populate_existing=True)
        if not pool or not (pool.compatibility_key or "").strip() or instance.compatibility_key != pool.compatibility_key:
            raise AppError("WORKSPACE_COMPATIBILITY_INVALID", "Invalid pool assignment", 409)
    else:
        environment = session.get(
            RemoteEnvironment, instance.dedicated_environment_id,
            with_for_update=True, populate_existing=True,
        )
        if (
            not environment or environment.workspace_policy != WorkspacePolicy.DEDICATED
            or environment.workspace_pool_id is not None
        ):
            raise _app_error("TARGET_CHANGED")


def asset_update_projection(
    session: Session, operation: ResourceOnboardingOperation
) -> dict[str, Any] | None:
    if operation.mode != ResourceOnboardingMode.CREDENTIAL_UPDATE:
        return None
    records = list(session.scalars(
        select(AuditLog).where(
            AuditLog.object_type == "RESOURCE_ONBOARDING_OPERATION",
            AuditLog.object_id == operation.id,
            AuditLog.action.in_((_ASSET_BEGIN, _ASSET_FINISH)),
        ).limit(3)
    ))
    if not records:
        return None
    phases = {item.action: item.change_summary for item in records}
    if len(records) != len(phases) or _ASSET_BEGIN not in phases:
        raise _app_error("CONFIRMATION_REQUIRED")
    for record in records:
        data = record.change_summary
        if (
            record.actor_user_id != operation.actor_user_id
            or not isinstance(data, dict)
            or set(data) != ASSET_UPDATE_PROJECTION_FIELDS | {"instance_id"}
            or data["instance_id"] != str(operation.instance_id)
        ):
            raise _app_error("TARGET_CHANGED")
        verify_update_revision(session, operation, _require_marker(data["connection_revision"]))
        if record.action == _ASSET_BEGIN:
            if data["outcome"] != "PENDING" or data["applied_revision"] is not None:
                raise _app_error("CONFIRMATION_REQUIRED")
        elif data["outcome"] == "APPLIED":
            _require_marker(data["applied_revision"])
            if operation.status != ResourceOnboardingStatus.COMPLETED or operation.result_instance_id != operation.instance_id:
                raise _app_error("CONFIRMATION_REQUIRED")
        elif (
            data["outcome"] != "NOT_APPLIED" or data["applied_revision"] is not None
            or operation.status != ResourceOnboardingStatus.FAILED
        ):
            raise _app_error("CONFIRMATION_REQUIRED")
    if (_ASSET_FINISH in phases) != (_enum_value(operation.status) in TERMINAL_STATUSES):
        raise _app_error("CONFIRMATION_REQUIRED")
    chosen = phases.get(_ASSET_FINISH, phases[_ASSET_BEGIN])
    return {key: chosen[key] for key in ASSET_UPDATE_PROJECTION_FIELDS}


def transition_asset_update(
    session: Session,
    *,
    operation_id: UUID,
    connection_revision: str,
    outcome: str = "PENDING",
    applied_revision: str | None = None,
    observed_marker: str | None = None,
) -> tuple[ResourceOnboardingOperation, dict[str, Any]]:
    """A credential-only update retains the asset reservation, never the global fence."""
    fence, operation = _lock_fence_and_operation(session, operation_id)
    if operation.mode != ResourceOnboardingMode.CREDENTIAL_UPDATE or operation.instance_id is None:
        raise _app_error("TARGET_CHANGED")
    verify_update_revision(session, operation, _require_marker(connection_revision))
    if outcome == "APPLIED":
        _require_marker(applied_revision)
        if applied_revision == connection_revision:
            raise _app_error("SOURCE_CHANGED")
    elif outcome not in {"NOT_APPLIED", "PENDING"} or applied_revision is not None:
        raise _app_error("PROTOCOL_INVALID")
    proof = dict(connection_revision=connection_revision, outcome=outcome, applied_revision=applied_revision)
    recorded = asset_update_projection(session, operation)
    if _enum_value(operation.status) in TERMINAL_STATUSES:
        if not recorded or (outcome != "PENDING" and recorded != proof):
            raise _app_error("CONFIRMATION_REQUIRED")
        return operation, recorded
    if fence.phase != FENCE_IDLE or fence.holder_operation_id is not None:
        raise _app_error("WORKSPACE_CONFIGURATION_MAINTENANCE")
    if not operation.credentials_received or operation.active_reservation is not True:
        raise _app_error("TARGET_CHANGED")
    _require_effect_actor(session, operation)
    instance = lock_connection_update_target(session, operation)
    _check_edit_assignment(session, instance)
    if outcome != "NOT_APPLIED":
        if observed_marker != operation.pve_selection_marker:
            raise _app_error("TARGET_CHANGED")
        if authorization_projection(session, operation, for_update=True) is None:
            raise _app_error("ACTOR_NOT_AUTHORIZED")
        require_update_source(session, operation, instance)
    if recorded:
        if recorded["outcome"] != "PENDING" or recorded["connection_revision"] != connection_revision:
            raise _app_error("CONFIRMATION_REQUIRED")
        if outcome == "PENDING":
            if operation.status == ResourceOnboardingStatus.NEEDS_ATTENTION:
                operation.status = ResourceOnboardingStatus.APPLYING
                operation.stage = ResourceOnboardingStage.VERIFYING_JAVA
                operation.reason_code = "NONE"
                _commit_loaded(session)
            return operation, recorded
    elif outcome != "PENDING" or operation.status not in {
        ResourceOnboardingStatus.QUEUED,
        ResourceOnboardingStatus.WAITING_FOR_IDLE,
        ResourceOnboardingStatus.NEEDS_ATTENTION,
    }:
        raise _app_error("CONFIRMATION_REQUIRED")
    if outcome == "PENDING":
        operation.status = ResourceOnboardingStatus.APPLYING
        operation.stage = ResourceOnboardingStage.APPLYING_CATALOG
    elif outcome == "APPLIED":
        operation.status = ResourceOnboardingStatus.COMPLETED
        operation.stage = ResourceOnboardingStage.COMPLETED
        operation.result_instance_id = instance.id
        operation.active_reservation = None
        _append_audit(session, actor_user_id=operation.actor_user_id, operation=operation,
                      action="RESOURCE_ONBOARDING_CREDENTIALS_REGISTERED")
    else:
        operation.status = ResourceOnboardingStatus.FAILED
        operation.stage = ResourceOnboardingStage.FAILED
        operation.active_reservation = None
    operation.reason_code = "CONFIG_FAILED" if outcome == "NOT_APPLIED" else "NONE"
    session.add(AuditLog(
        actor_user_id=operation.actor_user_id,
        action=_ASSET_BEGIN if outcome == "PENDING" else _ASSET_FINISH,
        object_type="RESOURCE_ONBOARDING_OPERATION",
        object_id=operation.id,
        result="FAILURE" if outcome == "NOT_APPLIED" else "SUCCESS",
        change_summary={**proof, "instance_id": str(instance.id)},
    ))
    _commit_loaded(session)
    return operation, proof


def create_operation(
    session: Session,
    *,
    actor_user_id: UUID,
    operation_key: UUID,
    mode: OnboardingMode,
    proxmox_node: str | None,
    proxmox_vm_id: int | None,
    pve_selection_marker: str | None,
    pool_id: UUID | None,
    dedicated_environment_id: UUID | None,
    compatibility_key: str | None,
    instance_id: UUID | None,
    retry_of: UUID | None,
    pool_config_version: str | None = None,
    vm_power_enabled: bool = True,
    connection_revision: str | None = None,
) -> ResourceOnboardingOperation:
    """Reserve one target and create/replay its secret-free operation row."""

    if not isinstance(mode, OnboardingMode):
        mode = OnboardingMode(str(mode))
    key_text = str(operation_key)
    _require_uuid_text(key_text, field="operation_key")
    instance: WorkspaceInstance | None = None
    fingerprint_pool_id = pool_id
    fingerprint_dedicated_environment_id = dedicated_environment_id
    fingerprint_compatibility_key = compatibility_key
    if mode == OnboardingMode.CREATE:
        if proxmox_node is None or proxmox_vm_id is None or pve_selection_marker is None:
            raise _app_error("INVALID_INPUT", 422)
        proxmox_node = _require_node(proxmox_node)
        if type(proxmox_vm_id) is not int or proxmox_vm_id < 0 or proxmox_vm_id > 2**31 - 1:
            raise _app_error("INVALID_INPUT", 422)
        pve_selection_marker = _require_marker(pve_selection_marker)
        if instance_id is not None:
            raise _app_error("INVALID_INPUT", 422)
    else:
        if instance_id is None:
            raise _app_error("INVALID_INPUT", 422)
        lock_maintenance_fence(session)
        instance = session.scalar(
            select(WorkspaceInstance)
            .where(WorkspaceInstance.id == instance_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if instance is None:
            raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
        proxmox_node = instance.proxmox_node
        proxmox_vm_id = instance.proxmox_vm_id
        if pve_selection_marker is None:
            # The API computes this from a fresh PVE observation outside the
            # reservation transaction.  Never substitute the business
            # MAINTENANCE state for the PVE RUNNING/STOPPED marker.
            raise _app_error("TARGET_CHANGED")
        _require_marker(pve_selection_marker)
        # Persist the immutable original assignment on the update operation;
        # the metadata fingerprint still uses the public request shape where
        # assignment fields are omitted, preserving same-key replay semantics.
        pool_id = instance.pool_id
        dedicated_environment_id = instance.dedicated_environment_id
        compatibility_key = instance.compatibility_key
        fingerprint_pool_id = None
        fingerprint_dedicated_environment_id = None
        fingerprint_compatibility_key = None

    fingerprint = _metadata_fingerprint(
        mode=mode,
        proxmox_node=proxmox_node,
        proxmox_vm_id=proxmox_vm_id,
        pve_selection_marker=pve_selection_marker,
        pool_id=fingerprint_pool_id,
        dedicated_environment_id=fingerprint_dedicated_environment_id,
        compatibility_key=fingerprint_compatibility_key,
        instance_id=instance_id,
        retry_of=retry_of,
        pool_config_version=pool_config_version,
        vm_power_enabled=vm_power_enabled,
        connection_revision=connection_revision,
    )
    operation_filter = (
        ResourceOnboardingOperation.actor_user_id == actor_user_id,
        ResourceOnboardingOperation.operation_key == key_text,
    )
    if mode == OnboardingMode.CREATE:
        # An absent operation key has no row to lock. Taking a gap lock here
        # deadlocks two new submissions when one is waiting for the same pool.
        # The operation-key unique constraint arbitrates concurrent inserts.
        existing_id = session.scalar(
            select(ResourceOnboardingOperation.id).where(*operation_filter)
        )
        existing = _lock_operation(session, existing_id) if existing_id is not None else None
    else:
        existing = session.scalar(
            select(ResourceOnboardingOperation).where(*operation_filter).with_for_update()
        )
    if existing is not None:
        if existing.metadata_fingerprint != fingerprint:
            raise _app_error("CREDENTIAL_INPUT_CONFLICT")
        if (
            instance is not None
            and connection_revision is None
            and existing.status == ResourceOnboardingStatus.AWAITING_INPUT
        ):
            _require_legacy_correction(session, instance)
        # A same-key replay must not leave the FOR UPDATE row lock open for
        # the caller's subsequent root RPC.  The caller re-locks the newest
        # row after the reply; this commit only ends this read/replay scope.
        _commit_loaded(session)
        return existing

    if mode == OnboardingMode.CREATE:
        compatibility_key = _assignment_check(
            session,
            pool_id=pool_id,
            dedicated_environment_id=dedicated_environment_id,
            compatibility_key=compatibility_key,
            pool_config_version=pool_config_version,
        )

    if mode == OnboardingMode.CREATE and session.scalar(
        select(WorkspaceInstance.id)
        .where(
            WorkspaceInstance.proxmox_node == proxmox_node,
            WorkspaceInstance.proxmox_vm_id == proxmox_vm_id,
        )
        .with_for_update()
    ) is not None:
        raise _app_error("TARGET_RESERVATION_CONFLICT")

    source_version_marker = None
    connection_id = None
    if mode == OnboardingMode.CREDENTIAL_UPDATE and instance is not None:
        if connection_revision is None:
            _require_legacy_correction(session, instance)
        require_connection_update_target(session, instance)
        if connection_revision is not None:
            _check_edit_assignment(session, instance)
        source, _policy = connection_update_source(session, instance)
        source_version_marker = source.marker
        connection_id = instance.guacamole_connection_id
        vm_power_enabled = instance.vm_power_enabled
    elif mode == OnboardingMode.CREATE:
        # The CID is a new, non-secret durable identity.  Host authorization
        # may only publish this reserved identity for a VM absent from the
        # approved source; an existing declaration is a fail-closed conflict.
        connection_id = f"onboarding-{uuid4()}"
    operation = ResourceOnboardingOperation(
        actor_user_id=actor_user_id,
        operation_key=key_text,
        mode=ResourceOnboardingMode(mode.value),
        proxmox_node=proxmox_node or "",
        proxmox_vm_id=int(proxmox_vm_id or 0),
        pve_selection_marker=pve_selection_marker or ("0" * 64),
        source_version_marker=source_version_marker,
        pool_id=pool_id,
        dedicated_environment_id=dedicated_environment_id,
        compatibility_key=compatibility_key,
        instance_id=instance_id,
        active_reservation=True,
        connection_id=connection_id,
        metadata_fingerprint=fingerprint,
        vm_power_enabled=vm_power_enabled,
        retry_of=retry_of,
        status=ResourceOnboardingStatus.AWAITING_INPUT,
        stage=ResourceOnboardingStage.AWAITING_INPUT,
        reason_code="INPUT_REQUIRED",
    )
    session.add(operation)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        existing = session.scalar(
            select(ResourceOnboardingOperation).where(
                ResourceOnboardingOperation.actor_user_id == actor_user_id,
                ResourceOnboardingOperation.operation_key == key_text,
            )
        )
        if existing is not None and existing.metadata_fingerprint == fingerprint:
            _commit_loaded(session)
            return existing
        raise _app_error("TARGET_RESERVATION_CONFLICT") from exc
    _append_audit(
        session,
        actor_user_id=actor_user_id,
        action="RESOURCE_ONBOARDING_RESERVED",
        operation=operation,
        result="SUCCESS",
    )
    _commit_loaded(session)
    return operation


def _append_audit(
    session: Session,
    *,
    actor_user_id: UUID | None,
    action: str,
    operation: ResourceOnboardingOperation,
    result: str = "SUCCESS",
    reason_code: str | None = None,
) -> None:
    summary: dict[str, Any] = {"mode": _enum_value(operation.mode)}
    if reason_code:
        summary["reason_code"] = reason_code
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            object_type="RESOURCE_ONBOARDING_OPERATION",
            object_id=operation.id,
            result=result,
            change_summary=summary,
        )
    )


def _validate_host_reason(reason_code: str | None) -> str:
    code = reason_code or "NONE"
    if code not in REASON_CODES:
        raise _app_error("PROTOCOL_INVALID", 503)
    return code


def _validate_reply_operation_id(reply: Mapping[str, Any], operation_id: UUID) -> None:
    value = reply.get("operation_id")
    if value != str(operation_id):
        raise _app_error("PROTOCOL_INVALID", 503)


def _validate_host_reply(reply: Mapping[str, Any], operation_id: UUID) -> None:
    """Validate the finite projection before applying any DB state."""

    _validate_reply_operation_id(reply, operation_id)
    status = reply.get("status")
    stage = reply.get("stage")
    reason_code = reply.get("reason_code") or "NONE"
    sequence = reply.get("sequence")
    if (
        status not in PUBLIC_STATUSES
        or stage not in {item.value for item in OnboardingStage}
        or type(sequence) is not int
        or sequence < 0
    ):
        raise _app_error("PROTOCOL_INVALID", 503)
    _validate_host_reason(reason_code)


def apply_host_projection(
    session: Session,
    *,
    operation_id: UUID,
    sequence: int | None = None,
    status: str | None = None,
    stage: str | None = None,
    reason_code: str | None = None,
    credentials_received: bool | None = None,
    confirmed_missing_input: bool = False,
) -> ResourceOnboardingOperation:
    """Apply a bounded host projection, rejecting stale sequence regression."""

    fence = (
        lock_maintenance_fence(session)
        if status == ResourceOnboardingStatus.FAILED.value
        else None
    )
    operation = _lock_operation(session, operation_id)
    if reason_code == "INPUT_NOT_RECEIVED":
        if (
            not confirmed_missing_input
            or operation.mode != ResourceOnboardingMode.CREDENTIAL_UPDATE
            or operation.instance_id is None
            or operation.result_instance_id is not None
            or operation.credentials_received is not False
            or credentials_received is not False
            or type(sequence) is not int or sequence != 1
            or status != "FAILED" or stage != "FAILED"
            or fence is None or fence.holder_operation_id == operation.id
        ):
            raise _app_error("PROTOCOL_INVALID", 503)
        if (
            operation.status == ResourceOnboardingStatus.FAILED
            and operation.stage == ResourceOnboardingStage.FAILED
            and operation.reason_code == "INPUT_NOT_RECEIVED"
            and operation.last_host_sequence == 1
            and operation.active_reservation is None
        ):
            return operation
        if (
            operation.status != ResourceOnboardingStatus.AWAITING_INPUT
            or operation.stage != ResourceOnboardingStage.AWAITING_INPUT
            or operation.last_host_sequence != 0
            or operation.active_reservation is not True
            or authorization_projection(session, operation, for_update=True) is not None
            or asset_update_projection(session, operation) is not None
        ):
            raise _app_error("PROTOCOL_INVALID", 503)
    preserve_registered_stage = False
    if sequence is not None:
        if type(sequence) is not int or sequence < 0:
            raise _app_error("PROTOCOL_INVALID", 503)
        if sequence <= operation.last_host_sequence:
            return operation
        operation.last_host_sequence = sequence
    if status is not None:
        if status not in PUBLIC_STATUSES:
            raise _app_error("PROTOCOL_INVALID", 503)
        current = _enum_value(operation.status)
        if current == ResourceOnboardingStatus.COMPLETED.value:
            if status != ResourceOnboardingStatus.COMPLETED.value:
                raise _app_error("PROTOCOL_INVALID", 503)
            if stage is not None and stage != ResourceOnboardingStage.COMPLETED.value:
                raise _app_error("PROTOCOL_INVALID", 503)
            if reason_code is not None:
                _validate_host_reason(reason_code)
            # A later host sequence may be the final transition after the
            # backend end-maintenance commit.  Preserve the committed result
            # and fence projection while acknowledging the idempotent poll.
            return operation
        if current == ResourceOnboardingStatus.FAILED.value:
            if status != ResourceOnboardingStatus.FAILED.value:
                raise _app_error("PROTOCOL_INVALID", 503)
            if stage is not None and stage != ResourceOnboardingStage.FAILED.value:
                raise _app_error("PROTOCOL_INVALID", 503)
            if reason_code is not None:
                _validate_host_reason(reason_code)
            return operation
        registered_witness = (
            operation.result_instance_id is not None
            and _enum_value(operation.stage) == ResourceOnboardingStage.REGISTERED.value
            and current
            in {
                ResourceOnboardingStatus.REGISTERING.value,
                ResourceOnboardingStatus.NEEDS_ATTENTION.value,
            }
        )
        if registered_witness:
            # The DB registration transaction is the domain witness.  Root
            # polls may move through ENDING_MAINTENANCE or report an effect
            # failure while the final DB end transaction is still pending;
            # retain REGISTERED so a lawful confirmation can finish it.
            preserve_registered_stage = True
            if status in {
                ResourceOnboardingStatus.FAILED.value,
                ResourceOnboardingStatus.COMPLETED.value,
                ResourceOnboardingStatus.NEEDS_ATTENTION.value,
            }:
                operation.status = ResourceOnboardingStatus.NEEDS_ATTENTION
                if reason_code in (None, "NONE"):
                    reason_code = (
                        "CONFIRMATION_REQUIRED"
                        if status == ResourceOnboardingStatus.COMPLETED.value
                        else "CONFIG_EFFECT_UNKNOWN"
                    )
            elif status in {
                ResourceOnboardingStatus.QUEUED.value,
                ResourceOnboardingStatus.WAITING_FOR_IDLE.value,
                ResourceOnboardingStatus.APPLYING.value,
                ResourceOnboardingStatus.REGISTERING.value,
            }:
                if current == ResourceOnboardingStatus.NEEDS_ATTENTION.value:
                    operation.status = ResourceOnboardingStatus.REGISTERING
                    if reason_code in (None, "NONE"):
                        reason_code = "NONE"
            else:
                raise _app_error("PROTOCOL_INVALID", 503)
        elif current == ResourceOnboardingStatus.NEEDS_ATTENTION.value:
            recoverable = {
                ResourceOnboardingStatus.QUEUED.value,
                ResourceOnboardingStatus.WAITING_FOR_IDLE.value,
                ResourceOnboardingStatus.APPLYING.value,
                ResourceOnboardingStatus.REGISTERING.value,
            }
            if status not in recoverable and status not in TERMINAL_STATUSES:
                raise _app_error("PROTOCOL_INVALID", 503)
        elif _STATUS_ORDER[status] < _STATUS_ORDER[current]:
            raise _app_error("PROTOCOL_INVALID", 503)
        if not registered_witness and status in TERMINAL_STATUSES:
            # COMPLETED is legal only through end-maintenance.  A FAILED
            # report may become terminal only before any effect/maintenance;
            # otherwise both reservation and a held fence remain attention
            # state for confirmation.
            refused_edit = (
                operation.mode == ResourceOnboardingMode.CREDENTIAL_UPDATE
                and current == ResourceOnboardingStatus.AWAITING_INPUT.value
                and credentials_received is False
                and operation.credentials_received is False
                and sequence == 1
                and stage == ResourceOnboardingStage.FAILED.value
                and reason_code in {"TARGET_CHANGED", "SOURCE_CHANGED", "INPUT_NOT_RECEIVED"}
                and fence is not None
                and fence.holder_operation_id != operation.id
            )
            pre_effect_failure = (
                status == ResourceOnboardingStatus.FAILED.value
                and fence is not None
                and (fence.phase == FENCE_IDLE or refused_edit)
                and current
                in {
                    ResourceOnboardingStatus.AWAITING_INPUT.value,
                    ResourceOnboardingStatus.QUEUED.value,
                    ResourceOnboardingStatus.WAITING_FOR_IDLE.value,
                }
                and asset_update_projection(session, operation) is None
            )
            if pre_effect_failure:
                operation.status = ResourceOnboardingStatus.FAILED
                operation.stage = ResourceOnboardingStage.FAILED
                operation.active_reservation = None
                if reason_code in (None, "NONE"):
                    reason_code = "CONFIG_FAILED"
                if operation.mode == ResourceOnboardingMode.CREDENTIAL_UPDATE:
                    _append_audit(
                        session,
                        actor_user_id=operation.actor_user_id,
                        action="RESOURCE_ONBOARDING_UPDATE_FAILED",
                        operation=operation,
                        result="FAILURE",
                        reason_code=reason_code,
                    )
            else:
                operation.status = ResourceOnboardingStatus.NEEDS_ATTENTION
                operation.stage = ResourceOnboardingStage.NEEDS_ATTENTION
                if reason_code in (None, "NONE"):
                    reason_code = (
                        "CONFIRMATION_REQUIRED"
                        if status == ResourceOnboardingStatus.COMPLETED.value
                        else "CONFIG_EFFECT_UNKNOWN"
                    )
        elif not registered_witness:
            operation.status = ResourceOnboardingStatus(status)
    if stage is not None:
        if stage not in {item.value for item in OnboardingStage}:
            raise _app_error("PROTOCOL_INVALID", 503)
        if status not in TERMINAL_STATUSES and not preserve_registered_stage:
            operation.stage = ResourceOnboardingStage(stage)
    if reason_code is not None:
        operation.reason_code = _validate_host_reason(reason_code)
    if credentials_received is not None:
        operation.credentials_received = bool(credentials_received)
    return operation


def submit_credentials(
    session: Session,
    *,
    operation_id: UUID,
    credentials: Mapping[str, Any],
    rpc: OnboardingRpcClient,
) -> ResourceOnboardingOperation:
    """Send credentials over one bounded RPC and persist only safe ACK state."""

    operation = session.get(ResourceOnboardingOperation, operation_id)
    if operation is None:
        raise _app_error("OPERATION_NOT_FOUND", 404)
    expected_identity = _operation_identity(operation)
    if _enum_value(operation.status) in TERMINAL_STATUSES:
        # A terminal replay still goes to the root peer for private HMAC
        # comparison; the API cannot decide whether a replacement password is
        # the same and must never persist it.
        pass
    # End the ORM transaction before the socket call.  The root may need the
    # same operation row for preflight/confirm, so holding this session's
    # transaction would turn a bounded RPC into a lock cycle on MySQL.
    session.rollback()
    try:
        reply = rpc.submit(operation_id, credentials)
    except OnboardingRpcError as error:
        operation = _lock_operation(session, operation_id)
        _require_operation_identity(operation, expected_identity)
        if error.code == "CREDENTIAL_INPUT_CONFLICT":
            # The rejected replay says nothing about the original job's
            # progress. Preserve that job and reject only this input.
            _commit_loaded(session)
            raise _app_error(error.code, 409) from None
        if _enum_value(operation.status) in TERMINAL_STATUSES:
            _commit_loaded(session)
            if error.code in {"CREDENTIAL_INPUT_CONFLICT", "TARGET_CHANGED", "SOURCE_CHANGED"}:
                raise _app_error(error.code, 409) from None
            raise _app_error(error.code, 503) from None
        operation.reason_code = _validate_host_reason(error.code)
        if error.code in {"CREDENTIAL_INPUT_CONFLICT", "TARGET_CHANGED", "SOURCE_CHANGED"}:
            operation.status = ResourceOnboardingStatus.NEEDS_ATTENTION
            operation.stage = ResourceOnboardingStage.NEEDS_ATTENTION
        _commit_loaded(session)
        if error.code == "PROTOCOL_INVALID":
            raise _app_error(error.code, 503) from None
        return operation
    _validate_host_reply(reply, operation_id)
    if reply["status"] == OnboardingStatus.FAILED.value:
        lock_maintenance_fence(session)
    operation = _lock_operation(session, operation_id)
    _require_operation_identity(operation, expected_identity)
    if reply.get("accepted") is False and (
        "revision" not in credentials
        or operation.mode != ResourceOnboardingMode.CREDENTIAL_UPDATE
        or operation.credentials_received
        or operation.status not in {
            ResourceOnboardingStatus.AWAITING_INPUT, ResourceOnboardingStatus.FAILED
        }
    ):
        raise _app_error("PROTOCOL_INVALID", 503)
    if _enum_value(operation.status) in TERMINAL_STATUSES:
        # A trusted root ACK may race the final DB transaction.  Once the
        # database has committed a terminal result, preserve that result and
        # only acknowledge the valid, HMAC-checked replay projection.
        _commit_loaded(session)
        return operation
    initial_durable_ack = (
        reply.get("accepted") is True
        and reply["sequence"] == 0
        and operation.last_host_sequence == 0
        and _enum_value(operation.status) == ResourceOnboardingStatus.AWAITING_INPUT.value
        and operation.credentials_received is False
        and reply["status"] == OnboardingStatus.QUEUED.value
        and reply["stage"] == OnboardingStage.ACCEPTED.value
    )
    operation = apply_host_projection(
        session,
        operation_id=operation_id,
        sequence=None if initial_durable_ack else reply["sequence"],
        status=reply["status"],
        stage=reply["stage"],
        reason_code=reply.get("reason_code") or "NONE",
        credentials_received=reply.get("accepted") is not False,
    )
    _commit_loaded(session)
    return operation


def confirm_operation(
    session: Session, *, operation_id: UUID, rpc: OnboardingRpcClient, resolve_input: bool = False
) -> ResourceOnboardingOperation:
    operation = session.get(ResourceOnboardingOperation, operation_id)
    if operation is None:
        raise _app_error("OPERATION_NOT_FOUND", 404)
    if resolve_input and operation.mode != ResourceOnboardingMode.CREDENTIAL_UPDATE:
        raise _app_error("INVALID_INPUT", 422)
    expected_identity = _operation_identity(operation)
    session.rollback()
    try:
        reply = rpc.resolve_input(operation_id) if resolve_input else rpc.confirm(operation_id)
    except OnboardingRpcError as error:
        operation = _lock_operation(session, operation_id)
        _require_operation_identity(operation, expected_identity)
        if _enum_value(operation.status) not in TERMINAL_STATUSES:
            operation.reason_code = _validate_host_reason(error.code)
        _commit_loaded(session)
        return operation
    _validate_reply_operation_id(reply, operation_id)
    # Confirmation is a recovery acknowledgement.  A root worker may have
    # restarted and returned an older QUEUED/APPLYING projection while the DB
    # already contains a later domain witness.  Consume the sequence and
    # credentials bit, but never roll a non-NEEDS_ATTENTION state (or a
    # terminal result) backwards.  NEEDS_ATTENTION remains explicitly
    # recoverable through the normal monotonic projection path below.
    if reply.get("status") == "FAILED":
        lock_maintenance_fence(session)
    current = _lock_operation(session, operation_id)
    if current is None:
        raise _app_error("OPERATION_NOT_FOUND", 404)
    _require_operation_identity(current, expected_identity)
    incoming_status = reply.get("status")
    current_status = _enum_value(current.status)
    if (
        current_status != ResourceOnboardingStatus.NEEDS_ATTENTION.value
        and incoming_status in _STATUS_ORDER
        and _STATUS_ORDER[incoming_status] < _STATUS_ORDER[current_status]
    ):
        reply = dict(reply)
        reply["status"] = None
        reply["stage"] = None
        reply["reason_code"] = None
    operation = apply_host_projection(
        session,
        operation_id=operation_id,
        sequence=reply.get("sequence"),
        status=reply.get("status"),
        stage=reply.get("stage"),
        reason_code=reply.get("reason_code"),
        credentials_received=reply.get("credentials_received"),
        confirmed_missing_input=resolve_input and reply.get("action") == "resolve-input" and reply.get("ok") is True,
    )
    _commit_loaded(session)
    return operation


def begin_maintenance(
    session: Session, *, operation_id: UUID
) -> tuple[ResourceOnboardingOperation, GuacamoleMaintenanceFence]:
    fence, operation = _lock_fence_and_operation(session, operation_id)
    _require_effect_actor(session, operation)
    if _enum_value(operation.status) in TERMINAL_STATUSES:
        return operation, fence
    if asset_update_projection(session, operation) is not None:
        raise _app_error("CONFIRMATION_REQUIRED")
    if not operation.credentials_received:
        operation.reason_code = "CONFIRMATION_REQUIRED"
        session.commit()
        raise _app_error("CONFIRMATION_REQUIRED")
    if fence.phase != FENCE_IDLE and fence.holder_operation_id != operation.id:
        operation.status = ResourceOnboardingStatus.WAITING_FOR_IDLE
        operation.stage = ResourceOnboardingStage.WAITING_FOR_IDLE
        operation.reason_code = "WAITING_FOR_IDLE"
        session.commit()
        return operation, fence
    if fence.holder_operation_id == operation.id and fence.phase != FENCE_IDLE:
        session.commit()
        return operation, fence
    if operation.mode == ResourceOnboardingMode.CREDENTIAL_UPDATE:
        target = lock_connection_update_target(session, operation)
        require_update_source(session, operation, target)
    if _maintenance_has_active_facts(session):
        operation.status = ResourceOnboardingStatus.WAITING_FOR_IDLE
        operation.stage = ResourceOnboardingStage.WAITING_FOR_IDLE
        operation.reason_code = "WAITING_FOR_IDLE"
        # The fence is deliberately left idle while a worker waits.  No
        # active business fact is disrupted or hidden by the wait state.
        session.commit()
        return operation, fence
    fence.generation += 1
    fence.holder_operation_id = operation.id
    fence.phase = "APPLYING"
    fence.acquired_at = _now()
    fence.released_at = None
    operation.status = ResourceOnboardingStatus.APPLYING
    operation.stage = ResourceOnboardingStage.PREPARING
    operation.reason_code = "NONE"
    _append_audit(
        session,
        actor_user_id=operation.actor_user_id,
        action="RESOURCE_ONBOARDING_MAINTENANCE_STARTED",
        operation=operation,
    )
    session.commit()
    return operation, fence


def report_operation(
    session: Session,
    *,
    operation_id: UUID,
    sequence: int,
    status: str,
    stage: str,
    reason_code: str = "NONE",
    credentials_received: bool | None = None,
) -> ResourceOnboardingOperation:
    operation = session.get(ResourceOnboardingOperation, operation_id)
    if operation is None:
        raise _app_error("OPERATION_NOT_FOUND", 404)
    _require_effect_actor(session, operation)
    operation = apply_host_projection(
        session,
        operation_id=operation_id,
        sequence=sequence,
        status=status,
        stage=stage,
        reason_code=reason_code,
        credentials_received=credentials_received,
    )
    session.commit()
    return operation


def _require_holder(
    fence: GuacamoleMaintenanceFence,
    operation: ResourceOnboardingOperation,
    generation: int,
) -> None:
    if (
        fence.phase == FENCE_IDLE
        or fence.holder_operation_id != operation.id
        or type(generation) is not int
        or generation != fence.generation
    ):
        raise _app_error("CONFIRMATION_REQUIRED")


def complete_registration(
    session: Session,
    *,
    operation_id: UUID,
    generation: int,
    result: Mapping[str, Any],
) -> tuple[ResourceOnboardingOperation, GuacamoleMaintenanceFence]:
    """Atomically record registration result, instance and audit."""

    fence, operation = _lock_fence_and_operation(session, operation_id)
    _require_effect_actor(session, operation)
    _require_holder(fence, operation, generation)
    connection_id = result.get("connection_id")
    if (
        not isinstance(connection_id, str)
        or not _SAFE_ID_RE.fullmatch(connection_id)
        or not isinstance(operation.connection_id, str)
        or connection_id != operation.connection_id
    ):
        raise _app_error("TARGET_CHANGED")
    if operation.result_instance_id is not None and _enum_value(operation.status) in {
        ResourceOnboardingStatus.REGISTERING.value,
        ResourceOnboardingStatus.COMPLETED.value,
    }:
        if operation.mode == ResourceOnboardingMode.CREDENTIAL_UPDATE:
            registration_result_projection(session, operation, fence)
        session.commit()
        return operation, fence
    proof_marker = result.get("pve_selection_marker")
    if proof_marker is not None and proof_marker != operation.pve_selection_marker:
        raise _app_error("TARGET_CHANGED")
    source_marker = result.get("source_version_marker") or operation.source_version_marker
    if not isinstance(source_marker, str):
        raise _app_error("SOURCE_CHANGED")
    try:
        source_marker = _require_uuid_text(source_marker, field="source_version_marker")
    except AppError:
        raise _app_error("SOURCE_CHANGED") from None
    operation.source_version_marker = source_marker
    authorization = authorization_projection(session, operation)
    if authorization is not None:
        validate_frozen_registration_source(
            proxmox_node=operation.proxmox_node,
            proxmox_vm_id=operation.proxmox_vm_id,
            connection_id=connection_id,
            source_version_marker=source_marker,
            certificate_policy=authorization["certificate_policy"],
            certificate_exception_approval=authorization[
                "certificate_exception_approval"
            ],
        )
    validate_final_registration_policy(
        session,
        proxmox_node=operation.proxmox_node,
        proxmox_vm_id=operation.proxmox_vm_id,
        connection_id=connection_id,
        source_version_marker=source_marker,
        pool_id=operation.pool_id,
        dedicated_environment_id=operation.dedicated_environment_id,
        compatibility_key=operation.compatibility_key,
        instance_id=operation.instance_id,
        certificate_policy=(
            authorization["certificate_policy"] if authorization is not None else None
        ),
        certificate_exception_approval=(
            authorization["certificate_exception_approval"]
            if authorization is not None
            else None
        ),
    )
    if operation.mode == ResourceOnboardingMode.CREATE:
        if session.scalar(
            select(WorkspaceInstance.id)
            .where(
                WorkspaceInstance.proxmox_node == operation.proxmox_node,
                WorkspaceInstance.proxmox_vm_id == operation.proxmox_vm_id,
            )
            .with_for_update()
        ) is not None:
            raise _app_error("REGISTRATION_CONFLICT")
        vm_name = result.get("vm_name")
        if not isinstance(vm_name, str) or not vm_name or len(vm_name) > 255:
            raise _app_error("REGISTRATION_CONFLICT")
        try:
            instance = register_workspace_instance_in_transaction(
                session,
                actor_user_id=operation.actor_user_id,
                proxmox_node=operation.proxmox_node,
                proxmox_vm_id=operation.proxmox_vm_id,
                vm_name=vm_name,
                pool_id=operation.pool_id,
                dedicated_environment_id=operation.dedicated_environment_id,
                compatibility_key=operation.compatibility_key,
                vm_ip=None,
                connection_id=connection_id,
                registration_source_marker=source_marker,
                audit_action="WORKSPACE_INSTANCE_CREATED",
                audit_fields=["RESOURCE_ONBOARDING", "MAINTENANCE"],
                pve_selection_marker=operation.pve_selection_marker,
                onboarding_operation=operation,
                vm_power_enabled=operation.vm_power_enabled,
            )
        except IntegrityError as exc:
            session.rollback()
            raise _app_error("REGISTRATION_CONFLICT") from exc
        operation.result_instance_id = instance.id
    else:
        instance = lock_connection_update_target(session, operation)
        operation.result_instance_id = instance.id
        _append_audit(
            session,
            actor_user_id=operation.actor_user_id,
            action="RESOURCE_ONBOARDING_CREDENTIALS_REGISTERED",
            operation=operation,
        )
        operation.status = ResourceOnboardingStatus.REGISTERING
        operation.stage = ResourceOnboardingStage.REGISTERED
    fence.phase = "REGISTERING"
    operation.status = ResourceOnboardingStatus.REGISTERING
    operation.stage = ResourceOnboardingStage.REGISTERED
    operation.reason_code = "NONE"
    _append_audit(
        session,
        actor_user_id=operation.actor_user_id,
        action="RESOURCE_ONBOARDING_REGISTERED",
        operation=operation,
    )
    session.commit()
    return operation, fence


def end_maintenance(
    session: Session, *, operation_id: UUID, generation: int,
    expected_result_instance_id: UUID | None = None,
) -> tuple[ResourceOnboardingOperation, GuacamoleMaintenanceFence]:
    fence, operation = _lock_fence_and_operation(session, operation_id)
    if expected_result_instance_id is not None:
        if operation.result_instance_id != expected_result_instance_id:
            raise _app_error("REGISTRATION_CONFLICT")
        registration_result_projection(session, operation, fence)
    if _enum_value(operation.status) == ResourceOnboardingStatus.COMPLETED.value:
        session.commit()
        return operation, fence
    _require_holder(fence, operation, generation)
    if _enum_value(operation.status) != ResourceOnboardingStatus.REGISTERING.value:
        raise _app_error("CONFIRMATION_REQUIRED")
    if _enum_value(operation.stage) != ResourceOnboardingStage.REGISTERED.value:
        raise _app_error("CONFIRMATION_REQUIRED")
    if operation.result_instance_id is None:
        raise _app_error("REGISTRATION_CONFLICT")
    if operation.mode == ResourceOnboardingMode.CREDENTIAL_UPDATE:
        instance = lock_connection_update_target(session, operation)
        if instance.id != operation.result_instance_id:
            raise _app_error("REGISTRATION_CONFLICT")
    fence.phase = "ENDING_MAINTENANCE"
    operation.stage = ResourceOnboardingStage.ENDING_MAINTENANCE
    operation.reason_code = "NONE"
    # Clear the reservation only after the result and the maintenance holder
    # are proven in this same transaction.
    fence.phase = FENCE_IDLE
    fence.holder_operation_id = None
    fence.released_at = _now()
    operation.status = ResourceOnboardingStatus.COMPLETED
    operation.stage = ResourceOnboardingStage.COMPLETED
    operation.active_reservation = None
    _append_audit(
        session,
        actor_user_id=operation.actor_user_id,
        action="RESOURCE_ONBOARDING_MAINTENANCE_ENDED",
        operation=operation,
    )
    session.commit()
    return operation, fence


def inspect_operation(
    session: Session, *, operation_id: UUID
) -> tuple[ResourceOnboardingOperation, GuacamoleMaintenanceFence]:
    operation = session.get(ResourceOnboardingOperation, operation_id)
    if operation is None:
        raise _app_error("OPERATION_NOT_FOUND", 404)
    fence = session.get(GuacamoleMaintenanceFence, FENCE_SCOPE)
    if fence is None:
        fence = lock_maintenance_fence(session)
        session.commit()
    return operation, fence


def registration_result_projection(
    session: Session,
    operation: ResourceOnboardingOperation,
    fence: GuacamoleMaintenanceFence,
) -> dict[str, Any]:
    """Read the committed result independently of the host's lost CLI ACK."""

    status, stage = _enum_value(operation.status), _enum_value(operation.stage)
    registered = status == ResourceOnboardingStatus.REGISTERING.value and stage == ResourceOnboardingStage.REGISTERED.value
    completed = status == ResourceOnboardingStatus.COMPLETED.value and stage == ResourceOnboardingStage.COMPLETED.value
    if not (registered or completed):
        return {}
    instance = session.get(WorkspaceInstance, operation.result_instance_id) if operation.result_instance_id else None
    if (
        instance is None
        or instance.proxmox_node != operation.proxmox_node
        or instance.proxmox_vm_id != operation.proxmox_vm_id
        or instance.guacamole_connection_id != operation.connection_id
        or instance.pool_id != operation.pool_id
        or instance.dedicated_environment_id != operation.dedicated_environment_id
        or instance.compatibility_key != operation.compatibility_key
        or (operation.instance_id is not None and instance.id != operation.instance_id)
        or (
            registered
            and (
                instance.status not in EDITABLE_CONNECTION_STATES
                if operation.mode == ResourceOnboardingMode.CREDENTIAL_UPDATE
                else instance.status != WorkspaceInstanceStatus.MAINTENANCE
            )
        )
    ):
        raise _app_error("REGISTRATION_CONFLICT", 503)
    if registered and (
        fence.holder_operation_id != operation.id
        or fence.phase != "REGISTERING"
        or fence.generation <= 0
    ):
        raise _app_error("TARGET_CHANGED", 503)
    return {
        "source": "DB_REGISTRATION_RESULT_V1",
        "operation_id": str(operation.id),
        "result_instance_id": str(instance.id),
        "proxmox_node": operation.proxmox_node,
        "proxmox_vm_id": operation.proxmox_vm_id,
        "connection_id": operation.connection_id,
        "source_version_marker": operation.source_version_marker,
    }


def safe_cli_result(
    operation: ResourceOnboardingOperation,
    *,
    fence: GuacamoleMaintenanceFence | None = None,
    generation: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "operation": _operation_projection(operation),
    }
    if fence is not None:
        payload["fence"] = maintenance_fence_projection(fence)
    if generation is not None:
        payload["generation"] = generation
    return payload


def inspect_evidence_projection(
    operation: ResourceOnboardingOperation,
    fence: GuacamoleMaintenanceFence,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate a root supplied inspect proof without fabricating evidence.

    The API/container has no access to the root job or config journal.  The
    trusted host caller may pass a bounded projection read from that journal;
    the projection is returned only when every identity, generation, boolean
    witness and declaration set is present and structurally valid.  Missing
    evidence deliberately yields an empty projection so host confirmation
    remains fail-closed.
    """

    present = set(payload) & _INSPECT_EVIDENCE_KEYS
    if not present:
        return {}
    if present != _INSPECT_EVIDENCE_KEYS:
        raise _app_error("PROTOCOL_INVALID", 503)
    if payload.get("evidence_source") != "ROOT_CONFIG_JOURNAL_V1":
        raise _app_error("PROTOCOL_INVALID", 503)
    if payload.get("evidence_operation_id") != str(operation.id):
        raise _app_error("TARGET_CHANGED", 503)
    generation = payload.get("evidence_generation")
    if type(generation) is not int or generation != fence.generation:
        raise _app_error("TARGET_CHANGED", 503)
    witnesses = {
        key: payload.get(key)
        for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")
    }
    if any(type(value) is not bool for value in witnesses.values()):
        raise _app_error("PROTOCOL_INVALID", 503)

    def declaration_set(value: object) -> list[dict[str, Any]]:
        if not isinstance(value, list) or len(value) > 128:
            raise _app_error("PROTOCOL_INVALID", 503)
        result: list[dict[str, Any]] = []
        seen_vm: set[tuple[str, int]] = set()
        seen_cid: set[str] = set()
        for item in value:
            if not isinstance(item, dict) or set(item) != _DECLARATION_KEYS:
                raise _app_error("PROTOCOL_INVALID", 503)
            node = item.get("proxmox_node")
            vm_id = item.get("proxmox_vm_id")
            connection_id = item.get("connection_id")
            if (
                item.get("provider") != "primary"
                or not isinstance(node, str)
                or not _NODE_RE.fullmatch(node)
                or type(vm_id) is not int
                or not 0 <= vm_id <= 2**31 - 1
                or not isinstance(connection_id, str)
                or not _SAFE_ID_RE.fullmatch(connection_id)
                or item.get("certificate_policy") not in _CERTIFICATE_POLICIES
                or (node, vm_id) in seen_vm
                or connection_id in seen_cid
            ):
                raise _app_error("PROTOCOL_INVALID", 503)
            seen_vm.add((node, vm_id))
            seen_cid.add(connection_id)
            result.append(dict(item))
        return result

    declarations = {
        key: declaration_set(payload.get(key))
        for key in (
            "old_declarations",
            "new_declarations",
            "shadow_declarations",
            "active_declarations",
        )
    }
    if operation.connection_id is not None:
        target = (operation.proxmox_node, operation.proxmox_vm_id, operation.connection_id)
        for key in ("new_declarations", "shadow_declarations", "active_declarations"):
            if not any(
                (
                    item["proxmox_node"],
                    item["proxmox_vm_id"],
                    item["connection_id"],
                )
                == target
                for item in declarations[key]
            ):
                raise _app_error("TARGET_CHANGED", 503)
    return {**witnesses, **declarations}


__all__ = [
    "ACTIVE_LEASE_STATUSES",
    "assert_new_activity_allowed",
    "authorization_projection",
    "begin_maintenance",
    "complete_registration",
    "confirm_operation",
    "create_operation",
    "end_maintenance",
    "freeze_authorization",
    "inspect_operation",
    "lock_maintenance_fence",
    "maintenance_fence_projection",
    "operation_projection",
    "report_operation",
    "safe_cli_result",
    "submit_credentials",
]
