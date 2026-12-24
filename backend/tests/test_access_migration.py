from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from test_workspace_leases import _seed
from test_workspace_leases import workspace_db as workspace_db

from app.auth.access_migration import (
    ACTION,
    GRANTS_HEAD,
    GROUP_ID,
    LEGACY_HEAD,
    AccessMigrationBlocked,
    apply_legacy_scope,
    read_legacy_scope,
)
from app.auth.hospital_access import hospital_grant_predicate
from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    EnvironmentType,
    Hospital,
    HospitalAccessGrant,
    HospitalGrantRule,
    RemoteEnvironment,
    RemoteEnvironmentStatus,
    User,
    UserStatus,
    WorkspaceLease,
    WorkspaceLeaseStatus,
    WorkspacePolicy,
    utcnow,
)


def _set_head(session, head):
    session.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(36))"))
    session.execute(text("DELETE FROM alembic_version"))
    session.execute(text("INSERT INTO alembic_version VALUES (:head)"), {"head": head})


def _new_directory_entry(session, *, active=True):
    key = str(uuid4())
    operator = User(name="synthetic", status=UserStatus.ACTIVE if active else UserStatus.DISABLED)
    hospital = Hospital(
        external_hospital_id=key, feishu_record_id=key, name="synthetic", enabled=active
    )
    session.add_all([operator, hospital])
    session.flush()
    session.add(
        RemoteEnvironment(
            hospital_id=hospital.id,
            name="synthetic",
            environment_type=EnvironmentType.TEST,
            workspace_policy=WorkspacePolicy.DEDICATED,
            status=RemoteEnvironmentStatus.ENABLED,
        )
    )
    session.commit()
    return operator.id, hospital.id


@pytest.mark.parametrize("head", [GRANTS_HEAD, "20261222_0039", "20261224_0040"])
def test_scope_import_preserves_exact_legacy_sets_without_future_access(workspace_db, head):
    operator, admin, env, _, _ = _seed(workspace_db)
    with workspace_db() as session:
        _set_head(session, LEGACY_HEAD)
        _new_directory_entry(session, active=False)
        plan = read_legacy_scope(session)
        assert plan.user_ids == (operator.id,)
        assert plan.hospital_ids == (env.hospital_id,)
        with pytest.raises(AccessMigrationBlocked, match="ACCESS_BASELINE_MIGRATION_REQUIRED"):
            apply_legacy_scope(session, expected_snapshot=plan.sha256)
        session.rollback()
        _set_head(session, head)
        session.commit()
        result = apply_legacy_scope(session, expected_snapshot=plan.sha256)
        assert result == {"status": "IMPORTED", **plan.receipt()}
        assert (
            apply_legacy_scope(session, expected_snapshot=plan.sha256)["status"]
            == "ALREADY_IMPORTED"
        )
        (audit,) = session.scalars(select(AuditLog).where(AuditLog.action == ACTION)).all()
        assert audit.object_id == GROUP_ID and audit.change_summary == plan.receipt()
        if head != GRANTS_HEAD:
            grant = session.scalars(select(HospitalAccessGrant)).one()
            rule = session.scalars(select(HospitalGrantRule)).one()
            assert grant.rule_id == rule.id
            assert grant.group_id == rule.group_id == GROUP_ID
            assert rule.is_default and grant.hospital_id == env.hospital_id
        assert session.scalar(
            select(hospital_grant_predicate(operator.id, env.hospital_id, utcnow()))
        )
        assert not session.scalar(
            select(hospital_grant_predicate(admin.id, env.hospital_id, utcnow()))
        )
    with workspace_db() as session:
        new_operator, new_hospital = _new_directory_entry(session)
        assert not session.scalar(
            select(hospital_grant_predicate(operator.id, new_hospital, utcnow()))
        )
        assert not session.scalar(
            select(hospital_grant_predicate(new_operator, env.hospital_id, utcnow()))
        )
        with pytest.raises(AccessMigrationBlocked, match="ACCESS_BASELINE_SNAPSHOT_CHANGED"):
            apply_legacy_scope(session, expected_snapshot=plan.sha256)


def test_import_requires_a_quiet_pre_enforcement_stage(workspace_db, monkeypatch):
    operator, _, env, instance, _ = _seed(workspace_db)
    with workspace_db() as session:
        _set_head(session, GRANTS_HEAD)
        session.add(
            WorkspaceLease(
                id=uuid4(),
                user_id=operator.id,
                workspace_instance_id=instance.id,
                remote_environment_id=env.id,
                status=WorkspaceLeaseStatus.LEASED,
                reason="synthetic",
                started_at=utcnow(),
                expected_end_at=utcnow() + timedelta(hours=1),
            )
        )
        session.commit()
        preview = read_legacy_scope(session)
        with pytest.raises(AccessMigrationBlocked, match="ACCESS_BASELINE_ACTIVITY_PRESENT"):
            apply_legacy_scope(session, expected_snapshot=preview.sha256)
        session.rollback()
        monkeypatch.setattr(get_settings(), "hospital_access_enforced", True)
        with pytest.raises(AccessMigrationBlocked, match="ACCESS_BASELINE_ENFORCEMENT_ACTIVE"):
            apply_legacy_scope(session, expected_snapshot=preview.sha256)
