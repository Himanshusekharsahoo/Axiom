"""Widen research_jobs.topic from VARCHAR(500) to TEXT.

Revision ID: 0012_widen_research_job_topic_to_text
Revises: 0011_add_oauth_identities
Create Date: 2026-11-26 22:05:00.000000

Supports long multi-paragraph research topics up to 100,000 characters
(enforced at the application validation boundary) while preserving all
existing research_jobs rows, constraints, indexes, and RLS policies.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0012_widen_research_job_topic_to_text"
down_revision: Union[str, None] = "0011_add_oauth_identities"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("research_jobs") as batch_op:
        batch_op.alter_column(
            "topic",
            existing_type=sa.String(length=500),
            type_=sa.Text(),
            existing_nullable=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        oversized_count = bind.execute(
            sa.text("SELECT COUNT(*) FROM research_jobs WHERE char_length(topic) > 500")
        ).scalar_one()
    else:
        oversized_count = bind.execute(
            sa.text("SELECT COUNT(*) FROM research_jobs WHERE length(topic) > 500")
        ).scalar_one()

    if oversized_count > 0:
        raise RuntimeError(
            "Cannot downgrade 0012_widen_research_job_topic_to_text while research_jobs rows "
            "with topic length > 500 exist."
        )

    with op.batch_alter_table("research_jobs") as batch_op:
        batch_op.alter_column(
            "topic",
            existing_type=sa.Text(),
            type_=sa.String(length=500),
            existing_nullable=False,
        )
