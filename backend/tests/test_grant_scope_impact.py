from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import event, select
from sqlalchemy.dialects import mysql
from test_admin_access import _enable_hospitals, _hospital

from app.auth.grant_change import GrantWindow
from app.auth.grant_scope_impact import ScopeRuleEdit, scope_impact
from app.core.config import get_settings
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    Hospital,
    HospitalAccessGrant,
    LdapIdentityState,
    RemoteEnvironment,
    RemoteSession,
    User,
    UserRole,
    UserStatus,
    WorkspaceCollaboration,
    WorkspaceInstance,
    WorkspaceLease,
    WorkspaceLeaseStatus,
)

AT = datetime(2026, 12, 4, 5)
OPEN = GrantWindow(starts_at=None, expires_at=None)


def _users(db, *names):
    rows = [User(name=name, role=UserRole.OPERATOR) for name in names]
    db.add_all(rows)
    db.flush()
    return [row.id for row in rows]


def _group(db, name, members):
    group = AccessGroup(name=name, name_key=name)
    db.add(group)
    db.flush()
    db.add_all(AccessGroupMember(group_id=group.id, user_id=uid) for uid in members)
    db.flush()
    return group.id


def _person_ids(people):
    return {person.user_id for person in people}


def test_scope_transfer_uses_all_sources_and_binds_effective_members(local_context, monkeypatch):
    _, db, admin = local_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    hospital = UUID(_hospital(db, "Scope transfer hospital"))
    _enable_hospitals(db, str(hospital))
    old, common, new, direct, other_group, disabled = _users(
        db, "Old", "Common", "New", "Direct", "Other", "Disabled"
    )
    db.get(User, disabled).status = UserStatus.DISABLED
    source = _group(db, "source", [old, common, direct, other_group, disabled, admin.id])
    target = _group(db, "target", [new, common])
    alternative = _group(db, "alternative", [other_group])
    direct_rule = HospitalAccessGrant(user_id=direct, hospital_id=hospital)
    db.add_all(
        [
            HospitalAccessGrant(group_id=source, hospital_id=hospital),
            HospitalAccessGrant(group_id=alternative, hospital_id=hospital),
            direct_rule,
        ]
    )
    db.commit()
    edits = [ScopeRuleEdit(None, source, OPEN, None), ScopeRuleEdit(None, target, None, OPEN)]
    result, facts = scope_impact(db, hospital, edits, AT)
    assert _person_ids(result.lost) == {old}
    assert _person_ids(result.retained) == {common, direct, other_group}
    assert _person_ids(result.gained) == {new}
    assert scope_impact(db, hospital, edits, AT + timedelta(seconds=1)) == (result, facts)
    # An alternative's period and a destination's membership are both confirmation facts.
    direct_rule.expires_at = AT + timedelta(days=1)
    db.commit()
    same_result, different_facts = scope_impact(db, hospital, edits, AT)
    assert same_result == result
    assert different_facts != facts
    db.add(AccessGroupMember(group_id=target, user_id=old))
    db.commit()
    moved, newer_facts = scope_impact(db, hospital, edits, AT)
    assert moved.lost == []
    assert old in _person_ids(moved.retained)
    assert newer_facts != different_facts


def test_scope_uses_half_open_windows_and_disabled_groups(local_context, monkeypatch):
    _, db, _ = local_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    hospital = UUID(_hospital(db, "Scope window hospital"))
    _enable_hospitals(db, str(hospital))
    old, new = _users(db, "Old", "New")
    target = _group(db, "target", [new])
    old_window = GrantWindow(starts_at=None, expires_at=AT)
    new_window = GrantWindow(starts_at=AT, expires_at=None)
    db.add(HospitalAccessGrant(user_id=old, hospital_id=hospital, expires_at=AT))
    db.commit()
    edits = [
        ScopeRuleEdit(old, None, old_window, None),
        ScopeRuleEdit(None, target, None, new_window),
    ]
    before, _ = scope_impact(db, hospital, edits, AT - timedelta(microseconds=1))
    assert _person_ids(before.lost) == {old} and not before.gained
    on_boundary, _ = scope_impact(db, hospital, edits, AT)
    assert not on_boundary.lost and _person_ids(on_boundary.gained) == {new}
    db.get(AccessGroup, target).enabled = False
    db.commit()
    disabled, _ = scope_impact(db, hospital, edits, AT)
    assert not disabled.lost and not disabled.gained
    db.get(AccessGroup, target).enabled = True
    db.commit()
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", False)
    unenforced, _ = scope_impact(db, hospital, edits, AT)
    assert not unenforced.gained and not unenforced.lost


