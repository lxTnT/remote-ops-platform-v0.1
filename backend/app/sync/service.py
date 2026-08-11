"""Transactional, one-way Feishu hospital master-data synchronization."""

from __future__ import annotations

import logging
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import AuditLog, Hospital, SyncError, SyncRun, SyncRunStatus, utcnow
from app.sync.provider import (
    FeishuBaseFieldMetadata,
    FeishuBaseProvider,
    FeishuBaseProviderError,
    FeishuBaseRecord,
)

logger = logging.getLogger(__name__)


class FeishuHospitalFieldMapping(BaseModel):
    """Names of source fields, injected per environment rather than hard-coded."""

    record_id: str = "record_id"
    external_hospital_id: str = "external_hospital_id"
    name: str = "name"
    region: str = "region"
    source_status: str = "source_status"
    source_updated_at: str = "source_updated_at"

    @classmethod
    def from_settings(cls, settings: Settings) -> FeishuHospitalFieldMapping:
        try:
            return cls.model_validate(settings.feishu_base_field_mapping)
        except ValidationError as exc:
            raise FeishuBaseProviderError("invalid_field_mapping") from exc


class SyncAlreadyRunning(Exception):
    """Raised when another process/thread owns the Feishu sync lock."""


class SyncSourceUnavailable(Exception):
    """Raised after a run was recorded but the source could not be read."""

    def __init__(self, run_id: str) -> None:
        super().__init__(run_id)
        self.run_id = run_id


@dataclass(frozen=True)
class SyncResult:
    run_id: str
    status: SyncRunStatus
    records_read: int
    records_created: int
    records_updated: int
    records_deactivated: int
    records_failed: int


class _SyncExecutionLock:
    """Use a process lock for SQLite/tests and a MySQL advisory lock in production."""

    _local_lock = threading.Lock()
    _name = "remote_ops:feishu_hospital_sync"

    def __init__(self, session: Session) -> None:
        self._session = session
        self._mysql_lock = False
        self._local_acquired = False

    def acquire(self) -> bool:
        if not self._local_lock.acquire(blocking=False):
            return False
        self._local_acquired = True
        try:
            if self._session.get_bind().dialect.name == "mysql":
                result = self._session.execute(
                    select(text("GET_LOCK(:lock_name, 0)")),
                    {"lock_name": self._name},
                ).scalar()
                if result != 1:
                    self.release()
                    return False
                self._mysql_lock = True
            return True
        except Exception:
            self.release()
            return False

    def release(self) -> None:
        try:
            if self._mysql_lock:
                self._session.execute(
                    select(text("RELEASE_LOCK(:lock_name)")),
                    {"lock_name": self._name},
                )
                self._session.commit()
        finally:
            self._mysql_lock = False
            if self._local_acquired:
                self._local_acquired = False
                self._local_lock.release()


