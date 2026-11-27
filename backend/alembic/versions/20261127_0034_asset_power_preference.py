"""Per-asset automatic power preferences, independent of worker enrollment."""

import sqlalchemy as sa

from alembic import op

revision = "20261127_0034"
down_revision = "20261127_0033"
branch_labels = depends_on = None

COLUMNS = (
    ("workspace_instances", "vm_power_enabled", sa.Boolean, "1"),
    ("workspace_instances", "vm_power_revision", sa.Integer, "0"),
    ("resource_onboarding_operations", "vm_power_enabled", sa.Boolean, "1"),
)


def upgrade():
    offline = op.get_context().as_sql
    for table, name, column_type, default in COLUMNS:
        existing = (
            {} if offline else {c["name"]: c for c in sa.inspect(op.get_bind()).get_columns(table)}
        )
        if name not in existing:
            op.add_column(
                table,
                sa.Column(
                    name,
                    column_type(),
                    nullable=False,
                    server_default=sa.text(default),
                ),
            )
        else:
            from app.vm_power_schema import require_preference_column

            require_preference_column(existing[name], op.get_bind().dialect, name, default)
    # Pilot enrollment created a disabled worker row with revision zero even
    # when no administrator expressed a preference. Preserve actual decisions.
    op.execute("""
        UPDATE workspace_instances SET
            vm_power_enabled = (SELECT enabled FROM vm_power_controls c
                                WHERE c.instance_id = workspace_instances.id),
            vm_power_revision = (SELECT revision FROM vm_power_controls c
                                 WHERE c.instance_id = workspace_instances.id)
        WHERE vm_power_revision = 0 AND EXISTS (
            SELECT 1 FROM vm_power_controls c
            WHERE c.instance_id = workspace_instances.id AND c.revision > 0)
    """)


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Asset power downgrade requires online state verification")
    bind = op.get_bind()
    # Preserve explicit policy choices, queued registrations and tracked effects.
    if bind.scalar(
        sa.text(
            "SELECT 1 FROM vm_power_controls "
            "WHERE enabled = 1 OR phase <> 'ONLINE' OR operation_id IS NOT NULL LIMIT 1"
        )
    ):
        raise RuntimeError("Stored asset power preferences require a compatible release")
    present = []
    for table, name, _, default in COLUMNS:
        columns = {c["name"] for c in sa.inspect(bind).get_columns(table)}
        if name not in columns:
            continue
        if bind.scalar(sa.text(f"SELECT 1 FROM {table} WHERE {name} <> {default} LIMIT 1")):
            raise RuntimeError("Stored asset power preferences require a compatible release")
        present.append((table, name))
    for table, name in reversed(present):
        op.drop_column(table, name)
