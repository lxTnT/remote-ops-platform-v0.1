"""Common LDAP session freshness; shared by /me, business and handoff auth."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from app.api.errors import AppError
from app.auth.directory import get_directory
from app.core.config import get_settings
from app.db.models import (
    AuthSession,
    LdapIdentityState,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserStatus,
)


def directory_for(request):
    return getattr(request.app.state, "directory_provider", None) or get_directory()


def revoke_subject(session, user_id):
    session.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == user_id,
            AuthSession.provider == UserIdentityProvider.LDAP,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(timezone.utc).replace(tzinfo=None))
    )


def _locked_rows(session, user_id, token_id):
    rows = None
    try:
        user = session.scalar(
            select(User)
            .where(User.id == user_id)
            .with_for_update(nowait=True)
            .execution_options(populate_existing=True)
        )
        token = session.scalar(
            select(AuthSession)
            .where(AuthSession.id == token_id)
            .with_for_update(nowait=True)
            .execution_options(populate_existing=True)
        )
        rows = (user, token)
    except OperationalError:
        session.rollback()
    return rows


def verify_domain_session(session, request, token, user):
    settings = get_settings()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    state = session.get(LdapIdentityState, user.id)
    key = state.directory_id + ":" + str(state.object_guid) if state else None
    identity = session.scalar(
        select(UserIdentity.id).where(
            UserIdentity.user_id == user.id,
            UserIdentity.provider == UserIdentityProvider.LDAP,
            UserIdentity.external_id == key,
        )
    )
    if (
        not settings.ldap_enabled
        or state is None
        or token.ldap_identity_key != key
        or identity is None
        or settings.ldap_directory_id != state.directory_id
        or token.ldap_verified_at is None
    ):
        revoke_subject(session, user.id)
        session.commit()
        raise AppError("AUTHENTICATION_REQUIRED", "Authentication required", 401)
    # Direct binds have no reusable credential. The absolute session expiry,
    # platform account status and current authorization still apply per request.
    if settings.ldap_netbios_domain and settings.ldap_recheck_seconds == 0:
        return
    if not 30 <= settings.ldap_recheck_seconds <= 900:
        raise AppError("DIRECTORY_UNAVAILABLE", "Authentication temporarily unavailable", 503)
    if token.ldap_verified_at + timedelta(seconds=settings.ldap_recheck_seconds) > now:
        return
    outcome = directory_for(request).perform(settings, "guid", str(state.object_guid))
    if outcome.code not in {"OK", "NOT_FOUND"}:
        # Neither extend freshness nor revoke a valid user on an ambiguous read.
        raise AppError("DIRECTORY_UNAVAILABLE", "Authentication temporarily unavailable", 503)
    rows = _locked_rows(session, user.id, token.id)
    if rows is None:
        raise AppError("DIRECTORY_UNAVAILABLE", "Authentication temporarily unavailable", 503)
    current_user, current_token = rows
    if current_user is None or current_token is None:
        raise AppError("AUTHENTICATION_REQUIRED", "Authentication required", 401)
    if (
        outcome.code == "NOT_FOUND"
        or outcome.subject is None
        or not outcome.subject.active
        or outcome.subject.key != key
        or current_user.status != UserStatus.ACTIVE
    ):
        revoke_subject(session, user.id)
        session.commit()
        raise AppError("AUTHENTICATION_REQUIRED", "Authentication required", 401)
    observed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    if current_token.revoked_at is not None or current_token.expires_at <= observed_at:
        raise AppError("AUTHENTICATION_REQUIRED", "Authentication required", 401)
    current_token.ldap_verified_at = observed_at
    state.login_name = outcome.subject.login_name
    # Absolute expires_at is intentionally unchanged.
    session.commit()
