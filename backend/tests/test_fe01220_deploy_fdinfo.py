"""Run the actual deploy guard patterns with real grep -E on local input.

This verifies POSIX ERE matching, not Linux fd inheritance or lock contention.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy/p2-003/scripts/ubuntu-deploy.sh"
OBSERVED = "lock:\t1: FLOCK  ADVISORY  WRITE 0 00:01:1234 0 EOF"
SINGLE = OBSERVED.replace("  ", " ")


@pytest.fixture(scope="module")
def grep_executable():
    executable = shutil.which("grep")
    if executable is None:
        bundled = Path("C:/Program Files/Git/usr/bin/grep.exe")
        if bundled.is_file():
            executable = str(bundled)
    if executable is None:
        pytest.fail("LOCAL_TOOL_BLOCKED: real grep is required; no regex emulation")
    return executable


@pytest.fixture(params=[0, 1], ids=["bash-pid", "parent-pid"])
def actual_pattern(request):
    source = DEPLOY.read_text(encoding="utf-8")
    function = source.split("deploy_guard_assert_lock() {", 1)[1].split("\ndeploy_marker()", 1)[0]
    patterns = re.findall(r"grep -Eq '([^']+)'", function)
    assert len(patterns) == 2
    return patterns[request.param]


@pytest.mark.parametrize(
    ("line", "expected_exit"),
    [
        pytest.param(SINGLE, 0, id="single-space"),
        pytest.param(OBSERVED, 0, id="observed-double-space"),
        pytest.param(OBSERVED.replace("  ", "\t"), 0, id="tabs"),
        pytest.param(OBSERVED.replace("  ", " \t  "), 0, id="mixed-whitespace"),
        pytest.param("", 1, id="no-lock"),
        pytest.param(SINGLE.replace("FLOCK", "POSIX"), 1, id="posix"),
        pytest.param(SINGLE.replace("WRITE", "READ"), 1, id="read-lock"),
        pytest.param(SINGLE.replace("FLOCK", "FLOCKX"), 1, id="flock-suffix"),
        pytest.param(SINGLE.replace("ADVISORY", "ADVISORYX"), 1, id="advisory-suffix"),
        pytest.param(SINGLE.replace("WRITE", "WRITEX"), 1, id="write-suffix"),
        pytest.param(SINGLE.replace("FLOCK ADVISORY", "FLOCKADVISORY"), 1, id="no-first-gap"),
        pytest.param(SINGLE.replace("ADVISORY WRITE", "ADVISORYWRITE"), 1, id="no-second-gap"),
        pytest.param("FLOCK ADVISORY WRITE", 1, id="keywords-only"),
    ],
)
def test_actual_deploy_pattern_with_real_grep(
    grep_executable, actual_pattern, record_property, line, expected_exit
):
    command = [grep_executable, "-Eq", actual_pattern]
    result = subprocess.run(
        command,
        input=("pos:\t0\n" + line + "\n").encode("ascii"),
        capture_output=True,
        timeout=10,
        check=False,
    )
    record_property("grep_command", json.dumps(command))
    record_property("grep_exit", result.returncode)
    record_property("grep_stderr", result.stderr.decode(errors="replace"))
    assert result.stderr == b""
    assert result.stdout == b""
    assert result.returncode == expected_exit
