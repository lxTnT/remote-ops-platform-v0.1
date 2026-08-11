from __future__ import annotations

import uuid
from collections.abc import Generator
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.sync import get_feishu_base_provider
from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    EnvironmentType,
    Hospital,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    SyncError,
    SyncRun,
    SyncRunStatus,
    User,
    UserRole,
    WorkspacePolicy,
)
from app.main import create_app
from app.sync.provider import (
    FakeFeishuBaseProvider,
    FeishuBaseFieldMetadata,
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
    with session_factory() as session, pytest.raises(SyncSourceUnavailable):
        FeishuHospitalSyncService(session, unavailable, settings=settings).sync()

    with session_factory() as session:
        hospital = session.scalar(
            select(Hospital).where(Hospital.external_hospital_id == "hospital-redacted-1")
        )
        run = session.scalar(select(SyncRun).order_by(SyncRun.started_at.desc()))
        errors = list(
            session.scalars(select(SyncError).where(SyncError.sync_run_id == run.id)).all()
        )
        assert hospital is not None and hospital.enabled is True
        assert run is not None and run.status == SyncRunStatus.SOURCE_UNAVAILABLE
        assert run.finished_at is not None
        assert errors and errors[0].error_code == "SYNC_SOURCE_UNAVAILABLE"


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


def test_unexpected_failure_is_persisted_as_failed_and_lock_is_released(
    sync_context, monkeypatch
) -> None:
    session_factory, settings = sync_context
    with session_factory() as session:
        service = FeishuHospitalSyncService(session, _provider([_record(1)]), settings=settings)

        def fail_deactivation(_run: SyncRun, _seen: set[str]) -> None:
            raise SQLAlchemyError("synthetic database failure")

        monkeypatch.setattr(service, "_deactivate_missing", fail_deactivation)
        with pytest.raises(SQLAlchemyError):
            service.sync()

    with session_factory() as session:
        run = session.scalar(select(SyncRun).order_by(SyncRun.started_at.desc()))
        assert run is not None
        errors = list(
            session.scalars(select(SyncError).where(SyncError.sync_run_id == run.id)).all()
        )
        assert run.status == SyncRunStatus.FAILED
        assert run.error_code == "SYNC_DATABASE_ERROR"
        assert run.finished_at is not None
        assert errors and errors[0].error_code == "SYNC_DATABASE_ERROR"

    with session_factory() as session:
        result = FeishuHospitalSyncService(
            session, _provider([_record(1)]), settings=settings
        ).sync()
        assert result.status == SyncRunStatus.SUCCEEDED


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


@pytest.mark.parametrize(
    ("source_region", "expected_region"),
    [
        ("测试区域", "测试区域"),
        ("optional", "optional"),
        ({"text": "测试区域"}, "测试区域"),
        ({"value": [{"text": "测试区域"}]}, "测试区域"),
        ([{"text": "测试区域"}], "测试区域"),
        (None, None),
        ([], None),
    ],
)
def test_region_sync_uses_feishu_display_text(
    sync_context, source_region: object, expected_region: str | None
) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = source_region

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, _provider([record]), settings=settings).sync()
        hospital = session.scalar(select(Hospital))

        assert result.status == SyncRunStatus.SUCCEEDED
        assert hospital is not None
        assert hospital.region == expected_region


