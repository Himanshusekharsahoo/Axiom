"""Storm AI Document and Document Chunk Models."""

import uuid
from typing import Any, Dict, List, Optional
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    and_,
    text,
)
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship
from pgvector.sqlalchemy import Vector

from app.db.base import Base, GUID, TimestampMixin
from app.db.models.projects import Project


class Document(Base, TimestampMixin):
    """Knowledge document uploaded by users for hybrid RAG search."""
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False, index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(50), nullable=False)  # pdf, txt
    s3_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    sha256_checksum: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    file_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    parsing_status: Mapped[str] = mapped_column(String(50), default="pending", nullable=False)
    ingestion_generation: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    active_ingestion_event_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True)
    active_ingestion_claim_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True)
    ingestion_retry_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    pending_ingestion_retry_token_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Relationships
    chunks: Mapped[List["DocumentChunk"]] = relationship(
        "DocumentChunk", back_populates="document", cascade="all, delete-orphan"
    )
    project_associations: Mapped[List["DocumentProjectAssociation"]] = relationship(
        "DocumentProjectAssociation", back_populates="document", passive_deletes=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["projects.workspace_id", "projects.id"],
            name="fk_documents_ws_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "active_ingestion_event_id"],
            ["outbox_events.workspace_id", "outbox_events.id"],
            name="fk_documents_active_ingestion_ws_event",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_documents_workspace_id"),
        CheckConstraint("ingestion_generation >= 0", name="ck_documents_ingestion_generation"),
        CheckConstraint("ingestion_retry_count BETWEEN 0 AND 2", name="ck_documents_ingestion_retry_count"),
        CheckConstraint(
            "pending_ingestion_retry_token_hash IS NULL OR pending_ingestion_retry_token_hash ~ '^[0-9a-f]{64}$'",
            name="ck_documents_retry_token_hash",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "(parsing_status = 'processing' AND active_ingestion_claim_id IS NOT NULL AND ingestion_generation >= 1) "
            "OR (parsing_status <> 'processing' AND active_ingestion_claim_id IS NULL)",
            name="ck_documents_active_claim_state",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "pending_ingestion_retry_token_hash IS NULL "
            "OR (parsing_status = 'failed' AND active_ingestion_claim_id IS NULL "
            "AND active_ingestion_event_id IS NOT NULL AND ingestion_retry_count BETWEEN 1 AND 2)",
            name="ck_documents_pending_retry_state",
        ).ddl_if(dialect="postgresql"),
        Index("ix_documents_ws_active_event", "workspace_id", "active_ingestion_event_id"),
    )


class DocumentProjectAssociation(Base, TimestampMixin):
    """Workspace-consistent availability of one document to one research project."""

    __tablename__ = "document_project_associations"

    workspace_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)
    project_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)

    project: Mapped["Project"] = relationship(
        "Project",
        primaryjoin=lambda: and_(
            Project.workspace_id == DocumentProjectAssociation.workspace_id,
            Project.id == foreign(DocumentProjectAssociation.project_id),
        ),
    )
    document: Mapped["Document"] = relationship("Document", back_populates="project_associations")

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["projects.workspace_id", "projects.id"],
            name="fk_document_project_associations_ws_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_project_associations_ws_document",
            ondelete="RESTRICT",
        ),
        Index("ix_document_project_associations_ws_document", "workspace_id", "document_id", "project_id"),
    )


class DocumentChunk(Base, TimestampMixin):
    """Parsed text chunk with canonical 1536-dimensional vector embedding."""
    __tablename__ = "document_chunks"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False, index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding_provider: Mapped[str] = mapped_column(String(50), default="openai", nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(100), default="text-embedding-3-small", nullable=False)
    embedding_dimension: Mapped[int] = mapped_column(Integer, default=1536, nullable=False)
    is_normalized: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    embedding: Mapped[Optional[List[float]]] = mapped_column(Vector(1536), nullable=True)
    chunk_metadata: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, default=dict, nullable=True)

    # Relationships
    document: Mapped["Document"] = relationship("Document", back_populates="chunks")

    __table_args__ = (
        CheckConstraint("embedding_dimension = 1536", name="chk_embedding_dimension"),
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_chunks_ws_document",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_document_chunks_workspace_id"),
        Index(
            "ix_document_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )
