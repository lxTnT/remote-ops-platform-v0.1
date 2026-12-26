"""Small, fixed-schema security events. Never persist submitted identifiers or URLs."""

import hmac
import logging
import secrets
from ipaddress import IPv6Address, ip_address

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import AuditLog

logger = logging.getLogger(__name__)
# Pseudonyms intentionally expire with the API process, unlike an unkeyed
# digest of a predictable login name. They identify attempts, not actors.
_attempt_key = secrets.token_bytes(32)

_DENIALS = {
    "ACCESS_PENDING": "HOSPITAL",
    "ACTOR_NOT_AUTHORIZED": "ADMIN_RESOURCE",
    "COLLABORATION_ADMIN_REQUIRED": "COLLABORATION",
    "COLLABORATION_OPERATOR_REQUIRED": "COLLABORATION",
    "FORBIDDEN": "ADMIN_RESOURCE",
    "HOSPITAL_ACCESS_DENIED": "HOSPITAL",
    "LEASE_FORBIDDEN": "WORKSPACE_LEASE",
    "PASSWORD_CHANGE_REQUIRED": "AUTHENTICATION",
    "SNAPSHOT_NOT_AUTHORIZED": "VM_SNAPSHOT",
}
# These replies intentionally mask out-of-scope objects as missing. Do not
# look up the object independently or claim that a permission check failed.
_UNAVAILABLE = {
    "REMOTE_ENVIRONMENT_NOT_FOUND": "REMOTE_ENVIRONMENT",
    "WORKSPACE_NOT_FOUND": "WORKSPACE_INSTANCE",
    "LEASE_NOT_FOUND": "WORKSPACE_LEASE",
    "COLLABORATION_NOT_FOUND": "COLLABORATION",
}
DENIAL_REASONS = frozenset(_DENIALS | _UNAVAILABLE)


def source_ip(request: Request) -> str | None:
    """Only the configured TCP peer may supply a single, bare X-Real-IP."""

    if request.client is None:
        return None
    peer = request.client.host
    trusted = get_settings().trusted_proxy_ip
    if trusted is None or peer != str(trusted):
        return peer
    values = request.headers.getlist("x-real-ip")
    if len(values) != 1 or "%" in values[0]:
        return peer
    try:
        address = ip_address(values[0])
    except ValueError:
        return peer
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(address)


def mark_attempt(request: Request, provider: str, username: str) -> None:
    login = username.strip().casefold()
    if provider == "ldap":
        login = login.partition("@")[0]
    if login:
        request.state.login_ref = hmac.digest(
            _attempt_key, f"{provider}:{login}".encode(), "sha256"
        ).hex()[:24]


def audit_denial(request: Request, reason: str) -> None:
    context = getattr(request.state, "security_actor", None)
    if context is None or reason not in DENIAL_REASONS:
        return
    session, user_id = context
    resource = _DENIALS.get(reason) or _UNAVAILABLE[reason]
    action = "ACCESS_DENIED" if reason in _DENIALS else "ACCESS_UNAVAILABLE"
    try:
        # Never commit pending business work from the denied request. The
        # dependency may already be closed by FastAPI when handling the error.
        session.rollback()
        with Session(bind=session.get_bind()) as audit, audit.begin():
            audit.add(
                AuditLog(
                    actor_user_id=user_id,
                    action=action,
                    result="FAILURE",
                    object_type=resource,
                    source_ip=source_ip(request),
                    change_summary={"reason": reason},
                )
            )
    except Exception:
        logger.error("ACCESS_DENIED_AUDIT_UNAVAILABLE")
