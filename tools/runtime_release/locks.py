"""Trusted lock primitives for the V2 runtime operations.

The high level mutex and the legacy control lock are deliberately separate
seams.  A V2 caller acquires them in that order.  A root action may join an
existing high level operation only after checking the actual inherited file
descriptor and the operation journal; an environment variable is never used
as a lock proof.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core import ReleaseError


DEFAULT_HIGH_LOCK_PATH = Path("/run/lock/remote-ops-v2-operations.lock")
DEFAULT_CONTROL_LOCK_PATH = Path(
    "/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock"
)


class LockError(ReleaseError):
    """Base error for lock and trusted-join failures."""


class LockBusyError(LockError):
    def __init__(self, message: str = "operation lock is busy"):
        del message
        super().__init__("OPERATION_LOCK_BUSY")


class LockOrderError(LockError):
    def __init__(self, message: str = "locks must be acquired high-level then control"):
        del message
        super().__init__("LOCK_ORDER_INVALID")


class ParentJoinError(LockError):
    def __init__(self, message: str = "trusted parent operation join failed"):
        del message
        super().__init__("PARENT_JOIN_UNTRUSTED")


def _same_file(left: Path, right: Path) -> bool:
    try:
        # /proc/<pid>/fd/<n> is itself a symlink to the open file.  Follow
        # that kernel link for identity while the lock path is separately
        # rejected as a symlink by _file_identity.
        return os.path.samestat(os.stat(left), os.stat(right))
    except (FileNotFoundError, OSError):
        return False


def _file_identity(path: Path) -> tuple[int, int, int, int, int, int]:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ParentJoinError("lock path is unavailable") from exc
    mode = stat.S_IMODE(info.st_mode)
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise ParentJoinError("lock path is not a regular file")
    if os.name == "posix" and (mode & 0o077 or info.st_nlink != 1):
        raise ParentJoinError("lock path permissions are unsafe")
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, mode, info.st_nlink)


def _open_lock(path: Path) -> int:
    if not path.is_absolute():
        raise LockError("LOCK_PATH_INVALID")
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise LockError("LOCK_OPEN_FAILED") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise LockError("LOCK_PATH_INVALID")
        if os.name == "posix" and (
            stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1
        ):
            raise LockError("LOCK_PATH_UNSAFE")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _try_lock(fd: int) -> None:
    if os.name == "posix":
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN}:
                raise LockBusyError() from None
            raise LockError("LOCK_ACQUIRE_FAILED") from exc
        return

    try:  # pragma: no cover - Windows is exercised by the parent gate when available
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        raise LockBusyError() from exc


def _unlock(fd: int) -> None:
    if os.name == "posix":
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)
    else:  # pragma: no cover - Windows is exercised by the parent gate when available
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


@dataclass
class HeldLock:
    """An acquired lock with an explicit place in the lock order."""

    path: Path
    fd: int
    kind: str
    order: int
    _released: bool = False

    def __enter__(self) -> "HeldLock":
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.release()

    @property
    def active(self) -> bool:
        return not self._released

    def release(self) -> None:
        if self._released:
            return
        try:
            _unlock(self.fd)
        finally:
            os.close(self.fd)
            self._released = True

    def control(self, path: str | os.PathLike[str]) -> "HeldLock":
        if self._released or self.kind != "high" or self.order != 1:
            raise LockOrderError()
        return _acquire(Path(path), "control", 2)


def _acquire(path: Path, kind: str, order: int) -> HeldLock:
    fd = _open_lock(path)
    try:
        _try_lock(fd)
    except BaseException:
        os.close(fd)
        raise
    return HeldLock(path=path, fd=fd, kind=kind, order=order)


class HighMutex:
    """The V2 high-level operations mutex."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self._held: HeldLock | None = None

    def acquire(self) -> HeldLock:
        if self._held is not None and self._held.active:
            raise LockOrderError("high-level mutex is already acquired")
        self._held = _acquire(self.path, "high", 1)
        return self._held

    def release(self) -> None:
        if self._held is not None:
            self._held.release()
            self._held = None

    def __enter__(self) -> HeldLock:
        return self.acquire()

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.release()


class ControlMutex:
    """The legacy PVE control lock for direct callers that already hold high."""

    def __init__(self, path: str | os.PathLike[str], parent: HeldLock | None = None):
        self.path = Path(path)
        self.parent = parent
        self._held: HeldLock | None = None

    def acquire(self) -> HeldLock:
        if self.parent is None or not self.parent.active or self.parent.kind != "high":
            raise LockOrderError()
        self._held = self.parent.control(self.path)
        return self._held

    def release(self) -> None:
        if self._held is not None:
            self._held.release()
            self._held = None

    def __enter__(self) -> HeldLock:
        return self.acquire()

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.release()


