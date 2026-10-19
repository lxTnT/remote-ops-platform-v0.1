"""Original DB receipt adoption; CLI/Java boundaries are explicit synthetic seams."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from uuid import uuid4

import pytest

from runtime_release.core import sha256
from runtime_release.onboarding import (
    ExecutionContext, JobStore, OnboardingEffectUnknown, ProductionOnboardingAdapter,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="original PID/start receipt requires Linux")


def _case(tmp_path: Path):
    operation_id, result_id, formal_id, source_marker = (str(uuid4()) for _ in range(4))
    store = JobStore(tmp_path / "jobs", require_root=False)
    store.create_or_replay(operation_id, {"hostname": "synthetic.invalid", "port": 3389, "username": "synthetic", "password": "synthetic-only", "domain": None})
    candidate = tmp_path / "jobs" / operation_id / "connection_catalog"
    candidate.write_bytes(b"synthetic candidate\n")
    target = {"provider": "primary", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "connection_id": "original-cid", "certificate_policy": "STRICT"}
    store.update_job(operation_id, status="NEEDS_ATTENTION", stage="NEEDS_ATTENTION", host_phase="active", generation=7, mode="CREATE", active_formal_operation_id=formal_id, formal_plan_sha256="a" * 64, candidate_catalog=str(candidate), connection_id=target["connection_id"], source_version_marker=source_marker, new_declarations=[target], shadow_declarations=[target], active_declarations=[target], old_declarations=[])
    context = ExecutionContext(store, operation_id)
    context.intent(stage="ACTIVATING", argv=["config", "active"], effect="config-child")
    context.result(stage="ACTIVATING", result={"formal_operation_id": formal_id}, stdout=b"original-out", stderr=b"original-err")
    response = {
        "operation": {"id": operation_id, "status": "REGISTERING", "stage": "REGISTERED", "result_instance_id": result_id},
        "generation": 7,
        "fence": {"holder_operation_id": operation_id, "generation": 7, "phase": "REGISTERING"},
        "registration_result": {"source": "DB_REGISTRATION_RESULT_V1", "operation_id": operation_id, "result_instance_id": result_id, "proxmox_node": target["proxmox_node"], "proxmox_vm_id": target["proxmox_vm_id"], "connection_id": target["connection_id"], "source_version_marker": source_marker},
    }
    actions = []

    class Cli:
        def argv(self, action, received_id):
            return ["synthetic-fixed", action, received_id]

        def invoke(self, action, received_id, payload):
            assert received_id == operation_id
            actions.append(action)
            if action == "inspect":
                return copy.deepcopy(response)
            if action == "end-maintenance":
                assert payload == {"generation": 7, "result_instance_id": result_id}
                return {"operation": {"id": operation_id, "status": "COMPLETED", "stage": "COMPLETED", "result_instance_id": result_id}, "generation": 7, "credentials_released": True}
            raise AssertionError("registered receipt must not issue " + action)

    class Workflow:
        def current_config_evidence(self, *args, **kwargs):
            return True

        def root_role_evidence(self, *args, **kwargs):
            return True

        def confirm(self, **kwargs):
            raise AssertionError("already registered: no config confirm")

    class Reader:
        def loaded_catalog(self):
            return sha256(candidate.read_bytes()), {"consumer": "synthetic-java"}

    adapter = ProductionOnboardingAdapter.__new__(ProductionOnboardingAdapter)
    adapter.cli, adapter.config_workflow, adapter.reader = Cli(), Workflow(), Reader()
    return adapter, store, context, response, actions


def test_lost_registered_ack_claims_original_result_before_any_authorized_tail(tmp_path):
    adapter, store, context, response, actions = _case(tmp_path)
    job = store.load_job(context.operation_id)
    assert job.get("result_instance_id") is None and job.get("registered_generation") is None
    result = adapter.confirm(job, {}, context)
    assert result.status == "PASS" and result.clear_credentials is True
    assert actions == ["inspect", "end-maintenance"]
    claimed = store.load_job(context.operation_id)
    assert claimed["result_instance_id"] == response["operation"]["result_instance_id"]
    assert claimed["registered_generation"] == 7


@pytest.mark.parametrize("drift", ["result", "holder", "generation", "target", "source", "stage", "missing-witness", "missing-original-raw"])
def test_registration_claim_rejects_wrong_original_witness_before_any_tail(tmp_path, drift):
    adapter, store, context, response, actions = _case(tmp_path)
    if drift == "result":
        response["registration_result"]["result_instance_id"] = str(uuid4())
    elif drift == "holder":
        response["fence"]["holder_operation_id"] = str(uuid4())
    elif drift == "generation":
        response["generation"] = response["fence"]["generation"] = 8
    elif drift == "target":
        response["registration_result"]["proxmox_vm_id"] = 902
    elif drift == "source":
        response["registration_result"]["source_version_marker"] = str(uuid4())
    elif drift == "stage":
        response["operation"]["stage"] = "VERIFYING_JAVA"
    elif drift == "missing-witness":
        response.pop("registration_result")
    else:
        next((tmp_path / "jobs").glob("*/raw/*/out.bin")).unlink()
    with pytest.raises(OnboardingEffectUnknown):
        adapter.confirm(store.load_job(context.operation_id), {}, context)
    assert actions == ["inspect"]
    assert store.load_job(context.operation_id).get("result_instance_id") is None


def test_completed_db_receipt_does_not_end_a_different_new_holder(tmp_path):
    adapter, store, context, response, actions = _case(tmp_path)
    response["operation"].update(status="COMPLETED", stage="COMPLETED")
    response["generation"] = response["fence"]["generation"] = 9
    response["fence"]["holder_operation_id"] = str(uuid4())
    response["fence"]["phase"] = "APPLYING"
    before = copy.deepcopy(response["fence"])
    result = adapter.confirm(store.load_job(context.operation_id), {}, context)
    assert result.status == "PASS" and actions == ["inspect"]
    assert response["fence"] == before
