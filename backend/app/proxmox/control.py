"""Root-only database control service for the bounded Proxmox refresh worker.

The host wrapper owns process identity and the filesystem lock.  This module
owns only the durable MySQL admission fence and its audit record.  It never
constructs a Proxmox provider and never calls the network.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import (
    AuditLog,
    FileTransferRecord,
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    ProxmoxRefreshControl,
    RemoteSession,
    TransferStatus,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspaceLeaseStatus,
    utcnow,
)

CONTROL_AUDIT_ACTION = "PROXMOX_REFRESH_CONTROL_CHANGED"
CONTROL_OBJECT_TYPE = "PROXMOX_REFRESH_CONTROL"
CONTROL_SERVICE_ACTOR = "PROXMOX_REFRESH_OPERATOR"
CONTROL_TRIGGER = "BACKGROUND"
REQUEST_HASH_VERSION = "proxmox-refresh-control-request-v1"
CONTROL_ATTESTATION_VERSION = "proxmox-refresh-control-attestation-v2"
CONTROL_ATTESTATION_PATH = "/run/remote-ops/proxmox-refresh-control-attestation"
CONTROL_LOCK_PATH = "/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock"
PROXMOX_REFRESH_CONTROL_CHANGED = CONTROL_AUDIT_ACTION
PROXMOX_REFRESH_CONTROL = CONTROL_OBJECT_TYPE
PROXMOX_REFRESH_OPERATOR = CONTROL_SERVICE_ACTOR

ENABLE_REASONS = frozenset({"ACTIVATION_BEGIN"})
DISABLE_REASONS = frozenset(
    {"ACTIVATION_STOP", "WINDOW_END", "MAINTENANCE_DISABLE", "EMERGENCY_DISABLE"}
)
WORKER_ENV_STATES = frozenset({"ENABLED", "DISABLED", "STOPPED", "UNKNOWN"})
_PHASES = frozenset({"PREFLIGHT", "APPLY", "DRAIN"})
_RESULT_CODES = frozenset(
    {
        "CONTROL_CHANGED",
        "CONTROL_NOOP",
        "CONTROL_REJECTED",
        "CONTROL_ALREADY_ENABLED",
        "CONTROL_REQUEST_CONFLICT",
        "CONTROL_STATE_UNAVAILABLE",
        "CONTROL_PRECONDITION_CHANGED",
        "CONTROL_COMMIT_UNKNOWN",
        "CONTROL_ATTESTATION_REQUIRED",
        "CONTROL_ATTESTATION_INVALID",
    }
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SOURCE_RE = re.compile(r"^[0-9a-f]{40}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

_PENDING_FIELDS = (
    "pending_instance_id",
    "pending_generation",
    "pending_owner_hash",
    "pending_binding_revision",
    "pending_binding_hash",
    "pending_deadline",
)


class ControlError(RuntimeError):
    """A fixed, non-sensitive operator result code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ControlRequest:
    action: str
    reason: str
    operation_id: str
    request_hash: str
    source_commit: str
    api_image_digest: str
    worker_container_id: str
    worker_env_state: str
    requested_enabled: bool
    phase: str | None = None
    invocation_id: str | None = None
    input_fingerprint: str | None = None
    preflight_ok: bool | None = None
    preflight_worker_id: str | None = None

    def canonical_fields(self) -> dict[str, object]:
        return {
            "action": self.action,
            "api_image_digest": self.api_image_digest,
            "hash_version": REQUEST_HASH_VERSION,
            "reason": self.reason,
            "requested_enabled": self.requested_enabled,
            "source_commit": self.source_commit,
            "worker_container_id": self.worker_container_id,
            "worker_env_state": self.worker_env_state,
        }


@dataclass
class ControlResult:
    code: str
    action: str
    reason: str
    requested_enabled: bool
    effective_enabled: bool | None
    result: str
    drain_owner_hash: str | None = None


@dataclass(frozen=True)
class ControlStatus:
    values: dict[str, object]


def database_now(session: Session) -> datetime:
    """Use the database clock for runtime decisions; SQLite is test-only."""

    if session.get_bind().dialect.name == "mysql":
        value = session.execute(text("SELECT UTC_TIMESTAMP(6)")).scalar_one()
        if not isinstance(value, datetime):
            raise RuntimeError("DATABASE_CLOCK_INVALID")
        return value
    return utcnow()


