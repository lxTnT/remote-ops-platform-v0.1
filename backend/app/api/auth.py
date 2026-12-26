"""Feishu OAuth login, server-side sessions, and current-user endpoints."""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, NoReturn

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.security_audit import source_ip
from app.auth.hospital_access import has_visible_granted_hospital
from app.auth.provider import (
    FeishuIdentity,
    FeishuProvider,
    FeishuProviderError,
    HttpFeishuProvider,
)
from app.core.config import Settings, get_settings
from app.db.models import (
    AuditLog,
    AuthSession,
    LdapIdentityState,
    OAuthState,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
DBSession = Annotated[Session, Depends(get_db)]

OAUTH_STATE_COOKIE = "feishu_oauth_state"
SESSION_COOKIE = "platform_session"


class CurrentUserResponse(BaseModel):
    id: str
    name: str
    role: UserRole
    status: UserStatus
    auth_provider: UserIdentityProvider | None = None
    password_change_required: bool = False
    access_pending: bool = False


class LogoutResponse(BaseModel):
    logged_out: bool


def get_feishu_provider() -> FeishuProvider:
    return HttpFeishuProvider(get_settings())


ProviderDependency = Annotated[FeishuProvider, Depends(get_feishu_provider)]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _audit(
    session: Session,
    request: Request,
    *,
    action: str,
    result: str,
    actor_user_id: object | None = None,
    object_id: object | None = None,
    reason: str | None = None,
    provider: str = "feishu",
) -> None:
    """Write only fixed event metadata; never write OAuth inputs or provider tokens."""

    summary = {"provider": provider}
    if reason is not None:
        summary["reason"] = reason
    if action == "AUTH_LOGIN" and result == "FAILURE" and hasattr(request.state, "login_ref"):
        summary["login_ref"] = request.state.login_ref
    session.add(
        AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            object_type="USER" if actor_user_id is not None else "AUTHENTICATION",
            object_id=object_id,
            result=result,
            source_ip=source_ip(request),
            change_summary=summary,
        )
    )


def _fail(
    session: Session,
    request: Request,
    *,
    code: str,
    status_code: int,
    reason: str,
    actor_user_id: object | None = None,
    provider: str = "feishu",
) -> NoReturn:
    session.rollback()
    try:
        _audit(
            session,
            request,
            action="AUTH_LOGIN_FAILED",
            result="FAILURE",
            actor_user_id=actor_user_id,
            reason=reason,
            provider=provider,
        )
        session.commit()
    except Exception:
        session.rollback()
        logger.warning("unable to persist authentication failure audit reason=%s", reason)
    raise AppError(code, "Authentication failed", status_code=status_code)


def _validate_identity(identity: FeishuIdentity, settings: Settings) -> None:
    if (
        not identity.feishu_user_id
        or len(identity.feishu_user_id) > 128
        or not identity.name.strip()
        or len(identity.name) > 255
    ):
        raise AppError("AUTH_IDENTITY_INVALID", "Authentication failed", status_code=400)
    allowed_tenants = set(settings.feishu_allowed_tenant_keys)
    if allowed_tenants and identity.tenant_key not in allowed_tenants:
        raise AppError("AUTH_TENANT_MISMATCH", "Authentication failed", status_code=403)


def _set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.auth_session_ttl_seconds,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="strict",
        path="/",
    )


def _delete_auth_cookie(response: Response, name: str, settings: Settings) -> None:
    response.delete_cookie(
        name,
        path="/",
        secure=settings.auth_cookie_secure,
        httponly=True,
        samesite="strict",
    )


def _user_response(
    user: User,
    *,
    auth_provider: UserIdentityProvider | None = None,
    access_pending: bool = False,
) -> CurrentUserResponse:
    return CurrentUserResponse(
        id=str(user.id),
        name=user.name,
        role=user.role,
        status=user.status,
        auth_provider=auth_provider,
        password_change_required=bool(
            user.local_credentials is not None and user.local_credentials.password_must_change
        ),
        access_pending=access_pending,
    )


