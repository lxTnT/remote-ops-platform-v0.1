"""POOL environment dimension and the unchanged host C2 source/live consumer."""

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_fe013_c3_bindings import add_old_lease, command
from test_fe013_c3_bindings import c3 as _c3_fixture
from test_fe013_c3_bindings import workspace_db as _workspace_fixture
from test_workspace_leases import _client

from app.core.config import get_settings
from app.db.models import (
    RemoteEnvironment,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)
from app.registration_source import parse_source
from app.workspaces import bindings
from app.workspaces.reuse import binding_fingerprint

c3 = _c3_fixture
workspace_db = _workspace_fixture


@pytest.mark.parametrize("c3", [True], indirect=True, ids=["pool"])
def test_pool_snapshots_match_each_real_environment_fingerprint(c3):
    c = c3
    first_lease = add_old_lease(c)
    with c.factory() as session:
        environment = RemoteEnvironment(
            hospital_id=c.environment.hospital_id,
            name="Second pool environment",
            environment_type=c.environment.environment_type,
            workspace_policy=WorkspacePolicy.POOL,
            workspace_pool_id=c.instance.pool_id,
            status=c.environment.status,
        )
        session.add(environment)
        session.flush()
        resource = session.get(WorkspaceInstance, c.instance.id)
        pool = session.get(bindings.WorkspacePool, resource.pool_id)
        second = WorkspaceLease(
            id=uuid4(),
            workspace_instance_id=resource.id,
            remote_environment_id=environment.id,
            user_id=c.user.id,
            status=WorkspaceLeaseStatus.RELEASED,
            reason="POOL second scope",
            started_at=utcnow(),
            expected_end_at=utcnow(),
            released_at=utcnow(),
            release_binding_fingerprint=binding_fingerprint(environment, resource, pool),
        )
        session.add(second)
        session.commit()
        second_id = second.id
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        assert client.post(c.path + "/rebindings", json=command(c)).status_code == 200
    with c.factory() as session:
        second = session.get(WorkspaceLease, second_id)
        resolved = bindings.lease_binding_snapshots(session, [first_lease, second])
        assert first_lease.id in resolved and second.id in resolved
        second.remote_environment_id = first_lease.remote_environment_id
        assert second.id not in bindings.lease_binding_snapshots(session, [second])


@pytest.mark.skipif(
    os.name != "posix", reason="host private source proof is validated in the isolated Linux run"
)
def test_existing_host_source_live_reader_accepts_unchanged_catalog_union(
    c3, tmp_path, monkeypatch
):
    sys.path[:0] = [
        str(Path(__file__).parents[2] / "tools"),
        str(Path(__file__).parents[2] / "tools/tests"),
    ]
    from runtime_release import c2_producer
    from test_c2_sources import Reader

    c = c3
    catalog = tmp_path / "catalog.properties"
    approval = tmp_path / "approval.json"
    with c.factory() as session:
        before = bindings.bound_connection_ids(session)
    ids = before | {x["connection_id"] for x in c.source["declarations"]}
    catalog.write_text(
        "".join(
            "connection." + cid + "." + k + "=" + v + "\n"
            for cid in sorted(ids)
            for k, v in {
                "protocol": "rdp",
                "parameter.hostname": "synthetic.invalid",
                "parameter.port": "3389",
                "parameter.username": "synthetic-user",
                "parameter.password": "synthetic-fixture-only",
                "parameter.security": "nla",
            }.items()
        ),
        encoding="utf-8",
    )
    catalog.chmod(0o600)
    approval.write_text(
        json.dumps(
            {"version": 1, "approval": "EXPLICIT_HOST_C2", "declarations": c.source["declarations"]}
        ),
        encoding="utf-8",
    )
    approval.chmod(0o600)

    class DatabaseReader(Reader):
        def bindings(self):
            _, api = super().bindings()
            with c.factory() as session:
                rows = [
                    {
                        "proxmox_node": x.proxmox_node,
                        "proxmox_vm_id": x.proxmox_vm_id,
                        "guacamole_connection_id": x.guacamole_connection_id,
                    }
                    for x in session.scalars(select(WorkspaceInstance)).all()
                ]
            return rows, api

    reader = DatabaseReader(catalog)
    produced = c2_producer.produce(
        reader=reader,
        catalog_path=catalog,
        declarations_path=approval,
        output=tmp_path / "proof",
        environment="synthetic",
        version_root=reader.root,
        source_commit="a" * 40,
        state="ACTIVE",
        provider_values=reader.provider_values,
    )
    values = json.loads(Path(produced["output_path"]).read_text())
    original = catalog.read_bytes()
    proof = json.loads(Path(values["REGISTRATION_SOURCE_PROOF_FILE"]).read_text())
    c.source = json.loads(values["APP_REGISTRATION_SOURCE_JSON"])
    monkeypatch.setenv("APP_REGISTRATION_SOURCE_JSON", values["APP_REGISTRATION_SOURCE_JSON"])
    get_settings.cache_clear()
    monkeypatch.setattr(c2_producer, "DockerSourceReader", lambda *args, **kwargs: reader)
    c2_producer.verify_live_proof(proof, values)
    with _client(c.factory, user=c.user, admin=c.admin, proxmox_provider=c.provider) as client:
        result = client.post(c.path + "/rebindings", json=command(c))
        assert result.status_code == 200, result.text
    c2_producer.verify_live_proof(proof, values)
    assert catalog.read_bytes() == original
    with c.factory() as session:
        assert bindings.bound_connection_ids(session) | parse_source(c.source).connection_ids == ids
