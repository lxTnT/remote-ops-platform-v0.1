"""Shared Proxmox observation reservation and completion service."""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import AuditLog, WorkspaceInstance
from app.proxmox.provider import (
    PROXMOX_CALL_TIMEOUT_MAX_SECONDS,
    ProxmoxFailureReason,
    ProxmoxProvider,
    ProxmoxProviderError,
    ProxmoxVmSnapshot,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


OBSERVATION_TRIGGERS = frozenset({"ADMIN", "ACQUIRE", "RELEASE", "GUACAMOLE", "BACKGROUND"})
_OBSERVATION_STATE_FIELDS = (
    "observation_generation",
    "observation_applied_generation",
    "observation_binding_revision",
    "observation_settled_generation",
    "observation_started_at",
    "observation_received_at",
    "observation_deadline_at",
    "observation_binding_hash",
    "proxmox_refresh_claim_hash",
    "proxmox_refresh_claim_until",
    "proxmox_refresh_next_attempt_at",
    "proxmox_refresh_failure_count",
    "observation_result",
)
_MAX_OBSERVATION_VERSION = (1 << 63) - 1


@dataclass(frozen=True)
class ObservationTicket:
    """Immutable identity of one provider attempt reserved by a locked row."""

    instance_id: UUID
    generation: int
    binding_revision: int
    binding_hash: str
    node: str
    vm_id: int
    trigger: str
    provider_identity: str | None
    started_at: datetime
    deadline_at: datetime
    monotonic_start: float
    claim_hash: str
    persisted_state: bool


@dataclass(frozen=True)
class ObservationCompletion:
    """Result of a lock-local completion CAS; no transaction is committed here."""

    accepted: bool
    reason: str
    instance: WorkspaceInstance


def _has_observation_state(instance: WorkspaceInstance) -> bool:
    return all(hasattr(type(instance), field) for field in _OBSERVATION_STATE_FIELDS)


def _int_state(instance: WorkspaceInstance, field: str, default: int = 0) -> int:
    value = getattr(instance, field, default)
    return default if value is None else int(value)


def _next_observation_version(instance: WorkspaceInstance, field: str) -> int:
    value = _int_state(instance, field)
    if value < 0 or value >= _MAX_OBSERVATION_VERSION:
        raise AppError(
            "PROXMOX_OBSERVATION_VERSION_EXHAUSTED",
            "Proxmox observation version is exhausted",
            409,
        )
    return value + 1


def _validate_observation_version(instance: WorkspaceInstance, field: str) -> int:
    value = _int_state(instance, field)
    if value < 0 or value > _MAX_OBSERVATION_VERSION:
        raise AppError(
            "PROXMOX_OBSERVATION_VERSION_INVALID",
            "Proxmox observation version is invalid",
            409,
        )
    return value


def binding_hash(instance: WorkspaceInstance, *, provider_identity: str | None = None) -> str:
    """Return a stable hash of the instance identity used by a PVE observation."""

    payload = {
        "instance_id": str(instance.id),
        "pool_id": str(instance.pool_id) if instance.pool_id is not None else None,
        "dedicated_environment_id": (
            str(instance.dedicated_environment_id)
            if instance.dedicated_environment_id is not None
            else None
        ),
        "proxmox_node": instance.proxmox_node,
        "proxmox_vm_id": instance.proxmox_vm_id,
        "vm_name": instance.vm_name,
        "vm_ip": instance.vm_ip,
        "guacamole_connection_id": instance.guacamole_connection_id,
        "compatibility_key": instance.compatibility_key,
        "provider_identity": provider_identity,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _clear_observation_claim(instance: WorkspaceInstance) -> None:
    if not _has_observation_state(instance):
        return
    instance.proxmox_refresh_claim_hash = None
    instance.proxmox_refresh_claim_until = None


def invalidate_observation_binding(instance: WorkspaceInstance) -> None:
    """Fence an instance-bound provider result after an administrator rebind."""

    if not _has_observation_state(instance):
        return
    generation = _next_observation_version(instance, "observation_generation")
    revision = _next_observation_version(instance, "observation_binding_revision")
    instance.observation_generation = generation
    instance.observation_binding_revision = revision
    instance.observation_binding_hash = binding_hash(instance)
    _clear_observation_claim(instance)
    instance.observation_started_at = None
    instance.observation_deadline_at = None
    # The old attempt belongs to the old binding. Keep historical timestamps,
    # but do not present its failure/success as an observation of the new one.
    instance.observation_result = None
    instance.proxmox_refresh_next_attempt_at = None
    instance.proxmox_status_reason = "binding_changed"


def provider_identity(provider: ProxmoxProvider) -> str:
    """Return a non-secret identity for the provider and its configured source."""

    provider_type = type(provider)
    settings = getattr(provider, "_settings", None)
    base_url = getattr(settings, "proxmox_api_base_url", None)
    if base_url is None:
        base_url = getattr(provider, "proxmox_api_base_url", None)
    source = "" if base_url is None else str(base_url)
    payload = f"{provider_type.__module__}.{provider_type.__qualname__}|{source}"
    return hashlib.sha256(payload.encode()).hexdigest()


def reserve_locked_observation(
    instance: WorkspaceInstance,
    *,
    now: datetime,
    timeout_seconds: float,
    trigger: str = "ADMIN",
    monotonic_start: float | None = None,
    provider_identity: str | None = None,
) -> ObservationTicket:
    """Reserve one observation while the caller holds the instance row lock.

    This function deliberately does not commit.  The scheduler owns the
    control-row lock before calling it for BACKGROUND; foreground callers use
    a short transaction around the instance lock and this function.
    """

    if trigger not in OBSERVATION_TRIGGERS:
        raise AppError("PROXMOX_REFRESH_TRIGGER_INVALID", "Refresh trigger is invalid", 422)
    try:
        timeout = float(timeout_seconds)
    except (TypeError, ValueError) as exc:
        raise AppError(
            "PROXMOX_TIMEOUT_INVALID", "Proxmox refresh timeout is invalid", 422
        ) from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise AppError("PROXMOX_TIMEOUT_INVALID", "Proxmox refresh timeout is invalid", 422)
    if now.tzinfo is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    persisted_state = _has_observation_state(instance)
    if persisted_state and not provider_identity:
        raise AppError(
            "PROXMOX_PROVIDER_IDENTITY_INVALID",
            "Proxmox provider identity is required",
            422,
        )
    existing_until = getattr(instance, "proxmox_refresh_claim_until", None)
    existing_claim = getattr(instance, "proxmox_refresh_claim_hash", None)
    if (
        trigger == "BACKGROUND"
        and existing_claim
        and existing_until is not None
        and existing_until > now
    ):
        raise AppError("PROXMOX_REFRESH_IN_PROGRESS", "Proxmox refresh is already in progress", 409)

    generation = _next_observation_version(instance, "observation_generation")
    revision = _validate_observation_version(instance, "observation_binding_revision")
    current_binding_hash = binding_hash(instance, provider_identity=provider_identity)
    deadline = now + timedelta(seconds=timeout)
    nonce = uuid4().hex
    claim_hash = hashlib.sha256(
        f"{instance.id}:{generation}:{revision}:{current_binding_hash}:{nonce}".encode()
    ).hexdigest()
    background_claim = trigger == "BACKGROUND"
    if persisted_state:
        instance.observation_generation = generation
        instance.observation_binding_revision = revision
        instance.observation_binding_hash = current_binding_hash
        instance.observation_started_at = now
        instance.observation_deadline_at = deadline
        if background_claim:
            instance.proxmox_refresh_claim_hash = claim_hash
            instance.proxmox_refresh_claim_until = deadline
    else:
        # Keep the unit-level API useful against the pre-migration model.  The
        # legacy refresh facade carries the ticket across its two transactions.
        instance.observation_generation = generation
        instance.observation_binding_revision = revision
        instance.observation_binding_hash = current_binding_hash
        instance.observation_deadline_at = deadline
        instance.proxmox_refresh_claim_hash = claim_hash
    return ObservationTicket(
        instance_id=instance.id,
        generation=generation,
        binding_revision=revision,
        binding_hash=current_binding_hash,
        node=instance.proxmox_node,
        vm_id=instance.proxmox_vm_id,
        trigger=trigger,
        provider_identity=provider_identity,
        started_at=now,
        deadline_at=deadline,
        monotonic_start=time.monotonic() if monotonic_start is None else monotonic_start,
        claim_hash=claim_hash,
        persisted_state=persisted_state,
    )


def _refresh_error(reason: ProxmoxFailureReason) -> AppError:
    if reason == ProxmoxFailureReason.NOT_CONFIGURED:
        return AppError(
            "PROXMOX_NOT_CONFIGURED", "Proxmox status refresh is not configured", status_code=503
        )
    if reason == ProxmoxFailureReason.NOT_FOUND:
        return AppError("PROXMOX_VM_NOT_FOUND", "Proxmox VM status could not be found", 502)
    if reason in {
        ProxmoxFailureReason.UNAUTHORIZED,
        ProxmoxFailureReason.FORBIDDEN,
    }:
        return AppError("PROXMOX_ACCESS_DENIED", "Proxmox status refresh was denied", 502)
    if reason == ProxmoxFailureReason.MALFORMED_RESPONSE:
        return AppError("PROXMOX_RESPONSE_INVALID", "Proxmox returned an invalid status", 502)
    return AppError("PROXMOX_UNAVAILABLE", "Proxmox status refresh is unavailable", 503)


def _audit(
    session: Session,
    *,
    actor_user_id: UUID | None,
    action: str,
    object_id: UUID,
    result: str,
    source_ip: str | None,
    summary: dict[str, object],
) -> None:
    # Summary is assembled from stable categories and identifiers only.  Never
    # add provider URLs, Authorization headers, or raw response bodies here.
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            object_type="WORKSPACE_INSTANCE",
            object_id=object_id,
            result=result,
            source_ip=source_ip,
            change_summary=summary,
        )
    )


