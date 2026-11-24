"""Fail-closed release completion and workspace reuse decisions.

This module deliberately contains no state transitions.  It answers one
question for the release state machine: can the instance be returned to the
allocator after the current release generation has closed?  The worker and
the synchronous release path both call this decision so they cannot grow
different cleanup rules.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app.core.config import get_settings
from app.db.models import (
    GuacamoleLaunchClaim,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    RemoteSession,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseSlot,
    WorkspacePolicy,
    WorkspacePool,
    WorkspaceReuseStatus,
)
from app.workspaces.resource_evaluator import proxmox_snapshot_reason_codes

REVOKE_PENDING = "REVOKE_PENDING"
REVOKE_DEAD_LETTER = "REVOKE_DEAD_LETTER"
RELEASE_GENERATION_MISSING = "RELEASE_GENERATION_MISSING"
ACTIVE_SESSION = "ACTIVE_SESSION"
EXTERNAL_SESSION_FACT = "EXTERNAL_SESSION_FACT"
OTHER_ACTIVE_FACT = "OTHER_ACTIVE_FACT"
BINDING_DRIFT = "BINDING_DRIFT"
CONFIGURATION_INVALID = "CONFIGURATION_INVALID"
PROXMOX_UNSAFE = "PROXMOX_UNSAFE"
DIRECTORY_CLEANUP_FAILED = "DIRECTORY_CLEANUP_FAILED"
FILE_TRANSFER_DISABLED_NO_DIRECTORY = "FILE_TRANSFER_DISABLED_NO_DIRECTORY"
DIRECTORY_NOT_REQUIRED = "DIRECTORY_NOT_REQUIRED"
_OPAQUE_DIRECTORY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,64}$")


class LeaseDirectoryCleaner(Protocol):
    """Boundary for the future lease-directory cleanup implementation."""

    def cleanup(self, lease_id: UUID) -> LeaseDirectoryCleanupResult: ...


@dataclass(frozen=True)
class LeaseDirectoryCleanupResult:
    success: bool
    reason_code: str
    performed: bool = False


class NoopLeaseDirectoryCleaner:
    """Prove that no transfer directory needs cleanup without mutating data.

    This adapter is intentionally not a cleanup implementation.  It is only
    safe while file transfer is disabled and the configured, exact opaque
    per-lease directory can be proven absent.  A configured root is never
    traversed or created.  The directory identity must come from the lease
    metadata callback; a lease UUID is never a directory fallback.
    """

    def __init__(
        self,
        *,
        file_transfer_enabled: bool = False,
        directory_root: str | None = None,
        directory_name_for_lease: Callable[[UUID], str | None] | None = None,
        lease_requires_directory: Callable[[UUID], bool] | None = None,
    ) -> None:
        self._file_transfer_enabled = file_transfer_enabled
        self._directory_root = directory_root
        self._directory_name_for_lease = directory_name_for_lease
        self._lease_requires_directory = lease_requires_directory

    def cleanup(self, lease_id: UUID) -> LeaseDirectoryCleanupResult:
        if self._file_transfer_enabled:
            return LeaseDirectoryCleanupResult(
                success=False,
                reason_code=DIRECTORY_CLEANUP_FAILED,
                performed=False,
            )
        try:
            if self._directory_name_for_lease is not None:
                name = self._directory_name_for_lease(lease_id)
                requires_directory = (
                    bool(self._lease_requires_directory(lease_id))
                    if self._lease_requires_directory is not None
                    else bool(name)
                )
                # A non-null metadata value is always a path claim, even for
                # a legacy lease whose direction flags are now off.  Validate
                # it before combining it with the configured root; the
                # ``requires_directory`` callback only decides whether a
                # null value is acceptable.
                if name is not None and (
                    not isinstance(name, str) or not _OPAQUE_DIRECTORY_PATTERN.fullmatch(name)
                ):
                    return LeaseDirectoryCleanupResult(
                        success=False,
                        reason_code=DIRECTORY_CLEANUP_FAILED,
                        performed=False,
                    )
                if name is None:
                    # Only a historical, direction-off lease with no opaque
                    # reference can pass without proving a root.
                    if requires_directory:
                        return LeaseDirectoryCleanupResult(
                            success=False,
                            reason_code=DIRECTORY_CLEANUP_FAILED,
                            performed=False,
                        )
                    return LeaseDirectoryCleanupResult(
                        success=True,
                        reason_code=DIRECTORY_NOT_REQUIRED,
                        performed=False,
                    )
            else:
                # With a configured root, an absent metadata seam is itself
                # an unverifiable cleanup boundary.  Never derive a path from
                # the lease UUID: doing so could mark a real opaque directory
                # as clean and incorrectly make the instance reusable.
                return LeaseDirectoryCleanupResult(
                    success=False,
                    reason_code=DIRECTORY_CLEANUP_FAILED,
                    performed=False,
                )
            if self._directory_root is None:
                # A non-null opaque lease directory cannot be proved or
                # removed without its mounted root.  Keep the reuse decision
                # fail-closed until deployment restores that root.
                return LeaseDirectoryCleanupResult(
                    success=False,
                    reason_code=DIRECTORY_CLEANUP_FAILED,
                    performed=False,
                )
            root = Path(self._directory_root)
            if not root.is_absolute() or root.is_symlink():
                return LeaseDirectoryCleanupResult(
                    success=False,
                    reason_code=DIRECTORY_CLEANUP_FAILED,
                    performed=False,
                )
            if not root.exists() or not root.is_dir():
                return LeaseDirectoryCleanupResult(
                    success=False,
                    reason_code=DIRECTORY_CLEANUP_FAILED,
                    performed=False,
                )
            lease_directory = root / name
            # ``is_symlink`` also catches a broken lease-directory link, which
            # must not be treated as an absent directory.
            if lease_directory.exists() or lease_directory.is_symlink():
                return LeaseDirectoryCleanupResult(
                    success=False,
                    reason_code=DIRECTORY_CLEANUP_FAILED,
                    performed=False,
                )
        except (OSError, ValueError, TypeError):
            return LeaseDirectoryCleanupResult(
                success=False,
                reason_code=DIRECTORY_CLEANUP_FAILED,
                performed=False,
            )
        return LeaseDirectoryCleanupResult(
            success=True,
            reason_code=FILE_TRANSFER_DISABLED_NO_DIRECTORY,
            performed=False,
        )


@dataclass(frozen=True)
class ReuseDecision:
    """The complete, stable result of a release-to-reuse evaluation."""

    ready: bool
    status: WorkspaceReuseStatus
    reason_codes: tuple[str, ...]
    cleanup_reason_code: str
    binding_fingerprint: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def binding_fingerprint(
    environment: RemoteEnvironment,
    instance: WorkspaceInstance,
    pool: WorkspacePool | None,
    *,
    session: Session | None = None,
) -> str:
    """Hash only the immutable lease-to-resource identity.

    Mutable runtime state (lease status, instance status, and Proxmox
    observations) is intentionally excluded.  A change to any assignment,
    compatibility, tunnel, or VM identity invalidates automatic reuse.
    """

    payload = {
        "environment_id": str(environment.id),
        "workspace_policy": environment.workspace_policy.value,
        "workspace_pool_id": (
            str(environment.workspace_pool_id) if environment.workspace_pool_id else None
        ),
        "pool_compatibility_key": pool.compatibility_key if pool is not None else None,
        "instance_id": str(instance.id),
        "pool_id": str(instance.pool_id) if instance.pool_id else None,
        "dedicated_environment_id": (
            str(instance.dedicated_environment_id) if instance.dedicated_environment_id else None
        ),
        "proxmox_node": instance.proxmox_node,
        "proxmox_vm_id": instance.proxmox_vm_id,
        "guacamole_connection_id": instance.guacamole_connection_id,
        "compatibility_key": instance.compatibility_key,
    }
    if environment.asset_list_enabled:
        from app.workspaces.asset_membership import asset_is_member

        owner_session = session or object_session(instance)
        payload["asset_list_member"] = owner_session is not None and asset_is_member(
            owner_session, environment, instance
        )
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _append_reason(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)


def _active_session_ids(session: Session, lease_id: UUID) -> set[UUID]:
    return set(
        session.scalars(
            select(RemoteSession.id).where(
                RemoteSession.lease_id == lease_id,
                RemoteSession.disconnected_at.is_(None),
            )
        ).all()
    )


def _latest_disconnect(session: Session, lease_id: UUID) -> datetime | None:
    return session.scalar(
        select(RemoteSession.disconnected_at)
        .where(
            RemoteSession.lease_id == lease_id,
            RemoteSession.disconnected_at.is_not(None),
        )
        .order_by(RemoteSession.disconnected_at.desc())
        .limit(1)
    )


def _has_current_external_fact(session: Session, lease: WorkspaceLease, now: datetime) -> bool:
    """Detect an external tunnel fact without treating old disconnect history as live.

    A CONNECTED intent or consumed claim with no RemoteSession is still an
    in-flight handoff.  Once a positive disconnect witness exists, facts
    created before that witness are historical and must not strand the lease.
    """

    if _active_session_ids(session, lease.id):
        return True
    sessions_exist = (
        session.scalar(select(RemoteSession.id).where(RemoteSession.lease_id == lease.id).limit(1))
        is not None
    )
    latest_disconnect = _latest_disconnect(session, lease.id)
    claims = session.scalars(
        select(GuacamoleLaunchClaim).where(
            GuacamoleLaunchClaim.lease_id == lease.id,
            GuacamoleLaunchClaim.state.in_(("COMMITTED", "CONSUMED")),
        )
    ).all()
    for claim in claims:
        if not sessions_exist or latest_disconnect is None:
            return True
        if claim.created_at > latest_disconnect:
            return True
        if claim.claim_expires_at > now and claim.created_at > latest_disconnect:
            return True

    intents = session.scalars(
        select(GuacamoleLaunchIntent).where(
            GuacamoleLaunchIntent.lease_id == lease.id,
            GuacamoleLaunchIntent.status.in_(
                (GuacamoleLaunchIntentStatus.PENDING, GuacamoleLaunchIntentStatus.CONNECTED)
            ),
        )
    ).all()
    for intent in intents:
        if intent.status == GuacamoleLaunchIntentStatus.PENDING:
            return True
        if not sessions_exist or latest_disconnect is None or intent.updated_at > latest_disconnect:
            return True
    return False


def _has_other_active_fact(session: Session, lease: WorkspaceLease) -> bool:
    if (
        session.scalar(
            select(WorkspaceLeaseSlot.workspace_instance_id).where(
                WorkspaceLeaseSlot.workspace_instance_id == lease.workspace_instance_id,
                WorkspaceLeaseSlot.lease_id != lease.id,
            )
        )
        is not None
    ):
        return True
    return (
        session.scalar(
            select(WorkspaceLease.id)
            .join(RemoteSession, RemoteSession.lease_id == WorkspaceLease.id)
            .where(
                WorkspaceLease.workspace_instance_id == lease.workspace_instance_id,
                WorkspaceLease.id != lease.id,
                RemoteSession.disconnected_at.is_(None),
            )
            .limit(1)
        )
        is not None
    )


def _revoke_reason_codes(session: Session, lease: WorkspaceLease) -> tuple[str, ...]:
    query = select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.lease_id == lease.id)
    if lease.release_generation is not None:
        query = query.where(
            GuacamoleRevokeOutbox.required_for_release.is_(True),
            GuacamoleRevokeOutbox.release_generation == lease.release_generation,
        )
    else:
        # A pre-FE012 release may still be completing against a legacy row.
        # It is accepted only when that row is durably successful; a missing
        # row remains unsafe and requires an explicit current generation.
        query = query.where(GuacamoleRevokeOutbox.required_for_release.is_(False))
    rows = session.scalars(query).all()
    if not rows:
        return (RELEASE_GENERATION_MISSING,)
    if any(row.status == "DEAD_LETTER" for row in rows):
        return (REVOKE_DEAD_LETTER,)
    if any(row.status != "SUCCEEDED" for row in rows):
        return (REVOKE_PENDING,)
    return ()


def evaluate_reuse(
    session: Session,
    lease: WorkspaceLease,
    instance: WorkspaceInstance,
    environment: RemoteEnvironment,
    pool: WorkspacePool | None,
    *,
    now: datetime | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
    proxmox_snapshot_max_age_seconds: int | None = None,
) -> ReuseDecision:
    """Evaluate every automatic reuse gate using stable reason codes."""

    current = now or _utcnow()
    reasons: list[str] = []
    current_binding = binding_fingerprint(environment, instance, pool, session=session)

    active_session_ids = _active_session_ids(session, lease.id)
    external_fact = _has_current_external_fact(session, lease, current)
    if active_session_ids:
        _append_reason(reasons, ACTIVE_SESSION)
    if external_fact:
        _append_reason(reasons, EXTERNAL_SESSION_FACT)
    if _has_other_active_fact(session, lease):
        _append_reason(reasons, OTHER_ACTIVE_FACT)

    revoke_reasons = _revoke_reason_codes(session, lease)
    # A current release generation with no outbox rows is safe only when there
    # was no external launch/session fact to revoke.  This is the normal
    # IN_USE-without-tunnel and DISCONNECTED-with-witness path.  A legacy
    # release without a generation remains fail-closed.
    if revoke_reasons == (RELEASE_GENERATION_MISSING,) and lease.release_generation is not None:
        if external_fact or active_session_ids:
            reasons.extend(revoke_reasons)
    else:
        reasons.extend(revoke_reasons)

    if lease.release_binding_fingerprint is None or (
        lease.release_binding_fingerprint != current_binding
    ):
        _append_reason(reasons, BINDING_DRIFT)

    if environment.asset_list_enabled:
        from app.workspaces.asset_membership import asset_is_member
        from app.workspaces.registration import admission_reason

        assignment_valid = (
            asset_is_member(session, environment, instance)
            and admission_reason(instance, environment=environment) is None
            and (
                environment.workspace_policy != WorkspacePolicy.POOL
                or (
                    pool is not None
                    and pool.enabled
                    and bool(pool.compatibility_key)
                    and instance.compatibility_key == pool.compatibility_key
                )
            )
        )
    else:
        assignment_valid = (
            environment.workspace_policy == WorkspacePolicy.DEDICATED
            and environment.workspace_pool_id is None
            and instance.dedicated_environment_id == environment.id
            and instance.pool_id is None
        ) or (
            environment.workspace_policy == WorkspacePolicy.POOL
            and environment.workspace_pool_id is not None
            and pool is not None
            and pool.enabled
            and bool(pool.compatibility_key)
            and instance.pool_id == environment.workspace_pool_id
            and instance.dedicated_environment_id is None
            and instance.compatibility_key == pool.compatibility_key
        )
    if (
        not assignment_valid
        or environment.status != RemoteEnvironmentStatus.ENABLED
        or not instance.proxmox_node
        or instance.proxmox_vm_id is None
        or not instance.guacamole_connection_id
    ):
        _append_reason(reasons, CONFIGURATION_INVALID)

    snapshot_max_age_seconds = (
        get_settings().proxmox_snapshot_max_age_seconds
        if proxmox_snapshot_max_age_seconds is None
        else proxmox_snapshot_max_age_seconds
    )
    pve_reasons = proxmox_snapshot_reason_codes(
        instance,
        now=current,
        max_age_seconds=snapshot_max_age_seconds,
    )
    if pve_reasons:
        _append_reason(reasons, PROXMOX_UNSAFE)

    if directory_cleaner is None:
        settings = get_settings()
        persisted = session.get(WorkspaceLease, lease.id)
        no_directory_required = (
            persisted is not None
            and persisted.file_upload_enabled is False
            and persisted.file_download_enabled is False
            and persisted.transfer_directory_name is None
        )

        def directory_metadata(lease_id: UUID) -> WorkspaceLease:
            stored = session.get(WorkspaceLease, lease_id)
            if (
                stored is None
                or type(stored.file_upload_enabled) is not bool
                or type(stored.file_download_enabled) is not bool
            ):
                raise ValueError(DIRECTORY_CLEANUP_FAILED)
            return stored

        if (
            settings.file_transfer_enabled
            and settings.file_transfer_directory_root
            and not no_directory_required
        ):
            # Keep the default release path safe without making callers know
            # how the opaque lease directory is stored.  The import is lazy
            # to avoid a module cycle between the reuse protocol and the
            # concrete cleaner.
            from app.workspaces.file_transfer import LeaseTransferDirectoryCleaner

            cleaner = LeaseTransferDirectoryCleaner(
                settings.file_transfer_directory_root,
                lambda lease_id: directory_metadata(lease_id).transfer_directory_name,
            )
        else:
            cleaner = NoopLeaseDirectoryCleaner(
                # A persisted NO_FILE lease has no directory even while the
                # global subsystem serves other leases. Keep Noop's enabled
                # guard unchanged for every unproven or non-null path claim.
                file_transfer_enabled=(
                    settings.file_transfer_enabled and not no_directory_required
                ),
                directory_root=settings.file_transfer_directory_root,
                directory_name_for_lease=lambda lease_id: directory_metadata(
                    lease_id
                ).transfer_directory_name,
                lease_requires_directory=lambda lease_id: (
                    directory_metadata(lease_id).file_upload_enabled
                    or directory_metadata(lease_id).file_download_enabled
                ),
            )
    else:
        cleaner = directory_cleaner
    try:
        cleanup = cleaner.cleanup(lease.id)
    except Exception:
        # Directory cleanup is a reuse gate.  Adapter failures must remain a
        # stable fail-closed decision and must not strand the worker with an
        # implementation-specific exception or message.
        cleanup = LeaseDirectoryCleanupResult(
            success=False,
            reason_code=DIRECTORY_CLEANUP_FAILED,
            performed=False,
        )
    if not cleanup.success:
        _append_reason(reasons, DIRECTORY_CLEANUP_FAILED)
        cleanup = LeaseDirectoryCleanupResult(
            success=False,
            reason_code=DIRECTORY_CLEANUP_FAILED,
            performed=cleanup.performed,
        )

    return ReuseDecision(
        ready=not reasons,
        status=WorkspaceReuseStatus.READY if not reasons else WorkspaceReuseStatus.CLEANUP_REQUIRED,
        reason_codes=tuple(reasons),
        cleanup_reason_code=cleanup.reason_code,
        binding_fingerprint=current_binding,
    )


__all__ = [
    "BINDING_DRIFT",
    "CONFIGURATION_INVALID",
    "DIRECTORY_CLEANUP_FAILED",
    "DIRECTORY_NOT_REQUIRED",
    "EXTERNAL_SESSION_FACT",
    "FILE_TRANSFER_DISABLED_NO_DIRECTORY",
    "LeaseDirectoryCleanupResult",
    "LeaseDirectoryCleaner",
    "NoopLeaseDirectoryCleaner",
    "PROXMOX_UNSAFE",
    "RELEASE_GENERATION_MISSING",
    "REVOKE_DEAD_LETTER",
    "REVOKE_PENDING",
    "ReuseDecision",
    "binding_fingerprint",
    "evaluate_reuse",
]
