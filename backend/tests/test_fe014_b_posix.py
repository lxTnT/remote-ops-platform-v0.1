"""Six opt-in real-POSIX cases for the unchanged FE-014 env helper.

No FileAdapter, public control lock, Docker, DB, worker, or production env.
"""

from __future__ import annotations

import errno
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import uuid
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[2] / "deploy/p2-003/scripts/proxmox-refresh-env.py"
PAYLOAD = (
    b"# synthetic fixture\r\nOTHER_SYNTHETIC=value\r\n"
    b"APP_PROXMOX_BACKGROUND_REFRESH_ENABLED=false # flag\r\nLAST_SYNTHETIC=unchanged"
)


def require(condition: bool, code: str) -> None:
    if not condition:
        pytest.fail(code, pytrace=False)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def identity(path: Path) -> tuple[int, int, int]:
    info = path.lstat()
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)


def metadata(path: Path, root: Path) -> dict:
    info = path.lstat()
    kind = (
        "symlink"
        if stat.S_ISLNK(info.st_mode)
        else "directory"
        if stat.S_ISDIR(info.st_mode)
        else "file"
    )
    return {
        "path": path.relative_to(root).as_posix(),
        "kind": kind,
        "mode": stat.S_IMODE(info.st_mode),
        "uid": info.st_uid,
        "gid": info.st_gid,
        "inode": info.st_ino,
        "device": info.st_dev,
        "nlink": info.st_nlink,
        "sha256": digest(path.read_bytes()) if kind == "file" else None,
    }


def entries(root: Path) -> list[Path]:
    result = [root]
    for base, dirs, files in os.walk(root, followlinks=False):
        result.extend(Path(base) / name for name in dirs + files)
    return result


