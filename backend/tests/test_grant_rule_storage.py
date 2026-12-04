from datetime import datetime, timedelta
from io import StringIO
from uuid import UUID

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.orm import Session
from test_admin_access import GRANTS, _grant, _group, _hospital, _login
from test_migrations import _alembic_config

from alembic import command
from app.core.config import get_settings
from app.db.models import (
    AccessGroup,
    Hospital,
    HospitalAccessGrant,
    HospitalGrantRule,
    User,
    UserRole,
)


def _migration():
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[1]
        / "alembic/versions/20261204_0037_hospital_grant_rules.py"
    )
    spec = spec_from_file_location("hospital_grant_rule_migration", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_0037_migrates_exact_original_scope_and_resumes_after_backfill(tmp_path, monkeypatch):
    migration = _migration()
    url = f"sqlite:///{(tmp_path / 'migration.db').as_posix()}"
    monkeypatch.setenv("APP_DATABASE_URL", url)
    get_settings.cache_clear()
    config = _alembic_config(url)
    engine = create_engine(url)
    try:
        command.upgrade(config, migration.down_revision)
        with Session(engine) as db, db.begin():
            person = User(name="Synthetic", role=UserRole.OPERATOR)
            team = AccessGroup(name="Synthetic team", name_key="testing")
            db.add_all([person, team])
            db.flush()
            end = datetime(2035, 6, 30, 3, 4, 5, 987654)
            for i, (uid, gid, expiry) in enumerate(
                [
                    (None, team.id, None),
                    (None, team.id, None),
                    (None, team.id, end),
                    (None, team.id, end + timedelta(microseconds=1)),
                    (person.id, None, None),
                ]
            ):
                site = Hospital(
                    name=f"Fixture {i}", external_hospital_id=f"H-{i}", feishu_record_id=f"F-{i}"
                )
                db.add(site)
                db.flush()
                db.execute(
                    insert(HospitalAccessGrant.__table__).values(
                        hospital_id=site.id,
                        user_id=uid,
                        group_id=gid,
                        starts_at=None,
                        expires_at=expiry,
                    )
                )

        with engine.connect() as connection:
            read = text(
                "SELECT id, hospital_id, user_id, group_id, starts_at, expires_at, created_at "
                "FROM hospital_access_grants ORDER BY id"
            )
            original = connection.execute(read).all()
            assert len(original) == 5
        command.upgrade(config, migration.revision)
        with engine.begin() as connection:
            assert connection.execute(read).all() == original
            owners = connection.execute(
                text("SELECT id, rule_id FROM hospital_access_grants ORDER BY id")
            ).all()
            assert len({row.rule_id for row in owners}) == 4
            assert all(row.rule_id is not None for row in owners)
            pairs = connection.execute(
                text(
                    "SELECT g.group_id, g.user_id, g.starts_at, g.expires_at, "
                    "r.group_id, r.user_id, r.starts_at, r.expires_at "
                    "FROM hospital_access_grants g "
                    "JOIN hospital_grant_rules r ON g.rule_id = r.id"
                )
            ).all()
            assert len(pairs) == 5 and all(row[:4] == row[4:] for row in pairs)
            # Simulate the durable state of a MySQL DDL/backfill interruption:
            # structures and parents exist and a subset still lacks its link.
            connection.execute(
                text("UPDATE hospital_access_grants SET rule_id=NULL WHERE id=:id"),
                {"id": owners[0].id},
            )
            connection.exec_driver_sql("DROP INDEX ix_hospital_access_grants_rule")
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                migration.upgrade()
            assert (
                connection.execute(
                    text("SELECT id, rule_id FROM hospital_access_grants ORDER BY id")
                ).all()
                == owners
            )
            assert connection.execute(read).all() == original
            assert connection.scalar(text("SELECT COUNT(*) FROM hospital_grant_rules")) == 4
        command.downgrade(config, migration.down_revision)
        with engine.connect() as connection:
            assert connection.execute(read).all() == original
        command.upgrade(config, migration.revision)
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE hospital_grant_rules SET is_default=0 WHERE id=:id"),
                {"id": owners[0].rule_id},
            )
        with pytest.raises(RuntimeError, match="Retain administrator-defined"):
            command.downgrade(config, migration.down_revision)
        with engine.connect() as connection:
            assert connection.execute(read).all() == original
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == migration.revision
            )
    finally:
        engine.dispose()
        get_settings.cache_clear()


def test_mysql_0037_emits_grouped_backfill_after_ownership_constraints():
    ddl = StringIO()
    migration = _migration()
    with Operations.context(
        MigrationContext.configure(
            dialect_name="mysql", opts={"as_sql": True, "output_buffer": ddl, "literal_binds": True}
        )
    ):
        migration.upgrade()
    sql = ddl.getvalue()
    assert "BINARY(16)" in sql and "DATETIME(6)" in sql
    assert sql.index("ADD CONSTRAINT fk_hospital_access_grants_rule") < sql.index(
        "INSERT INTO hospital_grant_rules"
    )
    assert "GROUP BY hospital_access_grants.user_id, hospital_access_grants.group_id" in sql
    assert " <=> " in sql
    assert "UPDATE hospital_access_grants SET rule_id=" in sql


def test_legacy_writes_keep_rule_ownership_and_preserve_siblings(local_context):
    client, db, _admin = local_context
    _login(client)
    team = _group(client, "Fixture group")
    sites = [_hospital(db, f"Named rule fixture {i}") for i in range(3)]
    source = _grant(client, sites[0], group_id=team)
    result = client.post(
        f"{GRANTS}/batch",
        json={
            "hospital_ids": sites[1:],
            "group_id": team,
            "expected_existing_grants": {},
        },
    )
    assert result.status_code == 200, result.text
    db.expire_all()
    grants = db.scalars(select(HospitalAccessGrant)).all()
    default_id = db.get(HospitalAccessGrant, UUID(source["id"])).rule_id
    assert default_id is not None and {g.rule_id for g in grants} == {default_id}
    parent = db.get(HospitalGrantRule, default_id)
    assert parent.is_default and parent.group_id == UUID(team)
    # Simulate an administrator taking ownership of the migrated default.
    parent.name, parent.is_default = "An intentional rule", False
    db.commit()
    payload = {"action": "RESCHEDULE", "starts_at": None, "expires_at": "2030-04-05T08:00:00Z"}
    path = f"{GRANTS}/{source['id']}"
    preview = client.post(path + "/change-preview", json=payload)
    assert preview.status_code == 200, preview.text
    saved = client.post(
        path + "/change", json={**payload, "preview_token": preview.json()["preview_token"]}
    )
    assert saved.status_code == 200, saved.text
    db.expire_all()
    revised = db.get(HospitalAccessGrant, UUID(source["id"]))
    assert revised.rule_id != default_id
    revised_owner = db.get(HospitalGrantRule, revised.rule_id)
    assert revised_owner.expires_at == revised.expires_at == datetime(2030, 4, 5, 8)
    assert parent.expires_at is None
    assert {g.rule_id for g in grants if g.id != revised.id} == {default_id}
    new_default = revised.rule_id
    client.delete(path).raise_for_status()
    db.expire_all()
    assert db.get(HospitalGrantRule, new_default) is None
    for other in result.json()["items"]:
        client.delete(f"{GRANTS}/{other['grant_id']}").raise_for_status()
    db.expire_all()
    assert db.get(HospitalGrantRule, default_id).name == "An intentional rule"
