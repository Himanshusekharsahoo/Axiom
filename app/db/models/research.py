"""Storm AI Research Job and Session Models."""

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, GUID, TimestampMixin


class ResearchJob(Base, TimestampMixin):
    """Core research execution entity mapped to Phase 1 ResearchRequest & ResearchResult."""
    __tablename__ = "research_jobs"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False, index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    topic: Mapped[str] = mapped_column(Text, nullable=False)
    engine_type: Mapped[str] = mapped_column(String(50), default="native", nullable=False)
    # Migration 0024 marks pre-capture jobs false and enforces true for new Native jobs.
    requires_document_corpus: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(50), default="queued", index=True, nullable=False)  # queued, running, completed, failed, cancelled

    polished_article: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    draft_article: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    outline: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    cost_summary: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    execution_time_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    celery_task_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    current_dispatch_event_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True)

    # Relationships
    project: Mapped["Project"] = relationship("Project", back_populates="research_jobs")
    citations: Mapped[List["Citation"]] = relationship(
        "Citation", back_populates="research_job", cascade="all, delete-orphan"
    )
    artifacts: Mapped[List["ResearchArtifact"]] = relationship(
        "ResearchArtifact", back_populates="research_job", cascade="all, delete-orphan"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["projects.workspace_id", "projects.id"],
            name="fk_research_jobs_ws_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_research_jobs_workspace_id"),
        ForeignKeyConstraint(
            ["workspace_id", "current_dispatch_event_id"],
            ["outbox_events.workspace_id", "outbox_events.id"],
            name="fk_research_jobs_current_dispatch_ws_event",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "workspace_id",
            "idempotency_key",
            name="uq_research_jobs_workspace_idempotency_key",
        ),
    )


class ResearchSession(Base, TimestampMixin):
    """Stores Co-STORM collaborative roundtable state and concept mindmap."""
    __tablename__ = "research_sessions"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False, index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    discourse_history: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    knowledge_base_state: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
    turn_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_sessions_ws_job",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_research_sessions_workspace_id"),
    )
