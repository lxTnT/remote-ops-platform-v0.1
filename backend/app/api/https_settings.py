"""Administrator-only browser ingress management via the fixed, private host socket.

The host verifies live TLS. The API packages only the verified public CA.
It validates the envelope, records intent before dispatch and never retries an RPC.
"""

import ipaddress
import json
import re
import socket
import time
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from pydantic import AfterValidator, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app.api.admin_access import AdminUser, DBSession, _no_store
from app.api.errors import AppError
from app.api.schema import ApiModel
from app.auth.admin_guard import lock_admin_guard, require_locked_admin
from app.core.config import Settings, get_settings
from app.db.models import AuditLog
from app.integration_observation import record
from app.windows_ca_package import windows_ca_package

router = APIRouter(
    prefix="/api/v1/admin/settings/https",
    tags=["settings"],
    dependencies=[Depends(_no_store)],
)
SOCKET_PATH = "/run/remote-ops-onboarding/https.sock"
MAX_FRAME = 256 * 1024
TIMEOUT = 15
ERRORS = {
    "HTTPS_INVALID_INPUT": 422,
    "HTTPS_CONFLICT": 409,
    "HTTPS_UNAVAILABLE": 503,
    "HTTPS_APPLY_BLOCKED": 409,
    "HTTPS_APPLY_FAILED": 502,
}
LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
Revision = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Version = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Alias = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
Action = Literal["draft", "discard", "check", "restore", "apply"]
Config = Annotated[Settings, Depends(get_settings)]


def _host(value: str) -> str:
    if re.fullmatch(r"[0-9.]+", value):
        return str(ipaddress.IPv4Address(value))
    if not all(LABEL.fullmatch(label) for label in value.split(".")):
        raise ValueError("invalid host")
    return value.lower()


def _public_name(value: str) -> str:
    if (
        not value.isprintable()
        or "/" in value
        or "\\" in value
        or "-----" in value
        or "PRIVATE KEY" in value.upper()
    ):
        raise ValueError("invalid certificate name")
    return value


def _utc(value: str) -> str:
    parsed = datetime.fromisoformat(
        value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value
    )
    if "T" not in value or parsed.utcoffset() != timedelta():
        raise ValueError("invalid UTC timestamp")
    return value


Hostname = Annotated[str, StringConstraints(min_length=1, max_length=253), AfterValidator(_host)]
CommonName = Annotated[
    str, StringConstraints(min_length=1, max_length=200), AfterValidator(_public_name)
]
Stamp = Annotated[str, StringConstraints(max_length=40), AfterValidator(_utc)]
Check = Literal[
    "DNS_PENDING",
    "DNS_MISMATCH",
    "NAME_MISMATCH",
    "EXPIRED",
    "NOT_YET_VALID",
    "CHAIN_INVALID",
    "KEY_MISMATCH",
    "INVALID_USAGE",
    "UNAVAILABLE",
    "DRIFT",
]


