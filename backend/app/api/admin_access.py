"""Administrator configuration and preview for hospital access grants."""

from __future__ import annotations

from datetime import datetime, timezone
from hmac import compare_digest
from typing import Annotated, Generic, Literal, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import (
    AwareDatetime,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.auth import domain_access_pending, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.private_search import UserSearch, body_only
from app.api.schema import ApiModel
from app.auth.admin_guard import lock_admin_guard, require_locked_admin
from app.auth.grant_change import GrantAction, GrantChangePreview, GrantWindow, grant_change_impact
from app.auth.grant_rule_storage import default_rule_id, prune_default_rule, set_grant_window
from app.auth.hospital_access import (
    access_group_name_key,
    active_hospital_grants,
    grant_in_effect_at,
    hospital_access_enforced,
    hospital_grant_predicate,
    operator_hospital_visibility,
)
from app.core.config import get_settings
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    AuditLog,
    Hospital,
    HospitalAccessGrant,
    LdapIdentityState,
    LocalCredential,
    User,
    UserIdentityProvider,
    UserRole,
    UserStatus,
    utcnow,
)

DBSession = Annotated[Session, Depends(get_db)]
AdminUser = Annotated[User, Depends(require_admin)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
Limit = Annotated[int, Query(ge=1, le=100)]
Search = Annotated[str, Query(max_length=320)]
GroupName = Annotated[str, StringConstraints(min_length=1, max_length=120, strip_whitespace=True)]
GroupDescription = Annotated[str, StringConstraints(max_length=500)]
Item = TypeVar("Item")


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/v1/admin", tags=["access"], dependencies=[Depends(_no_store)])


class AccessPage(ApiModel, Generic[Item]):
    items: list[Item]
    total: int
    offset: int
    limit: int


class AccessGroupResult(ApiModel):
    id: UUID
    name: str
    description: str | None
    enabled: bool
    member_count: int


class AccessGroupPage(AccessPage[AccessGroupResult]):
    enforced: bool


class AccessMemberResult(ApiModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    role: UserRole
    status: UserStatus
    username: str | None = None
    auth_provider: UserIdentityProvider | None = None


class HospitalGrantResult(ApiModel):
    id: UUID
    hospital_id: UUID
    hospital_name: str
    user_id: UUID | None
    group_id: UUID | None
    starts_at: datetime | None
    expires_at: datetime | None


class ListedHospitalGrant(HospitalGrantResult):
    principal_name: str
    principal_username: str | None
    principal_provider: UserIdentityProvider | None
    effective_now: bool
    hospital_ready: bool


class BatchGrantItem(ApiModel):
    hospital_id: UUID
    hospital_name: str
    disposition: Literal["CREATE", "CREATED", "EXISTS"]
    grant_id: UUID | None
    starts_at: datetime | None
    expires_at: datetime | None
    effective_now: bool
    hospital_ready: bool


class BatchGrantResult(ApiModel):
    items: list[BatchGrantItem]


class GroupJoinPreview(ApiModel):
    group_enabled: bool
    already_member: bool
    current_visible_total: int
    projected_visible_total: int
    added_visible_total: int
    configured_hospital_total: int


class AccessGroupSource(ApiModel):
    id: UUID
    name: str


class HospitalAccessItem(ApiModel):
    hospital_id: UUID
    hospital_name: str
    hospital_enabled: bool
    direct: bool
    groups: list[AccessGroupSource]


class HospitalAccessPreview(AccessPage[HospitalAccessItem]):
    user_id: UUID
    global_admin: bool


class ChangeResult(ApiModel):
    changed: bool


def _valid_text(value: str, *, multiline: bool) -> str:
    text = value.strip()
    allowed = {"\r", "\n", "\t"} if multiline else set()
    if any((ord(char) < 32 or ord(char) == 127) and char not in allowed for char in text):
        raise ValueError("Control characters are not allowed")
    try:
        text.encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("Text must be valid UTF-8") from exc
    return text


class GroupCreate(ApiModel):
    model_config = ConfigDict(extra="forbid")

    name: GroupName
    description: GroupDescription | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        text = _valid_text(value, multiline=False)
        if not text:
            raise ValueError("Group name is required")
        return text

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return (_valid_text(value, multiline=True) or None) if value is not None else None


class GroupUpdate(ApiModel):
    model_config = ConfigDict(extra="forbid")

    name: GroupName | None = None
    description: GroupDescription | None = None
    enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("Group name is required")
        return GroupCreate.validate_name(value)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return GroupCreate.validate_description(value)

    @field_validator("enabled")
    @classmethod
    def validate_enabled(cls, value: bool | None) -> bool:
        if value is None:
            raise ValueError("Enabled is required when supplied")
        return value


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    try:
        utc = value.astimezone(timezone.utc).replace(tzinfo=None)
    except OverflowError as exc:
        raise ValueError("Timestamp is outside the supported range") from exc
    if utc.year < 1000:
        raise ValueError("Timestamp is outside the supported range")
    return utc


class _GrantPrincipalAndWindow(ApiModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UUID | None = None
    group_id: UUID | None = None
    starts_at: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def valid_grant(self) -> _GrantPrincipalAndWindow:
        if (self.user_id is None) == (self.group_id is None):
            raise ValueError("Exactly one user or group is required")
        start, end = _utc(self.starts_at), _utc(self.expires_at)
        if start is not None and end is not None and end <= start:
            raise ValueError("Expiry must be later than the start")
        return self


class GrantCreate(_GrantPrincipalAndWindow):
    hospital_id: UUID


class GrantBatchCreate(_GrantPrincipalAndWindow):
    hospital_ids: Annotated[list[UUID], Field(min_length=1, max_length=100)]

    @field_validator("hospital_ids")
    @classmethod
    def unique_hospitals(cls, ids: list[UUID]) -> list[UUID]:
        if len(set(ids)) != len(ids):
            raise ValueError("Each hospital may appear only once")
        return ids


class _ExpectedGrantWindow(ApiModel):
    model_config = ConfigDict(extra="forbid")

    starts_at: AwareDatetime | None
    expires_at: AwareDatetime | None

    @model_validator(mode="after")
    def valid_window(self) -> _ExpectedGrantWindow:
        start, end = _utc(self.starts_at), _utc(self.expires_at)
        if start is not None and end is not None and end <= start:
            raise ValueError("Expiry must be later than the start")
        return self


class GrantBatchSave(GrantBatchCreate):
    expected_existing_grants: Annotated[dict[UUID, UUID], Field(max_length=100)]
    expected_existing_windows: (
        Annotated[dict[UUID, _ExpectedGrantWindow], Field(max_length=100)] | None
    ) = None

    @model_validator(mode="after")
    def expected_hospitals_are_selected(self) -> GrantBatchSave:
        if self.expected_existing_grants.keys() - set(self.hospital_ids):
            raise ValueError("Expected existing grants must refer to selected hospitals")
        if (
            self.expected_existing_windows is not None
            and self.expected_existing_windows.keys() != self.expected_existing_grants.keys()
        ):
            raise ValueError("Expected grant windows must match the expected grant records")
        return self


class GrantChangeRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    action: GrantAction
    starts_at: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def valid_action(self) -> GrantChangeRequest:
        dates = self.model_fields_set & {"starts_at", "expires_at"}
        if self.action == "REVOKE":
            if dates:
                raise ValueError("A revoke request cannot include grant dates")
        else:
            if len(dates) != 2:
                raise ValueError("Both grant dates must be supplied when rescheduling")
            start, end = _utc(self.starts_at), _utc(self.expires_at)
            if start is not None and end is not None and end <= start:
                raise ValueError("Expiry must be later than the start")
        return self

    def proposed_window(self) -> GrantWindow | None:
        if self.action == "REVOKE":
            return None
        return GrantWindow(starts_at=_utc(self.starts_at), expires_at=_utc(self.expires_at))


class GrantChangeConfirm(GrantChangeRequest):
    preview_token: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


def _lock_writer(session: DBSession, admin: AdminUser) -> User:
    lock_admin_guard(session)
    require_locked_admin(session, admin.id)
    return admin


AccessWriter = Annotated[User, Depends(_lock_writer)]


def _access_group(session: Session, group_id: UUID, *, lock: bool = False) -> AccessGroup:
    statement = select(AccessGroup).where(AccessGroup.id == group_id)
    group = session.scalar(statement.with_for_update() if lock else statement)
    if group is None:
        raise AppError("ACCESS_GROUP_NOT_FOUND", "User group not found", 404)
    return group


def _user(session: Session, user_id: UUID, *, lock: bool = False) -> User:
    statement = select(User).where(User.id == user_id)
    user = session.scalar(statement.with_for_update() if lock else statement)
    if user is None:
        raise AppError("USER_NOT_FOUND", "User not found", 404)
    return user


def _operator(session: Session, user_id: UUID, *, lock: bool = True) -> User:
    user = _user(session, user_id, lock=lock)
    if user.role != UserRole.OPERATOR or user.status != UserStatus.ACTIVE:
        raise AppError("ACCESS_OPERATOR_REQUIRED", "An active operator is required", 422)
    return user


def _group_response(group: AccessGroup, member_count: int) -> AccessGroupResult:
    return AccessGroupResult(
        id=group.id,
        name=group.name,
        description=group.description,
        enabled=group.enabled,
        member_count=member_count,
    )


def _grant_response(grant: HospitalAccessGrant, hospital_name: str) -> HospitalGrantResult:
    return HospitalGrantResult(
        id=grant.id,
        hospital_id=grant.hospital_id,
        hospital_name=hospital_name,
        user_id=grant.user_id,
        group_id=grant.group_id,
        starts_at=grant.starts_at,
        expires_at=grant.expires_at,
    )


def _record_change(
    session: Session,
    admin: User,
    action: str,
    object_type: str,
    object_id: UUID,
    summary: dict[str, object] | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=admin.id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            result="SUCCESS",
            change_summary=summary,
        )
    )


def _duplicate_flush(session: Session, code: str, message: str) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        sqlite_name = getattr(exc.orig, "sqlite_errorname", None)
        args = getattr(exc.orig, "args", ())
        if sqlite_name == "SQLITE_CONSTRAINT_UNIQUE" or (args and args[0] == 1062):
            raise AppError(code, message, 409) from exc
        raise


class GroupSearch(UserSearch):
    group_id: UUID | None = None


@router.post("/access-groups/search", dependencies=[Depends(body_only)])
def search_groups(session: DBSession, admin: AdminUser, filters: GroupSearch) -> AccessGroupPage:
    return list_groups(session, admin, **filters.model_dump())


@router.get("/access-groups", response_model=AccessGroupPage)
def list_groups(
    session: DBSession,
    _admin: AdminUser,
    offset: Offset = 0,
    limit: Limit = 50,
    q: Search = "",
    group_id: UUID | None = None,
) -> AccessGroupPage:
    counts = (
        select(func.count())
        .select_from(AccessGroupMember)
        .where(AccessGroupMember.group_id == AccessGroup.id)
        .scalar_subquery()
    )
    base = select(AccessGroup)
    if q.strip():
        base = base.where(AccessGroup.name.icontains(q.strip(), autoescape=True))
    if group_id is not None:
        base = base.where(AccessGroup.id == group_id)
    groups = session.execute(
        base.add_columns(counts)
        .order_by(AccessGroup.name, AccessGroup.id)
        .offset(offset)
        .limit(limit)
    ).all()
    total = session.scalar(select(func.count()).select_from(base.subquery()))
    return AccessGroupPage(
        items=[_group_response(group, count) for group, count in groups],
        total=total or 0,
        offset=offset,
        limit=limit,
        enforced=hospital_access_enforced(),
    )


@router.post("/access-groups", response_model=AccessGroupResult, status_code=201)
def create_group(
    payload: GroupCreate, session: DBSession, admin: AccessWriter
) -> AccessGroupResult:
    group = AccessGroup(
        name=payload.name,
        name_key=access_group_name_key(payload.name),
        description=payload.description,
        enabled=True,
    )
    session.add(group)
    _duplicate_flush(session, "ACCESS_GROUP_NAME_CONFLICT", "User group name already exists")
    _record_change(
        session,
        admin,
        "ACCESS_GROUP_CREATED",
        "ACCESS_GROUP",
        group.id,
        {"enabled_after": group.enabled},
    )
    result = _group_response(group, 0)
    session.commit()
    return result


@router.patch("/access-groups/{group_id}", response_model=AccessGroupResult)
def update_group(
    group_id: UUID, payload: GroupUpdate, session: DBSession, admin: AccessWriter
) -> AccessGroupResult:
    group = _access_group(session, group_id, lock=True)
    changes = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if getattr(group, key) != value
    }
    if changes:
        enabled_before = group.enabled
        for key, value in changes.items():
            setattr(group, key, value)
        if "name" in changes:
            group.name_key = access_group_name_key(group.name)
        _duplicate_flush(session, "ACCESS_GROUP_NAME_CONFLICT", "User group name already exists")
        summary: dict[str, object] = {"fields": sorted(changes)}
        if "enabled" in changes:
            summary.update(enabled_before=enabled_before, enabled_after=group.enabled)
        _record_change(
            session,
            admin,
            "ACCESS_GROUP_UPDATED",
            "ACCESS_GROUP",
            group.id,
            summary,
        )
    count = session.scalar(
        select(func.count())
        .select_from(AccessGroupMember)
        .where(AccessGroupMember.group_id == group_id)
    )
    result = _group_response(group, count or 0)
    session.commit()
    return result


@router.get("/access-groups/{group_id}/members", response_model=AccessPage[AccessMemberResult])
def list_members(
    group_id: UUID, session: DBSession, _admin: AdminUser, offset: Offset = 0, limit: Limit = 50
) -> AccessPage[AccessMemberResult]:
    _access_group(session, group_id)
    base = (
        select(User)
        .join(AccessGroupMember, AccessGroupMember.user_id == User.id)
        .where(AccessGroupMember.group_id == group_id)
    )
    total = session.scalar(select(func.count()).select_from(base.subquery()))
    rows = session.execute(
        base.outerjoin(LocalCredential, LocalCredential.user_id == User.id)
        .outerjoin(LdapIdentityState, LdapIdentityState.user_id == User.id)
        .add_columns(LocalCredential.username, LdapIdentityState.login_name)
        .order_by(User.name, User.id)
        .offset(offset)
        .limit(limit)
    )
    return AccessPage(
        items=[
            AccessMemberResult(
                id=user.id,
                name=user.name,
                role=user.role,
                status=user.status,
                username=local or ldap,
                auth_provider=_provider(local, ldap),
            )
            for user, local, ldap in rows
        ],
        total=total or 0,
        offset=offset,
        limit=limit,
    )


@router.get("/access-groups/{group_id}/join-preview", response_model=GroupJoinPreview)
def preview_group_join(
    group_id: UUID, user_id: UUID, session: DBSession, _admin: AdminUser
) -> GroupJoinPreview:
    group = _access_group(session, group_id)
    user = _operator(session, user_id, lock=False)
    already_member = session.get(AccessGroupMember, (group_id, user_id)) is not None
    eligible = select(func.count()).select_from(Hospital).where(*operator_hospital_visibility())
    configured = (
        select(func.count())
        .select_from(HospitalAccessGrant)
        .where(HospitalAccessGrant.group_id == group_id)
    )
    configured_total = session.scalar(configured) or 0
    settings = get_settings()
    now = utcnow()
    added = 0
    if settings.hospital_access_enforced:
        existing_scope = hospital_grant_predicate(user_id, Hospital.id, now)
        current = session.scalar(eligible.where(existing_scope)) or 0
        if group.enabled and not already_member:
            group_scope = (
                select(HospitalAccessGrant.id)
                .where(
                    HospitalAccessGrant.group_id == group_id,
                    HospitalAccessGrant.hospital_id == Hospital.id,
                    grant_in_effect_at(now),
                )
                .correlate(Hospital)
                .exists()
            )
            added = session.scalar(eligible.where(group_scope, ~existing_scope)) or 0
    else:
        current = (
            0
            if domain_access_pending(session, user, settings, at=now)
            else session.scalar(eligible) or 0
        )
    return GroupJoinPreview(
        group_enabled=group.enabled,
        already_member=already_member,
        current_visible_total=current,
        projected_visible_total=current + added,
        added_visible_total=added,
        configured_hospital_total=configured_total,
    )


@router.put("/access-groups/{group_id}/members/{user_id}", response_model=ChangeResult)
def add_member(
    group_id: UUID, user_id: UUID, session: DBSession, admin: AccessWriter
) -> ChangeResult:
    _access_group(session, group_id, lock=True)
    _operator(session, user_id)
    member = session.get(AccessGroupMember, (group_id, user_id), with_for_update=True)
    if member is not None:
        return ChangeResult(changed=False)
    session.add(AccessGroupMember(group_id=group_id, user_id=user_id))
    _record_change(
        session,
        admin,
        "ACCESS_GROUP_MEMBER_ADDED",
        "ACCESS_GROUP",
        group_id,
        {"user_id": str(user_id)},
    )
    session.commit()
    return ChangeResult(changed=True)


@router.delete("/access-groups/{group_id}/members/{user_id}", response_model=ChangeResult)
def remove_member(
    group_id: UUID, user_id: UUID, session: DBSession, admin: AccessWriter
) -> ChangeResult:
    _access_group(session, group_id, lock=True)
    member = session.get(AccessGroupMember, (group_id, user_id), with_for_update=True)
    if member is None:
        return ChangeResult(changed=False)
    session.delete(member)
    _record_change(
        session,
        admin,
        "ACCESS_GROUP_MEMBER_REMOVED",
        "ACCESS_GROUP",
        group_id,
        {"user_id": str(user_id)},
    )
    session.commit()
    return ChangeResult(changed=True)


def _provider(local: str | None, ldap: str | None) -> UserIdentityProvider | None:
    if local is not None:
        return UserIdentityProvider.LOCAL
    return UserIdentityProvider.LDAP if ldap is not None else None


@router.get("/hospital-grants", response_model=AccessPage[ListedHospitalGrant])
def list_grants(
    session: DBSession,
    _admin: AdminUser,
    user_id: UUID | None = None,
    group_id: UUID | None = None,
    hospital_id: UUID | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> AccessPage[ListedHospitalGrant]:
    base = select(HospitalAccessGrant, Hospital.name).join(
        Hospital, Hospital.id == HospitalAccessGrant.hospital_id
    )
    if user_id is not None:
        base = base.where(HospitalAccessGrant.user_id == user_id)
    if group_id is not None:
        base = base.where(HospitalAccessGrant.group_id == group_id)
    if hospital_id is not None:
        base = base.where(HospitalAccessGrant.hospital_id == hospital_id)
    total = session.scalar(select(func.count()).select_from(base.subquery()))
    rows = session.execute(
        base.outerjoin(User, User.id == HospitalAccessGrant.user_id)
        .outerjoin(AccessGroup, AccessGroup.id == HospitalAccessGrant.group_id)
        .outerjoin(LocalCredential, LocalCredential.user_id == User.id)
        .outerjoin(LdapIdentityState, LdapIdentityState.user_id == User.id)
        .add_columns(
            func.coalesce(User.name, AccessGroup.name),
            LocalCredential.username,
            LdapIdentityState.login_name,
            and_(
                grant_in_effect_at(utcnow()),
                or_(User.status == UserStatus.ACTIVE, AccessGroup.enabled.is_(True)),
            ),
            and_(*operator_hospital_visibility()),
        )
        .order_by(Hospital.name, Hospital.id, HospitalAccessGrant.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return AccessPage(
        items=[
            ListedHospitalGrant(
                **_grant_response(grant, name).model_dump(),
                principal_name=principal,
                principal_username=local or ldap,
                principal_provider=_provider(local, ldap),
                effective_now=bool(effective),
                hospital_ready=bool(ready),
            )
            for grant, name, principal, local, ldap, effective, ready in rows
        ],
        total=total or 0,
        offset=offset,
        limit=limit,
    )


def _grant_audit_summary(grant: HospitalAccessGrant) -> dict[str, object]:
    return {
        "hospital_id": str(grant.hospital_id),
        "user_id": str(grant.user_id) if grant.user_id is not None else None,
        "group_id": str(grant.group_id) if grant.group_id is not None else None,
        "starts_at": grant.starts_at.isoformat() + "Z" if grant.starts_at is not None else None,
        "expires_at": grant.expires_at.isoformat() + "Z" if grant.expires_at is not None else None,
    }


@router.post("/hospital-grants", response_model=HospitalGrantResult, status_code=201)
def create_grant(
    payload: GrantCreate, session: DBSession, admin: AccessWriter
) -> HospitalGrantResult:
    if payload.user_id is not None:
        _operator(session, payload.user_id)
    if payload.group_id is not None:
        _access_group(session, payload.group_id, lock=True)
    hospital = session.scalar(
        select(Hospital)
        .where(Hospital.id == payload.hospital_id, Hospital.feishu_record_id.is_not(None))
        .with_for_update()
    )
    if hospital is None:
        raise AppError("HOSPITAL_NOT_FOUND", "Synced hospital not found", 404)
    grant = HospitalAccessGrant(
        hospital_id=hospital.id,
        user_id=payload.user_id,
        group_id=payload.group_id,
        starts_at=_utc(payload.starts_at),
        expires_at=_utc(payload.expires_at),
    )
    grant.rule_id = default_rule_id(
        session, grant.user_id, grant.group_id, grant.starts_at, grant.expires_at
    )
    session.add(grant)
    _duplicate_flush(session, "HOSPITAL_ACCESS_GRANT_CONFLICT", "Hospital grant already exists")
    _record_change(
        session,
        admin,
        "HOSPITAL_ACCESS_GRANT_CREATED",
        "HOSPITAL_ACCESS_GRANT",
        grant.id,
        _grant_audit_summary(grant),
    )
    result = _grant_response(grant, hospital.name)
    session.commit()
    return result


def _batch_grants(
    payload: GrantBatchCreate, session: Session, *, admin: User | None = None
) -> BatchGrantResult:
    writing = admin is not None
    if payload.user_id is not None:
        _operator(session, payload.user_id, lock=writing)
        principal_filter = HospitalAccessGrant.user_id == payload.user_id
        principal_enabled = True
    else:
        assert payload.group_id is not None  # Validated by the request model.
        group = _access_group(session, payload.group_id, lock=writing)
        principal_filter = HospitalAccessGrant.group_id == group.id
        principal_enabled = group.enabled

    hospitals = (
        select(Hospital.id, Hospital.name, and_(*operator_hospital_visibility(locked=writing)))
        .where(Hospital.id.in_(payload.hospital_ids), Hospital.feishu_record_id.is_not(None))
        .order_by(Hospital.id)
    )
    grants = (
        select(HospitalAccessGrant)
        .where(principal_filter, HospitalAccessGrant.hospital_id.in_(payload.hospital_ids))
        .order_by(HospitalAccessGrant.hospital_id)
    )
    if writing:
        # The administrator check can establish an older MySQL snapshot before
        # the writer fence. Read the current rows once it has been acquired.
        hospitals = hospitals.with_for_update()
        grants = grants.with_for_update()
    hospital_details = {
        hospital_id: (name, bool(ready)) for hospital_id, name, ready in session.execute(hospitals)
    }
    if len(hospital_details) != len(payload.hospital_ids):
        raise AppError("HOSPITAL_NOT_FOUND", "One or more synced hospitals were not found", 404)

    existing = {grant.hospital_id: grant for grant in session.scalars(grants)}
    start, expiry = _utc(payload.starts_at), _utc(payload.expires_at)
    new: dict[UUID, HospitalAccessGrant] = {}
    if admin is not None:
        assert isinstance(payload, GrantBatchSave)
        windows = payload.expected_existing_windows
        if any(
            hospital_id not in existing
            or existing[hospital_id].id != grant_id
            or (
                windows is not None
                and (
                    existing[hospital_id].starts_at != _utc(windows[hospital_id].starts_at)
                    or existing[hospital_id].expires_at != _utc(windows[hospital_id].expires_at)
                )
            )
            for hospital_id, grant_id in payload.expected_existing_grants.items()
        ):
            raise AppError(
                "HOSPITAL_ACCESS_BATCH_PREVIEW_STALE",
                "An existing hospital grant changed after preview",
                409,
            )
        new = {
            hospital_id: HospitalAccessGrant(
                hospital_id=hospital_id,
                user_id=payload.user_id,
                group_id=payload.group_id,
                starts_at=start,
                expires_at=expiry,
            )
            for hospital_id in hospital_details
            if hospital_id not in existing
        }
        if new:
            owner = default_rule_id(session, payload.user_id, payload.group_id, start, expiry)
            for grant_to_create in new.values():
                grant_to_create.rule_id = owner
            session.add_all(new.values())
            _duplicate_flush(
                session, "HOSPITAL_ACCESS_GRANT_CONFLICT", "Hospital grant already exists"
            )
            for created_grant in new.values():
                _record_change(
                    session,
                    admin,
                    "HOSPITAL_ACCESS_GRANT_CREATED",
                    "HOSPITAL_ACCESS_GRANT",
                    created_grant.id,
                    _grant_audit_summary(created_grant),
                )

    now = utcnow()
    missing_disposition: Literal["CREATE", "CREATED"] = "CREATED" if writing else "CREATE"
    items = []
    for hospital_id in payload.hospital_ids:
        name, ready = hospital_details[hospital_id]
        grant = existing.get(hospital_id) or new.get(hospital_id)
        starts_at = grant.starts_at if grant is not None else start
        expires_at = grant.expires_at if grant is not None else expiry
        items.append(
            BatchGrantItem(
                hospital_id=hospital_id,
                hospital_name=name,
                disposition="EXISTS" if hospital_id in existing else missing_disposition,
                grant_id=grant.id if grant is not None else None,
                starts_at=starts_at,
                expires_at=expires_at,
                effective_now=(
                    principal_enabled
                    and (starts_at is None or starts_at <= now)
                    and (expires_at is None or expires_at > now)
                ),
                hospital_ready=ready,
            )
        )
    return BatchGrantResult(items=items)


@router.post("/hospital-grants/batch-preview", response_model=BatchGrantResult)
def preview_grant_batch(
    payload: GrantBatchCreate, session: DBSession, _admin: AdminUser
) -> BatchGrantResult:
    return _batch_grants(payload, session)


@router.post("/hospital-grants/batch", response_model=BatchGrantResult)
def create_grant_batch(
    payload: GrantBatchSave, session: DBSession, admin: AccessWriter
) -> BatchGrantResult:
    result = _batch_grants(payload, session, admin=admin)
    session.commit()
    return result


def _delete_grant(
    session: Session,
    admin: User,
    grant: HospitalAccessGrant,
    *,
    operation_id: UUID | None = None,
    cleanup_rule: bool = True,
) -> None:
    summary = _grant_audit_summary(grant)
    if operation_id is not None:
        summary["operation_id"] = str(operation_id)
    _record_change(
        session,
        admin,
        "HOSPITAL_ACCESS_GRANT_REVOKED",
        "HOSPITAL_ACCESS_GRANT",
        grant.id,
        summary,
    )
    session.delete(grant)
    if cleanup_rule:
        prune_default_rule(session, grant.rule_id)


@router.post("/hospital-grants/{grant_id}/change-preview", response_model=GrantChangePreview)
def preview_grant_change(
    grant_id: UUID, payload: GrantChangeRequest, session: DBSession, admin: AdminUser
) -> GrantChangePreview:
    grant = session.get(HospitalAccessGrant, grant_id)
    if grant is None:
        raise AppError("HOSPITAL_ACCESS_GRANT_NOT_FOUND", "Hospital grant not found", 404)
    return grant_change_impact(session, grant, payload.action, payload.proposed_window(), admin.id)


def _stale_change() -> AppError:
    return AppError(
        "HOSPITAL_ACCESS_CHANGE_PREVIEW_STALE",
        "Hospital grant impact changed after preview",
        409,
    )


@router.post("/hospital-grants/{grant_id}/change", response_model=ChangeResult)
def confirm_grant_change(
    grant_id: UUID, payload: GrantChangeConfirm, session: DBSession, admin: AccessWriter
) -> ChangeResult:
    grant = session.get(HospitalAccessGrant, grant_id, with_for_update=True, populate_existing=True)
    if grant is None:
        raise _stale_change()
    proposed = payload.proposed_window()
    impact = grant_change_impact(session, grant, payload.action, proposed, admin.id, locked=True)
    if not compare_digest(impact.preview_token, payload.preview_token):
        raise _stale_change()
    if proposed is None:
        _delete_grant(session, admin, grant)
    else:
        if proposed == impact.previous:
            return ChangeResult(changed=False)
        previous = _grant_audit_summary(grant)
        set_grant_window(session, grant, proposed.starts_at, proposed.expires_at)
        _record_change(
            session,
            admin,
            "HOSPITAL_ACCESS_GRANT_RESCHEDULED",
            "HOSPITAL_ACCESS_GRANT",
            grant.id,
            {
                **_grant_audit_summary(grant),
                "before_starts_at": previous["starts_at"],
                "before_expires_at": previous["expires_at"],
            },
        )
    session.commit()
    return ChangeResult(changed=True)


@router.delete("/hospital-grants/{grant_id}", response_model=ChangeResult)
def revoke_grant(grant_id: UUID, session: DBSession, admin: AccessWriter) -> ChangeResult:
    grant = session.get(HospitalAccessGrant, grant_id, with_for_update=True)
    if grant is None:
        return ChangeResult(changed=False)
    _delete_grant(session, admin, grant)
    session.commit()
    return ChangeResult(changed=True)


@router.get("/users/{user_id}/hospital-access-preview", response_model=HospitalAccessPreview)
def preview_access(
    user_id: UUID, session: DBSession, _admin: AdminUser, offset: Offset = 0, limit: Limit = 50
) -> HospitalAccessPreview:
    user = _user(session, user_id)
    active = user.status == UserStatus.ACTIVE
    preview = HospitalAccessPreview(
        user_id=user_id,
        global_admin=active and user.role == UserRole.ADMIN,
        items=[],
        total=0,
        offset=offset,
        limit=limit,
    )
    if not active or preview.global_admin:
        return preview

    at = utcnow()
    base = select(Hospital).where(
        hospital_grant_predicate(user_id, Hospital.id, at), Hospital.feishu_record_id.is_not(None)
    )
    preview.total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    hospitals = session.scalars(
        base.order_by(Hospital.name, Hospital.id).offset(offset).limit(limit)
    )
    items = {
        hospital.id: HospitalAccessItem(
            hospital_id=hospital.id,
            hospital_name=hospital.name,
            hospital_enabled=hospital.enabled,
            direct=False,
            groups=[],
        )
        for hospital in hospitals
    }
    if items:
        rows = session.execute(
            active_hospital_grants(user_id, at)
            .where(HospitalAccessGrant.hospital_id.in_(items))
            .order_by(AccessGroup.name, AccessGroup.id)
        )
        for grant, group_name in rows:
            item = items[grant.hospital_id]
            if grant.user_id is not None:
                item.direct = True
            elif grant.group_id is not None and group_name is not None:
                item.groups.append(AccessGroupSource(id=grant.group_id, name=group_name))
    preview.items = list(items.values())
    return preview
