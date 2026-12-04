"""Give hospital grants persistent, named rule ownership without changing access."""

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

from alembic import op
from app.db.types import UUIDBinary

revision = "20261204_0037"
down_revision = "20261127_0036"
branch_labels = depends_on = None

RULES = "hospital_grant_rules"
GRANTS = "hospital_access_grants"
RULE_FK = "fk_hospital_access_grants_rule"
RULE_INDEX = "ix_hospital_access_grants_rule"


def _tables():
    def scope_columns():
        return [
            sa.column("id", UUIDBinary()),
            sa.column("user_id", UUIDBinary()),
            sa.column("group_id", UUIDBinary()),
            sa.column("starts_at", DATETIME(fsp=6)),
            sa.column("expires_at", DATETIME(fsp=6)),
        ]

    rules = sa.table(
        RULES,
        *scope_columns(),
        sa.column("name", sa.String()),
        sa.column("is_default", sa.Boolean()),
    )
    grants = sa.table(GRANTS, *scope_columns(), sa.column("rule_id", UUIDBinary()))
    return rules, grants


def _same_scope(left, right):
    return sa.and_(
        *(
            left[key].is_not_distinct_from(right[key])
            for key in ("user_id", "group_id", "starts_at", "expires_at")
        )
    )


def _backfill():
    rules, grants = _tables()
    # One deterministic parent per exact subject/window, including open ends and
    # microseconds. MySQL autocommits each migration statement, so both writes
    # can be replayed after process loss without assigning any new grant IDs.
    fields = [grants.c[key] for key in ("user_id", "group_id", "starts_at", "expires_at")]
    scopes = (
        sa.select(sa.func.min(grants.c.id).label("first_id"), *fields).group_by(*fields).subquery()
    )
    users = sa.table("users", sa.column("id", UUIDBinary()), sa.column("name", sa.String()))
    groups = sa.table(
        "access_groups", sa.column("id", UUIDBinary()), sa.column("name", sa.String())
    )
    parent_name = sa.func.substr(
        sa.func.coalesce(users.c.name, groups.c.name), 1, 110
    ) + sa.literal(" · 默认授权")
    missing = (
        sa.select(
            scopes.c.first_id,
            parent_name,
            scopes.c.user_id,
            scopes.c.group_id,
            scopes.c.starts_at,
            scopes.c.expires_at,
            sa.true(),
        )
        .select_from(
            scopes.outerjoin(users, users.c.id == scopes.c.user_id)
            .outerjoin(groups, groups.c.id == scopes.c.group_id)
            .outerjoin(rules, sa.and_(rules.c.is_default.is_(True), _same_scope(scopes.c, rules.c)))
        )
        .where(rules.c.id.is_(None))
    )
    op.execute(
        rules.insert().from_select(
            ["id", "name", "user_id", "group_id", "starts_at", "expires_at", "is_default"], missing
        )
    )
    owner = (
        sa.select(rules.c.id)
        .where(rules.c.is_default.is_(True), _same_scope(rules.c, grants.c))
        .scalar_subquery()
    )
    op.execute(grants.update().where(grants.c.rule_id.is_(None)).values(rule_id=owner))


def _verify_backfill():
    bind = op.get_bind()
    rules, grants = _tables()
    wrong_child = (
        sa.select(1)
        .select_from(grants.outerjoin(rules, grants.c.rule_id == rules.c.id))
        .where(sa.or_(rules.c.id.is_(None), ~_same_scope(rules.c, grants.c)))
    )
    empty_parent = (
        sa.select(1)
        .select_from(rules)
        .where(~sa.select(1).select_from(grants).where(grants.c.rule_id == rules.c.id).exists())
    )
    duplicate = (
        sa.select(1)
        .select_from(rules)
        .group_by(rules.c.user_id, rules.c.group_id, rules.c.starts_at, rules.c.expires_at)
        .having(sa.func.count() > 1)
    )
    if any(bind.scalar(query.limit(1)) for query in (wrong_child, empty_parent, duplicate)):
        raise RuntimeError("Hospital grant ownership backfill does not match original grants")


