"""Operational CLI commands for controlled platform bootstrap."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import AppError
from app.auth.local import hash_password, normalize_username, validate_password
from app.core.config import get_settings
from app.db.models import (
    LocalCredential,
    ResourceOnboardingMode,
    ResourceOnboardingOperation,
    ResourceOnboardingStatus,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
    WorkspaceInstance,
)
from app.p2_003e_readiness import run_empty_mysql84_probe, run_readiness, run_readiness_gate
from app.onboarding_contract import (
    ASSET_UPDATE_BEGIN_FIELDS,
    ASSET_UPDATE_FINISH_FIELDS,
    ASSET_UPDATE_PROJECTION_KEY,
    CERTIFICATE_EXCEPTION_APPROVAL,
    DOMAIN_CLI_ACTIONS,
    MAX_REQUEST_BYTES,
    certificate_exception_approval,
)
from app.proxmox.control import (
    ControlError,
    drain_snapshot,
    read_fence,
    request_from_environment,
    require_control_schema,
)
from app.proxmox.control import (
    execute as execute_refresh_control,
)
from app.proxmox.control import (
    status as refresh_control_status,
)
from app.workspaces.file_transfer_admin import update_transfer_kill_switch
from app.workspaces.onboarding import (
    asset_update_projection,
    begin_maintenance,
    complete_registration,
    end_maintenance,
    authorization_projection,
    inspect_evidence_projection,
    inspect_operation,
    freeze_authorization,
    lock_maintenance_fence,
    registration_result_projection,
    report_operation,
    safe_cli_result,
    transition_asset_update,
    verify_update_revision,
)

_ACCEPTANCE_FIELDS = frozenset(
    {
        "certificate_policy",
        "certificate_exception_approval",
        "company_test_rdp_certificate_exception_enabled",
        "source_version_marker",
        "configuration_identity",
    }
)


def _validate_acceptance_payload(value: object) -> dict[str, Any]:
    """Validate the exact five-key root acceptance proof before state checks."""

    if not isinstance(value, dict) or set(value) != _ACCEPTANCE_FIELDS:
        raise ValueError("PROTOCOL_INVALID")
    policy = value["certificate_policy"]
    approval = value["certificate_exception_approval"]
    enabled = value["company_test_rdp_certificate_exception_enabled"]
    marker = value["source_version_marker"]
    identity = value["configuration_identity"]
    if policy not in {"STRICT", "TEST_DEDICATED_EXCEPTION", "COMPANY_TEST_VM_EXCEPTION"}:
        raise ValueError("PROTOCOL_INVALID")
    expected_approval = (
        CERTIFICATE_EXCEPTION_APPROVAL
        if policy == "COMPANY_TEST_VM_EXCEPTION"
        else None
    )
    if approval != expected_approval or type(enabled) is not bool:
        raise ValueError("PROTOCOL_INVALID")
    if policy == "COMPANY_TEST_VM_EXCEPTION" and not enabled:
        raise ValueError("PROTOCOL_INVALID")
    try:
        if not isinstance(marker, str) or str(UUID(marker)) != marker:
            raise ValueError
        from app.registration_source import configuration_identity

        expected_identity = configuration_identity(marker, enabled)
    except (ValueError, TypeError):
        raise ValueError("PROTOCOL_INVALID") from None
    if identity != expected_identity:
        raise ValueError("PROTOCOL_INVALID")
    return dict(value)


def _session_local() -> sessionmaker[Session]:
    from app.db.session import SessionLocal

    return SessionLocal


def _control_session_factory() -> tuple[Engine, sessionmaker[Session]]:
    """Build a private bounded MySQL engine for root-only control commands."""

    database_url = os.environ.get("APP_DATABASE_URL", "")
    if not database_url:
        raise ControlError("CONTROL_STATE_UNAVAILABLE")
    try:
        engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_timeout=2,
            isolation_level="READ COMMITTED",
            connect_args={
                "connect_timeout": 3,
                "read_timeout": 5,
                "write_timeout": 5,
            },
        )
        if engine.dialect.name != "mysql":
            engine.dispose()
            raise ControlError("MYSQL_REQUIRED")

        @event.listens_for(engine, "connect")
        def configure_control_connection(connection: Any, _record: Any) -> None:
            cursor = connection.cursor()
            try:
                cursor.execute("SET time_zone = '+00:00'")
                cursor.execute("SET SESSION innodb_lock_wait_timeout=2")
                cursor.execute("SET SESSION lock_wait_timeout=2")
            finally:
                cursor.close()

        return engine, sessionmaker(engine, expire_on_commit=False)
    except ControlError:
        raise
    except Exception:
        raise ControlError("CONTROL_STATE_UNAVAILABLE") from None


def bootstrap_admin(username: str) -> int:
    settings = get_settings()
    normalized = normalize_username(username)
    if normalized != "admin":
        print("RESULT: FAIL")
        print("REASON: bootstrap username must be admin")
        return 1
    first = getpass.getpass("Create one-time admin password: ")
    second = getpass.getpass("Confirm admin password: ")
    if first != second:
        print("RESULT: FAIL")
        print("REASON: passwords do not match")
        return 1
    try:
        validate_password(first, minimum_length=settings.local_password_min_length)
    except Exception as exc:
        print("RESULT: FAIL")
        print(f"REASON: {getattr(exc, 'code', 'PASSWORD_POLICY_VIOLATION')}")
        return 1

    with _session_local()() as session:
        if session.scalar(select(func.count(User.id))) != 0:
            print("RESULT: FAIL")
            print("REASON: bootstrap is allowed only on an empty database")
            return 1
        user = User(name="Administrator", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
        session.add(user)
        session.flush()
        session.add(
            UserIdentity(
                user_id=user.id,
                provider=UserIdentityProvider.LOCAL,
                external_id=normalized,
            )
        )
        session.add(
            LocalCredential(
                user_id=user.id,
                username=normalized,
                password_hash=hash_password(first),
                password_must_change=True,
            )
        )
        session.commit()
    print("RESULT: PASS")
    print(f"USERNAME: {normalized}")
    print("NOTE: first login requires password change")
    return 0


def set_file_transfer_kill_switch(enabled: bool) -> int:
    """Fence protocol transfers before an operational rollback.

    This command intentionally accepts no actor or browser values.  Rollback
    is a host operation, so the nullable audit actor records an explicit
    system action while the persisted setting and cancellations remain the
    authoritative fence.
    """

    try:
        result = update_transfer_kill_switch(enabled=enabled, actor_user_id=None, source_ip=None)
    except Exception:
        print("RESULT: FAIL")
        print("REASON: file-transfer kill-switch operation failed")
        return 1
    print("RESULT: PASS")
    print(f"KILL_SWITCH_ENABLED: {str(bool(enabled)).lower()}")
    print(f"CANCELLED_COUNT: {result.cancelled_count}")
    return 0


def _is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid is not None and geteuid() == 0)


def _print_control_failure(code: str, *, fence_state: str = "UNKNOWN") -> int:
    print("RESULT: FAIL")
    print(f"CODE: {code}")
    print(f"FENCE_STATE: {fence_state}")
    print("DRAIN_STATE: NOT_ATTEMPTED")
    return 1


def _print_refresh_status(values: dict[str, object]) -> None:
    enabled = values.get("enabled")
    print("RESULT: PASS")
    print("CODE: STATUS_OK")
    print(
        "FENCE_STATE: "
        + (
            "CONFIRMED_TRUE"
            if enabled is True
            else "CONFIRMED_FALSE"
            if enabled is False
            else "UNKNOWN"
        )
    )
    print("DRAIN_STATE: NOT_ATTEMPTED")
    for key in (
        "schema_ok",
        "db_time_ok",
        "enabled",
        "time_block",
        "owner_present",
        "claim_active",
        "pending_present",
        "circuit_active",
        "consecutive_failures",
        "heartbeat_age_seconds",
        "pending_deadline_age_seconds",
        "last_control_result",
        "last_control_reason",
    ):
        value = values.get(key)
        rendered = str(value).lower() if isinstance(value, bool) else (
            "NONE" if value is None else str(value)
        )
        print(f"{key.upper()}: {rendered}")


def _read_onboarding_stdin() -> dict[str, Any]:
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("PROTOCOL_INVALID")
    if not raw.strip():
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError):
        raise ValueError("PROTOCOL_INVALID") from None
    if not isinstance(payload, dict):
        raise ValueError("PROTOCOL_INVALID")
    if any(key in payload for key in ("password", "credentials", "secret", "token")):
        raise ValueError("PROTOCOL_INVALID")
    return payload


def _onboarding_uuid(value: str) -> UUID:
    try:
        parsed = UUID(value)
    except (TypeError, ValueError, AttributeError):
        raise ValueError("PROTOCOL_INVALID") from None
    if str(parsed) != value:
        raise ValueError("PROTOCOL_INVALID")
    return parsed


def _onboarding_output(payload: dict[str, Any], *, passed: bool = True) -> int:
    print(
        json.dumps(
            {"result": "PASS" if passed else "FAIL", **payload},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    )
    return 0 if passed else 1


def _fresh_onboarding_pve_proof(
    session: Session,
    operation_id: UUID,
    result: dict[str, Any],
) -> dict[str, Any]:
    """Read the selected VM outside the final fence transaction.

    The final registration transaction receives only this typed, non-secret
    proof.  A stale marker or unavailable provider fails closed before the
    fence/operation locks are acquired.
    """

    from app.core.config import get_settings
    from app.proxmox.provider import HttpProxmoxProvider, ProxmoxProviderError
    from app.registration_source import selection_marker

    operation, _fence = inspect_operation(session, operation_id=operation_id)
    node = operation.proxmox_node
    vm_id = operation.proxmox_vm_id
    expected_marker = operation.pve_selection_marker
    session.rollback()
    try:
        settings = get_settings()
        if settings.proxmox_api_token is None:
            token_path = Path("/run/secrets/proxmox_api_token")
            if token_path.is_file():
                token = token_path.read_text(encoding="utf-8").strip()
                if token:
                    settings = settings.model_copy(
                        update={"proxmox_api_token": SecretStr(token)}
                    )
        snapshots = HttpProxmoxProvider(settings).discover_vms()
    except (ProxmoxProviderError, OSError, ValueError):
        raise AppError("TARGET_CHANGED", "Fresh resource observation is unavailable", 409) from None
    snapshot = next((item for item in snapshots if item.node == node and item.vm_id == vm_id), None)
    if snapshot is None:
        raise AppError("TARGET_CHANGED", "Selected resource changed", 409)
    marker = selection_marker(node, vm_id, snapshot.name, snapshot.status.value)
    if marker != expected_marker:
        raise AppError("TARGET_CHANGED", "Selected resource changed", 409)
    enriched = dict(result)
    enriched["pve_selection_marker"] = marker
    enriched["vm_name"] = snapshot.name
    return enriched


def _onboarding_mode(operation: ResourceOnboardingOperation) -> str:
    mode = getattr(operation.mode, "value", operation.mode)
    if mode not in {
        ResourceOnboardingMode.CREATE.value,
        ResourceOnboardingMode.CREDENTIAL_UPDATE.value,
    }:
        raise AppError("PROTOCOL_INVALID", "Invalid onboarding operation mode", 503)
    return str(mode)


def _validate_onboarding_actor_target(
    session: Session, operation: ResourceOnboardingOperation
) -> str:
    """Recheck durable actor, target and reservation facts at the CLI seam."""

    from app.workspaces.onboarding import (
        _require_effect_actor,
        lock_connection_update_target,
        require_update_source,
    )

    _require_effect_actor(session, operation)
    mode = _onboarding_mode(operation)
    if operation.active_reservation is not True:
        raise AppError("TARGET_CHANGED", "The onboarding reservation changed", 409)
    if (
        not isinstance(operation.proxmox_node, str)
        or not operation.proxmox_node
        or type(operation.proxmox_vm_id) is not int
        or operation.proxmox_vm_id < 0
        or not isinstance(operation.connection_id, str)
        or not operation.connection_id
    ):
        raise AppError("TARGET_CHANGED", "The onboarding target changed", 409)
    if mode == ResourceOnboardingMode.CREATE.value:
        existing = session.scalar(
            select(WorkspaceInstance.id)
            .where(
                WorkspaceInstance.proxmox_node == operation.proxmox_node,
                WorkspaceInstance.proxmox_vm_id == operation.proxmox_vm_id,
            )
            .with_for_update()
        )
        if existing is not None:
            raise AppError(
                "REGISTRATION_CONFLICT",
                "Resource is already registered",
                409,
            )
    else:
        instance = lock_connection_update_target(session, operation)
        if operation.status in {
            ResourceOnboardingStatus.AWAITING_INPUT,
            ResourceOnboardingStatus.QUEUED,
            ResourceOnboardingStatus.WAITING_FOR_IDLE,
        }:
            require_update_source(session, operation, instance)
    return mode


def _onboarding_preflight(
    session: Session, operation_id: UUID, connection_revision: str | None = None
) -> dict[str, Any]:
    """Return a read-only proof used before root stores credentials."""

    lock_maintenance_fence(session)
    operation = session.get(ResourceOnboardingOperation, operation_id)
    if operation is None:
        raise AppError("OPERATION_NOT_FOUND", "Onboarding operation was not found", 404)
    mode = _validate_onboarding_actor_target(session, operation)
    if getattr(operation.status, "value", operation.status) in {
        ResourceOnboardingStatus.COMPLETED.value,
        ResourceOnboardingStatus.FAILED.value,
    }:
        raise AppError("TARGET_CHANGED", "The onboarding operation is no longer active", 409)
    expected = (
        operation.actor_user_id,
        operation.proxmox_node,
        operation.proxmox_vm_id,
        operation.pve_selection_marker,
        operation.connection_id,
        operation.instance_id,
        operation.active_reservation,
    )
    # PVE discovery is deliberately outside the final row locks.  The helper
    # also checks the immutable selection marker against the fresh snapshot.
    fresh = _fresh_onboarding_pve_proof(session, operation_id, {})
    fresh_marker = fresh.get("pve_selection_marker")
    lock_maintenance_fence(session)
    operation = session.scalar(
        select(ResourceOnboardingOperation)
        .where(ResourceOnboardingOperation.id == operation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if operation is None:
        raise AppError("OPERATION_NOT_FOUND", "Onboarding operation was not found", 404)
    current = (
        operation.actor_user_id,
        operation.proxmox_node,
        operation.proxmox_vm_id,
        operation.pve_selection_marker,
        operation.connection_id,
        operation.instance_id,
        operation.active_reservation,
    )
    if current != expected or fresh_marker != operation.pve_selection_marker:
        raise AppError("TARGET_CHANGED", "The onboarding target changed", 409)
    mode = _validate_onboarding_actor_target(session, operation)
    if getattr(operation.status, "value", operation.status) in {
        ResourceOnboardingStatus.COMPLETED.value,
        ResourceOnboardingStatus.FAILED.value,
    }:
        raise AppError("TARGET_CHANGED", "The onboarding operation is no longer active", 409)
    result = safe_cli_result(operation)
    if mode == ResourceOnboardingMode.CREDENTIAL_UPDATE.value:
        verify_update_revision(session, operation, connection_revision)
        result["operation"]["connection_id"] = operation.connection_id
    elif connection_revision is not None:
        raise ValueError("PROTOCOL_INVALID")
    result["preflight"] = {
        "operation_id": str(operation.id),
        "actor_active": True,
        "mode": mode,
        "reservation": True,
        "fresh_target": True,
    }
    session.rollback()
    return result


def resource_onboarding_command(action: str, operation_id_text: str) -> int:
    """Run one fixed, non-secret domain action inside the API container."""

    if action not in DOMAIN_CLI_ACTIONS:
        return _onboarding_output({"reason_code": "PROTOCOL_INVALID"}, passed=False)
    try:
        operation_id = _onboarding_uuid(operation_id_text)
        payload = _read_onboarding_stdin()
        with _session_local()() as session:
            if action in {"begin-asset-update", "finish-asset-update"}:
                if action == "begin-asset-update":
                    if set(payload) != ASSET_UPDATE_BEGIN_FIELDS:
                        raise ValueError("PROTOCOL_INVALID")
                else:
                    outcome = payload.get("outcome")
                    if not isinstance(outcome, str) or set(payload) != ASSET_UPDATE_FINISH_FIELDS.get(outcome):
                        raise ValueError("PROTOCOL_INVALID")
                operation, _fence = inspect_operation(session, operation_id=operation_id)
                marker = None
                if (
                    operation.status not in {ResourceOnboardingStatus.COMPLETED, ResourceOnboardingStatus.FAILED}
                    and payload.get("outcome") != "NOT_APPLIED"
                ):
                    if not get_settings().resource_onboarding_enabled:
                        raise AppError("FEATURE_DISABLED", "Resource onboarding is unavailable", 503)
                    marker = _fresh_onboarding_pve_proof(session, operation_id, {})["pve_selection_marker"]
                session.rollback()
                operation, proof = transition_asset_update(
                    session, operation_id=operation_id, observed_marker=marker, **payload
                )
                result = safe_cli_result(operation)
                result[ASSET_UPDATE_PROJECTION_KEY] = proof
                return _onboarding_output(result)
            if action == "inspect":
                evidence_keys = {
                    "evidence_source",
                    "evidence_operation_id",
                    "evidence_generation",
                    "caller_ended",
                    "roles_verified",
                    "current_verified",
                    "effects_verified",
                    "old_declarations",
                    "new_declarations",
                    "shadow_declarations",
                    "active_declarations",
                }
                if set(payload) - ({"generation", "confirm_only"} | evidence_keys):
                    raise ValueError("PROTOCOL_INVALID")
                operation, fence = inspect_operation(session, operation_id=operation_id)
                requested_generation = payload.get("generation")
                if requested_generation is not None:
                    if type(requested_generation) is not int or requested_generation < 0:
                        raise ValueError("PROTOCOL_INVALID")
                    if requested_generation != fence.generation:
                        raise AppError("TARGET_CHANGED", "Maintenance generation changed", 503)
                result = safe_cli_result(operation, fence=fence, generation=fence.generation)
                authorization = authorization_projection(session, operation)
                if authorization is not None:
                    result["authorization"] = authorization
                result.update(inspect_evidence_projection(operation, fence, payload))
                result["registration_result"] = registration_result_projection(session, operation, fence)
                result[ASSET_UPDATE_PROJECTION_KEY] = asset_update_projection(session, operation)
                return _onboarding_output(result)
            if action == "authorize":
                if payload.get("preflight") is True:
                    if set(payload) - {"preflight", "connection_revision"}:
                        raise ValueError("PROTOCOL_INVALID")
                    return _onboarding_output(
                        _onboarding_preflight(
                            session, operation_id, payload.get("connection_revision")
                        )
                    )
                allowed = {"sequence", "acceptance"}
                if set(payload) - allowed:
                    raise ValueError("PROTOCOL_INVALID")
                acceptance = payload.get("acceptance")
                if acceptance is not None:
                    acceptance = _validate_acceptance_payload(acceptance)
                operation, _fence = inspect_operation(session, operation_id=operation_id)
                mode = _validate_onboarding_actor_target(session, operation)

                def _authorized_result() -> dict[str, Any]:
                    result = safe_cli_result(operation)
                    persisted = authorization_projection(session, operation)
                    if persisted is not None:
                        if acceptance is not None and any(
                            persisted.get(key) != acceptance.get(key)
                            for key in _ACCEPTANCE_FIELDS
                        ):
                            raise AppError("TARGET_CHANGED", "The onboarding target changed", 409)
                        result["authorization"] = {
                            key: persisted[key] for key in _ACCEPTANCE_FIELDS
                        }
                    return result

                current_status = getattr(operation.status, "value", operation.status)
                if current_status in {
                    ResourceOnboardingStatus.COMPLETED.value,
                    ResourceOnboardingStatus.FAILED.value,
                }:
                    return _onboarding_output(_authorized_result())
                if current_status in {
                    ResourceOnboardingStatus.APPLYING.value,
                    ResourceOnboardingStatus.REGISTERING.value,
                }:
                    # Once a host effect has started, do not read a newly
                    # active source or move the operation back to QUEUED.
                    # Resume/confirm uses the root job's immutable declarations.
                    return _onboarding_output(_authorized_result())
                if current_status == ResourceOnboardingStatus.AWAITING_INPUT.value:
                    # The root preflight is intentionally repeated before the
                    # first durable worker transition.  It closes the window
                    # between the socket ACK and the candidate write while
                    # keeping provider I/O outside operation/fence locks.
                    _fresh_onboarding_pve_proof(session, operation_id, {})
                    operation, _fence = inspect_operation(session, operation_id=operation_id)
                    mode = _validate_onboarding_actor_target(session, operation)
                    current_status = getattr(operation.status, "value", operation.status)
                    if current_status in {
                        ResourceOnboardingStatus.COMPLETED.value,
                        ResourceOnboardingStatus.FAILED.value,
                    }:
                        return _onboarding_output(_authorized_result())
                    if current_status in {
                        ResourceOnboardingStatus.APPLYING.value,
                        ResourceOnboardingStatus.REGISTERING.value,
                    }:
                        return _onboarding_output(_authorized_result())
                sequence = payload.get("sequence")
                if current_status == ResourceOnboardingStatus.AWAITING_INPUT.value:
                    if sequence is None:
                        sequence = operation.last_host_sequence + 1
                    operation = report_operation(
                        session,
                        operation_id=operation_id,
                        sequence=sequence,
                        status="QUEUED",
                        stage="ACCEPTED",
                        reason_code="NONE",
                        credentials_received=True,
                    )
                result = safe_cli_result(operation)
                if current_status not in {
                    ResourceOnboardingStatus.AWAITING_INPUT.value,
                    ResourceOnboardingStatus.QUEUED.value,
                    ResourceOnboardingStatus.WAITING_FOR_IDLE.value,
                    ResourceOnboardingStatus.NEEDS_ATTENTION.value,
                }:
                    raise AppError("CONFIRMATION_REQUIRED", "Onboarding operation requires confirmation", 409)
                try:
                    from app.registration_source import (
                        SourceError,
                        configuration_identity,
                        parse_source,
                    )
                    from app.workspaces.registration import current_source

                    settings = get_settings()
                    frozen = authorization_projection(session, operation)
                    if acceptance is not None:
                        try:
                            proof_source = parse_source(settings.registration_source_json or "")
                        except SourceError:
                            raise AppError(
                                "SOURCE_CHANGED", "Approved resource source changed", 409
                            ) from None
                        if (
                            proof_source.state != "ACTIVE"
                            or acceptance["source_version_marker"] != proof_source.marker
                        ):
                            raise AppError(
                                "SOURCE_CHANGED", "Approved resource source changed", 409
                            )
                        if acceptance["configuration_identity"] != configuration_identity(
                            proof_source.marker,
                            acceptance["company_test_rdp_certificate_exception_enabled"],
                        ):
                            raise AppError("SOURCE_CHANGED", "Approved resource policy changed", 409)
                        if frozen is not None and any(
                            frozen.get(key) != acceptance.get(key) for key in _ACCEPTANCE_FIELDS
                        ):
                            raise AppError("TARGET_CHANGED", "The onboarding target changed", 409)
                        frozen = dict(acceptance)
                    source = None
                    if frozen is not None:
                        # Resume uses the immutable authorization projection;
                        # a revoked site setting or changed current source must
                        # not rewrite an already accepted job.
                        source_marker = frozen["source_version_marker"]
                        policy = frozen["certificate_policy"]
                        approval = frozen["certificate_exception_approval"]
                        try:
                            source = parse_source(settings.registration_source_json or "")
                        except SourceError:
                            source = None
                        declarations = list(source.declared) if source is not None else []
                        if mode == ResourceOnboardingMode.CREATE.value and any(
                            item["proxmox_node"] == operation.proxmox_node
                            and item["proxmox_vm_id"] == operation.proxmox_vm_id
                            and item["connection_id"] != operation.connection_id
                            for item in declarations
                        ):
                            raise AppError(
                                "REGISTRATION_CONFLICT",
                                "Approved resource is already mapped to this VM",
                                409,
                            )
                        declaration = next(
                            (
                                dict(item)
                                for item in declarations
                                if item.get("connection_id") == operation.connection_id
                            ),
                            None,
                        )
                        if (
                            mode == ResourceOnboardingMode.CREATE.value
                            and declaration is not None
                            and (declaration["proxmox_node"], declaration["proxmox_vm_id"])
                            != (operation.proxmox_node, operation.proxmox_vm_id)
                        ):
                            raise AppError(
                                "TARGET_CHANGED", "Approved resource mapping changed", 409
                            )
                        if mode == ResourceOnboardingMode.CREDENTIAL_UPDATE.value and (
                            source is None
                            or source.state != "ACTIVE"
                            or source.marker != source_marker
                            or operation.source_version_marker != source_marker
                            or declaration is None
                            or declaration["proxmox_node"] != operation.proxmox_node
                            or declaration["proxmox_vm_id"] != operation.proxmox_vm_id
                            or declaration["certificate_policy"] != policy
                        ):
                            raise AppError("SOURCE_CHANGED", "Approved mapping changed", 409)
                        if declaration is None:
                            declaration = {
                                "provider": "primary",
                                "proxmox_node": operation.proxmox_node,
                                "proxmox_vm_id": operation.proxmox_vm_id,
                                "connection_id": operation.connection_id,
                                "certificate_policy": policy,
                            }
                            declarations.append(declaration)
                        else:
                            # The target's policy is frozen; preserve all
                            # other current declarations for the root merge.
                            declaration["certificate_policy"] = policy
                        source_marker = frozen["source_version_marker"]
                        config_identity = frozen["configuration_identity"]
                    else:
                        source = current_source()
                        source_marker = source.marker
                        if (
                            mode == ResourceOnboardingMode.CREATE
                            and operation.source_version_marker is not None
                            and operation.source_version_marker != source.marker
                        ):
                            raise AppError("SOURCE_CHANGED", "Approved resource source changed", 409)
                        declaration = next(
                            (
                                item
                                for item in source.declared
                                if item["proxmox_node"] == operation.proxmox_node
                                and item["proxmox_vm_id"] == operation.proxmox_vm_id
                            ),
                            None,
                        )
                        declarations = list(source.declared)
                        if declaration is not None and mode == "CREATE":
                            # A CREATE operation always owns a fresh server CID.
                            # Reusing an old declaration would make the host's
                            # CREATE path overwrite the existing connection's
                            # credentials while leaving its old bytes unprotected.
                            raise AppError(
                                "REGISTRATION_CONFLICT",
                                "Approved resource is already mapped to this VM",
                                409,
                            )
                        if declaration is not None and mode == "CREDENTIAL_UPDATE":
                            # Updates are bound to the instance CID captured when
                            # the operation was reserved.  Never select another
                            # declaration when the source changed underneath it.
                            if declaration["connection_id"] != operation.connection_id:
                                raise AppError(
                                    "TARGET_CHANGED",
                                    "Approved resource mapping changed",
                                    409,
                                )
                        elif mode == "CREDENTIAL_UPDATE":
                            # Root may reconcile an old D with the current B from
                            # its private config evidence, but the API must not
                            # manufacture or reselect an update CID here.
                            raise AppError(
                                "TARGET_CHANGED",
                                "Approved resource mapping changed",
                                409,
                            )
                        else:
                            connection_id = operation.connection_id
                            if not isinstance(connection_id, str) or not connection_id:
                                raise AppError("SOURCE_CHANGED", "Approved resource source changed", 409)
                            if any(
                                item.get("connection_id") == connection_id
                                for item in declarations
                            ):
                                raise AppError(
                                    "TARGET_CHANGED",
                                    "Approved resource mapping changed",
                                    409,
                                )
                            declaration = {
                                "provider": "primary",
                                "proxmox_node": operation.proxmox_node,
                                "proxmox_vm_id": operation.proxmox_vm_id,
                                "connection_id": connection_id,
                                # Without a root acceptance proof, a CREATE
                                # job has no durable declaration authority and
                                # remains STRICT.
                                "certificate_policy": "STRICT",
                            }
                            declarations.append(declaration)
                        if (
                            mode == ResourceOnboardingMode.CREDENTIAL_UPDATE.value
                            and declaration["certificate_policy"]
                            == "COMPANY_TEST_VM_EXCEPTION"
                            and acceptance is None
                        ):
                            # A current COMPANY declaration cannot stand in
                            # for the missing root acceptance proof. Preserve
                            # the operation's fail-closed boundary rather than
                            # upgrading an old DB AWAITING_INPUT row.
                            raise AppError(
                                "SOURCE_CHANGED",
                                "Root acceptance proof is unavailable",
                                409,
                            )
                        policy = declaration["certificate_policy"]
                        approval = certificate_exception_approval(policy)
                        config_identity = configuration_identity(
                            source_marker,
                            settings.company_test_rdp_certificate_exception_enabled,
                        )
                    authorization = freeze_authorization(
                        session,
                        operation_id=operation_id,
                        certificate_policy=policy,
                        certificate_exception_approval=approval,
                        company_test_rdp_certificate_exception_enabled=bool(
                            frozen["company_test_rdp_certificate_exception_enabled"]
                            if frozen is not None
                            else settings.company_test_rdp_certificate_exception_enabled
                        ),
                        source_version_marker=source_marker,
                        configuration_identity=config_identity,
                    )
                    operation.source_version_marker = source_marker
                    session.commit()
                    result["operation"].update(
                        {
                            "source_version_marker": source_marker,
                            "connection_id": declaration["connection_id"],
                            "declarations": declarations,
                        }
                    )
                    result["authorization"] = {
                        key: authorization[key] for key in _ACCEPTANCE_FIELDS
                    }
                except AppError:
                    raise
                return _onboarding_output(result)
            if action == "begin-maintenance":
                if payload:
                    raise ValueError("PROTOCOL_INVALID")
                operation, fence = begin_maintenance(session, operation_id=operation_id)
                return _onboarding_output(
                    safe_cli_result(operation, fence=fence, generation=fence.generation)
                )
            if action == "report":
                allowed = {"sequence", "status", "stage", "reason_code", "credentials_received"}
                if set(payload) - allowed or not {"sequence", "status", "stage"} <= set(payload):
                    raise ValueError("PROTOCOL_INVALID")
                operation = report_operation(
                    session,
                    operation_id=operation_id,
                    sequence=payload["sequence"],
                    status=payload["status"],
                    stage=payload["stage"],
                    reason_code=payload.get("reason_code", "NONE"),
                    credentials_received=payload.get("credentials_received"),
                )
                return _onboarding_output(safe_cli_result(operation))
            if action == "complete":
                allowed = {
                    "generation",
                    "connection_id",
                    "source_version_marker",
                    "vm_name",
                    "pve_selection_marker",
                }
                if set(payload) - allowed or "generation" not in payload:
                    raise ValueError("PROTOCOL_INVALID")
                result = {key: value for key, value in payload.items() if key != "generation"}
                result = _fresh_onboarding_pve_proof(session, operation_id, result)
                operation, fence = complete_registration(
                    session,
                    operation_id=operation_id,
                    generation=payload["generation"],
                    result=result,
                )
                return _onboarding_output(
                    safe_cli_result(operation, fence=fence, generation=fence.generation)
                )
            if action == "end-maintenance":
                if set(payload) not in ({"generation"}, {"generation", "result_instance_id"}):
                    raise ValueError("PROTOCOL_INVALID")
                operation, fence = end_maintenance(
                    session,
                    operation_id=operation_id,
                    generation=payload["generation"],
                    expected_result_instance_id=_onboarding_uuid(payload["result_instance_id"]) if "result_instance_id" in payload else None,
                )
                return _onboarding_output(
                    safe_cli_result(operation, fence=fence, generation=fence.generation)
                )
    except ValueError as error:
        del error
        return _onboarding_output({"reason_code": "PROTOCOL_INVALID"}, passed=False)
    except AppError as error:
        return _onboarding_output({"reason_code": error.code}, passed=False)
    except Exception:
        return _onboarding_output({"reason_code": "HOST_UNAVAILABLE"}, passed=False)
    return _onboarding_output({"reason_code": "PROTOCOL_INVALID"}, passed=False)


def proxmox_refresh_control_command(
    action: str,
    reason: str | None,
    *,
    inspect_mode: str | None = None,
) -> int:
    if not _is_root():
        return _print_control_failure("CONTROL_NOT_ROOT")
    engine = None
    try:
        if inspect_mode is None and action == "status":
            engine, sessions = _control_session_factory()
            with sessions() as session:
                values = refresh_control_status(session).values
            _print_refresh_status(values)
            return 0

        phase_by_mode = {
            "schema": "DRAIN",
            "preflight": "PREFLIGHT",
            "fence": "DRAIN",
            "drain": "DRAIN",
        }
        expected_phase = phase_by_mode.get(inspect_mode) if inspect_mode else "APPLY"
        if expected_phase is None:
            return _print_control_failure("CONTROL_REQUEST_INVALID")
        proof_action = action if inspect_mode is None else os.environ.get(
            "REMOTE_OPS_CONTROL_ACTION", ""
        )
        proof_reason = reason if inspect_mode is None else os.environ.get(
            "REMOTE_OPS_CONTROL_REASON", ""
        )
        if not proof_action or not proof_reason:
            return _print_control_failure("CONTROL_ATTESTATION_REQUIRED")
        request = request_from_environment(
            proof_action, proof_reason, expected_phase=expected_phase
        )
        if inspect_mode == "schema" and proof_action != "disable":
            raise ControlError("CONTROL_ATTESTATION_INVALID")
        if inspect_mode == "preflight" and proof_action != "enable":
            raise ControlError("CONTROL_ATTESTATION_INVALID")
        if inspect_mode not in {None, "schema", "preflight", "fence", "drain"}:
            return _print_control_failure("CONTROL_REQUEST_INVALID")

        engine, sessions = _control_session_factory()
        if inspect_mode == "schema":
            with sessions() as session:
                require_control_schema(session)
            print("RESULT: PASS")
            print("CODE: CONTROL_SCHEMA_OK")
            print("FENCE_STATE: UNKNOWN")
            print("DRAIN_STATE: NOT_ATTEMPTED")
            return 0
        if inspect_mode == "preflight":
            with sessions() as session:
                refresh_control_status(session, activation_preflight=True)
            print("RESULT: PASS")
            print("CODE: ACTIVATION_PREFLIGHT_OK")
            print("FENCE_STATE: CONFIRMED_FALSE")
            print("DRAIN_STATE: NOT_ATTEMPTED")
            return 0
        if inspect_mode == "fence":
            with sessions() as session:
                enabled = read_fence(session)
            state = "CONFIRMED_TRUE" if enabled else "CONFIRMED_FALSE"
            print("RESULT: PASS")
            print("CODE: FENCE_READ_OK")
            print(f"FENCE_STATE: {state}")
            print("DRAIN_STATE: NOT_ATTEMPTED")
            return 0
        if inspect_mode == "drain":
            with sessions() as session:
                fence_state, drain_state = drain_snapshot(
                    session,
                    worker_container_id=request.worker_container_id,
                    worker_env_state=request.worker_env_state,
                )
            print("RESULT: PASS")
            print("CODE: DRAIN_SNAPSHOT_OK")
            print(f"FENCE_STATE: {fence_state}")
            print(f"DRAIN_STATE: {drain_state}")
            return 0

        with sessions() as session:
            result = execute_refresh_control(session, request)
        engine.dispose()
        engine = None
        fence_state = (
            "CONFIRMED_TRUE"
            if result.effective_enabled is True
            else "CONFIRMED_FALSE"
            if result.effective_enabled is False
            else "UNKNOWN"
        )
        uncertain_commit_readback_confirmed = False
        if proof_action == "disable" and result.code == "CONTROL_COMMIT_UNKNOWN":
            # The one allowed readback uses a new pool and therefore a new
            # database connection, never the uncertain commit's transaction.
            try:
                verify_engine, verify_sessions = _control_session_factory()
                try:
                    with verify_sessions() as verify_session:
                        enabled = read_fence(verify_session)
                    fence_state = "CONFIRMED_TRUE" if enabled else "CONFIRMED_FALSE"
                    uncertain_commit_readback_confirmed = enabled is False
                finally:
                    verify_engine.dispose()
            except Exception:
                fence_state = "UNKNOWN"
        passed = result.code in {"CONTROL_CHANGED", "CONTROL_NOOP"}
        print("RESULT: PASS" if passed else "RESULT: FAIL")
        print(f"CODE: {result.code}")
        print(f"FENCE_STATE: {fence_state}")
        print("DRAIN_STATE: NOT_ATTEMPTED")
        if (
            proof_action == "disable"
            and result.drain_owner_hash is not None
            and fence_state == "CONFIRMED_FALSE"
            and (
                result.code != "CONTROL_COMMIT_UNKNOWN"
                or uncertain_commit_readback_confirmed
            )
            and len(result.drain_owner_hash) == 64
            and all(char in "0123456789abcdef" for char in result.drain_owner_hash)
        ):
            # This short-lived value is consumed by the locked host wrapper
            # for settle-only recovery. It is never persisted or audited.
            print(f"DRAIN_OWNER_ATTESTATION: {result.drain_owner_hash}")
        return 0 if passed else 1
    except ControlError as error:
        return _print_control_failure(error.code)
    except Exception:
        return _print_control_failure("CONTROL_STATE_UNAVAILABLE")
    finally:
        if engine is not None:
            engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(prog="remote-ops")
    subparsers = parser.add_subparsers(dest="command", required=True)
    bootstrap = subparsers.add_parser("bootstrap-admin")
    bootstrap.add_argument("--username", default="admin")
    readiness = subparsers.add_parser("p2-003e-precheck")
    readiness.add_argument("--fixture-file", required=True)
    readiness.add_argument("--catalog-file", required=True)
    readiness_gate = subparsers.add_parser("p2-003e-record-readiness")
    readiness_gate.add_argument("--fixture-file", required=True)
    readiness_gate.add_argument("--catalog-file", required=True)
    subparsers.add_parser("p2-003e-empty-mysql84-probe")
    kill_switch = subparsers.add_parser("file-transfer-kill-switch")
    kill_mode = kill_switch.add_mutually_exclusive_group(required=True)
    kill_mode.add_argument("--enabled", action="store_true")
    kill_mode.add_argument("--disabled", action="store_true")
    refresh = subparsers.add_parser("proxmox-refresh-control")
    refresh_subparsers = refresh.add_subparsers(dest="refresh_action", required=True)
    refresh_subparsers.add_parser("status")
    for refresh_action in ("enable", "disable"):
        mutation = refresh_subparsers.add_parser(refresh_action)
        mutation.add_argument("--reason", required=True)
    inspect_parser = refresh_subparsers.add_parser("inspect", help=argparse.SUPPRESS)
    inspect_parser.add_argument(
        "--mode", choices=("schema", "preflight", "fence", "drain"), required=True
    )
    onboarding = subparsers.add_parser("resource-onboarding")
    onboarding.add_argument(
        "resource_action",
        choices=sorted(DOMAIN_CLI_ACTIONS),
    )
    onboarding.add_argument("--operation-id", required=True)
    args = parser.parse_args()
    if args.command == "bootstrap-admin":
        return bootstrap_admin(args.username)
    if args.command == "p2-003e-precheck":
        with _session_local()() as session:
            return run_readiness(
                settings=get_settings(),
                fixture_path=Path(args.fixture_file),
                catalog_path=Path(args.catalog_file),
                session=session,
            )
    if args.command == "p2-003e-record-readiness":
        with _session_local()() as session:
            return run_readiness_gate(
                settings=get_settings(),
                fixture_path=Path(args.fixture_file),
                catalog_path=Path(args.catalog_file),
                session=session,
            )
    if args.command == "p2-003e-empty-mysql84-probe":
        with _session_local()() as session:
            return run_empty_mysql84_probe(settings=get_settings(), session=session)
    if args.command == "file-transfer-kill-switch":
        return set_file_transfer_kill_switch(args.enabled)
    if args.command == "proxmox-refresh-control":
        if args.refresh_action == "inspect":
            return proxmox_refresh_control_command("", None, inspect_mode=args.mode)
        return proxmox_refresh_control_command(
            args.refresh_action,
            getattr(args, "reason", None),
        )
    if args.command == "resource-onboarding":
        return resource_onboarding_command(args.resource_action, args.operation_id)
    return 1


if __name__ == "__main__":
    sys.exit(main())
