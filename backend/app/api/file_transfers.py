"""Authenticated control and audit APIs for formal lease file transfers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.errors import AppError
from app.api.schema import ApiFreshness, ApiModel, api_freshness
from app.api.security_audit import source_ip
from app.api.workspaces import require_guacamole_event
from app.auth.hospital_access import (
    hospital_access_enforced,
    lock_hospital_access,
    require_lease_hospital_access,
)
from app.collaboration import service as collaboration_service
from app.core.config import get_settings
from app.db.models import (
    FileTransferRecord,
    FileTransferSetting,
    GuacamoleLaunchIntent,
    GuacamoleLaunchIntentStatus,
    RemoteSession,
    TransferDirection,
    TransferStatus,
    User,
    UserRole,
    WorkspaceCollaboration,
    WorkspaceLease,
    WorkspaceLeaseStatus,
)
from app.guacamole.service import resolve_transfer_launch_context
from app.workspaces.file_transfer import (
    GLOBAL_SETTING_ID,
    FileTransferService,
    lock_transfer_start_resources,
)
from app.workspaces.file_transfer_admin import update_transfer_kill_switch

router = APIRouter(prefix="/api/v1", tags=["file-transfer"])
DBSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]


class FileTransferSettingResponse(ApiModel):
    model_config = ConfigDict(extra="forbid")

    kill_switch_enabled: bool
    state_version: int
    state_available: bool
    updated_by: UUID | None
    updated_by_name: str
    updated_at: datetime | None
    active_transfer_count: int
    freshness: ApiFreshness


class FileTransferSettingPatch(ApiModel):
    model_config = ConfigDict(extra="forbid")

    kill_switch_enabled: bool


class FileTransferRecordResponse(ApiModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    transfer_id: str
    lease_id: UUID
    operator_id: UUID
    direction: TransferDirection
    status: TransferStatus
    extension: str
    file_name_digest: str
    byte_count: int
    reason_code: str
    started_at: datetime
    finished_at: datetime | None


class CollaborationTransferContext(ApiModel):
    """Transport identity authenticated and bound to the writer by Gateway."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    actor: Literal["owner", "guest"]
    epoch: int = Field(gt=0, strict=True)
    transport_id: UUID


class FileTransferEventRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")

    lease_id: UUID
    launch_reference: str = Field(min_length=1, max_length=255)
    guacamole_session_id: str = Field(min_length=1, max_length=255)
    transfer_id: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9._:-]{1,255}$")
    direction: TransferDirection
    status: Literal["STARTED", "COMPLETED", "FAILED", "CANCELLED"]
    byte_count: int = Field(default=0, ge=0)
    extension: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$",
    )
    reason_code: str = Field(min_length=1, max_length=64)
    file_name_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    collaboration: CollaborationTransferContext | None = None

    @model_validator(mode="after")
    def validate_zero_evidence(self) -> FileTransferEventRequest:
        if self.reason_code in {"TRANSFER_ZERO_BYTES", "TRANSFER_NO_BLOB"} and (
            self.status != "COMPLETED" or "byte_count" not in self.model_fields_set
            or self.byte_count != 0
        ):
            raise ValueError("Inconsistent transfer byte evidence")
        return self


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"


def _record_response(record: FileTransferRecord) -> FileTransferRecordResponse:
    return FileTransferRecordResponse.model_validate(record)


def _service(session: Session) -> FileTransferService:
    settings = get_settings()
    return FileTransferService(
        session,
        transfer_root=settings.file_transfer_directory_root,
        volume_limit_ratio=settings.file_transfer_volume_limit_ratio,
        host_min_free_bytes=settings.file_transfer_host_min_free_bytes,
    )


def _updated_by_name(session: Session, setting: FileTransferSetting | None) -> str:
    """Return a safe display label without leaking an actor UUID."""

    if setting is None or setting.updated_by is None:
        return "系统"
    actor = session.get(User, setting.updated_by)
    return actor.name if actor is not None and actor.name.strip() else "未知"


def _settings_response(
    session: Session,
    setting: FileTransferSetting | None,
    active_count: int,
) -> FileTransferSettingResponse:
    return FileTransferSettingResponse(
        kill_switch_enabled=bool(setting.kill_switch_enabled) if setting else True,
        state_version=int(setting.state_version) if setting else 0,
        state_available=setting is not None,
        updated_by=setting.updated_by if setting else None,
        updated_by_name=_updated_by_name(session, setting),
        updated_at=setting.updated_at if setting else None,
        active_transfer_count=active_count,
        freshness=api_freshness(setting.updated_at if setting else None),
    )