@pytest.fixture(scope="session")
def posix_root():
    if not sys.platform.startswith("linux") or os.name != "posix":
        pytest.skip("FE014_POSIX_LINUX_REQUIRED")
    if os.geteuid() != 0:
        pytest.skip("FE014_POSIX_EFFECTIVE_ROOT_REQUIRED")
    if os.environ.get("FE014_POSIX_OPT_IN") != "1":
        pytest.skip("FE014_POSIX_EXPLICIT_OPT_IN_REQUIRED")
    supplied = os.environ.get("FE014_POSIX_ROOT", "")
    if not supplied:
        pytest.skip("FE014_POSIX_AUTHORIZED_ROOT_REQUIRED")
    root = Path(supplied)
    require(root == Path(os.path.normpath(supplied)), "FE014_POSIX_ROOT_NOT_NORMALIZED")
    require(
        root.is_absolute() and re.fullmatch(r"fe014-posix-[0-9a-f]{32}", root.name),
        "FE014_POSIX_ROOT_NAME_INVALID",
    )
    require(root.exists() and not root.is_symlink(), "FE014_POSIX_ROOT_NOT_EXISTING_DIRECTORY")
    require(
        all(not parent.is_symlink() for parent in root.parents), "FE014_POSIX_ROOT_LINK_ANCESTOR"
    )
    info = root.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == info.st_gid == 0
        and stat.S_IMODE(info.st_mode) == 0o700,
        "FE014_POSIX_ROOT_OWNER_MODE_INVALID",
    )
    require(not list(root.iterdir()), "FE014_POSIX_ROOT_NOT_EMPTY")
    spec = importlib.util.spec_from_file_location("fe014_real_posix_env", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(module.os is os, "FE014_POSIX_REAL_OS_REQUIRED")
    root_identity = identity(root)
    try:
        fd, _ = module._open_directory(root)
        opened = os.fstat(fd)
        os.close(fd)
        require(
            (opened.st_dev, opened.st_ino) == root_identity[:2],
            "FE014_POSIX_ROOT_OPEN_IDENTITY_CHANGED",
        )
    except (OSError, RuntimeError):
        pytest.fail("FE014_POSIX_ROOT_ANCESTRY_UNTRUSTED", pytrace=False)
    marker = root / ".fe014-posix-owned"
    require(identity(root) == root_identity, "FE014_POSIX_ROOT_CHANGED_BEFORE_MARKER")
    fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(digest(HELPER.read_bytes()).encode("ascii"))
        stream.flush()
        os.fsync(stream.fileno())
    state = {
        "root": root,
        "root_identity": root_identity,
        "marker": marker,
        "marker_identity": identity(marker),
        "module": module,
        "retain": False,
    }
    yield state
    if not state["retain"]:
        require(
            identity(root) == state["root_identity"]
            and identity(marker) == state["marker_identity"],
            "FE014_POSIX_ROOT_CHANGED_AT_CLOSE",
        )
        require(list(root.iterdir()) == [marker], "FE014_POSIX_ROOT_UNKNOWN_REMAINDER")
        marker.unlink()
        # The caller supplied the empty root; leave that root itself in place.


def register(case: dict, path: Path) -> None:
    require(path == case["root"] or case["root"] in path.parents, "FE014_POSIX_OBJECT_OUTSIDE_CASE")
    require(path.lstat().st_uid == 0, "FE014_POSIX_CREATED_OBJECT_NOT_OWNED")
    case["owned"][path] = identity(path)


def mkdir(case: dict, relative: str) -> Path:
    path = case["root"] / relative
    path.mkdir(mode=0o700)
    register(case, path)
    return path


def write(case: dict, path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    register(case, path)


def rename_owned(case: dict, source: Path, target: Path) -> None:
    require(
        identity(source) == case["owned"][source] and not target.exists(),
        "FE014_POSIX_TEST_RENAME_NOT_OWNED",
    )
    source.rename(target)
    for path in list(case["owned"]):
        if path == source or source in path.parents:
            value = case["owned"].pop(path)
            case["owned"][target / path.relative_to(source)] = value


def root_check(case: dict) -> None:
    state = case["session"]
    require(
        identity(state["root"]) == state["root_identity"]
        and identity(state["marker"]) == state["marker_identity"],
        "FE014_POSIX_TEST_ROOT_DRIFT",
    )
    require(identity(case["root"]) == case["owned"][case["root"]], "FE014_POSIX_TEST_CASE_DRIFT")


@pytest.fixture
def case(posix_root, request):
    require(
        identity(posix_root["root"]) == posix_root["root_identity"]
        and identity(posix_root["marker"]) == posix_root["marker_identity"],
        "FE014_POSIX_ROOT_CHANGED_BEFORE_CASE_CREATE",
    )
    root = posix_root["root"] / request.node.name
    root.mkdir(mode=0o700)
    value = {
        "root": root,
        "session": posix_root,
        "owned": {},
        "verified": False,
        "retain": False,
        "module": posix_root["module"],
    }
    register(value, root)
    value["project"] = mkdir(value, "project")
    value["recovery"] = mkdir(value, "recovery")
    value["env"] = value["project"] / ".env"
    write(value, value["env"], PAYLOAD)
    try:
        yield value
    finally:
        if not value["verified"] or value["retain"]:
            posix_root["retain"] = True
            print("FE014_POSIX_CLEANUP=RETAINED_CASE_ARTIFACTS")
        else:
            root_check(value)
            present = entries(root)
            if set(present) != set(value["owned"]) or any(
                path not in value["owned"] or identity(path) != value["owned"][path]
                for path in present
            ):
                posix_root["retain"] = True
                pytest.fail("FE014_POSIX_CLEANUP_UNKNOWN_OBJECT_RETAINED", pytrace=False)
            for path in sorted(present, key=lambda p: len(p.parts), reverse=True):
                if stat.S_ISDIR(path.lstat().st_mode):
                    path.rmdir()
                else:
                    path.unlink()
            print("FE014_POSIX_CLEANUP=EXACT_OWNED_REMOVED")


def prepare(case: dict) -> dict:
    module = case["module"]
    before = module.snapshot(case["env"])
    invocation = str(uuid.uuid4())
    change = module.prepare(
        case["env"], case["recovery"], invocation, before, lambda: root_check(case)
    )
    refresh(case, change)
    return change


def refresh(case: dict, change: dict) -> None:
    # These three exact paths are outputs of this invocation's production helper.
    for path in [
        case["env"],
        change["recovery"] / change["backup"],
        change["recovery"] / change["record"],
    ]:
        register(case, path)


def reject_input(function) -> None:
    with pytest.raises(RuntimeError) as error:
        function()
    require(str(error.value) == "CONTROL_INPUT_CHANGED", "FE014_POSIX_WRONG_FIXED_REJECTION")


def verified(case: dict, reason: str, *, retain=False) -> None:
    root_check(case)
    print(
        "FE014_POSIX_RESULT="
        + json.dumps(
            {
                "case": case["root"].name,
                "status": "ASSERTIONS_CONFIRMED",
                "reason": reason,
                "cleanup": "RETAIN_KNOWN_PUBLISH_FAILURE" if retain else "EXACT_OWNED_PLANNED",
                "objects": [metadata(path, case["root"]) for path in entries(case["root"])],
            },
            sort_keys=True,
        )
    )
    case["retain"] = retain
    case["verified"] = True


def test_real_prepare_persist_restore_complete(case):
    module = case["module"]
    change = prepare(case)
    before = change["before"]
    after = module.persist(change, lambda: root_check(case))
    require(
        digest(after["raw"]) == digest(module.enabled_bytes(before["raw"])),
        "FE014_POSIX_SINGLE_KEY_BYTES_MISMATCH",
    )
    require(
        after["identity"][1] != before["identity"][1]
        and after["identity"][2:6] == before["identity"][2:6],
        "FE014_POSIX_PUBLISH_IDENTITY_OR_OWNER_MODE_MISMATCH",
    )
    require(
        digest((change["recovery"] / change["backup"]).read_bytes()) == digest(before["raw"]),
        "FE014_POSIX_BACKUP_BYTES_MISMATCH",
    )
    restored = module.restore(change, lambda: root_check(case))
    require(
        digest(restored["raw"]) == digest(before["raw"])
        and restored["identity"][2:6] == before["identity"][2:6],
        "FE014_POSIX_RESTORE_BYTES_OR_OWNER_MODE_MISMATCH",
    )
    module.complete(change, lambda: root_check(case))
    refresh(case, change)
    verified(case, "REAL_LIFECYCLE_CONFIRMED")


def test_real_recovery_directory_same_name_swap(case):
    change = prepare(case)
    old = case["recovery"]
    rename_owned(case, old, case["root"] / "recovery-original")
    replacement = mkdir(case, "recovery")
    foreign = replacement / "foreign.keep"
    write(case, foreign, b"synthetic foreign object")
    before = metadata(foreign, case["root"])
    require(
        identity(replacement)[:2] != change["recovery_identity"][:2],
        "FE014_POSIX_SWAP_DID_NOT_CHANGE_IDENTITY",
    )
    reject_input(lambda: case["module"].persist(change, lambda: root_check(case)))
    require(
        metadata(foreign, case["root"]) == before and list(replacement.iterdir()) == [foreign],
        "FE014_POSIX_FOREIGN_RECOVERY_OBJECT_CHANGED",
    )
    require(
        digest(case["env"].read_bytes()) == digest(PAYLOAD),
        "FE014_POSIX_ENV_MUTATED_ON_DIRECTORY_DRIFT",
    )
    verified(case, "CONTROL_INPUT_CHANGED")


def test_real_links_preserve_foreign_files(case):
    module = case["module"]
    peer = case["root"] / "hardlink-peer"
    os.link(case["env"], peer)
    register(case, peer)
    before = metadata(peer, case["root"])
    reject_input(lambda: module.snapshot(case["env"]))
    require(metadata(peer, case["root"]) == before, "FE014_POSIX_HARDLINK_CONTENT_CHANGED")
    peer.unlink()
    case["owned"].pop(peer)
    case["env"].unlink()
    case["owned"].pop(case["env"])
    foreign = case["root"] / "foreign.env"
    write(case, foreign, b"synthetic foreign bytes")
    case["env"].symlink_to(foreign)
    register(case, case["env"])
    before = metadata(foreign, case["root"])
    with pytest.raises(OSError) as error:
        module.snapshot(case["env"])
    require(
        error.value.errno == errno.ELOOP and metadata(foreign, case["root"]) == before,
        "FE014_POSIX_SYMLINK_REJECTION_OR_FOREIGN_BYTES_FAILED",
    )
    verified(case, "HARDLINK_CONTROL_INPUT_CHANGED_AND_REAL_SYMLINK_ELOOP")


def test_real_publish_then_directory_fsync_failure_retains_backup(case, monkeypatch):
    module = case["module"]
    change = prepare(case)
    parent = identity(case["project"])[:2]
    original_fsync = os.fsync
    hits = []

    def target_directory_only(fd):
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == parent:
            hits.append(fd)
            raise OSError(errno.EIO, "FE014_POSIX_INJECTED_TARGET_DIRECTORY_FSYNC")
        return original_fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(module.os, "fsync", target_directory_only)
        with pytest.raises(OSError) as error:
            module.persist(change, lambda: root_check(case))
    require(
        error.value.errno == errno.EIO and len(hits) == 1, "FE014_POSIX_FSYNC_INJECTION_NOT_EXACT"
    )
    require(
        digest(case["env"].read_bytes()) == digest(change["target"])
        and case["env"].lstat().st_ino != change["before"]["identity"][1],
        "FE014_POSIX_PUBLICATION_NOT_OBSERVED_BEFORE_FAILURE",
    )
    require(
        digest((change["recovery"] / change["backup"]).read_bytes()) == digest(PAYLOAD),
        "FE014_POSIX_BACKUP_NOT_RETAINED",
    )
    reject_input(lambda: module.complete(change, lambda: root_check(case)))
    refresh(case, change)
    verified(case, "PUBLISHED_DIRECTORY_DURABILITY_UNKNOWN_NOT_RESTORED", retain=True)


def test_real_backup_same_bytes_new_inode_is_rejected(case):
    module = case["module"]
    change = prepare(case)
    module.persist(change, lambda: root_check(case))
    refresh(case, change)
    backup = change["recovery"] / change["backup"]
    rename_owned(case, backup, case["root"] / "backup-original")
    write(case, backup, PAYLOAD)
    before = metadata(backup, case["root"])
    require(
        backup.lstat().st_ino != change["backup_snapshot"]["identity"][1],
        "FE014_POSIX_BACKUP_INODE_NOT_CHANGED",
    )
    reject_input(lambda: module.restore(change, lambda: root_check(case)))
    reject_input(lambda: module.complete(change, lambda: root_check(case)))
    require(
        metadata(backup, case["root"]) == before
        and digest(case["env"].read_bytes()) == digest(change["target"]),
        "FE014_POSIX_BACKUP_DRIFT_OVERWROTE_FOREIGN_STATE",
    )
    verified(case, "CONTROL_INPUT_CHANGED")


def test_real_env_input_drift_is_not_overwritten(case):
    module = case["module"]
    change = prepare(case)
    rename_owned(case, case["env"], case["root"] / "env-original")
    write(case, case["env"], PAYLOAD + b"\nEXTERNAL_SYNTHETIC=keep")
    before = metadata(case["env"], case["root"])
    reject_input(lambda: module.persist(change, lambda: root_check(case)))
    require(
        metadata(case["env"], case["root"]) == before
        and digest((change["recovery"] / change["backup"]).read_bytes()) == digest(PAYLOAD),
        "FE014_POSIX_ENV_DRIFT_OR_BACKUP_CHANGED",
    )
    refresh(case, change)
    verified(case, "CONTROL_INPUT_CHANGED")