class FeishuHospitalSyncService:
    provider_name = "feishu_base"

    def __init__(
        self,
        session: Session,
        provider: FeishuBaseProvider,
        *,
        settings: Settings | None = None,
    ) -> None:
        self.session = session
        self.provider = provider
        self.settings = settings or get_settings()
        self.mapping = FeishuHospitalFieldMapping.from_settings(self.settings)
        self._region_option_labels: dict[str, str] | None = None
        self._region_field_metadata: FeishuBaseFieldMetadata | None = None
        self._region_field_metadata_loaded = False

    def sync(self, *, trigger: str = "manual", actor_user_id: Any = None) -> SyncResult:
        lock = _SyncExecutionLock(self.session)
        if not lock.acquire():
            raise SyncAlreadyRunning()
        run: SyncRun | None = None
        try:
            active_run = self.session.scalar(
                select(SyncRun.id).where(SyncRun.status == SyncRunStatus.RUNNING).limit(1)
            )
            if active_run is not None:
                raise SyncAlreadyRunning()
            run = SyncRun(
                provider=self.provider_name, trigger=trigger, status=SyncRunStatus.RUNNING
            )
            self.session.add(run)
            self.session.commit()
            try:
                records = self._read_all_pages(run)
            except FeishuBaseProviderError as exc:
                self._finish_source_unavailable(run, exc.reason, actor_user_id)
                raise SyncSourceUnavailable(str(run.id)) from exc

            seen_external_ids: set[str] = set()
            for record in records:
                try:
                    mapped = self._map_record(record)
                    if mapped["external_hospital_id"] in seen_external_ids:
                        raise _RecordError("DUPLICATE_EXTERNAL_HOSPITAL_ID", "external_hospital_id")
                    seen_external_ids.add(mapped["external_hospital_id"])
                    with self.session.begin_nested():
                        created, deactivated = self._upsert_hospital(mapped)
                    if created:
                        run.records_created += 1
                    else:
                        run.records_updated += 1
                    if deactivated:
                        run.records_deactivated += 1
                except _RecordError as exc:
                    run.records_failed += 1
                    self._record_error(run, record, exc.code, exc.field_name, exc.message)
                except SQLAlchemyError:
                    run.records_failed += 1
                    self._record_error(
                        run, record, "HOSPITAL_WRITE_FAILED", None, "Hospital write failed"
                    )

            self._deactivate_missing(run, seen_external_ids)
            run.status = SyncRunStatus.PARTIAL if run.records_failed else SyncRunStatus.SUCCEEDED
            run.finished_at = utcnow()
            run.last_page_token = None
            self._audit(run, actor_user_id, result=run.status.value)
            self.session.commit()
            return self._result(run)
        except (SyncAlreadyRunning, SyncSourceUnavailable):
            raise
        except Exception as exc:
            if run is not None:
                self._finish_failed(run, actor_user_id, _sync_failure_code(exc))
            raise
        finally:
            lock.release()

    def _read_all_pages(self, run: SyncRun) -> list[FeishuBaseRecord]:
        records: list[FeishuBaseRecord] = []
        page_token: str | None = None
        while True:
            page = self.provider.list_records(page_token)
            records.extend(page.records)
            run.records_read += len(page.records)
            run.last_page_token = page.page_token
            self.session.commit()
            if not page.has_more:
                return records
            if not page.page_token or page.page_token == page_token:
                raise FeishuBaseProviderError("invalid_provider_page_token")
            page_token = page.page_token

    def _map_record(self, record: FeishuBaseRecord) -> dict[str, Any]:
        record_id = _text(record.fields.get(self.mapping.record_id)) or record.record_id.strip()
        external_id = _text(record.fields.get(self.mapping.external_hospital_id))
        name = _text(record.fields.get(self.mapping.name))
        raw_region = record.fields.get(self.mapping.region)
        region_metadata = self._region_metadata_for(raw_region)
        region = _region_display_text(
            raw_region,
            option_labels=self._region_labels_for(raw_region, metadata=region_metadata),
            field_metadata=region_metadata,
        )
        source_status = (_text(record.fields.get(self.mapping.source_status)) or "ACTIVE").upper()
        raw_updated_at = record.fields.get(self.mapping.source_updated_at)
        source_updated_at = _parse_source_datetime(raw_updated_at)
        if not record_id:
            raise _RecordError("RECORD_ID_REQUIRED", "record_id")
        if not external_id:
            raise _RecordError("EXTERNAL_HOSPITAL_ID_REQUIRED", "external_hospital_id")
        if not name:
            raise _RecordError("HOSPITAL_NAME_REQUIRED", "name")
        if len(record_id) > 128:
            raise _RecordError("RECORD_ID_TOO_LONG", "record_id")
        if len(external_id) > 128:
            raise _RecordError("EXTERNAL_HOSPITAL_ID_TOO_LONG", "external_hospital_id")
        if len(name) > 255:
            raise _RecordError("HOSPITAL_NAME_TOO_LONG", "name")
        if len(region or "") > 128:
            raise _RecordError("REGION_TOO_LONG", "region")
        return {
            "record_id": record_id,
            "external_hospital_id": external_id,
            "name": name,
            "region": region,
            "source_status": source_status[:32],
            "enabled": _status_enabled(source_status),
            "source_updated_at": source_updated_at,
        }

    def _region_metadata_for(self, value: Any) -> FeishuBaseFieldMetadata | None:
        """Load metadata only when the record needs an opaque-value decision."""

        if not _region_value_needs_metadata(value):
            return None
        if self._region_field_metadata_loaded:
            return self._region_field_metadata
        loader = getattr(self.provider, "list_field_metadata", None)
        if not callable(loader):
            self._region_field_metadata_loaded = True
            return None
        try:
            metadata = loader(self.mapping.region)
        except FeishuBaseProviderError as exc:
            raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region") from exc
        if metadata is not None and not isinstance(metadata, FeishuBaseFieldMetadata):
            raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region")
        self._region_field_metadata = metadata
        self._region_field_metadata_loaded = True
        return metadata

    def _region_labels_for(
        self,
        value: Any,
        *,
        metadata: FeishuBaseFieldMetadata | None = None,
    ) -> dict[str, str]:
        if not _contains_region_option_id(value):
            return {}
        if self._region_option_labels is not None:
            return self._region_option_labels
        if metadata is not None:
            if metadata.is_option or metadata.is_lookup:
                self._region_option_labels = dict(metadata.option_labels)
            else:
                self._region_option_labels = {}
            return self._region_option_labels
        loader = getattr(self.provider, "list_field_options", None)
        if not callable(loader):
            self._region_option_labels = {}
            return self._region_option_labels
        try:
            labels = loader(self.mapping.region)
        except FeishuBaseProviderError as exc:
            raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region") from exc
        if not isinstance(labels, dict):
            raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region")
        self._region_option_labels = {
            option_id: label.strip()
            for option_id, label in labels.items()
            if isinstance(option_id, str) and isinstance(label, str) and label.strip()
        }
        return self._region_option_labels

    def _upsert_hospital(self, mapped: dict[str, Any]) -> tuple[bool, bool]:
        existing = self.session.scalar(
            select(Hospital)
            .where(Hospital.external_hospital_id == mapped["external_hospital_id"])
            .with_for_update()
        )
        by_record = self.session.scalar(
            select(Hospital)
            .where(Hospital.feishu_record_id == mapped["record_id"])
            .with_for_update()
        )
        if by_record is not None and (existing is None or by_record.id != existing.id):
            raise _RecordError("FEISHU_RECORD_ID_CONFLICT", "record_id")
        now = utcnow()
        if existing is None:
            existing = Hospital(
                external_hospital_id=mapped["external_hospital_id"],
                feishu_record_id=mapped["record_id"],
                name=mapped["name"],
                region=mapped["region"],
                source_status=mapped["source_status"],
                enabled=mapped["enabled"],
                source_updated_at=mapped["source_updated_at"],
                last_synced_at=now,
            )
            self.session.add(existing)
            self.session.flush()
            return True, False
        was_enabled = existing.enabled
        existing.feishu_record_id = mapped["record_id"]
        existing.name = mapped["name"]
        existing.region = mapped["region"]
        existing.source_status = mapped["source_status"]
        existing.enabled = mapped["enabled"]
        existing.source_updated_at = mapped["source_updated_at"]
        existing.last_synced_at = now
        self.session.flush()
        return False, was_enabled and not existing.enabled

    def _deactivate_missing(self, run: SyncRun, seen_external_ids: set[str]) -> None:
        query = select(Hospital).where(Hospital.enabled.is_(True))
        if seen_external_ids:
            query = query.where(Hospital.external_hospital_id.not_in(seen_external_ids))
        missing = self.session.scalars(query).all()
        for hospital in missing:
            hospital.enabled = False
            hospital.source_status = "MISSING"
            hospital.last_synced_at = utcnow()
            run.records_deactivated += 1

    def _record_error(
        self,
        run: SyncRun,
        record: FeishuBaseRecord,
        code: str,
        field_name: str | None,
        message: str,
    ) -> None:
        self.session.add(
            SyncError(
                sync_run_id=run.id,
                feishu_record_id=record.record_id[:128] if record.record_id else None,
                field_name=field_name,
                error_code=code,
                message=message[:255],
            )
        )

    def _finish_source_unavailable(self, run: SyncRun, reason: str, actor_user_id: Any) -> None:
        self.session.rollback()
        stored_run = self.session.get(SyncRun, run.id)
        if stored_run is None:
            raise RuntimeError("sync run disappeared")
        run = stored_run
        run.status = SyncRunStatus.SOURCE_UNAVAILABLE
        run.error_code = "SYNC_SOURCE_UNAVAILABLE"
        run.finished_at = utcnow()
        self.session.add(
            SyncError(
                sync_run_id=run.id,
                error_code="SYNC_SOURCE_UNAVAILABLE",
                message="Feishu source unavailable",
            )
        )
        self._audit(
            run, actor_user_id, result=SyncRunStatus.SOURCE_UNAVAILABLE.value, reason=reason
        )
        self.session.commit()

    def _finish_failed(self, run: SyncRun, actor_user_id: Any, error_code: str) -> None:
        """Persist a terminal failed run in a fresh transaction after rollback."""

        try:
            self.session.rollback()
            run_id = getattr(run, "id", None) or uuid.uuid4()
            stored_run = self.session.get(SyncRun, run_id)
            if stored_run is None:
                stored_run = SyncRun(
                    id=run_id,
                    provider=self.provider_name,
                    trigger=run.trigger,
                    started_at=getattr(run, "started_at", None) or utcnow(),
                    status=SyncRunStatus.FAILED,
                )
                self.session.add(stored_run)
            stored_run.status = SyncRunStatus.FAILED
            stored_run.error_code = error_code
            stored_run.finished_at = utcnow()
            self.session.add(
                SyncError(
                    sync_run_id=stored_run.id,
                    error_code=error_code,
                    message="Sync failed before completion",
                )
            )
            self._audit(stored_run, actor_user_id, result=SyncRunStatus.FAILED.value)
            self.session.commit()
        except Exception:
            self.session.rollback()
            logger.error("unable to persist failed Feishu sync state")

    def _audit(
        self,
        run: SyncRun,
        actor_user_id: Any,
        *,
        result: str,
        reason: str | None = None,
    ) -> None:
        summary: dict[str, Any] = {
            "provider": self.provider_name,
            "trigger": run.trigger,
            "records_read": run.records_read,
            "records_created": run.records_created,
            "records_updated": run.records_updated,
            "records_deactivated": run.records_deactivated,
            "records_failed": run.records_failed,
        }
        if reason:
            summary["reason"] = reason
        self.session.add(
            AuditLog(
                actor_user_id=actor_user_id,
                action="FEISHU_HOSPITAL_SYNC",
                object_type="SYNC_RUN",
                object_id=run.id,
                result=result,
                change_summary=summary,
            )
        )

    @staticmethod
    def _result(run: SyncRun) -> SyncResult:
        return SyncResult(
            run_id=str(run.id),
            status=run.status,
            records_read=run.records_read,
            records_created=run.records_created,
            records_updated=run.records_updated,
            records_deactivated=run.records_deactivated,
            records_failed=run.records_failed,
        )


