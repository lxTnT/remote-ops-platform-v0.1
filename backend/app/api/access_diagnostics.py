"""Administrator searches and explanations for the operator's actual hospital scope."""

from collections import defaultdict
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import ColumnElement, and_, false, func, or_, select

from app.api.admin_access import AccessPage, AdminUser, DBSession, Limit, Offset, Search, _no_store
from app.api.auth import domain_access_pending
from app.api.errors import AppError
from app.api.local_auth import UserResponse, account_response
from app.api.private_search import UserSearch, body_only
from app.api.schema import ApiModel
from app.auth.hospital_access import (
    has_visible_granted_hospital,
    hospital_has_remote_environment,
    hospital_scope_filter,
    operator_hospital_visibility,
)
from app.core.config import get_settings
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    Hospital,
    HospitalAccessGrant,
    LdapIdentityState,
    LocalCredential,
    RemoteEnvironmentStatus,
    User,
    UserRole,
    UserStatus,
    utcnow,
)

router = APIRouter(prefix="/api/v1/admin", tags=["access"], dependencies=[Depends(_no_store)])


class AccessUser(UserResponse):
    access_pending: bool


class AccessUserSearch(UserSearch):
    user_id: UUID | None = None
    pending_only: bool = False
    active_operators_only: bool = False


@router.post("/access-users/search", dependencies=[Depends(body_only)])
def search_users(
    session: DBSession, admin: AdminUser, filters: AccessUserSearch
) -> AccessPage[AccessUser]:
    return access_users(session, admin, **filters.model_dump())


