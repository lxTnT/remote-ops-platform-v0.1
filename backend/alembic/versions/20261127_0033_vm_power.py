"""Durable, opt-in VM power operations and original wake requests."""

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision = "20261127_0033"
down_revision = "20261126_0032"
branch_labels = depends_on = None


def identity(name, *, primary=False, nullable=False, target=None, ondelete=None):
    typ = sa.LargeBinary().with_variant(mysql.BINARY(16), "mysql")
    references = [sa.ForeignKey(target, ondelete=ondelete)] if target else []
    return sa.Column(name, typ, *references, primary_key=primary, nullable=nullable)


def definitions():
    dt = mysql.DATETIME(fsp=6)
    return {
        "vm_power_policy": [
            sa.Column("id", sa.Integer, primary_key=True, nullable=False, autoincrement=False),
            sa.Column("revision", sa.Integer, nullable=False),
            sa.Column("idle_minutes", sa.Integer, nullable=False),
        ],
        "vm_power_controls": [
            identity(
                "instance_id", primary=True, target="workspace_instances.id", ondelete="RESTRICT"
            ),
            sa.Column("enabled", sa.Boolean, nullable=False),
            sa.Column("revision", sa.Integer, nullable=False),
            sa.Column("node", sa.String(128), nullable=False),
            sa.Column("vm_id", sa.Integer, nullable=False),
            sa.Column("connection_id", sa.String(255), nullable=False),
            sa.Column("target_digest", sa.String(64), nullable=False),
            identity("scope_environment_id", nullable=True),
            sa.Column("capability_observed_at", dt, nullable=False),
            sa.Column("phase", sa.String(16), nullable=False),
            sa.Column("idle_due_at", dt),
            identity("wake_request_id", nullable=True),
            identity("operation_id", nullable=True),
            sa.Column("last_error", sa.String(64)),
        ],
        "vm_power_operations": [
            identity("id", primary=True),
            identity("instance_id", target="workspace_instances.id", ondelete="RESTRICT"),
            sa.Column("node", sa.String(128), nullable=False),
            sa.Column("vm_id", sa.Integer, nullable=False),
            sa.Column("target_digest", sa.String(64), nullable=False),
            sa.Column("action", sa.String(8), nullable=False),
            sa.Column("state", sa.String(16), nullable=False),
            sa.Column("issued_at", dt, nullable=False),
            sa.Column("completed_at", dt),
            sa.Column("task_upid", sa.String(255)),
            sa.Column("error", sa.String(64)),
        ],
        "workspace_wake_requests": [
            identity("id", primary=True, target="workspace_lease_acquisitions.id"),
            identity("instance_id", target="workspace_instances.id"),
            identity("environment_id", target="remote_environments.id"),
            sa.Column("duration_minutes", sa.Integer, nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("ticket_no", sa.String(128)),
            sa.Column("deadline_at", dt, nullable=False),
        ],
    }


INDEXES = {
    "vm_power_controls": ("ix_vm_power_due", ["phase", "idle_due_at"]),
    "vm_power_operations": ("ix_vm_power_node_running", ["node", "action", "state"]),
}


def verify_existing(bind, inspector, name, columns):
    def signature(t):
        value = t.compile(dialect=bind.dialect).upper()
        return "BOOL" if value in {"BOOL", "BOOLEAN", "TINYINT(1)"} else value

    expected = {c.name: (signature(c.type), c.nullable, None) for c in columns}
    actual = {
        c["name"]: (signature(c["type"]), c["nullable"], c["default"])
        for c in inspector.get_columns(name)
    }
    pk = [c.name for c in columns if c.primary_key]
    wanted_refs = {(c.name, f.target_fullname) for c in columns for f in c.foreign_keys}
    found_refs = {
        (a, f["referred_table"] + "." + b)
        for f in inspector.get_foreign_keys(name)
        for a, b in zip(f["constrained_columns"], f["referred_columns"], strict=True)
    }
    if (
        expected != actual
        or wanted_refs != found_refs
        or inspector.get_pk_constraint(name)["constrained_columns"] != pk
    ):
        raise RuntimeError(f"Unexpected existing VM power table: {name}")


def upgrade():
    offline = op.get_context().as_sql
    for name, columns in definitions().items():
        inspector = None if offline else sa.inspect(op.get_bind())
        if inspector is not None and inspector.has_table(name):
            verify_existing(op.get_bind(), inspector, name, columns)
            if op.get_bind().scalar(sa.text(f"SELECT 1 FROM {name} LIMIT 1")):
                raise RuntimeError(f"Unexpected data before VM power upgrade: {name}")
        else:
            op.create_table(name, *columns, mysql_engine="InnoDB", mysql_charset="utf8mb4")
        if name in INDEXES:
            label, keys = INDEXES[name]
            known = (
                {}
                if offline
                else {i["name"]: i for i in sa.inspect(op.get_bind()).get_indexes(name)}
            )
            if label not in known:
                op.create_index(label, name, keys)
            elif known[label]["column_names"] != keys or known[label]["unique"]:
                raise RuntimeError(f"Unexpected VM power index: {label}")


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("VM power downgrade requires online state verification")
    bind = op.get_bind()
    for name in definitions():
        if not sa.inspect(bind).has_table(name):
            continue
        condition = " WHERE enabled = 1 OR phase <> 'ONLINE'" if name == "vm_power_controls" else ""
        if bind.scalar(sa.text(f"SELECT 1 FROM {name}{condition} LIMIT 1")):
            raise RuntimeError("VM power configuration or history requires a compatible release")
    for name in reversed(definitions()):
        if sa.inspect(bind).has_table(name):
            op.drop_table(name)
