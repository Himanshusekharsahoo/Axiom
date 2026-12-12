"""Persistent account notifications and separated durable delivery obligations."""

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, GUID


class UserNotification(Base):
    """Minimal account-owned notification referencing an immutable Activity event."""

    __tablename__ = "user_notifications"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    activity_event_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("activity_events.id", ondelete="RESTRICT"), nullable=False
    )
    read_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("activity_event_id", name="uq_user_notifications_activity_event"),
        UniqueConstraint("id", "user_id", "activity_event_id", name="uq_user_notifications_binding"),
        Index("ix_user_notifications_user_created", "user_id", created_at.desc(), id.desc()),
        Index(
            "ix_user_notifications_user_unread",
            "user_id",
            created_at.desc(),
            id.desc(),
            postgresql_where=text("read_at IS NULL"),
            sqlite_where=text("read_at IS NULL"),
        ),
    )


class NotificationDeliveryOperation(Base):
    """Separated durable delivery obligation and lease state for one Activity event."""

    __tablename__ = "notification_delivery_operations"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    activity_event_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), nullable=False
    )
    outbox_event_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    notification_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        GUID(), ForeignKey("user_notifications.id", ondelete="RESTRICT"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    suppression_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="5")
    execution_generation: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    preclaim_recovery_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    operator_recovery_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    claim_task_id: Mapped[Optional[uuid.UUID]] = mapped_column(GUID(), nullable=True)
    claim_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    failure_code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    suppressed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_notification_delivery_ws_id"),
        UniqueConstraint("activity_event_id", name="uq_notification_delivery_activity_event"),
        UniqueConstraint("workspace_id", "outbox_event_id", name="uq_notification_delivery_ws_event"),
        UniqueConstraint("notification_id", name="uq_notification_delivery_notification_id"),
        ForeignKeyConstraint(
            ["workspace_id", "activity_event_id"],
            ["activity_events.workspace_id", "activity_events.id"],
            name="fk_notification_delivery_ws_activity",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "outbox_event_id", "id"],
            ["outbox_events.workspace_id", "outbox_events.id", "outbox_events.aggregate_id"],
            name="fk_notification_delivery_ws_event",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["notification_id", "user_id", "activity_event_id"],
            ["user_notifications.id", "user_notifications.user_id", "user_notifications.activity_event_id"],
            name="fk_notification_delivery_notification",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'retryable', 'completed', 'suppressed', 'exhausted')",
            name="ck_notification_delivery_status",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 AND attempt_count <= max_attempts",
            name="ck_notification_delivery_attempts",
        ),
        CheckConstraint(
            "execution_generation >= 0 AND preclaim_recovery_count BETWEEN 0 AND 12 "
            "AND operator_recovery_count BETWEEN 0 AND 3",
            name="ck_notification_delivery_generation",
        ),
        CheckConstraint(
            "outbox_event_id IS NOT NULL",
            name="ck_notification_delivery_outbox_required",
        ),
        CheckConstraint(
            "(status = 'processing' AND claim_task_id IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'processing' AND claim_task_id IS NULL AND claim_expires_at IS NULL)",
            name="ck_notification_delivery_claim",
        ),
        CheckConstraint(
            "(status = 'completed' AND completed_at IS NOT NULL AND notification_id IS NOT NULL) "
            "OR (status <> 'completed' AND completed_at IS NULL AND notification_id IS NULL)",
            name="ck_notification_delivery_completion",
        ),
        CheckConstraint(
            "(status = 'suppressed' AND suppressed_at IS NOT NULL AND suppression_reason IS NOT NULL) "
            "OR (status <> 'suppressed' AND suppressed_at IS NULL AND suppression_reason IS NULL)",
            name="ck_notification_delivery_suppression",
        ),
        CheckConstraint(
            "suppression_reason IS NULL OR suppression_reason IN "
            "('recipient_unavailable', 'recipient_inactive', 'membership_inactive', "
            "'workspace_deleted', 'document_not_terminal', 'ineligible_event', 'duplicate_notification')",
            name="ck_notification_delivery_suppression_reason",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code IN "
            "('temporary_io', 'transient_db', 'capability_error', 'other')",
            name="ck_notification_delivery_failure_code",
        ),
        CheckConstraint(
            "(status IN ('retryable', 'exhausted') AND failure_code IS NOT NULL) "
            "OR (status NOT IN ('retryable', 'exhausted') AND failure_code IS NULL)",
            name="ck_notification_delivery_failure_state",
        ),
        Index("ix_notification_delivery_due", "status", "retry_after", "created_at"),
    )
