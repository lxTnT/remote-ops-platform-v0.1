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


@pytest.mark.parametrize(
    "branch", ["connect_normal", "connect_releasing", "disconnect_normal", "disconnect_delayed"]
)
@pytest.mark.parametrize("advance_current", [False, True])
def test_first_event_response_preserves_accepted_generation(
    guacamole_db, monkeypatch, branch, advance_current
):
    from app.core.config import Settings
    from app.db.models import WorkspaceLease
    from app.guacamole import service
    from app.tasks.guacamole_revoke import run_revoke_once

    _, _, admin, environment, instance = _seed(guacamole_db)
    with _app(
        guacamole_db, user=admin, provider=FakeGuacamoleProvider(), event_authorized=True
    ) as client:
        lease = _acquire(client, environment.id)
        lease_id = UUID(lease["id"])
        launch = _launch(client, str(lease_id)).json()

        def payload(kind):
            return _v1_event_payload(
                launch=launch,
                connection_id=instance.guacamole_connection_id,
                session_id="generation-witness",
                event_type=kind,
            )

        if branch == "disconnect_normal":
            result = client.post("/api/v1/guacamole/events/connect", json=payload("CONNECT"))
            assert result.status_code == 200, result.text
        if branch != "connect_normal":
            result = client.post(
                f"/api/v1/leases/{lease_id}/force-release",
                json={"reason": "synthetic generation regression", "confirmed": True},
            )
            assert result.status_code == 200, result.text
            with guacamole_db() as session:
                run_revoke_once(
                    session,
                    FakeGuacamoleProvider(),
                    settings=Settings(database_url="sqlite:///ignored"),
                )
        with guacamole_db() as session:
            accepted = session.get(WorkspaceLease, lease_id).release_generation
        # Completion seams keep the real event path and receipt writes, but model
        # a later generation without adding a production state-machine transition.
        if advance_current and branch != "connect_releasing":
            name = "mark_in_use" if branch == "connect_normal" else "complete_release"
            original = getattr(service, name)

            def advance(session, *args, **kwargs):
                result = original(session, *args, **kwargs)
                result.release_generation = (accepted or 0) + 7
                session.commit()
                return result

            monkeypatch.setattr(service, name, advance)
        event_type = "CONNECT" if branch.startswith("connect") else "DISCONNECT"
        body = payload(event_type)
        response = client.post(f"/api/v1/guacamole/events/{event_type.lower()}", json=body)
        assert response.status_code == 200, response.text
        with guacamole_db() as session:
            receipt = session.scalar(
                select(GuacamoleEventReceipt).where(
                    GuacamoleEventReceipt.event_id == UUID(body["event_id"])
                )
            )
            current = session.get(WorkspaceLease, lease_id).release_generation
            assert receipt.accepted_release_generation == accepted
        assert response.json()["accepted_release_generation"] == accepted
        assert response.json()["current_release_generation"] == current
        replay = client.post(f"/api/v1/guacamole/events/{event_type.lower()}", json=body)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] is True
        assert replay.json()["accepted_release_generation"] == accepted
        assert replay.json()["current_release_generation"] == current
