"""Persist workspace-scoped manual resume idempotency receipts.

Revision ID: 0018_durable_manual_resume_requests
Revises: 0017_native_checkpoint_pipeline_v2
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018_durable_manual_resume_requests"
down_revision: Union[str, None] = "0017_native_checkpoint_pipeline_v2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "research_resume_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("research_job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key_sha256", sa.String(length=64), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("checkpoint_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("checkpoint_stage", sa.String(length=32), nullable=False),
        sa.Column("checkpoint_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outbox_event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_resume_requests_ws_job",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "checkpoint_id"],
            ["research_checkpoints.workspace_id", "research_checkpoints.research_job_id", "research_checkpoints.id"],
            name="fk_research_resume_requests_checkpoint",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["outbox_event_id"],
            ["outbox_events.id"],
            name="fk_research_resume_requests_outbox_event",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_research_resume_requests"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_research_resume_requests_ws_id"),
        sa.UniqueConstraint(
            "workspace_id", "research_job_id", "user_id", "idempotency_key_sha256",
            name="uq_research_resume_requests_idempotency",
        ),
        sa.CheckConstraint("length(idempotency_key_sha256) = 64", name="ck_research_resume_requests_key_hash"),
        sa.CheckConstraint("length(request_fingerprint) = 64", name="ck_research_resume_requests_fingerprint"),
        sa.CheckConstraint(
            "checkpoint_stage IN ('evidence_ready', 'knowledge_ready', 'report_ready')",
            name="ck_research_resume_requests_stage",
        ),
    )
    op.create_index(
        "ix_research_resume_requests_ws_job_created",
        "research_resume_requests",
        ["workspace_id", "research_job_id", "created_at"],
    )

    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("ALTER TABLE public.research_resume_requests OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON TABLE public.research_resume_requests FROM PUBLIC, storm_dispatcher, storm_worker")
    op.execute("REVOKE ALL ON TABLE public.research_resume_requests FROM storm_app")
    op.execute("ALTER TABLE public.research_resume_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.research_resume_requests FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY research_resume_requests_workspace_select ON public.research_resume_requests "
        "FOR SELECT TO storm_app USING (workspace_id = public.current_authorized_workspace_id())"
    )
    op.execute(
        "CREATE POLICY research_resume_requests_workspace_insert ON public.research_resume_requests "
        "FOR INSERT TO storm_app WITH CHECK (workspace_id = public.current_authorized_workspace_id())"
    )
    op.execute("GRANT SELECT, INSERT ON TABLE public.research_resume_requests TO storm_app")


def downgrade() -> None:
    bind = op.get_bind()
    count = bind.execute(sa.text("SELECT count(*) FROM research_resume_requests")).scalar_one()
    if count:
        raise RuntimeError(
            "Cannot downgrade 0018 while durable resume idempotency receipts exist; "
            "preserve them and use a separately reviewed forward migration."
        )
    op.drop_index("ix_research_resume_requests_ws_job_created", table_name="research_resume_requests")
    op.drop_table("research_resume_requests")
