from __future__ import annotations

import ctypes
import errno
try:
    import fcntl
except ImportError:  # pragma: no cover - imported for Windows pure-logic tests
    fcntl = None  # type: ignore[assignment]
import os
import stat
import sys
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Iterable, Mapping

from .contracts import NativeBuildError, canonical_json


RENAME_NOREPLACE = 1


def _normalized(path: Path) -> Path:
    if not path.is_absolute():
        raise NativeBuildError("PATH_MUST_BE_ABSOLUTE", "transaction path must be absolute")
    return Path(os.path.normpath(path))


def ensure_no_symlink_path(path: Path, *, allow_missing_leaf: bool = True) -> None:
    """Reject symlinks in every existing component of a transaction path."""

    current = _normalized(path)
    missing_leaf = allow_missing_leaf
    parts = current.parts
    probe = Path(parts[0])
    for component in parts[1:]:
        probe = probe / component
        try:
            info = os.lstat(probe)
        except FileNotFoundError:
            if missing_leaf:
                # A missing suffix is safe only until an existing component is
                # reached again; no path can reintroduce a symlink later.
                missing_leaf = False
                continue
            continue
        except OSError as exc:
            raise NativeBuildError("PATH_INSPECT_FAILED", f"unable to inspect transaction path {probe}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise NativeBuildError("PATH_SYMLINK_UNSAFE", f"transaction path contains a symlink: {probe}")


def _assert_directory(path: Path, *, code: str) -> os.stat_result:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise NativeBuildError(code, f"transaction directory is unavailable: {path}") from exc
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise NativeBuildError(code, f"transaction path is not a real directory: {path}")
    return info


def _libc_renameat2():
    if not sys.platform.startswith("linux"):
        raise NativeBuildError(
            "OUTPUT_ATOMIC_NOREPLACE_UNAVAILABLE",
            "renameat2 no-replace publication requires Linux",
        )
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        function = libc.renameat2
        function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        function.restype = ctypes.c_int
    except (AttributeError, OSError) as exc:
        raise NativeBuildError(
            "OUTPUT_ATOMIC_NOREPLACE_UNAVAILABLE",
            "libc does not expose renameat2",
        ) from exc
    return function


def rename_noreplace(source: Path, target: Path, *, owner_run_id: str | None = None) -> None:
    """Atomically rename a run-owned directory without replacing target."""

    source = _normalized(source)
    target = _normalized(target)
    if source.parent != target.parent:
        raise NativeBuildError(
            "OUTPUT_SAME_PARENT_REQUIRED",
            "staging and final output must share one parent directory",
        )
    ensure_no_symlink_path(source.parent, allow_missing_leaf=False)
    ensure_no_symlink_path(source, allow_missing_leaf=False)
    if source.is_symlink() or not source.is_dir():
        raise NativeBuildError("OUTPUT_STAGE_UNSAFE", "staging output is not a real directory")
    if owner_run_id is not None:
        marker = source / ".native-build-owner"
        try:
            expected = canonical_json({"schema_version": 1, "run_id": owner_run_id, "directory": str(source)})
            if marker.is_symlink() or marker.read_bytes() != expected:
                raise NativeBuildError("OUTPUT_OWNER_MARKER_INVALID", "staging output owner marker does not match")
        except OSError as exc:
            raise NativeBuildError("OUTPUT_OWNER_MARKER_INVALID", "staging output owner marker is unavailable") from exc
    if target.exists() or target.is_symlink():
        raise NativeBuildError("OUTPUT_ALREADY_EXISTS", "final output path already exists")
    libc_renameat2 = _libc_renameat2()
    parent_fd: int | None = None
    try:
        flags = getattr(os, "O_RDONLY", 0) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            parent_fd = os.open(str(source.parent), flags)
        except OSError as exc:
            raise NativeBuildError("OUTPUT_PARENT_UNAVAILABLE", "unable to open output parent directory") from exc
        source_info = os.lstat(source)
        result = libc_renameat2(
            parent_fd,
            source.name.encode("utf-8"),
            parent_fd,
            target.name.encode("utf-8"),
            RENAME_NOREPLACE,
        )
        if result != 0:
            error_number = ctypes.get_errno()
            if error_number == errno.EEXIST:
                raise NativeBuildError("OUTPUT_ALREADY_EXISTS", "final output appeared before atomic publication")
            if error_number in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EXDEV):
                raise NativeBuildError(
                    "OUTPUT_ATOMIC_NOREPLACE_UNAVAILABLE",
                    "filesystem does not support renameat2 no-replace publication",
                )
            if error_number in (errno.ELOOP, errno.EPERM):
                raise NativeBuildError("OUTPUT_PATH_UNSAFE", "output path changed to an unsafe entry")
            raise NativeBuildError("OUTPUT_ATOMIC_RENAME_FAILED", "renameat2 no-replace publication failed")
        try:
            os.fsync(parent_fd)
        except OSError as exc:
            raise NativeBuildError("OUTPUT_PARENT_FSYNC_FAILED", "published output parent could not be fsynced") from exc
        try:
            target_info = os.lstat(target)
        except OSError as exc:
            raise NativeBuildError("OUTPUT_PUBLICATION_UNKNOWN", "published output could not be rechecked") from exc
        if (
            target_info.st_dev != source_info.st_dev
            or target_info.st_ino != source_info.st_ino
            or not stat.S_ISDIR(target_info.st_mode)
            or stat.S_ISLNK(target_info.st_mode)
        ):
            raise NativeBuildError("OUTPUT_PUBLICATION_UNKNOWN", "published output identity could not be confirmed")
    finally:
        if parent_fd is not None:
            os.close(parent_fd)


