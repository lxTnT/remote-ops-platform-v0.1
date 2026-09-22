"""Execute the real lock-observer helpers against mocked /proc boundaries.

Kernel spacing is from the accepted lock diagnostic; numeric identities are
synthetic. This is local regression evidence, not real Linux lock acceptance.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

SOURCE = Path(__file__).with_name("test_fe01220_linux_entrypoints.py")
LOCK_PATH = PurePosixPath("/synthetic/control.lock")
OBSERVED = "lock:\t1: FLOCK  ADVISORY  WRITE 0 00:01:1234 0 EOF"
SINGLE = OBSERVED.replace("  ", " ")


@pytest.fixture
def observers():
    stats = {str(LOCK_PATH): SimpleNamespace(st_dev=1, st_ino=1234)}
    texts = {}
    identities = {}
    entries = ["self", "thread-self", "not-a-pid"]

    def read(mapping, key):
        value = mapping[key]
        if isinstance(value, OSError):
            raise value
        return value

    class ProcPath(PurePosixPath):
        def read_text(self, *, encoding):
            assert encoding == "ascii"
            return read(texts, str(self))

        def iterdir(self):
            assert str(self) == "/proc"
            return iter(ProcPath("/proc") / entry for entry in entries)

    def add(pid=42, *, line=SINGLE, dev=1, inode=1234, starttime=987654):
        entries.append(str(pid))
        stats[f"/proc/{pid}/fd/9"] = SimpleNamespace(st_dev=dev, st_ino=inode)
        texts[f"/proc/{pid}/fdinfo/9"] = "pos:\t0\nflags:\t0100002\n" + line + "\n"
        identities[pid] = {
            "pid": pid,
            "ppid": 7,
            "pgid": 11,
            "sid": 13,
            "starttime": starttime,
        }
        return identities[pid].copy()

    stat_reader = Mock(side_effect=lambda path: read(stats, str(path)))
    proc_reader = Mock(side_effect=lambda pid: identities[pid])
    names = {"_fd9_holds_lock", "_lock_holders"}
    nodes = [
        node
        for node in ast.parse(SOURCE.read_text(encoding="utf-8")).body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    assert {node.name for node in nodes} == names and len(nodes) == 2
    scope = {
        "os": SimpleNamespace(stat=stat_reader),
        "Path": ProcPath,
        "LOCK_PATH": LOCK_PATH,
        "re": re,
        "_read_proc_stat": proc_reader,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), scope)
    return SimpleNamespace(
        fd9=scope["_fd9_holds_lock"],
        holders=lambda: scope["_lock_holders"](LOCK_PATH),
        add=add,
        stats=stats,
        texts=texts,
        identities=identities,
        stat_reader=stat_reader,
        proc_reader=proc_reader,
    )


@pytest.mark.parametrize("helper", ["fd9", "holders"])
@pytest.mark.parametrize(
    "line",
    [
        pytest.param(SINGLE, id="single-space"),
        pytest.param(OBSERVED, id="observed-double-space"),
        pytest.param(OBSERVED.replace("  ", "\t"), id="tabs"),
        pytest.param(OBSERVED.replace("  ", " \t  "), id="mixed-whitespace"),
    ],
)
def test_actual_observer_accepts_kernel_whitespace(observers, helper, line):
    expected = observers.add(line=line)
    if helper == "fd9":
        assert observers.fd9(42) is True
        observers.proc_reader.assert_not_called()
    else:
        assert observers.holders() == [expected]
        observers.proc_reader.assert_called_once_with(42)


@pytest.mark.parametrize("helper", ["fd9", "holders"])
@pytest.mark.parametrize(
    "line",
    [
        pytest.param("", id="no-lock"),
        pytest.param(SINGLE.replace("FLOCK", "POSIX"), id="posix"),
        pytest.param(SINGLE.replace("WRITE", "READ"), id="read-lock"),
        pytest.param(SINGLE.replace("FLOCK", "FLOCKX"), id="flock-suffix"),
        pytest.param(SINGLE.replace("ADVISORY", "ADVISORYX"), id="advisory-suffix"),
        pytest.param(SINGLE.replace("WRITE", "WRITEX"), id="write-suffix"),
        pytest.param(SINGLE.replace("FLOCK ADVISORY", "FLOCKADVISORY"), id="no-first-gap"),
        pytest.param(SINGLE.replace("ADVISORY WRITE", "ADVISORYWRITE"), id="no-second-gap"),
        pytest.param("FLOCK ADVISORY WRITE", id="keywords-only"),
    ],
)
def test_actual_observer_rejects_nonexclusive_lock_records(observers, helper, line):
    observers.add(line=line)
    assert (observers.fd9(42) is False) if helper == "fd9" else observers.holders() == []
    observers.proc_reader.assert_not_called()


@pytest.mark.parametrize("helper", ["fd9", "holders"])
@pytest.mark.parametrize("changes", [{"dev": 2}, {"inode": 5678}], ids=["device", "inode"])
def test_actual_observer_rejects_wrong_file_identity(observers, helper, changes):
    observers.add(**changes)
    assert (observers.fd9(42) is False) if helper == "fd9" else observers.holders() == []
    observers.proc_reader.assert_not_called()


@pytest.mark.parametrize("helper", ["fd9", "holders"])
@pytest.mark.parametrize("failure", ["fd-stat", "fdinfo-read"])
def test_actual_observer_rejects_unreadable_process_fd(observers, helper, failure):
    observers.add()
    if failure == "fd-stat":
        observers.stats["/proc/42/fd/9"] = OSError("synthetic stat failure")
    else:
        observers.texts["/proc/42/fdinfo/9"] = OSError("synthetic read failure")
    assert (observers.fd9(42) is False) if helper == "fd9" else observers.holders() == []
    observers.proc_reader.assert_not_called()


@pytest.mark.parametrize("helper", ["fd9", "holders"])
def test_actual_observer_preserves_lock_path_read_failure(observers, helper):
    observers.add()
    observers.stats[str(LOCK_PATH)] = OSError("synthetic lock path failure")
    if helper == "fd9":
        assert observers.fd9(42) is False
    else:
        # The caller still receives the original scan failure, not a false no-holder result.
        with pytest.raises(OSError, match="synthetic lock path failure"):
            observers.holders()
    observers.proc_reader.assert_not_called()


def test_holders_preserves_sorted_pid_and_generation_and_excludes_nonholders(observers):
    later = observers.add(90, line=OBSERVED, starttime=222222)
    earlier = observers.add(17, line=OBSERVED, starttime=111111)
    observers.add(22, dev=2)
    observers.add(23, inode=5678)
    observers.add(24, line="")
    observers.add(25)
    observers.identities[25] = None  # Process vanished before identity observation.
    observers.add(26)
    observers.texts["/proc/26/fdinfo/9"] = OSError("process fd disappeared")
    assert observers.holders() == [earlier, later]
    assert observers.proc_reader.call_args_list == [call(90), call(17), call(25)]
