"""Opt-in task-owned MySQL integration. Never use APP_DATABASE_URL implicitly."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.api.auth import get_current_user, require_admin
from app.api.dependencies import get_db
from app.api.workspaces import get_proxmox_provider
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    ProxmoxStatus,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    WorkspaceInstance,
    WorkspacePolicy,
)
from app.main import create_app
from app.proxmox.provider import FakeProxmoxProvider, ProxmoxVmSnapshot


@pytest.fixture(scope="module")
def isolated_mysql():
    run = os.environ.get("C2_TEST_RUN_ID")
    root = os.environ.get("C2_ISOLATION_ROOT")
    if not run or not root:
        pytest.skip("Requires an explicitly owned isolated MySQL fixture")
    assert str(UUID(run)) == run
    base = Path(root)
    assert base == Path("/var/lib/remote-ops-fe013-c2-isolated") / run
    f = base / "native01"
    record = json.loads((f / "fixture.private.json").read_text())
    assert record["run_id"] == run and record["project"] == "fe013-c2-" + run
    assert record["database"] == "fe013_c2_" + run.replace("-", "")
    engine = create_engine(record["app_url"], pool_pre_ping=True)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT DATABASE()")).scalar_one() == record["database"]
        assert str(connection.execute(text("SELECT VERSION()")).scalar_one()).startswith("8.4.")
        assert (
            connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            == "20261016_0025"
        )
    yield engine, sessionmaker(engine, expire_on_commit=False), f
    engine.dispose()


def test_mysql_exact_nullable_column_and_legacy_rows(isolated_mysql):
    engine, factory, _ = isolated_mysql
    column = next(
        c
        for c in inspect(engine).get_columns("workspace_instances")
        if c["name"] == "registration_source_marker"
    )
    assert column["nullable"] is True and column["type"].length == 36 and column["default"] is None
    with factory() as session:
        legacy = session.scalars(
            select(WorkspaceInstance).where(
                WorkspaceInstance.proxmox_node == "synthetic-linux-node"
            )
        ).all()
        assert len(legacy) == 8 and all(x.registration_source_marker is None for x in legacy)


@pytest.mark.parametrize("conflict", ["vm", "connection"])
def test_mysql_case_insensitive_unique_constraints_rollback(isolated_mysql, conflict):
    _, factory, _ = isolated_mysql
    with factory() as session:
        original = session.scalar(
            select(WorkspaceInstance).where(WorkspaceInstance.proxmox_vm_id == 1000)
        )
        assert original is not None
        values = {c.name: getattr(original, c.name) for c in WorkspaceInstance.__table__.columns}
        values["id"] = uuid4()
        if conflict == "vm":
            values["proxmox_node"] = original.proxmox_node.upper()
            values["guacamole_connection_id"] = "synthetic-unused-unique"
        else:
            values["proxmox_node"] = "synthetic-other-node"
            values["proxmox_vm_id"] = 9999
            values["guacamole_connection_id"] = original.guacamole_connection_id.upper()
        with pytest.raises(IntegrityError):
            session.execute(WorkspaceInstance.__table__.insert().values(**values))
            session.flush()
        session.rollback()
        assert (
            session.scalar(
                select(func.count())
                .select_from(WorkspaceInstance)
                .where(WorkspaceInstance.proxmox_node == "synthetic-linux-node")
            )
            == 8
        )


def test_real_produced_source_to_concurrent_mysql_api_registration(isolated_mysql, monkeypatch):
    _, factory, f = isolated_mysql
    values = json.loads((f / "active-source/config-values.json").read_text())
    projection = json.loads(values["APP_REGISTRATION_SOURCE_JSON"])
    assert projection["state"] == "ACTIVE"
    declared = projection["declarations"]
    assert len(declared) == 1
    target = declared[0]
    monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", values["APP_REGISTRATION_SOURCE_JSON"])
    monkeypatch.setenv("APP_REGISTRATION_ENABLED", "true")
    get_settings.cache_clear()
    with factory() as session:
        admin = session.scalar(select(User).where(User.feishu_user_id == "synthetic-c2-admin"))
        operator = session.scalar(
            select(User).where(User.feishu_user_id == "synthetic-c2-operator")
        )
        hospital = session.scalar(
            select(Hospital).where(Hospital.external_hospital_id == "synthetic-c2-hospital")
        )
        environment = RemoteEnvironment(
            hospital_id=hospital.id,
            name="synthetic-c2-new-registration",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
        session.add(environment)
        session.commit()
        eid = environment.id
    vm = ProxmoxVmSnapshot(
        target["proxmox_node"],
        target["proxmox_vm_id"],
        "Synthetic SQL VM",
        ProxmoxStatus.RUNNING,
        None,
        None,
        None,
        None,
        datetime.now(timezone.utc).replace(tzinfo=None),
    )
    provider = FakeProxmoxProvider({(vm.node, vm.vm_id): vm})

    def client():
        app = create_app()

        def database():
            with factory() as session:
                yield session

        app.dependency_overrides[get_db] = database
        app.dependency_overrides[get_current_user] = lambda: operator
        app.dependency_overrides[require_admin] = lambda: admin
        app.dependency_overrides[get_proxmox_provider] = lambda: provider
        return TestClient(app)

    with client() as c:
        discovered = c.get("/api/v1/admin/workspace-registration/pve-instances").json()["items"][0]
        options = c.get(
            "/api/v1/admin/workspace-registration/rdp-options",
            params={"proxmox_node": vm.node, "proxmox_vm_id": vm.vm_id},
        ).json()
        assert set(options["items"][0]) == {
            "connection_id",
            "display_label",
            "protocol",
            "compatibility_marker",
            "source_version_marker",
        }
        payload = {
            "dedicated_environment_id": str(eid),
            "proxmox_node": vm.node,
            "proxmox_vm_id": vm.vm_id,
            "guacamole_connection_id": target["connection_id"],
            "pve_selection_marker": discovered["selection_marker"],
            "rdp_source_version_marker": options["source_version_marker"],
        }

    def submit(_):
        with client() as c:
            return c.post("/api/v1/workspace-instances", json=payload)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(submit, range(2)))
    assert sorted(r.status_code for r in responses) == [201, 409]
    body = next(r.json() for r in responses if r.status_code == 201)
    assert body["status"] == "MAINTENANCE" and body["vm_ip"] is None
    with factory() as session:
        row = session.scalar(
            select(WorkspaceInstance).where(
                WorkspaceInstance.guacamole_connection_id == target["connection_id"]
            )
        )
        assert row.registration_source_marker == projection["source_version_marker"]
        assert (
            session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.object_id == row.id, AuditLog.action == "WORKSPACE_INSTANCE_CREATED"
                )
            )
            == 1
        )
    with client() as c:
        remaining = c.get(
            "/api/v1/admin/workspace-registration/rdp-options",
            params={"proxmox_node": vm.node, "proxmox_vm_id": vm.vm_id},
        ).json()
        assert remaining["items"] == [] and remaining["reason"] == "NO_APPROVED_UNBOUND_TARGETS"
        ordinary = c.get("/api/v1/workspace-instances/" + body["id"]).json()
        assert (
            "proxmox_node" not in ordinary
            and "guacamole_connection_id" not in ordinary
            and "registration_source_marker" not in ordinary
        )
        assert (
            c.patch(
                "/api/v1/workspace-instances/" + body["id"],
                json={"guacamole_connection_id": "synthetic-rebind"},
            ).status_code
            == 409
        )
    get_settings.cache_clear()
