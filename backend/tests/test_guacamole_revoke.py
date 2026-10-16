from __future__ import annotations

import json
import logging
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.db.models import GuacamoleRevokeOutbox, utcnow
from app.guacamole.provider import FakeGuacamoleProvider, GuacamoleFailureReason
from app.tasks import guacamole_revoke as revoke_worker
from app.tasks.guacamole_revoke import DEAD_LETTER, RETRYABLE, SUCCEEDED, run_revoke_once

_REVOKE_REASONS = json.loads(
    (Path(__file__).parents[2] / "gateway" / "contracts" / "revoke-reasons.json").read_text(
        encoding="utf-8"
    )
)["reasons"]


@pytest.fixture
def revoke_db(tmp_path: Path) -> Generator[sessionmaker[Session], None, None]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'revoke.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _settings() -> Settings:
    return Settings(database_url=SecretStr("sqlite:///ignored"), guacamole_revoke_retry_seconds=1)


def _enqueue(factory: sessionmaker[Session], *, reason: str, reference: str) -> None:
    with factory() as session:
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=uuid4(),
                launch_reference=reference,
                reason=reason,
                next_attempt_at=utcnow(),
            )
        )
        session.commit()


@pytest.mark.parametrize("reason", _REVOKE_REASONS)
def test_worker_delivers_all_contract_revoke_reasons(revoke_db, reason: str) -> None:
    reference = f"remote-launch:{uuid4()}"
    _enqueue(revoke_db, reason=reason, reference=reference)

    with revoke_db() as session:
        run_revoke_once(session, FakeGuacamoleProvider(), settings=_settings())

    with revoke_db() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.launch_reference == reference)
        )
        assert row is not None
        assert row.reason == reason
        assert row.status == SUCCEEDED


@pytest.mark.parametrize("stop_check", [1, 2, 3])
def test_stop_before_durable_claim_leaves_revoke_ready(revoke_db, stop_check) -> None:
    reference = f"remote-launch:{uuid4()}"
    _enqueue(revoke_db, reason="LEASE_RELEASED", reference=reference)
    checks = 0

    def stopping():
        nonlocal checks
        checks += 1
        return checks >= stop_check

    with revoke_db() as session:
        assert run_revoke_once(
            session, FakeGuacamoleProvider(), settings=_settings(), stop_requested=stopping
        ) is None
        assert not session.in_transaction()
    with revoke_db() as session:
        row = session.scalar(select(GuacamoleRevokeOutbox))
        assert row.status == "READY" and row.attempts == 0 and row.lease_owner is None


@pytest.mark.parametrize("during_commit", [False, True])
def test_stop_after_claim_finishes_revoke_and_leaves_next_ready(revoke_db, during_commit) -> None:
    import threading

    from sqlalchemy import event

    stopping = threading.Event()
    for _ in range(2):
        _enqueue(revoke_db, reason="LEASE_RELEASED", reference=f"remote-launch:{uuid4()}")

    class Provider(FakeGuacamoleProvider):
        def revoke(self, **kwargs):
            stopping.set()
            return super().revoke(**kwargs)

    with revoke_db() as session:
        if during_commit:
            event.listen(session, "before_commit", lambda _session: stopping.set(), once=True)
        assert run_revoke_once(
            session, Provider(), settings=_settings(), stop_requested=stopping.is_set
        ) is not None
        assert run_revoke_once(
            session, Provider(), settings=_settings(), stop_requested=stopping.is_set
        ) is None
    with revoke_db() as session:
        rows = list(session.scalars(select(GuacamoleRevokeOutbox)))
        assert sorted(row.status for row in rows) == ["READY", "SUCCEEDED"]
        assert all(row.lease_owner is None for row in rows)


def test_worker_uses_claim_snapshot_when_session_expires_on_commit(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{(tmp_path / 'revoke-expiring.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session)
    reference = f"remote-launch:{uuid4()}"
    with factory() as session:
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=uuid4(),
                launch_reference=reference,
                reason="FORCE_RELEASED",
                next_attempt_at=utcnow(),
            )
        )
        session.commit()

    with factory() as session:
        run_revoke_once(session, FakeGuacamoleProvider(), settings=_settings())

    with factory() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.launch_reference == reference)
        )
        assert row is not None
        assert row.status == SUCCEEDED
    engine.dispose()


