"""FE-014 finite runtime telemetry, optimistic report writes and read-only projection."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from typing import cast as typing_cast
from uuid import UUID

from sqlalchemy import (
    LargeBinary,
    Table,
    and_,
    cast,
    column,
    event,
    func,
    literal_column,
    or_,
    select,
    table,
    update,
)
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.api.errors import AppError
from app.db.models import AuditLog, ProxmoxRefreshControl
from app.proxmox.schema_contract import BACKEND_SCHEMA_REVISIONS

logger = logging.getLogger(__name__)
MODES = frozenset(
    {"ACTIVE", "IDLE", "DISABLED", "BUSY", "BACKOFF", "PROTECTED", "STOPPED", "ERROR"}
)
ERRORS = frozenset(
    {
        "NONE",
        "REFRESH_FAILED",
        "METRICS_UNAVAILABLE",
        "TIME_BLOCK",
        "CIRCUIT_OPEN",
        "STATE_INCONSISTENT",
    }
)
COUNTS = (
    "eligible_count",
    "stale_count",
    "attempted",
    "succeeded",
    "failed",
    "discarded",
    "duplicate",
)
TIMES = ("last_background_success_at", "last_background_failure_at")
REPORT_KEYS = frozenset({"mode", "round_duration_ms", "error_code", *COUNTS, *TIMES})
PENDING = (
    "pending_instance_id",
    "pending_generation",
    "pending_owner_hash",
    "pending_binding_revision",
    "pending_binding_hash",
    "pending_deadline",
)
HASH = re.compile(r"^[0-9a-f]{64}$")


def utc(value: object, *, text_time: bool = False) -> datetime:
    if text_time:
        if not isinstance(value, str):
            raise ValueError("RUNTIME_TIME_INVALID")
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if value.tzinfo is None:
            raise ValueError("RUNTIME_TIME_INVALID")
    if not isinstance(value, datetime) or (
        value.tzinfo is not None and value.utcoffset() != timedelta(0)
    ):
        raise ValueError("RUNTIME_TIME_INVALID")
    return value.replace(tzinfo=timezone.utc)


def iso(value: datetime) -> str:
    return utc(value).isoformat().replace("+00:00", "Z")


def valid_report(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict) or set(value) != REPORT_KEYS:
        return None
    if (
        not isinstance(value.get("mode"), str)
        or not isinstance(value.get("error_code"), str)
        or value["mode"] not in MODES
        or value["error_code"] not in ERRORS
    ):
        return None
    for key in (*COUNTS, "round_duration_ms"):
        item = value[key]
        if item is not None and (type(item) is not int or item < 0):
            return None
    if (
        value["eligible_count"] is not None
        and value["stale_count"] is not None
        and value["stale_count"] > value["eligible_count"]
    ):
        return None
    result = dict(value)
    for key in TIMES:
        if result[key] is not None:
            with suppress(ValueError, TypeError, OverflowError):
                result[key] = iso(utc(result[key], text_time=True))
    return result


@dataclass
class RuntimeObservation:
    sample_at: datetime | None = None
    committed_success_at: datetime | None = None
    committed_failure_at: datetime | None = None
    error_code: str = "NONE"
    outcome_known: bool = True

    def freeze(self, value: object) -> None:
        if self.sample_at is None:
            self.sample_at = utc(value)


@contextmanager
def observe_transactions(
    session: Session, observation: RuntimeObservation | None
) -> Iterator[None]:
    if observation is None:
        yield
        return
    pending: dict[str, datetime] = {}
    committing = False

    def begin(*_args: Any) -> None:
        pending.clear()
        observation.outcome_known = False

    def before_commit(_session: Session) -> None:
        nonlocal committing
        committing = True

    def flushed(_session: Session, _context: Any) -> None:
        for item in _session.new:
            if not isinstance(item, AuditLog) or not isinstance(item.change_summary, dict):
                continue
            if item.change_summary.get("trigger") != "BACKGROUND":
                continue
            if (item.action, item.result) not in {
                ("PROXMOX_STATUS_REFRESHED", "SUCCESS"),
                ("PROXMOX_STATUS_REFRESH_FAILED", "FAILURE"),
            }:
                continue
            try:
                when = utc(item.occurred_at)
            except (ValueError, TypeError):
                continue
            kind = "success" if item.result == "SUCCESS" else "failure"
            pending[kind] = max(pending.get(kind, when), when)

    def committed(_session: Session) -> None:
        nonlocal committing
        for kind, when in pending.items():
            name = "committed_" + kind + "_at"
            previous = getattr(observation, name)
            setattr(observation, name, max(previous or when, when))
        pending.clear()
        committing = False
        observation.outcome_known = True

    def rolled_back(_session: Session) -> None:
        pending.clear()
        observation.outcome_known = not committing

    handlers: dict[str, Callable[..., None]] = {
        "after_begin": begin,
        "before_commit": before_commit,
        "after_flush": flushed,
        "after_commit": committed,
        "after_rollback": rolled_back,
    }
    for name, handler in handlers.items():
        event.listen(session, name, handler)
    try:
        yield
    finally:
        for name, handler in handlers.items():
            event.remove(session, name, handler)


def utc_expression(dialect: str) -> ColumnElement[datetime]:
    return (
        literal_column("UTC_TIMESTAMP(6)", type_=DATETIME(fsp=6))
        if dialect == "mysql"
        else func.strftime("%Y-%m-%d %H:%M:%f", "now", type_=DATETIME(fsp=6))
    )


def write_report(
    session: Session, observation: RuntimeObservation, capability: bool, report: dict[str, Any]
) -> bool:
    """Dedicated short session only: one old-row read, one four-column CAS, no retry."""
    if (
        observation.sample_at is None
        or not observation.outcome_known
        or type(capability) is not bool
    ):
        return False
    sample = utc(observation.sample_at)
    payload = valid_report(report)
    if payload is None:
        return False
    t = typing_cast(Table, ProxmoxRefreshControl.__table__)
    fields = (
        "runtime_reported_at",
        "runtime_capability_enabled",
        "runtime_report_version",
        "runtime_report",
    )
    session.rollback()
    with session.begin():
        old = (
            session.execute(
                select(
                    *[t.c[n] for n in fields],
                    cast(t.c.runtime_report, LargeBinary).label("raw_report"),
                    utc_expression(session.get_bind().dialect.name).label("now"),
                ).where(t.c.id == 1)
            )
            .mappings()
            .one_or_none()
        )
        if old is None or sample > utc(old["now"]):
            return False
        old_time = (
            utc(old["runtime_reported_at"]) if old["runtime_reported_at"] is not None else None
        )
        if old_time is not None and old_time > sample:
            return False
        previous = (
            valid_report(old["runtime_report"])
            if type(old["runtime_report_version"]) is int and old["runtime_report_version"] == 1
            else None
        )
        if previous:
            try:
                for key in TIMES:
                    if previous[key] is not None:
                        utc(previous[key], text_time=True)
            except (ValueError, TypeError, OverflowError):
                previous = None
        for key, candidate in zip(
            TIMES, (observation.committed_success_at, observation.committed_failure_at), strict=True
        ):
            known = utc(previous[key], text_time=True) if previous and previous[key] else None
            if candidate is not None:
                candidate = utc(candidate)
            newest = max([v for v in (known, candidate) if v is not None], default=None)
            payload[key] = iso(newest) if newest is not None else None
        if old_time == sample and (
            old["runtime_capability_enabled"] is not capability
            or old["runtime_report_version"] != 1
            or previous != payload
        ):
            logger.warning("RUNTIME_REPORT_CONFLICT")
            return False
        cas = [t.c[n].is_not_distinct_from(old[n]) for n in fields[:3]]
        cas.append(cast(t.c.runtime_report, LargeBinary).is_not_distinct_from(old["raw_report"]))
        result = session.execute(
            update(t)
            .where(
                t.c.id == 1,
                and_(*cas),
                or_(
                    t.c.runtime_reported_at.is_(None),
                    t.c.runtime_reported_at <= sample.replace(tzinfo=None),
                ),
            )
            .values(
                runtime_reported_at=sample.replace(tzinfo=None),
                runtime_capability_enabled=capability,
                runtime_report_version=1,
                runtime_report=payload,
            )
        )
        if typing_cast(CursorResult[Any], result).rowcount != 1:
            logger.warning("RUNTIME_REPORT_CAS_SKIPPED")
            return False
        return True


def build_report(
    result: object | None, metrics: Mapping[str, Any] | None, duration_ms: int
) -> dict[str, Any]:
    old_mode = getattr(result, "mode", "ERROR")
    mode = {
        "SLOT_BUSY": "BUSY",
        "INTERVAL_WAIT": "BUSY",
        "DEGRADED": "BACKOFF",
        "TIME_BLOCKED": "PROTECTED",
        "DUPLICATE_CALL_BLOCKED": "PROTECTED",
        "OWNER_CHANGED": "PROTECTED",
    }.get(old_mode, old_mode)
    if mode not in MODES:
        mode = "ERROR"
    error = (
        "TIME_BLOCK"
        if old_mode == "TIME_BLOCKED"
        else "STATE_INCONSISTENT"
        if mode == "PROTECTED"
        else "METRICS_UNAVAILABLE"
        if mode == "ERROR" or metrics is None
        else "REFRESH_FAILED"
        if getattr(result, "failed", 0)
        else "NONE"
    )
    return {
        "mode": mode,
        "error_code": error,
        "round_duration_ms": duration_ms,
        "eligible_count": metrics.get("eligible") if metrics else None,
        "stale_count": metrics.get("stale_count") if metrics else None,
        **{
            n: getattr(result, "duplicate_call" if n == "duplicate" else n, None)
            for n in COUNTS[2:]
        },
        **dict.fromkeys(TIMES),
    }


def project_status(row: Mapping[str, Any], server_time: datetime) -> dict[str, Any]:
    now = utc(server_time)
    enabled = row["enabled"]
    if type(enabled) is not bool:
        raise unavailable()
    pending_values = [row.get(n) for n in PENDING]
    pending = any(v is not None for v in pending_values)
    owner, claim = row.get("owner_hash"), row.get("claim_until")
    owner_bad = not (owner is None and claim is None) and not (
        isinstance(owner, str) and HASH.fullmatch(owner) and isinstance(claim, datetime)
    )
    pending_bad = pending and (
        any(v is None for v in pending_values)
        or not isinstance(row.get("pending_instance_id"), UUID)
        or any(
            type(row.get(n)) is not int or row[n] < 0
            for n in ("pending_generation", "pending_binding_revision")
        )
        or any(
            not isinstance(row.get(n), str) or not HASH.fullmatch(row[n])
            for n in ("pending_owner_hash", "pending_binding_hash")
        )
    )
    control_times: dict[str, datetime] = {}
    time_bad = False
    for name in ("claim_until", "heartbeat_at", "circuit_until", "pending_deadline"):
        if row.get(name) is not None:
            try:
                control_times[name] = utc(row[name])
            except (ValueError, TypeError):
                time_bad = True
    if control_times.get("heartbeat_at", now) > now + timedelta(seconds=2):
        time_bad = True
    claim_active = control_times.get("claim_until", now) > now and owner is not None
    version = row.get("runtime_report_version")
    unsupported = type(version) is int and version != 1
    report = (
        valid_report(row.get("runtime_report")) if version == 1 and type(version) is int else None
    )
    if row.get("runtime_reported_at") is None:
        report = None
    report_time, time_invalid = None, False
    if report is not None:
        try:
            report_time = utc(row["runtime_reported_at"])
            time_invalid = report_time > now + timedelta(seconds=2) or any(
                utc(report[k], text_time=True) > now + timedelta(seconds=2)
                    for k in TIMES
                    if report[k] is not None
            )
        except (ValueError, TypeError, KeyError):
            time_invalid = True
    if type(row.get("runtime_capability_enabled")) is not bool:
        report = None
    trusted = report is not None and not time_invalid
    fresh = bool(trusted and report_time and (now - report_time).total_seconds() <= 45)
    dto = dict(
        schema_version=1,
        server_time=now,
        admission_enabled=enabled,
        capability_reported=row["runtime_capability_enabled"] if trusted else None,
        report_at=report_time if trusted else None,
        report_fresh=fresh,
        last_success_at=utc(report[TIMES[0]], text_time=True)
        if report is not None and trusted and report[TIMES[0]] is not None
        else None,
        eligible_count=report["eligible_count"] if report is not None and trusted else None,
        stale_count=report["stale_count"] if report is not None and trusted else None,
        pending_present=pending,
        claim_active=claim_active,
        target_seconds=300,
        snapshot_ttl_seconds=900,
    )

    def finish(state: str, reason: str) -> dict[str, Any]:
        return {**dto, "state": state, "reason_code": reason}

    if owner_bad or pending_bad or time_bad or type(row.get("time_block")) is not bool:
        return finish(
            "DRAIN_BLOCKED" if pending or claim_active or not enabled else "PROTECTED",
            "TIME_INVALID" if time_bad else "STATE_INCONSISTENT",
        )
    if not enabled:
        if pending or claim_active:
            deadlines = [
                control_times[n] for n in ("pending_deadline", "claim_until") if n in control_times
            ]
            if deadlines and now > min(deadlines) + timedelta(seconds=2):
                return finish("DRAIN_BLOCKED", "DRAIN_TIMEOUT")
            return finish("DRAINING", "DRAIN_IN_PROGRESS")
        return finish("STOPPED", "OPERATIONS_OR_PROTECTION_STOPPED")
    if row["time_block"] or control_times.get("circuit_until", now) > now:
        return finish("PROTECTED", "TIME_BLOCK" if row["time_block"] else "CIRCUIT_OPEN")
    if unsupported:
        return finish("UNAVAILABLE", "REPORT_VERSION_UNSUPPORTED")
    if report is None:
        return finish("UNAVAILABLE", "NO_RUNTIME_REPORT")
    if time_invalid:
        return finish("PROTECTED", "TIME_INVALID")
    if not fresh:
        return finish("UNAVAILABLE", "HEARTBEAT_STALE")
    if not row["runtime_capability_enabled"]:
        return finish("UNAVAILABLE", "CAPABILITY_DISABLED")
    mode, error = report["mode"], report["error_code"]
    if mode == "PROTECTED" or error in {"TIME_BLOCK", "CIRCUIT_OPEN", "STATE_INCONSISTENT"}:
        return finish(
            "PROTECTED",
            error
            if error in {"TIME_BLOCK", "CIRCUIT_OPEN", "STATE_INCONSISTENT"}
            else "STATE_INCONSISTENT",
        )
    if mode in {"DISABLED", "STOPPED"}:
        return finish("UNAVAILABLE", "NO_RUNTIME_REPORT")
    if mode == "ERROR" or error == "METRICS_UNAVAILABLE" or any(report[k] is None for k in COUNTS):
        return finish("DEGRADED", "METRICS_UNAVAILABLE")
    success = utc(report[TIMES[0]], text_time=True) if report[TIMES[0]] is not None else None
    failure = utc(report[TIMES[1]], text_time=True) if report[TIMES[1]] is not None else None
    if (
        report["failed"] > 0
        or error == "REFRESH_FAILED"
        or mode == "BACKOFF"
        or (failure is not None and (success is None or failure >= success))
    ):
        return finish("DEGRADED", "REFRESH_FAILED")
    if report["stale_count"] > 0:
        return finish("DEGRADED", "SNAPSHOT_STALE")
    if report["eligible_count"] == 0:
        return finish("WAITING", "NO_ELIGIBLE_TARGET")
    if mode in {"IDLE", "BUSY"} or report["attempted"] == 0:
        return finish("WAITING", "WAITING_SCHEDULE")
    return finish("RUNNING", "NONE")


def unavailable() -> AppError:
    return AppError("PVE_REFRESH_STATE_UNAVAILABLE", "PVE refresh state is unavailable", 503)


def read_status(session: Session) -> dict[str, Any]:
    t = typing_cast(Table, ProxmoxRefreshControl.__table__)
    heads = table("alembic_version", column("version_num"))
    try:
        with session.no_autoflush:
            row = (
                session.execute(
                    select(
                        *t.c,
                        utc_expression(session.get_bind().dialect.name).label("server_time"),
                        select(func.count())
                        .select_from(heads)
                        .scalar_subquery()
                        .label("head_count"),
                        select(func.max(heads.c.version_num)).scalar_subquery().label("head"),
                    ).where(t.c.id == 1)
                )
                .mappings()
                .one_or_none()
            )
        if row is None or row["head_count"] != 1 or row["head"] not in BACKEND_SCHEMA_REVISIONS:
            raise unavailable()
        return project_status(typing_cast(Mapping[str, Any], row), row["server_time"])
    except AppError:
        raise
    except Exception:
        raise unavailable() from None