def _locked_instance(session: Session, instance_id: UUID) -> WorkspaceInstance:
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if instance is None:
        raise AppError("WORKSPACE_NOT_FOUND", "Workspace instance not found", 404)
    return instance


def _validate_snapshot(instance: WorkspaceInstance, snapshot: ProxmoxVmSnapshot) -> None:
    if snapshot.node != instance.proxmox_node or snapshot.vm_id != instance.proxmox_vm_id:
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)


def _apply_snapshot(instance: WorkspaceInstance, snapshot: ProxmoxVmSnapshot) -> None:
    instance.proxmox_status = snapshot.status
    instance.proxmox_status_reason = (
        "provider_status_unknown" if snapshot.status.value == "UNKNOWN" else "provider_status"
    )
    instance.proxmox_observed_name = snapshot.name
    instance.proxmox_uptime_seconds = snapshot.uptime_seconds
    instance.proxmox_cpu_usage = snapshot.cpu_usage
    instance.proxmox_memory_used_bytes = snapshot.memory_used_bytes
    instance.proxmox_memory_max_bytes = snapshot.memory_max_bytes
    instance.proxmox_last_synced_at = snapshot.collected_at
    # Keep last-error fields as historical evidence.  A successful refresh must
    # not erase the fact that an earlier refresh failed.


