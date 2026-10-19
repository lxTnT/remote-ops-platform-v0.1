"""Database authority checks for lost-ACK registered-result adoption."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import ResourceOnboardingOperation, ResourceOnboardingStage, User, UserRole, WorkspaceInstance
from app.workspaces.onboarding import begin_maintenance, complete_registration, end_maintenance, registration_result_projection
from app.workspaces.onboarding import submit_credentials
from app.workspaces.onboarding_rpc import OnboardingRpcError
from test_fe013d_onboarding import onboarding_db, _create  # noqa: F401


def _registered(session, user_id, pool_id):
    operation = _create(session, user_id, pool_id)
    operation.credentials_received = True
    session.commit()
    operation, fence = begin_maintenance(session, operation_id=operation.id)
    assert registration_result_projection(session, operation, fence) == {}
    return complete_registration(session, operation_id=operation.id, generation=fence.generation, result={
        "connection_id": operation.connection_id,
        "source_version_marker": "11111111-2222-4333-8444-555555555555",
        "vm_name": "Committed before ACK VM",
    })


@pytest.mark.parametrize("drift", ["result-target", "holder", "wrong-claimed-result", "not-registered"])
def test_db_registered_receipt_rejects_wrong_result_or_holder(onboarding_db, drift):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation, fence = _registered(session, user_id, pool_id)
        instance = session.get(WorkspaceInstance, operation.result_instance_id)
        if drift == "result-target":
            instance.proxmox_vm_id += 1
        elif drift == "holder":
            fence.holder_operation_id = None
        elif drift == "not-registered":
            operation.stage = ResourceOnboardingStage.VERIFYING_JAVA
        if drift == "wrong-claimed-result":
            with pytest.raises(AppError) as error:
                end_maintenance(session, operation_id=operation.id, generation=fence.generation, expected_result_instance_id=uuid.uuid4())
            assert error.value.code == "REGISTRATION_CONFLICT"
        elif drift == "not-registered":
            assert registration_result_projection(session, operation, fence) == {}
        else:
            with pytest.raises(AppError) as error:
                registration_result_projection(session, operation, fence)
            assert error.value.code in {"TARGET_CHANGED", "REGISTRATION_CONFLICT"}
        assert operation.result_instance_id == instance.id
        assert fence.phase == "REGISTERING"
        session.rollback()


def test_db_registered_result_allows_only_original_safe_end_after_revocation(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation, fence = _registered(session, user_id, pool_id)
        session.get(User, user_id).role = UserRole.OPERATOR
        session.commit()
        witness = registration_result_projection(session, operation, fence)
        assert witness["result_instance_id"] == str(operation.result_instance_id)
        operation, fence = end_maintenance(session, operation_id=operation.id, generation=fence.generation, expected_result_instance_id=operation.result_instance_id)
        assert operation.status.value == "COMPLETED" and fence.phase == "IDLE"
        # A completed result is readable even after the singleton advances.
        fence.generation += 1
        fence.phase = "APPLYING"
        session.commit()
        assert registration_result_projection(session, operation, fence) == witness
        assert fence.phase == "APPLYING"


def test_nonterminal_hmac_conflict_is409_and_keeps_original_progress(onboarding_db):
    engine, user_id, pool_id = onboarding_db
    with Session(engine) as session:
        operation = _create(session, user_id, pool_id)
        operation_id = operation.id
        original = (operation.status, operation.stage, operation.reason_code)

        class RejectedReplay:
            def submit(self, received_id, credentials):
                assert received_id == operation_id and not session.in_transaction()
                raise OnboardingRpcError("CREDENTIAL_INPUT_CONFLICT")

        with pytest.raises(AppError) as conflict:
            submit_credentials(session, operation_id=operation_id, credentials={"password": "different synthetic input"}, rpc=RejectedReplay())
        assert conflict.value.status_code == 409
        current = session.get(ResourceOnboardingOperation, operation_id)
        assert (current.status, current.stage, current.reason_code) == original
