"""Focused F5/F6 producer receipt and lifecycle checks."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.operations import (  # noqa: E402
    ControlObservation,
    OperationEngine,
    SubprocessActionAdapter,
    _boot_id,
    _child_starttime,
)


pytestmark = pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "geteuid") or os.geteuid() != 0,
    reason="F5/F6 producer lifecycle evidence requires Linux root",
)


SOURCE = "a" * 40


class RecordedActionAdapter:
    """Small forwarding seam for vertical tests using a real producer."""

    requires_service_receipt = True

    def __init__(self, producer: SubprocessActionAdapter):
        self.producer = producer
        self.service_receipt_adapter = producer
        self.calls: list[str] = []

    @property
    def service_intent_hook(self):
        return self.producer.service_intent_hook

    @service_intent_hook.setter
    def service_intent_hook(self, value):
        self.producer.service_intent_hook = value

    @property
    def last_service_receipt(self):
        return self.producer.last_service_receipt

    def observe(self):
        return self.producer.observe()

    def read_admission(self):
        return False

    def disable(self, *, reason, **kwargs):
        self.calls.append("disable")
        return self.producer.disable(reason=reason, **kwargs)

    def enable(self, *, reason, **kwargs):
        self.calls.append("enable")
        return self.producer.enable(reason=reason, **kwargs)

    def up(self, services, *, root, project, force_recreate=False):
        self.calls.append("up")
        return self.producer.up(
            services,
            root=root,
            project=project,
            force_recreate=force_recreate,
        )

    def config_worker_snapshot(self, plan, low):
        return self.producer.config_worker_snapshot(plan, low)

    def stage_config_worker(self, plan, intent, low):
        return self.producer.stage_config_worker(plan, intent, low)

    def validate_deployment(self, plan, phase):
        return self.producer.validate_deployment(plan, phase)


class _OffSubprocessAdapter(SubprocessActionAdapter):
    def observe(self):
        return ControlObservation(
            env_enabled=False,
            db_enabled=False,
            worker_state="STOPPED",
            admission=False,
            inflight=False,
        )

    def read_admission(self):
        return False


def _standin(path: Path, *, exit_code: int = 0) -> tuple[Path, Path]:
    marker = path.with_suffix(".calls")
    path.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' call >> {marker!s}\n"
        "printf '%s\\n' synthetic-stdout\n"
        "printf '%s\\n' synthetic-stderr >&2\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return path, marker


def _engine(tmp_path: Path, *, docker: Path, service_runner=None) -> OperationEngine:
    producer = _OffSubprocessAdapter(
        root=tmp_path,
        project="synthetic",
        control_script=tmp_path / "unused-control",
        docker=str(docker),
        service_runner=service_runner,
    )
    adapter = RecordedActionAdapter(producer)
    return OperationEngine(
        root=tmp_path,
        environment="synthetic",
        project="synthetic",
        adapter=adapter,
        journal_dir=tmp_path / "journal",
        high_lock_path=tmp_path / "high.lock",
        control_lock_path=tmp_path / "control.lock",
    )


def _plan(engine: OperationEngine, *, services: tuple[str, ...] = ("api",), metadata=None):
    return engine.plan_config(
        target_revision=f"r-{uuid4().hex}",
        version_root=str(engine.root / "version"),
        source_commit=SOURCE,
        services=services,
        metadata=metadata,
    )


def _journal(engine: OperationEngine, operation_id: str) -> dict[str, object]:
    return engine._read_journal(engine._journal_path(operation_id))


def test_real_gated_runner_persists_complete_untruncated_receipt(tmp_path: Path):
    docker, marker = _standin(tmp_path / "docker-standin")
    docker.write_text(
        "#!" + str(Path(sys.executable).resolve()) + "\nimport sys\nfrom pathlib import Path\n"
        + "Path(" + repr(str(marker)) + ").write_text('call'+chr(10))\n"
        + "sys.stdout.buffer.write(b'A' * (2 * 1024 * 1024 + 13))\n"
        + "sys.stderr.buffer.write(b'B' * (2 * 1024 * 1024 + 17))\n",
        encoding="utf-8",
    )
    engine = _engine(tmp_path, docker=docker)
    plan = _plan(engine)
    result = engine.apply(plan)

    assert result.status == "COMMITTED"
    context = _journal(engine, plan.operation_id)
    intents = context["service_action_intents"]
    receipts = context["service_action_receipts"]
    assert len(intents) == len(receipts) == 1
    assert engine.service_receipt_evidence(plan.operation_id) is True
    receipt = receipts[0]
    assert receipt["operation_id"] == plan.operation_id
    assert receipt["plan_sha256"]
    assert receipt["status"] == "PASS"
    assert receipt["exit"] == 0
    assert receipt["pid_starttime"] and receipt["boot_id"]
    assert Path(receipt["stdout_path"]).read_bytes() == b"A" * (2 * 1024 * 1024 + 13)
    assert Path(receipt["stderr_path"]).read_bytes() == b"B" * (2 * 1024 * 1024 + 17)
    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]


def test_nonzero_external_action_is_unknown_and_not_replayed(tmp_path: Path):
    docker, marker = _standin(tmp_path / "docker-standin", exit_code=7)
    engine = _engine(tmp_path, docker=docker)
    plan = _plan(engine)
    result = engine.apply(plan)

    assert result.status == "UNKNOWN"
    assert result.detail == "SERVICE_ACTION_UNKNOWN"
    # The action remains UNKNOWN, while the producer receipt is structurally
    # complete and lifecycle-closed so host role/Java/current evidence may
    # decide whether the effect can be safely adopted.
    assert engine.service_receipt_evidence(plan.operation_id) is True
    projection = engine.service_receipt_projection(plan.operation_id)
    assert projection["valid"] is True and projection["caller_ended"] is True
    assert len(projection["receipts"]) == 1
    assert projection["receipts"][0]["action_status"] == "UNKNOWN"
    assert projection["receipts"][0]["exit"] == 7
    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    resumed = engine.resume(plan.operation_id)
    assert resumed.status == "UNKNOWN"
    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]


def test_same_phase_up_calls_append_distinct_receipts(tmp_path: Path):
    docker, marker = _standin(tmp_path / "docker-standin")
    engine = _engine(
        tmp_path,
        docker=docker,
    )
    plan = _plan(
        engine,
        services=("api", "guacamole"),
        metadata={"secret_recreate_services": ["guacamole"]},
    )
    result = engine.apply(plan)

    assert result.status == "COMMITTED"
    context = _journal(engine, plan.operation_id)
    receipts = context["service_action_receipts"]
    assert len(receipts) == 2
    assert len({item["call_id"] for item in receipts}) == 2
    assert len({Path(item["stdout_path"]).parent for item in receipts}) == 2
    assert engine.service_receipt_evidence(plan.operation_id) is True
    assert marker.read_text(encoding="utf-8").splitlines() == ["call", "call"]


def test_missing_or_tampered_raw_receipt_fails_closed(tmp_path: Path):
    docker, _marker = _standin(tmp_path / "docker-standin")
    engine = _engine(tmp_path, docker=docker)
    plan = _plan(engine)
    assert engine.apply(plan).status == "COMMITTED"
    receipt = _journal(engine, plan.operation_id)["service_action_receipts"][0]
    stdout = Path(receipt["stdout_path"])
    original = stdout.read_bytes()
    stdout.unlink()
    assert engine.service_receipt_evidence(plan.operation_id) is False
    stdout.write_bytes(original + b"tampered")
    assert engine.service_receipt_evidence(plan.operation_id) is False

def test_live_child_identity_keeps_evidence_false_until_process_ends(tmp_path: Path):
    child: subprocess.Popen[bytes] | None = None

    def runner(argv, *, intent_callback, check, **kwargs):
        del argv, check
        nonlocal child
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdin=kwargs["stdin"],
            stdout=kwargs["stdout"],
            stderr=kwargs["stderr"],
            env=kwargs["env"],
        )
        pid = child.pid
        intent_callback(
            {
                "pid": pid,
                "pid_starttime": _child_starttime(pid),
                "boot_id": _boot_id(),
                "started_monotonic_ns": time.monotonic_ns(),
            }
        )
        return SimpleNamespace(
            returncode=0,
            stdout=b"live-stdout\n",
            stderr=b"",
        )

    try:
        engine = _engine(tmp_path, docker=tmp_path / "unused", service_runner=runner)
        plan = _plan(engine)
        assert engine.apply(plan).status == "COMMITTED"
        assert engine.service_receipt_evidence(plan.operation_id) is False
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()


def test_receipt_plan_binding_rejects_journal_plan_drift(tmp_path: Path):
    docker, _marker = _standin(tmp_path / "docker-standin")
    engine = _engine(tmp_path, docker=docker)
    plan = _plan(engine)
    assert engine.apply(plan).status == "COMMITTED"
    with engine._operation_lock():
        context = _journal(engine, plan.operation_id)
        context["plan"]["target_revision"] = "drifted"
        engine._write_journal(context)
    assert engine.service_receipt_evidence(plan.operation_id) is False
