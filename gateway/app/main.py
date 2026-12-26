from __future__ import annotations

from typing import cast

from fastapi import FastAPI, Header, Request, Response
from fastapi.responses import RedirectResponse

from app.adapters import DeferredGuacamoleAdapter, FixedPathGuacamoleAdapter, GuacamoleAdapter
from app.collaboration import CollaborationControl, CollaborationCoordinator
from app.collaboration_schemas import (
    CollaborationAdmission,
    CollaborationCommand,
    CollaborationCookies,
    CollaborationHandoff,
    CollaborationOperation,
    CollaborationPoll,
    CollaborationReceipt,
    CollaborationRedeem,
    CollaborationReserve,
    CollaborationReserved,
    CollaborationSnapshot,
    OrdinaryEnd,
    OrdinaryOpen,
)
from app.config import Settings, get_settings
from app.errors import GatewayError, register_error_handlers
from app.schemas import (
    ConnectEvent,
    DisconnectEvent,
    ExtensionEventRequest,
    ExtensionEventResponse,
    ExtensionRedeemRequest,
    ExtensionRedeemResponse,
    ExtensionSessionStatusRequest,
    ExtensionSessionStatusResponse,
    ExtensionTransferEventRequest,
    ExtensionTransferStatusRequest,
    ExtensionTransferStatusResponse,
    GuestEndpointRequest,
    GuestEndpointResponse,
    LaunchRequest,
    LaunchResponse,
    ReconnectRequest,
    RedeemRequest,
    RevokeRequest,
    RevokeResponse,
    TransferStatusResponse,
)
from app.security import constant_time_equals
from app.service import GatewayService
from app.sql_store import SqlAlchemyStore


def create_app(
    configured_settings: Settings | None = None,
    *,
    configured_service: GatewayService | None = None,
) -> FastAPI:
    runtime_settings = configured_settings or get_settings()
    runtime_service = configured_service or GatewayService(
        runtime_settings,
        store=SqlAlchemyStore(runtime_settings.database_url.get_secret_value()),
        adapter=_default_adapter(runtime_settings),
    )
    application = FastAPI(title=runtime_settings.name, version="0.1.0")
    register_error_handlers(application)

    _register_routes(application, runtime_settings, runtime_service)
    return application


def require_key(supplied: str | None, expected: str | None, code: str) -> None:
    if expected is None or not constant_time_equals(supplied, expected):
        raise GatewayError(code, "Gateway authentication failed", 401)


def _default_adapter(settings: Settings) -> GuacamoleAdapter:
    if len(settings.handoff_allowed_paths) == 1:
        return FixedPathGuacamoleAdapter(settings.handoff_allowed_paths[0])
    return DeferredGuacamoleAdapter()


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"


def _extension_transfer_status(status: TransferStatusResponse) -> ExtensionTransferStatusResponse:
    """Adapt the service contract to the extension response contract once."""

    if not isinstance(status, TransferStatusResponse):
        raise GatewayError(
            "CONTROL_API_VERSION_MISMATCH",
            "Control API transfer status is invalid",
            503,
        )
    return ExtensionTransferStatusResponse(
        contract_version=status.contract_version,
        scope=status.scope,
        kill_switch_enabled=status.kill_switch_enabled,
        state_version=status.state_version,
        lease_transfer_allowed=status.lease_transfer_allowed,
        lease_status=status.lease_status,
        reason_code=status.reason_code,
        observed_at=status.observed_at,
    )


def rotate_browser_cookie(
    response: Response,
    name: str,
    value: str,
    *,
    secure: bool,
    max_age: int,
) -> None:
    """Replace a browser bearer and retire paths emitted by older packages.

    The ticket/session values are HttpOnly and must never be read or cleared by
    frontend JavaScript.  Some previous delivery packages emitted the ticket
    on the Guacamole sub-path; deleting both fixed paths prevents browsers from
    sending two same-name cookies where the legacy value wins parsing.
    """

    for path in ("/", "/guacamole"):
        response.delete_cookie(
            name,
            path=path,
            secure=secure,
            httponly=True,
            samesite="strict",
        )
    response.set_cookie(
        name,
        value,
        secure=secure,
        httponly=True,
        samesite="strict",
        max_age=max_age,
        path="/",
    )