def _observation_snapshot(
    ticket: ObservationTicket,
    snapshot: ProxmoxVmSnapshot,
    received_at: datetime,
) -> ProxmoxVmSnapshot:
    """Validate the provider timestamp, then store the DB reservation time.

    Provider clocks are useful only as a consistency signal.  Freshness and
    scheduling are anchored to the database sample taken when the ticket was
    reserved, so an adapter cannot extend freshness with an arbitrary clock.
    """

    collected_at = snapshot.collected_at
    if not isinstance(collected_at, datetime):
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
    if collected_at.tzinfo is not None:
        collected_at = collected_at.astimezone(timezone.utc).replace(tzinfo=None)
    if collected_at > received_at + timedelta(seconds=2):
        raise ProxmoxProviderError(ProxmoxFailureReason.MALFORMED_RESPONSE)
    return replace(snapshot, collected_at=ticket.started_at)


def _failure_reason(value: ProxmoxFailureReason | str) -> ProxmoxFailureReason:
    if isinstance(value, ProxmoxFailureReason):
        return value
    try:
        return ProxmoxFailureReason(str(value).strip().lower())
    except ValueError:
        return ProxmoxFailureReason.PROVIDER_UNAVAILABLE


def _success_due(instance_id: UUID, when: datetime) -> datetime:
    try:
        from app.tasks.proxmox_refresh_scheduler import success_due

        return success_due(instance_id, when)
    except (ImportError, AttributeError):
        return when + timedelta(seconds=300)


