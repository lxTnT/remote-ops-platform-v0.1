from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from alembic import command
from app.auth.access_migration import (
    ACTION,
    GROUP_ID,
    AccessMigrationBlocked,
    apply_legacy_scope,
    read_legacy_scope,
)
from app.auth.hospital_access import (
    access_group_name_key,
    active_hospital_grants,
    hospital_grant_predicate,
    hospital_scope_filter,
)
from app.core.config import get_settings
from app.db.base import Base
from app.db.models import (
    AccessGroup,
    AccessGroupMember,
    AuditLog,
    Hospital,
    HospitalAccessGrant,
    User,
    UserRole,
    UserStatus,
)

AT = datetime(2026, 11, 25, 8)
TABLES = ["access_groups", "access_group_memberships", "hospital_access_grants"]


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    tables = [Base.metadata.tables[name] for name in ("users", "hospitals", *TABLES)]
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            Base.metadata.create_all(connection, tables=tables)
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def _group(name: str, *, enabled: bool = True) -> AccessGroup:
    return AccessGroup(name=name, name_key=access_group_name_key(name), enabled=enabled)


def _hospital(suffix: str) -> Hospital:
    return Hospital(name=f"测试医院 {suffix}", external_hospital_id=f"synthetic-{suffix}")


def _visible(session: Session, user_id: UUID, at: datetime = AT) -> set[UUID]:
    return set(
        session.scalars(
            select(Hospital.id).where(hospital_grant_predicate(user_id, Hospital.id, at))
        )
    )


def test_scope_can_correlate_user_and_hospital_in_the_same_query(db, monkeypatch):
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "true")
    get_settings.cache_clear()
    try:
        east, west = _hospital("east"), _hospital("west")
        grouped, direct, neither = (User(name=label) for label in ("grouped", "direct", "neither"))
        admin = User(name="admin", role=UserRole.ADMIN)
        group = _group("east")
        db.add_all([east, west, grouped, direct, neither, admin, group])
        db.flush()
        db.add_all(
            [
                AccessGroupMember(user_id=grouped.id, group_id=group.id),
                HospitalAccessGrant(hospital_id=east.id, group_id=group.id),
                HospitalAccessGrant(hospital_id=west.id, user_id=direct.id),
            ]
        )
        db.flush()
        statement = select(User.id, Hospital.id).join(
            Hospital, hospital_scope_filter(User.id, Hospital.id, at=AT)
        )
        assert set(db.execute(statement)) == {
            (grouped.id, east.id),
            (direct.id, west.id),
            (admin.id, east.id),
            (admin.id, west.id),
        }
        group.enabled = False
        db.flush()
        assert set(db.execute(statement)) == {
            (direct.id, west.id),
            (admin.id, east.id),
            (admin.id, west.id),
        }
    finally:
        get_settings.cache_clear()