def domain_access_pending(
    session: Session,
    user: User,
    settings: Settings,
    *,
    at: datetime | None = None,
) -> bool:
    """Check the current eligibility of a self-enrolled LDAP identity."""

    identity = session.get(LdapIdentityState, user.id)
    if identity is None or identity.self_enrolled_at is None:
        return False
    if not settings.hospital_access_enforced:
        return True
    if user.role == UserRole.ADMIN:
        return False

    # Enforcement was checked above. The grant predicate always applies scope.
    eligible = has_visible_granted_hospital(user.id, at or _now())
    return not bool(session.scalar(select(eligible)))


@router.get("/feishu/login", summary="Start Feishu OAuth login")
def feishu_login(
    request: Request,
    session: DBSession,
    provider: ProviderDependency,
    settings: Annotated[Settings, Depends(get_settings)],
) -> RedirectResponse:
    if not settings.feishu_oauth_enabled:
        raise AppError("AUTH_PROVIDER_DISABLED", "Authentication provider is disabled", 404)
    state = secrets.token_urlsafe(32)
    try:
        authorization_url = provider.authorization_url(state)
    except FeishuProviderError as exc:
        _fail(
            session,
            request,
            code="AUTH_PROVIDER_NOT_CONFIGURED",
            status_code=503,
            reason=exc.reason,
        )

    state_row = OAuthState(
        state_hash=_hash_secret(state),
        expires_at=_now() + timedelta(seconds=settings.auth_state_ttl_seconds),
    )
    session.add(state_row)
    _audit(session, request, action="AUTH_LOGIN_STARTED", result="SUCCESS")
    try:
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.exception("unable to persist OAuth state")
        raise AppError("AUTH_STORAGE_UNAVAILABLE", "Authentication failed", 503) from exc

    response = RedirectResponse(authorization_url, status_code=302)
    response.set_cookie(
        OAUTH_STATE_COOKIE,
        state,
        max_age=settings.auth_state_ttl_seconds,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="strict",
        path="/",
    )
    return response