def _failure_due(instance_id: UUID, when: datetime, failure_count: int, reason: str) -> datetime:
    try:
        from app.tasks.proxmox_refresh_scheduler import failure_delay

        delay = failure_delay(instance_id, failure_count, reason)
    except (ImportError, AttributeError):
        delay = min(300.0, max(30.0, 30.0 * (2 ** min(max(failure_count - 1, 0), 4))))
    return when + timedelta(seconds=delay)


def _audit_completion(
    session: Session,
    *,
    instance: WorkspaceInstance,
    ticket: ObservationTicket,
    result: str,
    reason: str | None,
    actor_user_id: UUID | None,
    source_ip: str | None,
    service_actor: str | None,
    snapshot: ProxmoxVmSnapshot | None = None,
) -> None:
    action = "PROXMOX_STATUS_REFRESHED" if result == "SUCCESS" else "PROXMOX_STATUS_REFRESH_FAILED"
    summary: dict[str, object] = {
        "trigger": ticket.trigger,
        "generation": ticket.generation,
        "result": result,
    }
    if reason is not None:
        summary["reason"] = reason
    if snapshot is not None:
        summary.update(
            {
                "proxmox_status": snapshot.status.value,
                "snapshot_at": snapshot.collected_at.isoformat(),
            }
        )
    if service_actor is not None:
        summary["service_actor"] = service_actor
    _audit(
        session,
        actor_user_id=actor_user_id,
        action=action,
        object_id=instance.id,
        result=result,
        source_ip=source_ip,
        summary=summary,
    )


def _database_now(session: Session) -> datetime:
    """Read the authoritative UTC clock for a short writer transaction.

    Production uses MySQL's microsecond UTC clock.  The local fallback keeps
    SQLite unit fixtures usable; the scheduler has the same explicit
    portability boundary.
    """

    if session.get_bind().dialect.name == "mysql":
        value = session.execute(text("SELECT UTC_TIMESTAMP(6)")).scalar_one()
        if not isinstance(value, datetime):  # pragma: no cover - driver invariant
            raise RuntimeError("DATABASE_UTC_CLOCK_INVALID")
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    return _utcnow()


