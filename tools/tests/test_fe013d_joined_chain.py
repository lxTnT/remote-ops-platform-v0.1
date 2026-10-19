"""Opt-in joined FE-013D API/RPC/host/config seam.

Runs only on Linux with a guarded loopback MySQL URL in
``FE013D_TEST_MYSQL_URL``. Docker, PVE and Java remain explicit boundary
seams; API authentication/CSRF, SQL transactions, Unix RPC, c2 producer,
RuntimeApplication config methods, and fixed app.cli actions are real.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from test_fe013d_vertical_slice import prepared_package as _vertical_prepared_package

ROOT = Path(__file__).parents[2]
BACKEND = ROOT / "backend"
TOOLS = ROOT / "tools"


def _guarded_url() -> str | None:
    value = os.environ.get("FE013D_TEST_MYSQL_URL", "")
    try:
        from sqlalchemy.engine import make_url

        parsed = make_url(value)
    except Exception:
        return None
    if (
        parsed.drivername != "mysql+pymysql"
        or parsed.host not in {"127.0.0.1", "localhost", "::1"}
        or not parsed.port
        or parsed.database is None
        or not re.fullmatch(r"fe013d_test_[a-z0-9_]+", parsed.database)
        or "unix_socket" in parsed.query
    ):
        return None
    return value


pytestmark = pytest.mark.skipif(
    os.name != "posix" or _guarded_url() is None,
    reason="joined FE-013D test requires Linux and guarded loopback MySQL",
)


@pytest.fixture
def joined_package(tmp_path: Path):
    factory = getattr(_vertical_prepared_package, "__wrapped__", _vertical_prepared_package)
    generator = factory(tmp_path)
    try:
        value = next(generator)
    except StopIteration:
        return
    try:
        yield value
    finally:
        try:
            next(generator)
        except StopIteration:
            pass


class DbReader:
    root = Path("/synthetic/runtime")
    project = "synthetic"

    def __init__(self, session_factory, catalog: Path, job_root: Path, provider_values):
        self.session_factory = session_factory
        self.catalog = catalog
        self.job_root = job_root
        self.provider_values = dict(provider_values)

    def bindings(self):
        from app.db.models import WorkspaceInstance

        with self.session_factory() as session:
            rows = session.query(WorkspaceInstance).filter(WorkspaceInstance.guacamole_connection_id.is_not(None)).all()
            bindings = [
                {
                    "proxmox_node": item.proxmox_node,
                    "proxmox_vm_id": item.proxmox_vm_id,
                    "guacamole_connection_id": item.guacamole_connection_id,
                }
                for item in rows
            ]
            return bindings, {
                "c2_database_identity": {
                    "server_uuid": "joined-test-server",
                    "database": self.provider_values["APP_MYSQL_DATABASE"],
                    "user": self.provider_values["APP_MYSQL_USER"],
                },
                "Id": "a" * 64,
                "Image": "sha256:" + "b" * 64,
                "Config": {"Env": ["APP_PROXMOX_API_BASE_URL=" + self.provider_values["APP_PROXMOX_API_BASE_URL"]]},
            }

    def loaded_catalog(self):
        candidates = sorted(self.job_root.glob("*/candidate/connection_catalog"))
        path = candidates[-1] if candidates else self.catalog
        from runtime_release.core import sha256

        return sha256(path.read_bytes()), {"id": "c" * 64, "image_id": "d" * 64}


def _write_pve_bootstrap(path: Path) -> None:
    path.write_text(
        """import app.cli
def _fresh(session, operation_id, result):
    operation, _fence = app.cli.inspect_operation(session, operation_id=operation_id)
    session.rollback()
    return {**result, 'pve_selection_marker': operation.pve_selection_marker, 'vm_name': 'joined-vm'}