@router.get("/access-users", response_model=AccessPage[AccessUser])
def access_users(
    session: DBSession,
    _admin: AdminUser,
    q: Search = "",
    pending_only: bool = False,
    active_operators_only: bool = False,
    user_id: UUID | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> AccessPage[AccessUser]:
    active_operator = and_(User.status == UserStatus.ACTIVE, User.role == UserRole.OPERATOR)
    pending = and_(active_operator, LdapIdentityState.self_enrolled_at.is_not(None))
    if get_settings().hospital_access_enforced:
        pending = and_(pending, ~has_visible_granted_hospital(User.id, utcnow()))
    base = (
        select(User.id)
        .outerjoin(LocalCredential, LocalCredential.user_id == User.id)
        .outerjoin(LdapIdentityState, LdapIdentityState.user_id == User.id)
        .where(or_(LocalCredential.user_id.is_not(None), LdapIdentityState.user_id.is_not(None)))
    )
    if user_id is not None:
        base = base.where(User.id == user_id)
    if pending_only:
        base = base.where(pending)
    elif active_operators_only:
        base = base.where(active_operator)
    if term := q.strip():
        base = base.where(
            or_(
                User.name.icontains(term, autoescape=True),
                LocalCredential.username.icontains(term, autoescape=True),
                LdapIdentityState.login_name.icontains(term, autoescape=True),
            )
        )
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = session.execute(
        base.with_only_columns(User, LocalCredential, LdapIdentityState, pending.label("pending"))
        .order_by(User.name, User.id)
        .offset(offset)
        .limit(limit)
    )
    items = [
        AccessUser(**account_response(user, local, ldap).model_dump(), access_pending=bool(waiting))
        for user, local, ldap, waiting in rows
    ]
    return AccessPage(items=items, total=total, offset=offset, limit=limit)


class GrantSource(ApiModel):
    grant_id: UUID
    group_id: UUID | None
    group_name: str | None
    status: Literal["ACTIVE", "GROUP_DISABLED", "NOT_STARTED", "EXPIRED"]
    starts_at: datetime | None
    expires_at: datetime | None


class HospitalDiagnosis(ApiModel):
    hospital_id: UUID
    hospital_name: str
    visible: bool
    reason_codes: list[str]
    sources: list[GrantSource]


class AccessDiagnostics(AccessPage[HospitalDiagnosis]):
    user_id: UUID
    global_admin: bool
    user_enabled: bool
    enforced: bool
    access_pending: bool
    visible_total: int


def _source(grant: HospitalAccessGrant, group: AccessGroup | None, at: datetime) -> GrantSource:
    status: Literal["ACTIVE", "GROUP_DISABLED", "NOT_STARTED", "EXPIRED"] = "ACTIVE"
    if group is not None and not group.enabled:
        status = "GROUP_DISABLED"
    elif grant.starts_at is not None and grant.starts_at > at:
        status = "NOT_STARTED"
    elif grant.expires_at is not None and grant.expires_at <= at:
        status = "EXPIRED"
    return GrantSource(
        grant_id=grant.id,
        group_id=grant.group_id,
        group_name=group.name if group else None,
        status=status,
        starts_at=grant.starts_at,
        expires_at=grant.expires_at,
    )


@router.get("/users/{user_id}/hospital-access-diagnostics", response_model=AccessDiagnostics)
def diagnose_access(
    user_id: UUID,
    session: DBSession,
    _admin: AdminUser,
    offset: Offset = 0,
    limit: Limit = 50,
) -> AccessDiagnostics:
    user = session.get(User, user_id)
    if user is None:
        raise AppError("USER_NOT_FOUND", "User not found", 404)
    now = utcnow()
    settings = get_settings()
    enabled = user.status == UserStatus.ACTIVE
    admin = enabled and user.role == UserRole.ADMIN
    pending = enabled and domain_access_pending(session, user, settings, at=now)
    enforced = settings.hospital_access_enforced
    groups = select(AccessGroupMember.group_id).where(AccessGroupMember.user_id == user_id)
    grant = HospitalAccessGrant
    applicable = or_(grant.user_id == user_id, grant.group_id.in_(groups))
    configured = select(grant.id).where(applicable, grant.hospital_id == Hospital.id).exists()
    visible: ColumnElement[bool]
    if not enabled or pending:
        visible = false()
    elif admin:
        visible = Hospital.feishu_record_id.is_not(None)
    else:
        visible = and_(
            *operator_hospital_visibility(), hospital_scope_filter(user_id, Hospital.id, at=now)
        )
    summary = AccessDiagnostics(
        user_id=user_id,
        user_enabled=enabled,
        global_admin=admin,
        enforced=enforced,
        access_pending=pending,
        visible_total=session.scalar(select(func.count()).select_from(Hospital).where(visible))
        or 0,
        total=0,
        offset=offset,
        limit=limit,
        items=[],
    )
    if admin:
        return summary
    # Every visible hospital has a grant in enforcement mode. Include inactive
    # sources as well, so saved rules can be explained before and after expiry.
    included = configured if enforced else or_(configured, visible)
    summary.total = session.scalar(select(func.count()).select_from(Hospital).where(included)) or 0
    rows = session.execute(
        select(
            Hospital,
            visible.label("visible"),
            hospital_has_remote_environment(RemoteEnvironmentStatus.ENABLED).label("has_env"),
        )
        .where(included)
        .order_by(Hospital.name, Hospital.id)
        .offset(offset)
        .limit(limit)
    ).all()
    if not rows:
        return summary
    sources: dict[UUID, list[GrantSource]] = defaultdict(list)
    for rule, group in session.execute(
        select(grant, AccessGroup)
        .outerjoin(AccessGroup, grant.group_id == AccessGroup.id)
        .where(applicable, grant.hospital_id.in_([row[0].id for row in rows]))
        .order_by(grant.hospital_id, AccessGroup.name, grant.id)
    ):
        sources[rule.hospital_id].append(_source(rule, group, now))
    for hospital, is_visible, has_env in rows:
        hospital_sources = sources[hospital.id]
        reasons = []
        if not is_visible:
            if not enabled:
                reasons.append("USER_DISABLED")
            if pending and not enforced:
                reasons.append("ACCESS_ENFORCEMENT_DISABLED")
            if hospital.feishu_record_id is None:
                reasons.append("HOSPITAL_NOT_SYNCED")
            if not hospital.enabled:
                reasons.append("HOSPITAL_DISABLED")
            if not has_env:
                reasons.append("NO_ENABLED_ENVIRONMENT")
            if enforced and not any(source.status == "ACTIVE" for source in hospital_sources):
                reasons.append("NO_ACTIVE_GRANT")
        summary.items.append(
            HospitalDiagnosis(
                hospital_id=hospital.id,
                hospital_name=hospital.name,
                visible=bool(is_visible),
                reason_codes=reasons,
                sources=hospital_sources,
            )
        )
    return summary
