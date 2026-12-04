"""Preview and atomically apply hospital scope edits and principal handoffs."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from json import dumps
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.api.admin_access import (
    AccessWriter,
    AdminUser,
    DBSession,
    _access_group,
    _delete_grant,
    _duplicate_flush,
    _ExpectedGrantWindow,
    _grant_audit_summary,
    _no_store,
    _operator,
    _record_change,
    _utc,
)
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.auth.grant_change import GrantWindow
from app.auth.grant_rule_storage import default_rule_id, prune_default_rule, set_grant_window
from app.auth.grant_scope_impact import ScopeHospitalImpact, ScopeRuleEdit, scope_impact
from app.db.models import Hospital, HospitalAccessGrant, utcnow

router = APIRouter(
    prefix="/api/v1/admin/hospital-grants",
    tags=["access"],
    dependencies=[Depends(_no_store)],
)


class GrantSubject(ApiModel):
    model_config = ConfigDict(extra="forbid")
    user_id: UUID | None = None
    group_id: UUID | None = None

    @model_validator(mode="after")
    def one_subject(self) -> GrantSubject:
        if (self.user_id is None) == (self.group_id is None):
            raise ValueError("Exactly one user or group is required")
        return self

    def predicate(self) -> ColumnElement[bool]:
        if self.user_id is not None:
            return HospitalAccessGrant.user_id == self.user_id
        return HospitalAccessGrant.group_id == self.group_id

    def validate_target(self, session: Session, locked: bool) -> None:
        if self.user_id is not None:
            _operator(session, self.user_id, lock=locked)
        else:
            assert self.group_id is not None
            _access_group(session, self.group_id, lock=locked)


class ScopeEdit(_ExpectedGrantWindow):
    kind: Literal["SCOPE"]
    subject: GrantSubject
    add_hospital_ids: Annotated[list[UUID], Field(max_length=100)]
    remove_grant_ids: Annotated[list[UUID], Field(max_length=100)]

    @model_validator(mode="after")
    def unique_selections(self) -> ScopeEdit:
        if len(set(self.add_hospital_ids)) != len(self.add_hospital_ids) or len(
            set(self.remove_grant_ids)
        ) != len(self.remove_grant_ids):
            raise ValueError("Selections must be unique")
        return self


class Transfer(ApiModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["TRANSFER"]
    source_grant_id: UUID
    target: GrantSubject
    conflict_policy: Literal["KEEP_TARGET", "USE_SOURCE"] | None = None


Token = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class ScopeEditConfirm(ScopeEdit):
    preview_token: Token


class TransferConfirm(Transfer):
    preview_token: Token


class ScopeRow(GrantWindow):
    hospital_id: UUID
    hospital_name: str
    disposition: Literal["ADD", "REMOVE", "KEEP", "UPDATE"]
    grant_id: UUID | None
    user_id: UUID | None
    group_id: UUID | None


class WindowConflict(ApiModel):
    source_window: GrantWindow
    target_window: GrantWindow


class ScopePreview(ApiModel):
    requires_choice: bool
    preview_token: str
    as_of: datetime
    rows: list[ScopeRow]
    conflict: WindowConflict | None
    impact: list[ScopeHospitalImpact]


class ScopeResult(ApiModel):
    changed: bool
    operation_id: UUID | None


@dataclass
class Plan:
    rows: list[ScopeRow]
    existing: dict[UUID, HospitalAccessGrant]
    conflict: WindowConflict | None = None
    requires_choice: bool = False


def _row(
    grant: HospitalAccessGrant, name: str, disposition: Literal["REMOVE", "KEEP", "UPDATE"]
) -> ScopeRow:
    return ScopeRow(
        hospital_id=grant.hospital_id,
        hospital_name=name,
        disposition=disposition,
        grant_id=grant.id,
        user_id=grant.user_id,
        group_id=grant.group_id,
        starts_at=grant.starts_at,
        expires_at=grant.expires_at,
    )


def _new_row(hospital_id: UUID, name: str, target: GrantSubject, window: GrantWindow) -> ScopeRow:
    return ScopeRow(
        hospital_id=hospital_id,
        hospital_name=name,
        disposition="ADD",
        grant_id=None,
        user_id=target.user_id,
        group_id=target.group_id,
        starts_at=window.starts_at,
        expires_at=window.expires_at,
    )


def _stale() -> AppError:
    return AppError(
        "HOSPITAL_ACCESS_SCOPE_PREVIEW_STALE", "Access scope changed after preview", 409
    )


def _scope_plan(payload: ScopeEdit, session: Session, locked: bool) -> Plan:
    payload.subject.validate_target(session, locked)
    query = (
        select(HospitalAccessGrant, Hospital.name)
        .join(Hospital, Hospital.id == HospitalAccessGrant.hospital_id)
        .where(payload.subject.predicate())
        .order_by(HospitalAccessGrant.hospital_id)
    )
    if locked:
        query = query.with_for_update().execution_options(populate_existing=True)
    grants = session.execute(query).all()
    existing = {grant.id: grant for grant, _ in grants}
    remove = set(payload.remove_grant_ids)
    if remove - existing.keys():
        # Do not expose whether an unknown grant belongs to another subject.
        raise _stale()
    add = set(payload.add_hospital_ids)
    if any(existing[grant_id].hospital_id in add for grant_id in remove):
        raise AppError(
            "HOSPITAL_ACCESS_SCOPE_OVERLAP", "A hospital cannot be both added and removed", 422
        )
    new_ids = add - {grant.hospital_id for grant in existing.values()}
    if len(new_ids) + len(remove) > 100:
        raise AppError("HOSPITAL_ACCESS_SCOPE_TOO_LARGE", "At most 100 changes are allowed", 422)
    rows = [_row(grant, name, "REMOVE" if grant.id in remove else "KEEP") for grant, name in grants]
    if new_ids:
        hospitals = (
            select(Hospital.id, Hospital.name)
            .where(Hospital.id.in_(new_ids), Hospital.feishu_record_id.is_not(None))
            .order_by(Hospital.id)
        )
        sites = session.execute(hospitals.with_for_update() if locked else hospitals).all()
        if len(sites) != len(new_ids):
            raise AppError("HOSPITAL_NOT_FOUND", "One or more synced hospitals were not found", 404)
        window = GrantWindow(starts_at=_utc(payload.starts_at), expires_at=_utc(payload.expires_at))
        rows.extend(_new_row(site_id, name, payload.subject, window) for site_id, name in sites)
    return Plan(rows, existing)


def _transfer_plan(payload: Transfer, session: Session, locked: bool) -> Plan:
    payload.target.validate_target(session, locked)
    source = session.get(
        HospitalAccessGrant,
        payload.source_grant_id,
        with_for_update=locked,
        populate_existing=locked,
    )
    if source is None:
        raise AppError("HOSPITAL_ACCESS_GRANT_NOT_FOUND", "Source grant not found", 404)
    if (source.user_id, source.group_id) == (payload.target.user_id, payload.target.group_id):
        raise AppError("HOSPITAL_ACCESS_TRANSFER_SAME_SUBJECT", "Select another recipient", 422)
    hospital = session.get(
        Hospital, source.hospital_id, with_for_update=locked, populate_existing=locked
    )
    assert hospital is not None  # The grant references this row through a foreign key.
    query = select(HospitalAccessGrant).where(
        payload.target.predicate(), HospitalAccessGrant.hospital_id == source.hospital_id
    )
    target = session.scalar(
        query.with_for_update().execution_options(populate_existing=True) if locked else query
    )
    rows = [_row(source, hospital.name, "REMOVE")]
    old = GrantWindow.from_grant(source)
    existing = {source.id: source}
    if target is None:
        if hospital.feishu_record_id is None:
            raise AppError("HOSPITAL_NOT_FOUND", "Synced hospital not found", 404)
        rows.append(_new_row(hospital.id, hospital.name, payload.target, old))
        return Plan(rows, existing)
    existing[target.id] = target
    current = GrantWindow.from_grant(target)
    conflict = WindowConflict(source_window=old, target_window=current)
    if payload.conflict_policy == "USE_SOURCE" and current != old:
        target_row = _row(target, hospital.name, "UPDATE")
        target_row.starts_at, target_row.expires_at = old.starts_at, old.expires_at
    else:
        target_row = _row(target, hospital.name, "KEEP")
    rows.append(target_row)
    return Plan(rows, existing, conflict, payload.conflict_policy is None)


def _preview(
    session: Session, actor_id: UUID, payload: ScopeEdit | Transfer, *, locked: bool
) -> tuple[Plan, ScopePreview]:
    try:
        plan = (
            _scope_plan(payload, session, locked)
            if isinstance(payload, ScopeEdit)
            else _transfer_plan(payload, session, locked)
        )
    except AppError as exc:
        if locked and exc.code in {
            "HOSPITAL_ACCESS_GRANT_NOT_FOUND",
            "USER_NOT_FOUND",
            "ACCESS_GROUP_NOT_FOUND",
            "HOSPITAL_NOT_FOUND",
            "ACCESS_OPERATOR_REQUIRED",
        }:
            raise _stale() from exc
        raise

    now = utcnow()
    by_hospital: dict[UUID, list[ScopeRuleEdit]] = defaultdict(list)
    for row in plan.rows:
        if plan.requires_choice or (row.disposition == "KEEP" and isinstance(payload, ScopeEdit)):
            continue
        grant = plan.existing[row.grant_id] if row.grant_id is not None else None
        by_hospital[row.hospital_id].append(
            ScopeRuleEdit(
                user_id=row.user_id,
                group_id=row.group_id,
                before=GrantWindow.from_grant(grant) if grant is not None else None,
                after=None
                if row.disposition == "REMOVE"
                else GrantWindow(starts_at=row.starts_at, expires_at=row.expires_at),
            )
        )
    output = ScopePreview(
        requires_choice=plan.requires_choice,
        preview_token="",
        as_of=now,
        rows=plan.rows,
        conflict=plan.conflict,
        impact=[],
    )
    facts = []
    for hospital_id in sorted(by_hospital):
        effect, evidence = scope_impact(
            session, hospital_id, by_hospital[hospital_id], now, locked=locked
        )
        output.impact.append(effect)
        facts.append(evidence)
    fingerprint = (
        actor_id,
        payload.model_dump(mode="json", exclude={"preview_token"}),
        output.model_dump(mode="json", exclude={"as_of", "preview_token"}),
        facts,
    )
    output.preview_token = sha256(
        dumps(fingerprint, sort_keys=True, default=str).encode()
    ).hexdigest()
    return plan, output


@router.post("/scope-preview", response_model=ScopePreview)
def preview_scope(
    payload: Annotated[ScopeEdit | Transfer, Field(discriminator="kind")],
    session: DBSession,
    admin: AdminUser,
) -> ScopePreview:
    return _preview(session, admin.id, payload, locked=False)[1]


@router.post("/scope-apply", response_model=ScopeResult)
def apply_scope(
    payload: Annotated[ScopeEditConfirm | TransferConfirm, Field(discriminator="kind")],
    session: DBSession,
    admin: AccessWriter,
) -> ScopeResult:
    plan, result = _preview(session, admin.id, payload, locked=True)
    if plan.requires_choice or not compare_digest(payload.preview_token, result.preview_token):
        raise _stale()
    if all(row.disposition == "KEEP" for row in plan.rows):
        return ScopeResult(changed=False, operation_id=None)

    operation_id = uuid4()
    transfer_target_id: UUID | None = None
    new_owner_id: UUID | None = None
    removed_owners: set[UUID] = set()
    for row in plan.rows:
        if row.disposition == "KEEP":
            transfer_target_id = row.grant_id
            continue
        if row.disposition == "ADD":
            if new_owner_id is None:
                new_owner_id = default_rule_id(
                    session, row.user_id, row.group_id, row.starts_at, row.expires_at
                )
            grant = HospitalAccessGrant(
                id=uuid4(),
                rule_id=new_owner_id,
                hospital_id=row.hospital_id,
                user_id=row.user_id,
                group_id=row.group_id,
                starts_at=row.starts_at,
                expires_at=row.expires_at,
            )
            session.add(grant)
            transfer_target_id = grant.id
            action = "HOSPITAL_ACCESS_GRANT_CREATED"
            summary = _grant_audit_summary(grant)
        else:
            assert row.grant_id is not None
            grant = plan.existing[row.grant_id]
            if row.disposition == "REMOVE":
                if grant.rule_id is not None:
                    removed_owners.add(grant.rule_id)
                _delete_grant(session, admin, grant, operation_id=operation_id, cleanup_rule=False)
                continue
            previous = _grant_audit_summary(grant)
            set_grant_window(session, grant, row.starts_at, row.expires_at)
            transfer_target_id = grant.id
            action = "HOSPITAL_ACCESS_GRANT_RESCHEDULED"
            summary = {
                **_grant_audit_summary(grant),
                "before_starts_at": previous["starts_at"],
                "before_expires_at": previous["expires_at"],
            }
        _record_change(
            session,
            admin,
            action,
            "HOSPITAL_ACCESS_GRANT",
            grant.id,
            {**summary, "operation_id": str(operation_id)},
        )

    if isinstance(payload, Transfer):
        assert transfer_target_id is not None
        source = plan.existing[payload.source_grant_id]
        _record_change(
            session,
            admin,
            "HOSPITAL_ACCESS_GRANT_TRANSFERRED",
            "HOSPITAL_ACCESS_GRANT",
            source.id,
            {
                "hospital_id": str(source.hospital_id),
                "source_grant_id": str(source.id),
                "target_grant_id": str(transfer_target_id),
                "operation_id": str(operation_id),
                "from_user_id": str(source.user_id) if source.user_id else None,
                "from_group_id": str(source.group_id) if source.group_id else None,
                "to_user_id": str(payload.target.user_id) if payload.target.user_id else None,
                "to_group_id": str(payload.target.group_id) if payload.target.group_id else None,
            },
        )
    _duplicate_flush(
        session, "HOSPITAL_ACCESS_SCOPE_PREVIEW_STALE", "Access scope changed after preview"
    )
    for owner in sorted(removed_owners):
        prune_default_rule(session, owner)
    session.commit()
    return ScopeResult(changed=True, operation_id=operation_id)