def test_worker_logs_claim_and_delivery_without_sensitive_identifiers(revoke_db, caplog) -> None:
    caplog.set_level(logging.INFO)
    reference = f"remote-launch:{uuid4()}"
    _enqueue(revoke_db, reason="LEASE_RELEASED", reference=reference)

    with revoke_db() as session:
        run_revoke_once(session, FakeGuacamoleProvider(), settings=_settings())

    assert "GUACAMOLE_REVOKE_CLAIMED" in caplog.text
    assert "GUACAMOLE_REVOKE_DELIVERED" in caplog.text
    assert reference not in caplog.text


def test_worker_dead_letters_permanent_provider_failure(revoke_db) -> None:
    reference = f"remote-launch:{uuid4()}"
    _enqueue(revoke_db, reason="LEASE_RELEASED", reference=reference)
    provider = FakeGuacamoleProvider(failures={reference: GuacamoleFailureReason.CONFLICT})

    with revoke_db() as session:
        run_revoke_once(session, provider, settings=_settings())

    with revoke_db() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.launch_reference == reference)
        )
        assert row is not None
        assert row.status == DEAD_LETTER
        assert row.last_error_code == "GUACAMOLE_REVOKE_PERMANENT_FAILURE"


def test_worker_retries_network_provider_failure(revoke_db) -> None:
    reference = f"remote-launch:{uuid4()}"
    _enqueue(revoke_db, reason="LEASE_EXPIRED", reference=reference)
    provider = FakeGuacamoleProvider(failures={reference: GuacamoleFailureReason.UNAVAILABLE})

    with revoke_db() as session:
        run_revoke_once(session, provider, settings=_settings())

    with revoke_db() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.launch_reference == reference)
        )
        assert row is not None
        assert row.status == RETRYABLE
        assert row.next_attempt_at >= utcnow() - timedelta(seconds=1)


def test_worker_exposes_fixed_retry_exhausted_alert(revoke_db) -> None:
    reference = f"remote-launch:{uuid4()}"
    _enqueue(revoke_db, reason="FORCE_RELEASED", reference=reference)
    provider = FakeGuacamoleProvider(failures={reference: GuacamoleFailureReason.UNAVAILABLE})
    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        guacamole_revoke_retry_seconds=1,
        guacamole_revoke_max_attempts=1,
    )

    with revoke_db() as session:
        run_revoke_once(session, provider, settings=settings)

    with revoke_db() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.launch_reference == reference)
        )
        assert row is not None
        assert row.status == DEAD_LETTER
        assert row.last_error_code == "GUACAMOLE_REVOKE_RETRY_EXHAUSTED"


def test_worker_restart_reclaims_stale_inflight_once(revoke_db) -> None:
    reference = f"remote-launch:{uuid4()}"
    _enqueue(revoke_db, reason="FORCE_RELEASED", reference=reference)
    with revoke_db() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.launch_reference == reference)
        )
        assert row is not None
        row.status = "IN_FLIGHT"
        row.lease_owner = "stale-worker-redacted"
        row.lease_expires_at = utcnow() - timedelta(seconds=1)
        session.commit()

    provider = FakeGuacamoleProvider()
    with revoke_db() as session:
        delivered = run_revoke_once(session, provider, settings=_settings())
    with revoke_db() as session:
        replay = run_revoke_once(session, provider, settings=_settings())

    assert delivered is not None
    assert replay is None
    with revoke_db() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.launch_reference == reference)
        )
        assert row is not None
        assert row.status == SUCCEEDED
        assert row.attempts == 1


