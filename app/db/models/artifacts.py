"""Storm AI Research Artifact Model."""

import uuid
from typing import Optional
from sqlalchemy import BigInteger, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, GUID, TimestampMixin


class ResearchArtifact(Base, TimestampMixin):
    """S3 storage reference for compiled deliverables (PDF, Markdown, JSON).

    E2-R05: Each artifact is bound to a specific execution attempt via
    attempt_id, so artifacts from different attempts of the same job never
    collide on storage path. The storage path is attempt-scoped:
    artifacts/{workspace_id}/{job_id}/{attempt_id}/{file_name}.
    """

    __tablename__ = "research_artifacts"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False, index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # E2-R05: attempt-scoped artifact identity; NULL for legacy artifacts
    # created before attempt-scoping was introduced.
    attempt_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True, index=True)
    artifact_type: Mapped[str] = mapped_column(String(50), nullable=False)  # report_pdf, report_markdown, outline_json
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    s3_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size_bytes: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)

    # Relationships
    research_job: Mapped["ResearchJob"] = relationship("ResearchJob", back_populates="artifacts")

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_artifacts_ws_job",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "attempt_id"],
            ["research_execution_attempts.workspace_id", "research_execution_attempts.research_job_id", "research_execution_attempts.id"],
            name="fk_artifacts_attempt",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_research_artifacts_workspace_id"),
    )