class _RecordError(Exception):
    def __init__(
        self, code: str, field_name: str | None, message: str = "Invalid source record"
    ) -> None:
        super().__init__(message)
        self.code = code
        self.field_name = field_name
        self.message = message


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        for key in ("text", "name", "value"):
            if key in value:
                return _text(value[key])
        return None
    if isinstance(value, list):
        values = [_text(item) for item in value]
        joined = ", ".join(item for item in values if item)
        return joined or None
    return None


# Feishu option IDs are opaque values that commonly begin with ``opt`` and
# may not contain a separator (for example ``optBIgIvBA``).  Keep the
# historical human-facing ``option-*`` shape out of this detector so ordinary
# text is not sent through the metadata lookup path.
_REGION_OPTION_ID = re.compile(r"^opt(?!ion)[A-Za-z0-9_-]+$")
_REGION_RECORD_ID = re.compile(r"^rec[A-Za-z0-9_-]+$")


def _contains_region_option_id(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_REGION_OPTION_ID.fullmatch(value.strip()))
    if isinstance(value, list):
        return any(_contains_region_option_id(item) for item in value)
    if isinstance(value, dict):
        return any(
            _contains_region_option_id(value.get(key))
            for key in ("id", "value", "text", "name")
            if key in value
        )
    return False