def _register_routes(application: FastAPI, settings: Settings, service: GatewayService) -> None:
    collaboration = None
    if isinstance(service.store, SqlAlchemyStore):
        collaboration = CollaborationCoordinator(
            settings, service.store, cast(CollaborationControl, service.control)
        )
        _register_collaboration_routes(application, settings, collaboration)

    @application.get("/health")
    def health(response: Response) -> dict[str, str]:
        no_store(response)
        return {"status": "ok"}

    @application.post("/v1/launches", response_model=LaunchResponse)
    def launch(
        payload: LaunchRequest,
        response: Response,
        x_remote_ops_gateway_key: str | None = Header(default=None),
    ) -> LaunchResponse:
        require_key(
            x_remote_ops_gateway_key,
            settings.gateway_key.get_secret_value(),
            "GATEWAY_UNAUTHORIZED",
        )
        row = service.issue_launch(**payload.model_dump())
        no_store(response)
        return LaunchResponse(launch_reference=row.launch_reference)

    @application.post("/v1/launches/revoke", response_model=RevokeResponse)
    def revoke(
        payload: RevokeRequest,
        response: Response,
        x_remote_ops_gateway_key: str | None = Header(default=None),
    ) -> RevokeResponse:
        require_key(
            x_remote_ops_gateway_key,
            settings.gateway_key.get_secret_value(),
            "GATEWAY_UNAUTHORIZED",
        )
        service.revoke_launch(**payload.model_dump())
        no_store(response)
        return RevokeResponse(launch_reference=payload.launch_reference, status="REVOKED")

    @application.post("/v1/browser/redeem")
    def redeem(
        payload: RedeemRequest,
        request: Request,
    ) -> RedirectResponse:
        if collaboration is not None:
            collaboration.guard_legacy_browser(request.cookies.get(settings.browser_cookie_name))
            collaboration.guard_legacy_launch(payload.launch_reference)
        result = service.redeem(
            launch_reference=payload.launch_reference,
            attempt_id=payload.redeem_attempt_id,
            origin=request.headers.get("origin"),
        )
        redirect = RedirectResponse(result.location, status_code=303)
        rotate_browser_cookie(
            redirect,
            settings.browser_cookie_name,
            result.browser_session,
            secure=settings.browser_cookie_secure,
            max_age=result.browser_cookie_max_age,
        )
        # The opaque ticket must never be placed in a redirect URL.  The
        # production Guacamole extension reads it only from this HttpOnly,
        # same-site cookie after the fixed handoff route redirects to
        # /guacamole/.  This also prevents leakage through history, Referer,
        # proxy logs, and bookmarks.
        rotate_browser_cookie(
            redirect,
            settings.guacamole_ticket_cookie_name,
            result.ticket,
            secure=settings.browser_cookie_secure,
            max_age=result.ticket_cookie_max_age,
        )
        no_store(redirect)
        return redirect

    @application.get("/v1/browser/handoff")
    def browser_handoff(request: Request) -> RedirectResponse:
        browser_ticket = request.cookies.get(settings.guacamole_ticket_cookie_name)
        if not browser_ticket:
            raise GatewayError("GUACAMOLE_SESSION_CONFLICT", "Guacamole session conflicts", 409)
        location = service.consume_ticket(
            raw_ticket=browser_ticket,
            browser_cookie=request.cookies.get(settings.browser_cookie_name),
        )
        redirect = RedirectResponse(location, status_code=303)
        no_store(redirect)
        return redirect

    @application.post("/v1/browser/sessions/reconnect")
    def reconnect(payload: ReconnectRequest, request: Request) -> RedirectResponse:
        if collaboration is not None:
            collaboration.guard_legacy_browser(
                request.cookies.get(settings.browser_cookie_name), reconnect=True
            )
        result = service.reconnect(
            browser_cookie=request.cookies.get(settings.browser_cookie_name),
            attempt_id=payload.reconnect_attempt_id,
            origin=request.headers.get("origin"),
        )
        redirect = RedirectResponse(result.location, status_code=303)
        rotate_browser_cookie(
            redirect,
            settings.guacamole_ticket_cookie_name,
            result.ticket,
            secure=settings.browser_cookie_secure,
            max_age=result.ticket_cookie_max_age,
        )
        no_store(redirect)
        return redirect

    @application.post("/v1/events/connect")
    def receive_connect(
        payload: ConnectEvent,
        response: Response,
        x_guacamole_event_key: str | None = Header(default=None),
    ) -> dict[str, str]:
        require_key(
            x_guacamole_event_key,
            settings.event_key.get_secret_value(),
            "REMOTE_EVENT_UNAUTHORIZED",
        )
        event = service.receive_connect(payload)
        no_store(response)
        return {"event_id": str(event.event_id), "status": event.status.value}

    @application.post("/v1/events/disconnect")
    def receive_disconnect(
        payload: DisconnectEvent,
        response: Response,
        x_guacamole_event_key: str | None = Header(default=None),
    ) -> dict[str, str]:
        require_key(
            x_guacamole_event_key,
            settings.event_key.get_secret_value(),
            "REMOTE_EVENT_UNAUTHORIZED",
        )
        event = service.receive_disconnect(payload)
        no_store(response)
        return {"event_id": str(event.event_id), "status": event.status.value}

    @application.post(
        "/v1/extension/redeem",
        response_model=ExtensionRedeemResponse,
        response_model_exclude_unset=True,
    )
    def extension_redeem(
        payload: ExtensionRedeemRequest,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> ExtensionRedeemResponse:
        expected = (
            settings.extension_key.get_secret_value()
            if settings.extension_key is not None
            else None
        )
        require_key(
            x_guacamole_extension_key,
            expected,
            "GUACAMOLE_EXTENSION_UNAUTHORIZED",
        )
        result = service.extension_redeem(
            raw_ticket=payload.browser_ticket,
            browser_session=payload.browser_session,
            catalog_digest=payload.catalog_digest,
        )
        no_store(response)
        redemption = ExtensionRedeemResponse(
            endpoint_contract="live-v1",
            connection_id=result.connection_id,
            lease_id=result.lease_id,
            launch_reference=result.launch_reference,
            operation=result.operation,
            expires_at=result.expires_at,
            file_upload_enabled=result.file_upload_enabled,
            file_download_enabled=result.file_download_enabled,
            file_transfer_label=result.file_transfer_label,
            file_transfer_drive_name=result.file_transfer_drive_name,
            file_transfer_drive_path=result.file_transfer_drive_path,
            file_transfer_create_drive_path=result.file_transfer_create_drive_path,
            file_transfer_kill_switch_enabled=result.file_transfer_kill_switch_enabled,
        )
        if result.collaboration_tracking:
            redemption.collaboration_tracking = True
        return redemption

    @application.post("/v1/extension/guest-endpoint", response_model=GuestEndpointResponse)
    def extension_guest_endpoint(
        payload: GuestEndpointRequest,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> GuestEndpointResponse:
        require_key(
            x_guacamole_extension_key,
            settings.extension_key.get_secret_value() if settings.extension_key else None,
            "GUACAMOLE_EXTENSION_UNAUTHORIZED",
        )
        no_store(response)
        return service.extension_guest_endpoint(payload)

    @application.post("/v1/extension/events", response_model=ExtensionEventResponse)
    def extension_event(
        payload: ExtensionEventRequest,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> ExtensionEventResponse:
        expected = (
            settings.extension_key.get_secret_value()
            if settings.extension_key is not None
            else None
        )
        require_key(
            x_guacamole_extension_key,
            expected,
            "GUACAMOLE_EXTENSION_UNAUTHORIZED",
        )
        event = service.extension_event(
            raw_ticket=payload.browser_ticket,
            browser_session=payload.browser_session,
            event_type=payload.event_type,
            guacamole_session_id=payload.guacamole_session_id,
            disconnect_reason=payload.disconnect_reason,
        )
        no_store(response)
        return ExtensionEventResponse(event_id=event.event_id, status=event.status)

    @application.post("/v1/extension/transfer-events", response_model=ExtensionEventResponse)
    def extension_transfer_event(
        payload: ExtensionTransferEventRequest,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> ExtensionEventResponse:
        expected = (
            settings.extension_key.get_secret_value()
            if settings.extension_key is not None
            else None
        )
        require_key(
            x_guacamole_extension_key,
            expected,
            "GUACAMOLE_EXTENSION_UNAUTHORIZED",
        )
        if payload.collaboration_runtime_id is None:
            event = service.extension_transfer_event(payload)
        elif collaboration is not None:
            event = collaboration.transfer_event(payload)
        else:
            raise GatewayError("COLLABORATION_UNAVAILABLE", "Collaboration is unavailable", 503)
        no_store(response)
        return ExtensionEventResponse(event_id=event.event_id, status=event.status)

    @application.post(
        "/v1/extension/transfer-status",
        response_model=ExtensionTransferStatusResponse,
    )
    def extension_transfer_status(
        payload: ExtensionTransferStatusRequest,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> ExtensionTransferStatusResponse:
        expected = (
            settings.extension_key.get_secret_value()
            if settings.extension_key is not None
            else None
        )
        require_key(
            x_guacamole_extension_key,
            expected,
            "GUACAMOLE_EXTENSION_UNAUTHORIZED",
        )
        if payload.collaboration_runtime_id is None:
            status = service.extension_transfer_status(
                raw_ticket=payload.browser_ticket,
                browser_session=payload.browser_session,
            )
        elif collaboration is not None:
            try:
                lease_id, reference = collaboration.transfer_status_scope(payload)
            except GatewayError as error:
                status = service.lease_unsafe_transfer_status(error.code)
            else:
                status = service.transfer_status_for_launch(lease_id, reference)
        else:
            raise GatewayError("COLLABORATION_UNAVAILABLE", "Collaboration is unavailable", 503)
        no_store(response)
        return _extension_transfer_status(status)

    @application.post("/v1/extension/session-status", response_model=ExtensionSessionStatusResponse)
    def extension_session_status(
        payload: ExtensionSessionStatusRequest,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> ExtensionSessionStatusResponse:
        expected = (
            settings.extension_key.get_secret_value()
            if settings.extension_key is not None
            else None
        )
        require_key(
            x_guacamole_extension_key,
            expected,
            "GUACAMOLE_EXTENSION_UNAUTHORIZED",
        )
        status = service.extension_session_status(
            raw_ticket=payload.browser_ticket,
            browser_session=payload.browser_session,
        )
        no_store(response)
        return ExtensionSessionStatusResponse(status=status)


def _register_collaboration_routes(
    application: FastAPI,
    settings: Settings,
    coordinator: CollaborationCoordinator,
) -> None:
    def require_launch_key(key: str | None) -> None:
        require_key(key, settings.gateway_key.get_secret_value(), "GATEWAY_UNAUTHORIZED")

    def require_extension_key(key: str | None) -> None:
        expected = settings.extension_key.get_secret_value() if settings.extension_key else None
        require_key(key, expected, "GUACAMOLE_EXTENSION_UNAUTHORIZED")

    @application.post("/v1/collaboration/operations")
    def operation(
        request: CollaborationOperation,
        response: Response,
        x_remote_ops_gateway_key: str | None = Header(default=None),
    ) -> CollaborationSnapshot:
        require_launch_key(x_remote_ops_gateway_key)
        no_store(response)
        return coordinator.operation(request)

    @application.post("/v1/collaboration/browser-handoff")
    def handoff(
        request: CollaborationHandoff,
        response: Response,
        x_remote_ops_gateway_key: str | None = Header(default=None),
    ) -> CollaborationCookies:
        require_launch_key(x_remote_ops_gateway_key)
        no_store(response)
        return coordinator.browser_handoff(request)

    @application.post("/v1/extension/collaboration/poll")
    def poll(
        request: CollaborationPoll,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> CollaborationCommand:
        require_extension_key(x_guacamole_extension_key)
        no_store(response)
        return coordinator.poll(request)

    @application.post("/v1/extension/collaboration/receipt")
    def receipt(
        request: CollaborationReceipt,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> dict[str, bool]:
        require_extension_key(x_guacamole_extension_key)
        no_store(response)
        coordinator.receipt(request)
        return {"acknowledged": True}

    @application.post("/v1/extension/collaboration/redeem")
    def redeem(
        request: CollaborationRedeem,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> CollaborationAdmission:
        require_extension_key(x_guacamole_extension_key)
        no_store(response)
        return coordinator.redeem(request)

    @application.post("/v1/extension/collaboration/reserve")
    def reserve(
        request: CollaborationReserve,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> CollaborationReserved:
        require_extension_key(x_guacamole_extension_key)
        no_store(response)
        return coordinator.reserve(request)

    @application.post("/v1/extension/collaboration/ordinary-open")
    def ordinary_open(
        request: OrdinaryOpen,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> dict[str, bool]:
        require_extension_key(x_guacamole_extension_key)
        no_store(response)
        coordinator.ordinary_open(request)
        return {"reserved": True}

    @application.post("/v1/extension/collaboration/ordinary-end")
    def ordinary_end(
        request: OrdinaryEnd,
        response: Response,
        x_guacamole_extension_key: str | None = Header(default=None),
    ) -> dict[str, bool]:
        require_extension_key(x_guacamole_extension_key)
        no_store(response)
        coordinator.ordinary_end(request)
        return {"acknowledged": True}


settings = get_settings()
service = GatewayService(
    settings,
    store=SqlAlchemyStore(settings.database_url.get_secret_value()),
    adapter=_default_adapter(settings),
)
app = create_app(settings, configured_service=service)


def _legacy_health(response: Response) -> dict[str, str]:
    """Kept below app construction only to make the route factory easy to scan."""
    no_store(response)
    return {"status": "ok"}
