from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, Protocol
from uuid import UUID, uuid4

from app.adapters import GuacamoleAdapter, GuacamoleAdapterError, HandoffRequest
from app.canonical import canonical_event_body, canonical_event_hash, canonical_json_bytes
from app.client import ControlClient, EventSendResult
from app.collaboration_transfer import START_PRESENT, START_REJECTED, TRANSFER_EVENT_PREFIX
from app.config import Settings
from app.errors import GatewayError
from app.schemas import (
    FILE_TRANSFER_DRIVE_NAME,
    AuthorizeResponse,
    CommitResponse,
    ConnectEvent,
    DisconnectEvent,
    ExtensionTransferEventRequest,
    GuestEndpointRequest,
    GuestEndpointResponse,
    Operation,
    TransferPolicyResponse,
    TransferStatusResponse,
)
from app.security import derived_opaque, digest
from app.store import (
    DISCONNECT_REVOKE_PENDING,
    BrowserSession,
    BrowserTicket,
    ClaimRecord,
    LaunchRecord,
    LaunchState,
    MemoryStore,
    OutboxEvent,
    TicketState,
    _event_retry_budget_exhausted,
    _event_retry_review_code,
    pending_connect_key,
    utcnow,
)

logger = logging.getLogger(__name__)


class GatewayStore(Protocol):
    def issue_launch(
        self,
        *,
        launch_reference: str,
        lease_id: UUID,
        connection_id: str,
        catalog_digest: str | None,
        expires_at: datetime,
        fingerprint: str,
        collaboration_tracking: bool = False,
    ) -> LaunchRecord: ...

    def revoke_launch(
        self,
        *,
        launch_reference: str,
        lease_id: UUID,
        expires_at: datetime,
        reason: str = "LEASE_RELEASED",
    ) -> None: ...

    def get_launch(self, reference: str) -> LaunchRecord | None: ...

    def get_session(self, session_id: UUID) -> BrowserSession | None: ...

    def find_session_by_digest(self, session_digest: str) -> BrowserSession | None: ...

    def find_ticket(self, ticket_digest: str) -> BrowserTicket | None: ...

    def find_ticket_by_attempt(self, attempt_id: UUID, operation: str) -> BrowserTicket | None: ...

    def create_session(self, session: BrowserSession) -> None: ...

    def create_session_and_ticket(self, session: BrowserSession, ticket: BrowserTicket) -> None: ...

    def create_ticket(self, ticket: BrowserTicket) -> None: ...

    def revoke_ticket(self, ticket_digest: str) -> None: ...

    def set_ticket_consumed(self, ticket_digest: str, location: str) -> bool: ...

    def set_ticket_ready(self, ticket_digest: str) -> bool: ...

    def claim_ticket_handoff(
        self, ticket_digest: str, *, now: datetime, lease_seconds: int
    ) -> BrowserTicket | None: ...

    def release_ticket_handoff(self, ticket_digest: str) -> None: ...

    def deactivate_session(self, session_id: UUID) -> None: ...

    def reap_expired_unconnected_sessions(self, *, now: datetime, grace_seconds: int) -> int: ...

    def find_connect_event_key(
        self,
        *,
        lease_id: UUID,
        guacamole_session_id: str,
        launch_reference: str | None = None,
    ) -> str | None: ...

    def find_event(self, event_key: str) -> OutboxEvent | None: ...

    def find_claim(
        self, launch_reference: str, attempt_id: UUID, operation: str
    ) -> ClaimRecord | None: ...

    def find_claim_by_id(self, claim_id: UUID) -> ClaimRecord | None: ...

    def create_claim(self, claim: ClaimRecord) -> None: ...

    def commit_claim(self, claim_id: UUID, session_digest: str) -> None: ...

    def enqueue_event(self, event: OutboxEvent) -> OutboxEvent: ...

    def enqueue_extension_event(self, event: OutboxEvent, *, ticket_digest: str) -> OutboxEvent: ...

    def claim_event(
        self,
        *,
        owner: str,
        now: datetime,
        lease_seconds: int,
        deadline_seconds: int = 86400,
        max_attempts: int = 10,
    ) -> OutboxEvent | None: ...

    def mark_delivered(
        self,
        event_id: UUID,
        *,
        now: datetime,
        owner: str,
        audit_only_reason: str | None = None,
    ) -> None: ...

    def mark_retryable(
        self,
        event_id: UUID,
        *,
        now: datetime,
        next_attempt: datetime,
        error_class: str,
        owner: str,
        error_http_status: int | None = None,
    ) -> None: ...

    def mark_dead_letter(self, event_id: UUID, *, error_class: str, owner: str) -> bool: ...

    def mark_manual_hold(
        self,
        event_id: UUID,
        *,
        error_code: str,
        error_http_status: int | None,
        owner: str,
        now: datetime | None = None,
    ) -> bool: ...

    def invalidate_connect_context(self, event: OutboxEvent) -> None: ...


class ControlPort(Protocol):
    def guest_endpoint(
        self, *, request_id: UUID, lease_id: UUID, connection_id: str, launch_reference: str,
        catalog_digest: str, browser_session_digest: str, authorization_id: UUID, operation: str,
    ) -> GuestEndpointResponse: ...

    def hospital_access_permitted(
        self, *, lease_id: UUID, launch_reference: str, browser_session_digest: str,
        authorization_id: UUID, ticket_digest: str,
    ) -> bool: ...

    def authorize(
        self,
        *,
        lease_id: UUID,
        launch_reference: str,
        redeem_attempt_id: UUID,
        operation: Operation,
    ) -> AuthorizeResponse: ...

    def commit(
        self,
        *,
        authorization_id: UUID,
        lease_id: UUID,
        launch_reference: str,
        browser_session_digest: str,
    ) -> CommitResponse: ...

    def send_event(self, *, event_type: str, payload: dict[str, object]) -> EventSendResult: ...

    def transfer_policy(
        self, *, lease_id: UUID, launch_reference: str
    ) -> TransferPolicyResponse: ...

    def transfer_status(
        self, *, lease_id: UUID, launch_reference: str
    ) -> TransferStatusResponse: ...


def _opaque(settings: Settings, label: str) -> str:
    return derived_opaque(settings.gateway_key.get_secret_value(), label)


@dataclass(frozen=True)
class BrowserRedirect:
    location: str
    ticket: str
    browser_session: str
    # The logical browser session survives until the connected lease boundary;
    # the one-time ticket has its own shorter, configurable handoff window.
    browser_cookie_max_age: int
    ticket_cookie_max_age: int


