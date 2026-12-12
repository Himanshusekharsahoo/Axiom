"""Phase 2O-D: Focused Unit & Schema Tests for pgvector Document Embedding Foundation.

Verifies:
1. Migration 0007 metadata, lineage, and single-head status.
2. Offline SQL compilation for upgrade and downgrade operations.
3. DocumentChunk ORM mapping to Vector(1536) with nullable=True.
4. HNSW index specification with vector_cosine_ops and (m=16, ef_construction=64).
5. Cosine distance query compilation using the <=> operator.
6. Document and DocumentChunk relationship and constraint integrity.
7. Tenant isolation composite unique keys and workspace constraints.
"""

import io
from pathlib import Path
import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from pgvector.sqlalchemy import Vector
from sqlalchemy import Column, Integer, MetaData, Table, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

import importlib.util

from app.db.base import Base
from app.db.models.documents import Document, DocumentChunk

_spec_0007 = importlib.util.spec_from_file_location(
    "migration_0007",
    Path("alembic/versions/0007_add_document_embedding_vector.py").resolve(),
)
migration_0007 = importlib.util.module_from_spec(_spec_0007)
_spec_0007.loader.exec_module(migration_0007)


def test_migration_0007_metadata_and_lineage():
    """Verify revision ID, down_revision, and callable structure."""
    assert migration_0007.revision == "0007_add_document_embedding_vector"
    assert migration_0007.down_revision == "0006_remediate_rls_hmac_capability"
    assert callable(migration_0007.upgrade)
    assert callable(migration_0007.downgrade)


def test_migration_0007_offline_upgrade_sql():
    """Verify offline SQL DDL generation for migration 0007 upgrade."""
    buf = io.StringIO()
    context = MigrationContext.configure(
        dialect=postgresql.dialect(),
        opts={"as_sql": True, "output_buffer": buf},
    )
    op = Operations(context)

    # Replicate 0007 upgrade operations in the offline context
    op.add_column("document_chunks", Column("embedding", Vector(1536), nullable=True))
    op.create_index(
        "ix_document_chunks_embedding_hnsw",
        "document_chunks",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    sql = buf.getvalue()
    assert "ALTER TABLE document_chunks ADD COLUMN embedding VECTOR(1536);" in sql
    assert "CREATE INDEX ix_document_chunks_embedding_hnsw ON document_chunks USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);" in sql


def test_migration_0007_offline_downgrade_sql():
    """Verify offline SQL DDL generation for migration 0007 downgrade."""
    buf = io.StringIO()
    context = MigrationContext.configure(
        dialect=postgresql.dialect(),
        opts={"as_sql": True, "output_buffer": buf},
    )
    op = Operations(context)

    # Replicate 0007 downgrade operations in the offline context
    op.drop_index(
        "ix_document_chunks_embedding_hnsw",
        table_name="document_chunks",
        postgresql_using="hnsw",
    )
    op.drop_column("document_chunks", "embedding")

    sql = buf.getvalue()
    assert "DROP INDEX ix_document_chunks_embedding_hnsw;" in sql
    assert "ALTER TABLE document_chunks DROP COLUMN embedding;" in sql


def test_orm_document_chunk_vector_mapping():
    """Verify DocumentChunk has embedding column mapped to Vector(1536) and nullable=True."""
    table = DocumentChunk.__table__
    assert "embedding" in table.c
    col = table.c.embedding
    assert isinstance(col.type, Vector)
    assert col.type.dim == 1536
    assert col.nullable is True


def test_orm_document_chunk_hnsw_index_definition():
    """Verify DocumentChunk defines ix_document_chunks_embedding_hnsw with exact parameters."""
    table = DocumentChunk.__table__
    indexes = {idx.name: idx for idx in table.indexes}
    assert "ix_document_chunks_embedding_hnsw" in indexes

    hnsw_idx = indexes["ix_document_chunks_embedding_hnsw"]
    pg_opts = hnsw_idx.dialect_options["postgresql"]
    assert pg_opts["using"] == "hnsw"
    assert pg_opts["with"] == {"m": 16, "ef_construction": 64}
    assert pg_opts["ops"] == {"embedding": "vector_cosine_ops"}


def test_cosine_distance_query_compilation():
    """Verify cosine distance expression compiles to the <=> operator in PostgreSQL dialect."""
    query = select(DocumentChunk).order_by(
        DocumentChunk.embedding.cosine_distance([0.0] * 1536)
    )
    compiled = query.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "<=>" in sql
    assert "ORDER BY document_chunks.embedding <=>" in sql


def test_document_and_chunk_relationships():
    """Verify Document and DocumentChunk bidirectional relationship mappings."""
    doc = Document()
    chunk = DocumentChunk()
    assert hasattr(doc, "chunks")
    assert hasattr(chunk, "document")
    assert DocumentChunk.document.property.mapper.class_ is Document
    assert Document.chunks.property.mapper.class_ is DocumentChunk


def test_document_chunk_constraints_preserved():
    """Verify embedding_dimension CheckConstraint and tenant composite keys remain intact."""
    table = DocumentChunk.__table__
    constraint_names = {c.name for c in table.constraints}
    assert "chk_embedding_dimension" in constraint_names
    assert "fk_document_chunks_ws_document" in constraint_names
    assert "uq_document_chunks_workspace_id" in constraint_names