def complete_locked_observation(
    session: Session,
    instance: WorkspaceInstance,
    ticket: ObservationTicket,
    *,
    snapshot: ProxmoxVmSnapshot | None = None,
    failure_reason: ProxmoxFailureReason | str | None = None,
    received_at: datetime | None = None,
    monotonic_now: float | None = None,
    current_provider_identity: str | None = None,
    actor_user_id: UUID | None = None,
    source_ip: str | None = None,
    service_actor: str | None = None,
) -> ObservationCompletion:
    """Complete one reserved attempt while the caller holds the row lock.

    No commit is performed.  Every provider result must arrive strictly before
    the ticket deadline.  Background timeout and abandonment remain the
    scheduler's durable pending-settlement responsibility.
    """

    if snapshot is not None and failure_reason is not None:
        raise ValueError("snapshot and failure_reason are mutually exclusive")
    if snapshot is None and failure_reason is None:
        raise ValueError("one completion result is required")
    received = received_at or _utcnow()
    if received.tzinfo is not None:
        received = received.astimezone(timezone.utc).replace(tzinfo=None)
    monotonic_sample = time.monotonic() if monotonic_now is None else monotonic_now
    persisted_state = ticket.persisted_state and _has_observation_state(instance)
    if persisted_state:
        current_claim = getattr(instance, "proxmox_refresh_claim_hash", None)
        current_generation = _int_state(instance, "observation_generation")
        current_revision = _int_state(instance, "observation_binding_revision")
        current_binding = getattr(instance, "observation_binding_hash", None)
        claim_mismatch = ticket.trigger == "BACKGROUND" and current_claim != ticket.claim_hash
        provider_mismatch = (
            ticket.provider_identity is not None
            and current_provider_identity != ticket.provider_identity
        )
        fresh_binding = binding_hash(
            instance,
            provider_identity=(
                current_provider_identity if ticket.provider_identity is not None else None
            ),
        )
        if (
            claim_mismatch
            or provider_mismatch
            or current_generation != ticket.generation
            or current_revision != ticket.binding_revision
            or current_binding != ticket.binding_hash
            or fresh_binding != ticket.binding_hash
        ):
            _audit_completion(
                session,
                instance=instance,
                ticket=ticket,
                result="DISCARDED",
                reason="SUPERSEDED",
                actor_user_id=actor_user_id,
                source_ip=source_ip,
                service_actor=service_actor,
            )
            return ObservationCompletion(False, "SUPERSEDED", instance)
        if _int_state(instance, "observation_settled_generation") >= ticket.generation:
            return ObservationCompletion(False, "ALREADY_SETTLED", instance)
    timeout_seconds = (ticket.deadline_at - ticket.started_at).total_seconds()
    wall_elapsed = (received - ticket.started_at).total_seconds()
    mono_elapsed = monotonic_sample - ticket.monotonic_start
    if wall_elapsed < 0 or mono_elapsed < 0 or abs(wall_elapsed - mono_elapsed) > 2:
        _audit_completion(
            session,
            instance=instance,
            ticket=ticket,
            result="DISCARDED",
            reason="TIME_ANOMALY",
            actor_user_id=actor_user_id,
            source_ip=source_ip,
            service_actor=service_actor,
        )
        return ObservationCompletion(False, "TIME_ANOMALY", instance)
    deadline_exceeded = (
        received >= ticket.deadline_at
        or monotonic_sample >= ticket.monotonic_start + timeout_seconds
    )
    if deadline_exceeded:
        # A background claim is intentionally left intact.  The scheduler's
        # durable pending settlement owns timeout/abandonment and needs the
        # original claim for its CAS; foreground tickets have no persisted
        # claim to clear.
        _audit_completion(
            session,
            instance=instance,
            ticket=ticket,
            result="DISCARDED",
            reason="DEADLINE_EXCEEDED",
            actor_user_id=actor_user_id,
            source_ip=source_ip,
            service_actor=service_actor,
        )
        return ObservationCompletion(False, "DEADLINE_EXCEEDED", instance)

    if snapshot is not None:
        try:
            snapshot = _observation_snapshot(ticket, snapshot, received)
            if (
                snapshot.node != ticket.node
                or snapshot.vm_id != ticket.vm_id
                or snapshot.node != instance.proxmox_node
                or snapshot.vm_id != instance.proxmox_vm_id
            ):
                failure_reason = ProxmoxFailureReason.MALFORMED_RESPONSE
        except (AttributeError, TypeError, ValueError, ProxmoxProviderError) as exc:
            failure_reason = (
                exc.reason
                if isinstance(exc, ProxmoxProviderError)
                else ProxmoxFailureReason.MALFORMED_RESPONSE
            )

    if failure_reason is None and snapshot is not None:
        _apply_snapshot(instance, snapshot)
        if persisted_state:
            instance.observation_result = "SUCCESS"
            instance.observation_received_at = received
            instance.observation_deadline_at = None
            instance.observation_applied_generation = ticket.generation
            instance.observation_settled_generation = ticket.generation
            instance.proxmox_refresh_failure_count = 0
            instance.proxmox_refresh_next_attempt_at = _success_due(instance.id, ticket.started_at)
            _clear_observation_claim(instance)
        _audit_completion(
            session,
            instance=instance,
            ticket=ticket,
            result="SUCCESS",
            reason=None,
            actor_user_id=actor_user_id,
            source_ip=source_ip,
            service_actor=service_actor,
            snapshot=snapshot,
        )
        return ObservationCompletion(True, "SUCCESS", instance)

    reason = _failure_reason(failure_reason or ProxmoxFailureReason.PROVIDER_UNAVAILABLE)
    if persisted_state:
        failure_count = _int_state(instance, "proxmox_refresh_failure_count") + 1
        instance.observation_result = "FAILURE"
        instance.observation_received_at = received
        instance.observation_deadline_at = None
        instance.observation_applied_generation = ticket.generation
        instance.observation_settled_generation = ticket.generation
        instance.proxmox_refresh_failure_count = failure_count
        instance.proxmox_refresh_next_attempt_at = _failure_due(
            instance.id, received, failure_count, reason.value
        )
        _clear_observation_claim(instance)
    instance.proxmox_last_error_at = max(
        received,
        (
            instance.proxmox_last_synced_at + timedelta(microseconds=1)
            if instance.proxmox_last_synced_at is not None
            else received
        ),
    )
    instance.proxmox_last_error_code = reason.value
    _audit_completion(
        session,
        instance=instance,
        ticket=ticket,
        result="FAILURE",
        reason=reason.value,
        actor_user_id=actor_user_id,
        source_ip=source_ip,
        service_actor=service_actor,
    )
    return ObservationCompletion(True, reason.value, instance)


