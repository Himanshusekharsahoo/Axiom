"""Add document embedding vector column and HNSW index.

Revision ID: 0007_add_document_embedding_vector
Revises: 0006_remediate_rls_hmac_capability
Create Date: 2026-11-16 16:00:00.000000

Implements:
1. Adds vector(1536) embedding column to document_chunks table.
2. Creates HNSW vector similarity index ix_document_chunks_embedding_hnsw
   using vector_cosine_ops with (m = 16, ef_construction = 64).
3. Preserves all existing columns, constraints, foreign keys, and RLS policies.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = "0007_add_document_embedding_vector"
down_revision: Union[str, None] = "0006_remediate_rls_hmac_capability"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    # Add embedding vector(1536) column to document_chunks (nullable for unprocessed chunks)
    op.add_column(
        "document_chunks",
        sa.Column("embedding", Vector(1536), nullable=True),
    )

    # Create HNSW index for cosine distance similarity retrieval
    if is_postgres:
        op.create_index(
            "ix_document_chunks_embedding_hnsw",
            "document_chunks",
            ["embedding"],
            unique=False,
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    # Drop HNSW index
    if is_postgres:
        op.drop_index(
            "ix_document_chunks_embedding_hnsw",
            table_name="document_chunks",
            postgresql_using="hnsw",
        )

    # Drop embedding column
    op.drop_column("document_chunks", "embedding")
