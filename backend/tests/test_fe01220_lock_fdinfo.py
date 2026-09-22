"""Local assert_lock boundary tests; no Linux lock or field acceptance claim.

Execute the real function extracted from the production Bash heredoc. Only
fdinfo/stat inputs are mocked. The observed kernel spacing comes from the
2026-09-22 lock diagnostic; numeric identities below are synthetic.
"""

from __future__ import annotations

import ast
import re
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, mock_open

import pytest

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "deploy/p2-003/scripts/proxmox-refresh-control.sh"
LOCK_PATH = "/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock"
BASH_PID = 42
OBSERVED_LOCK_LINE = "lock:\t1: FLOCK  ADVISORY  WRITE 0 00:01:1234 0 EOF"
OBSERVED_FDINFO = "pos:\t0\nflags:\t0100002\nmnt_id:\t1\nino:\t1234\n" + OBSERVED_LOCK_LINE + "\n"


def _file_info(**changes):
    fields = {
        "st_dev": 1,
        "st_ino": 1234,
        "st_uid": 0,
        "st_mode": stat.S_IFREG | 0o600,
        "st_nlink": 1,
    }
    return SimpleNamespace(**(fields | changes))


@pytest.fixture
def lock_check():
    wrapper = WRAPPER.read_text(encoding="utf-8")
    marker = 'python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$@" <<\'PY\'\n'
    assert wrapper.count(marker) == 1
    embedded = wrapper.split(marker, 1)[1].split("\nPY\n", 1)[0]
    functions = [
        node
        for node in ast.parse(embedded).body
        if isinstance(node, ast.FunctionDef) and node.name == "assert_lock"
    ]
    assert len(functions) == 1
    module = ast.Module(body=functions, type_ignores=[])
    ast.increment_lineno(module, wrapper[: wrapper.index(marker) + len(marker)].count("\n"))
    boundary = SimpleNamespace(
        lstat=Mock(return_value=_file_info()), stat=Mock(return_value=_file_info())
    )
    reader = mock_open(read_data=OBSERVED_FDINFO)
    codes = []
    scope = {
        "os": boundary,
        "stat": stat,
        "re": re,
        "open": reader,
        "lock_path": LOCK_PATH,
        "bash_pid": BASH_PID,
        "set_code": codes.append,
    }
    exec(compile(module, str(WRAPPER), "exec"), scope)
    return SimpleNamespace(check=scope["assert_lock"], os=boundary, reader=reader, codes=codes)


def _assert_rejected(lock_check):
    with pytest.raises(RuntimeError, match="^CONTROL_LOCK_LOST$"):
        lock_check.check()
    assert lock_check.codes == ["CONTROL_LOCK_LOST"]


@pytest.mark.parametrize(
    "lock_line",
    [
        pytest.param(OBSERVED_LOCK_LINE.replace("  ", " "), id="single-space"),
        pytest.param(OBSERVED_LOCK_LINE, id="observed-double-space"),
        pytest.param(OBSERVED_LOCK_LINE.replace("  ", "\t"), id="tab"),
        pytest.param(OBSERVED_LOCK_LINE.replace("  ", " \t  "), id="mixed-whitespace"),
    ],
)
def test_valid_fdinfo_lock_is_accepted(lock_check, lock_line):
    lock_check.reader.return_value.read.return_value = OBSERVED_FDINFO.replace(
        OBSERVED_LOCK_LINE, lock_line
    )
    assert lock_check.check() is None
    assert lock_check.codes == []
    lock_check.os.lstat.assert_called_once_with(LOCK_PATH)
    lock_check.os.stat.assert_called_once_with(f"/proc/{BASH_PID}/fd/9")
    lock_check.reader.assert_called_once_with(f"/proc/{BASH_PID}/fdinfo/9", encoding="ascii")


@pytest.mark.parametrize(
    "fdinfo",
    [
        pytest.param("pos:\t0\nino:\t1234\n", id="no-lock"),
        pytest.param(OBSERVED_FDINFO.replace("FLOCK", "POSIX"), id="posix"),
        pytest.param(OBSERVED_FDINFO.replace("WRITE", "READ"), id="read-lock"),
        pytest.param(OBSERVED_FDINFO.replace("FLOCK", "FLOC"), id="misspelled-flock"),
        pytest.param(OBSERVED_FDINFO.replace("ADVISORY", "ADVISOR"), id="misspelled-advisory"),
        pytest.param(OBSERVED_FDINFO.replace("WRITE", "WRlTE"), id="misspelled-write"),
        pytest.param(
            OBSERVED_FDINFO.replace("FLOCK  ADVISORY", "FLOCKADVISORY"), id="no-first-gap"
        ),
        pytest.param(
            OBSERVED_FDINFO.replace("ADVISORY  WRITE", "ADVISORYWRITE"), id="no-second-gap"
        ),
        pytest.param(OBSERVED_FDINFO.replace("WRITE", "WRITEX"), id="write-suffix"),
        pytest.param(OBSERVED_FDINFO + OBSERVED_LOCK_LINE + "\n", id="multiple-matches"),
        pytest.param("FLOCK  ADVISORY  WRITE\n", id="keywords-only"),
        pytest.param(OBSERVED_FDINFO.replace("lock:", "not-lock:"), id="invalid-prefix"),
    ],
)
def test_invalid_fdinfo_is_rejected(lock_check, fdinfo):
    lock_check.reader.return_value.read.return_value = fdinfo
    _assert_rejected(lock_check)


@pytest.mark.parametrize(
    ("target", "changes"),
    [
        pytest.param("held", {"st_dev": 2}, id="device-mismatch"),
        pytest.param("held", {"st_ino": 1235}, id="inode-mismatch"),
        pytest.param("path", {"st_uid": 1000}, id="non-root-owner"),
        pytest.param("path", {"st_mode": stat.S_IFREG | 0o644}, id="wrong-mode"),
        pytest.param("path", {"st_nlink": 2}, id="hardlink"),
        pytest.param("path", {"st_mode": stat.S_IFDIR | 0o600}, id="directory"),
        pytest.param("path", {"st_mode": stat.S_IFLNK | 0o600}, id="symlink"),
    ],
)
def test_invalid_lock_identity_is_rejected(lock_check, target, changes):
    lookup = lock_check.os.stat if target == "held" else lock_check.os.lstat
    lookup.return_value = _file_info(**changes)
    _assert_rejected(lock_check)


@pytest.mark.parametrize("failure", ["lstat", "held-stat", "open-fdinfo", "read-fdinfo"])
def test_lock_io_error_is_fail_closed(lock_check, failure):
    boundary = {
        "lstat": lock_check.os.lstat,
        "held-stat": lock_check.os.stat,
        "open-fdinfo": lock_check.reader,
        "read-fdinfo": lock_check.reader.return_value.read,
    }[failure]
    boundary.side_effect = OSError("synthetic lock proof input failure")
    _assert_rejected(lock_check)
