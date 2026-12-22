"""Business authorization and durable state for two-person collaboration."""

from __future__ import annotations

import hashlib
import json
import secrets
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import and_, case, false, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.api.errors import AppError
from app.auth.hospital_access import (
    hospital_access_enforced,
    lock_hospital_access,
    require_lease_hospital_access,
)
from app.collaboration.gateway import CollaborationGateway, Command, CommandKind, Member, Snapshot
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    AuthSession,
    CollaborationOperation,
    CollaborationPairingCode,
    CollaborationRecipientConfirmation,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    GuacamoleRevokeOutbox,
    Hospital,
    LdapIdentityState,
    LocalCredential,
    RemoteEnvironment,
    RemoteSession,
    User,
    UserIdentity,
    UserIdentityProvider,
    UserRole,
    UserStatus,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    utcnow,
)
from app.proxmox.provider import ProxmoxProvider
from app.workspaces.reuse import LeaseDirectoryCleaner

PAIRING_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
PAIRING_LIFETIME = timedelta(minutes=2)
INVITATION_LIFETIME = timedelta(minutes=3)
RECIPIENT_SEARCH_LIMIT = 10


def enabled() -> bool:
    settings = get_settings()
    return settings.collaboration_enabled and settings.browser_transport_mode == "https"


def reject(code: str, message: str, status: int = 409) -> AppError:
    return AppError("COLLABORATION_" + code, message, status)


def require_enabled() -> None:
    if not enabled():
        raise reject("DISABLED", "Collaboration is disabled", 404)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _audit(session: Session, row: WorkspaceCollaboration, actor: UUID | None, action: str) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor,
            action="COLLABORATION_" + action,
            object_type="WORKSPACE_COLLABORATION",
            object_id=row.id,
            result="SUCCESS",
            change_summary={"epoch": row.epoch, "state": row.state},
        )
    )


def _auth_remaining_ms(session: Session, user_id: UUID, auth_session_id: UUID | None) -> int:
    if auth_session_id is None:
        return 0
    token = session.get(AuthSession, auth_session_id, populate_existing=True)
    user = session.get(User, user_id, populate_existing=True)
    now = utcnow()
    if (
        token is None
        or token.user_id != user_id
        or token.revoked_at is not None
        or token.expires_at <= now
        or user is None
        or user.role != UserRole.OPERATOR
        or user.status != UserStatus.ACTIVE
        or (
            user.local_credentials is not None
            and (
                user.local_credentials.password_must_change
                or (user.local_credentials.locked_until or datetime.min) > now
            )
        )
    ):
        return 0
    expires = token.expires_at
    if token.provider == UserIdentityProvider.LDAP:
        config = get_settings()
        ldap_state = session.get(LdapIdentityState, user_id)
        if (
            not config.ldap_enabled
            or ldap_state is None
            or (ldap_state.locked_until or datetime.min) > now
            or token.ldap_verified_at is None
            or config.ldap_directory_id != ldap_state.directory_id
            or not (config.ldap_recheck_seconds == 0 or 30 <= config.ldap_recheck_seconds <= 900)
        ):
            return 0
        identity = ldap_state.directory_id + ":" + str(ldap_state.object_guid)
        if (
            token.ldap_identity_key != identity
            or session.scalar(
                select(UserIdentity.id).where(
                    UserIdentity.user_id == user_id,
                    UserIdentity.provider == UserIdentityProvider.LDAP,
                    UserIdentity.external_id == identity,
                )
            )
            is None
        ):
            return 0
        if config.ldap_recheck_seconds:
            expires = min(
                expires,
                token.ldap_verified_at + timedelta(seconds=config.ldap_recheck_seconds),
            )
    return max(0, int((expires - now).total_seconds() * 1000))


def _environment_visible(session: Session, lease: WorkspaceLease) -> bool:
    from app.api.remote_environments import _operator_environment_visibility

    return (
        session.scalar(
            select(RemoteEnvironment.id)
            .join(Hospital, Hospital.id == RemoteEnvironment.hospital_id)
            .where(
                RemoteEnvironment.id == lease.remote_environment_id,
                Hospital.feishu_record_id.is_not(None),
                *_operator_environment_visibility(),
            )
        )
        is not None
    )


def _has_lease_hospital_scope(
    session: Session, lease: WorkspaceLease, user_id: UUID, *, locked: bool = False
) -> bool:
    try:
        require_lease_hospital_access(session, lease, user_id=user_id, locked=locked)
    except AppError as error:
        if error.code != "HOSPITAL_ACCESS_DENIED":
            raise
        return False
    return True


def _require_collaboration_scope(
    session: Session, row: WorkspaceCollaboration, lease: WorkspaceLease
) -> None:
    if lease.user_id != row.owner_user_id:
        raise reject("NOT_FOUND", "Collaboration is not available", 404)
    require_lease_hospital_access(session, lease, user_id=row.owner_user_id, locked=True)


def launch_tracking_allowed(session: Session, lease: WorkspaceLease) -> bool:
    if not enabled() or not _file_policy_supported(lease):
        return False
    owner = session.get(User, lease.user_id)
    return (
        owner is not None
        and owner.role == UserRole.OPERATOR
        and owner.status == UserStatus.ACTIVE
        and _environment_visible(session, lease)
        and _has_lease_hospital_scope(session, lease, lease.user_id)
    )


def _file_policy_supported(lease: WorkspaceLease) -> bool:
    return get_settings().collaboration_file_transfer_enabled or not (
        lease.file_upload_enabled or lease.file_download_enabled
    )