class StrictModel(ApiModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Change(StrictModel):
    revision: Revision


class Draft(Change):
    host: Hostname
    certificate_pem: str | None = Field(
        default=None, repr=False, min_length=1, max_length=128 * 1024
    )
    key_mode: Literal["CURRENT", "UPLOAD", "PRESET"]
    private_key_pem: str | None = Field(
        default=None, repr=False, min_length=1, max_length=32 * 1024
    )
    preset: Alias | None = None

    @model_validator(mode="after")
    def check_material(self) -> "Draft":
        if (self.key_mode == "UPLOAD") != (self.private_key_pem is not None) or (
            self.key_mode == "PRESET"
        ) != (self.preset is not None):
            raise ValueError("inconsistent key mode")
        for value in (self.certificate_pem, self.private_key_pem):
            if value and (not value.isascii() or "\x00" in value):
                raise ValueError("invalid material")
        return self


class Restore(Change):
    version: Version


class Apply(Change):
    confirm_host: Hostname


class Entry(StrictModel):
    version: Version
    host: Hostname
    observed_at: Stamp | None
    expires_at: Stamp | None
    issuer: CommonName | None
    subject: CommonName | None
    fingerprint: Revision | None
    domains: list[
        Annotated[
            str,
            StringConstraints(min_length=1, max_length=255, pattern=r"^(?:\*\.)?[A-Za-z0-9_.:-]+$"),
        ]
    ] = Field(max_length=512)
    dns: Literal["IP", "MATCH", "MISMATCH", "UNKNOWN"]
    checks: list[Check] = Field(max_length=24)
    created_at: Stamp | None


class Authority(StrictModel):
    subject: CommonName | None
    issuer: CommonName | None
    observed_at: Stamp | None
    expires_at: Stamp | None
    fingerprint: Revision | None
    checks: list[Check] = Field(max_length=24)
    certificate_pem: str = Field(default="", max_length=128 * 1024, exclude=True, repr=False)


class HttpsView(StrictModel):
    revision: Revision
    current: Entry
    authority: Authority
    draft: Entry | None
    history: list[Entry] = Field(max_length=128)
    presets: list[Alias] = Field(max_length=256)
    can_apply: bool
    block_reason: (
        Literal[
            "VALIDATION_REQUIRED",
            "DOMAIN_PENDING",
            "MAINTENANCE_REQUIRED",
            "BUSY",
            "RECOVERY_REQUIRED",
            "NO_DRAFT",
            "CHECK_FAILED",
        ]
        | None
    )
    operation: Version | None

    @model_validator(mode="after")
    def check_ready(self) -> "HttpsView":
        if bool(self.operation) != (self.block_reason in {"BUSY", "RECOVERY_REQUIRED"}):
            raise ValueError("inconsistent operation")
        if self.can_apply and (
            self.block_reason is not None
            or not self.draft
            or self.draft.checks
            or self.current.checks
            or self.draft.dns not in {"IP", "MATCH"}
            or not self.draft.fingerprint
        ):
            raise ValueError("inconsistent apply status")
        return self


def _error(code: str = "HTTPS_UNAVAILABLE") -> AppError:
    return AppError(code, "HTTPS settings operation unavailable", ERRORS[code])


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate member")
    return obj


def _decode(data: bytes | bytearray) -> dict[str, Any]:
    obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("expected object")
    return obj


async def _read_change(request: Request, action: Action) -> Change:
    # Read a bounded stream rather than sending pasted credentials through
    # FastAPI's generic body parser (including error locations for extra keys).
    if (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
        != "application/json"
    ):
        raise _error("HTTPS_INVALID_INPUT")
    raw = bytearray()
    try:
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_FRAME:
                raise AppError("HTTPS_INVALID_INPUT", "HTTPS settings input too large", 413)
            raw.extend(chunk)
        models: dict[str, type[Change]] = {"draft": Draft, "restore": Restore, "apply": Apply}
        model = models.get(action, Change)
        return model.model_validate(_decode(raw))
    except (ValueError, RecursionError, ClientDisconnect):
        raise _error("HTTPS_INVALID_INPUT") from None


def _read_exact(channel: socket.socket, length: int, deadline: float) -> bytes:
    result = bytearray()
    while len(result) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        channel.settimeout(remaining)
        part = channel.recv(length - len(result))
        if not part:
            raise ValueError("incomplete frame")
        result.extend(part)
    return bytes(result)


def _rpc(settings: Settings, action: str, actor: UUID, change: Change | None) -> HttpsView:
    if (
        settings.browser_transport_mode != "https"
        or not settings.resource_onboarding_enabled
        or settings.resource_onboarding_socket_path != "/run/remote-ops-onboarding/control.sock"
    ):
        raise _error()
    data = {
        "action": action,
        "actor_id": str(actor),
        "payload": change.model_dump(exclude_none=True) if change else {},
    }
    encoded = json.dumps(data, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_FRAME:
        raise _error("HTTPS_INVALID_INPUT")
    try:
        family = getattr(socket, "AF_UNIX", None)
        if family is None:
            raise _error()
        with socket.socket(family, socket.SOCK_STREAM) as channel:
            channel.settimeout(TIMEOUT)
            channel.connect(SOCKET_PATH)
            channel.sendall(len(encoded).to_bytes(4, "big") + encoded)
            deadline = time.monotonic() + TIMEOUT
            size = int.from_bytes(_read_exact(channel, 4, deadline), "big")
            if not 0 < size <= MAX_FRAME:
                raise ValueError("invalid frame size")
            reply = _decode(_read_exact(channel, size, deadline))
        if reply.get("ok") is True and set(reply) == {"ok", "view"}:
            view = HttpsView.model_validate(reply["view"])
            if action == "apply" and (
                view.block_reason != "BUSY"
                or not isinstance(change, Apply)
                or not view.draft
                or view.draft.host != change.confirm_host
            ):
                raise _error()
            return view
        code = reply.get("code")
        if (
            reply.get("ok") is False
            and set(reply) == {"ok", "code"}
            and isinstance(code, str)
            and code in ERRORS
        ):
            raise _error(code)
    except (AttributeError, OSError, ValueError, RecursionError):
        raise _error() from None
    raise _error()


@router.get("")
def read_settings(admin: AdminUser, session: DBSession, settings: Config) -> HttpsView:
    actor = admin.id
    session.rollback()
    return _rpc(settings, "get", actor, None)


@router.get("/windows-package", response_class=Response)
def download_windows_package(
    request: Request, admin: AdminUser, session: DBSession, settings: Config
) -> Response:
    actor = admin.id
    session.rollback()
    view = _rpc(settings, "windows-package", actor, None)
    root = view.authority
    if request.headers.get("If-Match") != f'"{view.revision}.{root.fingerprint}"':
        raise _error("HTTPS_CONFLICT")
    if (
        view.operation
        or view.current.dns != "IP"
        or not root.fingerprint
        or not root.certificate_pem
    ):
        raise _error()
    now = datetime.now(timezone.utc)
    for entry in (view.current, root):
        if (
            entry.checks
            or not entry.fingerprint
            or not entry.observed_at
            or not entry.expires_at
            or datetime.fromisoformat(entry.expires_at.replace("Z", "+00:00")) <= now
        ):
            raise _error()
    try:
        package = windows_ca_package(view.current.host, root.certificate_pem, root.fingerprint)
    except (ValueError, OSError):
        raise _error() from None
    return Response(
        content=package,
        media_type="application/zip",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="RemoteOps-CA-Windows.zip"',
            "X-Content-Type-Options": "nosniff",
        },
    )


def _audit(
    session: Session,
    actor: UUID,
    action: Action,
    ref: UUID,
    result: str,
    attributes: dict[str, str | None],
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor,
            action="HTTPS_" + action.upper(),
            object_type="HTTPS_SETTINGS",
            object_id=ref,
            result=result,
            change_summary=attributes,
        )
    )
    session.commit()


