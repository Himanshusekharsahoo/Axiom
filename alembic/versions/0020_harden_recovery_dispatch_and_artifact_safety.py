"""Harden recovery dispatch safety and artifact isolation.

Revision ID: 0020_harden_recovery_dispatch_and_artifact_safety
Revises: 0019_checkpoint_aware_automatic_recovery

This additive migration introduces:

1. current_dispatch_event_id on research_jobs — the authoritative currently
   authorized outbox dispatch event for a research job, used to enforce
   dispatch supersession (E2-R04) and duplicate dispatch prevention (E2-R02).

2. superseded_by_event_id on outbox_events — self-referencing link from a
   superseded dispatch event to its replacement (E2-R04).

3. A partial unique index on outbox_events(workspace_id, aggregate_id) for
   active job.dispatch events (pending/processing, not superseded) — database-
   enforced duplicate dispatch prevention (E2-R02).

No existing tables, columns, constraints, or RLS policies are modified.
Historical records are preserved. Legacy rows have NULL values for the new
columns and require no backfill.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0020_harden_recovery_dispatch_and_artifact_safety"
down_revision: Union[str, None] = "0019_checkpoint_aware_automatic_recovery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. current_dispatch_event_id on research_jobs
    op.add_column(
        "research_jobs",
        sa.Column("current_dispatch_event_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_research_jobs_current_dispatch_event",
        "research_jobs",
        "outbox_events",
        ["current_dispatch_event_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # 2. superseded_by_event_id on outbox_events
    op.add_column(
        "outbox_events",
        sa.Column("superseded_by_event_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_outbox_events_superseded_by",
        "outbox_events",
        "outbox_events",
        ["superseded_by_event_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # 3. Partial unique index: at most one active (non-superseded)
    #    pending/processing job.dispatch event per research job.
    op.create_index(
        "uq_outbox_events_active_dispatch_per_job",
        "outbox_events",
        ["workspace_id", "aggregate_id"],
        unique=True,
        postgresql_where=sa.text(
            "event_type = 'job.dispatch' "
            "AND aggregate_type = 'research_jobs' "
            "AND status IN ('pending', 'processing') "
            "AND superseded_by_event_id IS NULL"
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.drop_index(
        "uq_outbox_events_active_dispatch_per_job", table_name="outbox_events"
    )
    op.drop_constraint(
        "fk_outbox_events_superseded_by",
        table_name="outbox_events",
        type_="foreignkey",
    )
    op.drop_column("outbox_events", "superseded_by_event_id")
    op.drop_constraint(
        "fk_research_jobs_current_dispatch_event",
        table_name="research_jobs",
        type_="foreignkey",
    )
    op.drop_column("research_jobs", "current_dispatch_event_id")