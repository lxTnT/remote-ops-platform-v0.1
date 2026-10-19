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
def joined_package(tmp_path: Path, monkeypatch):
    factory = getattr(_vertical_prepared_package, "__wrapped__", _vertical_prepared_package)
    generator = factory(tmp_path, monkeypatch)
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

    def __init__(self, session_factory, catalog: Path, job_root: Path, runtime_root: Path, provider_values):
        self.session_factory = session_factory
        self.catalog = catalog
        self.job_root = job_root
        self.root = runtime_root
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
        from runtime_release.config import parse_env

        values = parse_env((self.root / ".env").read_text(encoding="utf-8"), schema=None, allow_unknown=True)
        path = Path(values["GUACAMOLE_CONNECTION_CATALOG_HOST_PATH"])
        if not path.is_absolute():
            path = self.root / path
        from runtime_release.core import sha256

        return sha256(path.read_bytes()), {"id": "c" * 64, "image_id": "d" * 64}


def _write_pve_bootstrap(path: Path) -> None:
    path.write_text(
        """from datetime import datetime
from app.proxmox.provider import HttpProxmoxProvider, ProxmoxVmSnapshot, ProxmoxStatus
def _discover(self):
    return (ProxmoxVmSnapshot(node='synthetic-node', vm_id=901, name='joined-vm',
        status=ProxmoxStatus.STOPPED, uptime_seconds=0, cpu_usage=0.0,
        memory_used_bytes=0, memory_max_bytes=1073741824, collected_at=datetime.utcnow()),)
HttpProxmoxProvider.discover_vms = _discover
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
    # Avoid an already-installed gateway ``app`` package shadowing this
    # checkout when the joined node is collected after backend tests.
    for module_name in list(sys.modules):
        if module_name == "app" or module_name.startswith("app."):
            del sys.modules[module_name]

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
        UserRole, UserStatus, WorkspaceInstance, WorkspaceInstanceStatus, WorkspacePool,
    )
    from app.main import create_app
    from app.registration_source import selection_marker
    from runtime_release.application import RuntimeApplication
    from runtime_release.c2_producer import produce
    from runtime_release.core import canonical_bytes
    from runtime_release.onboarding import (
        FixedDomainCli, OnboardingHostService, ProcPeerIdentityVerifier,
        ProductionOnboardingAdapter, _proc_identity,
    )
    from runtime_release.operations import FakeActionAdapter
    from runtime_release.onboarding import RuntimeApplicationConfigWorkflow
    from test_fe013d_vertical_slice import _OnboardingRenderer, _ensure_owner_snapshot, _attach_source_reader

    get_settings.cache_clear()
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
    bound_instance_id = uuid4()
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
            session.add(WorkspaceInstance(id=bound_instance_id, pool_id=pool_id, proxmox_node="bound-node", proxmox_vm_id=900, vm_name="bound-vm", compatibility_key="rdp-default", guacamole_connection_id="bound", registration_source_marker=str(uuid4()), status=WorkspaceInstanceStatus.AVAILABLE))
            session.commit()

        package = joined_package
        old_catalog = package.inputs / "catalog.properties"
        provider_values = {key: package.revision.values[key] for key in (
            "APP_PROXMOX_API_BASE_URL", "PROXMOX_API_TOKEN_FILE", "PROXMOX_CA_CERT_HOST_PATH",
            "APP_MYSQL_DATABASE", "APP_MYSQL_USER", "APP_MYSQL_VOLUME_NAME",
        )}
        reader = DbReader(SessionLocal, old_catalog, job_root, package.root, provider_values)
        _attach_source_reader(package, reader)
        action_adapter = FakeActionAdapter(db_enabled=True, env_enabled=True)
        application = RuntimeApplication(package.registry, "synthetic", package.root, renderer=_OnboardingRenderer(), adapter=action_adapter)
        application.engine.high_lock_path = tmp_path / "high.lock"
        application.engine.control_lock_path = tmp_path / "control.lock"
        _ensure_owner_snapshot(application, package)
        workflow = RuntimeApplicationConfigWorkflow(application=application, catalog_path=old_catalog)
        old_declaration = {"provider": "primary", "proxmox_node": "bound-node", "proxmox_vm_id": 900, "connection_id": "bound", "certificate_policy": "STRICT"}
        baseline_approval = tmp_path / "baseline-approval.json"
        baseline_approval.write_bytes(canonical_bytes({"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": [old_declaration]}))
        baseline_approval.chmod(0o600)
        baseline = produce(reader=reader, catalog_path=old_catalog, declarations_path=baseline_approval, output=tmp_path / "baseline", environment="synthetic", version_root=package.root, source_commit=package.revision.source.source_commit, state="ACTIVE", provider_values=provider_values)
        baseline_result = workflow.apply(operation_id=str(uuid4()), generation=1, source_values=Path(baseline["output_path"]), candidate_catalog=old_catalog, mode="CREATE", phase="staged-off", catalog_path=old_catalog)
        assert baseline_result["status"] == "COMMITTED", baseline_result
        bootstrap = tmp_path / "sitecustomize.py"
        _write_pve_bootstrap(bootstrap)
        child_env = {**os.environ, "APP_DATABASE_URL": mysql_url, "APP_AUTH_COOKIE_SECURE": "false", "APP_RESOURCE_ONBOARDING_ENABLED": "true", "APP_RESOURCE_ONBOARDING_SOCKET_PATH": str(socket_path), "PYTHONPATH": os.pathsep.join((str(tmp_path), str(BACKEND), str(TOOLS)))}
        observed_argv: list[tuple[str, ...]] = []

        def runner(argv, *, input, stdout, stderr, timeout, check):
            del check
            observed_argv.append(tuple(argv))
            assert argv[:4] == ["docker", "exec", "-i", "a" * 64]
            assert argv[4:8] == ["/usr/local/bin/remote-ops-runtime-env", "python", "-m", "app.cli"]
            from runtime_release.config import parse_env
            current = parse_env((package.root / ".env").read_text(encoding="utf-8"), schema=None, allow_unknown=True)
            runtime_env = {**child_env, "APP_REGISTRATION_ENABLED": current.get("APP_REGISTRATION_ENABLED", "false"), "APP_REGISTRATION_SOURCE_JSON": current.get("APP_REGISTRATION_SOURCE_JSON", "")}
            return subprocess.run([sys.executable, "-m", "app.cli", *argv[8:]], input=input, stdout=stdout, stderr=stderr, timeout=timeout, check=False, env=runtime_env)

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
            payload = {"operation_key": str(uuid4()), "mode": "CREATE", "proxmox_node": "synthetic-node", "proxmox_vm_id": 901, "pve_selection_marker": selection_marker("synthetic-node", 901, "joined-vm", "STOPPED"), "pool_id": str(pool_id), "credentials": {"hostname": "joined-target", "port": 3389, "username": "joined-user", "password": "Joined-New-Password-123!", "domain": None}}
            assert client.post("/api/v1/admin/resource-onboarding/operations", json=payload, headers={"Origin": "https://evil.invalid"}).status_code == 403
            response = client.post("/api/v1/admin/resource-onboarding/operations", json=payload, headers={"Origin": "http://testserver"})
            assert response.status_code == 202, response.text
            operation_id = response.json()["id"]
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                final = client.get(f"/api/v1/admin/resource-onboarding/operations/{operation_id}")
                if final.json().get("status") == "COMPLETED":
                    break
                if service.store.load_job(operation_id).get("status") in {"FAILED", "NEEDS_ATTENTION"}:
                    break
                time.sleep(0.1)
            root_job = service.store.load_job(operation_id)
            root_progress = {key: root_job.get(key) for key in ("status", "stage", "reason_code", "host_phase", "sequence")}
            assert final.json().get("status") == "COMPLETED", json.dumps({"api": final.json(), "root": root_progress, "actions": [item[9] for item in observed_argv]}, sort_keys=True)
            assert final.json().get("result_instance_id") is not None
            assert "Joined-New-Password-123!" not in final.text
            replay = client.post("/api/v1/admin/resource-onboarding/operations", json=payload, headers={"Origin": "http://testserver"})
            assert replay.status_code == 202, replay.text
            assert replay.json()["id"] == operation_id
            assert "Joined-New-Password-123!" not in replay.text
            conflict_payload = {**payload, "credentials": {**payload["credentials"], "password": "Joined-Changed-Password-123!"}}
            conflict = client.post("/api/v1/admin/resource-onboarding/operations", json=conflict_payload, headers={"Origin": "http://testserver"})
            assert conflict.status_code == 409, conflict.text
            assert conflict.json()["error"]["code"] == "CREDENTIAL_INPUT_CONFLICT"
            root_deadline = time.monotonic() + 5
            while service.store.load_job(operation_id).get("status") != "COMPLETED" and time.monotonic() < root_deadline:
                time.sleep(0.05)
            assert service.store.load_job(operation_id)["status"] == "COMPLETED"
            effect_count = len(observed_argv)
            completed_replay = client.post("/api/v1/admin/resource-onboarding/operations", json=payload, headers={"Origin": "http://testserver"})
            assert completed_replay.status_code == 202, completed_replay.text
            assert completed_replay.json()["status"] == "COMPLETED"
            assert len(observed_argv) == effect_count
        assert observed_argv and all(
            item[:4] == ("docker", "exec", "-i", "a" * 64)
            and item[4:8] == ("/usr/local/bin/remote-ops-runtime-env", "python", "-m", "app.cli")
            and len(item) == 12
            and item[8] == "resource-onboarding"
            and item[10] == "--operation-id"
            and item[11] == operation_id
            for item in observed_argv
        )
        with SessionLocal() as session:
            row = session.scalar(select(ResourceOnboardingOperation).where(ResourceOnboardingOperation.operation_key == payload["operation_key"]))
            assert row is not None and row.status == ResourceOnboardingStatus.COMPLETED and row.result_instance_id is not None
            assert session.scalar(select(func.count(ResourceOnboardingOperation.id)).where(ResourceOnboardingOperation.operation_key == payload["operation_key"])) == 1
            result_instance = session.get(WorkspaceInstance, row.result_instance_id)
            assert result_instance is not None and result_instance.status == WorkspaceInstanceStatus.MAINTENANCE
            assert session.scalar(select(func.count(WorkspaceInstance.id)).where(WorkspaceInstance.proxmox_node == "synthetic-node", WorkspaceInstance.proxmox_vm_id == 901)) == 1
            audit_rows = session.scalars(select(AuditLog).where(AuditLog.actor_user_id == admin_id)).all()
            actions = {item.action for item in audit_rows}
            assert {"RESOURCE_ONBOARDING_RESERVED", "WORKSPACE_INSTANCE_CREATED", "RESOURCE_ONBOARDING_REGISTERED", "RESOURCE_ONBOARDING_MAINTENANCE_ENDED"} <= actions
            created = next(item for item in audit_rows if item.action == "WORKSPACE_INSTANCE_CREATED")
            assert created.object_type == "WORKSPACE_INSTANCE" and created.object_id == row.result_instance_id
            secret = b"Joined-New-Password-123!"
            assert secret.decode() not in json.dumps(row.__dict__, default=str)
            assert all(secret.decode() not in json.dumps(item.__dict__, default=str) for item in audit_rows)
        for path in job_root.rglob("*"):
            if path.is_file():
                assert path.stat().st_mode & 0o777 == 0o600
                if path.name not in {"credentials.json", "connection_catalog"}:
                    assert secret not in path.read_bytes()
            elif path.is_dir():
                assert path.stat().st_mode & 0o777 == 0o700
        assert job_root.stat().st_mode & 0o777 == 0o700
    finally:
        if service is not None:
            service.stop()
        try:
            with SessionLocal() as session:
                session.query(GuacamoleMaintenanceFence).delete(synchronize_session=False)
                session.query(ResourceOnboardingOperation).filter(ResourceOnboardingOperation.actor_user_id == admin_id).delete(synchronize_session=False)
                session.query(AuditLog).filter(AuditLog.actor_user_id == admin_id).delete(synchronize_session=False)
                # The test owns the pool and every instance assigned to it.
                # The bound row is deliberately retained during the joined
                # workflow, so clean both it and the new row first.
                session.query(WorkspaceInstance).filter(WorkspaceInstance.pool_id == pool_id).delete(synchronize_session=False)
                session.query(UserIdentity).filter(UserIdentity.user_id == admin_id).delete(synchronize_session=False)
                session.query(LocalCredential).filter(LocalCredential.user_id == admin_id).delete(synchronize_session=False)
                session.query(User).filter(User.id == admin_id).delete(synchronize_session=False)
                session.query(WorkspacePool).filter(WorkspacePool.id == pool_id).delete(synchronize_session=False)
                session.query(Hospital).filter(Hospital.id == hospital_id).delete(synchronize_session=False)
                session.commit()
        finally:
            from app.db.base import Base

            with engine.begin() as connection:
                connection.exec_driver_sql("SET FOREIGN_KEY_CHECKS=0")
                Base.metadata.drop_all(connection)
                connection.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
                connection.exec_driver_sql("SET FOREIGN_KEY_CHECKS=1")
            engine.dispose()