def _dispatch(
    session: Session, settings: Settings, actor: UUID, action: Action, change: Change
) -> HttpsView:
    # Serialize with current admin changes, never hold DB locks during host I/O.
    lock_admin_guard(session)
    require_locked_admin(session, actor)
    ref = uuid4()
    _audit(session, actor, action, ref, "PENDING", {"revision": change.revision})
    try:
        view = _rpc(settings, action, actor, change)
    except AppError as exc:
        # A lost reply proves neither rejection nor successful application.
        outcome = "UNKNOWN" if exc.code == "HTTPS_UNAVAILABLE" else "FAILURE"
        _audit(session, actor, action, ref, outcome, {"reason_code": exc.code})
        raise
    outcome = "RECORDED" if action == "apply" and view.block_reason == "BUSY" else "SUCCESS"
    _audit(
        session,
        actor,
        action,
        ref,
        outcome,
        {
            "revision": view.revision,
            "operation_id": view.operation,
            "active_version": view.current.version,
            "draft_version": view.draft.version if view.draft else None,
        },
    )
    # Only a verified live certificate can advance the legacy summary. A draft
    # (including a valid one) is never evidence that the active certificate changed.
    current = view.current
    if (
        not current.checks
        and current.observed_at
        and current.expires_at
        and current.fingerprint
        and current.dns in {"IP", "MATCH"}
    ):
        observed = datetime.fromisoformat(current.observed_at.replace("Z", "+00:00"))
        expires = datetime.fromisoformat(current.expires_at.replace("Z", "+00:00"))
        if expires > observed:
            record(session, observed, expires)
            session.commit()
    return view


@router.post("/{action}")
async def change_settings(
    action: Action, request: Request, admin: AdminUser, session: DBSession, settings: Config
) -> HttpsView:
    change = await _read_change(request, action)
    return await run_in_threadpool(_dispatch, session, settings, admin.id, action, change)