def test_candidate_grants_merge_by_hospital_and_show_each_active_source(db: Session) -> None:
    operator, other = User(name="测试运维"), User(name="其他运维")
    primary, support, paused = _group("日常"), _group("援助"), _group("暂停", enabled=False)
    main, emergency, hidden = _hospital("A"), _hospital("B"), _hospital("C")
    db.add_all([operator, other, primary, support, paused, main, emergency, hidden])
    db.flush()
    db.add_all(
        [
            AccessGroupMember(user_id=operator.id, group_id=group.id)
            for group in (primary, support, paused)
        ]
        + [
            HospitalAccessGrant(hospital_id=main.id, group_id=primary.id),
            HospitalAccessGrant(hospital_id=main.id, group_id=support.id),
            HospitalAccessGrant(hospital_id=main.id, user_id=operator.id),
            HospitalAccessGrant(
                hospital_id=emergency.id,
                user_id=operator.id,
                starts_at=AT,
                expires_at=AT + timedelta(hours=1),
            ),
            HospitalAccessGrant(hospital_id=hidden.id, group_id=paused.id),
            HospitalAccessGrant(hospital_id=hidden.id, user_id=other.id),
        ]
    )
    db.flush()

    assert _visible(db, operator.id) == {main.id, emergency.id}
    assert _visible(db, other.id) == {hidden.id}
    assert _visible(db, uuid4()) == set()
    assert _visible(db, operator.id, AT - timedelta(microseconds=1)) == {main.id}
    assert _visible(db, operator.id, AT + timedelta(hours=1)) == {main.id}
    assert _visible(db, operator.id, AT.replace(tzinfo=timezone.utc)) == {main.id, emergency.id}
    candidate_offset = timezone(timedelta(hours=8))
    local_start = AT.replace(tzinfo=timezone.utc).astimezone(candidate_offset)
    assert _visible(db, operator.id, local_start) == {main.id, emergency.id}
    assert _visible(db, operator.id, AT + timedelta(microseconds=1)) == {main.id, emergency.id}
    assert db.scalar(select(hospital_grant_predicate(operator.id, hidden.id, AT))) is False

    rows = db.execute(active_hospital_grants(operator.id, AT)).all()
    assert {(grant.hospital_id, group_name) for grant, group_name in rows} == {
        (main.id, None),
        (main.id, primary.name),
        (main.id, support.name),
        (emergency.id, None),
    }

    primary.enabled = False
    db.delete(db.get(AccessGroupMember, (support.id, operator.id)))
    db.flush()
    assert _visible(db, operator.id) == {main.id, emergency.id}
    operator.status = UserStatus.DISABLED
    db.flush()
    assert _visible(db, operator.id) == set()


@pytest.mark.parametrize(
    "violation", ["no_principal", "dual_principal", "bad_interval", "missing_hospital"]
)
def test_schema_rejects_invalid_grants(db: Session, violation: str) -> None:
    user, group, hospital = User(name="测试运维"), _group("值班"), _hospital("A")
    db.add_all([user, group, hospital])
    db.flush()

    grant = HospitalAccessGrant(hospital_id=hospital.id, user_id=user.id)
    if violation == "no_principal":
        grant.user_id = None
    elif violation == "dual_principal":
        grant.group_id = group.id
    elif violation == "bad_interval":
        grant.starts_at = grant.expires_at = AT
    else:
        grant.hospital_id = uuid4()
    db.add(grant)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_duplicate_normalized_names_and_principal_grants_are_rejected(db: Session) -> None:
    user, group, hospital = User(name="测试运维"), _group("Care Team"), _hospital("A")
    db.add_all([user, group, hospital])
    db.flush()
    db.add_all(
        [
            HospitalAccessGrant(hospital_id=hospital.id, user_id=user.id),
            HospitalAccessGrant(hospital_id=hospital.id, group_id=group.id),
        ]
    )
    db.commit()

    for duplicate in (
        _group("  ＣＡＲＥ team  "),
        HospitalAccessGrant(hospital_id=hospital.id, user_id=user.id),
        HospitalAccessGrant(hospital_id=hospital.id, group_id=group.id),
    ):
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(duplicate)
            db.flush()

    assert len(db.scalars(select(AccessGroup)).all()) == 1
    assert len(db.scalars(select(HospitalAccessGrant)).all()) == 2


def _shape(engine: Engine, name: str) -> tuple[object, ...]:
    schema = inspect(engine)
    columns = [
        (column["name"], str(column["type"]), column["nullable"], column["default"])
        for column in schema.get_columns(name)
    ]
    return (
        columns,
        schema.get_pk_constraint(name),
        schema.get_foreign_keys(name),
        schema.get_unique_constraints(name),
        schema.get_check_constraints(name),
        schema.get_indexes(name),
    )