def locked_control(session: Session) -> ProxmoxRefreshControl:
    control = session.scalar(
        select(ProxmoxRefreshControl)
        .where(ProxmoxRefreshControl.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if control is None:
        raise ControlError("REFRESH_CONTROL_MIGRATION_REQUIRED")
    return control


def _ascii_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value or any(ord(char) > 127 for char in value):
        raise ControlError("CONTROL_REQUEST_INVALID")
    return value


def canonical_request_hash(fields: dict[str, object]) -> str:
    expected = {
        "action",
        "api_image_digest",
        "hash_version",
        "reason",
        "requested_enabled",
        "source_commit",
        "worker_container_id",
        "worker_env_state",
    }
    if set(fields) != expected or not isinstance(fields.get("requested_enabled"), bool):
        raise ControlError("CONTROL_REQUEST_INVALID")
    for key, value in fields.items():
        if key != "requested_enabled":
            _ascii_string(value, key)
    if fields["hash_version"] != REQUEST_HASH_VERSION:
        raise ControlError("CONTROL_REQUEST_INVALID")
    encoded = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def validate_request(request: ControlRequest) -> None:
    if request.action not in {"enable", "disable"}:
        raise ControlError("CONTROL_REQUEST_INVALID")
    reasons = ENABLE_REASONS if request.action == "enable" else DISABLE_REASONS
    if request.reason not in reasons or request.requested_enabled != (request.action == "enable"):
        raise ControlError("CONTROL_REQUEST_INVALID")
    try:
        if str(UUID(request.operation_id)) != request.operation_id:
            raise ValueError
    except (ValueError, AttributeError):
        raise ControlError("CONTROL_REQUEST_INVALID") from None
    if not _SOURCE_RE.fullmatch(request.source_commit):
        raise ControlError("CONTROL_REQUEST_INVALID")
    if not _DIGEST_RE.fullmatch(request.api_image_digest):
        raise ControlError("CONTROL_REQUEST_INVALID")
    if request.worker_env_state not in WORKER_ENV_STATES:
        raise ControlError("CONTROL_REQUEST_INVALID")
    _validate_worker_identity(request.worker_container_id, request.worker_env_state)
    if request.action == "enable" and request.phase in {None, "APPLY"} and (
        request.worker_container_id in {"NONE", "UNKNOWN"}
        or request.worker_env_state != "ENABLED"
    ):
        raise ControlError("CONTROL_PRECONDITION_CHANGED")
    if request.worker_container_id == "UNKNOWN" and request.action != "disable":
        raise ControlError("CONTROL_PRECONDITION_CHANGED")
    if request.phase is not None:
        _validate_phase_contract(request)
    expected = canonical_request_hash(request.canonical_fields())
    if not _SHA256_RE.fullmatch(request.request_hash) or request.request_hash != expected:
        raise ControlError("CONTROL_REQUEST_CONFLICT")


def _validate_worker_identity(container_id: str, state: str) -> None:
    if container_id == "NONE":
        if state != "STOPPED":
            raise ControlError("CONTROL_PRECONDITION_CHANGED")
        return
    if container_id == "UNKNOWN":
        if state != "UNKNOWN":
            raise ControlError("CONTROL_PRECONDITION_CHANGED")
        return
    if not _SHA256_RE.fullmatch(container_id):
        raise ControlError("CONTROL_REQUEST_INVALID")
    if state not in {"ENABLED", "DISABLED", "STOPPED"}:
        raise ControlError("CONTROL_PRECONDITION_CHANGED")


def _validate_phase_contract(request: ControlRequest) -> None:
    if request.phase not in _PHASES:
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    if request.invocation_id != request.operation_id:
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    try:
        if str(UUID(request.invocation_id or "")) != request.invocation_id:
            raise ValueError
    except (ValueError, AttributeError):
        raise ControlError("CONTROL_ATTESTATION_INVALID") from None
    if not isinstance(request.input_fingerprint, str) or not _SHA256_RE.fullmatch(
        request.input_fingerprint
    ):
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    if not isinstance(request.preflight_ok, bool):
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    previous = request.preflight_worker_id
    if previous not in {"NONE"} and (
        not isinstance(previous, str) or not _SHA256_RE.fullmatch(previous)
    ):
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    if request.phase == "PREFLIGHT":
        if (
            request.action != "enable"
            or request.preflight_ok
            or previous != request.worker_container_id
            or request.worker_env_state not in {"DISABLED", "STOPPED"}
        ):
            raise ControlError("CONTROL_ATTESTATION_INVALID")
    elif request.phase == "APPLY" and request.action == "enable":
        if not request.preflight_ok or request.worker_env_state != "ENABLED":
            raise ControlError("CONTROL_ATTESTATION_INVALID")
        if request.worker_container_id == "NONE" or request.worker_container_id == "UNKNOWN":
            raise ControlError("CONTROL_ATTESTATION_INVALID")
        if previous == request.worker_container_id:
            raise ControlError("CONTROL_ATTESTATION_INVALID")
    elif request.phase in {"APPLY", "DRAIN"} and request.action == "disable":
        if request.preflight_ok or previous != "NONE":
            raise ControlError("CONTROL_ATTESTATION_INVALID")
    elif request.phase == "DRAIN" and request.action == "enable":
        # Enable recovery may inspect the fence, but never calls execute().
        pass
    else:
        raise ControlError("CONTROL_ATTESTATION_INVALID")


def request_from_environment(
    action: str, reason: str, *, expected_phase: str | None = None
) -> ControlRequest:
    names = {
        "operation_id": "REMOTE_OPS_CONTROL_OPERATION_ID",
        "request_hash": "REMOTE_OPS_CONTROL_REQUEST_HASH",
        "source_commit": "REMOTE_OPS_CONTROL_SOURCE_COMMIT",
        "api_image_digest": "REMOTE_OPS_CONTROL_API_IMAGE_DIGEST",
        "worker_container_id": "REMOTE_OPS_CONTROL_WORKER_CONTAINER_ID",
        "worker_env_state": "REMOTE_OPS_CONTROL_WORKER_ENV_STATE",
        "phase": "REMOTE_OPS_CONTROL_PHASE",
        "invocation_id": "REMOTE_OPS_CONTROL_INVOCATION_ID",
        "input_fingerprint": "REMOTE_OPS_CONTROL_INPUT_FINGERPRINT",
        "preflight_ok": "REMOTE_OPS_CONTROL_PREFLIGHT_OK",
        "preflight_worker_id": "REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID",
    }
    values = {field: os.environ.get(name, "") for field, name in names.items()}
    raw_preflight_ok = values["preflight_ok"]
    if raw_preflight_ok not in {"true", "false"}:
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    request = ControlRequest(
        action=action,
        reason=reason,
        operation_id=values["operation_id"],
        request_hash=values["request_hash"],
        source_commit=values["source_commit"],
        api_image_digest=values["api_image_digest"],
        worker_container_id=values["worker_container_id"],
        worker_env_state=values["worker_env_state"],
        requested_enabled=action == "enable",
        phase=values["phase"],
        invocation_id=values["invocation_id"],
        input_fingerprint=values["input_fingerprint"],
        preflight_ok=raw_preflight_ok == "true",
        preflight_worker_id=values["preflight_worker_id"],
    )
    validate_request(request)
    if expected_phase is not None and request.phase != expected_phase:
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    _validate_wrapper_attestation(request)
    return request


def _attestation_payload(request: ControlRequest, *, lock_inode: str) -> dict[str, object]:
    return {
        "api_image_digest": request.api_image_digest,
        "action": request.action,
        "lock_inode": lock_inode,
        "lock_path": CONTROL_LOCK_PATH,
        "operation_id": request.operation_id,
        "reason": request.reason,
        "request_hash": request.request_hash,
        "source_commit": request.source_commit,
        "version": CONTROL_ATTESTATION_VERSION,
        "worker_container_id": request.worker_container_id,
        "worker_env_state": request.worker_env_state,
        "phase": request.phase,
        "invocation_id": request.invocation_id,
        "input_fingerprint": request.input_fingerprint,
        "preflight_ok": request.preflight_ok,
        "preflight_worker_id": request.preflight_worker_id,
    }


def _attestation_hash(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_wrapper_attestation(request: ControlRequest) -> None:
    path = os.environ.get("REMOTE_OPS_CONTROL_ATTESTATION_PATH")
    if not path:
        raise ControlError("CONTROL_ATTESTATION_REQUIRED")
    if path != CONTROL_ATTESTATION_PATH:
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    try:
        metadata = os.lstat(path)
        if not stat.S_ISREG(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
            raise ControlError("CONTROL_ATTESTATION_INVALID")
        if os.name != "nt" and (
            stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_nlink != 1
            or getattr(metadata, "st_uid", 0) != 0
        ):
            raise ControlError("CONTROL_ATTESTATION_INVALID")
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except ControlError:
        raise
    except (OSError, ValueError, TypeError):
        raise ControlError("CONTROL_ATTESTATION_INVALID") from None
    if not isinstance(document, dict):
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    payload = _attestation_payload(request, lock_inode=str(document.get("lock_inode", "")))
    expected_keys = set(payload) | {"attestation_hash"}
    if set(document) != expected_keys:
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    lock_inode = payload["lock_inode"]
    if not isinstance(lock_inode, str) or not re.fullmatch(r"[0-9]+:[0-9]+", lock_inode):
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    try:
        lock_metadata = os.lstat(CONTROL_LOCK_PATH)
        if not stat.S_ISREG(lock_metadata.st_mode) or stat.S_ISLNK(lock_metadata.st_mode):
            raise ControlError("CONTROL_ATTESTATION_INVALID")
        if os.name != "nt" and (
            stat.S_IMODE(lock_metadata.st_mode) != 0o600
            or lock_metadata.st_nlink != 1
            or getattr(lock_metadata, "st_uid", 0) != 0
        ):
            raise ControlError("CONTROL_ATTESTATION_INVALID")
        current_lock_inode = f"{lock_metadata.st_dev}:{lock_metadata.st_ino}"
    except ControlError:
        raise
    except OSError:
        raise ControlError("CONTROL_ATTESTATION_INVALID") from None
    if lock_inode != current_lock_inode:
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    if document.get("attestation_hash") != _attestation_hash(payload):
        raise ControlError("CONTROL_ATTESTATION_INVALID")
    if any(document.get(key) != value for key, value in payload.items()):
        raise ControlError("CONTROL_ATTESTATION_INVALID")


def _pending_state(control: ProxmoxRefreshControl) -> str:
    values = [getattr(control, field) for field in _PENDING_FIELDS]
    if all(value is None for value in values):
        return "empty"
    if any(value is None for value in values):
        return "malformed"
    if not isinstance(control.pending_generation, int) or control.pending_generation < 0:
        return "malformed"
    if (
        not isinstance(control.pending_binding_revision, int)
        or control.pending_binding_revision < 0
    ):
        return "malformed"
    if not isinstance(control.pending_owner_hash, str) or not _SHA256_RE.fullmatch(
        control.pending_owner_hash
    ):
        return "malformed"
    if not isinstance(control.pending_binding_hash, str) or not _SHA256_RE.fullmatch(
        control.pending_binding_hash
    ):
        return "malformed"
    if not isinstance(control.pending_deadline, datetime):
        return "malformed"
    return "valid"


def _owner_state(control: ProxmoxRefreshControl) -> str:
    if control.owner_hash is None and control.claim_until is None:
        return "empty"
    if (
        not isinstance(control.owner_hash, str)
        or not _SHA256_RE.fullmatch(control.owner_hash)
        or not isinstance(control.claim_until, datetime)
    ):
        return "malformed"
    return "present"


def _activity_reason(session: Session) -> str | None:
    active_leases = {
        WorkspaceLeaseStatus.LEASED,
        WorkspaceLeaseStatus.IN_USE,
        WorkspaceLeaseStatus.DISCONNECTED,
        WorkspaceLeaseStatus.RELEASING,
    }
    known_lease_states = {status.value for status in WorkspaceLeaseStatus}
    for lease in session.scalars(select(WorkspaceLease.status)):
        value = lease.value if isinstance(lease, WorkspaceLeaseStatus) else str(lease)
        if value not in known_lease_states:
            return "UNKNOWN_ACTIVITY_STATE"
        if value in {status.value for status in active_leases}:
            return "ACTIVE_LEASE"
    if session.scalar(select(WorkspaceLeaseSlot.workspace_instance_id).limit(1)) is not None:
        return "ACTIVE_LEASE_SLOT"
    if (
        session.scalar(
            select(RemoteSession.id).where(RemoteSession.disconnected_at.is_(None)).limit(1)
        )
        is not None
    ):
        return "ACTIVE_REMOTE_SESSION"

    known_intent_states = {status.value for status in GuacamoleLaunchIntentStatus}
    for intent in session.scalars(select(GuacamoleLaunchIntent.status)):
        value = intent.value if isinstance(intent, GuacamoleLaunchIntentStatus) else str(intent)
        if value not in known_intent_states:
            return "UNKNOWN_ACTIVITY_STATE"
        if value in {
            GuacamoleLaunchIntentStatus.PENDING.value,
            GuacamoleLaunchIntentStatus.CONNECTED.value,
        }:
            return "ACTIVE_LAUNCH_INTENT"

    for transfer in session.scalars(select(FileTransferRecord.status)):
        value = transfer.value if isinstance(transfer, TransferStatus) else str(transfer)
        if value not in {status.value for status in TransferStatus}:
            return "UNKNOWN_ACTIVITY_STATE"
        if value == TransferStatus.STARTED.value:
            return "ACTIVE_FILE_TRANSFER"

    terminal_claims = {
        "CONSUMED",
        "CANCELLED",
        "CANCELED",
        "EXPIRED",
        "REJECTED",
        "FAILED",
        "RELEASED",
    }
    for claim in session.scalars(select(GuacamoleLaunchClaim.state)):
        value = str(claim)
        if value not in terminal_claims:
            if value in {"AUTHORIZED", "COMMITTED"}:
                return "ACTIVE_LAUNCH_CLAIM"
            return "UNKNOWN_ACTIVITY_STATE"

    terminal_revoke = {"DELIVERED", "CANCELLED", "SUCCEEDED", "FAILED"}
    known_revoke = terminal_revoke | {"READY", "IN_FLIGHT", "RETRYABLE", "DEAD_LETTER"}
    revoke_rows = session.execute(
        select(GuacamoleRevokeOutbox, WorkspaceLease.release_generation).outerjoin(
            WorkspaceLease, WorkspaceLease.id == GuacamoleRevokeOutbox.lease_id
        )
    )
    for revoke, current_generation in revoke_rows:
        value = str(revoke.status)
        if value not in known_revoke:
            return "UNKNOWN_ACTIVITY_STATE"
        if not revoke.required_for_release:
            continue
        if (
            revoke.release_generation is None
            or current_generation is None
            or revoke.release_generation != current_generation
        ):
            return "UNKNOWN_ACTIVITY_STATE"
        if value not in terminal_revoke:
            return "UNKNOWN_ACTIVITY_STATE"
    return None


def _control_audits(session: Session) -> list[AuditLog]:
    return list(
        session.scalars(
            select(AuditLog)
            .where(
                AuditLog.action == CONTROL_AUDIT_ACTION,
                AuditLog.object_type == CONTROL_OBJECT_TYPE,
            )
            .order_by(AuditLog.occurred_at.desc())
        )
    )


def _summary(audit: AuditLog) -> dict[str, object]:
    value = audit.change_summary
    return value if isinstance(value, dict) else {}


def _same_request_audit(audit: AuditLog, request: ControlRequest) -> bool:
    summary = _summary(audit)
    return (
        audit.action == CONTROL_AUDIT_ACTION
        and audit.object_type == CONTROL_OBJECT_TYPE
        and audit.actor_user_id is None
        and audit.source_ip is None
        and summary.get("trigger") == CONTROL_TRIGGER
        and summary.get("service_actor") == CONTROL_SERVICE_ACTOR
        and summary.get("operation_id") == request.operation_id
        and summary.get("action") == request.action
        and summary.get("requested_enabled") is request.requested_enabled
        and summary.get("reason") == request.reason
        and summary.get("request_hash") == request.request_hash
        and summary.get("hash_version") == REQUEST_HASH_VERSION
        and summary.get("source_commit") == request.source_commit
        and summary.get("api_image_digest") == request.api_image_digest
        and summary.get("worker_container_id") == request.worker_container_id
        and summary.get("worker_env_state") == request.worker_env_state
        and summary.get("result") == audit.result
        and summary.get("effective_enabled") is request.requested_enabled
        and audit.result in {"SUCCESS", "NOOP"}
    )


def _same_rejected_request_audit(audit: AuditLog, request: ControlRequest) -> bool:
    summary = _summary(audit)
    return (
        summary.get("operation_id") == request.operation_id
        and summary.get("request_hash") == request.request_hash
        and summary.get("action") == request.action
        and summary.get("requested_enabled") is request.requested_enabled
        and audit.result == "REJECTED"
        and summary.get("result") == "REJECTED"
    )


def _operation_conflict(audits: list[AuditLog], request: ControlRequest) -> bool:
    for audit in audits:
        summary = _summary(audit)
        if summary.get("operation_id") != request.operation_id:
            continue
        if (
            summary.get("request_hash") != request.request_hash
            or summary.get("action") != request.action
            or summary.get("requested_enabled") is not request.requested_enabled
        ):
            return True
    return False


def _latest_control_result(audits: list[AuditLog]) -> tuple[str, str]:
    for audit in audits:
        summary = _summary(audit)
        if summary.get("service_actor") == CONTROL_SERVICE_ACTOR:
            return str(audit.result), str(summary.get("reason", "NONE"))
    return "NONE", "NONE"


def _state_values(control: ProxmoxRefreshControl, now: datetime) -> dict[str, object]:
    owner_state = _owner_state(control)
    pending_state = _pending_state(control)
    heartbeat_age = (
        round((now - control.heartbeat_at).total_seconds(), 3)
        if isinstance(control.heartbeat_at, datetime)
        else None
    )
    pending_age = (
        round((now - control.pending_deadline).total_seconds(), 3)
        if isinstance(control.pending_deadline, datetime)
        else None
    )
    return {
        "schema_ok": True,
        "db_time_ok": True,
        "enabled": bool(control.enabled),
        "time_block": bool(control.time_block),
        "owner_present": owner_state == "present",
        "claim_active": owner_state == "present"
        and isinstance(control.claim_until, datetime)
        and control.claim_until > now,
        "pending_present": pending_state != "empty",
        "circuit_active": isinstance(control.circuit_until, datetime)
        and control.circuit_until > now,
        "consecutive_failures": int(control.consecutive_failures),
        "heartbeat_age_seconds": heartbeat_age,
        "pending_deadline_age_seconds": pending_age,
    }


def _activation_block(
    control: ProxmoxRefreshControl, now: datetime, session: Session
) -> str | None:
    if control.enabled:
        return "CONTROL_ALREADY_ENABLED"
    if _owner_state(control) != "empty":
        return "CONTROL_ACTIVITY_PRESENT"
    if _pending_state(control) != "empty":
        return "CONTROL_ACTIVITY_PRESENT"
    if control.time_block:
        return "CONTROL_TIME_BLOCKED"
    if isinstance(control.circuit_until, datetime) and control.circuit_until > now:
        return "CONTROL_CIRCUIT_ACTIVE"
    return _activity_reason(session)


def status(session: Session, *, activation_preflight: bool = False) -> ControlStatus:
    try:
        session.rollback()
        if activation_preflight:
            control: ProxmoxRefreshControl | None = locked_control(session)
        else:
            control = session.scalar(
                select(ProxmoxRefreshControl).where(ProxmoxRefreshControl.id == 1)
            )
            if control is None:
                raise ControlError("REFRESH_CONTROL_MIGRATION_REQUIRED")
        assert control is not None
        if not isinstance(control.enabled, bool) or not isinstance(control.time_block, bool):
            raise ControlError("CONTROL_STATE_UNAVAILABLE")
        now = database_now(session)
        if _owner_state(control) == "malformed" or _pending_state(control) == "malformed":
            raise ControlError("CONTROL_STATE_UNAVAILABLE")
        audits = _control_audits(session)
        values = _state_values(control, now)
        result, reason = _latest_control_result(audits)
        values["last_control_result"] = result
        values["last_control_reason"] = reason
        if activation_preflight:
            blocked = _activation_block(control, now, session)
            if blocked is not None:
                raise ControlError(blocked)
        session.rollback()
        return ControlStatus(values)
    except ControlError:
        session.rollback()
        raise
    except SQLAlchemyError:
        session.rollback()
        raise ControlError("CONTROL_STATE_UNAVAILABLE") from None
    except Exception:
        session.rollback()
        raise ControlError("CONTROL_STATE_UNAVAILABLE") from None


def require_schema_0023(session: Session) -> None:
    """Prove the one supported backend schema without consulting Gateway."""

    try:
        inspector = sqlalchemy_inspect(session.get_bind())
        if not inspector.has_table("alembic_version"):
            raise ControlError("CONTROL_SCHEMA_UNAVAILABLE")
        heads = list(session.scalars(text("SELECT version_num FROM alembic_version")))
        if heads != ["20260913_0023"]:
            raise ControlError("CONTROL_SCHEMA_UNAVAILABLE")
        required = {
            "proxmox_refresh_control": {
                "id",
                "enabled",
                "owner_hash",
                "claim_until",
                "heartbeat_at",
                "circuit_until",
                "consecutive_failures",
                "time_block",
                "pending_instance_id",
                "pending_generation",
                "pending_owner_hash",
                "pending_binding_revision",
                "pending_binding_hash",
                "pending_deadline",
            },
            "audit_logs": {
                "actor_user_id",
                "action",
                "object_type",
                "result",
                "source_ip",
                "change_summary",
                "occurred_at",
            },
        }
        for table, expected in required.items():
            if not inspector.has_table(table):
                raise ControlError("CONTROL_SCHEMA_UNAVAILABLE")
            actual = {column["name"] for column in inspector.get_columns(table)}
            if not expected <= actual:
                raise ControlError("CONTROL_SCHEMA_UNAVAILABLE")
    except ControlError:
        raise
    except Exception:
        raise ControlError("CONTROL_SCHEMA_UNAVAILABLE") from None
    finally:
        session.rollback()


def read_fence(session: Session) -> bool:
    """Read only the enabled bit on a fresh, bounded control session."""

    try:
        session.rollback()
        value = session.scalar(
            select(ProxmoxRefreshControl.enabled)
            .where(ProxmoxRefreshControl.id == 1)
            .with_for_update()
        )
        if not isinstance(value, bool):
            raise ControlError("CONTROL_STATE_UNAVAILABLE")
        return value
    except ControlError:
        raise
    except Exception:
        raise ControlError("CONTROL_STATE_UNAVAILABLE") from None
    finally:
        session.rollback()


def drain_snapshot(
    session: Session, *, worker_container_id: str, worker_env_state: str
) -> tuple[str, str]:
    """Return finite drain facts without exposing or repairing the durable tuple."""

    _validate_worker_identity(worker_container_id, worker_env_state)
    try:
        session.rollback()
        control = locked_control(session)
        if not isinstance(control.enabled, bool) or not isinstance(control.time_block, bool):
            raise ControlError("CONTROL_STATE_UNAVAILABLE")
        now = database_now(session)
        owner_state = _owner_state(control)
        pending_state = _pending_state(control)
        owner_claim_active = (
            owner_state == "present"
            and isinstance(control.claim_until, datetime)
            and control.claim_until > now
        )
        fence_state = "CONFIRMED_TRUE" if control.enabled else "CONFIRMED_FALSE"
        if (
            owner_state == "malformed"
            or pending_state == "malformed"
            or control.time_block
            or control.enabled
        ):
            drain_state = "BLOCKED"
        elif worker_container_id == "UNKNOWN" or worker_env_state == "UNKNOWN":
            drain_state = "UNKNOWN"
        elif (
            worker_env_state != "STOPPED"
            or pending_state != "empty"
            or owner_claim_active
        ):
            drain_state = "PENDING"
        else:
            drain_state = "CONFIRMED"
        return fence_state, drain_state
    except ControlError:
        raise
    except Exception:
        raise ControlError("CONTROL_STATE_UNAVAILABLE") from None
    finally:
        session.rollback()


def _audit_summary(
    request: ControlRequest, result: str, effective: bool, error: str | None = None
) -> dict[str, object]:
    summary: dict[str, object] = {
        "trigger": CONTROL_TRIGGER,
        "service_actor": CONTROL_SERVICE_ACTOR,
        "action": request.action,
        "result": result,
        "reason": request.reason,
        "requested_enabled": request.requested_enabled,
        "effective_enabled": effective,
        "hash_version": REQUEST_HASH_VERSION,
        "operation_id": request.operation_id,
        "request_hash": request.request_hash,
        "source_commit": request.source_commit,
        "api_image_digest": request.api_image_digest,
        "worker_container_id": request.worker_container_id,
        "worker_env_state": request.worker_env_state,
    }
    if error is not None:
        summary["error_code"] = error
    return summary


def _add_audit(
    session: Session,
    request: ControlRequest,
    *,
    result: str,
    effective: bool,
    error: str | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=None,
            action=CONTROL_AUDIT_ACTION,
            object_type=CONTROL_OBJECT_TYPE,
            object_id=None,
            result=result,
            source_ip=None,
            change_summary=_audit_summary(request, result, effective, error),
        )
    )


def execute(session: Session, request: ControlRequest) -> ControlResult:
    try:
        validate_request(request)
        if request.phase not in {None, "APPLY"}:
            raise ControlError("CONTROL_ATTESTATION_INVALID")
    except ControlError as error:
        return ControlResult(
            error.code,
            request.action,
            request.reason,
            request.requested_enabled,
            None,
            "FAILURE",
        )
    session.rollback()
    commit_started = False
    owner_hash: str | None = None

    def commit_once() -> None:
        nonlocal commit_started
        session.flush()
        commit_started = True
        session.commit()

    try:
        control = locked_control(session)
        if not isinstance(control.enabled, bool) or not isinstance(control.time_block, bool):
            raise ControlError("CONTROL_STATE_UNAVAILABLE")
        # The wrapper attestation is checked again after the durable row lock is
        # held, so a replay cannot reuse a file that changed between parsing and
        # the state transition.  Direct in-process tests remain supported when
        # no wrapper path is present.
        if os.environ.get("REMOTE_OPS_CONTROL_ATTESTATION_PATH"):
            _validate_wrapper_attestation(request)
        now = database_now(session) if request.action == "enable" else None
        audits = _control_audits(session)
        if _operation_conflict(audits, request):
            code = "CONTROL_REQUEST_CONFLICT"
            _add_audit(
                session, request, result="REJECTED", effective=bool(control.enabled), error=code
            )
            commit_once()
            return ControlResult(
                code,
                request.action,
                request.reason,
                request.requested_enabled,
                bool(control.enabled),
                "REJECTED",
            )
        if any(_same_rejected_request_audit(audit, request) for audit in audits):
            return ControlResult(
                "CONTROL_REJECTED",
                request.action,
                request.reason,
                request.requested_enabled,
                bool(control.enabled),
                "REJECTED",
            )
        exact_replay = any(_same_request_audit(audit, request) for audit in audits)
        if request.action == "enable":
            if control.enabled:
                if exact_replay:
                    _add_audit(session, request, result="NOOP", effective=True)
                    commit_once()
                    return ControlResult(
                        "CONTROL_NOOP", request.action, request.reason, True, True, "NOOP"
                    )
                code = "CONTROL_ALREADY_ENABLED"
                _add_audit(session, request, result="REJECTED", effective=True, error=code)
                commit_once()
                return ControlResult(code, request.action, request.reason, True, True, "REJECTED")
            assert now is not None
            blocked = _activation_block(control, now, session)
            if blocked is not None:
                _add_audit(session, request, result="REJECTED", effective=False, error=blocked)
                commit_once()
                return ControlResult(
                    "CONTROL_REJECTED", request.action, request.reason, True, False, "REJECTED"
                )
            control.enabled = True
            _add_audit(session, request, result="SUCCESS", effective=True)
            commit_once()
            return ControlResult(
                "CONTROL_CHANGED", request.action, request.reason, True, True, "SUCCESS"
            )

        owner_hash = control.owner_hash
        if not control.enabled:
            _add_audit(session, request, result="NOOP", effective=False)
            commit_once()
            return ControlResult(
                "CONTROL_NOOP", request.action, request.reason, False, False, "NOOP", owner_hash
            )
        control.enabled = False
        _add_audit(session, request, result="SUCCESS", effective=False)
        commit_once()
        return ControlResult(
            "CONTROL_CHANGED", request.action, request.reason, False, False, "SUCCESS", owner_hash
        )
    except ControlError as error:
        rollback_failed = False
        try:
            session.rollback()
        except Exception:
            rollback_failed = True
        code = (
            "CONTROL_COMMIT_UNKNOWN"
            if commit_started or rollback_failed and commit_started
            else error.code if error.code in _RESULT_CODES else "CONTROL_STATE_UNAVAILABLE"
        )
        return ControlResult(
            code,
            request.action,
            request.reason,
            request.requested_enabled,
            None,
            "FAILURE",
            owner_hash if request.action == "disable" and commit_started else None,
        )
    except SQLAlchemyError:
        # A commit may have reached MySQL before the connection failed.  Never
        # retry a state-changing request after this point.
        with suppress(Exception):
            session.rollback()
        return ControlResult(
            "CONTROL_COMMIT_UNKNOWN" if commit_started else "CONTROL_STATE_UNAVAILABLE",
            request.action,
            request.reason,
            request.requested_enabled,
            None,
            "FAILURE",
            owner_hash if request.action == "disable" and commit_started else None,
        )
    except Exception:
        rollback_failed = False
        try:
            session.rollback()
        except Exception:
            rollback_failed = True
        return ControlResult(
            "CONTROL_COMMIT_UNKNOWN" if commit_started else "CONTROL_STATE_UNAVAILABLE",
            request.action,
            request.reason,
            request.requested_enabled,
            None,
            "FAILURE",
            owner_hash if request.action == "disable" and commit_started else None,
        )


__all__ = [
    "CONTROL_AUDIT_ACTION",
    "CONTROL_OBJECT_TYPE",
    "CONTROL_SERVICE_ACTOR",
    "PROXMOX_REFRESH_CONTROL",
    "PROXMOX_REFRESH_CONTROL_CHANGED",
    "PROXMOX_REFRESH_OPERATOR",
    "ControlError",
    "ControlRequest",
    "ControlResult",
    "ControlStatus",
    "canonical_request_hash",
    "database_now",
    "drain_snapshot",
    "execute",
    "locked_control",
    "read_fence",
    "require_schema_0023",
    "request_from_environment",
    "status",
    "validate_request",
]
