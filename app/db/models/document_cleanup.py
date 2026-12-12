"""Durable, narrowly scoped obligations to remove deleted document files."""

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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, GUID


class DocumentCleanupOperation(Base):
    """Storage identity and durable lifecycle for one committed document deletion."""

    __tablename__ = "document_cleanup_operations"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    outbox_event_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="5")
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

    __table_args__ = (
        # No document/project FK: cleanup identity must survive row and project deletion.
        UniqueConstraint("workspace_id", "document_id", name="uq_document_cleanup_ws_document"),
        UniqueConstraint("workspace_id", "id", name="uq_document_cleanup_ws_id"),
        UniqueConstraint("workspace_id", "outbox_event_id", name="uq_document_cleanup_ws_event"),
        ForeignKeyConstraint(
            ["workspace_id", "outbox_event_id"],
            ["outbox_events.workspace_id", "outbox_events.id"],
            name="fk_document_cleanup_ws_event",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "length(file_type) BETWEEN 1 AND 16",
            name="ck_document_cleanup_file_type_length",
        ),
        CheckConstraint("length(sha256_checksum) = 64", name="ck_document_cleanup_checksum_length"),
        CheckConstraint(
            "status IN ('pending', 'processing', 'retryable', 'completed', 'exhausted')",
            name="ck_document_cleanup_status",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 AND attempt_count <= max_attempts",
            name="ck_document_cleanup_attempts",
        ),
        CheckConstraint(
            "(status = 'processing' AND claim_task_id IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'processing' AND claim_task_id IS NULL AND claim_expires_at IS NULL)",
            name="ck_document_cleanup_claim",
        ),
        CheckConstraint(
            "(status = 'completed' AND completed_at IS NOT NULL) "
            "OR (status <> 'completed' AND completed_at IS NULL)",
            name="ck_document_cleanup_completion",
        ),
        CheckConstraint(
            "failure_code IS NULL OR failure_code IN "
            "('permission_denied', 'temporary_io', 'unsafe_target', 'identity_mismatch', 'other')",
            name="ck_document_cleanup_failure_code",
        ),
        CheckConstraint(
            "(status IN ('retryable', 'exhausted') AND failure_code IS NOT NULL) "
            "OR (status NOT IN ('retryable', 'exhausted') AND failure_code IS NULL)",
            name="ck_document_cleanup_failure_state",
        ),
        Index("ix_document_cleanup_due", "status", "retry_after", "created_at"),
    )
