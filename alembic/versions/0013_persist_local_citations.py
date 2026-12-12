"""Support persisting local-document citations alongside web citations.

Revision ID: 0013_persist_local_citations
Revises: 0012_widen_research_job_topic_to_text
Create Date: 2026-11-27 22:15:00.000000

Makes citations.url nullable, adds source_type, document_id, chunk_id, and page
columns, enforces idempotent uniqueness per (research_job_id, citation_index), and
adds a non-unique lookup index for local document provenance.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0013_persist_local_citations"
down_revision: Union[str, None] = "0012_widen_research_job_topic_to_text"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("citations") as batch_op:
        batch_op.alter_column(
            "url",
            existing_type=sa.Text(),
            nullable=True,
        )
        batch_op.add_column(
            sa.Column(
                "source_type",
                sa.String(length=32),
                server_default="web",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("document_id", sa.Uuid(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("chunk_id", sa.Uuid(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("page", sa.Integer(), nullable=True)
        )
        batch_op.create_check_constraint(
            "ck_citations_source_type",
            "source_type IN ('web', 'local_document')",
        )
        batch_op.create_unique_constraint(
            "uq_citations_job_index",
            ["research_job_id", "citation_index"],
        )
        batch_op.create_index(
            "ix_citations_local_provenance",
            ["research_job_id", "document_id", "chunk_id", "page"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    null_url_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM citations WHERE url IS NULL OR source_type = 'local_document'"
        )
    ).scalar_one()
    if null_url_count > 0:
        raise RuntimeError(
            "Cannot downgrade 0013_persist_local_citations while local-document or NULL-URL "
            "citation rows exist."
        )

    with op.batch_alter_table("citations") as batch_op:
        batch_op.drop_index("ix_citations_local_provenance")
        batch_op.drop_constraint("uq_citations_job_index", type_="unique")
        batch_op.drop_constraint("ck_citations_source_type", type_="check")
        batch_op.drop_column("page")
        batch_op.drop_column("chunk_id")
        batch_op.drop_column("document_id")
        batch_op.drop_column("source_type")
        batch_op.alter_column(
            "url",
            existing_type=sa.Text(),
            nullable=False,
        )
