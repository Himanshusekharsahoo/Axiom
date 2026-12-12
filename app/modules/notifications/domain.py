"""Domain contracts and signed account-context binding for notifications foundation."""

from __future__ import annotations

from enum import StrEnum
import uuid
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import set_account_context

if TYPE_CHECKING:
    from app.api.dependencies import AuthenticatedSessionContext

NOTIFICATION_ELIGIBLE_EVENT_TYPES: frozenset[str] = frozenset({
    "research.completed",
    "research.failed",
    "research.cancelled",
    "document.indexed",
    "document.processing_failed",
})

NOTIFICATION_V1_EVENT_TYPES: frozenset[str] = frozenset({
    "research.completed",
    "research.failed",
    "research.cancelled",
    "document.indexed",
})

NOTIFICATION_EVENT_CATEGORY_MAP: dict[str, str] = {
    "research.completed": "research",
    "research.failed": "research",
    "research.cancelled": "research",
    "document.indexed": "documents",
}

NOTIFICATION_EVENT_RESOURCE_TYPE_MAP: dict[str, str] = {
    "research.completed": "research_job",
    "research.failed": "research_job",
    "research.cancelled": "research_job",
    "document.indexed": "document",
}

NOTIFICATION_OUTBOX_EVENT_TYPE = "notification.deliver"
NOTIFICATION_OUTBOX_AGGREGATE_TYPE = "notification_deliveries"


class NotificationDeliveryStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    RETRYABLE = "retryable"
    COMPLETED = "completed"
    SUPPRESSED = "suppressed"
    EXHAUSTED = "exhausted"


class NotificationSuppressionReason(StrEnum):
    RECIPIENT_UNAVAILABLE = "recipient_unavailable"
    RECIPIENT_INACTIVE = "recipient_inactive"
    MEMBERSHIP_INACTIVE = "membership_inactive"
    WORKSPACE_DELETED = "workspace_deleted"
    DOCUMENT_NOT_TERMINAL = "document_not_terminal"
    INELIGIBLE_EVENT = "ineligible_event"
    DUPLICATE_NOTIFICATION = "duplicate_notification"


class NotificationFailureCode(StrEnum):
    TEMPORARY_IO = "temporary_io"
    TRANSIENT_DB = "transient_db"
    CAPABILITY_ERROR = "capability_error"
    OTHER = "other"


def build_notification_outbox_payload(delivery_id: uuid.UUID) -> dict[str, str]:
    """Return the minimal notification Outbox payload binding."""
    return {"delivery_id": str(delivery_id).lower()}


async def set_authenticated_account_context(
    session: AsyncSession,
    auth_session: "AuthenticatedSessionContext",
) -> None:
    """Bind an already-authenticated request session to transaction-local PostgreSQL RLS."""
    await set_account_context(
        session,
        user_id=auth_session.user_id,
        session_id=auth_session.session_id,
        token_version=auth_session.token_version,
        access_expires_at=auth_session.access_expires_at,
    )
