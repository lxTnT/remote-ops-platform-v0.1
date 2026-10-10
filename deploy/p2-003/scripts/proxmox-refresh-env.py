"""Root-only, one-key .env transaction for the attested FE-014 wrapper."""

import hashlib
import json
import os
import re
import stat
import uuid
from contextlib import suppress
from pathlib import Path

KEY = b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED"
ASSIGNMENT = re.compile(rb"^[ \t]*(?:export[ \t]+)?" + KEY + rb"[ \t]*=")
VALUE = re.compile(
    rb"(?P<value>true|false|'true'|'false'|\"true\"|\"false\")(?P<tail>[ \t]*(?:#.*)?(?:\r\n|\n)?)$"
)

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _parse_env_value(raw):
    value = raw.strip()
    if not value:
        return ""
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        return value[1:-1].replace("\\'", "'").replace("\\\\", "\\")
    if value.startswith('"'):
        if len(value) < 2 or not value.endswith('"'):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        body = value[1:-1]
        result = []
        escaped = False
        for char in body:
            if escaped:
                result.append({"n": "\n", "r": "\r", "t": "\t"}.get(char, char))
                escaped = False
            elif char == "\\":
                escaped = True
            else:
                result.append(char)
        if escaped:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        return "".join(result)
    comment = re.search(r"\s+#", value)
    return value[: comment.start()].rstrip() if comment else value


def parse_env(text):
    """Parse the fixed literal .env grammar used by runtime_release.config."""
    values = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s?(.*)$", line)
        if not match or not _ENV_NAME.fullmatch(match.group(1)):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        name, raw = match.groups()
        if name in values:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        values[name] = _parse_env_value(raw)
    return values


def _key(raw):
    matches = []
    lines = raw.splitlines(keepends=True)
    for index, line in enumerate(lines):
        assignment = ASSIGNMENT.match(line)
        if assignment:
            matches.append((index, assignment.end()))
    if len(matches) != 1:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    index, start = matches[0]
    match = VALUE.fullmatch(lines[index][start:])
    if not match:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    return lines, index, start, match


def enabled_bytes(raw):
    lines, index, start, match = _key(raw)
    lines[index] = lines[index][:start] + b"true" + match["tail"]
    return b"".join(lines)


def enabled_value(raw):
    return _key(raw)[3]["value"].strip(b"'\"") == b"true"


def restore_owned_bytes(raw, trusted):
    """Restore the fixed owned capability while preserving current bytes.

    ``trusted`` is a complete, previously accepted snapshot.  This helper is
    intentionally narrower than a setter: it accepts no caller-selected key
    and it rejects any non-capability drift before producing replacement bytes.
    The legacy ``enabled_bytes`` path remains true-only for the original root
    control contract.
    """
    current_lines, current_index, current_start, current_match = _key(raw)
    trusted_lines, trusted_index, _trusted_start, trusted_match = _key(trusted)
    current_non_key = b"".join(
        line for index, line in enumerate(current_lines) if index != current_index
    )
    trusted_non_key = b"".join(
        line for index, line in enumerate(trusted_lines) if index != trusted_index
    )
    if current_non_key != trusted_non_key:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    current_lines[current_index] = (
        current_lines[current_index][:current_start]
        + trusted_match["value"]
        + current_match["tail"]
    )
    return b"".join(current_lines)


def file_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        stat.S_IMODE(info.st_mode),
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
    )


def _directory_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        stat.S_IMODE(info.st_mode),
    )


def _check_directory(info):
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)
    ):
        raise RuntimeError("CONTROL_INPUT_CHANGED")


def _open_directory(path):
    if os.name != "posix" or not Path(path).is_absolute():
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    chain = []
    try:
        _check_directory(os.fstat(fd))
        chain.append(_directory_identity(os.fstat(fd)))
        for part in Path(path).parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            try:
                _check_directory(os.fstat(child))
            except BaseException:
                os.close(child)
                raise
            os.close(fd)
            fd = child
            chain.append(_directory_identity(os.fstat(fd)))
        return fd, tuple(chain)
    except BaseException:
        os.close(fd)
        raise


def _check_file(info):
    mode = stat.S_IMODE(info.st_mode)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_nlink != 1
        or mode & 0o077
        or mode & 0o111
        or not mode & 0o400
    ):
        raise RuntimeError("CONTROL_INPUT_CHANGED")


def _read_at(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
    try:
        before = os.fstat(fd)
        _check_file(before)
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(fd)
        named = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if file_identity(before) != file_identity(after) or file_identity(
            after
        ) != file_identity(named):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        return {"raw": b"".join(chunks), "identity": file_identity(after)}
    finally:
        os.close(fd)


def snapshot(path):
    directory, chain = _open_directory(Path(path).parent)
    try:
        result = _read_at(directory, Path(path).name)
        result["parents"] = chain
        again, current = _open_directory(Path(path).parent)
        os.close(again)
        if chain != current:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        return result
    finally:
        os.close(directory)


def _metadata(snapshot_):
    return {
        "sha256": hashlib.sha256(snapshot_["raw"]).hexdigest(),
        "identity": snapshot_["identity"],
        "parents": snapshot_["parents"],
    }


def _new_file(directory, name, raw, uid=0, gid=0, mode=0o600):
    fd = os.open(
        name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory,
    )
    try:
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)


