"""FE012-04 file-transfer POC seams.

This module is deliberately not a production file-transfer implementation.
It gives the isolated POC a small, testable contract for the things that can
be proved without a real Windows RDP session: lease-scoped Guacamole drive
parameters, browser redaction, start-audit fail-closed behavior, direction
and concurrency gates, cancellation, and exact-event requirements.

The production Gateway does not import this module.  In particular, no
filesystem watcher is accepted as an upload/download event source.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Protocol

LEASE_DIRECTORY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
TRANSFER_ROOT = PurePosixPath("/transfer")
MIN_HOST_FREE_BYTES = 20 * 1024**3
MAX_VOLUME_USAGE_RATIO = 0.80

DRIVE_PARAMETER_NAMES = frozenset(
    {
        "enable-drive",
        "disable-upload",
        "disable-download",
        "drive-name",
        "drive-path",
        "create-drive-path",
    }
)

FORBIDDEN_BROWSER_KEYS = frozenset(
    {
        "catalog",
        "catalog_digest",
        "hostname",
        "password",
        "username",
        "drive-path",
        "target",
        "target_address",
    }
)


class TransferRejected(RuntimeError):
    """A POC transfer was refused without changing active transfer state."""

    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


class Direction(str, Enum):
    UPLOAD = "upload"
    DOWNLOAD = "download"


class EventKind(str, Enum):
    START = "start"
    COMPLETE = "complete"
    FAIL = "fail"
    CANCEL = "cancel"


@dataclass(frozen=True)
class LeaseDrivePolicy:
    """The six Guacamole drive parameters frozen for one lease."""

    upload_enabled: bool
    download_enabled: bool
    drive_name: str
    drive_path: str
    create_drive_path: bool = True

    def __post_init__(self) -> None:
        name = self.drive_name.strip()
        if not name or "\x00" in name or len(name) > 128:
            raise ValueError("drive name is invalid")
        object.__setattr__(self, "drive_name", name)
        if not _is_lease_drive_path(self.drive_path):
            raise ValueError("drive path must be an opaque /transfer lease path")

    @property
    def drive_enabled(self) -> bool:
        return self.upload_enabled or self.download_enabled

    def guacamole_parameters(self) -> dict[str, str]:
        """Return only server-side Guacamole parameters for this lease."""

        return {
            "enable-drive": _bool_text(self.drive_enabled),
            "disable-upload": _bool_text(not self.upload_enabled),
            "disable-download": _bool_text(not self.download_enabled),
            "drive-name": self.drive_name,
            "drive-path": self.drive_path,
            "create-drive-path": _bool_text(self.create_drive_path),
        }


@dataclass(frozen=True)
class LeaseRedeem:
    """Server-side result after a Gateway redeem and policy lookup."""

    connection_id: str
    lease_id: str
    launch_reference: str
    operation: str
    expires_at: str
    policy: LeaseDrivePolicy

    def extension_payload(self) -> dict[str, object]:
        """Payload consumed by the POC extension, never by the browser."""

        return {
            "connection_id": self.connection_id,
            "lease_id": self.lease_id,
            "launch_reference": self.launch_reference,
            "operation": self.operation,
            "expires_at": self.expires_at,
            "drive_policy": self.policy.guacamole_parameters(),
        }

    def browser_handoff_payload(self) -> dict[str, str]:
        """The only browser-facing value in this POC seam is a fixed path."""

        payload = {"location": "/v1/browser/handoff"}
        assert_browser_payload_safe(payload)
        return payload


def apply_lease_drive_policy(
    base_parameters: Mapping[str, str], policy: LeaseDrivePolicy
) -> dict[str, str]:
    """Apply lease parameters to a server-side catalog configuration.

    Target parameters remain server-side in the returned configuration.  The
    caller must use :func:`LeaseRedeem.browser_handoff_payload` for the
    browser response instead of serializing this mapping.
    """

    result = dict(base_parameters)
    result.update(policy.guacamole_parameters())
    return result


def assert_browser_payload_safe(payload: Mapping[str, object]) -> None:
    """Reject a browser payload that contains catalog, target, or drive data."""

    forbidden = FORBIDDEN_BROWSER_KEYS.intersection(payload)
    if forbidden:
        raise AssertionError(f"browser payload contains forbidden fields: {sorted(forbidden)}")


def opaque_file_name_digest(file_name: str) -> str:
    """Create the irreversible filename digest required by the audit seam."""

    if not file_name or "\x00" in file_name:
        raise ValueError("file name is invalid")
    return hashlib.sha256(file_name.encode("utf-8")).hexdigest()


class AuditSink(Protocol):
    def record(self, event: TransferEvent) -> bool: ...


class ExactEventSource(Protocol):
    """Only a Guacamole protocol/extension event source may implement this."""

    is_exact: bool

    def emit(self, event: TransferEvent) -> None: ...


@dataclass(frozen=True)
class TransferEvent:
    lease_id: str
    operator_id: str
    transfer_id: str
    direction: Direction
    kind: EventKind
    byte_count: int
    extension: str
    reason_code: str
    file_name_digest: str


@dataclass(frozen=True)
class TransferRecord:
    transfer_id: str
    direction: Direction


class TransferController:
    """Fail-closed transfer state machine for the isolated POC.

    It does not read or write transfer files and never closes an RDP tunnel.
    The exact event source is intentionally mandatory; a watcher-like object
    must advertise ``is_exact=True`` or every start is rejected.
    """

    def __init__(
        self,
        *,
        lease_id: str,
        operator_id: str,
        policy: LeaseDrivePolicy,
        audit: AuditSink,
        event_source: ExactEventSource | None,
        global_enabled: bool = True,
        volume_usage_ratio: float = 0.0,
        host_free_bytes: int = MIN_HOST_FREE_BYTES,
    ) -> None:
        self.lease_id = _required_text(lease_id, "lease id")
        self.operator_id = _required_text(operator_id, "operator id")
        self.policy = policy
        self.audit = audit
        self.event_source = event_source
        self.global_enabled = global_enabled
        self.volume_usage_ratio = volume_usage_ratio
        self.host_free_bytes = host_free_bytes
        self._active: dict[Direction, TransferRecord] = {}

    @property
    def active(self) -> Mapping[Direction, TransferRecord]:
        return dict(self._active)

    def start(
        self,
        *,
        transfer_id: str,
        direction: Direction,
        extension: str,
        file_name: str,
    ) -> TransferRecord:
        self._check_common(direction)
        transfer_id = _required_text(transfer_id, "transfer id")
        extension = _required_text(extension, "extension")
        event = self._event(
            transfer_id=transfer_id,
            direction=direction,
            kind=EventKind.START,
            byte_count=0,
            extension=extension,
            reason_code="TRANSFER_STARTED",
            file_name=file_name,
        )
        self._record_start_or_reject(event)
        record = TransferRecord(transfer_id=transfer_id, direction=direction)
        self._active[direction] = record
        return record

    def complete(
        self,
        *,
        direction: Direction,
        transfer_id: str,
        byte_count: int,
        extension: str,
        file_name: str,
    ) -> None:
        self._finish(
            direction=direction,
            transfer_id=transfer_id,
            kind=EventKind.COMPLETE,
            byte_count=byte_count,
            extension=extension,
            file_name=file_name,
            reason_code="TRANSFER_COMPLETED",
        )

    def fail(
        self,
        *,
        direction: Direction,
        transfer_id: str,
        extension: str,
        file_name: str,
        reason_code: str = "TRANSFER_FAILED",
    ) -> None:
        self._finish(
            direction=direction,
            transfer_id=transfer_id,
            kind=EventKind.FAIL,
            byte_count=0,
            extension=extension,
            file_name=file_name,
            reason_code=reason_code,
        )

    def cancel(
        self,
        *,
        direction: Direction,
        transfer_id: str,
        extension: str,
        file_name: str,
    ) -> None:
        self._finish(
            direction=direction,
            transfer_id=transfer_id,
            kind=EventKind.CANCEL,
            byte_count=0,
            extension=extension,
            file_name=file_name,
            reason_code="TRANSFER_CANCELLED",
        )

    def cancel_all(self, *, extension: str, file_name: str) -> int:
        """Cancel every active direction without touching the RDP tunnel."""

        cancelled = 0
        for direction, record in tuple(self._active.items()):
            self.cancel(
                direction=direction,
                transfer_id=record.transfer_id,
                extension=extension,
                file_name=file_name,
            )
            cancelled += 1
        return cancelled

    def _check_common(self, direction: Direction) -> None:
        if not self.global_enabled:
            raise TransferRejected("GLOBAL_TRANSFER_DISABLED")
        enabled = (
            self.policy.upload_enabled
            if direction == Direction.UPLOAD
            else self.policy.download_enabled
        )
        if not enabled:
            raise TransferRejected(
                "UPLOAD_DISABLED" if direction == Direction.UPLOAD else "DOWNLOAD_DISABLED"
            )
        if direction in self._active:
            raise TransferRejected("DIRECTION_CONCURRENCY_LIMIT")
        if self.volume_usage_ratio >= MAX_VOLUME_USAGE_RATIO:
            raise TransferRejected("TRANSFER_VOLUME_THRESHOLD")
        if self.host_free_bytes < MIN_HOST_FREE_BYTES:
            raise TransferRejected("HOST_DISK_THRESHOLD")
        self._require_exact_source()

    def _record_start_or_reject(self, event: TransferEvent) -> None:
        try:
            accepted = self.audit.record(event)
        except Exception as exc:  # pragma: no cover - covered by exception test
            raise TransferRejected("AUDIT_START_PERSISTENCE_FAILED") from exc
        if not accepted:
            raise TransferRejected("AUDIT_START_PERSISTENCE_FAILED")
        try:
            self.event_source.emit(event)  # type: ignore[union-attr]
        except Exception as exc:
            raise TransferRejected("EXACT_EVENT_EMIT_FAILED") from exc

    def _finish(
        self,
        *,
        direction: Direction,
        transfer_id: str,
        kind: EventKind,
        byte_count: int,
        extension: str,
        file_name: str,
        reason_code: str,
    ) -> None:
        record = self._active.get(direction)
        if record is None or record.transfer_id != transfer_id:
            raise TransferRejected("TRANSFER_NOT_ACTIVE")
        event = self._event(
            transfer_id=transfer_id,
            direction=direction,
            kind=kind,
            byte_count=byte_count,
            extension=extension,
            reason_code=reason_code,
            file_name=file_name,
        )
        self._require_exact_source()
        try:
            self.event_source.emit(event)  # type: ignore[union-attr]
            if not self.audit.record(event):
                raise TransferRejected("AUDIT_EVENT_PERSISTENCE_FAILED")
        except TransferRejected:
            raise
        except Exception as exc:
            raise TransferRejected("EXACT_EVENT_EMIT_FAILED") from exc
        del self._active[direction]

    def _event(
        self,
        *,
        transfer_id: str,
        direction: Direction,
        kind: EventKind,
        byte_count: int,
        extension: str,
        reason_code: str,
        file_name: str,
    ) -> TransferEvent:
        if byte_count < 0:
            raise ValueError("byte count cannot be negative")
        return TransferEvent(
            lease_id=self.lease_id,
            operator_id=self.operator_id,
            transfer_id=transfer_id,
            direction=direction,
            kind=kind,
            byte_count=byte_count,
            extension=extension,
            reason_code=reason_code,
            file_name_digest=opaque_file_name_digest(file_name),
        )

    def _require_exact_source(self) -> None:
        if self.event_source is None or not getattr(self.event_source, "is_exact", False):
            raise TransferRejected("EXACT_EVENT_SOURCE_UNAVAILABLE")


class LeaseDirectoryAllocator:
    """Allocate and clean only an exact, random lease directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise ValueError("lease directory root must be an existing absolute directory")
        self._root_real = root.resolve(strict=True)
        if self._root_real != root:
            raise ValueError("lease directory root must not contain symlinks")
        root_stat = root.stat()
        self._root_identity = (root_stat.st_dev, root_stat.st_ino)

    def _checked_root(self) -> Path:
        if self.root.is_symlink() or not self.root.is_dir():
            raise TransferRejected("LEASE_DIRECTORY_ROOT_INVALID")
        resolved = self.root.resolve(strict=True)
        if resolved != self._root_real:
            raise TransferRejected("LEASE_DIRECTORY_ROOT_REPLACED")
        current_stat = resolved.stat()
        if (current_stat.st_dev, current_stat.st_ino) != self._root_identity:
            raise TransferRejected("LEASE_DIRECTORY_ROOT_REPLACED")
        return resolved

    def allocate(self) -> Path:
        root = self._checked_root()
        for _ in range(8):
            name = secrets.token_urlsafe(24).replace("-", "_").replace("~", "_")
            if not LEASE_DIRECTORY_PATTERN.fullmatch(name):
                continue
            path = root / name
            try:
                path.mkdir(mode=0o750)
            except FileExistsError:
                continue
            return path
        raise RuntimeError("could not allocate an opaque lease directory")

    def cleanup(self, path: Path) -> None:
        resolved_root = self._checked_root()
        if path.is_symlink():
            raise TransferRejected("LEASE_DIRECTORY_SYMLINK")
        try:
            resolved_path = path.resolve(strict=True)
        except FileNotFoundError:
            return
        if resolved_path.parent != resolved_root:
            raise TransferRejected("LEASE_DIRECTORY_OUTSIDE_ROOT")
        if not LEASE_DIRECTORY_PATTERN.fullmatch(resolved_path.name):
            raise TransferRejected("LEASE_DIRECTORY_NAME_INVALID")
        shutil.rmtree(resolved_path)


def _is_lease_drive_path(value: str) -> bool:
    if "\x00" in value or ".." in value:
        return False
    path = PurePosixPath(value)
    return (
        path.is_absolute()
        and path.parent == TRANSFER_ROOT
        and LEASE_DIRECTORY_PATTERN.fullmatch(path.name) is not None
    )


def _bool_text(value: bool) -> str:
    return "true" if value else "false"


def _required_text(value: str, name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{name} is required")
    return normalized


__all__ = [
    "DRIVE_PARAMETER_NAMES",
    "FORBIDDEN_BROWSER_KEYS",
    "EventKind",
    "Direction",
    "ExactEventSource",
    "LeaseDirectoryAllocator",
    "LeaseDrivePolicy",
    "LeaseRedeem",
    "TransferController",
    "TransferEvent",
    "TransferRecord",
    "TransferRejected",
    "apply_lease_drive_policy",
    "assert_browser_payload_safe",
    "opaque_file_name_digest",
]