class NativeFileLock(AbstractContextManager["NativeFileLock"]):
    """The host lock shared by native and legacy controlled wrappers."""

    def __init__(self, path: Path | str, *, blocking: bool = False) -> None:
        self.path = Path(path)
        self.blocking = blocking
        self._stream: Any = None

    def __enter__(self) -> "NativeFileLock":
        if not sys.platform.startswith("linux") or fcntl is None:
            raise NativeBuildError("NATIVE_LINUX_REQUIRED", "flock requires Linux")
        if not self.path.is_absolute():
            raise NativeBuildError("LOCK_PATH_INVALID", "lock path must be absolute")
        ensure_no_symlink_path(self.path.parent, allow_missing_leaf=False)
        self.path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        try:
            if self.path.exists() or self.path.is_symlink():
                info = os.lstat(self.path)
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                    raise NativeBuildError("LOCK_PATH_UNSAFE", "lock path is not a regular file")
                if stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
                    raise NativeBuildError("LOCK_PATH_UNSAFE", "existing lock has incorrect owner or mode")
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.path, flags, 0o600)
            os.fchmod(fd, 0o600)
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                os.close(fd)
                raise NativeBuildError("LOCK_PATH_UNSAFE", "lock owner or mode is not exact")
            operation = fcntl.LOCK_EX
            if not self.blocking:
                operation |= fcntl.LOCK_NB
            try:
                fcntl.flock(fd, operation)
            except OSError as exc:
                os.close(fd)
                if exc.errno in (errno.EACCES, errno.EAGAIN):
                    raise NativeBuildError("NATIVE_BUILDER_LOCKED", "another controlled builder holds the lock") from exc
                raise NativeBuildError("NATIVE_LOCK_FAILED", "unable to acquire native builder lock") from exc
            self._stream = os.fdopen(fd, "r+b", closefd=True)
            return self
        except NativeBuildError:
            raise
        except OSError as exc:
            raise NativeBuildError("NATIVE_LOCK_FAILED", "unable to open native builder lock") from exc

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._stream is not None:
            try:
                fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
            finally:
                self._stream.close()
                self._stream = None


def write_owner_marker(directory: Path, run_id: str) -> Path:
    marker = directory / ".native-build-owner"
    payload = canonical_json({"schema_version": 1, "run_id": run_id, "directory": str(directory)})
    try:
        with marker.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise NativeBuildError("OUTPUT_OWNER_MARKER_COLLISION", "run owner marker already exists") from exc
    except OSError as exc:
        raise NativeBuildError("OUTPUT_OWNER_MARKER_FAILED", "unable to create run owner marker") from exc
    return marker


def verify_owner_marker(directory: Path, run_id: str) -> Path:
    marker = directory / ".native-build-owner"
    try:
        payload = marker.read_bytes()
    except OSError as exc:
        raise NativeBuildError("OUTPUT_OWNER_MARKER_INVALID", "run owner marker is unavailable") from exc
    expected = canonical_json({"schema_version": 1, "run_id": run_id, "directory": str(directory)})
    if payload != expected or marker.is_symlink():
        raise NativeBuildError("OUTPUT_OWNER_MARKER_INVALID", "run owner marker does not match this run")
    return marker


def validate_final_view(entries: Iterable[Mapping[str, Any]], expected: Mapping[str, tuple[str, int, int, int]]) -> None:
    """Validate one captured immutable-image metadata view.

    ``entries`` is deliberately a complete view captured by one container
    probe.  It is not inferred from Dockerfile commands or archive metadata.
    """

    actual: dict[str, tuple[str, int, int, int]] = {}
    for entry in entries:
        path = str(entry.get("path", ""))
        kind = str(entry.get("kind", ""))
        try:
            mode = int(entry["mode"])
            uid = int(entry["uid"])
            gid = int(entry["gid"])
        except (KeyError, TypeError, ValueError) as exc:
            raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "final image metadata view is malformed") from exc
        if path in actual:
            raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "final image metadata view contains duplicate paths")
        actual[path] = (kind, mode, uid, gid)
    if actual != dict(expected):
        raise NativeBuildError("FINAL_PERMISSION_MISMATCH", "final effective file view does not match the exact contract")
