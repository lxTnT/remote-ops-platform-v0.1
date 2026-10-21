"""Opt-in real MySQL 8.4 races, only an owned empty fe013c3_test_* schema/socket."""

from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from test_workspace_leases import _seed

from app.api.errors import AppError
from app.api.workspaces import WorkspaceRebindRequest
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import (
    AuditLog,
    GuacamoleMaintenanceFence,
    User,
    UserRole,
    WorkspaceInstance,
    WorkspaceInstanceStatus,
    utcnow,
)
from app.proxmox.provider import FakeProxmoxProvider, ProxmoxStatus, ProxmoxVmSnapshot
from app.registration_source import parse_source, selection_marker
from app.workspaces import bindings, service
from app.workspaces.onboarding import lock_maintenance_fence

pytestmark = pytest.mark.skipif(
    not os.getenv("FE013_C3_TEST_MYSQL_URL"), reason="owned MySQL 8.4 socket required"
)


@pytest.fixture
def mysql_c3(monkeypatch):
    url = make_url(os.environ["FE013_C3_TEST_MYSQL_URL"])
    assert url.drivername == "mysql+pymysql" and url.host in {"localhost", "127.0.0.1"}
    assert url.database and re.fullmatch(r"fe013c3_test_[a-z0-9_]+", url.database)
    assert url.query.get("unix_socket") == "/work/socket/mysqld.sock" and url.port is None
    # URL.set(None) preserves the old value; select the owned server's system
    # schema while creating the otherwise nonexistent disposable test schema.
    root = create_engine(url.set(database="mysql"), pool_pre_ping=True)
    with root.begin() as connection:
        version = connection.scalar(text("SELECT VERSION()"))
        assert version.startswith("8.4.")
        assert (
            connection.scalar(
                text("SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name=:name"),
                {"name": url.database},
            )
            == 0
        )
        connection.exec_driver_sql(f"CREATE DATABASE `{url.database}` CHARACTER SET utf8mb4")
    engine = create_engine(url, pool_pre_ping=True)
    try:
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine, class_=Session, expire_on_commit=False)
        user, admin, environment, first, second = _seed(factory, pooled=True)
        marker = str(uuid4())
        target = ProxmoxVmSnapshot(
            "c3-race-target",
            900_013,
            "Prepared synthetic target",
            ProxmoxStatus.RUNNING,
            None,
            None,
            None,
            None,
            utcnow(),
        )
        declared = [
            {
                "provider": "primary",
                "proxmox_node": i.proxmox_node,
                "proxmox_vm_id": i.proxmox_vm_id,
                "connection_id": i.guacamole_connection_id,
                "certificate_policy": "STRICT",
            }
            for i in (first, second)
        ]
        declared.append(
            {
                "provider": "primary",
                "proxmox_node": target.node,
                "proxmox_vm_id": target.vm_id,
                "connection_id": "c3-race-cid",
                "certificate_policy": "STRICT",
            }
        )
        projection = {
            "version": 1,
            "state": "ACTIVE",
            "source_version_marker": marker,
            "declarations": declared,
        }
        monkeypatch.setenv("APP_REGISTRATION_ENABLED", "true")
        monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", json.dumps(projection))
        get_settings.cache_clear()
        with factory() as session:
            other_admin = User(
                feishu_user_id=str(uuid4()),
                name="Second synthetic administrator",
                role=UserRole.ADMIN,
            )
            session.add(other_admin)
            for i in (first, second):
                row = session.get(WorkspaceInstance, i.id)
                row.status = WorkspaceInstanceStatus.MAINTENANCE
                row.registration_source_marker = marker
            session.add(GuacamoleMaintenanceFence(scope="GLOBAL", generation=0, phase="IDLE"))
            session.commit()
        yield SimpleNamespace(
            factory=factory,
            engine=engine,
            user=user,
            admin=admin,
            environment=environment,
            instances=(first, second),
            source=projection,
            target=target,
            other_admin=other_admin,
        )
    finally:
        engine.dispose()
        with root.begin() as connection:
            connection.exec_driver_sql(f"DROP DATABASE `{url.database}`")
        root.dispose()
        get_settings.cache_clear()


def command(c, instance, key=None):
    with c.factory() as session:
        row = session.get(WorkspaceInstance, instance.id)
        marker = bindings.binding_marker(row, parse_source(c.source))
    return WorkspaceRebindRequest(
        idempotency_key=key or str(uuid4()),
        expected_binding_marker=marker,
        rdp_source_version_marker=c.source["source_version_marker"],
        pve_selection_marker=selection_marker(
            c.target.node, c.target.vm_id, c.target.name, c.target.status.value
        ),
        proxmox_node=c.target.node,
        proxmox_vm_id=c.target.vm_id,
        guacamole_connection_id="c3-race-cid",
    )