@router.get("/feishu/callback", summary="Complete Feishu OAuth login")
def feishu_callback(
    request: Request,
    response: Response,
    session: DBSession,
    provider: ProviderDependency,
    settings: Annotated[Settings, Depends(get_settings)],
    state: Annotated[str | None, Query(max_length=512)] = None,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    error: Annotated[str | None, Query(max_length=128)] = None,
) -> JSONResponse:
    if not settings.feishu_oauth_enabled:
        raise AppError("AUTH_PROVIDER_DISABLED", "Authentication provider is disabled", 404)
    state_cookie = request.cookies.get(OAUTH_STATE_COOKIE)
    if not state or not state_cookie or not secrets.compare_digest(state, state_cookie):
        _fail(
            session,
            request,
            code="AUTH_STATE_INVALID",
            status_code=400,
            reason="state_mismatch",
        )
    assert state is not None

    state_row = session.scalar(
        select(OAuthState).where(
            OAuthState.state_hash == _hash_secret(state),
            OAuthState.consumed_at.is_(None),
            OAuthState.expires_at > _now(),
        )
    )
    if state_row is None:
        _fail(
            session,
            request,
            code="AUTH_STATE_INVALID",
            status_code=400,
            reason="state_unknown_expired_or_replayed",
        )
    assert state_row is not None

    state_row.consumed_at = _now()
    session.commit()
    if error is not None or not code:
        _fail(
            session,
            request,
            code="AUTH_PROVIDER_DENIED" if error else "AUTH_CODE_INVALID",
            status_code=400,
            reason="provider_denied" if error else "missing_code",
        )
    assert code is not None

    try:
        identity = provider.authenticate(code)
        _validate_identity(identity, settings)
    except AppError as exc:
        _fail(
            session,
            request,
            code=exc.code,
            status_code=exc.status_code,
            reason=exc.code.lower(),
        )
    except FeishuProviderError as exc:
        _fail(
            session,
            request,
            code=(
                "AUTH_CODE_INVALID"
                if exc.reason == "invalid_authorization_code"
                else "AUTH_PROVIDER_UNAVAILABLE"
            ),
            status_code=400 if exc.reason == "invalid_authorization_code" else 502,
            reason=exc.reason,
        )
    except Exception:
        logger.warning("feishu provider adapter failed without a safe reason")
        _fail(
            session,
            request,
            code="AUTH_PROVIDER_UNAVAILABLE",
            status_code=502,
            reason="adapter_error",
        )

    user = session.scalar(
        select(User).where(User.feishu_user_id == identity.feishu_user_id).with_for_update()
    )
    if user is None:
        identity_user_id = session.scalar(
            select(UserIdentity.user_id).where(
                UserIdentity.provider == UserIdentityProvider.FEISHU,
                UserIdentity.external_id == identity.feishu_user_id,
            )
        )
        if identity_user_id is not None:
            user = session.scalar(select(User).where(User.id == identity_user_id).with_for_update())
    if user is None:
        role = (
            UserRole.ADMIN
            if identity.feishu_user_id in set(settings.admin_feishu_user_ids)
            else UserRole.OPERATOR
        )
        user = User(
            feishu_user_id=identity.feishu_user_id,
            name=identity.name,
            role=role,
            status=UserStatus.ACTIVE,
        )
        session.add(user)
        session.flush()
        session.add(
            UserIdentity(
                user_id=user.id,
                provider=UserIdentityProvider.FEISHU,
                external_id=identity.feishu_user_id,
            )
        )
    elif user.status == UserStatus.DISABLED:
        _fail(
            session,
            request,
            code="AUTH_USER_DISABLED",
            status_code=403,
            reason="user_disabled",
            actor_user_id=user.id,
        )
    else:
        user.name = identity.name
        if not session.scalar(
            select(UserIdentity.id).where(
                UserIdentity.user_id == user.id,
                UserIdentity.provider == UserIdentityProvider.FEISHU,
                UserIdentity.external_id == identity.feishu_user_id,
            )
        ):
            session.add(
                UserIdentity(
                    user_id=user.id,
                    provider=UserIdentityProvider.FEISHU,
                    external_id=identity.feishu_user_id,
                )
            )

    user.last_login_at = _now()
    raw_session_token = secrets.token_urlsafe(48)
    auth_session = AuthSession(
        token_hash=_hash_secret(raw_session_token),
        user_id=user.id,
        provider=UserIdentityProvider.FEISHU,
        expires_at=_now() + timedelta(seconds=settings.auth_session_ttl_seconds),
    )
    session.add(auth_session)
    _audit(
        session,
        request,
        action="AUTH_LOGIN",
        result="SUCCESS",
        actor_user_id=user.id,
        object_id=user.id,
    )
    try:
        session.commit()
    except Exception as exc:
        session.rollback()
        logger.exception("unable to persist authenticated session")
        raise AppError("AUTH_STORAGE_UNAVAILABLE", "Authentication failed", 503) from exc

    json_response = JSONResponse(
        status_code=200,
        content={
            "user": _user_response(user, auth_provider=UserIdentityProvider.FEISHU).model_dump(
                mode="json"
            ),
            "authenticated": True,
        },
        headers={"Cache-Control": "no-store"},
    )
    _set_session_cookie(json_response, raw_session_token, settings)
    _delete_auth_cookie(json_response, OAUTH_STATE_COOKIE, settings)
    return json_response