def _eligible_instance(
    session: Session, lease: WorkspaceLease, *, lock: bool = False
) -> WorkspaceInstance | None:
    if (
        not enabled()
        or lease.status != WorkspaceLeaseStatus.IN_USE
        or lease.expected_end_at <= utcnow()
        or lease.disconnect_requested_at is not None
        or not _file_policy_supported(lease)
    ):
        return None
    query = select(WorkspaceInstance).where(WorkspaceInstance.id == lease.workspace_instance_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    instance = session.scalar(query)
    if instance is None or not _environment_visible(session, lease):
        return None
    return instance


def _parent(session: Session, lease: WorkspaceLease, *, lock: bool) -> RemoteSession | None:
    instance = _eligible_instance(session, lease, lock=lock)
    if instance is None:
        return None
    query = select(RemoteSession).where(
        RemoteSession.lease_id == lease.id,
        RemoteSession.disconnected_at.is_(None),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    parents = session.scalars(query.limit(2)).all()
    if len(parents) != 1:
        return None
    parent = parents[0]
    if not (
        instance.guacamole_connection_id
        and parent.connection_id == instance.guacamole_connection_id
        and parent.launch_reference
        and parent.connect_event_id
        and parent.ticket_digest
        and parent.browser_session_digest
    ):
        return None
    try:
        UUID(parent.guacamole_session_id)
    except ValueError:
        return None
    if (
        session.scalar(
            select(GuacamoleLaunchIntent.id).where(
                GuacamoleLaunchIntent.lease_id == lease.id,
                GuacamoleLaunchIntent.launch_reference == parent.launch_reference,
                GuacamoleLaunchIntent.connection_id == parent.connection_id,
                GuacamoleLaunchIntent.status == GuacamoleLaunchIntentStatus.CONNECTED,
                GuacamoleLaunchIntent.catalog_digest.is_(None),
                GuacamoleLaunchIntent.collaboration_tracking.is_(True),
            )
        )
        is None
    ):
        return None
    return parent


def open_collaboration(
    session: Session, lease_id: UUID, *, lock: bool = False
) -> WorkspaceCollaboration | None:
    query = select(WorkspaceCollaboration).where(
        WorkspaceCollaboration.lease_id == lease_id,
        WorkspaceCollaboration.active_parent_id.is_not(None),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.scalars(query).one_or_none()


def admission_fenced(session: Session, lease_id: UUID) -> bool:
    row = open_collaboration(session, lease_id, lock=True)
    return row is not None and row.state != "invited"


def collaboration_available(session: Session, lease: WorkspaceLease) -> bool:
    if not _has_lease_hospital_scope(session, lease, lease.user_id) or (
        _parent(session, lease, lock=False) is None
    ):
        return False
    row = open_collaboration(session, lease.id)
    return row is None or (row.state == "invited" and row.invitation_expires_at <= utcnow())


def _require_parent(session: Session, lease: WorkspaceLease) -> RemoteSession:
    parent = _parent(session, lease, lock=True)
    if parent is None:
        raise reject("PARENT_UNAVAILABLE", "An eligible active remote desktop is required")
    return parent


def _check_parent(session: Session, lease: WorkspaceLease, row: WorkspaceCollaboration) -> None:
    parent = _require_parent(session, lease)
    if (
        parent.id != row.remote_session_id
        or lease.workspace_instance_id != row.instance_id
        or parent.launch_reference != row.launch_reference
        or parent.guacamole_session_id != row.original_tunnel_id
    ):
        raise reject("PARENT_UNAVAILABLE", "The original remote desktop is no longer active")


def collaboration_available_for_invite(
    session: Session, lease: WorkspaceLease, row: WorkspaceCollaboration
) -> bool:
    parent = _parent(session, lease, lock=False)
    return (
        parent is not None
        and parent.id == row.remote_session_id
        and row.owner_user_id == lease.user_id
        and row.instance_id == lease.workspace_instance_id
        and row.launch_reference == parent.launch_reference
        and row.original_tunnel_id == parent.guacamole_session_id
        and (_auth_remaining_ms(session, row.owner_user_id, row.owner_auth_session_id) > 0)
        and _has_lease_hospital_scope(session, lease, row.owner_user_id)
        and session.scalar(
            select(User.id).where(
                User.id == row.guest_user_id, *_recipient_eligibility(lease.user_id)
            )
        ) is not None
    )


def locked_lease(session: Session, lease_id: UUID) -> WorkspaceLease:
    from app.workspaces.service import _locked_lease

    return _locked_lease(session, lease_id)


def _owner_lease(session: Session, lease_id: UUID, user_id: UUID) -> WorkspaceLease:
    lease = locked_lease(session, lease_id)
    if lease.user_id != user_id:
        raise reject("NOT_FOUND", "Collaboration is not available", 404)
    return lease


def _recipient_eligibility(owner_id: UUID) -> tuple[ColumnElement[bool], ...]:
    return (
        User.id != owner_id,
        User.role == UserRole.OPERATOR,
        User.status == UserStatus.ACTIVE,
        ~select(LdapIdentityState.user_id).where(
            LdapIdentityState.user_id == User.id,
            LdapIdentityState.locked_until > utcnow(),
        ).correlate(User).exists(),
        ~User.local_credentials.has(
            or_(
                LocalCredential.password_must_change.is_(True),
                LocalCredential.locked_until > utcnow(),
            )
        ),
    )


def search_recipients(
    session: Session, lease_id: UUID, owner_id: UUID, query: str
) -> list[dict[str, str]]:
    require_enabled()
    lease = session.get(WorkspaceLease, lease_id)
    if lease is None or lease.user_id != owner_id:
        raise reject("NOT_FOUND", "Collaboration is not available", 404)
    require_lease_hospital_access(session, lease, user_id=owner_id)
    if not collaboration_available(session, lease):
        raise reject("PARENT_UNAVAILABLE", "An eligible active remote desktop is required")
    prefix = query.strip()
    if not 2 <= len(prefix) <= 80 or not prefix.isprintable():
        raise reject("SEARCH_INVALID", "Enter a name or platform login prefix", 422)
    pattern = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    settings = get_settings()
    directory = (
        LdapIdentityState.directory_id == settings.ldap_directory_id
        if settings.ldap_enabled
        else false()
    )
    rows = session.execute(
        select(User.id, User.name, LocalCredential.username, LdapIdentityState.login_name)
        .outerjoin(LocalCredential, LocalCredential.user_id == User.id)
        .outerjoin(LdapIdentityState, and_(LdapIdentityState.user_id == User.id, directory))
        .where(
            *_recipient_eligibility(owner_id),
            or_(
                User.name.ilike(pattern, escape="!"),
                LocalCredential.username.ilike(pattern, escape="!"),
                LdapIdentityState.login_name.ilike(pattern, escape="!"),
            ),
        )
        .order_by(User.name, User.id)
        .limit(RECIPIENT_SEARCH_LIMIT)
    )
    recipients = []
    for user_id, name, username, directory_login in rows:
        if username:
            account_hint = f"本地账号 · {username}"
        elif directory_login:
            account_hint = f"域账号 · {directory_login.partition('@')[0]}"
        else:
            account_hint = f"平台账号 · {user_id}"
        recipients.append(
            {
                "user_id": str(user_id),
                "display_name": name,
                "account_hint": account_hint,
            }
        )
    descriptions = Counter((item["display_name"], item["account_hint"]) for item in recipients)
    for item in recipients:
        if descriptions[item["display_name"], item["account_hint"]] > 1:
            item["account_hint"] += f" · {item['user_id']}"
    return recipients


def lock_for_member(
    session: Session,
    collaboration_id: UUID,
    token: AuthSession,
    user_id: UUID,
    *,
    required: Member | None = None,
    accepting: bool = False,
    require_scope: bool = False,
) -> tuple[WorkspaceLease, WorkspaceCollaboration, Member]:
    if require_scope:
        # Match access-plan writes before taking lease and collaboration row locks.
        lock_hospital_access(session)
    hint = session.get(WorkspaceCollaboration, collaboration_id)
    if hint is None or user_id not in {hint.owner_user_id, hint.guest_user_id}:
        raise reject("NOT_FOUND", "Collaboration is not available", 404)
    member: Member = "owner" if hint.owner_user_id == user_id else "guest"
    lease = locked_lease(session, hint.lease_id)
    row = session.scalar(
        select(WorkspaceCollaboration)
        .where(WorkspaceCollaboration.id == hint.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert row is not None
    bound_session = row.owner_auth_session_id if member == "owner" else row.guest_auth_session_id
    if (required and required != member) or (
        token.id != bound_session
        and not (accepting and member == "guest" and bound_session is None)
    ):
        raise reject("NOT_FOUND", "Collaboration is not available", 404)
    if require_scope:
        _require_collaboration_scope(session, row, lease)
    return lease, row, member


def issue_pairing(session: Session, token: AuthSession, user_id: UUID) -> tuple[str, datetime]:
    require_enabled()
    session.execute(select(AuthSession.id).where(AuthSession.id == token.id).with_for_update())
    now = utcnow()
    previous = session.scalars(
        select(CollaborationPairingCode)
        .where(
            CollaborationPairingCode.auth_session_id == token.id,
            CollaborationPairingCode.expires_at > now,
        )
        .with_for_update()
    ).all()
    for row in previous:
        row.expires_at = now
    code = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(10))
    expires_at = now + PAIRING_LIFETIME
    session.add(
        CollaborationPairingCode(
            user_id=user_id,
            auth_session_id=token.id,
            digest=_digest(code),
            expires_at=expires_at,
        )
    )
    session.commit()
    return code, expires_at


def _check_recipient(
    session: Session, pair: CollaborationPairingCode | None, lease: WorkspaceLease
) -> User:
    if (
        pair is None
        or pair.user_id == lease.user_id
        or pair.consumed_at is not None
        or pair.expires_at <= utcnow()
        or _auth_remaining_ms(session, pair.user_id, pair.auth_session_id) <= 0
    ):
        raise reject("CODE_INVALID", "Pairing code is invalid or expired")
    user = session.get(User, pair.user_id)
    assert user is not None
    return user


def confirm_recipient(
    session: Session, lease_id: UUID, token: AuthSession, user_id: UUID, code: str
) -> tuple[CollaborationRecipientConfirmation, User]:
    require_enabled()
    lock_hospital_access(session)
    lease = _owner_lease(session, lease_id, user_id)
    require_lease_hospital_access(session, lease, user_id=user_id, locked=True)
    parent = _require_parent(session, lease)
    row = open_collaboration(session, lease_id, lock=True)
    if row is not None and (row.state != "invited" or row.invitation_expires_at > utcnow()):
        raise reject("MEMBER_EXISTS", "This remote desktop already has a collaboration")
    pair = session.scalar(
        select(CollaborationPairingCode)
        .where(CollaborationPairingCode.digest == _digest(code.strip().upper()))
        .with_for_update()
    )
    guest = _check_recipient(session, pair, lease)
    assert pair is not None
    confirmation = session.scalar(
        select(CollaborationRecipientConfirmation).where(
            CollaborationRecipientConfirmation.lease_id == lease_id,
            CollaborationRecipientConfirmation.owner_auth_session_id == token.id,
            CollaborationRecipientConfirmation.pairing_code_id == pair.id,
        )
    )
    if confirmation is None:
        confirmation = CollaborationRecipientConfirmation(
            lease_id=lease_id,
            owner_auth_session_id=token.id,
            pairing_code_id=pair.id,
            remote_session_id=parent.id,
            expires_at=pair.expires_at,
        )
        session.add(confirmation)
    elif confirmation.remote_session_id != parent.id:
        raise reject("PARENT_UNAVAILABLE", "Generate a new code for the current remote desktop")
    session.commit()
    return confirmation, guest


def _key_values(key: str, scope: UUID, kind: str, params: dict[str, object]) -> tuple[str, str]:
    key = key.strip()
    if not 1 <= len(key) <= 128:
        raise reject("KEY_REQUIRED", "A valid idempotency key is required", 422)
    binding = {"scope": str(scope), "kind": kind, **params}
    return _digest(key), _digest(json.dumps(binding, sort_keys=True, separators=(",", ":")))


def _lookup_operation(
    session: Session, token: AuthSession, key_digest: str, fingerprint: str
) -> CollaborationOperation | None:
    session.execute(select(AuthSession.id).where(AuthSession.id == token.id).with_for_update())
    row = session.scalar(
        select(CollaborationOperation)
        .where(
            CollaborationOperation.auth_session_id == token.id,
            CollaborationOperation.key_digest == key_digest,
        )
        .with_for_update()
    )
    if row is not None and row.fingerprint != fingerprint:
        raise reject("KEY_REUSED", "Idempotency key was already used with other parameters")
    return row


def _add_operation(
    session: Session,
    collab: WorkspaceCollaboration,
    token: AuthSession,
    kind: str,
    key_digest: str,
    fingerprint: str,
) -> CollaborationOperation:
    operation = CollaborationOperation(
        id=uuid4(),
        collaboration_id=collab.id,
        auth_session_id=token.id,
        kind=kind,
        key_digest=key_digest,
        fingerprint=fingerprint,
    )
    session.add(operation)
    return operation


def invite(
    session: Session,
    lease_id: UUID,
    token: AuthSession,
    user_id: UUID,
    key: str,
    confirmation_id: UUID | None = None,
    *,
    recipient_user_id: UUID | None = None,
) -> tuple[WorkspaceCollaboration, CollaborationOperation]:
    require_enabled()
    if (confirmation_id is None) == (recipient_user_id is None):
        raise reject("RECIPIENT_INVALID", "Select exactly one recipient", 422)
    lock_hospital_access(session)
    lease = _owner_lease(session, lease_id, user_id)
    require_lease_hospital_access(session, lease, user_id=user_id, locked=True)
    selection: dict[str, object] = (
        {"recipient_user_id": str(recipient_user_id)}
        if recipient_user_id is not None
        else {"confirmation": str(confirmation_id)}
    )
    digest, fingerprint = _key_values(key, lease_id, "invite", selection)
    existing = _lookup_operation(session, token, digest, fingerprint)
    if existing is not None:
        row = session.get(WorkspaceCollaboration, existing.collaboration_id)
        assert row is not None
        return row, existing
    parent = _require_parent(session, lease)
    previous = open_collaboration(session, lease_id, lock=True)
    if previous is not None:
        if previous.state == "invited" and previous.invitation_expires_at <= utcnow():
            previous.state, previous.active_parent_id = "closed", None
            _audit(session, previous, None, "INVITATION_EXPIRED")
            session.flush()
        else:
            raise reject("MEMBER_EXISTS", "This remote desktop already has a collaboration")
    if recipient_user_id is not None:
        guest = session.scalar(
            select(User)
            .where(User.id == recipient_user_id, *_recipient_eligibility(user_id))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if guest is None:
            raise reject("RECIPIENT_INVALID", "The selected recipient is no longer eligible")
    else:
        confirmation = session.get(CollaborationRecipientConfirmation, confirmation_id)
        if (
            confirmation is None
            or confirmation.lease_id != lease_id
            or confirmation.owner_auth_session_id != token.id
            or confirmation.remote_session_id != parent.id
            or confirmation.expires_at <= utcnow()
        ):
            raise reject("RECIPIENT_INVALID", "Recipient confirmation is invalid or expired")
        pair = session.scalar(
            select(CollaborationPairingCode)
            .where(CollaborationPairingCode.id == confirmation.pairing_code_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        guest = _check_recipient(session, pair, lease)
        assert pair is not None
        pair.consumed_at = utcnow()
    assert parent.launch_reference is not None
    now = utcnow()
    row = WorkspaceCollaboration(
        id=uuid4(),
        lease_id=lease.id,
        instance_id=lease.workspace_instance_id,
        remote_session_id=parent.id,
        active_parent_id=parent.id,
        launch_reference=parent.launch_reference,
        original_tunnel_id=parent.guacamole_session_id,
        owner_user_id=user_id,
        owner_auth_session_id=token.id,
        guest_user_id=guest.id,
        invitation_expires_at=now + INVITATION_LIFETIME,
        state="invited",
        epoch=0,
    )
    session.add(row)
    operation = _add_operation(session, row, token, "invite", digest, fingerprint)
    _audit(session, row, user_id, "INVITED")
    session.commit()
    return row, operation


def decline_invitation(
    session: Session, invitation_id: UUID, token: AuthSession, user_id: UUID, key: str
) -> None:
    _, row, _ = lock_for_member(
        session, invitation_id, token, user_id, required="guest", accepting=True
    )
    digest, fingerprint = _key_values(key, invitation_id, "decline", {})
    if _lookup_operation(session, token, digest, fingerprint) is not None:
        return
    if row.state != "invited" or row.invitation_expires_at <= utcnow():
        raise reject("INVITATION_EXPIRED", "Invitation is no longer pending")
    _add_operation(session, row, token, "decline", digest, fingerprint)
    row.state, row.active_parent_id = "closed", None
    _audit(session, row, user_id, "DECLINED")
    session.commit()


def remove_guest_by_admin(
    session: Session,
    lease_id: UUID,
    collaboration_id: UUID,
    actor_id: UUID,
    gateway: CollaborationGateway,
) -> None:
    actor = session.get(User, actor_id)
    if actor is None or actor.role != UserRole.ADMIN or actor.status != UserStatus.ACTIVE:
        raise reject("ADMIN_REQUIRED", "Administrator access required", 403)
    lease = locked_lease(session, lease_id)
    row = open_collaboration(session, lease_id, lock=True)
    if (
        row is None
        or row.id != collaboration_id
        or row.owner_user_id != lease.user_id
        or row.state not in {"preparing", "active", "switching", "unknown"}
        or row.guest_left_at is not None
    ):
        raise reject("NOT_ACTIVE", "The requested collaboration is no longer active")
    row.guest_left_at = utcnow()
    operation_id = uuid4()
    row.last_operation_id = operation_id
    payload = command(row, "leave", operation_id=operation_id, actor="guest")
    _audit(session, row, actor_id, "GUEST_REMOVED")
    session.commit()
    try:
        snapshot = gateway.operation(payload)
    except AppError:
        return
    apply_snapshot(session, collaboration_id, snapshot, observed_operation_id=operation_id)


def command(
    row: WorkspaceCollaboration,
    kind: CommandKind,
    *,
    operation_id: UUID,
    actor: Member = "owner",
    expected_epoch: int | None = None,
    target: Member | None = None,
) -> Command:
    return Command(
        kind=kind,
        collaboration_id=row.id,
        operation_id=operation_id,
        lease_id=row.lease_id,
        launch_reference=row.launch_reference,
        original_tunnel_id=row.original_tunnel_id,
        actor=actor,
        expected_epoch=expected_epoch,
        target=target,
        stop_generation=row.stop_generation if kind == "stop" else None,
    )


def authorization(
    session: Session,
    row: WorkspaceCollaboration,
    lease: WorkspaceLease,
    *,
    scope_locked: bool = False,
) -> tuple[int, int]:
    if row.state in {"invited", "stopping", "closed"} or row.active_parent_id is None:
        return 0, 0
    parent = _parent(session, lease, lock=False)
    if (
        parent is None
        or lease.user_id != row.owner_user_id
        or parent.id != row.remote_session_id
        or lease.workspace_instance_id != row.instance_id
        or parent.launch_reference != row.launch_reference
        or parent.guacamole_session_id != row.original_tunnel_id
        or not _has_lease_hospital_scope(session, lease, row.owner_user_id, locked=scope_locked)
    ):
        return 0, 0
    remaining = max(0, int((lease.expected_end_at - utcnow()).total_seconds() * 1000))
    owner = min(
        remaining, _auth_remaining_ms(session, row.owner_user_id, row.owner_auth_session_id)
    )
    guest = (
        min(remaining, _auth_remaining_ms(session, row.guest_user_id, row.guest_auth_session_id))
        if row.guest_left_at is None
        else 0
    )
    return owner, guest if owner else 0


def prepare_action(
    session: Session,
    collaboration_id: UUID,
    token: AuthSession,
    user_id: UUID,
    key: str,
    kind: str,
    *,
    target: Member | None = None,
    expected_epoch: int | None = None,
    release: bool = False,
) -> tuple[WorkspaceCollaboration, CollaborationOperation, Command | None]:
    if kind in {"accept", "grant"}:
        require_enabled()
    required: Member | None = None
    if kind in {"accept", "leave"}:
        required = "guest"
    if kind == "end":
        required = "owner"
    lease, row, member = lock_for_member(
        session,
        collaboration_id,
        token,
        user_id,
        required=required,
        accepting=kind == "accept",
        require_scope=kind in {"accept", "grant", "control"},
    )
    if kind == "control":
        raise reject("SHARED_INPUT", "This collaboration uses shared desktop input")
    digest, fingerprint = _key_values(
        key,
        collaboration_id,
        kind,
        {
            "target": target,
            "epoch": expected_epoch,
            "release": release,
        },
    )
    existing = _lookup_operation(session, token, digest, fingerprint)
    if existing is not None:
        return row, existing, None
    if kind == "accept":
        _check_parent(session, lease, row)
        if row.state != "invited" or row.invitation_expires_at <= utcnow():
            raise reject("INVITATION_EXPIRED", "Invitation cannot be accepted")
        if not _auth_remaining_ms(session, row.owner_user_id, row.owner_auth_session_id) or not (
            _auth_remaining_ms(session, row.guest_user_id, token.id)
        ):
            raise reject("INVITATION_EXPIRED", "Invitation participant is no longer available")
    elif kind == "grant":
        _check_parent(session, lease, row)
        owner_ms, guest_ms = authorization(session, row, lease, scope_locked=True)
        if not owner_ms or (member == "guest" and (not guest_ms or row.writer != "owner")):
            raise reject("MEMBER_UNAVAILABLE", "Collaboration member is no longer available")
        if row.state not in {"active", "switching"}:
            raise reject("NOT_ACTIVE", "Collaboration is not active")
        if row.epoch != expected_epoch:
            raise reject("CONTROL_CONFLICT", "The session has changed. Refresh and try again.")
    elif kind == "leave":
        if row.guest_left_at is not None or row.state not in {
            "preparing",
            "active",
            "switching",
            "unknown",
        }:
            raise reject("NOT_ACTIVE", "Collaboration is not active")
    elif kind == "end" and row.state == "closed":
        raise reject("NOT_ACTIVE", "Collaboration is already closed")

    operation = _add_operation(session, row, token, kind, digest, fingerprint)
    command_kind: CommandKind
    if kind == "end":
        if row.state == "invited":
            row.state, row.active_parent_id = "closed", None
            if release:
                from app.workspaces.service import disconnect_lease

                # Store both requests atomically under the same lease lock.
                row.release_after_close = True
                _audit(session, row, user_id, "ENDED")
                disconnect_lease(session, lease_id=lease.id, user_id=user_id, idempotency_key=key)
                return row, operation, None
        else:
            row.release_after_close = row.release_after_close or release
            from app.guacamole.service import cancel_guacamole_facts

            cancel_guacamole_facts(
                session,
                lease_id=lease.id,
                reason="USER_DISCONNECT",
                cancel_connected=True,
                collaboration_stop_operation_id=operation.id,
            )
        _audit(session, row, user_id, "ENDED")
        session.commit()
        return row, operation, None
    elif kind == "accept":
        row.guest_auth_session_id = token.id
        row.state = "preparing"
        row.last_operation_id = operation.id
        command_kind = "prepare"
    else:
        command_kind = cast(CommandKind, kind)
        if kind == "leave":
            row.guest_left_at = utcnow()
            row.last_operation_id = operation.id
            if row.writer == "guest":
                row.state, row.writer = "switching", None
    payload = command(
        row,
        command_kind,
        operation_id=operation.id,
        actor="owner" if kind == "accept" else member,
        expected_epoch=expected_epoch,
        target=target,
    )
    _audit(session, row, user_id, kind.upper())
    session.commit()
    return row, operation, payload


def apply_snapshot(
    session: Session,
    collaboration_id: UUID,
    snapshot: Snapshot,
    *,
    observed_operation_id: UUID | None,
) -> WorkspaceCollaboration:
    if snapshot.state == "active":
        lock_hospital_access(session)
    hint = session.get(WorkspaceCollaboration, collaboration_id)
    assert hint is not None
    lease = locked_lease(session, hint.lease_id)
    row = session.scalar(
        select(WorkspaceCollaboration)
        .where(WorkspaceCollaboration.id == collaboration_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert row is not None
    if (
        row.state not in {"invited", "stopping", "closed"}
        and row.active_parent_id is not None
        and observed_operation_id == row.last_operation_id
        and snapshot.epoch >= row.epoch
        and snapshot.revision >= row.gateway_revision
        and snapshot.state not in {"stopping", "closed"}
    ):
        if snapshot.state == "active":
            if snapshot.writer == "guest" and row.guest_left_at is not None:
                row.state, row.writer = "switching", None
            else:
                owner_ms, guest_ms = authorization(session, row, lease, scope_locked=True)
                owner_only = snapshot.writer != "guest" and (
                    row.guest_left_at is not None
                    or row.activated_at is not None
                    or not hospital_access_enforced()
                )
                if owner_ms and (guest_ms or owner_only):
                    row.state, row.writer = "active", snapshot.writer
                    if row.activated_at is None:
                        row.activated_at = utcnow()
                        _audit(session, row, None, "ACTIVATED")
        elif not (row.state == "active" and snapshot.state == "preparing"):
            row.state, row.writer = snapshot.state, None
        row.epoch = snapshot.epoch
        row.gateway_revision = snapshot.revision
    session.commit()
    return row


def confirm_owner_timeout(
    session: Session,
    gateway: CollaborationGateway,
    *,
    collaboration_id: UUID,
    lease_id: UUID,
    launch_reference: str,
    original_tunnel_id: UUID,
    runtime_generation: UUID,
    epoch: int,
) -> None:
    from app.guacamole.service import cancel_guacamole_facts

    row = session.get(WorkspaceCollaboration, collaboration_id)
    if (
        row is None
        or row.lease_id != lease_id
        or row.launch_reference != launch_reference
        or row.original_tunnel_id != str(original_tunnel_id)
        or epoch < row.epoch
    ):
        raise reject("TIMEOUT_BINDING", "Owner timeout does not match this desktop")
    if row.state in {"closed", "stopping"}:
        return
    operation_id = session.execute(
        select(CollaborationOperation.id).where(
            CollaborationOperation.collaboration_id == row.id,
            CollaborationOperation.kind == "accept",
            CollaborationOperation.auth_session_id == row.guest_auth_session_id,
        )
    ).scalar_one_or_none()
    if operation_id is None or row.state == "invited" or row.active_parent_id is None:
        raise reject("TIMEOUT_BINDING", "No active collaboration")
    inspect = command(row, "inspect", operation_id=operation_id)
    session.commit()
    snapshot = gateway.operation(inspect)
    if (
        not snapshot.owner_timed_out
        or not snapshot.operation_observed
        or snapshot.state != "unknown"
        or snapshot.writer is not None
        or snapshot.runtime_generation != runtime_generation
        or snapshot.epoch != epoch
    ):
        raise reject("TIMEOUT_BINDING", "Owner absence was not confirmed by Gateway")
    lock_hospital_access(session)
    lease = locked_lease(session, lease_id)
    current = open_collaboration(session, lease_id, lock=True)
    if (
        current is None
        or current.id != collaboration_id
        or current.launch_reference != launch_reference
        or current.original_tunnel_id != str(original_tunnel_id)
        or current.owner_user_id != lease.user_id
        or current.instance_id != lease.workspace_instance_id
        or current.active_parent_id != current.remote_session_id
        or current.epoch > epoch
        or current.gateway_revision > snapshot.revision
    ):
        raise reject("TIMEOUT_BINDING", "Desktop changed while verifying owner absence")
    if current.state == "stopping":
        return
    if current.state not in {"preparing", "active", "switching", "unknown"}:
        raise reject("TIMEOUT_BINDING", "No active collaboration")
    _audit(session, current, None, "OWNER_ABSENT")
    cancel_guacamole_facts(
        session, lease_id=lease.id, reason="USER_DISCONNECT", cancel_connected=True
    )
    session.commit()


def request_stop(
    session: Session,
    lease: WorkspaceLease,
    operation_id: UUID | None = None,
) -> WorkspaceCollaboration | None:
    """Pin one closure generation in the same transaction that cancels the parent."""
    row = open_collaboration(session, lease.id, lock=True)
    if row is None:
        return None
    if row.stop_generation is None and lease.status == WorkspaceLeaseStatus.RELEASING:
        if lease.force_release_requested:
            _audit(session, row, None, "LEASE_FORCE_RELEASED")
        elif lease.release_reason == "lease_expired":
            _audit(session, row, None, "LEASE_EXPIRED")
        elif lease.release_reason == "hospital_access_revoked":
            _audit(session, row, None, "ACCESS_REVOKED")
        else:
            _audit(session, row, None, "LEASE_RELEASE_REQUESTED")
    if row.state == "invited":
        # Neither prepare nor a participant reservation can have reached Gateway.
        row.state, row.active_parent_id = "closed", None
        return None
    if row.stop_generation is None:
        row.state, row.writer = "stopping", None
        row.stop_generation = uuid4()
        row.stop_operation_id = operation_id or uuid4()
        _audit(session, row, None, "STOP_REQUESTED")
    return row


def reconcile_owner_revocation(session: Session, row: WorkspaceCollaboration) -> None:
    """Persist the shared stop intent on a confirmed owner authorization failure."""
    from app.guacamole.service import cancel_guacamole_facts

    lock_hospital_access(session)
    lease = locked_lease(session, row.lease_id)
    current = open_collaboration(session, lease.id, lock=True)
    if (
        current is not None
        and current.id == row.id
        and current.state not in {"invited", "stopping", "closed"}
        and authorization(session, current, lease, scope_locked=True)[0] == 0
    ):
        cancel_guacamole_facts(
            session,
            lease_id=lease.id,
            reason="USER_DISCONNECT",
            cancel_connected=True,
        )
    session.commit()


def reject_unstarted_preparation(session: Session, payload: Command) -> None:
    """Clear the local setup fence only after Gateway definitively rejected creation."""
    lease = locked_lease(session, payload.lease_id)
    row = open_collaboration(session, lease.id, lock=True)
    if (
        row is not None
        and row.id == payload.collaboration_id
        and row.state == "preparing"
        and row.last_operation_id == payload.operation_id
        and row.stop_generation is None
        and row.activated_at is None
    ):
        row.state, row.active_parent_id = "closed", None
        _audit(session, row, None, "PREPARE_REJECTED")
    session.commit()


def stop_for_revoke(session: Session, lease_id: UUID, launch_reference: str) -> Command | None:
    row = open_collaboration(session, lease_id)
    if (
        row is None
        or row.launch_reference != launch_reference
        or row.stop_operation_id is None
        or row.stop_generation is None
    ):
        return None
    return command(row, "stop", operation_id=row.stop_operation_id)


def closure_seen(
    session: Session,
    *,
    collaboration_id: UUID,
    lease_id: UUID,
    launch_reference: str,
    original_tunnel_id: str,
    operation_id: UUID,
    stop_generation: UUID,
    runtime_generation: UUID,
    witness_id: UUID,
) -> None:
    locked_lease(session, lease_id)
    row = session.scalar(
        select(WorkspaceCollaboration)
        .where(
            WorkspaceCollaboration.id == collaboration_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        row is None
        or row.lease_id != lease_id
        or row.launch_reference != launch_reference
        or row.original_tunnel_id != original_tunnel_id
        or row.stop_generation != stop_generation
        or row.stop_operation_id != operation_id
        or row.state not in {"stopping", "closed"}
    ):
        raise reject("CLOSE_BINDING", "Collaboration close evidence is outside the active stop")
    if row.close_witness_id is not None:
        if row.close_witness_id != witness_id or row.close_runtime_generation != runtime_generation:
            raise reject("CLOSE_BINDING", "Collaboration close evidence conflicts with its receipt")
    else:
        row.close_witness_id = witness_id
        row.close_runtime_generation = runtime_generation
        _audit(session, row, None, "CLOSE_WITNESSED")
    session.commit()


def recover_close_witness(session: Session, gateway: CollaborationGateway) -> None:
    """Read back one persisted stop receipt if its callback could not be delivered."""
    row = session.scalar(
        select(WorkspaceCollaboration)
        .join(
            GuacamoleRevokeOutbox,
            (GuacamoleRevokeOutbox.lease_id == WorkspaceCollaboration.lease_id)
            & (GuacamoleRevokeOutbox.launch_reference == WorkspaceCollaboration.launch_reference),
        )
        .where(
            WorkspaceCollaboration.state == "stopping",
            WorkspaceCollaboration.close_witness_id.is_(None),
            GuacamoleRevokeOutbox.status == "SUCCEEDED",
        )
        .order_by(WorkspaceCollaboration.updated_at, WorkspaceCollaboration.id)
        .limit(1)
    )
    if row is None or row.stop_operation_id is None or row.stop_generation is None:
        session.commit()
        return
    row.updated_at = utcnow()
    try:
        _inspect_closure(session, row, gateway)
    except AppError:
        session.rollback()


def recheck_release_closure(
    session: Session, lease_id: UUID, actor: UUID, gateway: CollaborationGateway
) -> None:
    lease = locked_lease(session, lease_id)
    row = open_collaboration(session, lease.id, lock=True)
    if (
        lease.status != WorkspaceLeaseStatus.RELEASING
        or lease.release_generation is None
        or row is None
        or row.state != "stopping"
        or not row.stop_operation_id
        or not row.stop_generation
        or row.close_witness_id is not None
        or not session.scalar(
            select(GuacamoleRevokeOutbox.id).where(
                GuacamoleRevokeOutbox.lease_id == lease.id,
                GuacamoleRevokeOutbox.launch_reference == row.launch_reference,
                GuacamoleRevokeOutbox.required_for_release.is_(True),
                GuacamoleRevokeOutbox.release_generation == lease.release_generation,
                GuacamoleRevokeOutbox.status == "SUCCEEDED",
            )
        )
    ):
        raise reject("RECHECK_CONFLICT", "Refresh release status before rechecking")
    _audit(session, row, actor, "CLOSE_RECHECK_REQUESTED")
    _inspect_closure(session, row, gateway)


def _inspect_closure(
    session: Session, row: WorkspaceCollaboration, gateway: CollaborationGateway
) -> None:
    if not row.stop_operation_id or not row.stop_generation:
        raise reject("CLOSE_BINDING", "Missing stop operation")
    payload = command(row, "inspect", operation_id=row.stop_operation_id)
    expected_stop_generation = row.stop_generation
    session.commit()
    snapshot = gateway.operation(payload)
    if snapshot.state != "closed":
        return
    if (
        snapshot.stop_operation_id != payload.operation_id
        or snapshot.stop_generation != expected_stop_generation
        or snapshot.runtime_generation is None
        or snapshot.witness_id is None
    ):
        raise reject("CLOSE_BINDING", "Closure evidence did not match the current stop")
    closure_seen(
        session,
        collaboration_id=payload.collaboration_id,
        lease_id=payload.lease_id,
        launch_reference=payload.launch_reference,
        original_tunnel_id=payload.original_tunnel_id,
        operation_id=payload.operation_id,
        stop_generation=expected_stop_generation,
        runtime_generation=snapshot.runtime_generation,
        witness_id=snapshot.witness_id,
    )
    session.expire_all()


def finish_closure(session: Session, lease: WorkspaceLease, row: WorkspaceCollaboration) -> bool:
    """Join independently durable revoke delivery and positive transport closure."""
    if not (
        row.state == "stopping"
        and row.close_witness_id
        and row.close_runtime_generation
        and row.stop_generation
        and row.stop_operation_id
    ):
        return False
    revoke = session.scalar(
        select(GuacamoleRevokeOutbox)
        .where(
            GuacamoleRevokeOutbox.lease_id == lease.id,
            GuacamoleRevokeOutbox.launch_reference == row.launch_reference,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if revoke is None or revoke.status != "SUCCEEDED":
        return False
    if lease.status == WorkspaceLeaseStatus.RELEASING and not (
        revoke.required_for_release and revoke.release_generation == lease.release_generation
    ):
        return False
    parent = session.scalar(
        select(RemoteSession)
        .where(RemoteSession.id == row.remote_session_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        parent is None
        or parent.lease_id != lease.id
        or parent.launch_reference != row.launch_reference
        or parent.guacamole_session_id != row.original_tunnel_id
    ):
        return False
    if parent.disconnected_at is None:
        if lease.status == WorkspaceLeaseStatus.RELEASING and not (
            parent.release_generation == lease.release_generation
            and parent.release_binding_fingerprint == lease.release_binding_fingerprint
        ):
            return False
        parent.disconnected_at = utcnow()
        parent.disconnect_reason = "COLLABORATION_CLOSED"
    row.state = "closed"
    row.active_parent_id = None
    _audit(session, row, None, "CLOSED")
    if lease.status in {WorkspaceLeaseStatus.IN_USE, WorkspaceLeaseStatus.DISCONNECTED}:
        from app.workspaces.service import mark_disconnected

        mark_disconnected(session, lease.id, actor_user_id=lease.user_id)
    session.commit()
    return True


def view(
    session: Session,
    row: WorkspaceCollaboration,
    user_id: UUID,
    *,
    confirmed: bool = True,
) -> dict[str, Any]:
    member: Member = "owner" if row.owner_user_id == user_id else "guest"
    owner_visible, guest_visible = True, True
    if hospital_access_enforced():
        lease = session.get(WorkspaceLease, row.lease_id)
        owner_visible = lease is not None and _has_lease_hospital_scope(
            session, lease, row.owner_user_id
        )
        guest_visible = owner_visible and row.guest_left_at is None
    member_visible = owner_visible if member == "owner" else guest_visible
    owner = session.get(User, row.owner_user_id) if member_visible and owner_visible else None
    guest = session.get(User, row.guest_user_id) if member_visible and guest_visible else None
    state = row.state
    if not confirmed and state not in {"invited", "stopping", "closed"}:
        state = "unknown"
    running = state in {"active", "switching"}
    guest_active = (
        row.guest_left_at is None
        and _auth_remaining_ms(session, row.guest_user_id, row.guest_auth_session_id) > 0
    )
    return {
        "id": row.id,
        "lease_id": row.lease_id,
        "role": member,
        "state": state,
        "epoch": row.epoch,
        "input_mode": "shared",
        # Retained for existing clients. Neither participant owns desktop input.
        "writer": None,
        "invitation_expires_at": (
            row.invitation_expires_at.replace(tzinfo=timezone.utc)
            if member == "owner" and state == "invited"
            else None
        ),
        "owner_display_name": owner.name if owner else "",
        "guest_display_name": guest.name if guest else "",
        "capabilities": {
            "connect": running
            and owner_visible
            and (member == "owner" or (guest_visible and guest_active and row.writer == "owner")),
            "transfer": False,
            "reclaim": False,
            "leave": member == "guest"
            and guest_active
            and state in {"preparing", "active", "switching", "unknown"},
            "end": member == "owner" and state not in {"closed", "stopping"},
        },
    }


def reconcile_workspaces(
    session: Session,
    *,
    limit: int,
    proxmox_provider: ProxmoxProvider | None = None,
    directory_cleaner: LeaseDirectoryCleaner | None = None,
) -> None:
    """Make progress on durable closure even when all browsers have left."""
    from app.guacamole.service import cancel_guacamole_facts
    from app.workspaces.service import release_lease

    rows = session.execute(
        select(WorkspaceCollaboration.id, WorkspaceCollaboration.lease_id)
        .where(
            (WorkspaceCollaboration.active_parent_id.is_not(None))
            | (WorkspaceCollaboration.release_after_close.is_(True))
        )
        .order_by(
            case(
                (WorkspaceCollaboration.close_witness_id.is_not(None), 0),
                (WorkspaceCollaboration.state == "stopping", 2),
                else_=1,
            ),
            WorkspaceCollaboration.updated_at,
            WorkspaceCollaboration.id,
        )
        .limit(limit)
    ).all()
    session.commit()
    for collaboration_id, lease_id in rows:
        try:
            lock_hospital_access(session)
            lease = locked_lease(session, lease_id)
            row = session.scalar(
                select(WorkspaceCollaboration)
                .where(
                    WorkspaceCollaboration.id == collaboration_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if row is None:
                session.rollback()
                continue
            if row.state == "invited":
                expired = row.invitation_expires_at <= utcnow()
                if expired or not collaboration_available_for_invite(session, lease, row):
                    row.state, row.active_parent_id = "closed", None
                    if expired:
                        _audit(session, row, None, "INVITATION_EXPIRED")
            elif row.state == "stopping":
                finish_closure(session, lease, row)
            elif (
                row.state != "closed"
                and authorization(session, row, lease, scope_locked=True)[0] == 0
            ):
                cancel_guacamole_facts(
                    session,
                    lease_id=lease.id,
                    reason="USER_DISCONNECT",
                    cancel_connected=True,
                )
            elif (
                row.state in {"active", "switching", "preparing", "unknown"}
                and row.guest_left_at is None
                and not _auth_remaining_ms(session, row.guest_user_id, row.guest_auth_session_id)
            ):
                row.guest_left_at = utcnow()
                _audit(session, row, None, "GUEST_INVALIDATED")

            if row.state == "closed" and row.release_after_close:
                if lease.status == WorkspaceLeaseStatus.DISCONNECTED:
                    release_lease(
                        session,
                        lease_id=lease.id,
                        user_id=lease.user_id,
                        defer_registered_completion=True,
                        proxmox_provider=proxmox_provider,
                        directory_cleaner=directory_cleaner,
                    )
                if lease.status not in {
                    WorkspaceLeaseStatus.LEASED,
                    WorkspaceLeaseStatus.IN_USE,
                    WorkspaceLeaseStatus.DISCONNECTED,
                }:
                    row.release_after_close = False
            session.commit()
        except AppError:
            session.rollback()