app.cli._fresh_onboarding_pve_proof = _fresh
""",
        encoding="utf-8",
    )
    path.chmod(0o600)


def test_joined_api_rpc_host_producer_config_and_cli(joined_package, tmp_path, monkeypatch):
    mysql_url = _guarded_url()
    assert mysql_url is not None
    monkeypatch.setenv("APP_DATABASE_URL", mysql_url)
    monkeypatch.setenv("APP_AUTH_COOKIE_SECURE", "false")
    monkeypatch.setenv("APP_CSRF_ENABLED", "true")
    monkeypatch.setenv("APP_CORS_ORIGINS", '["http://testserver"]')
    monkeypatch.setenv("APP_RESOURCE_ONBOARDING_ENABLED", "true")
    socket_path = tmp_path / "socket" / "control.sock"
    job_root = tmp_path / "jobs"
    monkeypatch.setenv("APP_RESOURCE_ONBOARDING_SOCKET_PATH", str(socket_path))
    sys.path.insert(0, str(BACKEND))
    sys.path.insert(0, str(TOOLS))

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, func, inspect, select
    from sqlalchemy.orm import sessionmaker
    from app.api.dependencies import get_db
    from app.auth.local import hash_password
    from app.core.config import get_settings
    from app.db.models import (
        AuditLog, GuacamoleMaintenanceFence, Hospital, LocalCredential, ResourceOnboardingOperation,
        ResourceOnboardingStatus, User, UserIdentity, UserIdentityProvider,
        UserRole, UserStatus, WorkspaceInstance, WorkspacePool,
    )
    from app.main import create_app
    from runtime_release.application import RuntimeApplication
    from runtime_release.onboarding import (
        FixedDomainCli, OnboardingHostService, ProcPeerIdentityVerifier,
        ProductionOnboardingAdapter, _proc_identity,
    )
    from runtime_release.operations import FakeActionAdapter
    from runtime_release.onboarding import RuntimeApplicationConfigWorkflow
    from test_fe013d_vertical_slice import _OnboardingRenderer, _ensure_owner_snapshot

    engine = create_engine(mysql_url, pool_pre_ping=True)
    assert inspect(engine).get_table_names() == []
    alembic_config = Config(str(BACKEND / "alembic.ini"))
    alembic_config.set_main_option("sqlalchemy.url", mysql_url)
    command.upgrade(alembic_config, "head")
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    with SessionLocal() as guard:
        assert guard.scalar(select(func.count(ResourceOnboardingOperation.id))) == 0
        assert guard.scalar(select(func.count(WorkspaceInstance.id))) == 0
        assert guard.scalar(select(func.count(AuditLog.id))) == 0

    admin_id, pool_id, hospital_id = uuid4(), uuid4(), uuid4()
    instance_id = None
    service = None
    try:
        with SessionLocal() as session:
            session.add_all([
                User(id=admin_id, name="joined-admin", role=UserRole.ADMIN, status=UserStatus.ACTIVE),
                Hospital(id=hospital_id, external_hospital_id="joined-hospital", name="joined"),
                WorkspacePool(id=pool_id, name="joined-pool", compatibility_key="rdp-default", enabled=True),
            ])
            session.flush()
            session.add(UserIdentity(user_id=admin_id, provider=UserIdentityProvider.LOCAL, external_id="joined-admin"))
            session.add(LocalCredential(user_id=admin_id, username="joined-admin", password_hash=hash_password("Joined-Admin-123!"), password_must_change=False))
            session.commit()

        package = joined_package
        old_catalog = package.inputs / "catalog.properties"
        old_catalog.write_bytes(b"# joined empty catalog\n")
        old_catalog.chmod(0o600)
        provider_values = {key: package.revision.values[key] for key in (
            "APP_PROXMOX_API_BASE_URL", "PROXMOX_API_TOKEN_FILE", "PROXMOX_CA_CERT_HOST_PATH",
            "APP_MYSQL_DATABASE", "APP_MYSQL_USER", "APP_MYSQL_VOLUME_NAME",
        )}
        reader = DbReader(SessionLocal, old_catalog, job_root, provider_values)
        action_adapter = FakeActionAdapter(db_enabled=False, env_enabled=True)
        application = RuntimeApplication(package.registry, "synthetic", package.root, renderer=_OnboardingRenderer(), adapter=action_adapter)
        application.engine.high_lock_path = tmp_path / "high.lock"
        application.engine.control_lock_path = tmp_path / "control.lock"
        _ensure_owner_snapshot(application, package)
        workflow = RuntimeApplicationConfigWorkflow(application=application, catalog_path=old_catalog)
        joined_cid = "joined-cid"
        declaration = {"provider": "primary", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "connection_id": joined_cid, "certificate_policy": "STRICT"}
        source_payload = json.dumps({"version": 1, "state": "ACTIVE", "source_version_marker": str(uuid4()), "declarations": [declaration]}, sort_keys=True, separators=(",", ":"))
        bootstrap = tmp_path / "sitecustomize.py"
        _write_pve_bootstrap(bootstrap)
        child_env = {**os.environ, "APP_DATABASE_URL": mysql_url, "APP_AUTH_COOKIE_SECURE": "false", "APP_RESOURCE_ONBOARDING_ENABLED": "true", "APP_RESOURCE_ONBOARDING_SOCKET_PATH": str(socket_path), "APP_REGISTRATION_ENABLED": "true", "APP_REGISTRATION_SOURCE_JSON": source_payload, "PYTHONPATH": os.pathsep.join((str(tmp_path), str(BACKEND), str(TOOLS)))}

        def runner(argv, *, input, stdout, stderr, timeout, check):
            del check
            assert argv[:4] == ["docker", "exec", "-i", "a" * 64]
            assert argv[4:8] == ["/usr/local/bin/remote-ops-runtime-env", "python", "-m", "app.cli"]
            return subprocess.run([sys.executable, "-m", "app.cli", *argv[8:]], input=input, stdout=stdout, stderr=stderr, timeout=timeout, check=False, env=child_env)

        cli = FixedDomainCli(container_id="a" * 64, runner=runner)
        adapter = ProductionOnboardingAdapter(runtime_root=package.root, environment="synthetic", source_commit=package.revision.source.source_commit, catalog_path=old_catalog, cli=cli, reader=reader, provider_values=provider_values, config_workflow=workflow)
        service = OnboardingHostService(socket_path=socket_path, job_root=job_root, adapter=adapter, peer_verifier=ProcPeerIdentityVerifier(lambda: _proc_identity(os.getpid())), require_root=False, poll_interval=0.05)
        service.start()
        get_settings.cache_clear()
        api = create_app()
        def override_db():
            with SessionLocal() as session:
                yield session

        api.dependency_overrides[get_db] = override_db
        from fastapi.testclient import TestClient
        with TestClient(api) as client:
            assert client.post("/api/v1/auth/local/login", json={"username": "joined-admin", "password": "Joined-Admin-123!"}).status_code == 200
            payload = {"operation_key": str(uuid4()), "mode": "CREATE", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "pve_selection_marker": "a" * 64, "pool_id": str(pool_id), "credentials": {"hostname": "joined-target", "port": 3389, "username": "joined-user", "password": "Joined-New-Password-123!", "domain": None}}
            assert client.post("/api/v1/admin/resource-onboarding/operations", json=payload, headers={"Origin": "https://evil.invalid"}).status_code == 403
            response = client.post("/api/v1/admin/resource-onboarding/operations", json=payload, headers={"Origin": "http://testserver"})
            assert response.status_code == 202, response.text
            operation_id = response.json()["id"]
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                final = client.get(f"/api/v1/admin/resource-onboarding/operations/{operation_id}")
                if final.json().get("status") == "COMPLETED":
                    break
                time.sleep(0.1)
            assert final.json().get("status") == "COMPLETED", final.text
            assert final.json().get("result_instance_id") is not None
            assert "Joined-New-Password-123!" not in final.text
            replay = client.post("/api/v1/admin/resource-onboarding/operations", json=payload, headers={"Origin": "http://testserver"})
            assert replay.status_code == 202, replay.text
            assert replay.json()["id"] == operation_id
            assert "Joined-New-Password-123!" not in replay.text
        with SessionLocal() as session:
            row = session.scalar(select(ResourceOnboardingOperation).where(ResourceOnboardingOperation.operation_key == payload["operation_key"]))
            assert row is not None and row.status == ResourceOnboardingStatus.COMPLETED and row.result_instance_id is not None
            actions = {item.action for item in session.scalars(select(AuditLog).where(AuditLog.actor_user_id == admin_id)).all()}
            assert {"RESOURCE_ONBOARDING_RESERVED", "RESOURCE_ONBOARDING_CREDENTIALS_REGISTERED", "RESOURCE_ONBOARDING_MAINTENANCE_ENDED"} <= actions
            assert "Joined-New-Password-123!" not in json.dumps(row.__dict__, default=str)
        for path in job_root.rglob("*"):
            if path.is_file():
                assert path.stat().st_mode & 0o777 == 0o600
            elif path.is_dir():
                assert path.stat().st_mode & 0o777 == 0o700
    finally:
        if service is not None:
            service.stop()
        with SessionLocal() as session:
            session.query(ResourceOnboardingOperation).filter(ResourceOnboardingOperation.actor_user_id == admin_id).delete(synchronize_session=False)
            session.query(AuditLog).filter(AuditLog.actor_user_id == admin_id).delete(synchronize_session=False)
            session.query(GuacamoleMaintenanceFence).delete(synchronize_session=False)
            if instance_id is not None:
                session.query(WorkspaceInstance).filter(WorkspaceInstance.id == instance_id).delete(synchronize_session=False)
            session.query(UserIdentity).filter(UserIdentity.user_id == admin_id).delete(synchronize_session=False)
            session.query(LocalCredential).filter(LocalCredential.user_id == admin_id).delete(synchronize_session=False)
            session.query(User).filter(User.id == admin_id).delete(synchronize_session=False)
            session.query(WorkspacePool).filter(WorkspacePool.id == pool_id).delete(synchronize_session=False)
            session.query(Hospital).filter(Hospital.id == hospital_id).delete(synchronize_session=False)
            session.commit()
        from app.db.base import Base

        with engine.begin() as connection:
            connection.exec_driver_sql("SET FOREIGN_KEY_CHECKS=0")
            Base.metadata.drop_all(connection)
            connection.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
            connection.exec_driver_sql("SET FOREIGN_KEY_CHECKS=1")
        engine.dispose()
