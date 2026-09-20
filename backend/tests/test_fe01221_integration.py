from __future__ import annotations

import importlib.util
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select
from test_guacamole_adapter import (
    _acquire,
    _app,
    _launch,
    _seed,
    _v1_event_payload,
)
from test_guacamole_adapter import (
    guacamole_db as guacamole_db,
)

from app.api import auth
from app.api.auth import require_admin
from app.core import config
from app.db.models import GuacamoleEventReceipt, ProxmoxRefreshControl, WorkspaceInstance
from app.guacamole import FakeGuacamoleProvider
from app.guacamole.service import _canonical_event_payload


def test_v1_rejected_hash_preserves_pve_generation_and_control(guacamole_db):
    operator, _, _, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        launch = _launch(client, str(lease["id"])).json()
        with guacamole_db() as session:
            row = session.get(WorkspaceInstance, instance.id)
            row.observation_generation = 37
            session.add(ProxmoxRefreshControl(id=1, enabled=False, consecutive_failures=3))
            session.commit()
            before = dict(session.execute(select(ProxmoxRefreshControl.__table__)).mappings().one())
        payload = _v1_event_payload(
            launch=launch,
            connection_id=instance.guacamole_connection_id,
            session_id="integration-tunnel",
            event_type="CONNECT",
        )
        payload["payload_sha256"] = "0" * 64
        response = client.post("/api/v1/guacamole/events/connect", json=payload)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "EVENT_PAYLOAD_CONFLICT"
        with guacamole_db() as session:
            assert session.get(WorkspaceInstance, instance.id).observation_generation == 37
            assert (
                dict(session.execute(select(ProxmoxRefreshControl.__table__)).mappings().one())
                == before
            )
            assert session.scalar(select(GuacamoleEventReceipt)) is None


def test_strict_event_schema_keeps_admin_identity_permission_and_user_no_leak(
    guacamole_db, monkeypatch
):
    operator, _, admin, environment, instance = _seed(guacamole_db)
    protected = {"proxmox_node", "proxmox_vm_id", "vm_ip", "guacamole_connection_id"}
    with _app(
        guacamole_db, user=operator, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        # Exercise the real AdminUser dependency, not the convenience fixture override.
        client.app.dependency_overrides.pop(require_admin)
        monkeypatch.setattr(auth, "get_current_user", lambda request, session: operator)
        settings = config.get_settings()
        monkeypatch.setattr(
            config,
            "get_settings",
            lambda: settings.model_copy(update={"environment": "controlled"}),
        )
        response = client.post(
            "/api/v1/guacamole/events/connect",
            json={
                "lease_id": str(UUID(int=123)),
                "connection_id": "synthetic",
                "launch_reference": "synthetic",
                "guacamole_session_id": "synthetic",
            },
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "EVENT_SCHEMA_VERSION_REQUIRED"
        assert client.get(f"/api/v1/admin/workspace-instances/{instance.id}").status_code == 403
        ordinary = client.get(f"/api/v1/workspace-instances/{instance.id}")
        assert ordinary.status_code == 200
        assert not protected.intersection(ordinary.json())
    with _app(guacamole_db, user=admin) as client:
        client.app.dependency_overrides.pop(require_admin)
        monkeypatch.setattr(auth, "get_current_user", lambda request, session: admin)
        detail = client.get(f"/api/v1/admin/workspace-instances/{instance.id}")
        assert detail.status_code == 200
        assert detail.json()["proxmox_vm_id"] == instance.proxmox_vm_id
        assert detail.json()["guacamole_connection_id"] == instance.guacamole_connection_id


@pytest.mark.parametrize(
    "event_type,reason", [("CONNECT", None), ("DISCONNECT", None), ("DISCONNECT", "合成断开")]
)
def test_canonical_hash_matches_gateway_for_same_utf8_identity(event_type, reason):
    path = Path(__file__).resolve().parents[2] / "gateway/app/canonical.py"
    spec = importlib.util.spec_from_file_location("f21_gateway_canonical", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    values = dict(
        event_id=UUID(int=1),
        event_type=event_type,
        lease_id=UUID(int=2),
        connection_id="合成连接",
        launch_reference="launch:synthetic",
        guacamole_session_id="tunnel:synthetic",
        ticket_digest="a" * 64,
        browser_session_digest="b" * 64,
        disconnect_reason=reason,
    )
    body, digest = _canonical_event_payload(**values)
    gateway_body = module.canonical_event_body(**values)
    assert body == gateway_body
    assert digest == module.canonical_event_hash(gateway_body)
    assert "payload_sha256" not in body


@pytest.mark.parametrize(
    "event_type,event_id,expected",
    [
        (
            "CONNECT",
            "11111111-1111-1111-1111-111111111111",
            "b6a68c209b3432531998586fb43b4750e4f387367de63aafbcecfb967e723e48",
        ),
        (
            "DISCONNECT",
            "22222222-2222-2222-2222-222222222222",
            "c1de08242b9db8c0febd115709823d5972709dfd7922b015f16833a25701f0c8",
        ),
    ],
)
def test_canonical_hash_matches_frozen_contract_fixture(event_type, event_id, expected):
    _, digest = _canonical_event_payload(
        event_id=UUID(event_id),
        event_type=event_type,
        lease_id=UUID(int=1),
        connection_id="rdp-01",
        launch_reference="launch-01",
        guacamole_session_id="tunnel-01",
        ticket_digest="a" * 64,
        browser_session_digest="b" * 64,
        disconnect_reason=None,
    )
    assert digest == expected
