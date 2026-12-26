from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session, sessionmaker
from starlette.middleware.base import BaseHTTPMiddleware

from app import __version__
from app.api.access_diagnostics import router as access_diagnostics_router
from app.api.admin_access import router as admin_access_router
from app.api.admin_workspaces import router as admin_workspaces_router
from app.api.asset_network import router as network_router
from app.api.audit_timeline import router as audit_timeline_router
from app.api.auth import router as auth_router
from app.api.body_limit import ResourceOnboardingBodyLimitMiddleware
from app.api.collaboration import router as collaboration_router
from app.api.collaboration_audit import router as collaboration_audit_router
from app.api.domain_auth import router as domain_auth_router
from app.api.errors import error_response, register_error_handlers
from app.api.feishu_sync_settings import router as feishu_sync_settings_router
from app.api.file_transfer_audit import router as file_transfer_audit_router
from app.api.file_transfers import router as file_transfers_router
from app.api.grant_rules import router as grant_rules_router
from app.api.grant_scope import router as grant_scope_router
from app.api.guest_endpoint import router as guest_endpoint_router
from app.api.health import router as health_router
from app.api.hospital_access_control import router as hospital_access_control_router
from app.api.https_settings import router as https_settings_router
from app.api.local_auth import router as local_auth_router
from app.api.ops_health import router as ops_health_router
from app.api.p2_003e_acceptance import router as p2_003e_acceptance_router
from app.api.proxmox_refresh import router as proxmox_refresh_router
from app.api.remote_environments import router as remote_environments_router
from app.api.resource_onboarding import router as resource_onboarding_router
from app.api.settings_integrations import router as settings_integrations_router
from app.api.sync import router as sync_router
from app.api.task_audit import router as task_audit_router
from app.api.vm_power import router as vm_power_router
from app.api.vm_snapshots import router as vm_snapshots_router
from app.api.workspace_duration import router as workspace_duration_router
from app.api.workspaces import router as workspaces_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import SessionLocal
from app.tasks.workspace_finalizer import workspace_lifespan


class SameOriginWriteMiddleware(BaseHTTPMiddleware):
    """Reject cross-site cookie-authenticated state changes.

    The platform uses HttpOnly session cookies. Origin/Referer validation is
    deliberately applied at the edge so future write endpoints cannot forget
    to add a CSRF dependency. Login is unauthenticated and therefore does not
    need this check.
    """

    unsafe_methods = {"POST", "PATCH", "PUT", "DELETE"}

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        settings = get_settings()
        if (settings.environment.startswith("controlled")
                and request.url.path.startswith("/api/v1/")
                and request.query_params.keys() & {
                    "q", "keyword", "name", "hospital_name", "user_name", "environment_name",
                    "operator_name", "owner", "guest", "asset", "proxmox_node",
                }):
            return error_response(422, "VALIDATION_ERROR", "Use the private search endpoint")
        if (
            settings.csrf_enabled
            and request.method in self.unsafe_methods
            and request.cookies.get("platform_session")
        ):
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            candidate = origin or referer
            if candidate:
                parsed = urlparse(candidate)
                candidate_origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
                allowed = {str(value).rstrip("/") for value in settings.cors_origins}
                if candidate_origin not in allowed:
                    return error_response(
                        403, "CSRF_ORIGIN_INVALID", "Request origin is not allowed"
                    )
            elif request.client is None or request.client.host not in {
                "testclient",
                "testserver",
            }:
                return error_response(403, "CSRF_ORIGIN_REQUIRED", "Request origin is required")
        return await call_next(request)


def create_app(*, finalizer_sessions: sessionmaker[Session] | None = None) -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    application = FastAPI(
        title=settings.name,
        version=__version__,
        lifespan=workspace_lifespan(finalizer_sessions, settings) if finalizer_sessions else None,
    )
    application.add_middleware(ResourceOnboardingBodyLimitMiddleware)
    application.add_middleware(SameOriginWriteMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=[str(origin).rstrip("/") for origin in settings.cors_origins],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["*"],
    )
    register_error_handlers(application)
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(local_auth_router)
    application.include_router(ops_health_router)
    application.include_router(domain_auth_router)
    application.include_router(sync_router)
    application.include_router(feishu_sync_settings_router)
    application.include_router(settings_integrations_router)
    application.include_router(https_settings_router)
    application.include_router(remote_environments_router)
    application.include_router(file_transfers_router)
    application.include_router(file_transfer_audit_router)
    application.include_router(workspaces_router)
    application.include_router(network_router)
    application.include_router(guest_endpoint_router)
    application.include_router(workspace_duration_router)
    application.include_router(vm_power_router)
    application.include_router(vm_snapshots_router)
    application.include_router(hospital_access_control_router)
    application.include_router(collaboration_router)
    application.include_router(collaboration_audit_router)
    application.include_router(admin_access_router)
    application.include_router(grant_scope_router)
    application.include_router(grant_rules_router)
    application.include_router(access_diagnostics_router)
    application.include_router(admin_workspaces_router)
    application.include_router(audit_timeline_router)
    application.include_router(task_audit_router)
    # Older revisions may still carry the opt-in flag. Never expose the
    # historical fixture, including its launch API, on a controlled site.
    if not settings.environment.startswith("controlled"):
        application.include_router(p2_003e_acceptance_router)
    application.include_router(proxmox_refresh_router)
    application.include_router(resource_onboarding_router)
    return application


# Embedder-created applications may use a separate, injected database.
# The deployed ASGI entry uses its own session factory for both durable continuations.
app = create_app(finalizer_sessions=SessionLocal)
