"""Maintain named-rule ownership when a legacy endpoint edits individual hospital grants.

Callers already hold the common authorization writer fence. Locking reads here
also account for transactions whose MySQL read view predates that fence.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AccessGroup, HospitalAccessGrant, HospitalGrantRule, User


def default_rule_id(
    session: Session,
    user_id: UUID | None,
    group_id: UUID | None,
    starts_at: datetime | None,
    expires_at: datetime | None,
) -> UUID:
    """Find or create the system rule for this exact principal and UTC window."""
    existing = session.scalar(
        select(HospitalGrantRule.id)
        .where(
            HospitalGrantRule.user_id == user_id,
            HospitalGrantRule.group_id == group_id,
            HospitalGrantRule.starts_at == starts_at,
            HospitalGrantRule.expires_at == expires_at,
            HospitalGrantRule.is_default.is_(True),
        )
        .with_for_update()
    )
    if existing is not None:
        return existing
    if user_id is not None:
        label = session.scalar(
            select(User.name).where(User.id == user_id).with_for_update(read=True)
        )
    else:
        label = session.scalar(
            select(AccessGroup.name).where(AccessGroup.id == group_id).with_for_update(read=True)
        )
    rule = HospitalGrantRule(
        name=f"{(label or '')[:110]} · 默认授权",
        user_id=user_id,
        group_id=group_id,
        starts_at=starts_at,
        expires_at=expires_at,
        is_default=True,
    )
    session.add(rule)
    session.flush([rule])
    return rule.id


def prune_default_rule(session: Session, rule_id: UUID | None) -> None:
    """Drop an empty system rule. An administrator's named rule can stay empty."""
    if rule_id is None:
        return
    session.flush()
    rule = session.get(HospitalGrantRule, rule_id, with_for_update=True, populate_existing=True)
    if rule is None or not rule.is_default:
        return
    child = session.scalar(
        select(HospitalAccessGrant.id)
        .where(HospitalAccessGrant.rule_id == rule_id)
        .limit(1)
        .with_for_update()
    )
    if child is None:
        session.delete(rule)
        session.flush([rule])


def set_grant_window(
    session: Session,
    grant: HospitalAccessGrant,
    starts_at: datetime | None,
    expires_at: datetime | None,
) -> None:
    """Rehome a single-hospital edit without changing sibling hospitals' terms."""
    previous = grant.rule_id
    if previous is not None:
        rule = session.get(
            HospitalGrantRule, previous, with_for_update=True, populate_existing=True
        )
        sibling = session.scalar(
            select(HospitalAccessGrant.id)
            .where(HospitalAccessGrant.rule_id == previous, HospitalAccessGrant.id != grant.id)
            .limit(1)
            .with_for_update()
        )
        if rule is not None and not rule.is_default and sibling is None:
            # The edit describes the entire explicitly named rule.
            rule.starts_at, rule.expires_at = starts_at, expires_at
            grant.starts_at, grant.expires_at = starts_at, expires_at
            return
    grant.rule_id = default_rule_id(session, grant.user_id, grant.group_id, starts_at, expires_at)
    grant.starts_at, grant.expires_at = starts_at, expires_at
    if grant.rule_id != previous:
        prune_default_rule(session, previous)