def _create_rules():
    op.create_table(
        RULES,
        sa.Column("id", UUIDBinary(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column(
            "user_id", UUIDBinary(), sa.ForeignKey("users.id", name="fk_hospital_grant_rules_user")
        ),
        sa.Column(
            "group_id",
            UUIDBinary(),
            sa.ForeignKey("access_groups.id", name="fk_hospital_grant_rules_group"),
        ),
        sa.Column("starts_at", DATETIME(fsp=6)),
        sa.Column("expires_at", DATETIME(fsp=6)),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default="0"),
        sa.CheckConstraint(
            "(user_id IS NOT NULL AND group_id IS NULL) "
            "OR (user_id IS NULL AND group_id IS NOT NULL)",
            name="ck_hospital_grant_rules_principal",
        ),
        sa.CheckConstraint(
            "starts_at IS NULL OR expires_at IS NULL OR starts_at < expires_at",
            name="ck_hospital_grant_rules_window",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
    )


def upgrade():
    context = op.get_context()
    offline = context.as_sql
    bind = op.get_bind()
    sqlite = context.dialect.name == "sqlite"
    if offline or not sa.inspect(bind).has_table(RULES):
        _create_rules()
    for table, name, key in (
        (RULES, "ix_hospital_grant_rules_user", "user_id"),
        (RULES, "ix_hospital_grant_rules_group", "group_id"),
    ):
        if offline or name not in {idx["name"] for idx in sa.inspect(bind).get_indexes(table)}:
            op.create_index(name, table, [key])
    if offline or "rule_id" not in {col["name"] for col in sa.inspect(bind).get_columns(GRANTS)}:
        if sqlite:
            op.execute(
                sa.text(
                    "ALTER TABLE hospital_access_grants ADD COLUMN rule_id BLOB "
                    "CONSTRAINT fk_hospital_access_grants_rule REFERENCES hospital_grant_rules (id)"
                )
            )
        else:
            op.add_column(GRANTS, sa.Column("rule_id", UUIDBinary(), nullable=True))
    if offline or RULE_INDEX not in {idx["name"] for idx in sa.inspect(bind).get_indexes(GRANTS)}:
        op.create_index(RULE_INDEX, GRANTS, ["rule_id"])
    if not sqlite and (
        offline or RULE_FK not in {fk["name"] for fk in sa.inspect(bind).get_foreign_keys(GRANTS)}
    ):
        op.create_foreign_key(RULE_FK, GRANTS, RULES, ["rule_id"], ["id"])
    if not offline:
        from app.hospital_grant_rule_schema import require_hospital_grant_rule_schema

        require_hospital_grant_rule_schema(sa.inspect(bind), revision)
        rules, _ = _tables()
        if bind.scalar(
            sa.select(1).select_from(rules).where(rules.c.is_default.is_(False)).limit(1)
        ):
            raise RuntimeError("Unexpected administrator-defined hospital rule before upgrade")
    _backfill()
    if not offline:
        _verify_backfill()


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Hospital rule downgrade requires an online ownership check")
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table(RULES):
        rules, _ = _tables()
        if bind.scalar(
            sa.select(1).select_from(rules).where(rules.c.is_default.is_(False)).limit(1)
        ):
            raise RuntimeError(
                "Retain administrator-defined hospital rules with a compatible release"
            )
    if "rule_id" in {c["name"] for c in inspector.get_columns(GRANTS)}:
        if bind.dialect.name != "sqlite" and RULE_FK in {
            fk["name"] for fk in inspector.get_foreign_keys(GRANTS)
        }:
            op.drop_constraint(RULE_FK, GRANTS, type_="foreignkey")
        if RULE_INDEX in {idx["name"] for idx in inspector.get_indexes(GRANTS)}:
            op.drop_index(RULE_INDEX, table_name=GRANTS)
        op.drop_column(GRANTS, "rule_id")
    if inspector.has_table(RULES):
        op.drop_table(RULES)
