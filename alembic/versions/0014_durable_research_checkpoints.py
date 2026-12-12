"""Add durable Native execution configuration and checkpoint records.

Revision ID: 0014_durable_research_checkpoints
Revises: 0013_persist_local_citations

The migration creates a persistence contract only. It does not publish stage
checkpoints or alter worker attempts; those require a worker-scoped write
authorization boundary and are intentionally deferred to the next stage.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0014_durable_research_checkpoints"
down_revision: Union[str, None] = "0013_persist_local_citations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    json_document = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

    op.create_table(
        "research_execution_configs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("research_job_id", sa.Uuid(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("engine_type", sa.String(32), nullable=False),
        sa.Column("config_json", json_document, nullable=False),
        sa.Column("config_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_execution_configs_ws_job",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_research_execution_configs_ws_id"),
        sa.UniqueConstraint("workspace_id", "research_job_id", "id", name="uq_research_execution_configs_ws_job_id"),
        sa.UniqueConstraint("workspace_id", "research_job_id", name="uq_research_execution_configs_ws_job"),
        sa.CheckConstraint("schema_version = 1", name="ck_research_execution_configs_schema_v1"),
        sa.CheckConstraint("engine_type = 'native'", name="ck_research_execution_configs_native"),
        sa.CheckConstraint("length(config_sha256) = 64", name="ck_research_execution_configs_hash"),
    )
    op.create_table(
        "research_execution_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("research_job_id", sa.Uuid(), nullable=False),
        sa.Column("fence_generation", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(32), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("celery_task_id", sa.String(255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_code", sa.String(100), nullable=True),
        sa.Column("failure_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_execution_attempts_ws_job",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_research_execution_attempts_ws_id"),
        sa.UniqueConstraint("workspace_id", "research_job_id", "id", name="uq_research_execution_attempts_ws_job_id"),
        sa.UniqueConstraint("workspace_id", "research_job_id", "fence_generation", name="uq_research_execution_attempts_ws_job_generation"),
        sa.CheckConstraint("fence_generation >= 1", name="ck_research_execution_attempts_generation"),
        sa.CheckConstraint("origin IN ('initial', 'automatic_retry', 'manual_resume')", name="ck_research_execution_attempts_origin"),
        sa.CheckConstraint("state IN ('running', 'completed', 'failed', 'cancelled', 'interrupted')", name="ck_research_execution_attempts_state"),
        sa.CheckConstraint(
            "(state = 'running' AND ended_at IS NULL) OR (state <> 'running' AND ended_at IS NOT NULL)",
            name="ck_research_execution_attempts_terminal_time",
        ),
    )
    op.create_index(
        "ix_research_execution_attempts_ws_job_started",
        "research_execution_attempts",
        ["workspace_id", "research_job_id", "started_at"],
    )
    op.create_index(
        "uq_research_execution_attempts_one_running_per_job",
        "research_execution_attempts",
        ["workspace_id", "research_job_id"],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
        sqlite_where=sa.text("state = 'running'"),
    )
    op.create_table(
        "research_checkpoints",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("research_job_id", sa.Uuid(), nullable=False),
        sa.Column("producing_attempt_id", sa.Uuid(), nullable=False),
        sa.Column("execution_config_id", sa.Uuid(), nullable=False),
        sa.Column("engine_type", sa.String(32), nullable=False),
        sa.Column("completed_stage", sa.String(32), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("pipeline_compatibility_version", sa.String(64), nullable=False),
        sa.Column("execution_config_sha256", sa.String(64), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("payload_bytes", sa.Integer(), nullable=False),
        sa.Column("payload_json", json_document, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_checkpoints_ws_job",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "producing_attempt_id"],
            ["research_execution_attempts.workspace_id", "research_execution_attempts.research_job_id", "research_execution_attempts.id"],
            name="fk_research_checkpoints_attempt",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "execution_config_id"],
            ["research_execution_configs.workspace_id", "research_execution_configs.research_job_id", "research_execution_configs.id"],
            name="fk_research_checkpoints_config",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_research_checkpoints_ws_id"),
        sa.UniqueConstraint("workspace_id", "research_job_id", "id", name="uq_research_checkpoints_ws_job_id"),
        sa.CheckConstraint("engine_type = 'native'", name="ck_research_checkpoints_native"),
        sa.CheckConstraint("completed_stage IN ('evidence_ready', 'knowledge_ready', 'report_ready')", name="ck_research_checkpoints_stage"),
        sa.CheckConstraint("schema_version = 1", name="ck_research_checkpoints_schema_v1"),
        sa.CheckConstraint("payload_bytes BETWEEN 1 AND 8388608", name="ck_research_checkpoints_payload_size"),
        sa.CheckConstraint("length(execution_config_sha256) = 64", name="ck_research_checkpoints_config_hash"),
        sa.CheckConstraint("length(payload_sha256) = 64", name="ck_research_checkpoints_payload_hash"),
    )
    op.create_index(
        "ix_research_checkpoints_ws_job_stage_created",
        "research_checkpoints",
        ["workspace_id", "research_job_id", "completed_stage", "created_at"],
    )
    op.create_index(
        "ix_research_checkpoints_ws_job_attempt",
        "research_checkpoints",
        ["workspace_id", "research_job_id", "producing_attempt_id"],
    )
    op.create_index(
        "ix_research_checkpoints_ws_job_config",
        "research_checkpoints",
        ["workspace_id", "research_job_id", "execution_config_id"],
    )
    op.create_table(
        "research_attempt_checkpoint_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("research_job_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("checkpoint_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "attempt_id"],
            ["research_execution_attempts.workspace_id", "research_execution_attempts.research_job_id", "research_execution_attempts.id"],
            name="fk_research_attempt_checkpoint_sources_attempt",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "checkpoint_id"],
            ["research_checkpoints.workspace_id", "research_checkpoints.research_job_id", "research_checkpoints.id"],
            name="fk_research_attempt_checkpoint_sources_checkpoint",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_research_attempt_checkpoint_sources_ws_id"),
        sa.UniqueConstraint("workspace_id", "research_job_id", "attempt_id", name="uq_research_attempt_checkpoint_sources_attempt"),
    )
    op.create_index(
        "ix_research_attempt_checkpoint_sources_checkpoint",
        "research_attempt_checkpoint_sources",
        ["workspace_id", "research_job_id", "checkpoint_id"],
    )

    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    tables = (
        "research_execution_configs",
        "research_execution_attempts",
        "research_checkpoints",
        "research_attempt_checkpoint_sources",
    )
    for table in tables:
        op.execute(f"ALTER TABLE public.{table} OWNER TO storm_schema_owner")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC, storm_app, storm_dispatcher")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_workspace_select ON public.{table} "
            "FOR SELECT TO storm_app "
            "USING (workspace_id = public.current_authorized_workspace_id())"
        )

    op.execute(
        "CREATE POLICY research_execution_configs_workspace_insert "
        "ON public.research_execution_configs FOR INSERT TO storm_app "
        "WITH CHECK (workspace_id = public.current_authorized_workspace_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT ON TABLE public.research_execution_configs TO storm_app"
    )
    op.execute(
        "GRANT SELECT ON TABLE public.research_execution_attempts, "
        "public.research_checkpoints, public.research_attempt_checkpoint_sources TO storm_app"
    )


def downgrade() -> None:
    bind = op.get_bind()
    row_count = bind.execute(
        sa.text(
            "SELECT (SELECT count(*) FROM research_execution_configs) + "
            "(SELECT count(*) FROM research_execution_attempts) + "
            "(SELECT count(*) FROM research_checkpoints) + "
            "(SELECT count(*) FROM research_attempt_checkpoint_sources)"
        )
    ).scalar_one()
    if row_count:
        raise RuntimeError(
            "Cannot downgrade 0014_durable_research_checkpoints while execution "
            "configuration, attempts, or checkpoints exist; export/preserve those "
            "records and use an explicitly approved data-retention procedure first."
        )

    op.drop_table("research_attempt_checkpoint_sources")
    op.drop_index("uq_research_execution_attempts_one_running_per_job", table_name="research_execution_attempts")
    op.drop_index("ix_research_checkpoints_ws_job_config", table_name="research_checkpoints")
    op.drop_index("ix_research_checkpoints_ws_job_attempt", table_name="research_checkpoints")
    op.drop_index("ix_research_checkpoints_ws_job_stage_created", table_name="research_checkpoints")
    op.drop_table("research_checkpoints")
    op.drop_index("ix_research_execution_attempts_ws_job_started", table_name="research_execution_attempts")
    op.drop_table("research_execution_attempts")
    op.drop_table("research_execution_configs")

