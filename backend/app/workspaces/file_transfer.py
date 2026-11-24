"""Formal lease-scoped file-transfer domain services.

The Guacamole extension is the exact protocol event source.  This module is
the durable RemoteOps side of that contract: it freezes a lease policy,
validates the server-side directory boundary, persists a redacted audit row
before data may flow, and makes terminal events idempotent.

It intentionally contains no browser-facing upload endpoint and no watcher
logic.  A caller that does not have an exact protocol event must not call
``start`` or ``terminal`` as a substitute for the extension.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    AuditLog,
    FileTransferOutbox,
    FileTransferRecord,
    FileTransferSetting,
    TransferDirection,
    TransferStatus,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
)
from app.workspaces.reuse import LeaseDirectoryCleanupResult

LEASE_DIRECTORY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
TRANSFER_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,255}$")
EXTENSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
FILE_NAME_DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MAX_VOLUME_USAGE_RATIO = 0.80
MIN_HOST_FREE_BYTES = 20 * 1024**3
GLOBAL_SETTING_ID = "global"
TRANSFER_ROOT_NAME = "/transfer"
DRIVE_NAME = "RemoteOps-Files"
MAX_TRANSFER_STATE_VERSION = (1 << 63) - 1

_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_CONTROL_CHARS = frozenset(chr(index) for index in range(32)) | {chr(127)}


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def lock_transfer_start_resources(
    session: Session, lease_id: UUID
) -> tuple[WorkspaceLease, WorkspaceInstance]:
    """Lock and refresh the lease→instance admission boundary.

    Transfer START is an activity fact, so it must serialize with release,
    disconnect, expiry, and instance lifecycle writers before checking the
    current state.  The caller may have an ORM object from an earlier
    authorization read; ``populate_existing`` deliberately replaces that
    snapshot while the rows are locked.
    """

    lease = session.scalar(
        select(WorkspaceLease)
        .where(WorkspaceLease.id == lease_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if lease is None:
        raise ValueError("LEASE_TRANSFER_NOT_ACTIVE")
    instance = session.scalar(
        select(WorkspaceInstance)
        .where(WorkspaceInstance.id == lease.workspace_instance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if instance is None:
        raise ValueError("WORKSPACE_INSTANCE_NOT_FOUND")
    return lease, instance


def new_lease_directory_name() -> str:
    """Return a random opaque directory component, never a lease UUID."""

    # token_urlsafe(24) is 32 characters from the permitted alphabet.
    return secrets.token_urlsafe(24).rstrip("=").replace("/", "_").replace("+", "-")


def _required_directory_name(value: str) -> str:
    if not isinstance(value, str) or not LEASE_DIRECTORY_PATTERN.fullmatch(value):
        raise ValueError("lease directory name is invalid")
    return value


def lease_directory_path(transfer_root: Path | str, directory_name: str) -> Path:
    """Resolve an opaque lease directory and prove it stays under the root."""

    name = _required_directory_name(directory_name)
    root = Path(transfer_root).resolve(strict=False)
    candidate = (root / name).resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("lease directory escapes transfer root") from exc
    if candidate == root:
        raise ValueError("lease directory must not be the transfer root")
    return candidate


def prepare_lease_directory(
    transfer_root: Path | str | None,
    directory_name: str,
    *,
    group_id: int | None = 1000,
    mode: int = 0o770,
) -> Path:
    """Create one opaque lease directory under an existing transfer root.

    The root is provisioned by deployment and is never created or repaired by
    an API request.  Refusing a missing/symlink root makes a bad volume a
    visible acquisition failure instead of silently writing to the container
    filesystem.  The directory and its fixed ``Download`` child are created
    with the guacd group so both API lifecycle cleanup and guacd's drive
    implementation can access them.
    """

    if transfer_root is None:
        raise ValueError("TRANSFER_DIRECTORY_UNAVAILABLE")
    root_path = Path(transfer_root)
    if root_path.is_symlink() or not root_path.exists() or not root_path.is_dir():
        raise ValueError("TRANSFER_DIRECTORY_UNAVAILABLE")
    root = root_path.resolve(strict=True)
    candidate = lease_directory_path(root, directory_name)
    if candidate.exists() or candidate.is_symlink():
        # A random collision or a pre-existing entry is never reused for a new
        # lease.  Reuse would cross lease boundaries and expose old files.
        raise ValueError("TRANSFER_DIRECTORY_COLLISION")
    download_directory = candidate / "Download"
    try:
        candidate.mkdir(mode=mode)
        os.chmod(candidate, mode)
        if group_id is not None and hasattr(os, "chown"):
            os.chown(candidate, -1, int(group_id))
        # guacd's RDPDR implementation writes special downloads into this
        # fixed child before it emits the protocol-level ``file`` instruction.
        # Provision it atomically with the lease so the first Windows write
        # cannot fail with a missing-directory error.
        download_directory.mkdir(mode=mode)
        os.chmod(download_directory, mode)
        if group_id is not None and hasattr(os, "chown"):
            os.chown(download_directory, -1, int(group_id))
    except (OSError, ValueError) as exc:
        try:
            if download_directory.exists() and not download_directory.is_symlink():
                download_directory.rmdir()
            if candidate.exists() and not candidate.is_symlink():
                candidate.rmdir()
        except OSError:
            pass
        raise ValueError("TRANSFER_DIRECTORY_UNAVAILABLE") from exc
    return candidate


def _reject_text(value: str, label: str) -> None:
    if "\x00" in value or any(character in _CONTROL_CHARS for character in value):
        raise ValueError(f"{label} contains control characters")


def _is_reserved_windows_name(component: str) -> bool:
    stem = component.split(".", 1)[0].rstrip(" .").upper()
    return stem in _WINDOWS_RESERVED_NAMES


def validate_transfer_path(relative_name: str, lease_root: Path | str) -> Path:
    """Validate a Guacamole object name against a lease root.

    Guacamole object names are POSIX-style even when the remote VM is
    Windows.  Backslashes, empty segments, traversal, control characters,
    reserved Windows device names and symlink escapes are rejected.
    """

    if not isinstance(relative_name, str) or not relative_name:
        raise ValueError("file path is invalid")
    _reject_text(relative_name, "file path")
    if "\\" in relative_name or relative_name.startswith("/"):
        raise ValueError("file path is invalid")
    parts = relative_name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("file path is invalid")
    if any(_is_reserved_windows_name(part) or part.endswith((".", " ")) for part in parts):
        raise ValueError("file path is invalid")
    root = Path(lease_root).resolve(strict=False)
    candidate = (root.joinpath(*parts)).resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("file path escapes lease directory") from exc
    return candidate


def opaque_file_name_digest(file_name: str) -> str:
    if not isinstance(file_name, str) or not file_name:
        raise ValueError("file name is invalid")
    _reject_text(file_name, "file name")
    return hashlib.sha256(file_name.encode("utf-8")).hexdigest()


def derive_policy_label(upload_enabled: bool, download_enabled: bool) -> str:
    if upload_enabled and download_enabled:
        return "BOTH"
    if upload_enabled:
        return "UPLOAD_ONLY"
    if download_enabled:
        return "DOWNLOAD_ONLY"
    return "NO_FILE"


class FileTransferService:
    """Durable transfer state machine used by the API and extension bridge."""

    def __init__(
        self,
        session: Session,
        *,
        transfer_root: Path | str | None,
        volume_usage_ratio: float | None = None,
        host_free_bytes: int | None = None,
        disk_usage: Callable[[Path], Any] | None = None,
        volume_limit_ratio: float = MAX_VOLUME_USAGE_RATIO,
        host_min_free_bytes: int = MIN_HOST_FREE_BYTES,
    ) -> None:
        self.session = session
        self.transfer_root = Path(transfer_root).resolve(strict=False) if transfer_root else None
        self._configured_volume_ratio = volume_usage_ratio
        self._configured_host_free_bytes = host_free_bytes
        self._disk_usage = disk_usage or shutil.disk_usage
        if not 0 < volume_limit_ratio <= MAX_VOLUME_USAGE_RATIO:
            raise ValueError("TRANSFER_VOLUME_LIMIT_INVALID")
        if host_min_free_bytes < MIN_HOST_FREE_BYTES:
            raise ValueError("TRANSFER_HOST_LIMIT_INVALID")
        self._volume_limit_ratio = volume_limit_ratio
        self._host_min_free_bytes = host_min_free_bytes

    @staticmethod
    def policy_for_lease(lease: WorkspaceLease) -> dict[str, object]:
        upload = bool(lease.file_upload_enabled)
        download = bool(lease.file_download_enabled)
        directory_name = lease.transfer_directory_name
        if (upload or download) and not directory_name:
            raise ValueError("TRANSFER_DIRECTORY_UNAVAILABLE")
        return {
            "upload_enabled": upload,
            "download_enabled": download,
            "label": derive_policy_label(upload, download),
            "drive_name": DRIVE_NAME,
            "drive_path": f"{TRANSFER_ROOT_NAME}/{directory_name}" if directory_name else None,
            "create_drive_path": True,
        }

    def _setting(self) -> FileTransferSetting:
        setting = self.session.get(FileTransferSetting, GLOBAL_SETTING_ID)
        if setting is None:
            # Missing persisted state is intentionally not treated as the
            # historical safe default: a production extension must fail closed.
            raise ValueError("GLOBAL_TRANSFER_STATE_UNAVAILABLE")
        return setting

    def _locked_setting(self) -> FileTransferSetting:
        """Lock and validate the sole global setting row for one transaction.

        File-transfer admission and the administrator kill switch must use
        the same database lock order.  Keeping this helper explicit prevents a
        later caller from accidentally checking an unlocked snapshot before
        it locks transfer records.
        """

        setting = self.session.scalar(
            select(FileTransferSetting)
            .where(FileTransferSetting.id == GLOBAL_SETTING_ID)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if setting is None:
            raise ValueError("GLOBAL_TRANSFER_STATE_UNAVAILABLE")
        try:
            state_version = int(setting.state_version)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("GLOBAL_TRANSFER_STATE_UNAVAILABLE") from exc
        if state_version < 0 or state_version >= MAX_TRANSFER_STATE_VERSION:
            raise ValueError("GLOBAL_TRANSFER_STATE_UNAVAILABLE")
        return setting

    def _lock_active_transfer_resources(self) -> None:
        """Lock every active transfer lease before taking the global setting.

        A global cancellation must share START's lease→instance→setting
        prefix.  Lease ids are sorted before locking so two global
        cancellations cannot wait on the same set of leases in opposite
        orders.  The active rows are re-read by ``cancel_active`` after the
        setting fence is held; a START that races this initial read cannot
        commit a new row while waiting on that fence.
        """

        lease_ids = self.session.scalars(
            select(FileTransferRecord.lease_id)
            .where(FileTransferRecord.status == TransferStatus.STARTED)
            .order_by(FileTransferRecord.lease_id)
        ).all()
        for lease_id in sorted(set(lease_ids), key=lambda value: value.bytes):
            lock_transfer_start_resources(self.session, lease_id)

    def _lock_terminal_record(self, transfer_id: UUID) -> FileTransferRecord:
        """Lock terminal facts in the lease→instance→setting→transfer order.

        InnoDB checks the ``file_transfer_records.lease_id`` foreign key while
        a terminal row is updated.  Discovering the parent lease first and
        taking the same lease/instance/setting fence as START prevents a
        terminal transaction from holding the child transfer row while START
        holds the parent lease row.
        """

        lease_id = self.session.scalar(
            select(FileTransferRecord.lease_id).where(FileTransferRecord.id == transfer_id)
        )
        if lease_id is None:
            raise ValueError("TRANSFER_NOT_FOUND")
        lock_transfer_start_resources(self.session, lease_id)
        self._locked_setting()
        record = self.session.scalar(
            select(FileTransferRecord)
            .where(FileTransferRecord.id == transfer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if record is None:
            raise ValueError("TRANSFER_NOT_FOUND")
        return record

    def kill_switch_enabled(self) -> bool:
        return bool(self._setting().kill_switch_enabled)

    def set_kill_switch(
        self,
        *,
        enabled: bool,
        actor_user_id: UUID | None = None,
        source_ip: str | None = None,
    ) -> int:
        # Global cancellation follows the same lease→instance→setting
        # prefix as START.  Pre-locking every currently active lease before
        # the global row prevents setting→lease waits while preserving the
        # committed setting fence for a racing START.
        if enabled:
            self._lock_active_transfer_resources()
        setting = self._locked_setting()
        current_version = int(setting.state_version)
        setting.kill_switch_enabled = bool(enabled)
        setting.state_version = current_version + 1
        setting.updated_by = actor_user_id
        # Flush before cancelling so the same transaction has an unambiguous
        # fence for new protocol events.
        self.session.flush()
        cancelled = self.cancel_active(reason_code="GLOBAL_TRANSFER_DISABLED") if enabled else 0
        self.session.add(
            AuditLog(
                actor_user_id=actor_user_id,
                action="FILE_TRANSFER_KILL_SWITCH_UPDATED",
                object_type="FILE_TRANSFER_SETTING",
                object_id=None,
                result="SUCCESS",
                source_ip=source_ip,
                change_summary={
                    "kill_switch_enabled": bool(enabled),
                    "cancelled_count": cancelled,
                },
            )
        )
        return cancelled

    def active_count(self, lease_id: UUID | None = None) -> int:
        query = select(func.count(FileTransferRecord.id)).where(
            FileTransferRecord.status == TransferStatus.STARTED
        )
        if lease_id is not None:
            query = query.where(FileTransferRecord.lease_id == lease_id)
        return int(self.session.scalar(query) or 0)

    def capacity_protection_reason(self) -> str | None:
        """Report the existing disk admission guard without mutating transfer state."""
        try:
            self._check_disk()
        except (OSError, ValueError) as exc:
            reason = str(exc)
            if reason in {"TRANSFER_VOLUME_THRESHOLD", "HOST_DISK_THRESHOLD"}:
                return reason
            return "TRANSFER_DISK_STATE_UNAVAILABLE"
        return None

    def _check_disk(self) -> None:
        if self.transfer_root is None or not self.transfer_root.exists():
            raise ValueError("TRANSFER_DISK_STATE_UNAVAILABLE")
        try:
            usage = self._disk_usage(self.transfer_root)
            if usage.total <= 0:
                raise ValueError("TRANSFER_DISK_STATE_UNAVAILABLE")
            ratio = (
                self._configured_volume_ratio
                if self._configured_volume_ratio is not None
                else usage.used / usage.total
            )
            free = (
                self._configured_host_free_bytes
                if self._configured_host_free_bytes is not None
                else usage.free
            )
        except ValueError:
            raise
        except (OSError, AttributeError, TypeError, ZeroDivisionError) as exc:
            raise ValueError("TRANSFER_DISK_STATE_UNAVAILABLE") from exc
        if not 0 <= ratio < 1:
            raise ValueError("TRANSFER_DISK_STATE_UNAVAILABLE")
        if ratio >= self._volume_limit_ratio:
            raise ValueError("TRANSFER_VOLUME_THRESHOLD")
        if not isinstance(free, int) or free < 0:
            raise ValueError("TRANSFER_DISK_STATE_UNAVAILABLE")
        if free < self._host_min_free_bytes:
            raise ValueError("HOST_DISK_THRESHOLD")

    def _validate_start_inputs(
        self,
        *,
        lease: WorkspaceLease,
        direction: TransferDirection,
        transfer_id: str,
        extension: str,
        file_name: str | None,
        file_name_digest: str | None,
    ) -> str:
        try:
            direction = TransferDirection(direction)
        except (TypeError, ValueError) as exc:
            raise ValueError("TRANSFER_DIRECTION_INVALID") from exc
        del direction
        if not isinstance(transfer_id, str) or not TRANSFER_ID_PATTERN.fullmatch(transfer_id):
            raise ValueError("TRANSFER_ID_INVALID")
        if not isinstance(extension, str) or not EXTENSION_PATTERN.fullmatch(extension):
            raise ValueError("TRANSFER_EXTENSION_INVALID")
        if not lease.transfer_directory_name:
            raise ValueError("TRANSFER_DIRECTORY_UNAVAILABLE")
        if self.transfer_root is None:
            raise ValueError("TRANSFER_DIRECTORY_UNAVAILABLE")
        root = lease_directory_path(self.transfer_root, lease.transfer_directory_name)
        if file_name_digest is not None:
            if (
                file_name is not None
                or not isinstance(file_name_digest, str)
                or not FILE_NAME_DIGEST_PATTERN.fullmatch(file_name_digest)
            ):
                raise ValueError("TRANSFER_FILENAME_DIGEST_INVALID")
            return file_name_digest
        if file_name is None:
            raise ValueError("TRANSFER_FILENAME_DIGEST_INVALID")
        validate_transfer_path(file_name, root)
        _reject_text(file_name, "file name")
        return opaque_file_name_digest(file_name)

    def _assert_direction_enabled(
        self,
        lease: WorkspaceLease,
        direction: TransferDirection,
        *,
        setting: FileTransferSetting | None = None,
    ) -> None:
        if bool((setting or self._setting()).kill_switch_enabled):
            raise ValueError("GLOBAL_TRANSFER_DISABLED")
        enabled = (
            bool(lease.file_upload_enabled)
            if direction == TransferDirection.UPLOAD
            else bool(lease.file_download_enabled)
        )
        if not enabled:
            raise ValueError(
                "UPLOAD_DISABLED" if direction == TransferDirection.UPLOAD else "DOWNLOAD_DISABLED"
            )

    def start(
        self,
        *,
        lease: WorkspaceLease,
        operator_id: UUID,
        transfer_id: str,
        direction: TransferDirection,
        extension: str,
        file_name: str | None = None,
        file_name_digest: str | None = None,
    ) -> FileTransferRecord:
        """Persist START before the caller forwards any file bytes."""

        # A protocol START is serialized with lease release, disconnect, and
        # instance lifecycle writers before any admission predicate is read.
        # The API performs the same fence after its initial launch lookup;
        # keeping it here protects direct service callers as well.
        lease, _instance = lock_transfer_start_resources(self.session, lease.id)
        # Hold the global row lock for the whole admission transaction after
        # the lease→instance fence.  The administrator kill switch takes the
        # same global→transfer suffix, so no START can escape after a
        # committed global disable.
        setting = self._locked_setting()
        try:
            direction = TransferDirection(direction)
        except (TypeError, ValueError) as exc:
            raise ValueError("TRANSFER_DIRECTION_INVALID") from exc
        if lease.status not in {
            # A disconnected lease is intentionally reconnectable and retains
            # the same directory. RELEASING and terminal leases are fenced.
            WorkspaceLeaseStatus.LEASED,
            WorkspaceLeaseStatus.IN_USE,
            WorkspaceLeaseStatus.DISCONNECTED,
        }:
            raise ValueError("LEASE_TRANSFER_NOT_ACTIVE")
        if lease.expected_end_at <= _utcnow_naive():
            raise ValueError("LEASE_TRANSFER_NOT_ACTIVE")
        file_name_digest = self._validate_start_inputs(
            lease=lease,
            direction=direction,
            transfer_id=transfer_id,
            extension=extension,
            file_name=file_name,
            file_name_digest=file_name_digest,
        )
        self._assert_direction_enabled(lease, direction, setting=setting)
        self._check_disk()
        existing = self.session.scalar(
            select(FileTransferRecord)
            .where(FileTransferRecord.transfer_id == transfer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if existing is not None:
            if (
                existing.lease_id == lease.id
                and existing.operator_id == operator_id
                and existing.direction == direction
                and existing.status == TransferStatus.STARTED
            ):
                # A business transfer ID is an exact-replay key, not a
                # substitute for payload identity.  A retry may replay the
                # same authenticated transfer, while a reused ID with a
                # different extension or filename digest is a conflict and
                # must remain fail-closed.
                if (
                    existing.extension == extension.lower()
                    and existing.file_name_digest == file_name_digest
                ):
                    return existing
                raise ValueError("TRANSFER_ID_REUSED")
            raise ValueError("TRANSFER_ID_REUSED")
        active = self.session.scalar(
            select(FileTransferRecord.id)
            .where(
                FileTransferRecord.lease_id == lease.id,
                FileTransferRecord.direction == direction,
                FileTransferRecord.status == TransferStatus.STARTED,
            )
            .with_for_update()
        )
        if active is not None:
            raise ValueError("DIRECTION_CONCURRENCY_LIMIT")
        record = FileTransferRecord(
            id=uuid4(),
            transfer_id=transfer_id,
            lease_id=lease.id,
            operator_id=operator_id,
            direction=direction,
            status=TransferStatus.STARTED,
            extension=extension.lower(),
            file_name_digest=file_name_digest,
            byte_count=0,
            reason_code="TRANSFER_STARTED",
        )
        self.session.add(record)
        self.session.flush()
        self._append_event(record, "START", "TRANSFER_STARTED")
        return record

    def terminal(
        self,
        *,
        transfer_id: UUID,
        status: TransferStatus,
        byte_count: int,
        reason_code: str,
    ) -> FileTransferRecord:
        """Apply one terminal event; late/duplicate protocol frames are no-op."""

        if status not in {
            TransferStatus.COMPLETED,
            TransferStatus.FAILED,
            TransferStatus.CANCELLED,
        }:
            raise ValueError("TRANSFER_TERMINAL_STATUS_INVALID")
        if byte_count < 0 or len(reason_code) > 64 or not reason_code:
            raise ValueError("TRANSFER_TERMINAL_INPUT_INVALID")
        record = self._lock_terminal_record(transfer_id)
        if record.status != TransferStatus.STARTED:
            return record
        record.status = status
        record.byte_count = byte_count
        record.reason_code = reason_code
        # Importing utcnow avoids using DB server time in SQLite test runs.
        from app.db.models import utcnow

        record.finished_at = utcnow()
        self.session.flush()
        self._append_event(record, status.value, reason_code)
        return record

    def terminal_by_transfer_id(
        self,
        *,
        transfer_id: str,
        status: TransferStatus,
        byte_count: int,
        reason_code: str,
    ) -> FileTransferRecord:
        record_id = self.session.scalar(
            select(FileTransferRecord.id).where(FileTransferRecord.transfer_id == transfer_id)
        )
        if record_id is None:
            raise ValueError("TRANSFER_NOT_FOUND")
        return self.terminal(
            transfer_id=record_id,
            status=status,
            byte_count=byte_count,
            reason_code=reason_code,
        )

    def _cancel_already_locked(self, records: list[FileTransferRecord]) -> int:
        """Controller-only mutation of its fully validated L/I/S/T locked set.

        No SELECT, lock acquisition, flush or transaction ownership here.
        The controller validates the entire set before invoking this method.
        """
        for record in records:
            record.status = TransferStatus.CANCELLED
            record.reason_code = "GLOBAL_TRANSFER_DISABLED"
            record.finished_at = _utcnow_naive()
            self._append_event(record, "CANCELLED", "GLOBAL_TRANSFER_DISABLED")
        return len(records)

    def cancel_active(self, *, reason_code: str = "TRANSFER_CANCELLED") -> int:
        records = list(
            self.session.scalars(
                select(FileTransferRecord)
                .where(FileTransferRecord.status == TransferStatus.STARTED)
                .order_by(FileTransferRecord.id)
            ).all()
        )
        for record in records:
            self.terminal(
                transfer_id=record.id,
                status=TransferStatus.CANCELLED,
                byte_count=record.byte_count,
                reason_code=reason_code,
            )
        return len(records)

    def cancel_lease_active(
        self, lease_id: UUID, *, reason_code: str = "TRANSFER_CANCELLED"
    ) -> int:
        records = list(
            self.session.scalars(
                select(FileTransferRecord)
                .where(
                    FileTransferRecord.lease_id == lease_id,
                    FileTransferRecord.status == TransferStatus.STARTED,
                )
                .order_by(FileTransferRecord.id)
            ).all()
        )
        for record in records:
            self.terminal(
                transfer_id=record.id,
                status=TransferStatus.CANCELLED,
                byte_count=record.byte_count,
                reason_code=reason_code,
            )
        return len(records)

    def _append_event(self, record: FileTransferRecord, event_kind: str, reason_code: str) -> None:
        payload: dict[str, object] = {
            "transfer_id": record.transfer_id,
            "lease_id": str(record.lease_id),
            "operator_id": str(record.operator_id),
            "direction": record.direction.value,
            "status": record.status.value,
            "event_kind": event_kind,
            "byte_count": int(record.byte_count),
            "extension": record.extension,
            "reason_code": reason_code,
            "file_name_digest": record.file_name_digest,
        }
        self.session.add(
            FileTransferOutbox(
                id=uuid4(),
                transfer_id=record.id,
                event_kind=event_kind,
                status="READY",
                payload=payload,
            )
        )
        self.session.add(
            AuditLog(
                actor_user_id=record.operator_id,
                action=f"FILE_TRANSFER_{event_kind}",
                object_type="FILE_TRANSFER",
                object_id=record.id,
                result="SUCCESS" if event_kind in {"START", "COMPLETED"} else event_kind,
                change_summary=payload,
            )
        )


class LeaseTransferDirectoryCleaner:
    """Safe cleaner adapter for the existing workspace reuse gate."""

    def __init__(
        self,
        transfer_root: Path | str | None,
        directory_name_for_lease: Callable[[UUID], str | None],
    ):
        # Keep the configured path lexical until cleanup can prove that the
        # mounted root itself is a real, non-symlink directory.  Resolving in
        # the constructor would erase that evidence and could turn a host
        # symlink into an apparently trusted cleanup root.
        self.transfer_root = Path(transfer_root) if transfer_root else None
        self.directory_name_for_lease = directory_name_for_lease

    def cleanup(self, lease_id: UUID) -> LeaseDirectoryCleanupResult:
        if self.transfer_root is None:
            return LeaseDirectoryCleanupResult(False, "DIRECTORY_CLEANUP_FAILED")
        if (
            not self.transfer_root.is_absolute()
            or self.transfer_root.is_symlink()
            or not self.transfer_root.exists()
            or not self.transfer_root.is_dir()
        ):
            return LeaseDirectoryCleanupResult(False, "DIRECTORY_CLEANUP_FAILED")
        name = self.directory_name_for_lease(lease_id)
        if not name:
            return LeaseDirectoryCleanupResult(False, "DIRECTORY_CLEANUP_FAILED")
        try:
            real_root = self.transfer_root.resolve(strict=True)
            directory = lease_directory_path(real_root, name)
        except (OSError, ValueError):
            return LeaseDirectoryCleanupResult(False, "DIRECTORY_CLEANUP_FAILED")
        if not directory.exists() and not directory.is_symlink():
            return LeaseDirectoryCleanupResult(True, "DIRECTORY_ALREADY_ABSENT")
        if directory.is_symlink() or not directory.is_dir():
            return LeaseDirectoryCleanupResult(False, "DIRECTORY_CLEANUP_FAILED")
        # Re-check the real path immediately before removal.  A replaced
        # symlink must never turn a cleanup request into an outside delete.
        if directory.resolve(strict=False).parent != real_root:
            return LeaseDirectoryCleanupResult(False, "DIRECTORY_CLEANUP_FAILED")
        try:
            shutil.rmtree(directory)
        except OSError:
            return LeaseDirectoryCleanupResult(False, "DIRECTORY_CLEANUP_FAILED")
        if directory.exists() or directory.is_symlink():
            return LeaseDirectoryCleanupResult(False, "DIRECTORY_CLEANUP_FAILED")
        return LeaseDirectoryCleanupResult(True, "DIRECTORY_CLEANED", performed=True)


def policy_path_for_lease(lease: WorkspaceLease) -> PurePosixPath | None:
    if not lease.transfer_directory_name:
        return None
    _required_directory_name(lease.transfer_directory_name)
    return PurePosixPath(TRANSFER_ROOT_NAME) / lease.transfer_directory_name


def cancel_lease_transfers(
    session: Session, lease_id: UUID, *, reason_code: str = "TRANSFER_CANCELLED"
) -> int:
    """Cancel active streams as part of force/expiry/release fencing.

    Cancellation is deliberately independent of the configured transfer root:
    release must still close durable transfer state when the disk is already
    unavailable.  No RDP/session row is touched here.
    """

    return FileTransferService(
        session, transfer_root=Path("."), host_free_bytes=MIN_HOST_FREE_BYTES
    ).cancel_lease_active(lease_id, reason_code=reason_code)


def is_mysql_deadlock(error: BaseException) -> bool:
    """Return true only for MySQL's deadlock victim error (1213)."""

    original = getattr(error, "orig", None)
    args = getattr(original, "args", None)
    if not args:
        return False
    return str(args[0]) == "1213"


__all__ = [
    "DRIVE_NAME",
    "GLOBAL_SETTING_ID",
    "LeaseTransferDirectoryCleaner",
    "MAX_TRANSFER_STATE_VERSION",
    "MAX_VOLUME_USAGE_RATIO",
    "MIN_HOST_FREE_BYTES",
    "FILE_NAME_DIGEST_PATTERN",
    "TRANSFER_ROOT_NAME",
    "FileTransferService",
    "cancel_lease_transfers",
    "derive_policy_label",
    "lease_directory_path",
    "lock_transfer_start_resources",
    "new_lease_directory_name",
    "opaque_file_name_digest",
    "prepare_lease_directory",
    "policy_path_for_lease",
    "validate_transfer_path",
    "is_mysql_deadlock",
]