def _translate_transfer_error(error: ValueError) -> AppError:
    code = str(error) or "TRANSFER_REJECTED"
    status = (
        503
        if code
        in {
            "GLOBAL_TRANSFER_STATE_UNAVAILABLE",
            "TRANSFER_DISK_STATE_UNAVAILABLE",
            "TRANSFER_DIRECTORY_UNAVAILABLE",
            "TRANSFER_DIRECTORY_COLLISION",
        }
        else 409
    )
    messages = {
        "GLOBAL_TRANSFER_DISABLED": "File transfer is temporarily disabled",
        "UPLOAD_DISABLED": "Upload is not enabled for this lease",
        "DOWNLOAD_DISABLED": "Download is not enabled for this lease",
        "DIRECTION_CONCURRENCY_LIMIT": "A transfer in this direction is already active",
        "TRANSFER_VOLUME_THRESHOLD": "Transfer storage is temporarily unavailable",
        "HOST_DISK_THRESHOLD": "Host storage is temporarily unavailable",
        "TRANSFER_PATH_INVALID": "Transfer path is invalid",
        "TRANSFER_FILENAME_DIGEST_INVALID": "Transfer filename digest is invalid",
        "TRANSFER_EVENT_MISMATCH": "Transfer event does not match its lease",
        "LEASE_TRANSFER_NOT_ACTIVE": "The workspace lease is no longer active",
        "TRANSFER_DIRECTORY_COLLISION": "File-transfer storage is unavailable",
        "TRANSFER_DISK_STATE_UNAVAILABLE": "Transfer storage state is unavailable",
        "FILE_TRANSFER_PENDING": "File transfers are still finishing",
    }
    return AppError(code, messages.get(code, "File transfer is not available"), status)


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _unauthorized_remote_event(cause: Exception | None = None) -> AppError:
    error = AppError("REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401)
    if cause is not None:
        error.__cause__ = cause
    return error


def _locked_start_lease(session: Session, payload: FileTransferEventRequest) -> WorkspaceLease:
    """Re-read START facts under the access, lease and instance locks.

    ``resolve_transfer_launch_context`` remains the initial protocol
    authorization lookup.  Its ORM objects are intentionally not trusted for
    START admission: release/disconnect workers can change the durable facts
    after that read.  The current intent and session are then read under the
    same lease→instance fence, with no network or filesystem work in the lock
    window.
    """

    lock_hospital_access(session)
    try:
        lease, _instance = lock_transfer_start_resources(session, payload.lease_id)
    except ValueError as error:
        raise _unauthorized_remote_event(error) from error
    try:
        require_lease_hospital_access(session, lease, locked=True)
    except AppError as error:
        if error.code != "HOSPITAL_ACCESS_DENIED":
            raise
        raise _unauthorized_remote_event(error) from error
    if (
        lease.status
        not in {
            WorkspaceLeaseStatus.LEASED,
            WorkspaceLeaseStatus.IN_USE,
            WorkspaceLeaseStatus.DISCONNECTED,
        }
        or lease.expected_end_at <= _utcnow_naive()
    ):
        raise _unauthorized_remote_event()

    intent = session.scalar(
        select(GuacamoleLaunchIntent)
        .where(
            GuacamoleLaunchIntent.lease_id == lease.id,
            GuacamoleLaunchIntent.launch_reference == payload.launch_reference,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if intent is None or intent.status != GuacamoleLaunchIntentStatus.CONNECTED:
        raise _unauthorized_remote_event()
    active_query = select(RemoteSession.id).where(
        RemoteSession.lease_id == lease.id,
        RemoteSession.guacamole_session_id == payload.guacamole_session_id,
        RemoteSession.disconnected_at.is_(None),
    )
    if intent.collaboration_tracking:
        active_query = active_query.where(
            RemoteSession.launch_reference == intent.launch_reference,
            RemoteSession.connection_id == intent.connection_id,
        )
    active = session.scalar(active_query.with_for_update())
    if active is None:
        raise _unauthorized_remote_event()
    return lease


def _lease_for_event(session: Session, payload: FileTransferEventRequest) -> WorkspaceLease:
    try:
        context = resolve_transfer_launch_context(
            session,
            lease_id=payload.lease_id,
            launch_reference=payload.launch_reference,
            guacamole_session_id=payload.guacamole_session_id,
        )
    except AppError as error:
        # The event channel intentionally does not disclose which launch or
        # session fact failed; its stable external contract is unauthorized.
        raise AppError(
            "REMOTE_EVENT_UNAUTHORIZED", "Remote event is not authorized", 401
        ) from error
    lease = context.lease
    if payload.status == "STARTED":
        return _locked_start_lease(session, payload)
    return lease


def _collaboration_operator(
    session: Session,
    payload: FileTransferEventRequest,
    context: CollaborationTransferContext,
    *,
    start_lease: WorkspaceLease | None = None,
) -> UUID:
    query = select(WorkspaceCollaboration).where(
        WorkspaceCollaboration.id == context.id,
        WorkspaceCollaboration.lease_id == payload.lease_id,
        WorkspaceCollaboration.launch_reference == payload.launch_reference,
        WorkspaceCollaboration.original_tunnel_id == payload.guacamole_session_id,
    )
    if start_lease is not None:
        query = query.with_for_update().execution_options(populate_existing=True)
    collaboration = session.scalar(query)
    if collaboration is None:
        raise _unauthorized_remote_event()
    if start_lease is not None:
        # Gateway checks the browser binding, epoch and physical transport.
        # App snapshots can lag that observation. Recheck the business identity
        # and the original session while holding the lease admission fence.
        owner_ms, guest_ms = collaboration_service.authorization(
            session, collaboration, start_lease, scope_locked=True
        )
        if not owner_ms or (
            context.actor == "guest"
            and (
                not get_settings().collaboration_file_transfer_enabled
                or not guest_ms
                or collaboration.state != "active"
            )
        ):
            raise _unauthorized_remote_event()
    return collaboration.owner_user_id if context.actor == "owner" else collaboration.guest_user_id


def _bound_original_operator(
    session: Session, payload: FileTransferEventRequest, *, settling: bool
) -> UUID | None:
    """Resolve the historical original identity after live admission ends."""
    query = select(GuacamoleLaunchIntent).where(
        GuacamoleLaunchIntent.lease_id == payload.lease_id,
        GuacamoleLaunchIntent.launch_reference == payload.launch_reference,
    )
    if not (settling and hospital_access_enforced()):
        query = query.where(GuacamoleLaunchIntent.collaboration_tracking.is_(True))
    intent = session.scalar(query)
    if intent is None:
        return None
    bound_session = (
        RemoteSession.lease_id == payload.lease_id,
        RemoteSession.launch_reference == payload.launch_reference,
        RemoteSession.connection_id == intent.connection_id,
    )
    actor = session.scalar(
        select(WorkspaceLease.user_id)
        .join(RemoteSession, RemoteSession.lease_id == WorkspaceLease.id)
        .where(
            *bound_session,
            RemoteSession.guacamole_session_id == payload.guacamole_session_id,
        )
    )
    if actor is None and (
        intent.collaboration_tracking
        or session.scalar(select(RemoteSession.id).where(*bound_session).limit(1)) is not None
    ):
        raise _unauthorized_remote_event()
    return actor


def _historical_operator(
    session: Session, payload: FileTransferEventRequest, *, settling: bool = False
) -> UUID | None:
    if payload.collaboration is not None:
        return _collaboration_operator(session, payload, payload.collaboration)
    return _bound_original_operator(session, payload, settling=settling)


def _tracked_transfer_record(
    session: Session,
    payload: FileTransferEventRequest,
    operator_id: UUID,
) -> FileTransferRecord:
    record = session.scalar(
        select(FileTransferRecord).where(FileTransferRecord.transfer_id == payload.transfer_id)
    )
    if record is None:
        raise ValueError("TRANSFER_NOT_FOUND")
    if (
        record.lease_id != payload.lease_id
        or record.operator_id != operator_id
        or record.direction != payload.direction
        or record.extension != payload.extension.lower()
        or record.file_name_digest != payload.file_name_digest
    ):
        raise ValueError("TRANSFER_EVENT_MISMATCH")
    return record


def _has_recorded_start(session: Session, payload: FileTransferEventRequest) -> bool:
    """Check an exact tracked transfer after admission rollback."""
    try:
        operator_id = _historical_operator(session, payload)
        if operator_id is None:
            return False
        _tracked_transfer_record(session, payload, operator_id)
    except (AppError, ValueError):
        return False
    return True


@router.get("/file-transfer/settings", response_model=FileTransferSettingResponse)
def get_file_transfer_settings(
    response: Response, session: DBSession, _admin: AdminUser
) -> FileTransferSettingResponse:
    setting = session.get(FileTransferSetting, GLOBAL_SETTING_ID)
    active_count = int(
        session.scalar(
            select(func.count(FileTransferRecord.id)).where(
                FileTransferRecord.status == TransferStatus.STARTED
            )
        )
        or 0
    )
    _no_store(response)
    return _settings_response(session, setting, active_count)


@router.patch("/file-transfer/settings", response_model=FileTransferSettingResponse)
def update_file_transfer_settings(
    payload: FileTransferSettingPatch,
    request: Request,
    response: Response,
    admin: AdminUser,
) -> FileTransferSettingResponse:
    result = update_transfer_kill_switch(
        enabled=payload.kill_switch_enabled,
        actor_user_id=admin.id,
        source_ip=source_ip(request),
    )
    _no_store(response)
    return FileTransferSettingResponse(
        kill_switch_enabled=result.kill_switch_enabled,
        state_version=result.state_version,
        state_available=True,
        updated_by=result.updated_by,
        updated_by_name=result.updated_by_name,
        updated_at=result.updated_at,
        active_transfer_count=result.active_transfer_count,
        freshness=api_freshness(result.updated_at),
    )


@router.get("/leases/{lease_id}/file-transfers", response_model=list[FileTransferRecordResponse])
def list_file_transfers(
    lease_id: Annotated[UUID, Path()],
    response: Response,
    session: DBSession,
    user: CurrentUser,
) -> list[FileTransferRecordResponse]:
    lease = session.get(WorkspaceLease, lease_id)
    if lease is None or (user.role != UserRole.ADMIN and lease.user_id != user.id):
        raise AppError("LEASE_NOT_FOUND", "Workspace lease not found", 404)
    if user.role != UserRole.ADMIN:
        try:
            require_lease_hospital_access(session, lease, user_id=user.id)
        except AppError as error:
            if error.code != "HOSPITAL_ACCESS_DENIED":
                raise
            raise AppError("LEASE_NOT_FOUND", "Workspace lease not found", 404) from error
    records = session.scalars(
        select(FileTransferRecord)
        .where(FileTransferRecord.lease_id == lease_id)
        .order_by(FileTransferRecord.started_at, FileTransferRecord.id)
    ).all()
    _no_store(response)
    return [_record_response(record) for record in records]


@router.post(
    "/guacamole/events/transfer",
    response_model=FileTransferRecordResponse,
    dependencies=[Depends(require_guacamole_event)],
)
def receive_transfer_event(
    payload: FileTransferEventRequest,
    request: Request,
    response: Response,
    session: DBSession,
) -> FileTransferRecordResponse:
    del request
    service = _service(session)
    try:
        context = payload.collaboration
        operator_id: UUID | None
        if payload.status == "STARTED":
            lease = _lease_for_event(session, payload)
            operator_id = lease.user_id
            if context is not None:
                operator_id = _collaboration_operator(session, payload, context, start_lease=lease)
            record = service.start(
                lease=lease,
                operator_id=operator_id,
                transfer_id=payload.transfer_id,
                direction=payload.direction,
                extension=payload.extension,
                file_name_digest=payload.file_name_digest,
            )
        else:
            operator_id = _historical_operator(session, payload, settling=True)
            if operator_id is not None:
                # Terminal settlement survives revocation and requires the
                # metadata admitted by the original START.
                admitted = _tracked_transfer_record(session, payload, operator_id)
                record = service.terminal(
                    transfer_id=admitted.id,
                    status=TransferStatus(payload.status),
                    byte_count=payload.byte_count,
                    reason_code=payload.reason_code,
                )
            else:
                lease = _lease_for_event(session, payload)
                record = service.terminal_by_transfer_id(
                    transfer_id=payload.transfer_id,
                    status=TransferStatus(payload.status),
                    byte_count=payload.byte_count,
                    reason_code=payload.reason_code,
                )
                if record.lease_id != lease.id or record.direction != payload.direction:
                    raise ValueError("TRANSFER_EVENT_MISMATCH")
        session.commit()
    except (AppError, ValueError) as error:
        session.rollback()
        if payload.status == "STARTED" and _has_recorded_start(session, payload):
            # A lost START reply can be reconciled after closure. The non-2xx
            # response never authorizes forwarding new file content.
            raise AppError(
                "COLLABORATION_TRANSFER_START_PRESENT",
                "The tracked transfer start is already recorded",
                409,
            ) from error
        if isinstance(error, AppError):
            raise
        raise _translate_transfer_error(error) from error
    _no_store(response)
    return _record_response(record)


__all__ = ["router"]