def test_access_schema_migration_preserves_existing_rows_and_prevents_data_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{(tmp_path / 'access.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    engine = create_engine(url)
    model_engine = create_engine("sqlite://")
    try:
        command.upgrade(config, "20261124_0029")
        with Session(engine) as session:
            user, hospital = User(name="既有测试账号"), _hospital("existing")
            session.add_all([user, hospital])
            session.flush()
            user_id, hospital_id = user.id, hospital.id
            session.commit()

        command.upgrade(config, "20261125_0030")
        Base.metadata.create_all(
            model_engine,
            tables=[Base.metadata.tables[name] for name in ("users", "hospitals", *TABLES)],
        )
        for table in TABLES:
            assert _shape(engine, table) == _shape(model_engine, table)

        with Session(engine) as session:
            assert session.get(User, user_id) is not None
            assert session.get(Hospital, hospital_id) is not None
            group = _group("试用组")
            session.add(group)
            session.commit()
            group_id = group.id

        with pytest.raises(RuntimeError, match="forward-compatible release"):
            command.downgrade(config, "20261124_0029")
        with Session(engine) as session:
            group = session.get(AccessGroup, group_id)
            assert group is not None
            session.delete(group)
            session.commit()

        command.downgrade(config, "20261124_0029")
        assert set(TABLES).isdisjoint(inspect(engine).get_table_names())
        command.upgrade(config, "20261125_0030")
        with Session(engine) as session:
            assert session.get(User, user_id) is not None
            assert session.get(Hospital, hospital_id) is not None
            assert not session.scalars(select(AccessGroup)).all()
    finally:
        get_settings.cache_clear()
        model_engine.dispose()
        engine.dispose()


def test_mysql_grant_ddl_keeps_check_columns_free_of_explicit_foreign_key_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = StringIO()
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"), output_buffer=output)
    monkeypatch.setenv("APP_DATABASE_URL", "mysql+pymysql://fixture:fixture@127.0.0.1/fixture")
    get_settings.cache_clear()
    try:
        command.upgrade(config, "20261124_0029:20261125_0030", sql=True)
    finally:
        get_settings.cache_clear()

    model_statement = str(
        CreateTable(Base.metadata.tables["hospital_access_grants"]).compile(dialect=mysql.dialect())
    )
    migration_statement = output.getvalue().split("CREATE TABLE hospital_access_grants (", 1)[1]
    migration_statement = migration_statement.split(";", 1)[0]
    for statement in (model_statement, migration_statement):
        assert "BINARY(16)" in statement
        assert "CURRENT_TIMESTAMP(6)" in statement
        assert "CHECK ((user_id IS NOT NULL AND group_id IS NULL)" in statement
        assert "FOREIGN KEY(user_id) REFERENCES users (id)," in statement
        assert "FOREIGN KEY(group_id) REFERENCES access_groups (id)" in statement
        assert "REFERENCES access_groups (id) ON DELETE" not in statement


def test_clean_domain_schema_records_an_empty_baseline_before_enforcement(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'clean-domain.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    monkeypatch.setenv("APP_HOSPITAL_ACCESS_ENFORCED", "false")
    monkeypatch.setenv("APP_LDAP_SELF_SERVICE_ENABLED", "true")
    get_settings.cache_clear()
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    engine = create_engine(url)
    try:
        command.upgrade(config, "20261126_0031")
        with Session(engine) as session:
            snapshot = read_legacy_scope(session)
            assert snapshot.user_ids == snapshot.hospital_ids == ()
            with pytest.raises(
                AccessMigrationBlocked, match="ACCESS_BASELINE_DOMAIN_SELF_SERVICE_ACTIVE"
            ):
                apply_legacy_scope(session, expected_snapshot=snapshot.sha256)
            session.rollback()
            assert session.get(AccessGroup, GROUP_ID) is None

            monkeypatch.setattr(get_settings(), "ldap_self_service_enabled", False)
            assert apply_legacy_scope(session, expected_snapshot=snapshot.sha256) == {
                "status": "IMPORTED",
                **snapshot.receipt(),
            }
            assert apply_legacy_scope(session, expected_snapshot=snapshot.sha256)["status"] == (
                "ALREADY_IMPORTED"
            )
            group = session.get(AccessGroup, GROUP_ID)
            assert group is not None and group.enabled
            (audit,) = session.scalars(select(AuditLog).where(AuditLog.action == ACTION)).all()
            assert audit.object_id == GROUP_ID and audit.change_summary == snapshot.receipt()
            assert session.scalars(select(AccessGroupMember)).all() == []
            assert session.scalars(select(HospitalAccessGrant)).all() == []
    finally:
        get_settings.cache_clear()
        engine.dispose()
