"""Local boundary tests of the actual runtime-directory helper.

The isolated runner observed a root-owned 0700 directory with nlink=2.
These tests replay stat inputs, not a full Linux entrypoint or L1 acceptance.
"""

from __future__ import annotations

import ast
import os
import stat
from pathlib import Path

import pytest

WRAPPER = Path(__file__).resolve().parents[2] / "deploy/p2-003/scripts/proxmox-refresh-control.sh"


def _directory_info(*, mode=stat.S_IFDIR | 0o700, uid=0, nlink=2):
    return os.stat_result((mode, 1234, 94, nlink, uid, 0, 0, 0, 0, 0))


@pytest.fixture
def check_directory():
    source = WRAPPER.read_text(encoding="utf-8")
    marker = 'python3 - "$ROOT_DIR" "$BASHPID" "$BASH_SOURCE" "$@" <<\'PY\'\n'
    assert source.count(marker) == 1
    embedded = source.split(marker, 1)[1].split("\nPY\n", 1)[0]
    nodes = [
        node
        for node in ast.parse(embedded).body
        if isinstance(node, ast.FunctionDef) and node.name == "_check_private_runtime_directory"
    ]
    assert len(nodes) == 1
    module = ast.Module(body=nodes, type_ignores=[])
    ast.increment_lineno(module, source[: source.index(marker) + len(marker)].count("\n"))
    scope = {"os": os, "stat": stat}
    exec(compile(module, str(WRAPPER), "exec"), scope)
    return scope["_check_private_runtime_directory"]


def test_observed_private_directory_is_accepted(check_directory):
    # runtime-dir-20260922-8c91f2a0: observed type/uid/mode/nlink; inode is synthetic.
    observed = _directory_info()
    assert observed.st_nlink == 2
    assert check_directory(observed) is None


@pytest.mark.parametrize("nlink", [1, 2, 3])
def test_directory_link_count_is_not_a_file_hardlink_check(check_directory, nlink):
    assert check_directory(_directory_info(nlink=nlink)) is None


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"mode": stat.S_IFREG | 0o700}, id="regular-file"),
        pytest.param({"mode": stat.S_IFLNK | 0o700}, id="symlink"),
        pytest.param({"mode": stat.S_IFSOCK | 0o700}, id="socket"),
        pytest.param({"uid": 1000}, id="non-root-owner"),
        pytest.param({"mode": stat.S_IFDIR | 0o755}, id="world-readable"),
        pytest.param({"mode": stat.S_IFDIR | 0o600}, id="no-owner-execute"),
        pytest.param({"mode": stat.S_IFDIR | 0o770}, id="group-writable"),
        pytest.param({"mode": stat.S_IFDIR | 0o1700}, id="unexpected-sticky-bit"),
    ],
)
def test_invalid_private_directory_is_fail_closed(check_directory, changes):
    with pytest.raises(RuntimeError, match="^CONTROL_PRECONDITION_CHANGED$"):
        check_directory(_directory_info(**changes))
