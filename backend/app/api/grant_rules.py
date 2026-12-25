"""Named hospital access policies and their atomic, effective grant projections."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from json import dumps
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import field_validator, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.admin_access import (
    AccessPage,
    AccessWriter,
    AdminUser,
    DBSession,
    GroupName,
    Limit,
    Offset,
    Search,
    _duplicate_flush,
    _ExpectedGrantWindow,
    _grant_audit_summary,
    _no_store,
    _record_change,
    _utc,
    _valid_text,
)
from app.api.errors import AppError, error_response
from app.api.grant_scope import GrantSubject, Token
from app.api.private_search import UserSearch, body_only
from app.api.schema import ApiModel
from app.auth.grant_change import GrantWindow
from app.auth.grant_scope_impact import ScopeHospitalImpact, ScopeRuleEdit, scope_impact
from app.db.models import (
    AccessGroup,
    Hospital,
    HospitalAccessGrant,
    HospitalGrantRule,
    LdapIdentityState,
    LocalCredential,
    User,
    utcnow,
)

router = APIRouter(
    prefix="/api/v1/admin/grant-rules", tags=["access"], dependencies=[Depends(_no_store)]
)


class RuleRequest(_ExpectedGrantWindow):
    rule_id: UUID | None = None
    expected_revision: Token | None = None
    name: GroupName
    subject: GrantSubject
    hospital_ids: list[UUID]

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        return _valid_text(value, multiline=False)

    @model_validator(mode="after")
    def valid_selection(self) -> RuleRequest:
        if (self.rule_id is None) != (self.expected_revision is None):
            raise ValueError("A revision is required when editing a rule")
        if self.rule_id is None and not (1 <= len(self.hospital_ids) <= 100):
            raise ValueError("Select one to 100 hospitals for a new rule")
        if len(set(self.hospital_ids)) != len(self.hospital_ids):
            raise ValueError("Hospital selections must be unique")
        return self


class RuleConfirm(RuleRequest):
    preview_token: Token


class HospitalRef(ApiModel):
    id: UUID
    name: str


class RuleSummary(GrantWindow):
    id: UUID
    name: str
    user_id: UUID | None
    group_id: UUID | None
    subject_name: str
    hospital_count: int


class RuleDetails(RuleSummary):
    hospitals: list[HospitalRef]
    revision_token: str


class RulePreview(ApiModel):
    rule_id: UUID | None
    as_of: datetime
    preview_token: str
    added: list[HospitalRef]
    retained: list[HospitalRef]
    removed: list[HospitalRef]
    impact: list[ScopeHospitalImpact]


class RuleSaved(ApiModel):
    rule_id: UUID
    changed: bool


def _digest(value: object) -> str:
    return sha256(
        dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


def _stale() -> AppError:
    return AppError(
        "GRANT_RULE_PREVIEW_STALE", "Rule or access impact changed; reopen the rule", 409
    )


def _metadata(rule: HospitalGrantRule) -> dict[str, object]:
    return {
        "name": rule.name,
        "user_id": str(rule.user_id) if rule.user_id else None,
        "group_id": str(rule.group_id) if rule.group_id else None,
        "starts_at": rule.starts_at.isoformat() + "Z" if rule.starts_at else None,
        "expires_at": rule.expires_at.isoformat() + "Z" if rule.expires_at else None,
    }


def _rule(session: Session, rule_id: UUID, locked: bool) -> HospitalGrantRule:
    rule = session.get(HospitalGrantRule, rule_id, with_for_update=locked, populate_existing=locked)
    if rule is None:
        raise AppError("GRANT_RULE_NOT_FOUND", "Rule not found", 404)
    return rule


def _members(
    session: Session,
    rule_id: UUID,
    locked: bool,
) -> tuple[dict[UUID, HospitalAccessGrant], dict[UUID, HospitalRef]]:
    stmt = (
        select(HospitalAccessGrant, Hospital.name)
        .join(Hospital, Hospital.id == HospitalAccessGrant.hospital_id)
        .where(HospitalAccessGrant.rule_id == rule_id)
        .order_by(HospitalAccessGrant.hospital_id)
    )
    if locked:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    grants, sites = {}, {}
    for grant, name in session.execute(stmt):
        grants[grant.hospital_id] = grant
        sites[grant.hospital_id] = HospitalRef(id=grant.hospital_id, name=name)
    return grants, sites


def _revision(rule: HospitalGrantRule, owned: dict[UUID, HospitalAccessGrant]) -> str:
    return _digest(
        (
            rule.id,
            rule.is_default,
            _metadata(rule),
            [
                (g.id, g.hospital_id, g.user_id, g.group_id, g.starts_at, g.expires_at)
                for g in owned.values()
            ],
        )
    )


def _summary(
    rule: HospitalGrantRule, name: str, local: str | None, domain: str | None, count: int
) -> RuleSummary:
    subject_name = name
    if rule.user_id is not None:
        if local or domain:
            subject_name = f"{name}（{local or domain} · {'本地账号' if local else '域账号'}）"
        else:
            subject_name = f"{name}（{rule.user_id}）"
    return RuleSummary(
        id=rule.id,
        name=rule.name,
        user_id=rule.user_id,
        group_id=rule.group_id,
        starts_at=rule.starts_at,
        expires_at=rule.expires_at,
        subject_name=subject_name,
        hospital_count=count,
    )


class RuleSearch(UserSearch):
    user_id: UUID | None = None
    group_id: UUID | None = None


@router.post("/search", dependencies=[Depends(body_only)])
def search_rules(
    session: DBSession, admin: AdminUser, filters: RuleSearch
) -> AccessPage[RuleSummary]:
    return list_rules(session, admin, **filters.model_dump())


@router.get("", response_model=AccessPage[RuleSummary])
def list_rules(
    session: DBSession,
    _admin: AdminUser,
    q: Search = "",
    offset: Offset = 0,
    limit: Limit = 20,
    user_id: UUID | None = None,
    group_id: UUID | None = None,
) -> AccessPage[RuleSummary]:
    parent = HospitalGrantRule
    child_count = (
        select(func.count())
        .select_from(HospitalAccessGrant)
        .where(HospitalAccessGrant.rule_id == parent.id)
        .scalar_subquery()
    )
    base = (
        select(
            parent,
            func.coalesce(User.name, AccessGroup.name),
            LocalCredential.username,
            LdapIdentityState.login_name,
            child_count,
        )
        .outerjoin(User, User.id == parent.user_id)
        .outerjoin(AccessGroup, AccessGroup.id == parent.group_id)
        .outerjoin(LocalCredential, LocalCredential.user_id == User.id)
        .outerjoin(LdapIdentityState, LdapIdentityState.user_id == User.id)
    )
    if user_id is not None:
        base = base.where(parent.user_id == user_id)
    if group_id is not None:
        base = base.where(parent.group_id == group_id)
    term = q.strip()
    if term:
        base = base.where(
            or_(
                parent.name.contains(term, autoescape=True),
                User.name.contains(term, autoescape=True),
                AccessGroup.name.contains(term, autoescape=True),
                LocalCredential.username.contains(term, autoescape=True),
                LdapIdentityState.login_name.contains(term, autoescape=True),
            )
        )
    total = session.scalar(
        select(func.count()).select_from(base.with_only_columns(parent.id).subquery())
    )
    rows = session.execute(base.order_by(parent.name, parent.id).offset(offset).limit(limit))
    return AccessPage(
        items=[
            _summary(rule, label, local, domain, count)
            for rule, label, local, domain, count in rows
        ],
        total=total or 0,
        offset=offset,
        limit=limit,
    )


@router.get("/{rule_id}", response_model=RuleDetails)
def get_rule(rule_id: UUID, session: DBSession, _admin: AdminUser) -> RuleDetails:
    rule = _rule(session, rule_id, False)
    owned, sites = _members(session, rule_id, False)
    if rule.user_id is not None:
        label, local, domain = session.execute(
            select(User.name, LocalCredential.username, LdapIdentityState.login_name)
            .outerjoin(LocalCredential, LocalCredential.user_id == User.id)
            .outerjoin(LdapIdentityState, LdapIdentityState.user_id == User.id)
            .where(User.id == rule.user_id)
        ).one()
    else:
        label = session.scalar(select(AccessGroup.name).where(AccessGroup.id == rule.group_id))
        local, domain = None, None
    return RuleDetails(
        **_summary(rule, label or "", local, domain, len(owned)).model_dump(),
        hospitals=list(sites.values()),
        revision_token=_revision(rule, owned),
    )


@dataclass
class RulePlan:
    rule: HospitalGrantRule | None
    owned: dict[UUID, HospitalAccessGrant]
    desired: set[UUID]
    changes: list[UUID]
    window: GrantWindow
    transfer: bool
    preview: RulePreview


class HospitalConflict(Exception):
    def __init__(self, details: list[dict[str, str | None]]):
        super().__init__("Hospital belongs to another rule")
        self.details = details


def _plan(session: Session, actor: UUID, payload: RuleRequest, locked: bool) -> RulePlan:
    rule = None
    owned: dict[UUID, HospitalAccessGrant] = {}
    sites: dict[UUID, HospitalRef] = {}
    revision = None
    if payload.rule_id is not None:
        try:
            rule = _rule(session, payload.rule_id, locked)
        except AppError as exc:
            raise _stale() from exc
        owned, sites = _members(session, rule.id, locked)
        revision = _revision(rule, owned)
        if revision != payload.expected_revision:
            raise _stale()

    desired = set(payload.hospital_ids)
    transfer = rule is not None and (rule.user_id, rule.group_id) != (
        payload.subject.user_id,
        payload.subject.group_id,
    )
    window = GrantWindow(starts_at=_utc(payload.starts_at), expires_at=_utc(payload.expires_at))
    old_ids = set(owned)
    added, retained, removed = desired - old_ids, desired & old_ids, old_ids - desired
    changed = (
        added
        | removed
        | {i for i in retained if transfer or window != GrantWindow.from_grant(owned[i])}
    )
    if len(changed) > 100:
        raise AppError(
            "GRANT_RULE_CHANGE_TOO_LARGE", "At most 100 hospital changes are allowed", 422
        )
    # An inactive operator may still be the owner of historical grants. Permit
    # removing those grants, but require an eligible target for new access.
    if rule is None or transfer or added or (changed & retained):
        payload.subject.validate_target(session, locked)

    new_targets = desired if transfer else added
    if new_targets:
        stmt = (
            select(Hospital.id, Hospital.name)
            .where(Hospital.id.in_(new_targets), Hospital.feishu_record_id.is_not(None))
            .order_by(Hospital.id)
        )
        available = session.execute(stmt.with_for_update() if locked else stmt).all()
        if len(available) != len(new_targets):
            raise AppError(
                "HOSPITAL_NOT_FOUND", "Selected hospital does not exist or is not synced", 404
            )
        sites.update({hid: HospitalRef(id=hid, name=name) for hid, name in available})
        stmt_conflicts = (
            select(
                HospitalAccessGrant.hospital_id, HospitalAccessGrant.rule_id, HospitalGrantRule.name
            )
            .outerjoin(HospitalGrantRule, HospitalGrantRule.id == HospitalAccessGrant.rule_id)
            .where(payload.subject.predicate(), HospitalAccessGrant.hospital_id.in_(new_targets))
            .order_by(HospitalAccessGrant.hospital_id)
        )
        rows = session.execute(stmt_conflicts.with_for_update() if locked else stmt_conflicts).all()
        if rows:
            raise HospitalConflict(
                [
                    {
                        "hospital_id": str(hid),
                        "hospital_name": sites[hid].name,
                        "rule_id": str(owner) if owner else None,
                        "rule_name": owner_name,
                    }
                    for hid, owner, owner_name in rows
                ]
            )

    now = utcnow()
    result = RulePreview(
        rule_id=payload.rule_id,
        as_of=now,
        preview_token="",
        added=[sites[i] for i in sorted(added)],
        retained=[sites[i] for i in sorted(retained)],
        removed=[sites[i] for i in sorted(removed)],
        impact=[],
    )
    facts = []
    for hid in sorted(changed):
        old = owned.get(hid)
        edits = []
        if old is not None and (hid in removed or transfer):
            edits.append(
                ScopeRuleEdit(old.user_id, old.group_id, GrantWindow.from_grant(old), None)
            )
        if hid in desired:
            before = GrantWindow.from_grant(old) if old is not None and not transfer else None
            edits.append(
                ScopeRuleEdit(payload.subject.user_id, payload.subject.group_id, before, window)
            )
        effect, evidence = scope_impact(session, hid, edits, now, locked=locked)
        result.impact.append(effect)
        facts.append(evidence)
    result.preview_token = _digest(
        (
            actor,
            payload.model_dump(mode="json", exclude={"preview_token"}),
            revision,
            result.model_dump(mode="json", exclude={"as_of", "preview_token"}),
            facts,
        )
    )
    return RulePlan(rule, owned, desired, sorted(changed), window, transfer, result)


@router.post("/preview", response_model=RulePreview)
def preview_rule(
    payload: RuleRequest, session: DBSession, admin: AdminUser
) -> RulePreview | JSONResponse:
    try:
        return _plan(session, admin.id, payload, False).preview
    except HospitalConflict as conflict:
        return error_response(
            409,
            "GRANT_RULE_HOSPITAL_CONFLICT",
            "The selected hospitals already have a direct grant for this subject",
            conflict.details,
        )


@router.post("/apply", response_model=RuleSaved)
def apply_rule(payload: RuleConfirm, session: DBSession, admin: AccessWriter) -> RuleSaved:
    try:
        plan = _plan(session, admin.id, payload, True)
    except HospitalConflict as exc:
        raise _stale() from exc
    except AppError as exc:
        if exc.code in {
            "HOSPITAL_NOT_FOUND",
            "ACCESS_OPERATOR_REQUIRED",
            "ACCESS_GROUP_NOT_FOUND",
            "USER_NOT_FOUND",
            "HOSPITAL_ACCESS_SCOPE_PREVIEW_STALE",
        }:
            raise _stale() from exc
        raise
    if not compare_digest(payload.preview_token, plan.preview.preview_token):
        raise _stale()

    created = plan.rule is None
    rule = plan.rule or HospitalGrantRule(id=uuid4())
    before = None if created else _metadata(rule)
    old_window = None if created else (rule.starts_at, rule.expires_at)
    if (
        not created
        and not plan.changes
        and rule.name == payload.name
        and not plan.transfer
        and old_window == (plan.window.starts_at, plan.window.expires_at)
    ):
        return RuleSaved(rule_id=rule.id, changed=False)
    rule.name = payload.name
    rule.user_id, rule.group_id = payload.subject.user_id, payload.subject.group_id
    rule.starts_at, rule.expires_at = plan.window.starts_at, plan.window.expires_at
    rule.is_default = False
    if created:
        session.add(rule)
        session.flush()
    operation_id = uuid4()
    link = {"operation_id": str(operation_id), "rule_id": str(rule.id)}
    for hid in plan.changes:
        old = plan.owned.get(hid)
        if old is not None and (hid not in plan.desired or plan.transfer):
            _record_change(
                session,
                admin,
                "HOSPITAL_ACCESS_GRANT_REVOKED",
                "HOSPITAL_ACCESS_GRANT",
                old.id,
                {**_grant_audit_summary(old), **link},
            )
            session.delete(old)
        if hid not in plan.desired:
            continue
        if old is not None and not plan.transfer:
            prev = _grant_audit_summary(old)
            old.starts_at, old.expires_at = rule.starts_at, rule.expires_at
            action = "HOSPITAL_ACCESS_GRANT_RESCHEDULED"
            grant = old
            extra = {"before_starts_at": prev["starts_at"], "before_expires_at": prev["expires_at"]}
        else:
            grant = HospitalAccessGrant(
                id=uuid4(),
                rule_id=rule.id,
                user_id=rule.user_id,
                group_id=rule.group_id,
                hospital_id=hid,
                starts_at=rule.starts_at,
                expires_at=rule.expires_at,
            )
            session.add(grant)
            action = "HOSPITAL_ACCESS_GRANT_CREATED"
            extra = {}
        _record_change(
            session,
            admin,
            action,
            "HOSPITAL_ACCESS_GRANT",
            grant.id,
            {**_grant_audit_summary(grant), **extra, **link},
        )
    _duplicate_flush(session, "GRANT_RULE_PREVIEW_STALE", "Rule ownership changed after preview")
    _record_change(
        session,
        admin,
        "HOSPITAL_GRANT_RULE_CREATED" if created else "HOSPITAL_GRANT_RULE_UPDATED",
        "HOSPITAL_GRANT_RULE",
        rule.id,
        {
            **link,
            "before": before,
            "after": _metadata(rule),
            "added_hospital_ids": [str(site.id) for site in plan.preview.added],
            "removed_hospital_ids": [str(site.id) for site in plan.preview.removed],
        },
    )
    session.commit()
    return RuleSaved(rule_id=rule.id, changed=True)
