"""Persist FE-012-21 event identity, error state and manual holds.

The additions are nullable so rows created by the pre-v1 Gateway remain
replayable during the controlled rollout.  An explicitly gated rollback drops
these columns only when no v1 event identity data exists.
"""

import hashlib
import hmac
import os
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa

from alembic import op

revision: str = "0003_fe01221_event_contract"
down_revision: str | None = "0002_catalog_binding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _require_destructive_rollback_gate(bind: sa.Connection) -> None:
    """Require independent backup provenance and an empty v1 identity set."""

    if os.environ.get("REMOTE_OPS_ALLOW_DESTRUCTIVE_DOWNGRADE") != "FE012_21":
        raise RuntimeError("FE-012-21 destructive downgrade is blocked")
    if os.environ.get("FE012_21_ROLLBACK_MODE") != "HOST_ROLLBACK":
        raise RuntimeError("FE-012-21 downgrade requires HOST_ROLLBACK mode")
    proof_name = os.environ.get("FE012_21_BACKUP_PROOF_FILE")
    expected_sha = os.environ.get("FE012_21_BACKUP_PROOF_SHA256", "")
    if not proof_name or len(expected_sha) != 64:
        raise RuntimeError("FE-012-21 downgrade requires backup provenance")
    proof = Path(proof_name)
    if not proof.is_file():
        raise RuntimeError("FE-012-21 downgrade backup provenance is unavailable")
    actual_sha = hashlib.sha256(proof.read_bytes()).hexdigest()
    if not hmac.compare_digest(actual_sha, expected_sha.lower()):
        raise RuntimeError("FE-012-21 downgrade backup provenance does not match")
    content = proof.read_text(encoding="utf-8")
    if (
        "FE012_21_BACKUP_PROOF_V1" not in content
        or "head=0003_fe01221_event_contract" not in content
    ):
        raise RuntimeError("FE-012-21 downgrade backup provenance is invalid")
    identity_count = int(
        bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM gateway_event_outbox WHERE "
                "ticket_digest IS NOT NULL OR browser_session_digest IS NOT NULL OR "
                "last_error_code IS NOT NULL OR last_error_http_status IS NOT NULL"
            )
        ).scalar_one()
    )
    if identity_count:
        raise RuntimeError("FE-012-21 downgrade is blocked while event identity data exists")


def upgrade() -> None:
    bind = op.get_bind()
    existing = {item["name"] for item in sa.inspect(bind).get_columns("gateway_event_outbox")}
    for name, column in (
        ("ticket_digest", sa.Column("ticket_digest", sa.String(64), nullable=True)),
        (
            "browser_session_digest",
            sa.Column("browser_session_digest", sa.String(64), nullable=True),
        ),
        ("last_error_code", sa.Column("last_error_code", sa.String(64), nullable=True)),
        (
            "last_error_http_status",
            sa.Column("last_error_http_status", sa.SmallInteger(), nullable=True),
        ),
    ):
        if name not in existing:
            op.add_column("gateway_event_outbox", column)


def downgrade() -> None:
    _require_destructive_rollback_gate(op.get_bind())
    # The explicit gate is reserved for a separately reviewed maintenance
    # window.  Keep the default path fail-closed rather than silently dropping
    # identity and manual-review evidence.
    for name in (
        "last_error_http_status",
        "last_error_code",
        "browser_session_digest",
        "ticket_digest",
    ):
        op.drop_column("gateway_event_outbox", name)
