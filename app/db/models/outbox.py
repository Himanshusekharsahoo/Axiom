"""Storm AI Transactional Outbox Event Model."""

import uuid
from datetime import datetime
from typing import Any, Dict, Optional
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, GUID, TimestampMixin


class OutboxEvent(Base, TimestampMixin):
    """Transactional Outbox record guaranteeing reliable Celery task dispatch."""
    __tablename__ = "outbox_events"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    event_type: Mapped[str] = mapped_column(String(100), default="job.dispatch", nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(100), default="research_jobs", nullable=False)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False, index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    payload: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(50), default="pending", index=True, nullable=False)  # pending, published, failed
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_by_event_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True)
    # Database-issued preclaim authorization metadata. The token itself is never stored.
    authorized_task_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True)
    authorized_generation: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    capability_issued_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    capability_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    redispatch_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_outbox_events_workspace_id"),
        UniqueConstraint("workspace_id", "id", "aggregate_id", name="uq_outbox_events_ws_id_aggregate"),
        CheckConstraint(
            "NOT (aggregate_type = 'notification_deliveries' OR event_type = 'notification.deliver') "
            "OR (aggregate_type = 'notification_deliveries' AND event_type = 'notification.deliver' "
            "AND payload::jsonb - 'delivery_id' = '{}'::jsonb "
            "AND payload::jsonb->>'delivery_id' = aggregate_id::text)",
            name="ck_outbox_notification_delivery_binding",
        ).ddl_if(dialect="postgresql"),
    )
