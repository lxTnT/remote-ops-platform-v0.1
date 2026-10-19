"""Direct lifecycle-caller coverage for the durable service-up seam."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

TOOLS = Path(__file__).parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from runtime_release.operations import (  # noqa: E402
    ActionOutcome,
    ControlObservation,
    _boot_id,
    _child_starttime,
    OperationPlan,
)
from runtime_release.core import ReleaseError  # noqa: E402
from runtime_release.legacy import (  # noqa: E402
    FirstMigration,
    LEGACY_SOURCE,
    MIGRATION_ROLES,
    SupersessionMigration,
    WRITERS as LEGACY_WRITERS,
)
from runtime_release.schema_versions import (  # noqa: E402
    BACKEND_0025,
    BACKEND_0026,
    SOURCE_0025_COMMIT,
)
from runtime_release.schema_transition import SchemaTransition  # noqa: E402
from test_fe013d_correction_receipts import (  # noqa: E402
    RecordedActionAdapter,
    _OffSubprocessAdapter,
    _engine,
    _plan,
    _standin,
)
from test_schema_transition import NativeHarness, transition_case as _transition_case  # noqa: E402


pytestmark = pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "geteuid") or os.geteuid() != 0,
    reason="lifecycle caller coverage requires Linux root",
)


@pytest.fixture
def transition_case(tmp_path, monkeypatch):
    case = _transition_case.__wrapped__(tmp_path, monkeypatch)
    plan = case.context["plan"]
    plan["metadata"]["previous_source_commit"] = SOURCE_0025_COMMIT
    spec = plan["metadata"]["schema_transition"]
    spec["source"]["source_commit"] = SOURCE_0025_COMMIT
    spec["source"]["head"] = BACKEND_0025
    spec["target"]["head"] = BACKEND_0026
    case.old.head = BACKEND_0025
    case.new.head = BACKEND_0026
    state = json.loads(case.state.read_text(encoding="utf-8"))
    state["head"] = BACKEND_0025
    case.state.write_text(json.dumps(state), encoding="utf-8")
    source_commit_file = Path(spec["source"]["root"]) / "SOURCE-COMMIT.txt"
    source_commit_file.write_text(SOURCE_0025_COMMIT + "\n", encoding="utf-8")

    class R1NativeHarness(NativeHarness):
        def snapshot(self):
            value = super().snapshot()
            value["schema"]["head"] = BACKEND_0025
            return value

        def issue_migration(self):
            value = self.data()
            value["ddl"] += 1
            value["head"] = BACKEND_0026
            self.write(value)
            return self.confirm_migration()

        def confirm_migration(self):
            if self.data()["head"] != BACKEND_0026:
                raise RuntimeError("schema target head is not 0026")
            return {"exit": 0, "head": BACKEND_0026}

    monkeypatch.setattr(
        "runtime_release.schema_transition.material_schema",
        lambda _root: (
            SimpleNamespace(layout=SimpleNamespace(source_commit="b" * 40)),
            {"backend": {"heads": [BACKEND_0026]}},
        ),
    )

    def execute(restore_source=False):
        with case.engine._operation_lock() as high:
            return SchemaTransition(case.engine, R1NativeHarness).run(
                case.context, high, restore_source=restore_source
            )

    case.execute = execute
    return case


def _receipt(context: dict[str, object]) -> dict[str, object]:
    receipts = context.get("service_action_receipts")
    assert isinstance(receipts, list) and len(receipts) == 1
    return receipts[0]


def _lost_return_runner(marker: Path):
    def runner(_argv, *, intent_callback, check, **kwargs):
        del check
        read_fd, release_fd = os.pipe()
        source = (
            "import os,sys; fd=int(sys.argv[1]); "
            "token=os.read(fd,1); "
            "raise SystemExit(125) if not token else os.execvpe(sys.argv[2],sys.argv[2:],os.environ)"
        )
        target = [
            sys.executable,
            "-c",
            "from pathlib import Path; Path(__import__('sys').argv[1]).write_text('call'+chr(10))",
            str(marker),
        ]
        process = subprocess.Popen(
            [sys.executable, "-c", source, str(read_fd), *target],
            stdin=kwargs["stdin"],
            stdout=kwargs["stdout"],
            stderr=kwargs["stderr"],
            env=kwargs["env"],
            close_fds=True,
            pass_fds=(read_fd,),
        )
        os.close(read_fd)
        try:
            intent_callback(
                {
                    "pid": process.pid,
                    "pid_starttime": _child_starttime(process.pid),
                    "boot_id": _boot_id(),
                }
            )
            os.write(release_fd, b"release\n")
        finally:
            os.close(release_fd)
        process.communicate()
        raise OSError("simulated lost return")

    return runner


def _configure_schema_target(
    case,
    tmp_path,
    monkeypatch,
    *,
    exit_code: int,
    service_runner=None,
):
    docker, marker = _standin(tmp_path / "docker-standin", exit_code=exit_code)
    producer = _OffSubprocessAdapter(
        root=tmp_path,
        project="synthetic",
        control_script=tmp_path / "unused-control",
        docker=str(docker),
        service_runner=service_runner,
    )
    adapter = RecordedActionAdapter(producer)
    adapter.validate_deployment = lambda _plan, _phase: ActionOutcome(
        "PASS",
        "VERIFIED",
        fields={
            key: True
            for key in (
                "source_verified",
                "images_verified",
                "schema_verified",
                "dependencies_verified",
                "healthy",
            )
        },
    )
    case.engine.target_adapter_factory = lambda _plan: adapter
    monkeypatch.setattr(
        NativeHarness,
        "confirm_off_worker",
        lambda _self: {"worker": "confirmed-off"},
    )
    case.old.observe = lambda: ControlObservation(
        env_enabled=False,
        db_enabled=False,
        worker_state="STOPPED",
        admission=False,
        inflight=False,
    )
    state = json.loads(case.state.read_text(encoding="utf-8"))
    state["up"] = True
    case.state.write_text(json.dumps(state), encoding="utf-8")
    return case, marker


def test_schema_target_up_uses_real_service_up_hook(transition_case, tmp_path, monkeypatch):
    case, marker = _configure_schema_target(
        case=transition_case,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        exit_code=0,
    )

    case.execute()

    spec = case.context["plan"]["metadata"]["schema_transition"]
    assert (spec["source"]["head"], spec["target"]["head"]) == (
        BACKEND_0025,
        BACKEND_0026,
    )
    assert spec["source"]["source_commit"] == SOURCE_0025_COMMIT
    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    receipt = _receipt(case.context)
    assert receipt["status"] == "PASS"
    assert case.engine.service_receipt_evidence(case.context["operation_id"]) is True


def test_schema_target_up_nonzero_is_issued_once_without_replay(
    transition_case, tmp_path, monkeypatch
):
    case, marker = _configure_schema_target(
        case=transition_case,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        exit_code=7,
    )
    first = case.execute()
    second = case.execute()
    assert first.status == "UNKNOWN" and second.status == "COMPLETE"
    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert case.engine.service_receipt_evidence(case.context["operation_id"]) is True


def test_schema_target_up_lost_return_is_issued_once_without_replay(
    transition_case, tmp_path, monkeypatch
):
    marker = tmp_path / "lost-return.calls"
    case, _unused = _configure_schema_target(
        case=transition_case,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        exit_code=0,
        service_runner=_lost_return_runner(marker),
    )
    case.execute()
    case.execute()
    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert case.engine.service_receipt_evidence(case.context["operation_id"]) is False


def test_supersession_start_writers_uses_real_service_up_hook(tmp_path):
    docker, marker = _standin(tmp_path / "docker-standin")
    engine = _engine(tmp_path, docker=docker)
    engine.adapter.validate_deployment = lambda _plan, _phase: ActionOutcome(
        "PASS",
        "VERIFIED",
        fields={
            key: True
            for key in (
                "source_verified",
                "images_verified",
                "schema_verified",
                "dependencies_verified",
                "healthy",
            )
        },
    )
    plan = _plan(
        engine,
        services=tuple(LEGACY_WRITERS),
        metadata={"target_env_sha256": "e" * 64, "target_compose_sha256": "f" * 64},
    )
    context = engine._initial_context(plan)
    context.update(
        supersession_phase="WRITERS_REPLACED",
        supersession_effects={},
        writers_replaced_receipt={"confirmed": True},
    )

    class External:
        def assert_replaced_writers(self, _receipt):
            return None

        def confirm_writers(self, _intent):
            return {"writers_confirmed": True}

    migration = SupersessionMigration(engine, {}, {})
    migration._maintenance_window = lambda _plan: True
    with engine._operation_lock() as high:
        engine._write_journal(context)
        migration._start_writers(context, high, External(), plan)

    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert engine.service_receipt_evidence(plan.operation_id) is True


def test_supersession_nonzero_writer_effect_is_issued_once_without_replay(tmp_path):
    docker, marker = _standin(tmp_path / "docker-standin", exit_code=7)
    engine = _engine(tmp_path, docker=docker)
    plan = _plan(
        engine,
        services=tuple(LEGACY_WRITERS),
        metadata={"target_env_sha256": "e" * 64, "target_compose_sha256": "f" * 64},
    )
    context = engine._initial_context(plan)
    context.update(
        supersession_phase="WRITERS_REPLACED",
        supersession_effects={},
        writers_replaced_receipt={"confirmed": True},
    )

    class External:
        def assert_replaced_writers(self, _receipt):
            return None

        def confirm_writers(self, _intent):
            return None

    migration = SupersessionMigration(engine, {}, {})
    migration._maintenance_window = lambda _plan: True
    with engine._operation_lock() as high:
        engine._write_journal(context)
        for _ in range(2):
            with pytest.raises(ReleaseError, match="SUPERSESSION_EXTERNAL_EFFECT_UNKNOWN"):
                migration._start_writers(context, high, External(), plan)

    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert engine.service_receipt_evidence(plan.operation_id) is True


def test_supersession_lost_return_is_issued_once_without_replay(tmp_path):
    marker = tmp_path / "lost-return.calls"
    engine = _engine(
        tmp_path,
        docker=tmp_path / "unused",
        service_runner=_lost_return_runner(marker),
    )
    plan = _plan(
        engine,
        services=tuple(LEGACY_WRITERS),
        metadata={"target_env_sha256": "e" * 64, "target_compose_sha256": "f" * 64},
    )
    context = engine._initial_context(plan)
    context.update(
        supersession_phase="WRITERS_REPLACED",
        supersession_effects={},
        writers_replaced_receipt={"confirmed": True},
    )

    class External:
        def assert_replaced_writers(self, _receipt):
            return None

        def confirm_writers(self, _intent):
            return None

    migration = SupersessionMigration(engine, {}, {})
    migration._maintenance_window = lambda _plan: True
    with engine._operation_lock() as high:
        engine._write_journal(context)
        for _ in range(2):
            with pytest.raises(ReleaseError, match="SUPERSESSION_EXTERNAL_EFFECT_UNKNOWN"):
                migration._start_writers(context, high, External(), plan)

    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert engine.service_receipt_evidence(plan.operation_id) is False


def test_first_migration_start_writers_uses_real_service_up_hook(tmp_path):
    docker, marker = _standin(tmp_path / "docker-standin")
    engine = _engine(tmp_path, docker=docker)
    engine.adapter.validate_deployment = lambda _plan, _phase: ActionOutcome(
        "PASS",
        "VERIFIED",
        fields={
            key: True
            for key in (
                "source_verified",
                "images_verified",
                "schema_verified",
                "dependencies_verified",
                "healthy",
            )
        },
    )
    plan = OperationPlan(
        operation_id=str(uuid4()),
        kind="deploy",
        environment="synthetic",
        project="synthetic",
        target_revision="target",
        version_root=str(tmp_path / "version"),
        source_commit="b" * 40,
        services=tuple(MIGRATION_ROLES),
        need_drain=("pve",),
        final_state="preserve",
        metadata={
            "previous_source_commit": LEGACY_SOURCE,
            "target_env_sha256": "e" * 64,
            "target_compose_sha256": "f" * 64,
        },
    )
    context = engine._initial_context(plan)
    context.update(
        migration_phase="WORKER_STAGED",
        admission_before=False,
        migration_baseline={"objects": {"proxmox-refresh-worker": {}}},
        data_receipt={"data": "synthetic"},
        worker_staged_receipt={"staged": True},
        migration_effects={},
    )

    class External:
        def assert_data(self, _receipt):
            return None

        def assert_staged_worker(self, _receipt, _low):
            return None

        def assert_writers_stopped(self, _baseline):
            return None

        def confirm_writers(self, _intent):
            return {"writers_confirmed": True}

        def confirm_control(self, _enabled):
            return {"control": "confirmed"}

        def final_worker(self, _receipt, _admission):
            return {"worker": "final"}

        def assert_final_worker(self, _receipt, _admission):
            return None

    migration = FirstMigration(engine)
    migration._external = lambda _plan: External()
    engine._context_plan = lambda _context: plan
    engine._complete_effects = lambda _context, _plan: True
    engine._publish_active = lambda _context, **_kwargs: _context.update(active_published=True)
    engine._publish_revision = lambda _context, **_kwargs: None

    import runtime_release.legacy as legacy

    original_assert_files = legacy.assert_migration_files
    legacy.assert_migration_files = lambda *_args, **_kwargs: None
    try:
        with engine._operation_lock() as high:
            engine._write_journal(context)
            migration.run(context, high)
    finally:
        legacy.assert_migration_files = original_assert_files

    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert engine.service_receipt_evidence(plan.operation_id) is True


def test_first_migration_nonzero_writer_effect_is_issued_once_without_replay(tmp_path):
    docker, marker = _standin(tmp_path / "docker-standin", exit_code=7)
    engine = _engine(tmp_path, docker=docker)
    plan = OperationPlan(
        operation_id=str(uuid4()),
        kind="deploy",
        environment="synthetic",
        project="synthetic",
        target_revision="target",
        version_root=str(tmp_path / "version"),
        source_commit="b" * 40,
        services=tuple(MIGRATION_ROLES),
        need_drain=("pve",),
        final_state="preserve",
        metadata={
            "previous_source_commit": LEGACY_SOURCE,
            "target_env_sha256": "e" * 64,
            "target_compose_sha256": "f" * 64,
        },
    )
    context = engine._initial_context(plan)
    context.update(
        migration_phase="WORKER_STAGED",
        admission_before=False,
        migration_baseline={"objects": {"proxmox-refresh-worker": {}}},
        data_receipt={"data": "synthetic"},
        worker_staged_receipt={"staged": True},
        migration_effects={},
    )

    class External:
        def assert_data(self, _receipt):
            return None

        def assert_staged_worker(self, _receipt, _low):
            return None

        def assert_writers_stopped(self, _baseline):
            return None

        def confirm_writers(self, _intent):
            return None

    migration = FirstMigration(engine)
    migration._external = lambda _plan: External()
    engine._context_plan = lambda _context: plan

    import runtime_release.legacy as legacy

    original_assert_files = legacy.assert_migration_files
    legacy.assert_migration_files = lambda *_args, **_kwargs: None
    try:
        with engine._operation_lock() as high:
            engine._write_journal(context)
            migration.run(context, high)
            migration.run(context, high)
    finally:
        legacy.assert_migration_files = original_assert_files

    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert engine.service_receipt_evidence(plan.operation_id) is True


def test_first_migration_lost_return_is_issued_once_without_replay(tmp_path):
    marker = tmp_path / "lost-return.calls"
    engine = _engine(
        tmp_path,
        docker=tmp_path / "unused",
        service_runner=_lost_return_runner(marker),
    )
    plan = OperationPlan(
        operation_id=str(uuid4()),
        kind="deploy",
        environment="synthetic",
        project="synthetic",
        target_revision="target",
        version_root=str(tmp_path / "version"),
        source_commit="b" * 40,
        services=tuple(MIGRATION_ROLES),
        need_drain=("pve",),
        final_state="preserve",
        metadata={
            "previous_source_commit": LEGACY_SOURCE,
            "target_env_sha256": "e" * 64,
            "target_compose_sha256": "f" * 64,
        },
    )
    context = engine._initial_context(plan)
    context.update(
        migration_phase="WORKER_STAGED",
        admission_before=False,
        migration_baseline={"objects": {"proxmox-refresh-worker": {}}},
        data_receipt={"data": "synthetic"},
        worker_staged_receipt={"staged": True},
        migration_effects={},
    )

    class External:
        def assert_data(self, _receipt):
            return None

        def assert_staged_worker(self, _receipt, _low):
            return None

        def assert_writers_stopped(self, _baseline):
            return None

        def confirm_writers(self, _intent):
            return None

    migration = FirstMigration(engine)
    migration._external = lambda _plan: External()
    engine._context_plan = lambda _context: plan
    import runtime_release.legacy as legacy

    original_assert_files = legacy.assert_migration_files
    legacy.assert_migration_files = lambda *_args, **_kwargs: None
    try:
        with engine._operation_lock() as high:
            engine._write_journal(context)
            migration.run(context, high)
            migration.run(context, high)
    finally:
        legacy.assert_migration_files = original_assert_files

    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert engine.service_receipt_evidence(plan.operation_id) is False


def test_ordinary_engine_config_remains_the_control_case(tmp_path):
    docker, marker = _standin(tmp_path / "docker-standin")
    engine = _engine(tmp_path, docker=docker)
    plan = _plan(engine, services=("api",))
    result = engine.apply(plan)
    assert result.status == "COMMITTED"
    assert marker.read_text(encoding="utf-8").splitlines() == ["call"]
    assert engine.service_receipt_evidence(plan.operation_id) is True