def refresh_workspace_instance(
    session: Session,
    *,
    instance_id: UUID,
    actor_user_id: UUID,
    provider: ProxmoxProvider,
    timeout_seconds: float | None = None,
    source_ip: str | None = None,
    trigger: str = "ADMIN",
    service_actor: str | None = None,
) -> WorkspaceInstance:
    """Reserve, read, and complete one observation without holding DB locks over I/O."""

    session.rollback()
    effective_timeout = (
        PROXMOX_CALL_TIMEOUT_MAX_SECONDS
        if timeout_seconds is None
        else min(float(timeout_seconds), PROXMOX_CALL_TIMEOUT_MAX_SECONDS)
    )
    monotonic_start = time.monotonic()
    reserved_at = _database_now(session)
    locked = _locked_instance(session, instance_id)
    ticket = reserve_locked_observation(
        locked,
        now=reserved_at,
        timeout_seconds=effective_timeout,
        trigger=trigger,
        monotonic_start=monotonic_start,
        provider_identity=provider_identity(provider),
    )
    business_status = locked.status
    session.commit()

    try:
        snapshot = provider.get_vm_status(
            node=ticket.node,
            vm_id=ticket.vm_id,
            timeout_seconds=timeout_seconds,
        )
    except ProxmoxProviderError as exc:
        reason = exc.reason
        session.rollback()
        locked = _locked_instance(session, instance_id)
        outcome = complete_locked_observation(
            session,
            locked,
            ticket,
            failure_reason=reason,
            received_at=_database_now(session),
            monotonic_now=time.monotonic(),
            current_provider_identity=provider_identity(provider),
            actor_user_id=actor_user_id,
            source_ip=source_ip,
            service_actor=service_actor,
        )
        session.commit()
        del outcome
        raise _refresh_error(reason) from exc
    except Exception as exc:
        reason = ProxmoxFailureReason.PROVIDER_UNAVAILABLE
        session.rollback()
        locked = _locked_instance(session, instance_id)
        outcome = complete_locked_observation(
            session,
            locked,
            ticket,
            failure_reason=reason,
            received_at=_database_now(session),
            monotonic_now=time.monotonic(),
            current_provider_identity=provider_identity(provider),
            actor_user_id=actor_user_id,
            source_ip=source_ip,
            service_actor=service_actor,
        )
        session.commit()
        del outcome
        raise _refresh_error(reason) from exc

    session.rollback()
    locked = _locked_instance(session, instance_id)
    outcome = complete_locked_observation(
        session,
        locked,
        ticket,
        snapshot=snapshot,
        received_at=_database_now(session),
        monotonic_now=time.monotonic(),
        current_provider_identity=provider_identity(provider),
        actor_user_id=actor_user_id,
        source_ip=source_ip,
        service_actor=service_actor,
    )
    if not outcome.accepted:
        session.commit()
        if outcome.reason == "DEADLINE_EXCEEDED":
            raise AppError(
                "PROXMOX_REFRESH_DEADLINE",
                "Proxmox status refresh exceeded its deadline",
                504,
            )
        raise AppError(
            "PROXMOX_REFRESH_SUPERSEDED",
            "Proxmox status refresh was superseded by a binding change",
            409,
        )
    if outcome.reason != "SUCCESS":
        reason = _failure_reason(outcome.reason)
        session.commit()
        raise _refresh_error(reason)
    if locked.status != business_status:
        session.rollback()
        raise AppError("PROXMOX_STATUS_STATE_MUTATION", "Workspace state was not changed", 500)
    session.commit()
    return locked


__all__ = [
    "ObservationCompletion",
    "ObservationTicket",
    "binding_hash",
    "complete_locked_observation",
    "invalidate_observation_binding",
    "provider_identity",
    "refresh_workspace_instance",
    "reserve_locked_observation",
]
