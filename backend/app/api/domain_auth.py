"""Explicit domain login and individual administrator enrollment."""

import hashlib
import secrets
import time
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import ConfigDict, Field, SecretStr
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.api.auth import (
    _audit,
    _hash_secret,
    _now,
    _set_session_cookie,
    _user_response,
    require_admin,
)
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.auth.admin_guard import lock_admin_guard
from app.auth.directory import configuration, password_valid
from app.auth.domain_sessions import directory_for, revoke_subject
from app.core.config import Settings, get_settings
from app.db.models import (
    AuthSession,
    LdapIdentityState,
    LdapSourceLimit,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
)

router = APIRouter(prefix="/api/v1", tags=["domain-auth"])
DB = Annotated[Session, Depends(get_db)]
ADMIN = Annotated[User, Depends(require_admin)]
CONFIG = Annotated[Settings, Depends(get_settings)]


class Login(ApiModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=320)
    password: SecretStr


class Lookup(ApiModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=320)


class Enroll(ApiModel):
    model_config = ConfigDict(extra="forbid")
    directory_id: UUID
    object_guid: UUID
    name: str = Field(min_length=1, max_length=255)
    role: UserRole = UserRole.OPERATOR


def source_allowed(session, request) -> bool:
    # Only ASGI transport metadata. No X-Forwarded-For/Real-IP parsing here.
    peer = request.client.host if request.client else "unknown"
    key = hashlib.sha256(("ldap-source:" + peer).encode()).hexdigest()
    now = _now()
    if session.get_bind().dialect.name == "mysql":
        from sqlalchemy.dialects.mysql import insert

        statement = (
            insert(LdapSourceLimit)
            .values(source_hash=key, window_started_at=now, attempts=0)
            .on_duplicate_key_update(source_hash=key)
        )
    else:
        from sqlalchemy.dialects.sqlite import insert

        statement = (
            insert(LdapSourceLimit)
            .values(source_hash=key, window_started_at=now, attempts=0)
            .on_conflict_do_nothing()
        )
    session.execute(statement)
    limit = session.scalar(
        select(LdapSourceLimit).where(LdapSourceLimit.source_hash == key).with_for_update()
    )
    if limit.window_started_at + timedelta(seconds=60) <= now:
        limit.window_started_at, limit.attempts = now, 0
    allowed = limit.attempts < 30
    if allowed:
        limit.attempts += 1
    session.commit()
    return allowed


def failure(session, request, code, *, user_id=None, unavailable=False):
    _audit(
        session,
        request,
        action="AUTH_LOGIN",
        result="FAILURE",
        reason=code,
        actor_user_id=user_id,
        provider="ldap",
    )
    session.commit()
    return (
        AppError("DIRECTORY_UNAVAILABLE", "Authentication temporarily unavailable", 503)
        if unavailable
        else AppError("AUTHENTICATION_FAILED", "Authentication failed", 401)
    )


@router.get("/auth/methods")
def methods(settings: CONFIG):
    return {
        "local_enabled": settings.local_password_enabled or settings.ldap_enabled,
        "ldap_enabled": settings.ldap_enabled,
        "ldap_configured": configuration(settings) is not None,
    }


