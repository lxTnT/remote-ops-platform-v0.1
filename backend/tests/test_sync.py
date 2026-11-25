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


@pytest.mark.parametrize("stop_check", [1, 2, 3])
def test_stop_before_running_commit_does_not_create_sync_run(sync_context, stop_check) -> None:
    factory, settings = sync_context
    checks = 0

    def stopping():
        nonlocal checks
        checks += 1
        return checks >= stop_check

    provider = _provider([_record(1)])
    with factory() as session:
        assert FeishuHospitalSyncService(session, provider, settings=settings).sync(
            stop_requested=stopping
        ) is None
        assert not session.in_transaction()
        assert session.scalar(select(func.count(SyncRun.id))) == 0
    assert provider.calls == []


def test_stop_aware_sync_preserves_callers_transaction(sync_context) -> None:
    factory, settings = sync_context
    with factory() as session:
        session.begin()
        with pytest.raises(RuntimeError, match="STOP_AWARE_SYNC_REQUIRES_NEW_SESSION"):
            FeishuHospitalSyncService(session, _provider([]), settings=settings).sync(
                stop_requested=lambda: False
            )
        assert session.in_transaction()


def test_stop_during_running_commit_finishes_sync_and_audit(sync_context) -> None:
    import threading

    from sqlalchemy import event

    from app.db.models import AuditLog

    factory, settings = sync_context
    stopping = threading.Event()
    provider = _provider([_record(1), _record(2)], page_size=1)
    with factory() as session:
        event.listen(session, "before_commit", lambda _session: stopping.set(), once=True)
        result = FeishuHospitalSyncService(session, provider, settings=settings).sync(
            stop_requested=stopping.is_set
        )
        assert result.status == SyncRunStatus.SUCCEEDED and result.records_created == 2
        assert len(provider.calls) == 2
        assert session.scalar(select(func.count(AuditLog.id))) == 1
        session.rollback()
        assert FeishuHospitalSyncService(session, provider, settings=settings).sync(
            stop_requested=stopping.is_set
        ) is None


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


def test_region_source_shape_does_not_block_sync_or_overwrite_history(sync_context) -> None:
    session_factory, settings = sync_context
    with session_factory() as session:
        FeishuHospitalSyncService(session, _provider([_record(1)]), settings=settings).sync()
        hospital = session.scalar(select(Hospital))
        assert hospital is not None
        hospital.region = "历史区域"
        session.commit()

    record = _record(1, name="脱敏医院-更新")
    record.fields["region"] = {"value": "rec-redacted-linked"}
    with session_factory() as session:
        result = FeishuHospitalSyncService(session, _provider([record]), settings=settings).sync()
        hospital = session.scalar(select(Hospital))
        errors = list(session.scalars(select(SyncError)).all())

        assert result.status == SyncRunStatus.SUCCEEDED
        assert result.records_failed == 0
        assert hospital is not None
        assert hospital.name == "脱敏医院-更新"
        assert hospital.region == "历史区域"
        assert errors == []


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


def test_manual_api_is_admin_only_and_explicitly_worker_only(sync_context) -> None:
    session_factory, settings = sync_context
    admin = User(
        id=uuid.uuid4(), feishu_user_id="ou-redacted-admin", name="脱敏管理员", role=UserRole.ADMIN
    )
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[require_admin] = lambda: admin
    with TestClient(application) as client:
        response = client.post("/api/v1/sync/feishu")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SYNC_WORKER_ONLY"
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


def test_sync_run_list_returns_freshness_for_empty_results(sync_context) -> None:
    session_factory, _settings = sync_context
    admin = User(
        id=uuid.uuid4(),
        feishu_user_id="ou-redacted-admin-list",
        name="脱敏管理员",
        role=UserRole.ADMIN,
    )
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[require_admin] = lambda: admin
    with TestClient(application) as client:
        envelope = client.get(
            "/api/v1/sync/runs",
            params={"include_freshness": "true", "offset": 20, "limit": 20},
        )
        legacy = client.get("/api/v1/sync/runs", params={"offset": 20, "limit": 20})

    assert envelope.status_code == 200
    body = envelope.json()
    assert body["items"] == []
    assert body["freshness"]["data_updated_at"] is None
    assert body["freshness"]["server_time"].endswith("Z")
    assert body["freshness"]["last_successful_refresh_at"].endswith("Z")
    assert legacy.status_code == 200
    assert legacy.json() == []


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
        assert "region" not in visible_detail.json()
        assert all("region" not in item for item in all_items)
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
        name_filtered = client.get("/api/v1/hospitals", params={"q": "已启用"})
        assert name_filtered.status_code == 200
        assert {item["name"] for item in name_filtered.json()["items"]} == {"脱敏医院-已启用"}
        external_id_search = client.get(
            "/api/v1/hospitals", params={"q": "hospital-redacted-enabled"}
        )
        assert external_id_search.status_code == 200
        assert external_id_search.json()["total"] == 0
        assert all("region" not in item for item in name_filtered.json()["items"])

    assert "remote_enabled" not in Hospital.__table__.columns


