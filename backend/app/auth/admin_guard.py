"""Database-serialized administrator invariants shared by management paths."""

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.db.models import (
    AuthAdminGuard,
    LocalCredential,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
)


def lock_admin_guard(session: Session, *, nowait: bool = False) -> None:
    if session.get_bind().dialect.name == "mysql":
        if nowait:
            # The migration seeds the row. An upsert here would wait for its lock.
            row = session.scalar(
                select(AuthAdminGuard).where(AuthAdminGuard.id == 1).with_for_update(nowait=True)
            )
            if row is None:
                raise AppError("AUTH_STORAGE_UNAVAILABLE", "User management unavailable", 503)
            return
        from sqlalchemy.dialects.mysql import insert

        query = insert(AuthAdminGuard).values(id=1).on_duplicate_key_update(id=1)
    elif session.get_bind().dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert

        query = insert(AuthAdminGuard).values(id=1).on_conflict_do_nothing()
    else:
        raise AppError("AUTH_STORAGE_UNAVAILABLE", "User management unavailable", 503)
    session.execute(query)
    session.scalar(select(AuthAdminGuard).where(AuthAdminGuard.id == 1).with_for_update())


def require_admin_survival(session: Session, target: User, updates: dict) -> None:
    if target.role != UserRole.ADMIN or target.status != UserStatus.ACTIVE:
        return
    if (
        updates.get("role", target.role) == UserRole.ADMIN
        and updates.get("status", target.status) == UserStatus.ACTIVE
    ):
        return
    # Locking reads, not a repeatable-read COUNT snapshot, after the common guard.
    admins = session.scalars(
        select(User)
        .where(User.role == UserRole.ADMIN, User.status == UserStatus.ACTIVE)
        .order_by(User.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    remaining = [u for u in admins if u.id != target.id]
    if not remaining:
        raise AppError("LAST_ADMIN_PROTECTED", "At least one active administrator is required", 409)
    from argon2 import extract_parameters

    for user in remaining:
        credential = session.scalar(
            select(LocalCredential)
            .where(LocalCredential.user_id == user.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        identity = session.scalar(
            select(UserIdentity.id)
            .where(
                UserIdentity.user_id == user.id, UserIdentity.provider == UserIdentityProvider.LOCAL
            )
            .with_for_update()
        )
        if credential is None or identity is None:
            continue
        if credential.locked_until and credential.locked_until > datetime.now(timezone.utc).replace(
            tzinfo=None
        ):
            continue
        try:
            extract_parameters(credential.password_hash)
        except Exception:
            continue
        return
    raise AppError(
        "LAST_LOCAL_ADMIN_PROTECTED", "An active local maintenance administrator is required", 409
    )


def require_locked_admin(session: Session, actor_id):
    user = session.scalar(
        select(User)
        .where(User.id == actor_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None or user.role != UserRole.ADMIN or user.status != UserStatus.ACTIVE:
        raise AppError("FORBIDDEN", "Administrator permission required", 403)
    return user