@router.post("/auth/ldap/login")
def login(payload: Login, request: Request, response: Response, session: DB, settings: CONFIG):
    error = None
    token = None
    result = None
    try:
        if not password_valid(payload.password.get_secret_value()):
            error = failure(session, request, "invalid_input")
        elif configuration(settings) is None:
            error = failure(session, request, "unavailable", unavailable=True)
        elif not source_allowed(session, request):
            error = failure(session, request, "source_limited")
        else:
            deadline = time.monotonic() + settings.ldap_request_timeout_seconds
            provider = directory_for(request)
            found = provider.perform(settings, "lookup", payload.username, deadline=deadline)
            if found.code == "NOT_FOUND" or found.code == "INVALID_INPUT":
                error = failure(session, request, "invalid_credentials")
            elif (
                found.code != "OK"
                or found.subject is None
                or found.subject.directory_id != settings.ldap_directory_id
            ):
                error = failure(session, request, "unavailable", unavailable=True)
            else:
                subject = found.subject
                identity = session.scalar(
                    select(UserIdentity).where(
                        UserIdentity.provider == UserIdentityProvider.LDAP,
                        UserIdentity.external_id == subject.key,
                    )
                )
                if identity is None:
                    error = failure(session, request, "not_approved")
                else:
                    # NOWAIT avoids consuming the request budget waiting behind another bind.
                    state = session.scalar(
                        select(LdapIdentityState)
                        .where(LdapIdentityState.user_id == identity.user_id)
                        .with_for_update(nowait=True)
                        .execution_options(populate_existing=True)
                    )
                    user = session.scalar(
                        select(User)
                        .where(User.id == identity.user_id)
                        .with_for_update(nowait=True)
                        .execution_options(populate_existing=True)
                    )
                    now = _now()
                    if state is None or user.status != UserStatus.ACTIVE or not subject.active:
                        if not subject.active:
                            revoke_subject(session, user.id)
                        error = failure(session, request, "not_approved", user_id=user.id)
                    elif state.directory_id + ":" + str(state.object_guid) != subject.key:
                        error = failure(session, request, "identity_changed", user_id=user.id)
                    elif state.locked_until is not None and state.locked_until > now:
                        error = failure(session, request, "limited", user_id=user.id)
                    else:
                        if state.locked_until is not None:
                            state.failed_attempts, state.locked_until = 0, None
                        verified = provider.perform(
                            settings,
                            "login",
                            payload.username,
                            payload.password.get_secret_value(),
                            deadline=deadline,
                            expected_key=subject.key,
                        )
                        if (
                            verified.code != "OK"
                            or verified.subject is None
                            or verified.subject.key != subject.key
                            or not verified.subject.active
                        ):
                            unavailable = verified.code in {"UNAVAILABLE", "BUSY"}
                            if not unavailable or verified.credential_attempted:
                                state.failed_attempts += 1
                                if state.failed_attempts >= settings.ldap_login_max_attempts:
                                    state.locked_until = _now() + timedelta(
                                        seconds=settings.ldap_login_lock_seconds
                                    )
                            if verified.code in {"ACCOUNT_DISABLED", "ACCOUNT_EXPIRED"}:
                                revoke_subject(session, user.id)
                            error = failure(
                                session,
                                request,
                                verified.code
                                if verified.code
                                in {
                                    "INVALID_CREDENTIALS",
                                    "ACCOUNT_DISABLED",
                                    "ACCOUNT_EXPIRED",
                                    "ACCOUNT_LOCKED",
                                    "PASSWORD_EXPIRED",
                                    "PASSWORD_MUST_CHANGE",
                                    "IDENTITY_CHANGED",
                                    "NOT_FOUND",
                                    "UNAVAILABLE",
                                }
                                else "verification_failed",
                                user_id=user.id,
                                unavailable=unavailable,
                            )
                        else:
                            state.failed_attempts, state.locked_until = 0, None
                            state.login_name = verified.subject.login_name
                            now = _now()
                            user.last_login_at = now
                            token = secrets.token_urlsafe(48)
                            session.add(
                                AuthSession(
                                    token_hash=_hash_secret(token),
                                    user_id=user.id,
                                    provider=UserIdentityProvider.LDAP,
                                    expires_at=now
                                    + timedelta(
                                        seconds=min(settings.auth_session_ttl_seconds, 86400)
                                    ),
                                    ldap_verified_at=now,
                                    ldap_identity_key=subject.key,
                                )
                            )
                            _audit(
                                session,
                                request,
                                action="AUTH_LOGIN",
                                result="SUCCESS",
                                actor_user_id=user.id,
                                object_id=user.id,
                                provider="ldap",
                            )
                            session.commit()
                            result = {
                                "authenticated": True,
                                "user": _user_response(
                                    user, auth_provider=UserIdentityProvider.LDAP
                                ).model_dump(mode="json"),
                            }
    except (OperationalError, IntegrityError):
        session.rollback()
        error = AppError("AUTH_STORAGE_UNAVAILABLE", "Authentication temporarily unavailable", 503)
    finally:
        payload.password = SecretStr("")
    if error is not None:
        token = None
        raise error
    _set_session_cookie(response, token, settings)
    return result