def test_activity_only_counts_net_losing_owners_or_participating_guests(local_context, monkeypatch):
    _, db, _ = local_context
    monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
    hospital = UUID(_hospital(db, "Scope session hospital"))
    _enable_hospitals(db, str(hospital))
    env = db.scalar(select(RemoteEnvironment.id).where(RemoteEnvironment.hospital_id == hospital))
    old, common, guest = _users(db, "Old", "Common", "Guest")
    source = _group(db, "source", [old, common, guest])
    target = _group(db, "target", [common])
    db.add(HospitalAccessGrant(group_id=source, hospital_id=hospital))
    db.add(
        LdapIdentityState(
            user_id=guest,
            directory_id=str(uuid4()),
            object_guid=uuid4(),
            self_enrolled_at=AT,
            login_name="guest@fixture.example",
        )
    )
    for number, holder in enumerate([old, common, common], start=1):
        instance = WorkspaceInstance(
            dedicated_environment_id=env,
            proxmox_node="test-node",
            proxmox_vm_id=number,
            vm_name=f"Fixture {number}",
        )
        db.add(instance)
        db.flush()
        lease = WorkspaceLease(
            workspace_instance_id=instance.id,
            remote_environment_id=env,
            user_id=holder,
            status=WorkspaceLeaseStatus.DISCONNECTED
            if holder == old
            else WorkspaceLeaseStatus.IN_USE,
            started_at=AT,
            expected_end_at=AT + timedelta(hours=1),
        )
        db.add(lease)
        db.flush()
        if holder == common:
            remote = RemoteSession(lease_id=lease.id, guacamole_session_id=f"synthetic-{number}")
            db.add(remote)
            db.flush()
            db.add(
                WorkspaceCollaboration(
                    lease_id=lease.id,
                    instance_id=instance.id,
                    remote_session_id=remote.id,
                    active_parent_id=remote.id,
                    launch_reference="synthetic",
                    original_tunnel_id=f"synthetic-{number}",
                    owner_user_id=holder,
                    owner_auth_session_id=uuid4(),
                    guest_user_id=guest,
                    guest_auth_session_id=uuid4(),
                    guest_left_at=AT if number == 3 else None,
                    state="active",
                    invitation_expires_at=lease.expected_end_at,
                )
            )
    db.commit()

    edits = [ScopeRuleEdit(None, source, OPEN, None), ScopeRuleEdit(None, target, None, OPEN)]
    compiled = []

    def record(statement):
        compiled.append(str(statement.statement.compile(dialect=mysql.dialect())))

    event.listen(db, "do_orm_execute", record)
    try:
        preview, before_facts = scope_impact(db, hospital, edits, AT)
        assert compiled and all("LOCK IN SHARE MODE" not in sql for sql in compiled)
        compiled.clear()
        assert scope_impact(db, hospital, edits, AT, locked=True) == (preview, before_facts)
        assert compiled and all("LOCK IN SHARE MODE" in sql for sql in compiled)
        assert any(sql.count("LOCK IN SHARE MODE") >= 2 for sql in compiled)
    finally:
        event.remove(db, "do_orm_execute", record)
    assert _person_ids(preview.lost) == {old, guest}
    assert _person_ids(preview.retained) == {common}
    assert (preview.affected_active_leases, preview.affected_active_collaborations) == (1, 1)
    db.get(Hospital, hospital).enabled = False
    db.commit()
    unready, _ = scope_impact(db, hospital, edits, AT)
    assert unready.lost == unready.gained == unready.retained == []
    # The legacy lease holder is still governed by grant loss. The self-enrolled
    # guest already lacked lease eligibility for this disabled hospital.
    assert (unready.affected_active_leases, unready.affected_active_collaborations) == (1, 0)
