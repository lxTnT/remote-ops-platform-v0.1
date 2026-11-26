"""Store the admission provenance of domain self-service users."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

from alembic import op

revision = "20261126_0031"
down_revision = "20261125_0030"
branch_labels = depends_on = None
TABLE = "ldap_identity_states"
COLUMN = "self_enrolled_at"


def upgrade() -> None:
    column: sa.Column[datetime] = sa.Column(COLUMN, DATETIME(fsp=6), nullable=True)
    if op.get_context().as_sql:
        op.add_column(TABLE, column)
        return
    bind = op.get_bind()
    existing = next(
        (field for field in sa.inspect(bind).get_columns(TABLE) if field["name"] == COLUMN), None
    )
    # MySQL's ALTER can persist before Alembic records its revision.
    if existing is None:
        op.add_column(TABLE, column)
        return
    expected = column.type.dialect_impl(bind.dialect).compile(dialect=bind.dialect).upper()
    reflected = existing["type"].compile(dialect=bind.dialect).upper()
    if reflected != expected or not existing["nullable"] or existing.get("default") is not None:
        raise RuntimeError("Domain self-service provenance column has unexpected schema")


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Domain self-service downgrade requires an online provenance check")
    bind = op.get_bind()
    if not any(field["name"] == COLUMN for field in sa.inspect(bind).get_columns(TABLE)):
        return
    if bind.scalar(sa.text(f"SELECT 1 FROM {TABLE} WHERE {COLUMN} IS NOT NULL LIMIT 1")):
        raise RuntimeError("Self-service domain users require a forward-compatible release")
    op.drop_column(TABLE, COLUMN)