@dataclass(frozen=True)
class ExtensionRedeem:
    """Server-side connection mapping returned to the Guacamole extension."""

    connection_id: str
    lease_id: UUID
    launch_reference: str
    operation: Operation
    expires_at: datetime
    file_upload_enabled: bool = False
    file_download_enabled: bool = False
    file_transfer_label: str = "NO_FILE"
    file_transfer_drive_name: str = FILE_TRANSFER_DRIVE_NAME
    file_transfer_drive_path: str | None = None
    file_transfer_create_drive_path: bool = True
    file_transfer_kill_switch_enabled: bool = True
    collaboration_tracking: bool = False


def _canonical_hash(payload: Mapping[str, object]) -> str:
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _utc(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def _remaining_seconds(expires_at: datetime) -> int:
    """Return a safe integer cookie lifetime without truncating a live window."""

    return max(1, math.ceil((_utc(expires_at) - utcnow()).total_seconds()))


def _validate_commit_response(
    response: CommitResponse,
    *,
    authorization_id: UUID,
    lease_id: UUID,
    launch: LaunchRecord,
) -> None:
    """Bind the control commit response to the exact pending launch claim."""

    expires_at = _utc(response.expires_at)
    if (
        response.authorization_id != authorization_id
        or response.lease_id != lease_id
        or response.launch_reference != launch.launch_reference
        or response.status != "COMMITTED"
        or expires_at <= utcnow()
        or expires_at > _utc(launch.expires_at) + timedelta(seconds=2)
    ):
        raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)


def _validate_authorize_response(
    response: AuthorizeResponse,
    *,
    launch: LaunchRecord,
    operation: Operation,
) -> None:
    """Bind API authorization facts to the exact launch being redeemed."""

    expected_statuses = (
        {"LEASED", "DISCONNECTED"} if operation == Operation.INITIAL_REDEEM else {"DISCONNECTED"}
    )
    expires_at = _utc(response.expires_at)
    connected_expires_at = _utc(response.connected_expires_at)
    claim_expires_at = _utc(response.claim_expires_at)
    launch_expires_at = _utc(launch.expires_at)
    if (
        response.lease_id != launch.lease_id
        or response.launch_reference != launch.launch_reference
        or response.operation != operation
        or response.lease_status not in expected_statuses
        or expires_at <= utcnow()
        or expires_at > launch_expires_at + timedelta(seconds=2)
        or connected_expires_at <= utcnow()
        or connected_expires_at + timedelta(seconds=2) < expires_at
        or claim_expires_at <= utcnow()
        or claim_expires_at > expires_at
    ):
        raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
    expected_label = (
        "BOTH"
        if response.file_upload_enabled and response.file_download_enabled
        else "UPLOAD_ONLY"
        if response.file_upload_enabled
        else "DOWNLOAD_ONLY"
        if response.file_download_enabled
        else "NO_FILE"
    )
    if response.file_transfer_label != expected_label:
        raise GatewayError(
            "CONTROL_API_VERSION_MISMATCH",
            "Control API transfer policy is inconsistent",
            503,
        )
    if response.file_transfer_drive_name != FILE_TRANSFER_DRIVE_NAME:
        raise GatewayError(
            "CONTROL_API_VERSION_MISMATCH",
            "Control API transfer policy is inconsistent",
            503,
        )
    if expected_label == "NO_FILE" and response.file_transfer_drive_path is not None:
        raise GatewayError(
            "CONTROL_API_VERSION_MISMATCH",
            "Control API transfer policy is inconsistent",
            503,
        )
    if response.file_transfer_drive_path is not None and not (
        response.file_transfer_drive_path.startswith("/transfer/")
    ):
        raise GatewayError(
            "CONTROL_API_VERSION_MISMATCH",
            "Control API transfer policy is inconsistent",
            503,
        )