def test_region_sync_resolves_option_id_from_feishu_field_metadata(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = "opt-region-redacted"
    provider = _provider([record])
    provider.field_options = {"region": {"opt-region-redacted": "测试区域"}}

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        hospital = session.scalar(select(Hospital))

        assert result.status == SyncRunStatus.SUCCEEDED
        assert hospital is not None
        assert hospital.region == "测试区域"


def test_region_sync_resolves_option_id_inside_lookup_value(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = {"value": "optBIgIvBA"}
    provider = _provider([record])
    provider.field_options = {"region": {"optBIgIvBA": "测试区域"}}

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        hospital = session.scalar(select(Hospital))

        assert result.status == SyncRunStatus.SUCCEEDED
        assert hospital is not None
        assert hospital.region == "测试区域"


def test_lookup_field_formula_text_is_accepted_without_persisting_raw_value(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = {
        "type": 19,
        "value": [{"text": "测试省", "type": "text"}],
    }
    provider = _provider([record])
    provider.field_metadata = {
        "region": FeishuBaseFieldMetadata(
            field_name="region", field_type=19, ui_type="Lookup", option_labels={}
        )
    }

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        hospital = session.scalar(select(Hospital))

        assert result.status == SyncRunStatus.SUCCEEDED
        assert hospital is not None
        assert hospital.region == "测试省"


def test_lookup_field_option_id_uses_metadata_mapping(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = {
        "type": 19,
        "value": [{"type": 3, "value": ["opt-region-redacted"]}],
    }
    provider = _provider([record])
    provider.field_metadata = {
        "region": FeishuBaseFieldMetadata(
            field_name="region",
            field_type=19,
            ui_type="Lookup",
            option_labels={"opt-region-redacted": "测试省"},
        )
    }

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        hospital = session.scalar(select(Hospital))

        assert result.status == SyncRunStatus.SUCCEEDED
        assert hospital is not None
        assert hospital.region == "测试省"


def test_text_field_does_not_use_option_map_for_opaque_id(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = "opt-region-redacted"
    provider = _provider([record])
    provider.field_metadata = {
        "region": FeishuBaseFieldMetadata(
            field_name="region",
            field_type=1,
            ui_type="Text",
            option_labels={"opt-region-redacted": "不应映射"},
        )
    }

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        hospital = session.scalar(select(Hospital))
        error = session.scalar(select(SyncError))

        assert result.status == SyncRunStatus.PARTIAL
        assert hospital is None
        assert error is not None
        assert error.error_code == "REGION_OPTION_LABEL_UNAVAILABLE"


def test_lookup_field_without_mapping_rejects_linked_id_without_persisting_it(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = {
        "type": 19,
        "value": [{"type": 1, "value": [{"id": "rec-redacted-linked"}]}],
    }
    provider = _provider([record])
    provider.field_metadata = {
        "region": FeishuBaseFieldMetadata(
            field_name="region", field_type=19, ui_type="Lookup", option_labels={}
        )
    }

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        hospital = session.scalar(select(Hospital))
        error = session.scalar(select(SyncError))

        assert result.status == SyncRunStatus.PARTIAL
        assert hospital is None
        assert error is not None
        assert error.error_code == "REGION_OPTION_LABEL_UNAVAILABLE"
        assert "rec-redacted-linked" not in error.message


def test_lookup_formula_linked_id_without_mapping_is_fixed_error(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    # Feishu formula/lookup responses use the referenced value type in the
    # envelope; the outer type is not necessarily 19.
    record.fields["region"] = {
        "type": 1,
        "value": [{"id": "rec-redacted-linked"}],
    }
    provider = _provider([record])
    provider.field_metadata = {
        "region": FeishuBaseFieldMetadata(
            field_name="region", field_type=19, ui_type="Lookup", option_labels={}
        )
    }

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        error = session.scalar(select(SyncError))

        assert result.status == SyncRunStatus.PARTIAL
        assert error is not None
        assert error.error_code == "REGION_OPTION_LABEL_UNAVAILABLE"


def test_lookup_linked_id_is_not_persisted_without_metadata_provider(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = {"value": "rec-redacted-linked"}

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, _provider([record]), settings=settings).sync()
        hospital = session.scalar(select(Hospital))
        error = session.scalar(select(SyncError))

        assert result.status == SyncRunStatus.PARTIAL
        assert hospital is None
        assert error is not None
        assert error.error_code == "REGION_OPTION_LABEL_UNAVAILABLE"


def test_lookup_metadata_does_not_treat_empty_lookup_property_as_options(
    monkeypatch,
) -> None:
    settings = Settings(
        database_url="sqlite://",
        feishu_app_id="app-redacted",
        feishu_app_secret="secret-redacted",
        feishu_base_app_token="base-redacted",
        feishu_base_table_id="table-redacted",
    )
    provider = HttpFeishuBaseProvider(settings)

    def fake_request(method: str, path: str, payload=None, *, authorization=None):
        del payload, authorization
        if method == "POST":
            return {"code": 0, "tenant_access_token": "token-redacted", "expire": 3600}
        assert method == "GET"
        assert "/fields?" in path
        return {
            "code": 0,
            "data": {
                "items": [
                    {
                        "field_name": "region",
                        "type": 19,
                        "ui_type": "Lookup",
                        "property": None,
                    }
                ],
                "has_more": False,
            },
        }

    monkeypatch.setattr(provider, "_request_json", fake_request)
    metadata = provider.list_field_metadata("region")
    assert metadata is not None
    assert metadata.field_type == 19
    assert metadata.ui_type == "Lookup"
    assert metadata.option_labels == {}
    assert provider.list_field_options("region") == {}


def test_region_sync_resolves_opaque_option_id_without_separator(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = "optBIgIvBA"
    provider = _provider([record])
    provider.field_options = {"region": {"optBIgIvBA": "测试区域"}}

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync()
        hospital = session.scalar(select(Hospital))

        assert result.status == SyncRunStatus.SUCCEEDED
        assert hospital is not None
        assert hospital.region == "测试区域"


def test_region_option_id_without_metadata_is_rejected_without_persisting_id(sync_context) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = "opt-region-unknown"

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, _provider([record]), settings=settings).sync()
        hospital = session.scalar(select(Hospital))
        error = session.scalar(select(SyncError))

        assert result.status == SyncRunStatus.PARTIAL
        assert hospital is None
        assert error is not None
        assert error.error_code == "REGION_OPTION_LABEL_UNAVAILABLE"
        assert "opt-region-unknown" not in error.message


def test_http_provider_reads_region_option_labels_from_field_metadata(monkeypatch) -> None:
    settings = Settings(
        database_url="sqlite://",
        feishu_app_id="app-redacted",
        feishu_app_secret="secret-redacted",
        feishu_base_app_token="base-redacted",
        feishu_base_table_id="table-redacted",
    )
    provider = HttpFeishuBaseProvider(settings)
    calls: list[tuple[str, str]] = []

    def fake_request(method: str, path: str, payload=None, *, authorization=None):
        del payload, authorization
        calls.append((method, path))
        if method == "POST":
            return {"tenant_access_token": "token-redacted", "expire": 3600}
        return {
            "code": 0,
            "data": {
                "items": [
                    {
                        "field_name": "region",
                        "type": 3,
                        "ui_type": "SingleSelect",
                        "property": {
                            "options": [{"id": "opt-region-redacted", "name": "测试区域"}]
                        },
                    }
                ],
                "has_more": False,
            },
        }

    monkeypatch.setattr(provider, "_request_json", fake_request)
    metadata = provider.list_field_metadata("region")
    assert metadata is not None
    assert metadata.is_option is True
    assert metadata.is_lookup is False
    assert provider.list_field_options("region") == {"opt-region-redacted": "测试区域"}
    assert any(method == "GET" and "/fields?" in path for method, path in calls)


@pytest.mark.parametrize(
    "source_region",
    [
        {"id": "option-redacted-not-user-visible"},
        {"value": "option-redacted-not-user-visible"},
    ],
)
def test_unknown_region_shape_records_redacted_diagnostic(
    sync_context, source_region: object
) -> None:
    session_factory, settings = sync_context
    record = _record(1)
    record.fields["region"] = source_region

    with session_factory() as session:
        result = FeishuHospitalSyncService(session, _provider([record]), settings=settings).sync()
        error = session.scalar(select(SyncError))

        assert result.status == SyncRunStatus.PARTIAL
        assert result.records_failed == 1
        assert error is not None
        assert error.error_code == "REGION_VALUE_UNSUPPORTED"
        assert error.field_name == "region"
        assert error.message == "Invalid source record"
        assert "option-redacted-not-user-visible" not in error.message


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


def test_http_provider_reports_provider_not_configured_without_secret_details() -> None:
    settings = Settings(database_url="sqlite://")
    provider = HttpFeishuBaseProvider(settings)

    with pytest.raises(FeishuBaseProviderError) as exc_info:
        provider.list_records()

    assert exc_info.value.reason == "provider_not_configured"
    assert "secret" not in str(exc_info.value).lower()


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
    assert response.json()["run"]["started_at"].endswith("Z")
    assert "脱敏医院-1" not in response.text


def test_exact_sync_run_lookup_is_admin_only_and_does_not_return_hospital_records(
    sync_context,
) -> None:
    session_factory, _settings = sync_context
    admin = User(
        id=uuid.uuid4(), feishu_user_id="ou-redacted-admin", name="脱敏管理员", role=UserRole.ADMIN
    )
    run = SyncRun(
        id=uuid.uuid4(),
        provider="feishu_base",
        trigger="controlled_manual",
        status=SyncRunStatus.SUCCEEDED,
        records_read=1,
        records_created=1,
    )
    with session_factory() as session:
        session.add(run)
        session.commit()

    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[require_admin] = lambda: admin
    with TestClient(application) as client:
        response = client.get(f"/api/v1/sync/runs/{run.id}")

    assert response.status_code == 200
    assert response.json()["id"] == str(run.id)
    assert response.json()["trigger"] == "controlled_manual"
    assert response.json()["started_at"].endswith("Z")
    assert "hospital" not in response.text.lower()


def test_hospital_directory_visibility_and_derived_remote_status(sync_context) -> None:
    session_factory, _settings = sync_context
    with session_factory() as session:
        unconfigured = Hospital(
            external_hospital_id="hospital-redacted-unconfigured",
            feishu_record_id="rec-redacted-unconfigured",
            name="脱敏医院-未配置",
            source_status="ACTIVE",
        )
        configuring = Hospital(
            external_hospital_id="hospital-redacted-configuring",
            feishu_record_id="rec-redacted-configuring",
            name="脱敏医院-配置中",
            source_status="ACTIVE",
        )
        enabled = Hospital(
            external_hospital_id="hospital-redacted-enabled",
            feishu_record_id="rec-redacted-enabled",
            name="脱敏医院-已启用",
            source_status="ACTIVE",
            region="测试区域",
        )
        paused = Hospital(
            external_hospital_id="hospital-redacted-paused",
            feishu_record_id="rec-redacted-paused",
            name="脱敏医院-已暂停",
            source_status="ACTIVE",
        )
        mixed = Hospital(
            external_hospital_id="hospital-redacted-mixed",
            feishu_record_id="rec-redacted-mixed",
            name="脱敏医院-多环境",
            source_status="ACTIVE",
            region="测试区域",
        )
        session.add_all([unconfigured, configuring, enabled, paused, mixed])
        session.flush()
        session.add_all(
            [
                RemoteEnvironment(
                    hospital_id=configuring.id,
                    name="脱敏环境-配置中",
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.CONFIGURING,
                ),
                RemoteEnvironment(
                    hospital_id=enabled.id,
                    name="脱敏环境-启用",
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.ENABLED,
                ),
                RemoteEnvironment(
                    hospital_id=paused.id,
                    name="脱敏环境-维护",
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.MAINTENANCE,
                ),
                RemoteEnvironment(
                    hospital_id=mixed.id,
                    name="脱敏环境-维护",
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.MAINTENANCE,
                ),
                RemoteEnvironment(
                    hospital_id=mixed.id,
                    name="脱敏环境-启用",
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=RemoteEnvironmentStatus.ENABLED,
                ),
            ]
        )
        session.commit()

    ordinary = User(
        id=uuid.uuid4(),
        feishu_user_id="ou-redacted-operator",
        name="脱敏运维",
        role=UserRole.OPERATOR,
    )
    admin = User(
        id=uuid.uuid4(),
        feishu_user_id="ou-redacted-admin-directory",
        name="脱敏管理员",
        role=UserRole.ADMIN,
    )
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_current_user] = lambda: ordinary
    with TestClient(application) as client:
        ordinary_response = client.get("/api/v1/hospitals")
        assert ordinary_response.status_code == 200
        ordinary_page = ordinary_response.json()
        ordinary_items = ordinary_page["items"]
        assert ordinary_page["total"] == 2
        assert {item["name"] for item in ordinary_items} == {"脱敏医院-已启用", "脱敏医院-多环境"}
        assert {item["remote_status"] for item in ordinary_items} == {"ENABLED"}
        hidden_detail = client.get(f"/api/v1/hospitals/{unconfigured.id}")
        assert hidden_detail.status_code == 404

        application.dependency_overrides[get_current_user] = lambda: admin
        all_response = client.get("/api/v1/hospitals")
        assert all_response.status_code == 200
        all_items = all_response.json()["items"]
        assert {item["name"] for item in all_items} == {
            "脱敏医院-未配置",
            "脱敏医院-配置中",
            "脱敏医院-已启用",
            "脱敏医院-已暂停",
            "脱敏医院-多环境",
        }
        status_by_name = {item["name"]: item["remote_status"] for item in all_items}
        assert status_by_name == {
            "脱敏医院-未配置": "UNCONFIGURED",
            "脱敏医院-配置中": "CONFIGURING",
            "脱敏医院-已启用": "ENABLED",
            "脱敏医院-已暂停": "PAUSED",
            "脱敏医院-多环境": "ENABLED",
        }
        visible_detail = client.get(f"/api/v1/hospitals/{unconfigured.id}")
        assert visible_detail.status_code == 200
        assert visible_detail.json()["remote_status"] == "UNCONFIGURED"
        for status, expected_name in (
            ("UNCONFIGURED", "脱敏医院-未配置"),
            ("CONFIGURING", "脱敏医院-配置中"),
            ("ENABLED", "脱敏医院-已启用"),
            ("PAUSED", "脱敏医院-已暂停"),
        ):
            filtered = client.get("/api/v1/hospitals", params={"remote_status": status})
            assert filtered.status_code == 200
            assert {item["name"] for item in filtered.json()["items"]} == {expected_name} | (
                {"脱敏医院-多环境"} if status == "ENABLED" else set()
            )
        region_filtered = client.get("/api/v1/hospitals", params={"region": "测试区域"})
        assert region_filtered.status_code == 200
        assert region_filtered.json()["total"] == 2
        assert {item["name"] for item in region_filtered.json()["items"]} == {
            "脱敏医院-已启用",
            "脱敏医院-多环境",
        }

    assert "remote_enabled" not in Hospital.__table__.columns
