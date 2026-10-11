"""Small shared file and error primitives; no runtime service actions."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any


class ReleaseError(RuntimeError):
    def __init__(self, code: str) -> None:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code):
            raise ValueError("fixed error code required")
        self.code = code
        super().__init__(code)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        + "\n"
    ).encode("utf-8")

FILE_IDENTITY_FIELDS = frozenset({
    'dev', 'ino', 'uid', 'gid', 'mode', 'nlink', 'mtime_ns', 'ctime_ns',
})


def file_identity(info: os.stat_result) -> dict[str, int]:
    """Stable entity metadata shared by path and the actual content FD."""
    timestamp = getattr(info, 'st_birthtime_ns', info.st_ctime_ns) if os.name == 'nt' else info.st_ctime_ns
    return {
        **{key: getattr(info, 'st_' + key) for key in FILE_IDENTITY_FIELDS - {'ctime_ns'}},
        'ctime_ns': timestamp,
    }


def validate_file_identity(value: Any) -> dict[str, int]:
    if (type(value) is not dict or set(value) != FILE_IDENTITY_FIELDS
            or any(type(item) is not int or item < 0 for item in value.values())):
        raise ReleaseError('EXPECTED_IDENTITY_INVALID')
    return dict(value)


def read_ordinary(
    path: Path, *, expected_uid: int | None = 0, private: bool = False,
    expected_identity: dict[str, int] | None = None
) -> bytes:
    expected_identity = validate_file_identity(expected_identity) if expected_identity is not None else None
    path = Path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ReleaseError("UNSAFE_FILE")
    if os.name == "posix":
        if expected_uid is not None and before.st_uid != expected_uid:
            raise ReleaseError("UNSAFE_FILE_OWNER")
        if private and stat.S_IMODE(before.st_mode) != 0o600:
            raise ReleaseError("UNSAFE_PRIVATE_MODE")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    if expected_identity is not None:
        try:
            if file_identity(os.fstat(fd)) != expected_identity:
                raise ReleaseError('INPUT_CHANGED')
        except BaseException:
            os.close(fd)
            raise
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ReleaseError("INPUT_CHANGED")
        data = stream.read()
        after = os.fstat(stream.fileno())
    current = path.lstat()

    def identity(s):
        # Windows path stat exposes creation time through st_ctime while
        # descriptor stat can expose change time. Birth time is consistent
        # across both APIs; descriptor change time is also checked below.
        timestamp = getattr(s, 'st_birthtime_ns', s.st_ctime_ns) if os.name == 'nt' else s.st_ctime_ns
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, timestamp,
                s.st_mode, s.st_uid, s.st_gid, s.st_nlink)

    if (identity(before) != identity(after) or identity(after) != identity(current)
            or opened.st_ctime_ns != after.st_ctime_ns):
        raise ReleaseError("INPUT_CHANGED")
    if expected_identity is not None and (
            file_identity(after) != expected_identity or file_identity(current) != expected_identity):
        raise ReleaseError('INPUT_CHANGED')
    return data


def read_private_json(path: Path, *, expected_uid: int | None = 0) -> Any:
    raw = read_ordinary(path, expected_uid=expected_uid, private=True)
    error = False
    try:
        result = json.loads(raw)
    except (UnicodeError, ValueError):
        error = True
    if error:
        raise ReleaseError("INVALID_PRIVATE_JSON")
    return result


def fsync_directory(path: Path) -> None:
    fd = os.open(
        path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(
    path: Path,
    data: bytes,
    *,
    mode: int = 0o600,
    expected: bytes | None = None,
    replace: bool = True,
) -> None:
    """Publish one ordinary file; an uncertain durability result retains its effect.

    Parent trust and operation locking belong to the caller. No-replace uses an
    exclusive link of this operation's new temporary file, never old material.
    Production durability requires POSIX directory fsync; Windows lacks that gate.
    """
    path = Path(path)
    if path.is_symlink():
        raise ReleaseError("UNSAFE_FILE")
    if path.exists() and not replace:
        raise ReleaseError("TARGET_EXISTS")
    if expected is not None and (not path.is_file() or path.read_bytes() != expected):
        raise ReleaseError("INPUT_CHANGED")
    temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".stage")
    published = False
    failure = None
    try:
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            mode,
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode) if hasattr(
                os, "fchmod"
            ) else temporary.chmod(mode)
            os.fsync(stream.fileno())
        if path.is_symlink():
            raise ReleaseError("UNSAFE_FILE")
        if expected is not None and (
            not path.is_file() or path.read_bytes() != expected
        ):
            raise ReleaseError("INPUT_CHANGED")
        if replace:
            os.replace(temporary, path)
        else:
            try:
                os.link(temporary, path, follow_symlinks=False)
            except FileExistsError:
                failure = "TARGET_EXISTS"
            else:
                published = True
                temporary.unlink()
        if failure is None:
            published = True
            fsync_directory(path.parent)
    except OSError:
        failure = "PUBLICATION_UNKNOWN" if published else "PRIVATE_WRITE_FAILED"
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                failure = "PUBLICATION_UNKNOWN" if published else "PRIVATE_WRITE_FAILED"
    if failure:
        raise ReleaseError(failure)
