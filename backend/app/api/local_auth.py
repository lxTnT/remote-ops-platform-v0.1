"""Local account authentication and administrator user-management APIs."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import (
    _audit,
    _current_user,
    _hash_secret,
    _now,
    _set_session_cookie,
    _user_response,
    get_current_user,
)
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.api.security_audit import mark_attempt
from app.api.text_input import SingleLine
from app.auth.admin_guard import lock_admin_guard, require_admin_survival, require_locked_admin
from app.auth.local import hash_password, normalize_username, validate_password, verify_password
from app.core.config import Settings, get_settings
from app.db.models import (
    AuthSession,
    LdapIdentityState,
    LocalCredential,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
)

router = APIRouter(prefix="/api/v1", tags=["local-auth"])
DBSession = Annotated[Session, Depends(get_db)]


class LocalLoginRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    username: SingleLine = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=512)


class ChangePasswordRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=512)
    new_password: str = Field(min_length=1, max_length=512)


class CreateUserRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    username: SingleLine = Field(min_length=1, max_length=128)
    name: SingleLine = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=512)
    role: UserRole = UserRole.OPERATOR

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class UpdateUserRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    name: SingleLine | None = Field(default=None, min_length=1, max_length=255)
    role: UserRole | None = None
    status: UserStatus | None = None

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class ResetPasswordRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    new_password: str = Field(min_length=1, max_length=512)


class UserResponse(ApiModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    username: str
    name: str
    role: UserRole
    status: UserStatus
    password_change_required: bool
    failed_attempts: int
    locked_until: datetime | None
    auth_provider: UserIdentityProvider = UserIdentityProvider.LOCAL


class UserListResponse(ApiModel):
    items: list[UserResponse]


class LocalLoginResponse(ApiModel):
    authenticated: bool
    user: dict[str, object]


class PasswordChangeResponse(ApiModel):
    changed: bool


class BootstrapResponse(ApiModel):
    created: bool
    username: str


_DUMMY_PASSWORD_HASH = hash_password("Invalid-local-password-Only-For-Timing-1!")


def _local_enabled(settings: Settings) -> None:
    if not settings.local_password_enabled and not settings.ldap_enabled:
        raise AppError("AUTH_PROVIDER_DISABLED", "Authentication provider is disabled", 404)


def _password_policy(password: str, settings: Settings) -> None:
    validate_password(password, minimum_length=settings.local_password_min_length)


def _safe_user_response(user: User) -> UserResponse:
    credential = user.local_credentials
    state = None
    if credential is None:
        from sqlalchemy.orm import object_session

        session = object_session(user)
        if session is not None:
            state = session.get(LdapIdentityState, user.id)
    return account_response(user, credential, state)


def account_response(
    user: User, credential: LocalCredential | None, state: LdapIdentityState | None
) -> UserResponse:
    if credential is None:
        if state is None:
            raise AppError("USER_NOT_FOUND", "User not found", 404)
        return UserResponse(
            id=user.id,
            username=state.login_name,
            name=user.name,
            role=user.role,
            status=user.status,
            password_change_required=False,
            failed_attempts=state.failed_attempts,
            locked_until=state.locked_until,
            auth_provider=UserIdentityProvider.LDAP,
        )
    return UserResponse(
        id=user.id,
        username=credential.username,
        name=user.name,
        role=user.role,
        status=user.status,
        password_change_required=credential.password_must_change,
        failed_attempts=credential.failed_attempts,
        locked_until=credential.locked_until,
    )


def _generic_login_failure(session: Session, request: Request, *, reason: str) -> None:
    _audit(
        session,
        request,
        action="AUTH_LOGIN",
        result="FAILURE",
        reason=reason,
        provider="local",
    )
    session.commit()
    raise AppError("AUTHENTICATION_FAILED", "Authentication failed", 401)


@router.post("/auth/local/login", response_model=LocalLoginResponse, summary="Local account login")
def local_login(
    payload: LocalLoginRequest,
    request: Request,
    response: Response,
    session: DBSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> LocalLoginResponse:
    _local_enabled(settings)
    username = normalize_username(payload.username)
    mark_attempt(request, "local", username)
    subject_id = session.scalar(
        select(LocalCredential.user_id).where(LocalCredential.username == username)
    )
    # The management guard locks users before credentials. Use the same order
    # here so reset/disable cannot deadlock a simultaneous local login.
    user = (
        session.scalar(
            select(User)
            .where(User.id == subject_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if subject_id
        else None
    )
    credential = (
        session.scalar(
            select(LocalCredential)
            .where(LocalCredential.username == username)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if subject_id
        else None
    )
    now = _now()
    if credential is None:
        verify_password(_DUMMY_PASSWORD_HASH, payload.password)
        _generic_login_failure(session, request, reason="invalid_credentials")
    assert credential is not None
    if credential.locked_until is not None and credential.locked_until > now:
        verify_password(credential.password_hash, payload.password)
        _generic_login_failure(session, request, reason="locked")
    if credential.locked_until is not None and credential.locked_until <= now:
        credential.locked_until = None
        credential.failed_attempts = 0
    if not verify_password(credential.password_hash, payload.password):
        credential.failed_attempts += 1
        if credential.failed_attempts >= settings.local_login_max_attempts:
            credential.locked_until = now + timedelta(seconds=settings.local_login_lock_seconds)
        session.flush()
        _generic_login_failure(session, request, reason="invalid_credentials")

    if user is None or user.status != UserStatus.ACTIVE:
        _generic_login_failure(session, request, reason="user_disabled")
    assert user is not None
    credential.failed_attempts = 0
    credential.locked_until = None
    user.last_login_at = now
    raw_token = secrets.token_urlsafe(48)
    session.add(
        AuthSession(
            token_hash=_hash_secret(raw_token),
            user_id=user.id,
            provider=UserIdentityProvider.LOCAL,
            expires_at=now + timedelta(seconds=settings.auth_session_ttl_seconds),
        )
    )
    _audit(
        session,
        request,
        action="AUTH_LOGIN",
        result="SUCCESS",
        actor_user_id=user.id,
        object_id=user.id,
        provider="local",
    )
    session.commit()
    _set_session_cookie(response, raw_token, settings)
    return LocalLoginResponse(
        authenticated=True,
        user=_user_response(user, auth_provider=UserIdentityProvider.LOCAL).model_dump(mode="json"),
    )


@router.post(
    "/auth/local/change-password",
    response_model=PasswordChangeResponse,
    summary="Change the current local password",
)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    session: DBSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> PasswordChangeResponse:
    _local_enabled(settings)
    _auth_session, user = _current_user(session, request)
    credential = session.get(LocalCredential, user.id)
    if credential is None or not verify_password(
        credential.password_hash, payload.current_password
    ):
        raise AppError("AUTHENTICATION_FAILED", "Authentication failed", 401)
    _password_policy(payload.new_password, settings)
    credential.password_hash = hash_password(payload.new_password)
    credential.password_must_change = False
    credential.failed_attempts = 0
    credential.locked_until = None
    credential.last_password_changed_at = _now()
    _audit(
        session,
        request,
        action="AUTH_PASSWORD_CHANGED",
        result="SUCCESS",
        actor_user_id=user.id,
        object_id=user.id,
        provider="local",
    )
    session.commit()
    return PasswordChangeResponse(changed=True)


@router.get("/users", response_model=UserListResponse, summary="List local users")
def list_users(session: DBSession, request: Request) -> UserListResponse:
    _require_admin(session, request)
    users = session.scalars(select(User).order_by(User.name, User.id)).all()
    return UserListResponse(
        items=[
            _safe_user_response(user)
            for user in users
            if user.local_credentials or session.get(LdapIdentityState, user.id)
        ]
    )


def _require_admin(session: Session, request: Request) -> User:
    user = get_current_user(request, session)
    if user.role != UserRole.ADMIN:
        raise AppError("FORBIDDEN", "Administrator permission required", 403)
    return user


@router.post("/users", response_model=UserResponse, status_code=201, summary="Create local user")
def create_user(
    payload: CreateUserRequest,
    request: Request,
    session: DBSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserResponse:
    admin = _require_admin(session, request)
    _local_enabled(settings)
    lock_admin_guard(session)
    require_locked_admin(session, admin.id)
    username = normalize_username(payload.username)
    if username == "admin" and session.scalar(
        select(LocalCredential.user_id).where(LocalCredential.username == username)
    ):
        raise AppError("USERNAME_CONFLICT", "Username already exists", 409)
    _password_policy(payload.password, settings)
    if session.scalar(select(LocalCredential.user_id).where(LocalCredential.username == username)):
        raise AppError("USERNAME_CONFLICT", "Username already exists", 409)
    user = User(name=payload.name, role=payload.role, status=UserStatus.ACTIVE)
    session.add(user)
    session.flush()
    session.add(
        UserIdentity(user_id=user.id, provider=UserIdentityProvider.LOCAL, external_id=username)
    )
    session.add(
        LocalCredential(
            user_id=user.id,
            username=username,
            password_hash=hash_password(payload.password),
            password_must_change=True,
        )
    )
    _audit(
        session,
        request,
        action="USER_CREATED",
        result="SUCCESS",
        actor_user_id=admin.id,
        object_id=user.id,
        provider="local",
    )
    session.commit()
    return _safe_user_response(user)


@router.patch("/users/{user_id}", response_model=UserResponse, summary="Update local user")
def update_user(
    payload: UpdateUserRequest,
    user_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
) -> UserResponse:
    admin = _require_admin(session, request)
    lock_admin_guard(session)
    require_locked_admin(session, admin.id)
    user = session.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None or (
        user.local_credentials is None and session.get(LdapIdentityState, user_id) is None
    ):
        raise AppError("USER_NOT_FOUND", "User not found", 404)
    updates = payload.model_dump(exclude_unset=True)
    require_admin_survival(session, user, updates)
    for key, value in updates.items():
        setattr(user, key, value)
    if updates.get("status") == UserStatus.DISABLED and session.get(LdapIdentityState, user.id):
        from app.auth.domain_sessions import revoke_subject

        revoke_subject(session, user.id)
    _audit(
        session,
        request,
        action="USER_UPDATED",
        result="SUCCESS",
        actor_user_id=admin.id,
        object_id=user.id,
        provider="ldap" if user.local_credentials is None else "local",
        reason=",".join(sorted(updates)),
    )
    session.commit()
    return _safe_user_response(user)


@router.post(
    "/users/{user_id}/reset-password",
    response_model=UserResponse,
    summary="Reset a local user's password",
)
def reset_password(
    payload: ResetPasswordRequest,
    user_id: Annotated[UUID, Path()],
    request: Request,
    session: DBSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserResponse:
    admin = _require_admin(session, request)
    lock_admin_guard(session)
    require_locked_admin(session, admin.id)
    user = session.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        user is not None
        and user.local_credentials is None
        and session.get(LdapIdentityState, user_id)
    ):
        raise AppError("LOCAL_AUTH_ONLY", "This operation is only for local accounts", 409)
    if user is None or user.local_credentials is None:
        raise AppError("USER_NOT_FOUND", "User not found", 404)
    _password_policy(payload.new_password, settings)
    credential = user.local_credentials
    credential.password_hash = hash_password(payload.new_password)
    credential.password_must_change = True
    credential.failed_attempts = 0
    credential.locked_until = None
    credential.last_password_changed_at = _now()
    session.query(AuthSession).filter(AuthSession.user_id == user.id).update(
        {AuthSession.revoked_at: _now()}, synchronize_session=False
    )
    _audit(
        session,
        request,
        action="USER_PASSWORD_RESET",
        result="SUCCESS",
        actor_user_id=admin.id,
        object_id=user.id,
        provider="local",
    )
    session.commit()
    return _safe_user_response(user)


@router.post("/users/{user_id}/unlock", response_model=UserResponse, summary="Unlock a local user")
def unlock_user(
    user_id: Annotated[UUID, Path()], request: Request, session: DBSession
) -> UserResponse:
    admin = _require_admin(session, request)
    lock_admin_guard(session)
    require_locked_admin(session, admin.id)
    user = session.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        user is not None
        and user.local_credentials is None
        and session.get(LdapIdentityState, user_id)
    ):
        raise AppError("LOCAL_AUTH_ONLY", "This operation is only for local accounts", 409)
    if user is None or user.local_credentials is None:
        raise AppError("USER_NOT_FOUND", "User not found", 404)
    user.local_credentials.failed_attempts = 0
    user.local_credentials.locked_until = None
    _audit(
        session,
        request,
        action="USER_UNLOCKED",
        result="SUCCESS",
        actor_user_id=admin.id,
        object_id=user.id,
        provider="local",
    )
    session.commit()
    return _safe_user_response(user)


__all__ = ["router"]