@router.post("/admin/ldap/lookup")
def lookup(payload: Lookup, request: Request, _admin: ADMIN, settings: CONFIG):
    outcome = directory_for(request).perform(settings, "lookup", payload.username)
    if outcome.code == "NOT_FOUND" or outcome.code == "INVALID_INPUT":
        raise AppError("DIRECTORY_USER_NOT_FOUND", "Directory user unavailable", 404)
    if (
        outcome.code != "OK"
        or outcome.subject is None
        or outcome.subject.directory_id != settings.ldap_directory_id
    ):
        raise AppError("DIRECTORY_UNAVAILABLE", "Directory temporarily unavailable", 503)
    subject = outcome.subject
    return {
        "directory_id": subject.directory_id,
        "object_guid": subject.object_guid,
        "login_name": subject.login_name,
        "name": subject.display_name,
        "active": subject.active,
    }


@router.post("/admin/ldap/users", status_code=201)
def enroll(payload: Enroll, request: Request, admin: ADMIN, session: DB, settings: CONFIG):
    if str(payload.directory_id) != settings.ldap_directory_id or not payload.name.strip():
        raise AppError("DIRECTORY_IDENTITY_INVALID", "Directory identity unavailable", 409)
    outcome = directory_for(request).perform(settings, "guid", str(payload.object_guid))
    if outcome.code == "NOT_FOUND":
        raise AppError("DIRECTORY_IDENTITY_INVALID", "Directory identity unavailable", 409)
    if outcome.code != "OK" or outcome.subject is None:
        raise AppError("DIRECTORY_UNAVAILABLE", "Directory temporarily unavailable", 503)
    subject = outcome.subject
    if (
        not subject.active
        or subject.directory_id != str(payload.directory_id)
        or subject.object_guid != str(payload.object_guid)
    ):
        raise AppError("DIRECTORY_IDENTITY_INVALID", "Directory identity unavailable", 409)
    conflict = False
    try:
        lock_admin_guard(session)
        current_admin = session.scalar(
            select(User)
            .where(User.id == admin.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if current_admin.role != UserRole.ADMIN or current_admin.status != UserStatus.ACTIVE:
            raise AppError("FORBIDDEN", "Administrator permission required", 403)
        user = User(name=payload.name.strip(), role=payload.role, status=UserStatus.ACTIVE)
        session.add(user)
        session.flush()
        session.add(
            UserIdentity(
                user_id=user.id, provider=UserIdentityProvider.LDAP, external_id=subject.key
            )
        )
        session.add(
            LdapIdentityState(
                user_id=user.id,
                directory_id=subject.directory_id,
                object_guid=UUID(subject.object_guid),
                login_name=subject.login_name,
            )
        )
        _audit(
            session,
            request,
            action="LDAP_USER_APPROVED",
            result="SUCCESS",
            actor_user_id=admin.id,
            object_id=user.id,
            provider="ldap",
        )
        session.commit()
    except IntegrityError:
        session.rollback()
        conflict = True
    if conflict:
        raise AppError("DIRECTORY_USER_CONFLICT", "Directory subject already approved", 409)
    from app.api.local_auth import _safe_user_response

    return _safe_user_response(user)


@router.post("/admin/ldap/revoke-sessions")
def revoke_sessions(request: Request, admin: ADMIN, session: DB):
    result = session.execute(
        update(AuthSession)
        .where(AuthSession.provider == UserIdentityProvider.LDAP, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    _audit(
        session,
        request,
        action="LDAP_SESSIONS_REVOKED",
        result="SUCCESS",
        actor_user_id=admin.id,
        provider="ldap",
    )
    session.commit()
    return {"revoked": result.rowcount}
