"""Shared evaluation of explicitly configured hospital grants."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from typing import cast
from unicodedata import normalize
from uuid import UUID

from sqlalchemy import ColumnElement, Select, or_, select
from sqlalchemy.orm import InstrumentedAttribute

from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    HospitalAccessGrant,
    User,
    UserStatus,
)


def access_group_name_key(name: str) -> str:
    """Build a portable uniqueness key from the normalized display name."""

    normalized = normalize("NFKC", name).strip().casefold()
    return sha256(normalized.encode("utf-8")).hexdigest()


def active_hospital_grants(
    user_id: UUID, at: datetime
) -> Select[tuple[HospitalAccessGrant, str | None]]:
    """Select the active grant sources for one user at the same UTC instant."""

    if at.tzinfo is not None:
        at = at.astimezone(timezone.utc).replace(tzinfo=None)

    grant = HospitalAccessGrant
    active_user = (
        select(1)
        .where(User.id == user_id, User.status == UserStatus.ACTIVE)
        .correlate(None)
        .exists()
    )
    group_member = (
        select(1)
        .where(AccessGroupMember.group_id == grant.group_id, AccessGroupMember.user_id == user_id)
        .correlate(grant)
        .exists()
    )
    # The outer join returns NULL for direct grants.
    group_name = cast("ColumnElement[str | None]", AccessGroup.name.label("group_name"))
    return (
        select(grant, group_name)
        .outerjoin(AccessGroup, grant.group_id == AccessGroup.id)
        .where(
            active_user,
            or_(grant.starts_at.is_(None), grant.starts_at <= at),
            or_(grant.expires_at.is_(None), grant.expires_at > at),
            or_(grant.user_id == user_id, AccessGroup.enabled.is_(True) & group_member),
        )
        .correlate_except(grant, AccessGroup)
    )


def hospital_grant_predicate(
    user_id: UUID,
    hospital_id: UUID | ColumnElement[UUID] | InstrumentedAttribute[UUID],
    at: datetime,
) -> ColumnElement[bool]:
    """SQL predicate for a particular hospital or an outer hospital column."""

    return (
        active_hospital_grants(user_id, at)
        .where(HospitalAccessGrant.hospital_id == hospital_id)
        .with_only_columns(HospitalAccessGrant.id)
        .exists()
    )