def execute(c, instance, body, provider, actor_user_id=None):
    with c.factory() as session:
        try:
            row, record, replay = bindings.rebind_instance(
                session,
                instance_id=instance.id,
                actor_user_id=actor_user_id or c.admin.id,
                payload=body,
                provider=provider,
            )
            return ("COMPLETE", str(record.id), replay, row.guacamole_connection_id)
        except AppError as error:
            return (error.code, None, None, None)


def test_two_admins_competing_for_same_prepared_target_have_one_winner(mysql_c3):
    c = mysql_c3
    barrier = threading.Barrier(2)
    commands = [command(c, i) for i in c.instances]

    class Provider(FakeProxmoxProvider):
        def discover_vms(self):
            barrier.wait(timeout=10)
            return super().discover_vms()

    provider = Provider({(c.target.node, c.target.vm_id): c.target})
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(execute, c, i, body, provider, actor)
            for i, body, actor in zip(
                c.instances, commands, (c.admin.id, c.other_admin.id), strict=True
            )
        ]
        results = [f.result(timeout=20) for f in futures]
    assert sorted(x[0] for x in results) == ["COMPLETE", "WORKSPACE_INSTANCE_CONFLICT"]
    with c.factory() as session:
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.action == bindings.ACTION)
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count(WorkspaceInstance.id)).where(
                    WorkspaceInstance.guacamole_connection_id == "c3-race-cid"
                )
            )
            == 1
        )


def test_same_key_concurrent_replay_returns_one_immutable_record(mysql_c3):
    c = mysql_c3
    instance = c.instances[0]
    body = command(c, instance)
    barrier = threading.Barrier(2)

    class Provider(FakeProxmoxProvider):
        def discover_vms(self):
            barrier.wait(timeout=10)
            return super().discover_vms()

    provider = Provider({(c.target.node, c.target.vm_id): c.target})
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(execute, c, instance, body, provider) for _ in range(2)]
        results = [f.result(timeout=20) for f in futures]
    assert all(x[0] == "COMPLETE" for x in results) and results[0][1] == results[1][1]
    assert sorted(x[2] for x in results) == [False, True]


def test_lock_before_old_read_cannot_overwrite_a_new_binding_marker(mysql_c3):
    c = mysql_c3
    instance = c.instances[0]
    body = command(c, instance)
    selected = threading.Event()

    class Provider(FakeProxmoxProvider):
        def discover_vms(self):
            selected.set()
            return super().discover_vms()

    provider = Provider({(c.target.node, c.target.vm_id): c.target})
    with c.factory() as owner, ThreadPoolExecutor(max_workers=1) as pool:
        lock_maintenance_fence(owner)
        future = pool.submit(execute, c, instance, body, provider)
        assert selected.wait(timeout=10)
        row = owner.get(WorkspaceInstance, instance.id)
        row.vm_name = "Newer committed business name"
        owner.commit()
        result = future.result(timeout=20)
    assert result[0] == "RESOURCE_BINDING_CHANGED"
    with c.factory() as session:
        row = session.get(WorkspaceInstance, instance.id)
        assert (
            row.vm_name == "Newer committed business name"
            and row.guacamole_connection_id == instance.guacamole_connection_id
        )
        assert (
            session.scalar(
                select(func.count(AuditLog.id)).where(AuditLog.action == bindings.ACTION)
            )
            == 0
        )


def test_acquire_waits_for_rebind_global_and_cannot_allocate_the_maintenance_target(
    mysql_c3, monkeypatch
):
    c = mysql_c3
    instance = c.instances[0]
    body = command(c, instance)
    provider = FakeProxmoxProvider({(c.target.node, c.target.vm_id): c.target})
    entered = threading.Event()
    release = threading.Event()
    acquiring = threading.Event()
    original = bindings._snapshots
    seen = False

    def paused(session, resource):
        nonlocal seen
        if not seen:
            seen = True
            entered.set()
            assert release.wait(timeout=10)
        return original(session, resource)

    monkeypatch.setattr(bindings, "_snapshots", paused)
    native_lock = service.lock_maintenance_fence

    def acquire_lock(session):
        acquiring.set()
        return native_lock(session)

    monkeypatch.setattr(service, "lock_maintenance_fence", acquire_lock)

    def acquire():
        with c.factory() as session:
            try:
                service.acquire_lease(
                    session,
                    environment_id=c.environment.id,
                    user_id=c.user.id,
                    idempotency_key=str(uuid4()),
                    reason="C3 race",
                )
                return "UNEXPECTED_ALLOCATED"
            except AppError as error:
                return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        replacing = pool.submit(execute, c, instance, body, provider)
        assert entered.wait(timeout=10)
        requesting = pool.submit(acquire)
        assert acquiring.wait(timeout=10)
        assert not requesting.done()
        release.set()
        assert replacing.result(timeout=20)[0] == "COMPLETE"
        assert requesting.result(timeout=20) != "UNEXPECTED_ALLOCATED"
