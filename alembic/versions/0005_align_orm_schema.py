"""Align database schema with SQLAlchemy ORM models.

Revision ID: 0005_align_orm_schema
Revises: 0004_dispatcher_transition_functions
Create Date: 2026-11-10 13:00:00.000000

Reconciles schema discrepancies between historical Alembic migrations (0001-0004)
and current SQLAlchemy ORM models:
- users: is_platform_admin (Boolean, default False)
- organizations: plan_tier (String(50), default 'free'), max_monthly_jobs (Integer, default 100)
- workspace_members: is_active (Boolean, default True)
- workspaces: description (Text, nullable)
- refresh_token_records: successor_token_hash (String(64), nullable)
- deleted_at (DateTime(timezone=True), nullable) added to all 16 tables inheriting TimestampMixin
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0005_align_orm_schema"
down_revision: Union[str, None] = "0004_dispatcher_transition_functions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# All tables inheriting TimestampMixin from app.db.base
TIMESTAMP_MIXIN_TABLES = [
    "users",
    "organizations",
    "organization_members",
    "refresh_token_records",
    "workspaces",
    "workspace_members",
    "projects",
    "research_jobs",
    "research_sessions",
    "outbox_events",
    "citations",
    "research_artifacts",
    "documents",
    "document_chunks",
    "usage_records",
    "audit_logs",
]


def upgrade() -> None:
    # 1. users: is_platform_admin
    op.add_column(
        "users",
        sa.Column(
            "is_platform_admin",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )

    # 2. organizations: plan_tier, max_monthly_jobs
    op.add_column(
        "organizations",
        sa.Column(
            "plan_tier",
            sa.String(length=50),
            server_default="free",
            nullable=False,
        ),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "max_monthly_jobs",
            sa.Integer(),
            server_default="100",
            nullable=False,
        ),
    )

    # 3. workspace_members: is_active
    op.add_column(
        "workspace_members",
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
    )

    # 4. workspaces: description
    op.add_column(
        "workspaces",
        sa.Column("description", sa.Text(), nullable=True),
    )

    # 5. refresh_token_records: successor_token_hash
    op.add_column(
        "refresh_token_records",
        sa.Column("successor_token_hash", sa.String(length=64), nullable=True),
    )

    # 6. deleted_at for all tables inheriting TimestampMixin
    for table in TIMESTAMP_MIXIN_TABLES:
        op.add_column(
            table,
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    # 1. Drop deleted_at from all TimestampMixin tables
    for table in reversed(TIMESTAMP_MIXIN_TABLES):
        op.drop_column(table, "deleted_at")

    # 2. Drop specific columns in reverse order
    op.drop_column("refresh_token_records", "successor_token_hash")
    op.drop_column("workspaces", "description")
    op.drop_column("workspace_members", "is_active")
    op.drop_column("organizations", "max_monthly_jobs")
    op.drop_column("organizations", "plan_tier")
    op.drop_column("users", "is_platform_admin")
