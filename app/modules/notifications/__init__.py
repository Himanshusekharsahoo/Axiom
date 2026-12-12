"""Domain contracts, security context helpers, and V1 notification APIs."""

from app.modules.notifications.domain import (
    NOTIFICATION_ELIGIBLE_EVENT_TYPES,
    NOTIFICATION_EVENT_CATEGORY_MAP,
    NOTIFICATION_EVENT_RESOURCE_TYPE_MAP,
    NOTIFICATION_OUTBOX_AGGREGATE_TYPE,
    NOTIFICATION_OUTBOX_EVENT_TYPE,
    NOTIFICATION_V1_EVENT_TYPES,
    NotificationDeliveryStatus,
    NotificationFailureCode,
    NotificationSuppressionReason,
    build_notification_outbox_payload,
    set_authenticated_account_context,
)

__all__ = [
    "NOTIFICATION_ELIGIBLE_EVENT_TYPES",
    "NOTIFICATION_EVENT_CATEGORY_MAP",
    "NOTIFICATION_EVENT_RESOURCE_TYPE_MAP",
    "NOTIFICATION_OUTBOX_AGGREGATE_TYPE",
    "NOTIFICATION_OUTBOX_EVENT_TYPE",
    "NOTIFICATION_V1_EVENT_TYPES",
    "NotificationDeliveryStatus",
    "NotificationFailureCode",
    "NotificationSuppressionReason",
    "build_notification_outbox_payload",
    "set_authenticated_account_context",
]
