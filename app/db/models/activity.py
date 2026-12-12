"""Immutable prospective user-facing workspace activity events."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, JSON, SmallInteger, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, GUID


class ActivityEvent(Base):
    """Append-only event snapshot that survives ordinary resource lifecycle changes."""

    __tablename__ = "activity_events"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resource_type: Mapped[str] = mapped_column(String(24), nullable=False)
    resource_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    related_project_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), nullable=True)
    resource_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    event_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON().with_variant(JSONB(), "postgresql"), nullable=False, server_default=text("'{}'")
    )
    idempotency_key: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_activity_events_workspace_id"),
        UniqueConstraint("workspace_id", "idempotency_key", name="uq_activity_events_ws_idempotency"),
        # No resource FK: snapshots survive resource soft-deletion and document detachment.
        # Workspace RESTRICT and actor SET NULL retain their respective lifecycle semantics.
        CheckConstraint(
            "category IN ('research', 'projects', 'documents', 'workspace')",
            name="ck_activity_events_category",
        ),
        CheckConstraint(
            "event_type IN ('research.submitted','research.started','research.completed','research.failed',"
            "'research.cancellation_requested','research.cancelled','research.recovered','research.report_generated',"
            "'project.created','project.renamed','project.description_updated','project.soft_deleted',"
            "'document.uploaded','document.processing_started','document.indexed','document.processing_failed',"
            "'document.attached_to_project','document.detached_from_project','workspace.created','workspace.renamed')",
            name="ck_activity_events_type",
        ),
        CheckConstraint(
            "(event_type LIKE 'research.%' AND category = 'research' AND resource_type = 'research_job') OR "
            "(event_type LIKE 'project.%' AND category = 'projects' AND resource_type = 'project') OR "
            "(event_type LIKE 'document.%' AND category = 'documents' AND resource_type = 'document') OR "
            "(event_type LIKE 'workspace.%' AND category = 'workspace' AND resource_type = 'workspace')",
            name="ck_activity_events_category_resource",
        ),
        CheckConstraint(
            "actor_type IN ('user', 'system', 'worker') AND "
            "(actor_type = 'user' OR actor_user_id IS NULL)",
            name="ck_activity_events_actor",
        ),
        CheckConstraint(
            "schema_version > 0 AND (resource_label IS NULL OR length(resource_label) <= 255)",
            name="ck_activity_events_payload_bounds",
        ),
        Index("ix_activity_events_workspace_time", "workspace_id", occurred_at.desc(), id.desc()),
        Index("ix_activity_events_workspace_category_time", "workspace_id", "category", occurred_at.desc(), id.desc()),
        Index("ix_activity_events_workspace_type_time", "workspace_id", "event_type", occurred_at.desc(), id.desc()),
        Index("ix_activity_events_workspace_project_time", "workspace_id", "related_project_id", occurred_at.desc(), id.desc()),
        Index(
            "ix_activity_events_label_search",
            text("to_tsvector('simple'::regconfig, coalesce(resource_label, ''))"),
            postgresql_using="gin",
        ).ddl_if(dialect="postgresql"),
    )