def _current_user(
    session: Session, request: Request, *, invitation_access: bool = False
) -> tuple[AuthSession, User]:
    raw_token = request.cookies.get(SESSION_COOKIE)
    if not raw_token:
        raise AppError("AUTHENTICATION_REQUIRED", "Authentication required", status_code=401)
    auth_session = session.scalar(
        select(AuthSession)
        .options(joinedload(AuthSession.user))
        .where(AuthSession.token_hash == _hash_secret(raw_token))
    )
    if (
        auth_session is None
        or auth_session.revoked_at is not None
        or auth_session.expires_at <= _now()
    ):
        raise AppError("AUTHENTICATION_REQUIRED", "Authentication required", status_code=401)
    user = auth_session.user
    if user.status == UserStatus.DISABLED:
        if auth_session.provider == UserIdentityProvider.LDAP:
            from app.auth.domain_sessions import revoke_subject
            revoke_subject(session, user.id)
            session.commit()
            raise AppError("AUTHENTICATION_REQUIRED", "Authentication required", 401)
        auth_session.revoked_at = _now()
        session.commit()
        raise AppError("AUTH_USER_DISABLED", "Authentication failed", status_code=403)
    request.state.security_actor = (session, user.id)
    if auth_session.provider == UserIdentityProvider.LDAP:
        from app.auth.domain_sessions import verify_domain_session
        verify_domain_session(session, request, auth_session, user)
        if (
            (request.method, request.url.path) != ("GET", "/api/v1/auth/me")
            and domain_access_pending(session, user, get_settings())
            and not (invitation_access and get_settings().hospital_access_enforced)
        ):
            raise AppError("ACCESS_PENDING", "Hospital access has not been granted", 403)
    return auth_session, user


def get_current_auth(request: Request, session: DBSession) -> tuple[AuthSession, User]:
    """Authenticate a protected route that also needs the exact session binding."""

    return _checked_auth(request, session, invitation_access=False)


def get_invitation_auth(request: Request, session: DBSession) -> tuple[AuthSession, User]:
    return _checked_auth(request, session, invitation_access=True)


def _checked_auth(
    request: Request, session: Session, *, invitation_access: bool
) -> tuple[AuthSession, User]:
    auth_session, user = _current_user(session, request, invitation_access=invitation_access)
    if (
        user.local_credentials is not None
        and user.local_credentials.password_must_change
        and request.url.path
        not in {
            "/api/v1/auth/me",
            "/api/v1/auth/local/change-password",
            "/api/v1/auth/logout",
        }
    ):
        raise AppError(
            "PASSWORD_CHANGE_REQUIRED",
            "Password change is required",
            status_code=403,
        )
    return auth_session, user


def get_current_user(request: Request, session: DBSession) -> User:
    """Dependency for protected routes outside the authentication router."""

    return get_current_auth(request, session)[1]


def require_admin(request: Request, session: DBSession) -> User:
    user = get_current_user(request, session)
    if user.role != UserRole.ADMIN:
        raise AppError("FORBIDDEN", "Administrator permission required", status_code=403)
    return user


@router.get("/me", response_model=CurrentUserResponse, summary="Get current platform user")
def current_user(request: Request, response: Response, session: DBSession) -> CurrentUserResponse:
    auth_session, user = _current_user(session, request)
    response.headers["Cache-Control"] = "no-store"
    return _user_response(
        user,
        auth_provider=auth_session.provider,
        access_pending=(
            auth_session.provider == UserIdentityProvider.LDAP
            and domain_access_pending(session, user, get_settings())
        ),
    )


@router.post("/logout", response_model=LogoutResponse, summary="End current platform session")
def logout(
    request: Request,
    response: Response,
    session: DBSession,
    settings: Annotated[Settings, Depends(get_settings)],
) -> LogoutResponse:
    raw_token = request.cookies.get(SESSION_COOKIE)
    if raw_token:
        auth_session = session.scalar(
            select(AuthSession)
            .options(joinedload(AuthSession.user))
            .where(AuthSession.token_hash == _hash_secret(raw_token))
        )
        if auth_session is not None and auth_session.revoked_at is None:
            auth_session.revoked_at = _now()
            _audit(
                session,
                request,
                action="AUTH_LOGOUT",
                result="SUCCESS",
                actor_user_id=auth_session.user_id,
                object_id=auth_session.user_id,
            )
            session.commit()
    _delete_auth_cookie(response, SESSION_COOKIE, settings)
    _delete_auth_cookie(response, OAUTH_STATE_COOKIE, settings)
    return LogoutResponse(logged_out=True)
