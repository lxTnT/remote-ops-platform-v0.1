"""Socket-level confirm recovery against the production host adapter boundary."""

from __future__ import annotations

import os
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from runtime_release.core import sha256
from runtime_release.onboarding import (
    ExecutionContext,
    OnboardingHostService,
    OnboardingSocketClient,
    OnboardingStage,
    ProductionOnboardingAdapter,
    ProcPeerIdentityVerifier,
    _proc_identity,
)


pytestmark = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() != 0,
    reason="socket confirm recovery requires Linux SO_PEERCRED",
)


def test_socket_confirm_active_phase_uses_original_child_and_safe_tail(tmp_path: Path):
    operation_id = str(uuid4())
    formal_id = str(uuid4())
    result_instance_id = str(uuid4())
    source_marker = str(uuid4())
    registration_result = {
        "source": "DB_REGISTRATION_RESULT_V1",
        "operation_id": operation_id,
        "result_instance_id": result_instance_id,
        "proxmox_node": "synthetic-node",
        "proxmox_vm_id": 901,
        "connection_id": "new",
        "source_version_marker": source_marker,
    }
    candidate = tmp_path / "jobs" / operation_id / "candidate" / "connection_catalog"
    store_root = tmp_path / "jobs"

    from runtime_release.onboarding import JobStore

    store = JobStore(store_root, require_root=False)
    credentials = {
        "hostname": "synthetic.invalid",
        "port": 3389,
        "username": "synthetic",
        "password": "synthetic-secret",
        "domain": None,
    }
    store.create_or_replay(operation_id, credentials)
    candidate.parent.mkdir(mode=0o700, parents=True)
    candidate.write_bytes(b"candidate\n")
    active_output = candidate.parent.parent / "active-values.json"
    active_output.write_text(json.dumps({"APP_REGISTRATION_SOURCE_JSON": json.dumps({
        "source_version_marker": source_marker,
    })}), encoding="utf-8")
    store.update_job(
        operation_id,
        status="NEEDS_ATTENTION",
        stage=OnboardingStage.REGISTERING.value,
        host_phase="active",
        generation=1,
        mode="CREATE",
        formal_operation_id=formal_id,
        active_formal_operation_id=formal_id,
        active_output_path=str(active_output),
        source_version_marker=source_marker,
        formal_plan_sha256="a" * 64,
        catalog_base_path=str(candidate),
        catalog_base_sha256=sha256(candidate.read_bytes()),
        candidate_catalog=str(candidate),
        connection_id="new",
        old_declarations=[],
        new_declarations=[{"provider": "primary", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "connection_id": "new", "certificate_policy": "STRICT"}],
        shadow_declarations=[{"provider": "primary", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "connection_id": "new", "certificate_policy": "STRICT"}],
        active_declarations=[{"provider": "primary", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "connection_id": "new", "certificate_policy": "STRICT"}],
    )

    class Reader:
        def loaded_catalog(self):
            return sha256(candidate.read_bytes()), {"id": "java"}

    class Workflow:
        def __init__(self):
            self.confirmed: list[str] = []

        def current_config_evidence(self, *args, **kwargs):
            return True

        def root_role_evidence(self, *args, **kwargs):
            return True

        def confirm(self, *, operation_id, generation, effect_proof=None):
            assert generation == 1 and all(
                effect_proof.get(key) is True
                for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")
            )
            self.confirmed.append(operation_id)
            return {"status": "COMMITTED", "formal_operation_id": operation_id}

    workflow = Workflow()
    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.runtime_root = tmp_path
    adapter.environment = "synthetic"
    adapter.source_commit = "a" * 40
    adapter.catalog_path = candidate
    adapter.reader = Reader()
    adapter.config_workflow = workflow

    class Cli:
        def __init__(self):
            self.actions: list[str] = []

        def argv(self, action, received_id):
            return ["fixed", action, received_id]

        def invoke(self, action, received_id, payload):
            self.actions.append(action)
            if action == "inspect":
                proof = adapter._root_inspect_payload(
                    store.load_job(received_id),
                    1,
                    effect_phase="active",
                )
                return {
                    "operation": {"id": received_id, "status": "REGISTERING", "stage": "VERIFYING_JAVA"},
                    "generation": 1,
                    "fence": {"generation": 1},
                    **{key: proof[key] for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")},
                }
            if action == "report":
                return {"operation": {"id": received_id, "status": payload.get("status")}}
            if action == "complete":
                return {"operation": {"id": received_id, "status": "REGISTERING", "stage": "REGISTERED", "result_instance_id": result_instance_id}, "generation": 1, "fence": {"generation": 1}, "registration_result": registration_result}
            if action == "end-maintenance":
                return {"operation": {"id": received_id, "status": "COMPLETED", "stage": "COMPLETED", "result_instance_id": result_instance_id}, "generation": 1, "fence": {"generation": 1}, "registration_result": registration_result, "credentials_released": True}
            raise AssertionError(action)

    cli = Cli()
    adapter.cli = cli
    context = ExecutionContext(store, operation_id)
    context.intent(stage=OnboardingStage.VERIFYING_JAVA.value, argv=["config", "child"], effect="config-child")
    context.result(stage=OnboardingStage.VERIFYING_JAVA.value, result={"formal_operation_id": formal_id})
    service = OnboardingHostService(
        socket_path=tmp_path / "socket" / "control.sock",
        job_root=store_root,
        adapter=adapter,
        peer_verifier=ProcPeerIdentityVerifier(lambda: _proc_identity(os.getpid())),
        require_root=False,
        poll_interval=0.02,
    )
    service.start()
    try:
        response = OnboardingSocketClient(service.socket_path).request(
            {"version": 1, "action": "confirm", "operation_id": operation_id}
        )
        assert response["status"] == "QUEUED"
        deadline = time.monotonic() + 3
        status = {}
        while time.monotonic() < deadline:
            status = OnboardingSocketClient(service.socket_path).request(
                {"version": 1, "action": "status", "operation_id": operation_id}
            )
            if status.get("status") == "COMPLETED":
                break
            time.sleep(0.02)
        assert status.get("status") == "COMPLETED"
        assert workflow.confirmed == [formal_id]
        assert cli.actions[0] == "inspect" and cli.actions.count("inspect") == 3
        assert cli.actions.index("report") < cli.actions.index("complete")
        assert cli.actions.count("complete") == cli.actions.count("end-maintenance") == 1
        assert "authorize" not in cli.actions and "begin-maintenance" not in cli.actions
    finally:
        service.stop()


def test_registered_revocation_tail_skips_report_and_complete(tmp_path: Path):
    operation_id = str(uuid4())
    formal_id = str(uuid4())
    result_instance_id = str(uuid4())
    source_marker = str(uuid4())
    registration_result = {
        "source": "DB_REGISTRATION_RESULT_V1",
        "operation_id": operation_id,
        "result_instance_id": result_instance_id,
        "proxmox_node": "synthetic-node",
        "proxmox_vm_id": 901,
        "connection_id": "new",
        "source_version_marker": source_marker,
    }
    from runtime_release.onboarding import JobStore

    store = JobStore(tmp_path / "jobs", require_root=False)
    store.create_or_replay(
        operation_id,
        {"hostname": "synthetic.invalid", "port": 3389, "username": "synthetic", "password": "synthetic-secret", "domain": None},
    )
    candidate = tmp_path / "jobs" / operation_id / "candidate.properties"
    candidate.write_bytes(b"candidate\n")
    store.update_job(
        operation_id,
        status="NEEDS_ATTENTION",
        stage=OnboardingStage.ENDING_MAINTENANCE.value,
        host_phase="active",
        generation=4,
        mode="CREATE",
        formal_operation_id=formal_id,
        active_formal_operation_id=formal_id,
        formal_plan_sha256="a" * 64,
        registered_generation=4,
        result_instance_id=result_instance_id,
        source_version_marker=source_marker,
        catalog_base_path=str(candidate),
        catalog_base_sha256=sha256(candidate.read_bytes()),
        candidate_catalog=str(candidate),
        connection_id="new",
        old_declarations=[],
        new_declarations=[{"provider": "primary", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "connection_id": "new", "certificate_policy": "STRICT"}],
        shadow_declarations=[{"provider": "primary", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "connection_id": "new", "certificate_policy": "STRICT"}],
        active_declarations=[{"provider": "primary", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "connection_id": "new", "certificate_policy": "STRICT"}],
    )

    class Workflow:
        def current_config_evidence(self, *args, **kwargs):
            return True

        def root_role_evidence(self, *args, **kwargs):
            return True

        def confirm(self, **kwargs):
            return {"status": "COMMITTED"}

    class Reader:
        def loaded_catalog(self):
            return sha256(candidate.read_bytes()), {"id": "java"}

    class Cli:
        def __init__(self):
            self.actions = []

        def argv(self, action, received_id):
            return ["fixed", action, received_id]

        def invoke(self, action, received_id, payload):
            self.actions.append(action)
            if action == "inspect":
                proof = adapter._root_inspect_payload(
                    store.load_job(received_id),
                    4,
                    effect_phase="active",
                )
                return {
                    "operation": {"id": received_id, "status": "REGISTERING", "stage": "REGISTERED", "result_instance_id": result_instance_id},
                    "generation": 4,
                    "fence": {"holder_operation_id": received_id, "generation": 4, "phase": "REGISTERING"},
                    "registration_result": registration_result,
                    **{key: proof[key] for key in ("caller_ended", "roles_verified", "current_verified", "effects_verified")},
                }
            if action == "end-maintenance":
                return {"operation": {"id": received_id, "status": "COMPLETED", "stage": "COMPLETED", "result_instance_id": result_instance_id}, "generation": 4, "fence": {"generation": 4}, "registration_result": registration_result, "credentials_released": True}
            raise AssertionError(f"unexpected action: {action}")

    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.runtime_root = tmp_path
    adapter.environment = "synthetic"
    adapter.source_commit = "a" * 40
    adapter.catalog_path = candidate
    adapter.reader = Reader()
    adapter.config_workflow = Workflow()
    adapter.cli = Cli()
    context = ExecutionContext(store, operation_id)
    context.intent(stage=OnboardingStage.VERIFYING_JAVA.value, argv=["config", "registered"], effect="registered-proof")
    context.result(stage=OnboardingStage.VERIFYING_JAVA.value, result={"formal_operation_id": formal_id})
    result = adapter.confirm(store.load_job(operation_id), {}, context)
    assert result.status == "PASS"
    assert adapter.cli.actions == ["inspect", "end-maintenance"]
