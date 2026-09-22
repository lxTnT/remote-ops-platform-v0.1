#!/usr/bin/env python3
"""Strict test-only Docker command adapter.

This executable never forwards an unlisted command to Docker. Each invocation
must match the next exact/regex argument vector in an evidence-local plan.
"""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import sys
from pathlib import Path
from typing import Any

PLAN_SCHEMA = "fe01220-r1-docker-plan-v1"
DENIED_EXIT = 86
_SENSITIVE = re.compile(r"(?i)(password|secret|token|database_url|prox.*url)")
_URL_AUTH = re.compile(r"(://[^/@:\s]+:)[^/@\s]+@")


def _argument_matches(expected: object, actual: str) -> bool:
    if isinstance(expected, str):
        return expected == actual
    if isinstance(expected, dict) and set(expected) == {"regex"}:
        pattern = expected.get("regex")
        return isinstance(pattern, str) and re.fullmatch(pattern, actual) is not None
    return False


def resolve_response(plan: object, argv: list[str], index: int) -> dict[str, Any]:
    """Pure command gate used by both the executable and its negative tests."""
    if (
        not isinstance(plan, dict)
        or plan.get("schema") != PLAN_SCHEMA
        or not isinstance(plan.get("steps"), list)
        or index < 0
        or index >= len(plan["steps"])
    ):
        return {
            "denied": True,
            "exit_code": DENIED_EXIT,
            "stdout": "",
            "stderr": "FE01220_DOCKER_STUB_DENIED",
        }
    step = plan["steps"][index]
    if not isinstance(step, dict) or not isinstance(step.get("argv"), list):
        return {
            "denied": True,
            "exit_code": DENIED_EXIT,
            "stdout": "",
            "stderr": "FE01220_DOCKER_STUB_DENIED",
        }
    expected = step["argv"]
    if len(expected) != len(argv) or not all(
        _argument_matches(pattern, value) for pattern, value in zip(expected, argv, strict=True)
    ):
        return {
            "denied": True,
            "exit_code": DENIED_EXIT,
            "stdout": "",
            "stderr": "FE01220_DOCKER_STUB_DENIED",
        }
    return {
        "denied": False,
        "exit_code": int(step.get("exit_code", 0)),
        "stdout": str(step.get("stdout", "")),
        "stderr": str(step.get("stderr", "")),
        "barrier": step.get("barrier"),
    }


def redact_argv(argv: list[str]) -> list[str]:
    """Keep reviewable command identity while removing accidental credentials."""
    result: list[str] = []
    redact_next = False
    for value in argv:
        if redact_next:
            if "=" in value:
                key, content = value.split("=", 1)
                result.append(
                    key + "=<redacted>"
                    if _SENSITIVE.search(key)
                    else key + "=" + _URL_AUTH.sub(r"\1<redacted>@", content)
                )
            else:
                result.append(value)
            redact_next = False
            continue
        if value == "-e":
            result.append(value)
            redact_next = True
            continue
        if "=" in value:
            key, content = value.split("=", 1)
            if _SENSITIVE.search(key):
                result.append(key + "=<redacted>")
                continue
        result.append(_URL_AUTH.sub(r"\1<redacted>@", value))
    return result


def _append_trace(path: Path, record: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        payload = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
        remaining = memoryview(payload)
        while remaining:
            written = os.write(fd, remaining)
            if written <= 0:
                raise OSError("short write while recording isolated Docker trace")
            remaining = remaining[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _wait_barrier(barrier: object) -> tuple[bool, str]:
    if barrier is None:
        return False, ""
    if (
        not isinstance(barrier, dict)
        or set(barrier) != {"socket", "event"}
        or not isinstance(barrier.get("socket"), str)
        or not isinstance(barrier.get("event"), str)
    ):
        return True, ""
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.connect(barrier["socket"])
        event = json.dumps(
            {"event": barrier["event"], "pid": os.getpid()},
            separators=(",", ":"),
        ).encode("utf-8")
        client.sendall(event + b"\n")
        response = client.recv(1)
        if response == b"R":
            return False, ""
        return True, ""
    except OSError:
        return True, ""
    finally:
        client.close()


def main(argv: list[str] | None = None) -> int:
    try:
        import fcntl
    except ImportError:
        print("FE01220_DOCKER_STUB_DENIED", file=sys.stderr)
        return DENIED_EXIT
    command = list(sys.argv[1:] if argv is None else argv)
    plan_value = os.environ.get("FE01220_R1_DOCKER_PLAN", "/evidence/fe01220-r1-docker-plan.json")
    trace_value = os.environ.get(
        "FE01220_R1_DOCKER_TRACE", "/evidence/fe01220-r1-docker-trace.jsonl"
    )
    plan_path = Path(plan_value)
    trace_path = Path(trace_value)
    state_path = plan_path.with_suffix(plan_path.suffix + ".state")
    lock_path = plan_path.with_suffix(plan_path.suffix + ".lock")
    try:
        plan_stat = os.lstat(plan_path)
        if not stat.S_ISREG(plan_stat.st_mode) or stat.S_ISLNK(plan_stat.st_mode):
            raise OSError
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        lock_fd = os.open(
            lock_path,
            os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        print("FE01220_DOCKER_STUB_DENIED", file=sys.stderr)
        return DENIED_EXIT

    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            state = (
                json.loads(state_path.read_text(encoding="utf-8"))
                if state_path.exists()
                else {"index": 0}
            )
            index = int(state.get("index", 0)) if isinstance(state, dict) else -1
            response = resolve_response(plan, command, index)
            if not response["denied"]:
                next_state = {"index": index + 1}
                temporary = state_path.with_name(state_path.name + f".{os.getpid()}.tmp")
                temporary.write_text(json.dumps(next_state), encoding="utf-8")
                os.replace(temporary, state_path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            response = {
                "denied": True,
                "exit_code": DENIED_EXIT,
                "stdout": "",
                "stderr": "FE01220_DOCKER_STUB_DENIED",
            }
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)

    _append_trace(
        trace_path,
        {
            "decision": "DENY" if response["denied"] else "STUB",
            "index": index if "index" in locals() else -1,
            "argv": redact_argv(command),
            "exit_code": response["exit_code"],
        },
    )
    if response["denied"]:
        print("FE01220_DOCKER_STUB_DENIED", file=sys.stderr)
        return DENIED_EXIT
    denied, _ = _wait_barrier(response.get("barrier"))
    if denied:
        _append_trace(
            trace_path,
            {
                "decision": "BARRIER_FAILURE",
                "index": index,
                "argv": redact_argv(command),
                "exit_code": DENIED_EXIT,
            },
        )
        print("FE01220_DOCKER_STUB_DENIED", file=sys.stderr)
        return DENIED_EXIT
    if response["stdout"]:
        sys.stdout.write(response["stdout"])
    if response["stderr"]:
        sys.stderr.write(response["stderr"])
    return response["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
