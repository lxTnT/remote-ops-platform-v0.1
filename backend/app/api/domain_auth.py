"""Domain login and administrator-approved or self-service enrollment."""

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
from sqlalchemy.sql import Executable

from app.api.auth import (
    _audit,
    _hash_secret,
    _now,
    _set_session_cookie,
    _user_response,
    domain_access_pending,
    require_admin,
)
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.api.security_audit import mark_attempt, source_ip
from app.api.text_input import SingleLine
from app.auth.admin_guard import lock_admin_guard
from app.auth.directory import (
    Directory,
    Outcome,
    Subject,
    configuration,
    normalize_login,
    password_valid,
)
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
    username: SingleLine = Field(min_length=1, max_length=320)
    password: SecretStr


class Lookup(ApiModel):
    model_config = ConfigDict(extra="forbid")
    username: SingleLine = Field(min_length=1, max_length=320)


class Enroll(ApiModel):
    model_config = ConfigDict(extra="forbid")
    directory_id: UUID
    object_guid: UUID
    name: SingleLine = Field(min_length=1, max_length=255)
    role: UserRole = UserRole.OPERATOR


def _reserve_attempt(
    session: Session, bucket: str, *, limit: int, seconds: int, restart_on_limit: bool = False
) -> bool:
    key = hashlib.sha256(bucket.encode()).hexdigest()
    now = _now()
    statement: Executable
    if session.get_bind().dialect.name == "mysql":
        from sqlalchemy.dialects.mysql import insert as mysql_insert

        statement = (
            mysql_insert(LdapSourceLimit)
            .values(source_hash=key, window_started_at=now, attempts=0)
            .on_duplicate_key_update(source_hash=key)
        )
    else:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        statement = (
            sqlite_insert(LdapSourceLimit)
            .values(source_hash=key, window_started_at=now, attempts=0)
            .on_conflict_do_nothing()
        )
    session.execute(statement)
    usage = session.scalars(
        select(LdapSourceLimit)
        .where(LdapSourceLimit.source_hash == key)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if usage.window_started_at + timedelta(seconds=seconds) <= now:
        usage.window_started_at, usage.attempts = now, 0
    allowed = usage.attempts < limit
    if allowed:
        usage.attempts += 1
        if restart_on_limit and usage.attempts == limit:
            usage.window_started_at = now
    session.commit()
    return allowed


def source_allowed(session: Session, request: Request) -> bool:
    peer = source_ip(request) or "unknown"
    return _reserve_attempt(session, "ldap-source:" + peer, limit=30, seconds=60)


def _identity_for_subject(
    session: Session, subject: Subject, *, lock: bool = False
) -> UserIdentity | None:
    query = select(UserIdentity).where(
        UserIdentity.provider == UserIdentityProvider.LDAP,
        UserIdentity.external_id == subject.key,
    )
    if lock:
        query = query.with_for_update()
    return session.scalar(query)


def failure(
    session: Session,
    request: Request,
    code: str,
    *,
    user_id: UUID | None = None,
    unavailable: bool = False,
) -> AppError:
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


def _approved_account(
    session: Session, request: Request, identity: UserIdentity, subject: Subject
) -> tuple[User, LdapIdentityState]:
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
    if user is None or state is None or user.status != UserStatus.ACTIVE or not subject.active:
        if user is not None and not subject.active:
            revoke_subject(session, user.id)
        raise failure(session, request, "not_approved", user_id=user.id if user else None)
    if state.directory_id + ":" + str(state.object_guid) != subject.key:
        raise failure(session, request, "identity_changed", user_id=user.id)
    if state.locked_until is not None and state.locked_until > _now():
        raise failure(session, request, "limited", user_id=user.id)
    return user, state


def _verified_subject(outcome: Outcome, subject: Subject) -> Subject | None:
    current = outcome.subject
    if outcome.code != "OK" or current is None or current.key != subject.key or not current.active:
        return None
    return current


def _verification_reason(outcome: Outcome) -> str:
    if outcome.code in {
        "INVALID_CREDENTIALS",
        "ACCOUNT_DISABLED",
        "ACCOUNT_EXPIRED",
        "ACCOUNT_LOCKED",
        "PASSWORD_EXPIRED",
        "PASSWORD_MUST_CHANGE",
        "IDENTITY_CHANGED",
        "NOT_FOUND",
        "AMBIGUOUS",
        "UNAVAILABLE",
        "DIRECTORY_CONNECT_FAILED",
        "DIRECTORY_BIND_FAILED",
        "DIRECTORY_IDENTITY_FAILED",
        "DIRECTORY_PROFILE_FAILED",
    }:
        return outcome.code
    return "verification_failed"


def _accept_approved(
    session: Session,
    request: Request,
    settings: Settings,
    payload: Login,
    provider: Directory,
    subject: Subject,
    identity: UserIdentity,
    deadline: float,
) -> tuple[User, LdapIdentityState, Subject]:
    user, state = _approved_account(session, request, identity, subject)
    if state.locked_until is not None:
        state.failed_attempts, state.locked_until = 0, None
    outcome = provider.perform(
        settings,
        "login",
        payload.username,
        payload.password.get_secret_value(),
        deadline=deadline,
        expected_key=subject.key,
    )
    verified = _verified_subject(outcome, subject)
    if verified is None:
        unavailable = outcome.code in {"UNAVAILABLE", "BUSY"}
        if outcome.credential_attempted or (not unavailable and outcome.code != "AMBIGUOUS"):
            state.failed_attempts += 1
            if state.failed_attempts >= settings.ldap_login_max_attempts:
                state.locked_until = _now() + timedelta(seconds=settings.ldap_login_lock_seconds)
        if outcome.code in {"ACCOUNT_DISABLED", "ACCOUNT_EXPIRED"}:
            revoke_subject(session, user.id)
        raise failure(
            session,
            request,
            _verification_reason(outcome),
            user_id=user.id,
            unavailable=unavailable,
        )
    return user, state, verified


def _accept_self_service(
    session: Session,
    request: Request,
    settings: Settings,
    payload: Login,
    provider: Directory,
    subject: Subject,
    deadline: float,
) -> tuple[User, LdapIdentityState, Subject]:
    if not (
        settings.ldap_self_service_enabled and settings.hospital_access_enforced and subject.active
    ):
        raise failure(session, request, "not_approved")

    # Persist a reservation before attempting the password. A timed-out or
    # interrupted bind is charged, and input aliases cannot reset the budget.
    if not _reserve_attempt(
        session,
        "ldap-self-service:" + subject.key,
        limit=settings.ldap_login_max_attempts,
        seconds=settings.ldap_login_lock_seconds,
        restart_on_limit=True,
    ):
        raise failure(session, request, "limited")
    outcome = provider.perform(
        settings,
        "login",
        payload.username,
        payload.password.get_secret_value(),
        deadline=deadline,
        expected_key=subject.key,
    )
    verified = _verified_subject(outcome, subject)
    if verified is None:
        raise failure(
            session,
            request,
            _verification_reason(outcome),
            unavailable=outcome.code in {"UNAVAILABLE", "BUSY"},
        )

    return _enroll_verified(session, request, verified, deadline)


def _enroll_verified(
    session: Session, request: Request, verified: Subject, deadline: float
) -> tuple[User, LdapIdentityState, Subject]:
    # Manual approval and account lifecycle updates use this same guard.
    # Re-read current rows after the external operation and never merge names.
    lock_admin_guard(session, nowait=True)
    if time.monotonic() >= deadline:
        session.rollback()
        raise failure(session, request, "unavailable", unavailable=True)
    identity = _identity_for_subject(session, verified, lock=True)
    if identity is not None:
        user, state = _approved_account(session, request, identity, verified)
        return user, state, verified

    name = verified.display_name.strip() or verified.login_name[:255]
    user = User(name=name, role=UserRole.OPERATOR, status=UserStatus.ACTIVE)
    session.add(user)
    session.flush()
    session.add(
        UserIdentity(user_id=user.id, provider=UserIdentityProvider.LDAP, external_id=verified.key)
    )
    state = LdapIdentityState(
        user_id=user.id,
        directory_id=verified.directory_id,
        object_guid=UUID(verified.object_guid),
        self_enrolled_at=_now(),
        login_name=verified.login_name,
    )
    session.add(state)
    _audit(
        session,
        request,
        action="AUTH_USER_SELF_ENROLLED",
        result="SUCCESS",
        actor_user_id=user.id,
        object_id=user.id,
        provider="ldap",
    )
    return user, state, verified


def _accept_direct(
    session: Session,
    request: Request,
    settings: Settings,
    payload: Login,
    provider: Directory,
    deadline: float,
) -> tuple[User, LdapIdentityState, Subject]:
    login_name = normalize_login(payload.username)
    if not login_name:
        raise failure(session, request, "invalid_input")
    # Reserve before sending the credential. Changing case or the UPN suffix
    # must not multiply the password budget for the same short login.
    bucket = "ldap-direct:" + login_name.partition("@")[0].casefold()
    if not _reserve_attempt(
        session,
        bucket,
        limit=settings.ldap_login_max_attempts,
        seconds=settings.ldap_login_lock_seconds,
        restart_on_limit=True,
    ):
        raise failure(session, request, "limited")
    outcome = provider.perform(
        settings, "login", login_name, payload.password.get_secret_value(), deadline=deadline
    )
    payload.password = SecretStr("")
    subject = outcome.subject
    if outcome.code != "OK" or subject is None:
        unavailable = outcome.code in {"UNAVAILABLE", "BUSY"} or outcome.code.startswith(
            "DIRECTORY_"
        )
        raise failure(session, request, _verification_reason(outcome), unavailable=unavailable)
    if not subject.active or subject.directory_id != settings.ldap_directory_id:
        raise failure(session, request, "identity_changed")
    if time.monotonic() >= deadline:
        raise failure(session, request, "unavailable", unavailable=True)
    identity = _identity_for_subject(session, subject)
    if identity is not None:
        user, state = _approved_account(session, request, identity, subject)
    else:
        if not (settings.ldap_self_service_enabled and settings.hospital_access_enforced):
            raise failure(session, request, "not_approved")
        user, state, subject = _enroll_verified(session, request, subject, deadline)
    # Release the successful reservation, preserving concurrent failed attempts.
    session.execute(
        update(LdapSourceLimit)
        .where(
            LdapSourceLimit.source_hash == hashlib.sha256(bucket.encode()).hexdigest(),
            LdapSourceLimit.attempts > 0,
        )
        .values(attempts=LdapSourceLimit.attempts - 1)
    )
    return user, state, subject


def _issue_session(
    session: Session,
    request: Request,
    settings: Settings,
    user: User,
    state: LdapIdentityState,
    subject: Subject,
) -> tuple[str, dict[str, object]]:
    state.failed_attempts, state.locked_until = 0, None
    state.login_name = subject.login_name
    now = _now()
    user.last_login_at = now
    token = secrets.token_urlsafe(48)
    session.add(
        AuthSession(
            token_hash=_hash_secret(token),
            user_id=user.id,
            provider=UserIdentityProvider.LDAP,
            expires_at=now + timedelta(seconds=min(settings.auth_session_ttl_seconds, 86400)),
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
    session.flush()
    result = {
        "authenticated": True,
        "user": _user_response(
            user,
            auth_provider=UserIdentityProvider.LDAP,
            access_pending=domain_access_pending(session, user, settings),
        ).model_dump(mode="json"),
    }
    session.commit()
    return token, result


@router.get("/auth/methods")
def methods(settings: CONFIG):
    return {
        "local_enabled": settings.local_password_enabled or settings.ldap_enabled,
        "ldap_enabled": settings.ldap_enabled,
        "ldap_configured": configuration(settings) is not None,
        **({"ldap_direct_bind": True} if settings.ldap_netbios_domain else {}),
    }


@router.post("/auth/ldap/login")
def login(
    payload: Login, request: Request, response: Response, session: DB, settings: CONFIG
) -> dict[str, object]:
    try:
        mark_attempt(request, "ldap", payload.username)
        if not password_valid(payload.password.get_secret_value()):
            raise failure(session, request, "invalid_input")
        if configuration(settings) is None:
            raise failure(session, request, "unavailable", unavailable=True)
        if not source_allowed(session, request):
            raise failure(session, request, "source_limited")

        deadline = time.monotonic() + settings.ldap_request_timeout_seconds
        provider = directory_for(request)
        if settings.ldap_netbios_domain:
            user, state, verified = _accept_direct(
                session, request, settings, payload, provider, deadline
            )
        else:
            found = provider.perform(settings, "lookup", payload.username, deadline=deadline)
            if found.code in {"NOT_FOUND", "INVALID_INPUT"}:
                raise failure(session, request, "invalid_credentials")
            if found.code == "AMBIGUOUS":
                raise failure(session, request, "ambiguous_login")
            subject = found.subject
            if (
                found.code != "OK"
                or subject is None
                or subject.directory_id != settings.ldap_directory_id
            ):
                raise failure(session, request, "unavailable", unavailable=True)
            identity = _identity_for_subject(session, subject)
            if identity is None:
                user, state, verified = _accept_self_service(
                    session, request, settings, payload, provider, subject, deadline
                )
            else:
                user, state, verified = _accept_approved(
                    session, request, settings, payload, provider, subject, identity, deadline
                )
        token, result = _issue_session(session, request, settings, user, state, verified)
    except (OperationalError, IntegrityError):
        session.rollback()
        raise AppError(
            "AUTH_STORAGE_UNAVAILABLE", "Authentication temporarily unavailable", 503
        ) from None
    finally:
        payload.password = SecretStr("")
    _set_session_cookie(response, token, settings)
    return result


@router.post("/admin/ldap/connection-test")
def check_connection(request: Request, response: Response, _admin: ADMIN, settings: CONFIG):
    response.headers["Cache-Control"] = "no-store"
    if configuration(settings) is None:
        return {"status": "NOT_CONFIGURED"}
    code = directory_for(request).perform(settings, "probe").code
    return {
        "status": code
        if code in {"OK", "DIRECTORY_IDENTITY_FAILED", "DIRECTORY_PROFILE_FAILED"}
        else "UNAVAILABLE"
    }


@router.post("/admin/ldap/lookup")
def lookup(payload: Lookup, request: Request, _admin: ADMIN, settings: CONFIG):
    if settings.ldap_netbios_domain:
        raise AppError(
            "DIRECTORY_SELF_ENROLLMENT_ONLY", "Sign in with the domain account first", 409
        )
    outcome = directory_for(request).perform(settings, "lookup", payload.username)
    if outcome.code == "AMBIGUOUS":
        raise AppError("DIRECTORY_USER_AMBIGUOUS", "Use the employee's full sign-in name", 409)
    if outcome.code in {"NOT_FOUND", "INVALID_INPUT"}:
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
    if settings.ldap_netbios_domain:
        raise AppError(
            "DIRECTORY_SELF_ENROLLMENT_ONLY", "Sign in with the domain account first", 409
        )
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
