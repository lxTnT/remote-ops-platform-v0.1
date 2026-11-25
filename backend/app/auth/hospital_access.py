"""Shared evaluation of explicitly configured hospital grants."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from typing import cast
from unicodedata import normalize
from uuid import UUID

from sqlalchemy import ColumnElement, Select, or_, select, true
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from app.api.errors import AppError
from app.auth.admin_guard import lock_admin_guard
from app.core.config import get_settings
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    HospitalAccessGrant,
    RemoteEnvironment,
    User,
    UserRole,
    UserStatus,
    WorkspaceLease,
    utcnow,
)

ScopeId = UUID | ColumnElement[UUID] | InstrumentedAttribute[UUID]


def access_group_name_key(name: str) -> str:
    """Build a portable uniqueness key from the normalized display name."""

    normalized = normalize("NFKC", name).strip().casefold()
    return sha256(normalized.encode("utf-8")).hexdigest()


def active_hospital_grants(
    user_id: ScopeId, at: datetime, *, locked: bool = False
) -> Select[tuple[HospitalAccessGrant, str | None]]:
    """Select the active grant sources for one user at the same UTC instant."""

    if at.tzinfo is not None:
        at = at.astimezone(timezone.utc).replace(tzinfo=None)

    grant = HospitalAccessGrant
    user = aliased(User)
    active_user = (
        select(1).where(user.id == user_id, user.status == UserStatus.ACTIVE).correlate_except(user)
    )
    group_member = (
        select(1)
        .where(
            AccessGroupMember.group_id == grant.group_id,
            AccessGroupMember.user_id == user_id,
        )
        .correlate_except(AccessGroupMember)
    )
    if locked:
        active_user = active_user.with_for_update(read=True)
        group_member = group_member.with_for_update(read=True)
    # The outer join returns NULL for direct grants.
    group_name = cast("ColumnElement[str | None]", AccessGroup.name.label("group_name"))
    return (
        select(grant, group_name)
        .outerjoin(AccessGroup, grant.group_id == AccessGroup.id)
        .where(
            active_user.exists(),
            or_(grant.starts_at.is_(None), grant.starts_at <= at),
            or_(grant.expires_at.is_(None), grant.expires_at > at),
            or_(grant.user_id == user_id, AccessGroup.enabled.is_(True) & group_member.exists()),
        )
        .correlate_except(grant, AccessGroup)
    )


def hospital_grant_predicate(
    user_id: ScopeId,
    hospital_id: ScopeId,
    at: datetime,
) -> ColumnElement[bool]:
    """SQL predicate for a particular hospital or an outer hospital column."""

    return (
        active_hospital_grants(user_id, at)
        .where(HospitalAccessGrant.hospital_id == hospital_id)
        .with_only_columns(HospitalAccessGrant.id)
        .exists()
    )


def hospital_access_enforced() -> bool:
    return get_settings().hospital_access_enforced


def hospital_scope_filter(
    user_id: ScopeId,
    hospital_id: ScopeId,
    *,
    at: datetime | None = None,
) -> ColumnElement[bool]:
    """Filter scoped data with the same eligibility used at action boundaries."""

    if not hospital_access_enforced():
        return true()
    user = aliased(User)
    admin = (
        select(1)
        .where(user.id == user_id, user.status == UserStatus.ACTIVE, user.role == UserRole.ADMIN)
        .correlate_except(user)
        .exists()
    )
    return or_(admin, hospital_grant_predicate(user_id, hospital_id, at or utcnow()))


def has_hospital_access(
    session: Session, user_id: UUID, hospital_id: UUID, *, at: datetime | None = None
) -> bool:
    if not hospital_access_enforced():
        return True
    return bool(session.scalar(select(hospital_scope_filter(user_id, hospital_id, at=at))))


def lock_hospital_access(session: Session) -> None:
    """Take the writer fence before acquiring positive operation resource locks."""

    if hospital_access_enforced():
        lock_admin_guard(session)


def _has_locked_access(session: Session, user_id: UUID, hospital_id: UUID) -> bool:
    # Use locking reads after acquiring the common writer fence. MySQL's normal
    # snapshot may have been established earlier by the session authenticator.
    role = session.scalar(
        select(User.role)
        .where(User.id == user_id, User.status == UserStatus.ACTIVE)
        .with_for_update(read=True)
    )
    if role == UserRole.ADMIN:
        return True
    if role != UserRole.OPERATOR:
        return False
    eligible_grant = (
        active_hospital_grants(user_id, utcnow(), locked=True)
        .where(HospitalAccessGrant.hospital_id == hospital_id)
        .with_only_columns(HospitalAccessGrant.id)
        .limit(1)
        .with_for_update(read=True)
    )
    return session.scalar(eligible_grant) is not None


def require_hospital_access(
    session: Session, user_id: UUID, hospital_id: UUID, *, locked: bool = False
) -> None:
    if not hospital_access_enforced():
        return
    if locked:
        allowed = _has_locked_access(session, user_id, hospital_id)
    else:
        allowed = has_hospital_access(session, user_id, hospital_id)
    if not allowed:
        raise AppError("HOSPITAL_ACCESS_DENIED", "Hospital or environment unavailable", 404)


def require_lease_hospital_access(
    session: Session,
    lease: WorkspaceLease,
    *,
    user_id: UUID | None = None,
    locked: bool = False,
) -> None:
    if not hospital_access_enforced():
        return
    scope = select(RemoteEnvironment.hospital_id).where(
        RemoteEnvironment.id == lease.remote_environment_id
    )
    hospital_id = session.scalar(scope.with_for_update(read=True) if locked else scope)
    if hospital_id is None:
        raise AppError("HOSPITAL_ACCESS_DENIED", "Hospital or environment unavailable", 404)
    require_hospital_access(session, user_id or lease.user_id, hospital_id, locked=locked)
