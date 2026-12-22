from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from test_admin_access import GRANTS, _enable_hospitals, _grant, _group, _hospital, _login, _member
from test_admin_access import _operator as make_operator

from app.auth import grant_change
from app.auth.hospital_access import has_hospital_access
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    HospitalAccessGrant,
    RemoteEnvironment,
    RemoteSession,
    User,
    UserStatus,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
)


@pytest.fixture
def frozen_clock(monkeypatch):
    now = datetime(2026, 12, 2, 9)
    monkeypatch.setattr(grant_change, "utcnow", lambda: now)
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    return now


def _change_preview(client, grant_id, payload):
    response = client.post(f"{GRANTS}/{grant_id}/change-preview", json=payload)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _confirm(client, grant_id, payload, preview):
    return client.post(
        f"{GRANTS}/{grant_id}/change",
        json={**payload, "preview_token": preview["preview_token"]},
    )


def _people(result, field):
    return {person["user_id"] for person in result[field]}


def test_group_revoke_previews_effective_scope_and_rechecks_changed_membership(
    local_context, frozen_clock, monkeypatch
):
    client, session, _admin = local_context
    _login(client)
    losing, retained, inactive = (
        make_operator(session),
        make_operator(session),
        make_operator(session),
    )
    hospital = _hospital(session, "Impact hospital")
    _enable_hospitals(session, hospital)
    primary = _group(client, "Primary group")
    alternative = _group(client, "Alternative group")
    for member in (losing, retained, inactive):
        client.put(_member(primary, member)).raise_for_status()
    inactive_row = session.get(User, UUID(inactive))
    inactive_row.status = UserStatus.DISABLED
    session.commit()
    rule = _grant(client, hospital, group_id=primary)
    _grant(client, hospital, user_id=retained, expires_at="2026-12-04T09:00:00Z")
    _grant(client, hospital, group_id=alternative)
    operation = {"action": "REVOKE"}
    preview = _change_preview(client, rule["id"], operation)
    assert preview["previous"] == {"starts_at": None, "expires_at": None}
    assert preview["proposed"] is None
    assert _people(preview, "lost") == {losing}
    assert _people(preview, "retained") == {retained}
    assert preview["gained"] == []
    assert len(preview["future_effects"]) == 1
    scheduled = preview["future_effects"][0]
    assert scheduled["at"] == "2026-12-04T09:00:00Z"
    assert _people(scheduled, "lost") == {retained}

    monkeypatch.setattr(grant_change, "utcnow", lambda: frozen_clock + timedelta(seconds=2))
    repeated = _change_preview(client, rule["id"], operation)
    assert repeated["preview_token"] == preview["preview_token"]
    assert repeated["as_of"] != preview["as_of"]

    client.put(_member(alternative, retained)).raise_for_status()
    old = _confirm(client, rule["id"], operation, preview)
    assert old.status_code == 409, old.text
    assert old.json()["error"]["code"] == "HOSPITAL_ACCESS_CHANGE_PREVIEW_STALE"
    assert session.get(HospitalAccessGrant, UUID(rule["id"])) is not None
    assert (
        session.scalar(
            select(AuditLog.id).where(AuditLog.action == "HOSPITAL_ACCESS_GRANT_REVOKED")
        )
        is None
    )
    current = _change_preview(client, rule["id"], operation)
    assert current["future_effects"] == []
    deleted = _confirm(client, rule["id"], operation, current)
    assert deleted.status_code == 200 and deleted.json() == {"changed": True}
    session.expire_all()
    assert not has_hospital_access(session, UUID(losing), UUID(hospital), at=frozen_clock)
    assert has_hospital_access(session, UUID(retained), UUID(hospital), at=frozen_clock)
    assert _confirm(client, rule["id"], operation, current).status_code == 409