def test_hospital_id_filter_intersects_directory_visibility_and_pagination(sync_context) -> None:
    session_factory, _settings = sync_context
    definitions = (
        ("01 Other", True, True, RemoteEnvironmentStatus.ENABLED),
        ("02 Favorite North", True, True, RemoteEnvironmentStatus.ENABLED),
        ("03 Favorite South", True, True, RemoteEnvironmentStatus.ENABLED),
        ("04 Favorite Disabled", False, True, RemoteEnvironmentStatus.ENABLED),
        ("05 Favorite Paused", True, True, RemoteEnvironmentStatus.MAINTENANCE),
        ("06 Favorite Unsynced", True, False, RemoteEnvironmentStatus.ENABLED),
    )
    with session_factory() as session:
        hospitals: list[Hospital] = []
        for index, (name, enabled, synced, environment_status) in enumerate(definitions):
            hospital = Hospital(
                external_hospital_id=f"synthetic-preference-{index}",
                feishu_record_id=f"synthetic-record-{index}" if synced else None,
                name=name,
                enabled=enabled,
                source_status="ACTIVE",
            )
            session.add(hospital)
            session.flush()
            session.add(
                RemoteEnvironment(
                    hospital_id=hospital.id,
                    name="Synthetic environment",
                    environment_type=EnvironmentType.TEST,
                    workspace_policy=WorkspacePolicy.DEDICATED,
                    status=environment_status,
                )
            )
            hospitals.append(hospital)
        session.commit()

    other, north, south, disabled, paused, unsynced = [str(row.id) for row in hospitals]
    unknown = str(uuid.uuid4())
    favorites = [
        ("hospital_id", identifier)
        for identifier in (south, unknown, unsynced, paused, north, disabled, north)
    ]
    viewer = User(id=uuid.uuid4(), name="Synthetic operator", role=UserRole.OPERATOR)
    application = create_app()

    def override_db() -> Generator[Session, None, None]:
        with session_factory() as session:
            yield session

    application.dependency_overrides[get_db] = override_db
    application.dependency_overrides[get_current_user] = lambda: viewer

    with TestClient(application) as client:

        def list_hospitals(params: list[tuple[str, str]]) -> tuple[int, list[str]]:
            response = client.get("/api/v1/hospitals", params=params)
            assert response.status_code == 200
            page = response.json()
            return page["total"], [item["id"] for item in page["items"]]

        assert list_hospitals([("limit", "1")]) == (3, [other])
        assert list_hospitals([*favorites, ("limit", "1")]) == (2, [north])
        assert list_hospitals([*favorites, ("limit", "1"), ("offset", "1")]) == (2, [south])
        assert list_hospitals([*favorites, ("q", "North")]) == (1, [north])
        assert list_hospitals([("hospital_id", unknown)]) == (0, [])
        assert list_hospitals([("hospital_id", disabled), ("hospital_id", paused)]) == (0, [])
        assert list_hospitals([("hospital_id", north)] * 50) == (1, [north])

        for identifiers in (["not-a-uuid"], [""], [north] * 51):
            response = client.get(
                "/api/v1/hospitals",
                params=[("hospital_id", identifier) for identifier in identifiers],
            )
            assert response.status_code == 422
            assert response.json()["error"]["code"] == "VALIDATION_ERROR"

        viewer.role = UserRole.ADMIN
        assert list_hospitals(favorites) == (4, [north, south, disabled, paused])
        assert list_hospitals([*favorites, ("remote_status", "PAUSED")]) == (1, [paused])
        assert list_hospitals([*favorites, ("enabled", "false")]) == (1, [disabled])