def test_worker_can_process_new_revoke_after_two_empty_iterations(revoke_db) -> None:
    settings = _settings()
    reference = f"remote-launch:{uuid4()}"
    with revoke_db() as session:
        assert run_revoke_once(session, FakeGuacamoleProvider(), settings=settings) is None
        assert run_revoke_once(session, FakeGuacamoleProvider(), settings=settings) is None
        session.add(
            GuacamoleRevokeOutbox(
                lease_id=uuid4(),
                launch_reference=reference,
                reason="LEASE_EXPIRED",
                next_attempt_at=utcnow(),
            )
        )
        session.commit()
        assert run_revoke_once(session, FakeGuacamoleProvider(), settings=settings) is not None

    with revoke_db() as session:
        row = session.scalar(
            select(GuacamoleRevokeOutbox).where(GuacamoleRevokeOutbox.launch_reference == reference)
        )
        assert row is not None and row.status == SUCCEEDED


def test_scheduled_worker_survives_iteration_failures(monkeypatch, caplog) -> None:
    caplog.set_level(logging.ERROR)

    def fail_settings():
        raise RuntimeError("secret configuration detail")

    def stop_after_retry(_self, _seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(revoke_worker, "get_settings", fail_settings)
    monkeypatch.setattr(revoke_worker.threading.Event, "wait", stop_after_retry)
    with pytest.raises(KeyboardInterrupt):
        revoke_worker.run_scheduled_revoke_worker()
    assert "secret configuration detail" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_scheduled_worker_passes_pve_provider_to_expiry_and_revoke(monkeypatch) -> None:
    settings = Settings(
        database_url=SecretStr("sqlite:///ignored"),
        proxmox_api_base_url="https://pve.invalid/api2/json",
        proxmox_api_token=SecretStr("synthetic-secret"),
        proxmox_ca_cert_file="/run/secrets/proxmox_ca_bundle.crt",
    )
    pve_instances: list[object] = []
    seen: list[tuple[str, object, Settings, float | None]] = []

    class PveProvider:
        def __init__(self, received: Settings) -> None:
            pve_instances.append(received)

    class SessionContext:
        def __enter__(self) -> object:
            return object()

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(revoke_worker, "get_settings", lambda: settings)
    monkeypatch.setattr(revoke_worker, "configure_logging", lambda _level: None)
    monkeypatch.setattr(revoke_worker, "HttpGuacamoleGatewayProvider", lambda _settings: object())
    monkeypatch.setattr(revoke_worker, "HttpProxmoxProvider", PveProvider)
    monkeypatch.setattr(revoke_worker, "SessionLocal", lambda: SessionContext())
    monkeypatch.setattr(
        revoke_worker,
        "expire_due_leases",
        lambda _session, *, now, proxmox_provider, settings, proxmox_refresh_deadline: seen.append(
            ("expire", proxmox_provider, settings, proxmox_refresh_deadline)
        ),
    )

    def record_revoke(
        _session,
        _provider,
        *,
        settings,
        now,
        proxmox_provider,
        directory_cleaner=None,
        proxmox_refresh_deadline,
        stop_requested,
    ):
        seen.append(("revoke", proxmox_provider, settings, proxmox_refresh_deadline))

    monkeypatch.setattr(
        revoke_worker,
        "run_revoke_once",
        record_revoke,
    )

    def stop_after_iteration(_self, _seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(revoke_worker.threading.Event, "wait", stop_after_iteration)
    with pytest.raises(KeyboardInterrupt):
        revoke_worker.run_scheduled_revoke_worker()

    assert pve_instances == [settings]
    assert [kind for kind, _provider, _settings, _deadline in seen] == ["expire", "revoke"]
    assert seen[0][1] is seen[1][1]
    assert seen[0][2] is settings and seen[1][2] is settings
    assert seen[0][3] is not None and seen[0][3] == seen[1][3]


def test_worker_iteration_expires_due_leases_before_delivery(revoke_db, monkeypatch) -> None:
    calls: list[str] = []

    def fake_expire(session: Session, *, now=None, **_kwargs) -> int:
        calls.append("expire")
        return 1

    def fake_revoke(session: Session, provider, *, settings, now=None, owner=None, **_kwargs):
        calls.append("revoke")
        return None

    monkeypatch.setattr(revoke_worker, "expire_due_leases", fake_expire)
    monkeypatch.setattr(revoke_worker, "run_revoke_once", fake_revoke)

    with revoke_db() as session:
        revoke_worker.run_worker_iteration(
            session,
            FakeGuacamoleProvider(),
            settings=_settings(),
        )

    assert calls == ["expire", "revoke"]


def test_compose_passes_expiry_safety_settings_to_revoke_worker() -> None:
    compose = (Path(__file__).resolve().parents[2] / "deploy/p2-003/docker-compose.yml").read_text(
        encoding="utf-8"
    )
    worker_block = compose.split("  revoke-worker:", 1)[1].split("  gateway-db:", 1)[0]
    assert "APP_GUACAMOLE_DISCONNECT_ALERT_SECONDS:" in worker_block
    assert "APP_WORKSPACE_DISCONNECT_GRACE_SECONDS:" in worker_block
    assert "APP_WORKSPACE_EXPIRY_SCAN_INTERVAL_SECONDS:" in worker_block
    assert "APP_WORKSPACE_EXPIRY_SCAN_BATCH_SIZE:" in worker_block
    assert "APP_WORKSPACE_RELEASE_FINALIZE_BATCH_SIZE:" in worker_block
    assert "APP_FILE_TRANSFER_ENABLED:" in worker_block


def test_compose_passes_pve_runtime_to_revoke_worker() -> None:
    compose = (Path(__file__).resolve().parents[2] / "deploy/p2-003/docker-compose.yml").read_text(
        encoding="utf-8"
    )
    api_block = compose.split("  api:", 1)[1].split("  frontend:", 1)[0]
    worker_block = compose.split("  revoke-worker:", 1)[1].split("  gateway-db:", 1)[0]

    for variable in (
        "APP_PROXMOX_API_BASE_URL:",
        "APP_PROXMOX_CA_CERT_FILE: /run/secrets/proxmox_ca_bundle.crt",
        "APP_PROXMOX_TIMEOUT_SECONDS:",
        "APP_PROXMOX_REFRESH_BUDGET_SECONDS:",
        "APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS:",
    ):
        assert variable in worker_block
        api_binding = next(
            line.strip() for line in api_block.splitlines() if line.strip().startswith(variable)
        )
        worker_binding = next(
            line.strip() for line in worker_block.splitlines() if line.strip().startswith(variable)
        )
        assert worker_binding == api_binding
    assert (
        "secrets: [app_db_password, app_gateway_key, gateway_tls_ca, proxmox_api_token, "
        "proxmox_ca_bundle.crt]"
    ) in worker_block
    assert (
        "    networks:\n"
        "      app-db:\n"
        "        gw_priority: 0\n"
        "      remote-ops-control:\n"
        "        gw_priority: 0\n"
        "      proxmox-egress:\n"
        "        gw_priority: 100"
    ) in worker_block


def test_app_entrypoint_exports_pve_token_without_printing_it() -> None:
    entrypoint = (
        Path(__file__).resolve().parents[2] / "deploy/p2-003/scripts/app-entrypoint.sh"
    ).read_text(encoding="utf-8")
    assert "if [[ -r /run/secrets/proxmox_api_token ]]; then" in entrypoint
    assert (
        'export APP_PROXMOX_API_TOKEN="$(read_secret /run/secrets/proxmox_api_token)"' in entrypoint
    )
    assert 'echo "$APP_PROXMOX_API_TOKEN"' not in entrypoint
    assert 'printf "$APP_PROXMOX_API_TOKEN"' not in entrypoint
    assert "/run/remote-ops/proxmox-runtime.present" in entrypoint
    assert "REMOTE_OPS_PVE_RUNTIME_READY_V1" in entrypoint


def test_ubuntu_validate_uses_runtime_presence_marker_not_exec_environment_token() -> None:
    validate = (
        Path(__file__).resolve().parents[2] / "deploy/p2-003/scripts/ubuntu-validate.sh"
    ).read_text(encoding="utf-8")
    assert "/run/remote-ops/proxmox-runtime.present" in validate
    assert "REMOTE_OPS_PVE_RUNTIME_READY_V1" in validate
    assert "secret_token =" not in validate
    assert 'os.environ.get("APP_PROXMOX_API_TOKEN"' not in validate
