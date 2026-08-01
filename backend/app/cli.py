"""Operational CLI commands for controlled platform bootstrap."""

from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy import func, select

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
from app.db.session import SessionLocal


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


def main() -> int:
    parser = argparse.ArgumentParser(prog="remote-ops")
    subparsers = parser.add_subparsers(dest="command", required=True)
    bootstrap = subparsers.add_parser("bootstrap-admin")
    bootstrap.add_argument("--username", default="admin")
    args = parser.parse_args()
    if args.command == "bootstrap-admin":
        return bootstrap_admin(args.username)
    return 1


if __name__ == "__main__":
    sys.exit(main())
