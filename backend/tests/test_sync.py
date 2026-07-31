from __future__ import annotations

import uuid
from collections.abc import Generator
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import require_admin
from app.api.dependencies import get_db
from app.api.sync import get_feishu_base_provider
from app.core.config import Settings
from app.db.base import Base
from app.db.models import Hospital, SyncError, SyncRun, SyncRunStatus, User, UserRole
from app.main import create_app
from app.sync.provider import (
    FakeFeishuBaseProvider,
    FeishuBaseProviderError,
    FeishuBaseRecord,
    FeishuBaseRecordPage,
    HttpFeishuBaseProvider,
)
from app.sync.service import FeishuHospitalSyncService, SyncAlreadyRunning, SyncSourceUnavailable


@pytest.fixture
def sync_context() -> Generator[tuple[sessionmaker[Session], Settings], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    settings = Settings(database_url="sqlite://")
    try:
        yield session_factory, settings
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _record(index: int, *, name: str | None = None, status: str = "ACTIVE") -> FeishuBaseRecord:
    return FeishuBaseRecord(
        record_id=f"rec-redacted-{index}",
        fields={
            "external_hospital_id": f"hospital-redacted-{index}",
            "name": name or f"脱敏医院-{index}",
            "region": "测试区域",
            "source_status": status,
            "source_updated_at": 1_735_689_600_000,
        },
    )


def _provider(records: list[FeishuBaseRecord], page_size: int = 2) -> FakeFeishuBaseProvider:
    pages: list[FeishuBaseRecordPage] = []
    chunks = [records[i : i + page_size] for i in range(0, len(records), page_size)]
    for index, chunk in enumerate(chunks):
        pages.append(
            FeishuBaseRecordPage(
                chunk,
                page_token=str(index + 1) if index + 1 < len(chunks) else None,
                has_more=index + 1 < len(chunks),
            )
        )
    return FakeFeishuBaseProvider(pages)


def test_pagination_and_4000_synthetic_records(sync_context) -> None:
    session_factory, settings = sync_context
    provider = _provider([_record(index) for index in range(4000)], page_size=100)

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        assert result.status == SyncRunStatus.SUCCEEDED
        assert result.records_read == 4000
        assert result.records_created == 4000
        assert session.scalar(select(func.count(Hospital.id))) == 4000
    assert len(provider.calls) == 40
    assert all("real" not in str(page).lower() for page in provider.pages)


def test_repeated_sync_is_idempotent_and_rename_does_not_duplicate(sync_context) -> None:
    session_factory, settings = sync_context
    first_provider = _provider([_record(1, name="脱敏医院旧名")])
    with session_factory() as session:
        first = FeishuHospitalSyncService(session, first_provider, settings=settings).sync()
        assert first.records_created == 1

    second_provider = _provider([_record(1, name="脱敏医院新名")])
    with session_factory() as session:
        second = FeishuHospitalSyncService(session, second_provider, settings=settings).sync()
        hospital = session.scalar(
            select(Hospital).where(Hospital.external_hospital_id == "hospital-redacted-1")
        )
        assert second.records_created == 0
        assert second.records_updated == 1
        assert hospital is not None
        assert hospital.name == "脱敏医院新名"
        assert session.scalar(select(func.count(Hospital.id))) == 1


def test_single_bad_record_is_recorded_without_blocking_valid_records(sync_context) -> None:
    session_factory, settings = sync_context
    bad = FeishuBaseRecord("rec-redacted-bad", {"external_hospital_id": "hospital-redacted-bad"})
    provider = _provider([_record(1), bad, _record(2)])

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        errors = list(session.scalars(select(SyncError)).all())
        assert result.status == SyncRunStatus.PARTIAL
        assert result.records_read == 3
        assert result.records_created == 2
        assert result.records_failed == 1
        assert len(errors) == 1
        assert errors[0].error_code == "HOSPITAL_NAME_REQUIRED"
        assert errors[0].message == "Invalid source record"


def test_source_disabled_and_missing_hospitals_are_soft_deactivated(sync_context) -> None:
    session_factory, settings = sync_context
    with session_factory() as session:
        FeishuHospitalSyncService(
            session, _provider([_record(1), _record(2)]), settings=settings
        ).sync()

    with session_factory() as session:
        result = FeishuHospitalSyncService(
            session, _provider([_record(1, status="DISABLED")]), settings=settings
        ).sync()
        first = session.scalar(
            select(Hospital).where(Hospital.external_hospital_id == "hospital-redacted-1")
        )
        second = session.scalar(
            select(Hospital).where(Hospital.external_hospital_id == "hospital-redacted-2")
        )
        assert result.records_deactivated == 2
        assert first is not None and first.enabled is False
        assert second is not None and second.enabled is False and second.source_status == "MISSING"


def test_source_unavailable_keeps_last_successful_cache(sync_context) -> None:
    session_factory, settings = sync_context
    with session_factory() as session:
        FeishuHospitalSyncService(session, _provider([_record(1)]), settings=settings).sync()

    unavailable = FakeFeishuBaseProvider([], error=FeishuBaseProviderError("provider_unavailable"))
    with session_factory() as session:
        with pytest.raises(SyncSourceUnavailable):
            FeishuHospitalSyncService(session, unavailable, settings=settings).sync()
        hospital = session.scalar(
            select(Hospital).where(Hospital.external_hospital_id == "hospital-redacted-1")
        )
        run = session.scalar(select(SyncRun).order_by(SyncRun.started_at.desc()))
        assert hospital is not None and hospital.enabled is True
        assert run is not None and run.status == SyncRunStatus.SOURCE_UNAVAILABLE


def test_duplicate_trigger_is_rejected_without_creating_a_bad_run(sync_context) -> None:
    session_factory, settings = sync_context
    with session_factory() as session:
        session.add(
            SyncRun(
                id=uuid.uuid4(),
                provider="feishu_base",
                trigger="manual",
                status=SyncRunStatus.RUNNING,
            )
        )
        session.commit()
        with pytest.raises(SyncAlreadyRunning):
            FeishuHospitalSyncService(session, _provider([_record(1)]), settings=settings).sync()
        assert session.scalar(select(func.count(SyncRun.id))) == 1


def test_configured_field_mapping_is_used(sync_context) -> None:
    session_factory, _settings = sync_context
    settings = Settings(
        database_url="sqlite://",
        feishu_base_field_mapping={
            "record_id": "编号",
            "external_hospital_id": "业务编号",
            "name": "名称",
            "region": "片区",
            "source_status": "状态",
            "source_updated_at": "修改时间",
        },
    )
    provider = FakeFeishuBaseProvider(
        [
            FeishuBaseRecordPage(
                [
                    FeishuBaseRecord(
                        "record-meta-redacted",
                        {
                            "编号": "record-redacted-1",
                            "业务编号": "hospital-redacted-1",
                            "名称": "脱敏医院-映射",
                            "片区": "测试区域",
                            "状态": "ACTIVE",
                            "修改时间": "2026-07-31T00:00:00Z",
                        },
                    )
                ]
            )
        ]
    )
    with session_factory() as session:
        FeishuHospitalSyncService(session, provider, settings=settings).sync()
        hospital = session.scalar(select(Hospital))
        assert hospital is not None
        assert hospital.feishu_record_id == "record-redacted-1"
        assert hospital.name == "脱敏医院-映射"


def test_http_provider_retries_transport_failure_without_logging_secrets(monkeypatch) -> None:
    settings = Settings(
        database_url="sqlite://",
        feishu_app_id="app-redacted",
        feishu_app_secret="secret-redacted",
        feishu_base_app_token="base-redacted",
        feishu_base_table_id="table-redacted",
        feishu_sync_timeout_seconds=3.5,
        feishu_sync_max_retries=1,
    )
    provider = HttpFeishuBaseProvider(settings)
    calls: list[float] = []

    class Response:
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"code": 0, "data": {}}'

    def fake_urlopen(_request: object, timeout: float) -> Response:
        calls.append(timeout)
        if len(calls) == 1:
            raise URLError("synthetic transport failure")
        return Response()

    monkeypatch.setattr("app.sync.provider.urlopen", fake_urlopen)
    assert provider._request_json("GET", "/safe-test") == {"code": 0, "data": {}}
    assert calls == [3.5, 3.5]


def test_manual_api_is_admin_only_and_returns_run(sync_context) -> None:
    session_factory, settings = sync_context
    provider = _provider([_record(1)])
    admin = User(
        id=uuid.uuid4(), feishu_user_id="ou-redacted-admin", name="脱敏管理员", role=UserRole.ADMIN
    )
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[require_admin] = lambda: admin
    application.dependency_overrides[get_feishu_base_provider] = lambda: provider
    with TestClient(application) as client:
        response = client.post("/api/v1/sync/feishu")
    assert response.status_code == 200
    assert response.json()["run"]["records_created"] == 1
    assert "脱敏医院-1" not in response.text
