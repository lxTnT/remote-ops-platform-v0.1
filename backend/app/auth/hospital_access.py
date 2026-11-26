"""Shared evaluation of explicitly configured hospital grants."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from typing import cast
from unicodedata import normalize
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, or_, select, true
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from app.api.errors import AppError
from app.auth.admin_guard import lock_admin_guard
from app.core.config import get_settings
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    Hospital,
    HospitalAccessGrant,
    LdapIdentityState,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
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


def grant_in_effect_at(at: datetime) -> ColumnElement[bool]:
    if at.tzinfo is not None:
        at = at.astimezone(timezone.utc).replace(tzinfo=None)
    grant = HospitalAccessGrant
    return and_(
        or_(grant.starts_at.is_(None), grant.starts_at <= at),
        or_(grant.expires_at.is_(None), grant.expires_at > at),
    )


def active_hospital_grants(
    user_id: ScopeId, at: datetime, *, locked: bool = False
) -> Select[tuple[HospitalAccessGrant, str | None]]:
    """Select the active grant sources for one user at the same UTC instant."""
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
            grant_in_effect_at(at),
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


def hospital_has_remote_environment(
    status: RemoteEnvironmentStatus | None = None, *, locked: bool = False
) -> ColumnElement[bool]:
    environments = select(RemoteEnvironment.id).where(RemoteEnvironment.hospital_id == Hospital.id)
    if status is not None:
        environments = environments.where(RemoteEnvironment.status == status)
    if locked:
        environments = environments.with_for_update(read=True)
    return environments.correlate(Hospital).exists()


def operator_hospital_visibility(*, locked: bool = False) -> tuple[ColumnElement[bool], ...]:
    return (
        Hospital.feishu_record_id.is_not(None),
        Hospital.enabled.is_(True),
        hospital_has_remote_environment(RemoteEnvironmentStatus.ENABLED, locked=locked),
    )


def has_visible_granted_hospital(user_id: ScopeId, at: datetime) -> ColumnElement[bool]:
    """Use the directory eligibility rules both at sign-in and in the admin waiting list."""
    return (
        select(Hospital.id)
        .where(*operator_hospital_visibility(), hospital_grant_predicate(user_id, Hospital.id, at))
        .correlate_except(Hospital)
        .exists()
    )


def _lease_hospital_eligibility(
    user_id: ScopeId, hospital_id: ScopeId, *, locked: bool = False
) -> ColumnElement[bool]:
    """Self-enrolled operators can only retain access to directory-eligible hospitals."""

    actor = aliased(User)
    self_enrolled = (
        select(LdapIdentityState.user_id)
        .join(actor, actor.id == LdapIdentityState.user_id)
        .where(
            LdapIdentityState.user_id == user_id,
            LdapIdentityState.self_enrolled_at.is_not(None),
            actor.role == UserRole.OPERATOR,
        )
        .correlate_except(LdapIdentityState, actor)
    )
    eligible = (
        select(Hospital.id)
        .where(Hospital.id == hospital_id, *operator_hospital_visibility(locked=locked))
        .correlate_except(Hospital)
    )
    if locked:
        self_enrolled = self_enrolled.with_for_update(read=True)
        eligible = eligible.with_for_update(read=True)
    return or_(~self_enrolled.exists(), eligible.exists())


def hospital_scope_filter(
    user_id: ScopeId,
    hospital_id: ScopeId,
    *,
    at: datetime | None = None,
    for_lease: bool = False,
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
    scope = or_(admin, hospital_grant_predicate(user_id, hospital_id, at or utcnow()))
    return and_(scope, _lease_hospital_eligibility(user_id, hospital_id)) if for_lease else scope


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
    actor_id = user_id or lease.user_id
    if locked:
        permitted = _has_locked_access(session, actor_id, hospital_id) and session.scalar(
            select(_lease_hospital_eligibility(actor_id, hospital_id, locked=True))
        )
    else:
        permitted = session.scalar(
            select(hospital_scope_filter(actor_id, hospital_id, for_lease=True))
        )
    if not permitted:
        raise AppError("HOSPITAL_ACCESS_DENIED", "Hospital or environment unavailable", 404)