def test_reschedule_keeps_grant_id_audits_windows_and_invalidates_batch_expected_dates(
    local_context, frozen_clock
):
    client, session, _admin = local_context
    _login(client)
    user = make_operator(session)
    first, second = _hospital(session, "First"), _hospital(session, "Second")
    _enable_hospitals(session, first, second)
    rule = _grant(client, first, user_id=user, expires_at="2026-12-10T09:00:00Z")
    operation = {
        "action": "RESCHEDULE",
        "starts_at": None,
        "expires_at": "2026-12-06T17:00:00+08:00",
    }
    preview = _change_preview(client, rule["id"], operation)
    assert preview["proposed"] == {"starts_at": None, "expires_at": "2026-12-06T09:00:00Z"}
    assert _people(preview, "retained") == {user}
    assert preview["lost"] == []
    effect = preview["future_effects"][0]
    assert effect["at"] == "2026-12-06T09:00:00Z"
    assert _people(effect, "lost") == {user}
    assert (
        _confirm(client, rule["id"], {**operation, "expires_at": None}, preview).status_code == 409
    )
    assert _confirm(client, rule["id"], operation, preview).json() == {"changed": True}
    row = session.get(HospitalAccessGrant, UUID(rule["id"]))
    assert row.expires_at == datetime(2026, 12, 6, 9)
    assert row.user_id == UUID(user) and row.hospital_id == UUID(first)
    audit = session.scalars(
        select(AuditLog).where(AuditLog.action == "HOSPITAL_ACCESS_GRANT_RESCHEDULED")
    ).one()
    assert audit.object_id == row.id
    assert audit.change_summary["before_expires_at"] == "2026-12-10T09:00:00Z"
    assert audit.change_summary["expires_at"] == "2026-12-06T09:00:00Z"
    saved = client.post(
        f"{GRANTS}/batch",
        json={
            "user_id": user,
            "hospital_ids": [first, second],
            "expected_existing_grants": {first: rule["id"]},
            "expected_existing_windows": {
                first: {"starts_at": None, "expires_at": "2026-12-10T09:00:00Z"}
            },
        },
    )
    assert saved.status_code == 409, saved.text
    assert saved.json()["error"]["code"] == "HOSPITAL_ACCESS_BATCH_PREVIEW_STALE"
    assert session.scalars(select(HospitalAccessGrant)).all() == [row]


def test_activity_counts_owner_grants_but_excludes_temporary_guests(local_context, frozen_clock):
    client, session, _admin = local_context
    _login(client)
    owner, guest, host = (
        UUID(make_operator(session)),
        UUID(make_operator(session)),
        UUID(make_operator(session)),
    )
    hospital = UUID(_hospital(session, "Session hospital"))
    _enable_hospitals(session, str(hospital))
    environment = session.scalar(
        select(RemoteEnvironment.id).where(RemoteEnvironment.hospital_id == hospital)
    )
    team = _group(client, "Affected")
    for operator in (owner, guest):
        client.put(_member(team, str(operator))).raise_for_status()
    rule = _grant(client, str(hospital), group_id=team)
    host_rule = _grant(client, str(hospital), user_id=str(host))
    for index, holder in enumerate((owner, host, host), start=1):
        instance = WorkspaceInstance(
            dedicated_environment_id=environment,
            proxmox_node="synthetic-node",
            proxmox_vm_id=index,
            vm_name=f"Synthetic {index}",
        )
        session.add(instance)
        session.flush()
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=environment,
            user_id=holder,
            status=WorkspaceLeaseStatus.IN_USE,
            started_at=frozen_clock,
            expected_end_at=frozen_clock + timedelta(hours=1),
        )
        session.add(lease)
        session.flush()
        remote = RemoteSession(lease_id=lease.id, guacamole_session_id=f"synthetic-{index}")
        session.add(remote)
        session.flush()
        if holder != host:
            continue
        session.add(
            WorkspaceCollaboration(
                lease_id=lease.id,
                instance_id=instance.id,
                remote_session_id=remote.id,
                active_parent_id=remote.id,
                launch_reference="synthetic",
                original_tunnel_id=f"synthetic-{index}",
                owner_user_id=host,
                owner_auth_session_id=uuid4(),
                guest_user_id=guest,
                guest_auth_session_id=uuid4(),
                guest_left_at=None if index == 2 else frozen_clock,
                state="active",
                invitation_expires_at=lease.expected_end_at,
            )
        )
    session.commit()

    operation = {"action": "REVOKE"}
    preview = _change_preview(client, rule["id"], operation)
    assert _people(preview, "lost") == {str(owner), str(guest)}
    assert preview["affected_active_leases"] == 1
    assert preview["affected_active_collaborations"] == 0
    host_preview = _change_preview(client, host_rule["id"], operation)
    assert host_preview["affected_active_collaborations"] == 2


def test_change_validation_distinguishes_revoke_from_explicit_unlimited_window(local_context):
    client, session, _admin = local_context
    _login(client)
    user = make_operator(session)
    first = _hospital(session, "First")
    rule = _grant(client, first, user_id=user)
    path = f"{GRANTS}/{rule['id']}/change-preview"
    for body in (
        {"action": "REVOKE", "expires_at": None},
        {"action": "RESCHEDULE", "expires_at": None},
        {"action": "RESCHEDULE", "starts_at": None, "expires_at": "2026-12-02T00:00:00"},
        {
            "action": "RESCHEDULE",
            "starts_at": "2026-12-01T17:00:00+08:00",
            "expires_at": "2026-12-01T09:00:00Z",
        },
        {"action": "REVOKE", "user_id": user},
    ):
        response = client.post(path, json=body)
        assert response.status_code == 422, response.text
    operation = {"action": "RESCHEDULE", "starts_at": None, "expires_at": None}
    preview = _change_preview(client, rule["id"], operation)
    assert _confirm(client, rule["id"], operation, preview).json() == {"changed": False}
