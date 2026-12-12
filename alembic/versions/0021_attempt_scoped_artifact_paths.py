"""Attempt-scoped artifact storage paths.

Revision ID: 0021_attempt_scoped_artifact_paths
Revises: 0020_harden_recovery_dispatch_and_artifact_safety

Adds attempt_id to research_artifacts so that artifacts from different
execution attempts of the same job never collide on storage path. The column
is nullable to accommodate legacy artifacts created before attempt-scoping.

No existing columns, constraints, or RLS policies are modified.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0021_attempt_scoped_artifact_paths"
down_revision: Union[str, None] = "0020_harden_recovery_dispatch_and_artifact_safety"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Add nullable attempt_id column (legacy artifacts have NULL).
    op.add_column(
        "research_artifacts",
        sa.Column("attempt_id", sa.Uuid(), nullable=True),
    )

    # Foreign key to research_execution_attempts (composite WS+job+attempt).
    op.create_foreign_key(
        "fk_artifacts_attempt",
        "research_artifacts",
        "research_execution_attempts",
        ["workspace_id", "research_job_id", "attempt_id"],
        ["workspace_id", "research_job_id", "id"],
        ondelete="CASCADE",
    )

    # Index for attempt-scoped lookups.
    op.create_index(
        "ix_research_artifacts_attempt",
        "research_artifacts",
        ["workspace_id", "research_job_id", "attempt_id"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.drop_index("ix_research_artifacts_attempt", table_name="research_artifacts")
    op.drop_constraint("fk_artifacts_attempt", table_name="research_artifacts", type_="foreignkey")
    op.drop_column("research_artifacts", "attempt_id")