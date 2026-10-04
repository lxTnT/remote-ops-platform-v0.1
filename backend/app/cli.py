"""Operational CLI commands for controlled platform bootstrap."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.auth.local import hash_password, normalize_username, validate_password
from app.core.config import get_settings
from app.db.models import (
    LocalCredential,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
)
from app.p2_003e_readiness import run_empty_mysql84_probe, run_readiness, run_readiness_gate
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
    return 1


if __name__ == "__main__":
    sys.exit(main())
