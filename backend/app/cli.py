"""Operational CLI commands for controlled platform bootstrap."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from sqlalchemy import func, select

from app.auth.local import hash_password, normalize_username, validate_password
from app.core.config import get_settings
from app.db.models import (
    FileTransferSetting,
    LocalCredential,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
)
from app.db.session import SessionLocal
from app.p2_003e_readiness import run_empty_mysql84_probe, run_readiness, run_readiness_gate
from app.workspaces.file_transfer import (
    GLOBAL_SETTING_ID,
    FileTransferService,
)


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

    with SessionLocal() as session:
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
        settings = get_settings()
        with SessionLocal() as session:
            setting = session.get(FileTransferSetting, GLOBAL_SETTING_ID)
            if setting is None:
                print("RESULT: FAIL")
                print("REASON: file-transfer kill-switch state is unavailable")
                return 1
            service = FileTransferService(
                session,
                transfer_root=settings.file_transfer_directory_root,
                volume_limit_ratio=settings.file_transfer_volume_limit_ratio,
                host_min_free_bytes=settings.file_transfer_host_min_free_bytes,
            )
            cancelled = service.set_kill_switch(enabled=enabled)
            session.commit()
    except Exception:
        print("RESULT: FAIL")
        print("REASON: file-transfer kill-switch operation failed")
        return 1
    print("RESULT: PASS")
    print(f"KILL_SWITCH_ENABLED: {str(bool(enabled)).lower()}")
    print(f"CANCELLED_COUNT: {cancelled}")
    return 0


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
    args = parser.parse_args()
    if args.command == "bootstrap-admin":
        return bootstrap_admin(args.username)
    if args.command == "p2-003e-precheck":
        with SessionLocal() as session:
            return run_readiness(
                settings=get_settings(),
                fixture_path=Path(args.fixture_file),
                catalog_path=Path(args.catalog_file),
                session=session,
            )
    if args.command == "p2-003e-record-readiness":
        with SessionLocal() as session:
            return run_readiness_gate(
                settings=get_settings(),
                fixture_path=Path(args.fixture_file),
                catalog_path=Path(args.catalog_file),
                session=session,
            )
    if args.command == "p2-003e-empty-mysql84-probe":
        with SessionLocal() as session:
            return run_empty_mysql84_probe(settings=get_settings(), session=session)
    if args.command == "file-transfer-kill-switch":
        return set_file_transfer_kill_switch(args.enabled)
    return 1


if __name__ == "__main__":
    sys.exit(main())
