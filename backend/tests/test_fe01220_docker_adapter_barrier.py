"""Actual adapter main() with local files and mocked flock/socket boundaries.

These tests do not establish real Linux flock or AF_UNIX behavior.
"""

from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from fixtures.fe01220_isolated import docker_adapter as adapter

COMMAND = ["compose", "config", "--format", "json"]
BARRIER = {"socket": "/synthetic/barrier.sock", "event": "CONFIG_READY"}
INVALID_BARRIERS = [
    pytest.param({}, id="empty-object"),
    pytest.param([], id="list"),
    pytest.param(False, id="boolean"),
    pytest.param("barrier", id="string"),
    pytest.param({"socket": BARRIER["socket"]}, id="missing-event"),
    pytest.param({**BARRIER, "extra": "value"}, id="extra-key"),
    pytest.param({**BARRIER, "socket": 1}, id="socket-type"),
    pytest.param({**BARRIER, "event": None}, id="event-type"),
]


@pytest.fixture
def boundary(monkeypatch):
    client = Mock()
    client.recv.return_value = b"R"
    factory = Mock(return_value=client)
    monkeypatch.setattr(
        adapter,
        "socket",
        SimpleNamespace(AF_UNIX=1, SOCK_STREAM=1, socket=factory),
    )
    lock_calls = []

    def flock(fd, operation):
        os.fstat(fd)  # main must pass a live file descriptor.
        lock_calls.append(operation)

    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_EX=2, LOCK_UN=8, flock=flock))
    return SimpleNamespace(client=client, factory=factory, lock_calls=lock_calls)


@pytest.fixture
def run_main(tmp_path, monkeypatch, capsys, boundary):
    plan_path = tmp_path / "plan.json"
    trace_path = tmp_path / "trace.jsonl"
    state_path = plan_path.with_suffix(".json.state")
    monkeypatch.setenv("FE01220_R1_DOCKER_PLAN", str(plan_path))
    monkeypatch.setenv("FE01220_R1_DOCKER_TRACE", str(trace_path))

    def invoke(step, command=None):
        plan_path.write_text(
            json.dumps({"schema": adapter.PLAN_SCHEMA, "steps": [step]}), encoding="utf-8"
        )
        state_path.write_text(json.dumps({"index": 0}), encoding="utf-8")
        code = adapter.main(COMMAND if command is None else command)
        output = capsys.readouterr()
        records = [json.loads(line) for line in trace_path.read_text().splitlines()]
        state = json.loads(state_path.read_text())
        assert boundary.lock_calls == [2, 8]
        assert not list(tmp_path.glob("*.tmp"))
        return code, output, records, state

    return invoke


@pytest.mark.parametrize("explicit_none", [False, True], ids=["missing", "null"])
@pytest.mark.parametrize("exit_code", [0, 23])
def test_main_optional_barrier_returns_step_and_advances_once(
    run_main, boundary, explicit_none, exit_code
):
    step = {
        "argv": COMMAND,
        "stdout": "configured\n",
        "stderr": "fixture\n",
        "exit_code": exit_code,
    }
    if explicit_none:
        step["barrier"] = None
    code, output, records, state = run_main(step)
    assert state == {"index": 1}
    assert records == [{"decision": "STUB", "index": 0, "argv": COMMAND, "exit_code": exit_code}]
    assert (code, output.out, output.err) == (exit_code, "configured\n", "fixture\n")
    boundary.factory.assert_not_called()


def test_main_unknown_command_denies_without_advancing_or_waiting(run_main, boundary):
    unknown = ["unknown-subcommand"]
    code, output, records, state = run_main(
        {"argv": COMMAND, "stdout": "must not escape", "barrier": BARRIER}, unknown
    )
    assert code == adapter.DENIED_EXIT
    assert output.out == ""
    assert output.err == "FE01220_DOCKER_STUB_DENIED\n"
    assert state == {"index": 0}
    assert records == [
        {"decision": "DENY", "index": 0, "argv": unknown, "exit_code": adapter.DENIED_EXIT}
    ]
    boundary.factory.assert_not_called()


@pytest.mark.parametrize("barrier", INVALID_BARRIERS)
def test_main_invalid_barrier_still_fails_closed(run_main, boundary, barrier):
    code, output, records, state = run_main(
        {"argv": COMMAND, "barrier": barrier, "stdout": "must not escape"}
    )
    assert (code, output.out, output.err) == (
        adapter.DENIED_EXIT,
        "",
        "FE01220_DOCKER_STUB_DENIED\n",
    )
    assert state == {"index": 1}  # Existing matched-command indexing is unchanged.
    assert records == [
        {"decision": "STUB", "index": 0, "argv": COMMAND, "exit_code": 0},
        {
            "decision": "BARRIER_FAILURE",
            "index": 0,
            "argv": COMMAND,
            "exit_code": adapter.DENIED_EXIT,
        },
    ]
    boundary.factory.assert_not_called()


@pytest.mark.parametrize(
    "outcome", ["release", "wrong-response", "eof", "connect", "sendall", "recv"]
)
def test_main_barrier_handshake_preserves_event_pid_and_failure(run_main, boundary, outcome):
    if outcome in {"connect", "sendall", "recv"}:
        getattr(boundary.client, outcome).side_effect = OSError("synthetic socket failure")
    elif outcome != "release":
        boundary.client.recv.return_value = b"X" if outcome == "wrong-response" else b""
    code, output, records, state = run_main(
        {"argv": COMMAND, "barrier": BARRIER, "stdout": "released\n", "exit_code": 7}
    )
    assert state == {"index": 1}
    boundary.factory.assert_called_once_with(adapter.socket.AF_UNIX, adapter.socket.SOCK_STREAM)
    expected_calls = [call.connect(BARRIER["socket"])]
    if outcome != "connect":
        event = json.dumps({"event": BARRIER["event"], "pid": os.getpid()}, separators=(",", ":"))
        expected_calls.append(call.sendall(event.encode() + b"\n"))
        if outcome != "sendall":
            expected_calls.append(call.recv(1))
    expected_calls.append(call.close())
    assert boundary.client.mock_calls == expected_calls
    assert records[0] == {"decision": "STUB", "index": 0, "argv": COMMAND, "exit_code": 7}
    if outcome == "release":
        assert (code, output.out, output.err) == (7, "released\n", "")
        assert len(records) == 1
    else:
        assert (code, output.out, output.err) == (
            adapter.DENIED_EXIT,
            "",
            "FE01220_DOCKER_STUB_DENIED\n",
        )
        assert records[1:] == [
            {
                "decision": "BARRIER_FAILURE",
                "index": 0,
                "argv": COMMAND,
                "exit_code": adapter.DENIED_EXIT,
            }
        ]


def test_wait_barrier_none_does_not_open_socket(boundary):
    assert adapter._wait_barrier(None) == (False, "")
    boundary.factory.assert_not_called()
