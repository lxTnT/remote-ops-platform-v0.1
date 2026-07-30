"""Create the reversible DEV-001 migration baseline."""

from collections.abc import Sequence

revision: str = "20260730_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Reserve the baseline; domain tables are introduced by DEV-002."""


def downgrade() -> None:
    """Remove the empty baseline without changing database objects."""
