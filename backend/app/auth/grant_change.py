"""Read the effective user and session impact of changing one hospital rule."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from json import dumps
from typing import Literal, TypeVar
from uuid import UUID

from sqlalchemy import Nullable, Select, and_, or_, select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.api.schema import ApiModel
from app.auth.hospital_access import hospital_access_enforced, operator_hospital_visibility
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    Hospital,
    HospitalAccessGrant,
    LdapIdentityState,
    LocalCredential,
    RemoteEnvironment,
    User,
    UserRole,
    UserStatus,
    WorkspaceCollaboration,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)

GrantAction = Literal["RESCHEDULE", "REVOKE"]
Row = TypeVar("Row", bound=tuple[object, ...])


class GrantWindow(ApiModel):
    starts_at: datetime | None
    expires_at: datetime | None

    def includes(self, at: datetime) -> bool:
        return (self.starts_at is None or self.starts_at <= at) and (
            self.expires_at is None or self.expires_at > at
        )

    @classmethod
    def from_grant(cls, grant: HospitalAccessGrant) -> GrantWindow:
        return cls(starts_at=grant.starts_at, expires_at=grant.expires_at)


class ImpactPerson(ApiModel):
    user_id: UUID
    name: str
    username: str | None


class FutureGrantImpact(ApiModel):
    at: datetime
    lost: list[ImpactPerson]


class GrantChangePreview(ApiModel):
    grant_id: UUID
    hospital_id: UUID
    hospital_name: str
    action: GrantAction
    previous: GrantWindow
    proposed: GrantWindow | None
    as_of: datetime
    preview_token: str
    lost: list[ImpactPerson]
    retained: list[ImpactPerson]
    gained: list[ImpactPerson]
    future_effects: list[FutureGrantImpact]
    affected_active_leases: int
    affected_active_collaborations: int


def _current(statement: Select[Row], locked: bool) -> Select[Row]:
    # The auth dependency can establish a MySQL repeatable-read snapshot before
    # the common writer fence. Reconfirmation must read current rows under it.
    return statement.with_for_update(read=True) if locked else statement


def _impact_actors(
    candidates: set[UUID],
) -> Select[tuple[UUID, str, UserStatus, UserRole, str | None, str | None, bool]]:
    return (
        select(
            User.id,
            User.name,
            User.status,
            User.role,
            Nullable(LocalCredential.username),
            Nullable(LdapIdentityState.login_name),
            LdapIdentityState.self_enrolled_at.is_not(None),
        )
        .outerjoin(LocalCredential, LocalCredential.user_id == User.id)
        .outerjoin(LdapIdentityState, LdapIdentityState.user_id == User.id)
        .where(User.id.in_(candidates))
        .order_by(User.name, User.id)
    )


def _activity(
    session: Session, hospital_id: UUID, affected: set[UUID], *, locked: bool
) -> tuple[list[tuple[UUID, UUID, WorkspaceLeaseStatus]], list[tuple[UUID, UUID, UUID]]]:
    if not affected:
        return [], []
    lease = WorkspaceLease
    env = RemoteEnvironment
    collab = WorkspaceCollaboration
    leases = (
        select(lease.id, lease.user_id, lease.status)
        .join(env, env.id == lease.remote_environment_id)
        .where(
            env.hospital_id == hospital_id,
            lease.user_id.in_(affected),
            lease.status.in_(
                (
                    WorkspaceLeaseStatus.LEASED,
                    WorkspaceLeaseStatus.IN_USE,
                    WorkspaceLeaseStatus.DISCONNECTED,
                )
            ),
        )
        .order_by(lease.id)
    )
    collaborations = (
        select(collab.id, collab.owner_user_id, collab.guest_user_id)
        .join(lease, lease.id == collab.lease_id)
        .join(env, env.id == lease.remote_environment_id)
        .where(
            env.hospital_id == hospital_id,
            collab.active_parent_id.is_not(None),
            collab.state.in_(("active", "switching")),
            or_(
                collab.owner_user_id.in_(affected),
                and_(collab.guest_user_id.in_(affected), collab.guest_left_at.is_(None)),
            ),
        )
        .order_by(collab.id)
    )
    return (
        [tuple(row) for row in session.execute(_current(leases, locked))],
        [tuple(row) for row in session.execute(_current(collaborations, locked))],
    )


def _future_losses(
    previous: GrantWindow,
    proposed: GrantWindow | None,
    alternatives: list[GrantWindow],
    now: datetime,
) -> list[datetime]:
    windows = [previous, *alternatives]
    if proposed is not None:
        windows.append(proposed)
    transitions = sorted(
        {
            timestamp
            for window in windows
            for timestamp in (window.starts_at, window.expires_at)
            if timestamp is not None and timestamp > now
        }
    )

    def loses_at(at: datetime) -> bool:
        return (
            previous.includes(at)
            and (proposed is None or not proposed.includes(at))
            and not any(window.includes(at) for window in alternatives)
        )

    losing = loses_at(now)
    losses = []
    for timestamp in transitions:
        later_losing = loses_at(timestamp)
        if later_losing and not losing:
            losses.append(timestamp)
        losing = later_losing
    return losses


def grant_change_impact(
    session: Session,
    grant: HospitalAccessGrant,
    action: GrantAction,
    proposed: GrantWindow | None,
    actor_id: UUID,
    *,
    locked: bool = False,
) -> GrantChangePreview:
    hospital = session.execute(
        _current(
            select(Hospital.name, and_(*operator_hospital_visibility(locked=locked))).where(
                Hospital.id == grant.hospital_id
            ),
            locked,
        )
    ).one_or_none()
    if hospital is None:
        raise AppError("HOSPITAL_NOT_FOUND", "Hospital not found", 404)
    hospital_name, ready = hospital
    rules = session.scalars(
        _current(
            select(HospitalAccessGrant)
            .where(HospitalAccessGrant.hospital_id == grant.hospital_id)
            .order_by(HospitalAccessGrant.id)
            .execution_options(populate_existing=locked),
            locked,
        )
    ).all()
    group_ids = {rule.group_id for rule in rules if rule.group_id is not None}
    members: dict[UUID, set[UUID]] = defaultdict(set)
    if grant.group_id is not None:
        candidates = set(
            session.scalars(
                _current(
                    select(AccessGroupMember.user_id)
                    .where(AccessGroupMember.group_id == grant.group_id)
                    .order_by(AccessGroupMember.user_id),
                    locked,
                )
            )
        )
    else:
        assert grant.user_id is not None
        candidates = {grant.user_id}

    if group_ids and candidates:
        memberships = (
            select(AccessGroupMember.group_id, AccessGroupMember.user_id)
            .where(
                AccessGroupMember.group_id.in_(group_ids),
                AccessGroupMember.user_id.in_(candidates),
            )
            .order_by(AccessGroupMember.group_id, AccessGroupMember.user_id)
        )
        for group_id, user_id in session.execute(_current(memberships, locked)):
            members[group_id].add(user_id)
    groups = {}
    if group_ids:
        statement = (
            select(AccessGroup.id, AccessGroup.enabled)
            .where(AccessGroup.id.in_(group_ids))
            .order_by(AccessGroup.id)
        )
        groups = {
            group_id: enabled for group_id, enabled in session.execute(_current(statement, locked))
        }
    actors = (
        session.execute(_current(_impact_actors(candidates), locked)).all() if candidates else []
    )

    previous = GrantWindow.from_grant(grant)
    now = utcnow()
    enforced = hospital_access_enforced()
    selected_enabled = grant.group_id is None or groups.get(grant.group_id, False)
    sources: dict[UUID, list[GrantWindow]] = defaultdict(list)
    source_facts = []
    for rule in rules:
        if rule.id == grant.id:
            continue
        if rule.group_id is not None:
            recipients = members[rule.group_id]
            enabled = groups.get(rule.group_id, False)
        elif rule.user_id is not None and rule.user_id in candidates:
            recipients = {rule.user_id}
            enabled = True
        else:
            continue
        if not recipients:
            continue
        window = GrantWindow.from_grant(rule)
        source_facts.append((rule.id, enabled, sorted(recipients), rule.starts_at, rule.expires_at))
        if enabled:
            for user_id in recipients:
                sources[user_id].append(window)

    lost: list[ImpactPerson] = []
    retained: list[ImpactPerson] = []
    gained: list[ImpactPerson] = []
    future: dict[datetime, list[ImpactPerson]] = defaultdict(list)
    lease_affected = set()
    if enforced:
        for user_id, name, status, role, local, ldap, self_enrolled in actors:
            if status != UserStatus.ACTIVE or role != UserRole.OPERATOR:
                continue
            alternatives = sources[user_id]
            other_access = any(window.includes(now) for window in alternatives)
            before = other_access or (selected_enabled and previous.includes(now))
            after = other_access or (
                selected_enabled and proposed is not None and proposed.includes(now)
            )
            person = ImpactPerson(user_id=user_id, name=name, username=local or ldap)
            loses_access = before and not after
            # The release worker applies the directory eligibility check to
            # self-enrolled operators, not to older explicit lease holders.
            if loses_access and (ready or not self_enrolled):
                lease_affected.add(user_id)
            if not ready:
                continue
            if loses_access:
                lost.append(person)
            elif before and after:
                retained.append(person)
            elif after:
                gained.append(person)
            if selected_enabled:
                for timestamp in _future_losses(previous, proposed, alternatives, now):
                    future[timestamp].append(person)

    leases, collaborations = _activity(session, grant.hospital_id, lease_affected, locked=locked)
    result = GrantChangePreview(
        grant_id=grant.id,
        hospital_id=grant.hospital_id,
        hospital_name=hospital_name,
        action=action,
        previous=previous,
        proposed=proposed,
        as_of=now,
        preview_token="",
        lost=lost,
        retained=retained,
        gained=gained,
        future_effects=[
            FutureGrantImpact(at=timestamp, lost=future[timestamp]) for timestamp in sorted(future)
        ],
        affected_active_leases=len(leases),
        affected_active_collaborations=len(collaborations),
    )
    facts = (
        result.model_dump(mode="json", exclude={"as_of", "preview_token"}),
        actor_id,
        grant.user_id,
        grant.group_id,
        bool(ready),
        enforced,
        selected_enabled,
        sorted(candidates),
        [tuple(row) for row in actors],
        source_facts,
        leases,
        collaborations,
    )
    result.preview_token = sha256(dumps(facts, sort_keys=True, default=str).encode()).hexdigest()
    return result