def _trusted_journal(path: Path, operation_id: str) -> dict[str, Any]:
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise ParentJoinError("operation journal is not a regular file")
        if stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1:
            raise ParentJoinError("operation journal permissions are unsafe")
        raw = path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except ParentJoinError:
        raise
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        raise ParentJoinError("operation journal is unreadable") from exc
    if not isinstance(payload, dict):
        raise ParentJoinError("operation journal is not an object")
    if payload.get("operation_id") != operation_id:
        raise ParentJoinError("operation journal identity mismatch")
    if payload.get("phase") in {"COMPLETE", "COMMITTED"}:
        raise ParentJoinError("operation is already complete")
    if payload.get("status") not in {"IN_PROGRESS", "UNKNOWN", "FINALIZATION_PENDING"}:
        raise ParentJoinError("operation journal status is not joinable")
    return payload


def _proc_fd(pid: int, fd: int) -> Path:
    if os.name != "posix" or pid <= 0:
        raise ParentJoinError("inherited file descriptors require POSIX")
    proc = Path(f"/proc/{pid}/fd/{fd}")
    try:
        proc.stat()
    except OSError as exc:
        raise ParentJoinError("parent process does not expose the lock fd") from exc
    return proc


def verify_parent_join(
    fd: int,
    *,
    lock_path: str | os.PathLike[str],
    journal_path: str | os.PathLike[str],
    operation_id: str,
    parent_pid: int | None = None,
) -> bool:
    """Verify a child may join a live parent operation.

    This check is intentionally based on the kernel-visible inherited fd and a
    trusted journal.  The caller cannot substitute an environment flag or a
    caller-selected boolean for either proof.
    """

    if type(fd) is not int or fd < 0:
        raise ParentJoinError("invalid inherited lock fd")
    try:
        os.fstat(fd)
    except OSError as exc:
        raise ParentJoinError("inherited lock fd is unavailable") from exc
    lock = Path(lock_path)
    _file_identity(lock)
    if os.name == "posix":
        pid = os.getpid() if parent_pid is None else parent_pid
        if pid not in {os.getpid(), os.getppid()}:
            raise ParentJoinError("specified pid is not this process or its parent")
        proc_fd = _proc_fd(pid, fd)
        if not _same_file(proc_fd, lock):
            raise ParentJoinError("inherited fd does not reference the expected lock")
        try:
            import re

            fdinfo = proc_fd.parent.parent / "fdinfo" / str(fd)
            text = fdinfo.read_text(encoding="ascii")
        except (OSError, UnicodeError) as exc:
            raise ParentJoinError("parent lock fd metadata is unavailable") from exc
        if not re.search(
            r"^lock:\s+[0-9]+:\s+FLOCK\s+ADVISORY\s+WRITE(?:\s|$)",
            text,
            re.MULTILINE,
        ):
            raise ParentJoinError("parent lock fd is not held exclusively")
    elif parent_pid not in {None, os.getpid()}:  # pragma: no cover
        raise ParentJoinError("parent process identity is unavailable on Windows")
    payload = _trusted_journal(Path(journal_path), operation_id)
    bound = payload.get("high_lock_path")
    if bound is not None and Path(str(bound)) != lock:
        raise ParentJoinError("journal lock path mismatch")
    return True


def join_parent_operation(
    fd: int,
    *,
    lock_path: str | os.PathLike[str],
    journal_path: str | os.PathLike[str],
    operation_id: str,
    parent_pid: int | None = None,
) -> HeldLock:
    """Return a duplicate fd for a verified parent join.

    The duplicate is released independently by the child and does not close the
    parent's descriptor.
    """

    verify_parent_join(
        fd,
        lock_path=lock_path,
        journal_path=journal_path,
        operation_id=operation_id,
        parent_pid=parent_pid,
    )
    duplicate = os.dup(fd)
    return HeldLock(Path(lock_path), duplicate, "joined-high", 1)


__all__ = [
    "ControlLock",
    "ControlMutex",
    "DEFAULT_CONTROL_LOCK_PATH",
    "DEFAULT_HIGH_LOCK_PATH",
    "HeldLock",
    "HighLevelMutex",
    "HighMutex",
    "LockBusyError",
    "LockError",
    "LockOrderError",
    "ParentJoinError",
    "join_parent_operation",
    "verify_parent_join",
]


HighLevelMutex = HighMutex
ControlLock = ControlMutex