class GatewayService:
    def __init__(
        self,
        settings: Settings,
        *,
        store: GatewayStore | None = None,
        control: ControlPort | None = None,
        adapter: GuacamoleAdapter | None = None,
    ) -> None:
        self.settings = settings
        self.store = store or MemoryStore()
        self.control = control or ControlClient(settings)
        self.adapter = adapter
        # The policy is also fetched from the API during extension redeem, so
        # this cache only avoids an extra round trip during one Gateway
        # process.  It is not a source of truth and is safe to lose on restart.
        self._transfer_policies: dict[str, TransferPolicyResponse] = {}

    def issue_launch(
        self,
        *,
        connection_id: str,
        lease_id: UUID,
        launch_reference: str,
        expires_at: datetime,
        catalog_digest: str | None = None,
        collaboration_tracking: bool = False,
    ) -> LaunchRecord:
        now = utcnow()
        expiry = _utc(expires_at)
        if expiry <= now or expiry > now + timedelta(seconds=self.settings.launch_ttl_seconds + 2):
            raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        payload: dict[str, object] = {
            "connection_id": connection_id,
            "lease_id": str(lease_id),
            "launch_reference": launch_reference,
            "expires_at": expiry.isoformat().replace("+00:00", "Z"),
            "catalog_digest": catalog_digest,
        }
        if collaboration_tracking:
            payload["collaboration_tracking"] = True
        return self.store.issue_launch(
            launch_reference=launch_reference,
            lease_id=lease_id,
            connection_id=connection_id,
            catalog_digest=catalog_digest,
            collaboration_tracking=collaboration_tracking,
            expires_at=expiry,
            fingerprint=_canonical_hash(payload),
        )

    def revoke_launch(
        self,
        *,
        launch_reference: str,
        lease_id: UUID,
        reason: str = "LEASE_RELEASED",
    ) -> None:
        self.store.revoke_launch(
            launch_reference=launch_reference,
            lease_id=lease_id,
            expires_at=utcnow() + timedelta(seconds=self.settings.launch_ttl_seconds),
            reason=reason,
        )

    def extension_session_status(
        self, *, raw_ticket: str, browser_session: str
    ) -> Literal["ACTIVE", "REVOKED", "EXPIRED"]:
        try:
            ticket, browser, launch = self._extension_context(
                raw_ticket=raw_ticket,
                browser_session=browser_session,
                allow_revoked_ticket=True,
            )
        except GatewayError:
            return "EXPIRED"
        if launch.state == LaunchState.REVOKED:
            return "REVOKED"
        # The launch expiry limits the one-time authorization/redeem window;
        # it is not the lifetime of an already-established RDP tunnel.  Once
        # the ticket has been consumed, the durable browser-session state and
        # an explicit revoke are the only lifecycle facts used by this poll.
        if ticket.state == TicketState.CONSUMED and browser.active:
            try:
                self._require_hospital_access(
                    launch, ticket, browser
                )
            except GatewayError:
                return "REVOKED"
            return "ACTIVE"
        return "EXPIRED"

    def _require_hospital_access(
        self, launch: LaunchRecord, ticket: BrowserTicket, browser: BrowserSession
    ) -> None:
        if not self.settings.hospital_access_enforced:
            return
        if ticket.authorization_id is None or not self.control.hospital_access_permitted(
            lease_id=launch.lease_id,
            launch_reference=launch.launch_reference,
            browser_session_digest=browser.session_digest,
            authorization_id=ticket.authorization_id,
            ticket_digest=ticket.ticket_digest,
        ):
            raise GatewayError(
                "HOSPITAL_ACCESS_REVOKED", "Hospital access is unavailable", 409
            )

    def extension_transfer_status(
        self, *, raw_ticket: str, browser_session: str
    ) -> TransferStatusResponse:
        """Resolve the current launch and fetch an uncached transfer fence."""

        try:
            ticket, session, launch = self._extension_context(
                raw_ticket=raw_ticket,
                browser_session=browser_session,
                allow_revoked_ticket=True,
            )
            self._require_live_transfer_context(ticket=ticket, session=session, launch=launch)
        except GatewayError as exc:
            if exc.failure_scope == "LEASE":
                return self.lease_unsafe_transfer_status(exc.code)
            raise
        return self.transfer_status_for_launch(launch.lease_id, launch.launch_reference)

    def transfer_status_for_launch(
        self, lease_id: UUID, launch_reference: str
    ) -> TransferStatusResponse:
        transfer_status = getattr(self.control, "transfer_status", None)
        if transfer_status is None:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer status is unavailable",
                503,
            )
        try:
            status = transfer_status(lease_id=lease_id, launch_reference=launch_reference)
        except GatewayError as exc:
            if exc.failure_scope == "LEASE":
                return self.lease_unsafe_transfer_status(exc.code)
            raise
        if not isinstance(status, TransferStatusResponse):
            try:
                status = TransferStatusResponse.model_validate(status)
            except Exception as exc:
                raise GatewayError(
                    "CONTROL_API_VERSION_MISMATCH",
                    "Control API transfer status is invalid",
                    503,
                ) from exc
        if status.scope == "LEASE" and status.kill_switch_enabled:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer status scope is contradictory",
                503,
            )
        return status

    @staticmethod
    def lease_unsafe_transfer_status(reason_code: str) -> TransferStatusResponse:
        """Return a typed fence for a verified single-lease failure.

        The Java extension must not infer cancellation scope from an HTTP
        status or a free-form reason.  This response is deliberately
        fail-closed and contains no policy that could admit a new stream.
        """

        safe_reason = (
            reason_code
            if (
                reason_code
                and reason_code.isascii()
                and reason_code == reason_code.upper()
                and reason_code.replace("_", "").isalnum()
            )
            else "LEASE_TRANSFER_CONTEXT_REVOKED"
        )
        return TransferStatusResponse(
            contract_version="v1",
            scope="LEASE",
            kill_switch_enabled=False,
            state_version=0,
            lease_transfer_allowed=False,
            lease_status="UNKNOWN",
            reason_code=safe_reason[:64],
            observed_at=utcnow(),
        )

    @staticmethod
    def _require_live_transfer_context(
        *, ticket: BrowserTicket, session: BrowserSession, launch: LaunchRecord
    ) -> None:
        """Apply the strict context predicate for file-transfer operations.

        A consumed one-time ticket may continue polling while its connected
        tunnel is alive.  A revoked ticket, revoked launch, or inactive/expired
        browser session is a lease-scoped unsafe condition and must never be
        mapped to an allowed transfer response.
        """

        if launch.state != LaunchState.ISSUED:
            raise GatewayError(
                "GUACAMOLE_LAUNCH_NOT_ACTIVE",
                "Guacamole launch is not active",
                409,
                failure_scope="LEASE",
            )
        if ticket.state != TicketState.CONSUMED:
            raise GatewayError(
                "GUACAMOLE_BROWSER_SESSION_REVOKED",
                "Guacamole browser session is not active",
                409,
                failure_scope="LEASE",
            )
        if not session.active or session.expires_at <= utcnow():
            raise GatewayError(
                "GUACAMOLE_BROWSER_SESSION_REVOKED",
                "Guacamole browser session is not active",
                409,
                failure_scope="LEASE",
            )

    def _check_browser_origin(self, origin: str | None) -> None:
        allowed = {str(item).rstrip("/") for item in self.settings.browser_allowed_origins}
        if origin is None or origin.rstrip("/") not in allowed:
            raise GatewayError("BROWSER_ORIGIN_FORBIDDEN", "Browser origin is not allowed", 403)

    def _launch_for_redeem(self, reference: str) -> LaunchRecord:
        launch = self.store.get_launch(reference)
        if launch is None or launch.state != LaunchState.ISSUED or launch.expires_at <= utcnow():
            raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        return launch

    def _authorize_and_commit(
        self,
        *,
        launch: LaunchRecord,
        attempt_id: UUID,
        operation: Operation,
        session: BrowserSession,
        authorization: AuthorizeResponse | None = None,
    ) -> BrowserRedirect:
        existing_ticket = self.store.find_ticket_by_attempt(attempt_id, operation.value)
        if existing_ticket is not None:
            if (
                existing_ticket.session_id != session.id
                or existing_ticket.launch_reference != launch.launch_reference
                or existing_ticket.expires_at <= utcnow()
                or existing_ticket.state in {TicketState.REVOKED, TicketState.EXPIRED}
            ):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            existing_claim = (
                self.store.find_claim_by_id(existing_ticket.authorization_id)
                if existing_ticket.authorization_id
                else None
            )
            if existing_claim is None:
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            if existing_claim.expires_at <= utcnow() or existing_claim.state not in {
                "AUTHORIZED",
                "COMMITTED",
            }:
                raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
            if existing_claim.state != "COMMITTED":
                commit_response = self.control.commit(
                    authorization_id=existing_claim.authorization_id,
                    lease_id=launch.lease_id,
                    launch_reference=launch.launch_reference,
                    browser_session_digest=session.session_digest,
                )
                _validate_commit_response(
                    commit_response,
                    authorization_id=existing_claim.authorization_id,
                    lease_id=launch.lease_id,
                    launch=launch,
                )
                self.store.commit_claim(existing_claim.authorization_id, session.session_digest)
            self._require_hospital_access(launch, existing_ticket, session)
            if not self.store.set_ticket_ready(existing_ticket.ticket_digest):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            ticket = _opaque(self.settings, f"ticket:{existing_ticket.authorization_id}")
            return BrowserRedirect(
                location="/v1/browser/handoff",
                ticket=ticket,
                browser_session=_opaque(self.settings, f"session:{session.id}"),
                browser_cookie_max_age=_remaining_seconds(session.expires_at),
                ticket_cookie_max_age=_remaining_seconds(existing_ticket.expires_at),
            )
        claim_response = authorization or self.control.authorize(
            lease_id=launch.lease_id,
            launch_reference=launch.launch_reference,
            redeem_attempt_id=attempt_id,
            operation=operation,
        )
        _validate_authorize_response(claim_response, launch=launch, operation=operation)
        connected_expires_at = _utc(claim_response.connected_expires_at)
        persisted_session = self.store.get_session(session.id)
        if persisted_session is None:
            # The initial session is not durable yet, so replace the launch
            # handoff placeholder with the lease/CONNECTED boundary.
            session.expires_at = connected_expires_at
        elif session.expires_at > connected_expires_at:
            # A reconnect must never extend an already-established session.
            session.expires_at = connected_expires_at
        self._transfer_policies[launch.launch_reference] = TransferPolicyResponse(
            file_upload_enabled=claim_response.file_upload_enabled,
            file_download_enabled=claim_response.file_download_enabled,
            file_transfer_label=claim_response.file_transfer_label,
            file_transfer_drive_name=claim_response.file_transfer_drive_name,
            file_transfer_drive_path=claim_response.file_transfer_drive_path,
            file_transfer_create_drive_path=claim_response.file_transfer_create_drive_path,
            file_transfer_kill_switch_enabled=claim_response.file_transfer_kill_switch_enabled,
        )
        claim = self.store.find_claim_by_id(claim_response.authorization_id)
        if claim is None:
            claim = ClaimRecord(
                authorization_id=claim_response.authorization_id,
                lease_id=launch.lease_id,
                launch_reference=launch.launch_reference,
                attempt_id=attempt_id,
                operation=operation.value,
                expires_at=_utc(claim_response.claim_expires_at),
            )
            self.store.create_claim(claim)
        raw_ticket = _opaque(self.settings, f"ticket:{claim_response.authorization_id}")
        ticket_digest = digest(raw_ticket)
        ticket_row = BrowserTicket(
            id=uuid4(),
            session_id=session.id,
            launch_reference=launch.launch_reference,
            ticket_digest=ticket_digest,
            attempt_id=attempt_id,
            operation=operation.value,
            expires_at=min(
                launch.expires_at,
                utcnow() + timedelta(seconds=self.settings.browser_ticket_ttl_seconds),
            ),
            authorization_id=claim.authorization_id,
            state=TicketState.PENDING,
        )
        try:
            self.store.create_session_and_ticket(session, ticket_row)
        except GatewayError:
            # Two initial redeems for the same attempt can both pass the
            # read-before-authorize check.  The losing request must recover the
            # winner's durable ticket instead of returning a spurious 409.
            recovered_ticket = self.store.find_ticket_by_attempt(attempt_id, operation.value)
            recovered_session = (
                self.store.get_session(recovered_ticket.session_id)
                if recovered_ticket is not None
                else None
            )
            if (
                recovered_ticket is None
                or recovered_session is None
                or recovered_ticket.launch_reference != launch.launch_reference
                or recovered_session.launch_reference != launch.launch_reference
                or recovered_session.lease_id != launch.lease_id
            ):
                raise
            return self._authorize_and_commit(
                launch=launch,
                attempt_id=attempt_id,
                operation=operation,
                session=recovered_session,
            )
        try:
            commit_response = self.control.commit(
                authorization_id=claim.authorization_id,
                lease_id=launch.lease_id,
                launch_reference=launch.launch_reference,
                browser_session_digest=session.session_digest,
            )
            _validate_commit_response(
                commit_response,
                authorization_id=claim.authorization_id,
                lease_id=launch.lease_id,
                launch=launch,
            )
            self.store.commit_claim(claim.authorization_id, session.session_digest)
        except Exception:
            # The control commit may have succeeded before the local database
            # write failed.  Keep the PENDING ticket/session and retry the same
            # attempt; the existing-ticket path will reconcile the claim and
            # move the ticket to READY without losing the committed digest.
            logger.error("Gateway local commit reconciliation pending")
            raise
        self._require_hospital_access(launch, ticket_row, session)
        if not self.store.set_ticket_ready(ticket_digest):
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        return BrowserRedirect(
            location="/v1/browser/handoff",
            ticket=raw_ticket,
            browser_session=_opaque(self.settings, f"session:{session.id}"),
            browser_cookie_max_age=_remaining_seconds(session.expires_at),
            ticket_cookie_max_age=_remaining_seconds(ticket_row.expires_at),
        )

    def redeem(
        self,
        *,
        launch_reference: str,
        attempt_id: UUID,
        origin: str | None,
    ) -> BrowserRedirect:
        self._check_browser_origin(origin)
        launch = self._launch_for_redeem(launch_reference)
        existing_ticket = self.store.find_ticket_by_attempt(
            attempt_id, Operation.INITIAL_REDEEM.value
        )
        if existing_ticket is not None:
            existing_session = self.store.get_session(existing_ticket.session_id)
            if (
                existing_session is None
                or existing_session.launch_reference != launch.launch_reference
                or existing_session.lease_id != launch.lease_id
                or not existing_session.active
            ):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            raw_session = _opaque(self.settings, f"session:{existing_session.id}")
            if digest(raw_session) != existing_session.session_digest:
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            result = self._authorize_and_commit(
                launch=launch,
                attempt_id=attempt_id,
                operation=Operation.INITIAL_REDEEM,
                session=existing_session,
            )
            return result
        claim_response = self.control.authorize(
            lease_id=launch.lease_id,
            launch_reference=launch.launch_reference,
            redeem_attempt_id=attempt_id,
            operation=Operation.INITIAL_REDEEM,
        )
        session_id = uuid4()
        raw_session = _opaque(self.settings, f"session:{session_id}")
        session = BrowserSession(
            id=session_id,
            lease_id=launch.lease_id,
            launch_reference=launch.launch_reference,
            session_digest=digest(raw_session),
            expires_at=launch.expires_at,
        )
        return self._authorize_and_commit(
            launch=launch,
            attempt_id=attempt_id,
            operation=Operation.INITIAL_REDEEM,
            session=session,
            authorization=claim_response,
        )

    def reconnect(
        self, *, browser_cookie: str | None, attempt_id: UUID, origin: str | None
    ) -> BrowserRedirect:
        self._check_browser_origin(origin)
        if not browser_cookie:
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        session = self.store.find_session_by_digest(digest(browser_cookie))
        if session is None or not session.active or session.expires_at <= utcnow():
            raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        launch = self._launch_for_redeem(session.launch_reference)
        existing_ticket = self.store.find_ticket_by_attempt(attempt_id, Operation.RECONNECT.value)
        if existing_ticket is not None:
            if (
                existing_ticket.session_id != session.id
                or existing_ticket.launch_reference != session.launch_reference
            ):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
            return self._authorize_and_commit(
                launch=launch,
                attempt_id=attempt_id,
                operation=Operation.RECONNECT,
                session=session,
            )
        result = self._authorize_and_commit(
            launch=launch, attempt_id=attempt_id, operation=Operation.RECONNECT, session=session
        )
        return BrowserRedirect(
            location=result.location,
            ticket=result.ticket,
            browser_session=browser_cookie,
            browser_cookie_max_age=result.browser_cookie_max_age,
            ticket_cookie_max_age=result.ticket_cookie_max_age,
        )

    def consume_ticket(self, *, raw_ticket: str, browser_cookie: str | None) -> str:
        ticket = self.store.find_ticket(digest(raw_ticket))
        if ticket is None:
            raise GatewayError(
                "GUACAMOLE_SESSION_CONFLICT",
                "Guacamole session conflicts",
                409,
                diagnostic_reason="TICKET_NOT_FOUND",
            )
        session = self.store.get_session(ticket.session_id)
        if (
            session is None
            or browser_cookie is None
            or digest(browser_cookie) != session.session_digest
        ):
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        if ticket.expires_at <= utcnow() or session.expires_at <= utcnow():
            raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        if self.settings.hospital_access_enforced:
            if not session.active:
                raise GatewayError("HOSPITAL_ACCESS_REVOKED", "Hospital access is unavailable", 409)
            launch = self._launch_for_redeem(ticket.launch_reference)
            self._require_hospital_access(launch, ticket, session)
        if ticket.state == TicketState.CONSUMED and ticket.handoff_location:
            return ticket.handoff_location
        if ticket.state != TicketState.READY:
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        ticket = self.store.claim_ticket_handoff(
            ticket.ticket_digest,
            now=utcnow(),
            lease_seconds=self.settings.handoff_claim_ttl_seconds,
        )
        if ticket is None:
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        try:
            launch = self._launch_for_redeem(ticket.launch_reference)
            if self.adapter is None:
                raise GuacamoleAdapterError("adapter_not_ready")
            handoff = self.adapter.handoff(
                HandoffRequest(
                    connection_id=launch.connection_id,
                    lease_id=launch.lease_id,
                    launch_reference=launch.launch_reference,
                    browser_session_id=session.id,
                    operation=ticket.operation,
                )
            )
        except GuacamoleAdapterError as exc:
            self.store.release_ticket_handoff(ticket.ticket_digest)
            raise GatewayError(
                "GUACAMOLE_UNAVAILABLE", "Guacamole gateway is unavailable", 503
            ) from exc
        except Exception as exc:
            self.store.release_ticket_handoff(ticket.ticket_digest)
            raise GatewayError(
                "GUACAMOLE_UNAVAILABLE", "Guacamole gateway is unavailable", 503
            ) from exc
        if handoff.location not in set(self.settings.handoff_allowed_paths):
            self.store.release_ticket_handoff(ticket.ticket_digest)
            raise GatewayError("GUACAMOLE_UNAVAILABLE", "Guacamole gateway is unavailable", 503)
        if not self.store.set_ticket_consumed(ticket.ticket_digest, handoff.location):
            latest = self.store.find_ticket(ticket.ticket_digest)
            if (
                latest is not None
                and latest.state == TicketState.CONSUMED
                and latest.handoff_location
            ):
                return latest.handoff_location
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        return handoff.location

    def _extension_context(
        self, *, raw_ticket: str, browser_session: str, allow_revoked_ticket: bool = False
    ) -> tuple[BrowserTicket, BrowserSession, LaunchRecord]:
        """Resolve an already-consumed browser ticket without exposing internals.

        The extension has both opaque browser bearers, but does not have a
        database connection or the control/event keys.  This helper is the
        single public-service seam used by redeem and lifecycle events.
        """

        ticket = self.store.find_ticket(digest(raw_ticket))
        if ticket is None:
            raise GatewayError(
                "GUACAMOLE_SESSION_CONFLICT",
                "Guacamole session conflicts",
                409,
                diagnostic_reason="TICKET_NOT_FOUND",
            )
        session = self.store.get_session(ticket.session_id)
        if (
            session is None
            or not browser_session
            or digest(browser_session) != session.session_digest
        ):
            raise GatewayError(
                "GUACAMOLE_SESSION_CONFLICT",
                "Guacamole session conflicts",
                409,
                diagnostic_reason="BROWSER_SESSION_MISMATCH",
            )
        if ticket.state != TicketState.CONSUMED and not (
            allow_revoked_ticket and ticket.state == TicketState.REVOKED
        ):
            raise GatewayError(
                "GUACAMOLE_SESSION_CONFLICT",
                "Guacamole session conflicts",
                409,
                diagnostic_reason="TICKET_NOT_CONSUMED",
            )
        if not ticket.handoff_location:
            raise GatewayError(
                "GUACAMOLE_SESSION_CONFLICT",
                "Guacamole session conflicts",
                409,
                diagnostic_reason="TICKET_HANDOFF_MISSING",
            )
        launch = self.store.get_launch(ticket.launch_reference)
        if launch is None:
            raise GatewayError(
                "GUACAMOLE_SESSION_CONFLICT",
                "Guacamole session conflicts",
                409,
                diagnostic_reason="LAUNCH_NOT_FOUND",
            )
        try:
            Operation(ticket.operation)
        except ValueError as exc:
            raise GatewayError(
                "GUACAMOLE_SESSION_CONFLICT",
                "Guacamole session conflicts",
                409,
                diagnostic_reason="OPERATION_INVALID",
            ) from exc
        # Keep the operation validation at the service seam.  The caller can
        # safely use the typed value without trusting database text.
        return ticket, session, launch

    def extension_redeem(
        self, *, raw_ticket: str, browser_session: str, catalog_digest: str
    ) -> ExtensionRedeem:
        """Return one controlled connection mapping to the Guacamole extension."""

        ticket, browser, launch = self._extension_context(
            raw_ticket=raw_ticket, browser_session=browser_session
        )
        if launch.state != LaunchState.ISSUED or launch.expires_at <= utcnow():
            raise GatewayError("GUACAMOLE_LAUNCH_EXPIRED", "Guacamole launch has expired", 409)
        if launch.catalog_digest is not None and launch.catalog_digest != catalog_digest:
            raise GatewayError(
                "GUACAMOLE_CATALOG_BINDING_MISMATCH", "Guacamole catalog binding failed", 409
            )
        self._require_hospital_access(launch, ticket, browser)
        policy = self._transfer_policies.get(launch.launch_reference)
        if policy is None:
            transfer_policy = getattr(self.control, "transfer_policy", None)
            if transfer_policy is None:
                raise GatewayError(
                    "CONTROL_API_VERSION_MISMATCH",
                    "Control API transfer policy is unavailable",
                    503,
                )
            policy = transfer_policy(
                lease_id=launch.lease_id,
                launch_reference=launch.launch_reference,
            )
            self._transfer_policies[launch.launch_reference] = policy
        if policy.file_transfer_drive_name != FILE_TRANSFER_DRIVE_NAME:
            raise GatewayError(
                "CONTROL_API_VERSION_MISMATCH",
                "Control API transfer policy is inconsistent",
                503,
            )
        return ExtensionRedeem(
            connection_id=launch.connection_id,
            lease_id=launch.lease_id,
            launch_reference=launch.launch_reference,
            operation=Operation(ticket.operation),
            expires_at=_utc(launch.expires_at),
            collaboration_tracking=launch.collaboration_tracking,
            file_upload_enabled=policy.file_upload_enabled,
            file_download_enabled=policy.file_download_enabled,
            file_transfer_label=policy.file_transfer_label,
            file_transfer_drive_name=policy.file_transfer_drive_name,
            file_transfer_drive_path=policy.file_transfer_drive_path,
            file_transfer_create_drive_path=policy.file_transfer_create_drive_path,
            file_transfer_kill_switch_enabled=policy.file_transfer_kill_switch_enabled,
        )

    def extension_guest_endpoint(self, payload: GuestEndpointRequest) -> GuestEndpointResponse:
        """Re-read both bearer and lease bindings around the uncached PVE decision."""
        def binding(*, check_access: bool = False) -> tuple[UUID, str, str, str]:
            ticket, browser, launch = self._extension_context(
                raw_ticket=payload.browser_ticket, browser_session=payload.browser_session
            )
            self._require_live_transfer_context(ticket=ticket, session=browser, launch=launch)
            now = utcnow()
            if (
                ticket.authorization_id is None
                or min(ticket.expires_at, browser.expires_at, launch.expires_at) <= now
                or browser.launch_reference != launch.launch_reference
                or launch.launch_reference != payload.launch_reference
                or browser.lease_id != launch.lease_id
                or launch.lease_id != payload.lease_id
                or launch.connection_id != payload.connection_id
                or (launch.catalog_digest is not None
                    and launch.catalog_digest != payload.catalog_digest)
            ):
                raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Invalid open scope", 409)
            if check_access:
                self._require_hospital_access(launch, ticket, browser)
            return (ticket.authorization_id, browser.session_digest,
                    launch.launch_reference, ticket.operation)

        scope = binding(check_access=True)
        response = self.control.guest_endpoint(
            request_id=payload.request_id, lease_id=payload.lease_id,
            connection_id=payload.connection_id, catalog_digest=payload.catalog_digest,
            authorization_id=scope[0], browser_session_digest=scope[1],
            launch_reference=scope[2], operation=scope[3],
        )
        if (
            not isinstance(response, GuestEndpointResponse)
            or response.request_id != payload.request_id
            or response.lease_id != payload.lease_id
            or response.connection_id != payload.connection_id
            or binding() != scope
            or response.expires_at <= utcnow()
        ):
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Invalid endpoint response", 409)
        return response

    def extension_event(
        self,
        *,
        raw_ticket: str,
        browser_session: str,
        event_type: str,
        guacamole_session_id: str,
        disconnect_reason: str | None = None,
    ) -> OutboxEvent:
        """Resolve an extension event and enqueue it durably after validation."""

        ticket, _session, launch = self._extension_context(
            raw_ticket=raw_ticket,
            browser_session=browser_session,
            allow_revoked_ticket=True,
        )
        if event_type not in {"connect", "disconnect"}:
            raise GatewayError("VALIDATION_ERROR", "Request validation failed", 422)
        if event_type == "connect":
            event = self._connect_event_row(
                ConnectEvent(
                    lease_id=launch.lease_id,
                    connection_id=launch.connection_id,
                    launch_reference=launch.launch_reference,
                    guacamole_session_id=guacamole_session_id,
                ),
                ticket_digest=ticket.ticket_digest,
                browser_session_digest=_session.session_digest,
            )
        else:
            event = self._disconnect_event_row(
                DisconnectEvent(
                    lease_id=launch.lease_id,
                    guacamole_session_id=guacamole_session_id,
                    disconnect_reason=disconnect_reason,
                ),
                launch_reference=launch.launch_reference,
                connection_id=launch.connection_id,
                ticket_digest=ticket.ticket_digest,
                browser_session_digest=_session.session_digest,
            )
        return self.store.enqueue_extension_event(event, ticket_digest=digest(raw_ticket))

    def extension_transfer_event(self, payload: ExtensionTransferEventRequest) -> OutboxEvent:
        """Persist an authenticated protocol transfer event for API delivery."""

        ticket, session, launch = self._extension_context(
            raw_ticket=payload.browser_ticket,
            browser_session=payload.browser_session,
            allow_revoked_ticket=True,
        )
        self._require_live_transfer_context(ticket=ticket, session=session, launch=launch)
        if launch.collaboration_tracking:
            raise GatewayError(
                "COLLABORATION_TRANSPORT_REQUIRED", "Collaboration transport is required", 409
            )
        # The extension has already reduced the display name to a stable
        # digest. Keep the raw filename outside Gateway and every retryable
        # outbox body.
        body = payload.model_dump(
            mode="json", exclude={"browser_ticket", "browser_session", "collaboration_runtime_id"}
        )
        body.update(
            {
                "lease_id": str(launch.lease_id),
                "launch_reference": launch.launch_reference,
            }
        )
        event = OutboxEvent(
            event_id=uuid4(),
            event_key=(f"transfer|{launch.lease_id}|{payload.transfer_id}|{payload.status}"),
            event_type="transfer",
            lease_id=launch.lease_id,
            launch_reference=launch.launch_reference,
            guacamole_session_id=payload.guacamole_session_id,
            body=body,
            body_sha256=_canonical_hash(body),
            ticket_digest=ticket.ticket_digest,
            browser_session_digest=session.session_digest,
        )
        return self.store.enqueue_extension_event(
            event, ticket_digest=digest(payload.browser_ticket)
        )

    @staticmethod
    def _connect_event_row(
        event: ConnectEvent,
        *,
        ticket_digest: str | None = None,
        browser_session_digest: str | None = None,
    ) -> OutboxEvent:
        if ticket_digest is not None and browser_session_digest is not None:
            event_id = uuid4()
            try:
                payload = canonical_event_body(
                    event_id=event_id,
                    event_type="CONNECT",
                    lease_id=event.lease_id,
                    connection_id=event.connection_id,
                    launch_reference=event.launch_reference,
                    guacamole_session_id=event.guacamole_session_id,
                    ticket_digest=ticket_digest,
                    browser_session_digest=browser_session_digest,
                )
            except ValueError as exc:
                raise GatewayError("VALIDATION_ERROR", "Request validation failed", 422) from exc
            return OutboxEvent(
                event_id=event_id,
                event_key=f"connect|{event.lease_id}|{event.launch_reference}|{event.guacamole_session_id}",
                event_type="connect",
                lease_id=event.lease_id,
                launch_reference=event.launch_reference,
                guacamole_session_id=event.guacamole_session_id,
                body=payload,
                body_sha256=canonical_event_hash(payload),
                ticket_digest=ticket_digest,
                browser_session_digest=browser_session_digest,
            )
        payload = event.model_dump(mode="json")
        return OutboxEvent(
            event_id=uuid4(),
            event_key=f"connect|{event.lease_id}|{event.launch_reference}|{event.guacamole_session_id}",
            event_type="connect",
            lease_id=event.lease_id,
            launch_reference=event.launch_reference,
            guacamole_session_id=event.guacamole_session_id,
            body=payload,
            body_sha256=_canonical_hash(payload),
        )

    def _disconnect_event_row(
        self,
        event: DisconnectEvent,
        *,
        launch_reference: str = "",
        connection_id: str | None = None,
        ticket_digest: str | None = None,
        browser_session_digest: str | None = None,
    ) -> OutboxEvent:
        if (
            launch_reference
            and connection_id is not None
            and ticket_digest is not None
            and browser_session_digest is not None
        ):
            event_id = uuid4()
            try:
                payload = canonical_event_body(
                    event_id=event_id,
                    event_type="DISCONNECT",
                    lease_id=event.lease_id,
                    connection_id=connection_id,
                    launch_reference=launch_reference,
                    guacamole_session_id=event.guacamole_session_id,
                    ticket_digest=ticket_digest,
                    browser_session_digest=browser_session_digest,
                    disconnect_reason=event.disconnect_reason,
                )
            except ValueError as exc:
                raise GatewayError("VALIDATION_ERROR", "Request validation failed", 422) from exc
            predecessor: str | None = self.store.find_connect_event_key(
                lease_id=event.lease_id,
                guacamole_session_id=event.guacamole_session_id,
                launch_reference=launch_reference,
            ) or pending_connect_key(
                event.lease_id,
                event.guacamole_session_id,
                ticket_digest=ticket_digest,
            )
            return OutboxEvent(
                event_id=event_id,
                event_key=f"disconnect|{event.lease_id}|{launch_reference}|{event.guacamole_session_id}",
                event_type="disconnect",
                lease_id=event.lease_id,
                launch_reference=launch_reference,
                guacamole_session_id=event.guacamole_session_id,
                body=payload,
                body_sha256=canonical_event_hash(payload),
                predecessor_key=predecessor,
                ticket_digest=ticket_digest,
                browser_session_digest=browser_session_digest,
            )
        reason = (event.disconnect_reason or "unknown").strip().lower()
        if reason not in {"client", "server", "timeout", "network", "unknown"}:
            reason = "unknown"
        payload = {**event.model_dump(mode="json"), "disconnect_reason": reason}
        key = (
            f"disconnect|{event.lease_id}|{launch_reference}|{event.guacamole_session_id}"
            if launch_reference
            else f"disconnect|{event.lease_id}|{event.guacamole_session_id}"
        )
        predecessor = self.store.find_connect_event_key(
            lease_id=event.lease_id,
            guacamole_session_id=event.guacamole_session_id,
            launch_reference=launch_reference or None,
        )
        if predecessor is None:
            predecessor = pending_connect_key(
                event.lease_id,
                event.guacamole_session_id,
                ticket_digest=ticket_digest,
            )
        return OutboxEvent(
            event_id=uuid4(),
            event_key=key,
            event_type="disconnect",
            lease_id=event.lease_id,
            launch_reference=launch_reference,
            guacamole_session_id=event.guacamole_session_id,
            body=payload,
            body_sha256=_canonical_hash(payload),
            predecessor_key=predecessor,
        )

    def receive_connect(self, event: ConnectEvent) -> OutboxEvent:
        return self.store.enqueue_event(self._connect_event_row(event))

    def receive_disconnect(self, event: DisconnectEvent) -> OutboxEvent:
        return self.store.enqueue_event(self._disconnect_event_row(event))


