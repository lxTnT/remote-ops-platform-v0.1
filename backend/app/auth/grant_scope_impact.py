"""Calculate net access for the affected people after a hospital's grant edits."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.api.errors import AppError
from app.api.schema import ApiModel
from app.auth.grant_change import GrantWindow, ImpactPerson, _activity, _current, _impact_actors
from app.auth.hospital_access import hospital_access_enforced, operator_hospital_visibility
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    Hospital,
    HospitalAccessGrant,
    UserRole,
    UserStatus,
)


@dataclass(frozen=True)
class ScopeRuleEdit:
    user_id: UUID | None
    group_id: UUID | None
    before: GrantWindow | None
    after: GrantWindow | None


class ScopeHospitalImpact(ApiModel):
    hospital_id: UUID
    hospital_name: str
    gained: list[ImpactPerson]
    lost: list[ImpactPerson]
    retained: list[ImpactPerson]
    affected_active_leases: int
    affected_active_collaborations: int


def scope_impact(
    session: Session,
    hospital_id: UUID,
    edits: list[ScopeRuleEdit],
    at: datetime,
    *,
    locked: bool = False,
) -> tuple[ScopeHospitalImpact, tuple[object, ...]]:
    """Evaluate the union of all sources before and after one atomic change.

    The caller takes the common writer fence before a locked confirmation. Each
    query here then uses a current read, including rows reached by joins.
    """
    hospital = session.execute(
        _current(
            select(Hospital.name, and_(*operator_hospital_visibility(locked=locked))).where(
                Hospital.id == hospital_id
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
            .where(HospitalAccessGrant.hospital_id == hospital_id)
            .order_by(HospitalAccessGrant.id)
            .execution_options(populate_existing=locked),
            locked,
        )
    ).all()

    target_groups = {edit.group_id for edit in edits if edit.group_id is not None}
    candidates = {edit.user_id for edit in edits if edit.user_id is not None}
    if target_groups:
        candidates.update(
            session.scalars(
                _current(
                    select(AccessGroupMember.user_id)
                    .where(AccessGroupMember.group_id.in_(target_groups))
                    .order_by(AccessGroupMember.group_id, AccessGroupMember.user_id),
                    locked,
                )
            )
        )
    group_ids = target_groups | {rule.group_id for rule in rules if rule.group_id is not None}
    members: dict[UUID, set[UUID]] = defaultdict(set)
    if group_ids and candidates:
        memberships = (
            select(AccessGroupMember.group_id, AccessGroupMember.user_id)
            .where(
                AccessGroupMember.group_id.in_(group_ids), AccessGroupMember.user_id.in_(candidates)
            )
            .order_by(AccessGroupMember.group_id, AccessGroupMember.user_id)
        )
        for group_id, user_id in session.execute(_current(memberships, locked)):
            members[group_id].add(user_id)
    group_ids = target_groups | members.keys()
    groups = (
        dict(
            session.execute(
                _current(
                    select(AccessGroup.id, AccessGroup.enabled)
                    .where(AccessGroup.id.in_(group_ids))
                    .order_by(AccessGroup.id),
                    locked,
                )
            )
            .tuples()
            .all()
        )
        if group_ids
        else {}
    )

    prior_windows = {(rule.user_id, rule.group_id): GrantWindow.from_grant(rule) for rule in rules}
    projected_windows = dict(prior_windows)
    for edit in edits:
        subject = (edit.user_id, edit.group_id)
        if prior_windows.get(subject) != edit.before:
            raise AppError("HOSPITAL_ACCESS_SCOPE_PREVIEW_STALE", "Hospital grant changed", 409)
        if edit.after is None:
            projected_windows.pop(subject, None)
        else:
            projected_windows[subject] = edit.after

    def authorized(windows: dict[tuple[UUID | None, UUID | None], GrantWindow]) -> set[UUID]:
        people: set[UUID] = set()
        for (user_id, group_id), window in windows.items():
            if not window.includes(at):
                continue
            if user_id in candidates and user_id is not None:
                people.add(user_id)
            elif group_id is not None and groups.get(group_id):
                people.update(members.get(group_id, ()))
        return people

    before, after = authorized(prior_windows), authorized(projected_windows)
    actors = (
        session.execute(_current(_impact_actors(candidates), locked)).all() if candidates else []
    )
    lost: list[ImpactPerson] = []
    retained: list[ImpactPerson] = []
    gained: list[ImpactPerson] = []
    lease_affected: set[UUID] = set()
    enforced = hospital_access_enforced()
    for user_id, name, status, role, local, ldap, self_enrolled in actors:
        if not enforced or status != UserStatus.ACTIVE or role != UserRole.OPERATOR:
            continue
        loses_access = user_id in before and user_id not in after
        if loses_access and (ready or not self_enrolled):
            lease_affected.add(user_id)
        if ready:
            person = ImpactPerson(user_id=user_id, name=name, username=local or ldap)
            if loses_access:
                lost.append(person)
            elif user_id in after:
                (retained if user_id in before else gained).append(person)

    leases, collaborations = _activity(session, hospital_id, lease_affected, locked=locked)
    result = ScopeHospitalImpact(
        hospital_id=hospital_id,
        hospital_name=hospital_name,
        gained=gained,
        lost=lost,
        retained=retained,
        affected_active_leases=len(leases),
        affected_active_collaborations=len(collaborations),
    )
    rule_facts = [
        (rule.id, rule.user_id, rule.group_id, rule.starts_at, rule.expires_at)
        for rule in rules
        if rule.user_id in candidates or rule.group_id in group_ids
    ]
    return result, (
        result.model_dump(mode="json"),
        bool(ready),
        enforced,
        sorted(candidates),
        [(gid, enabled, sorted(members.get(gid, ()))) for gid, enabled in groups.items()],
        [tuple(row) for row in actors],
        rule_facts,
        leases,
        collaborations,
    )
