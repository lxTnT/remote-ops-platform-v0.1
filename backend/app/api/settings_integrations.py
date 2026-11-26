"""Read-only integration summary. No addresses, credentials or connection strings."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.proxmox_refresh import RuntimeStatusResponse
from app.api.schema import ApiModel
from app.auth.directory import configuration
from app.core.config import Settings, get_settings
from app.db.models import AuthSession, SyncRun, SyncRunStatus, User, UserIdentityProvider
from app.integration_observation import BrowserCertificateObservation
from app.proxmox.runtime_status import read_status
from app.sync.service import FeishuHospitalSyncService

router = APIRouter(prefix="/api/v1/admin/settings", tags=["settings"])


class LdapSummary(ApiModel):
    enabled: bool
    configured: bool
    transport: Literal["plain", "starttls"] | None
    self_service_enabled: bool
    last_verified_at: datetime | None


class PveSummary(ApiModel):
    configured: bool
    control_enabled: bool | None
    last_success_at: datetime | None


class FeishuSummary(ApiModel):
    last_success_at: datetime | None


class BrowserSummary(ApiModel):
    transport: Literal["http", "https"]
    certificate_observed_at: datetime | None
    certificate_expires_at: datetime | None


class IntegrationSummary(ApiModel):
    ldap: LdapSummary
    pve: PveSummary
    feishu: FeishuSummary
    browser: BrowserSummary


@router.get("/integrations", response_model=IntegrationSummary)
def integration_summary(
    response: Response,
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> IntegrationSummary:
    response.headers["Cache-Control"] = "no-store"
    try:
        pve = RuntimeStatusResponse.model_validate(read_status(session))
    except AppError as exc:
        if exc.code != "PVE_REFRESH_STATE_UNAVAILABLE":
            raise
        pve = None
    observation = (
        session.get(BrowserCertificateObservation, 1)
        if settings.browser_transport_mode == "https"
        else None
    )
    ldap = configuration(settings)
    return IntegrationSummary(
        ldap=LdapSummary(
            enabled=settings.ldap_enabled,
            configured=ldap is not None,
            transport=ldap.transport if ldap is not None else None,
            self_service_enabled=settings.ldap_enabled and settings.ldap_self_service_enabled,
            last_verified_at=(
                session.scalar(
                    select(func.max(AuthSession.ldap_verified_at)).where(
                        AuthSession.provider == UserIdentityProvider.LDAP,
                        AuthSession.ldap_identity_key.startswith(settings.ldap_directory_id + ":"),
                    )
                )
                if settings.ldap_enabled and settings.ldap_directory_id
                else None
            ),
        ),
        pve=PveSummary(
            configured=settings.proxmox_api_base_url is not None,
            control_enabled=pve.admission_enabled if pve is not None else None,
            last_success_at=pve.last_success_at if pve is not None else None,
        ),
        feishu=FeishuSummary(
            last_success_at=session.scalar(
                select(func.max(SyncRun.finished_at)).where(
                    SyncRun.provider == FeishuHospitalSyncService.provider_name,
                    SyncRun.status == SyncRunStatus.SUCCEEDED,
                )
            )
        ),
        browser=BrowserSummary(
            transport=settings.browser_transport_mode,
            certificate_observed_at=observation.observed_at if observation else None,
            certificate_expires_at=observation.expires_at if observation else None,
        ),
    )