def _region_value_needs_metadata(value: Any) -> bool:
    """Identify lookup/opaque values without inspecting or logging their contents."""

    if isinstance(value, str):
        text = value.strip()
        return bool(_REGION_OPTION_ID.fullmatch(text) or _REGION_RECORD_ID.fullmatch(text))
    if isinstance(value, list):
        return any(_region_value_needs_metadata(item) for item in value)
    if isinstance(value, dict):
        field_type = value.get("type")
        ui_type = value.get("ui_type")
        if (
            field_type == 19
            or (
                isinstance(field_type, str) and field_type.strip().lower() in {"lookup", "查找引用"}
            )
            or (isinstance(ui_type, str) and ui_type.strip().lower() == "lookup")
        ):
            if "value" in value:
                return _region_value_needs_metadata(value.get("value"))
            return any(
                _region_value_needs_metadata(value.get(key))
                for key in ("id", "text", "name")
                if key in value
            )
        if any(key in value for key in ("id", "value", "text", "name")):
            return any(
                _region_value_needs_metadata(value.get(key))
                for key in ("id", "value", "text", "name")
                if key in value
            )
    return False


def _region_display_text(
    value: Any,
    *,
    option_labels: dict[str, str] | None = None,
    field_metadata: FeishuBaseFieldMetadata | None = None,
) -> str | None:
    """Return only Feishu's user-facing region label, never an option identifier."""

    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if _REGION_OPTION_ID.fullmatch(text):
            label = (option_labels or {}).get(text)
            if not label:
                raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region")
            return label
        if (
            field_metadata is not None
            and field_metadata.is_lookup
            and _REGION_RECORD_ID.fullmatch(text)
        ):
            raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region")
        return text
    if isinstance(value, list):
        if not value:
            return None
        labels = [
            _region_display_text(item, option_labels=option_labels, field_metadata=field_metadata)
            for item in value
        ]
        joined = ", ".join(label for label in labels if label)
        return joined or None
    if isinstance(value, dict):
        if not value:
            return None
        for key in ("text", "name"):
            if key in value:
                return _region_display_text(
                    value[key], option_labels=option_labels, field_metadata=field_metadata
                )
        nested = value.get("value")
        if isinstance(nested, (dict, list)):
            return _region_display_text(
                nested, option_labels=option_labels, field_metadata=field_metadata
            )
        if isinstance(nested, str):
            if nested.strip().lower().startswith("option-"):
                raise _RecordError("REGION_VALUE_UNSUPPORTED", "region")
            return _region_display_text(
                nested, option_labels=option_labels, field_metadata=field_metadata
            )
        option_id = value.get("id")
        if isinstance(option_id, str):
            option_id = option_id.strip()
            if _REGION_OPTION_ID.fullmatch(option_id):
                label = (option_labels or {}).get(option_id)
                if not label:
                    raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region")
                return label
            if field_metadata is not None and field_metadata.is_lookup:
                raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region")
        if (
            field_metadata is not None
            and field_metadata.is_lookup
            and value.get("type") in (1, 3, 4, 19, 20)
        ):
            raise _RecordError("REGION_OPTION_LABEL_UNAVAILABLE", "region")
    raise _RecordError("REGION_VALUE_UNSUPPORTED", "region")


def _parse_source_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        timestamp = float(value) / (1000 if value > 10_000_000_000 else 1)
        try:
            return datetime.fromtimestamp(timestamp, tz=timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError) as exc:
            raise _RecordError("SOURCE_UPDATED_AT_INVALID", "source_updated_at") from exc
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise _RecordError("SOURCE_UPDATED_AT_INVALID", "source_updated_at") from exc
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    raise _RecordError("SOURCE_UPDATED_AT_INVALID", "source_updated_at")


def _status_enabled(status: str) -> bool:
    return status not in {"DISABLED", "INACTIVE", "ARCHIVED", "DELETED", "0", "FALSE", "停用"}


def _sync_failure_code(exc: Exception) -> str:
    return "SYNC_DATABASE_ERROR" if isinstance(exc, SQLAlchemyError) else "SYNC_FAILED"


def get_sync_service(session: Session, provider: FeishuBaseProvider) -> FeishuHospitalSyncService:
    return FeishuHospitalSyncService(session, provider)


__all__ = [
    "FeishuHospitalFieldMapping",
    "FeishuHospitalSyncService",
    "SyncAlreadyRunning",
    "SyncResult",
    "SyncSourceUnavailable",
]