def _verify_recovery(change, directory, chain, *, backup=True):
    try:
        named, current = _open_directory(change["recovery"])
    except OSError:
        raise RuntimeError("CONTROL_INPUT_CHANGED") from None
    try:
        identity = _directory_identity(os.fstat(directory))
        if (
            chain != change["recovery_parents"]
            or current != change["recovery_parents"]
            or identity != change["recovery_identity"]
            or _directory_identity(os.fstat(named)) != change["recovery_identity"]
        ):
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        if backup:
            try:
                actual = _read_at(directory, change["backup"])
            except OSError:
                raise RuntimeError("CONTROL_INPUT_CHANGED") from None
            if (
                actual != change["backup_snapshot"]
                or hashlib.sha256(actual["raw"]).hexdigest() != change["backup_sha256"]
            ):
                raise RuntimeError("CONTROL_INPUT_CHANGED")
    finally:
        os.close(named)


def _bound_recovery(change):
    try:
        directory, chain = _open_directory(change["recovery"])
    except OSError:
        raise RuntimeError("CONTROL_INPUT_CHANGED") from None
    try:
        _verify_recovery(change, directory, chain)
        return directory, chain
    except BaseException:
        os.close(directory)
        raise


def _recovery_check(change, check):
    check()
    directory, _ = _bound_recovery(change)
    os.close(directory)


def _record(change, phase):
    directory, chain = _bound_recovery(change)
    name = change["record"]
    temporary = ".env-record." + uuid.uuid4().hex
    try:
        if stat.S_IMODE(os.fstat(directory).st_mode) != 0o700:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        value = {
            "version": 1,
            "invocation": change["invocation"],
            "phase": phase,
            "env_path": str(change["env"]),
            "backup": change["backup"],
            "recovery_parents": change["recovery_parents"],
            "recovery_identity": change["recovery_identity"],
            "backup_identity": change["backup_snapshot"]["identity"],
            "backup_sha256": change["backup_sha256"],
            "before": _metadata(change["before"]),
            "after": _metadata(change["after"]),
            "target_sha256": hashlib.sha256(change["target"]).hexdigest(),
        }
        if not change["record_created"]:
            _new_file(directory, name, json.dumps(value, sort_keys=True).encode())
            change["record_created"] = True
        else:
            if _read_at(directory, name) != change["record_snapshot"]:
                raise RuntimeError("CONTROL_INPUT_CHANGED")
            _new_file(directory, temporary, json.dumps(value, sort_keys=True).encode())
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
        change["record_snapshot"] = _read_at(directory, name)
        _verify_recovery(change, directory, chain)
    finally:
        os.close(directory)


def prepare(path, recovery, invocation, before, check):
    if str(uuid.UUID(invocation)) != invocation:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    check()
    if snapshot(path) != before:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    directory, chain = _open_directory(recovery)
    backup = "env." + invocation + ".before"
    change = {
        "env": Path(path),
        "recovery": Path(recovery),
        "invocation": invocation,
        "backup": backup,
        "record": "env." + invocation + ".json",
        "record_created": False,
        "before": before,
        "after": before,
        "target": enabled_bytes(before["raw"]),
        "recovery_parents": chain,
        "recovery_identity": _directory_identity(os.fstat(directory)),
    }
    try:
        if stat.S_IMODE(os.fstat(directory).st_mode) != 0o700:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        _verify_recovery(change, directory, chain, backup=False)
        _new_file(directory, backup, before["raw"])
        os.fsync(directory)
        saved = _read_at(directory, backup)
        if saved["raw"] != before["raw"]:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        change["backup_snapshot"] = saved
        change["backup_sha256"] = hashlib.sha256(saved["raw"]).hexdigest()
        _verify_recovery(change, directory, chain)
        _record(change, "PREPARED")
    finally:
        os.close(directory)
    return change


def _publish(path, expected, raw, check):
    check()
    if snapshot(path) != expected:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    if raw == expected["raw"]:
        return expected
    directory, chain = _open_directory(Path(path).parent)
    temporary = ".env.fe014." + uuid.uuid4().hex
    identity = expected["identity"]
    try:
        if chain != expected["parents"]:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        _new_file(directory, temporary, raw, identity[2], identity[3], identity[4])
        check()
        if snapshot(path) != expected:
            raise RuntimeError("CONTROL_INPUT_CHANGED")
        os.replace(
            temporary, Path(path).name, src_dir_fd=directory, dst_dir_fd=directory
        )
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)
        os.close(directory)
    check()
    after = snapshot(path)
    if (
        after["raw"] != raw
        or after["parents"] != expected["parents"]
        or after["identity"][2:6] != expected["identity"][2:6]
    ):
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    return after


def persist(change, check):
    _record(change, "WRITE_STARTED")
    change["after"] = _publish(
        change["env"],
        change["before"],
        change["target"],
        lambda: _recovery_check(change, check),
    )
    _record(change, "APPLIED")
    return change["after"]


def restore(change, check):
    directory, _ = _bound_recovery(change)
    os.close(directory)
    current = snapshot(change["env"])
    if current != change["after"]:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    backup = snapshot(change["recovery"] / change["backup"])
    if backup["raw"] != change["before"]["raw"]:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    _record(change, "RESTORE_STARTED")
    change["after"] = _publish(
        change["env"],
        change["after"],
        backup["raw"],
        lambda: _recovery_check(change, check),
    )
    _record(change, "RESTORED")
    return change["after"]


def complete(change, check):
    _recovery_check(change, check)
    if snapshot(change["env"]) != change["after"]:
        raise RuntimeError("CONTROL_INPUT_CHANGED")
    _record(change, "COMPLETE")