class EventWorker:
    def __init__(self, settings: Settings, store: GatewayStore, control: ControlPort) -> None:
        self.settings = settings
        self.store = store
        self.control = control
        self.owner = str(uuid4())

    def _retry_or_hold_reviewable_event(
        self, event: OutboxEvent, *, error_code: str, status_code: int, now: datetime
    ) -> None:
        try:
            if _event_retry_budget_exhausted(
                created_at=event.created_at,
                attempts=event.attempts,
                now=now,
                deadline_seconds=self.settings.event_retry_deadline_seconds,
                max_attempts=self.settings.max_event_attempts,
            ):
                self.store.mark_manual_hold(
                    event.event_id, error_code=error_code, error_http_status=status_code,
                    owner=self.owner, now=now,
                )
                return
            index = min(event.attempts - 1, len(self.settings.backoff_seconds) - 1)
            self.store.mark_retryable(
                event.event_id,
                now=now,
                next_attempt=now + timedelta(seconds=self.settings.backoff_seconds[index]),
                error_class=error_code,
                owner=self.owner,
                error_http_status=409 if error_code == DISCONNECT_REVOKE_PENDING else None,
            )
        except Exception:
            logger.error("gateway event reviewable failure state update failed")

    def run_once(self, *, now: datetime | None = None) -> OutboxEvent | None:
        current = now if now is not None else utcnow()
        try:
            event = self.store.claim_event(
                owner=self.owner,
                now=current,
                lease_seconds=self.settings.event_worker_lease_seconds,
                deadline_seconds=self.settings.event_retry_deadline_seconds,
                max_attempts=self.settings.max_event_attempts,
            )
        except Exception:
            # A transient database failure must not terminate the long-running
            # worker.  The next iteration will retry after the supervisor's
            # delay, while the lease on any prior row eventually expires.
            logger.error("gateway event claim failed")
            return None
        if event is None:
            return None
        review_code = _event_retry_review_code(
            event.event_type, event.last_error_class, event.last_error_code,
            event.last_error_http_status,
        )
        if review_code is not None:
            send_time = current if now is not None else utcnow()
            if (
                send_time - event.created_at
                >= timedelta(seconds=self.settings.event_retry_deadline_seconds)
                or event.attempts > self.settings.max_event_attempts
            ):
                try:
                    self.store.mark_manual_hold(
                        event.event_id,
                        error_code=review_code,
                        error_http_status=event.last_error_http_status,
                        owner=self.owner,
                        now=send_time,
                    )
                except Exception:
                    logger.error("gateway event pre-send hold failed")
                return event
        scoped_start = (
            event.event_key.startswith(TRANSFER_EVENT_PREFIX)
            and event.body.get("status") == "STARTED"
        )
        try:
            transport_payload = dict(event.body)
            if event.body.get("canonicalization_version") == "v1":
                transport_payload["payload_sha256"] = event.body_sha256
            self.control.send_event(event_type=event.event_type, payload=transport_payload)
        except GatewayError as exc:
            if scoped_start and exc.code == START_PRESENT and exc.status_code == 409:
                try:
                    self.store.mark_delivered(
                        event.event_id,
                        now=current,
                        owner=self.owner,
                        audit_only_reason=START_PRESENT,
                    )
                except Exception:
                    logger.error("gateway transfer audit presence update failed")
                return event
            retryable = exc.status_code in {408, 429} or exc.status_code >= 500
            deferred_disconnect = (
                event.event_type == "disconnect"
                and event.body.get("canonicalization_version") == "v1"
                and (
                    (exc.code == DISCONNECT_REVOKE_PENDING and exc.status_code == 409)
                    or (review_code == DISCONNECT_REVOKE_PENDING and retryable)
                )
            )
            if deferred_disconnect or exc.code in {
                "EVENT_STATE_UNKNOWN",
                "COMMIT_RESULT_UNKNOWN",
                "HOSPITAL_ACCESS_RELEASE_PENDING",
            }:
                self._retry_or_hold_reviewable_event(
                    event,
                    error_code=DISCONNECT_REVOKE_PENDING if deferred_disconnect else exc.code,
                    status_code=409 if deferred_disconnect else exc.status_code,
                    now=current if now is not None else utcnow(),
                )
                return event
            if (
                retryable
                and current - event.created_at
                < timedelta(seconds=self.settings.event_retry_deadline_seconds)
                and event.attempts < self.settings.max_event_attempts
            ):
                index = min(event.attempts - 1, len(self.settings.backoff_seconds) - 1)
                try:
                    self.store.mark_retryable(
                        event.event_id,
                        now=current,
                        next_attempt=current
                        + timedelta(seconds=self.settings.backoff_seconds[index]),
                        error_class=exc.code,
                        owner=self.owner,
                    )
                except Exception:
                    logger.error("gateway event retry state update failed")
            else:
                try:
                    error_class = exc.code
                    if scoped_start:
                        if 400 <= exc.status_code < 500 and not retryable and event.attempts == 1:
                            # A first-request rejection confirms that no app
                            # START was accepted. Earlier timeouts or a lost
                            # response cannot be inferred from a later 4xx.
                            error_class = START_REJECTED
                        else:
                            self.store.mark_manual_hold(
                                event.event_id,
                                error_code=exc.code,
                                error_http_status=exc.status_code,
                                owner=self.owner,
                                now=current,
                            )
                            return event
                    marked = self.store.mark_dead_letter(
                        event.event_id, error_class=error_class, owner=self.owner
                    )
                    if marked and event.event_type == "connect":
                        self.store.invalidate_connect_context(event)
                except Exception:
                    logger.error("gateway event dead-letter state update failed")
        except Exception:
            # Treat an unexpected transport/provider exception like a transient
            # 503.  This keeps the worker alive and preserves retry semantics.
            if review_code == DISCONNECT_REVOKE_PENDING:
                self._retry_or_hold_reviewable_event(
                    event, error_code=review_code, status_code=409,
                    now=current if now is not None else utcnow(),
                )
                return event
            try:
                if (
                    current - event.created_at
                    < timedelta(seconds=self.settings.event_retry_deadline_seconds)
                    and event.attempts < self.settings.max_event_attempts
                ):
                    index = min(event.attempts - 1, len(self.settings.backoff_seconds) - 1)
                    self.store.mark_retryable(
                        event.event_id,
                        now=current,
                        next_attempt=current
                        + timedelta(seconds=self.settings.backoff_seconds[index]),
                        error_class="CONTROL_API_UNAVAILABLE",
                        owner=self.owner,
                    )
                else:
                    marked = self.store.mark_dead_letter(
                        event.event_id,
                        error_class="CONTROL_API_UNAVAILABLE",
                        owner=self.owner,
                    )
                    if marked and event.event_type == "connect":
                        self.store.invalidate_connect_context(event)
            except Exception:
                logger.error("gateway event unexpected failure state update failed")
        else:
            try:
                self.store.mark_delivered(event.event_id, now=current, owner=self.owner)
            except Exception:
                # Leave the row leased; expiry recovery makes it retryable.
                logger.error("gateway event delivered state update failed")
        return event
