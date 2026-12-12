"""Storm AI Citation Model."""

import uuid
from typing import Optional
from sqlalchemy import CheckConstraint, Float, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, GUID, TimestampMixin


class Citation(Base, TimestampMixin):
    """Fine-grained source citation and provenance record."""
    __tablename__ = "citations"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False, index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    citation_index: Mapped[int] = mapped_column(Integer, nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="web", server_default="web", nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    document_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True)
    chunk_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True)
    page: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    snippet: Mapped[str] = mapped_column(Text, nullable=False)
    verification_status: Mapped[str] = mapped_column(String(50), default="unverified", nullable=False)
    match_similarity: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Relationships
    research_job: Mapped["ResearchJob"] = relationship("ResearchJob", back_populates="citations")

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_citations_ws_job",
            ondelete="CASCADE",
        ),
        CheckConstraint("source_type IN ('web', 'local_document')", name="ck_citations_source_type"),
        UniqueConstraint("workspace_id", "id", name="uq_citations_workspace_id"),
        UniqueConstraint("research_job_id", "citation_index", name="uq_citations_job_index"),
        Index("ix_citations_local_provenance", "research_job_id", "document_id", "chunk_id", "page"),
    )
