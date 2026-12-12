"""Strict typed request and response schemas for account notifications."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NotificationReadStatusFilter = Literal["all", "unread", "read"]
NotificationCategoryFilter = Literal["all", "research", "documents"]
NotificationCategory = Literal["research", "documents"]
NotificationResourceType = Literal["research_job", "document"]
NotificationV1EventType = Literal[
    "research.completed",
    "research.failed",
    "research.cancelled",
    "document.indexed",
]
NotificationFailureClassification = Literal[
    "validation",
    "provider",
    "timeout",
    "storage",
    "unsupported",
    "other",
]
NotificationNavigationTargetType = Literal[
    "research_detail",
    "knowledge_base",
    "unavailable",
]

_RESEARCH_EVENTS = {"research.completed", "research.failed", "research.cancelled"}


class NotificationListingRequest(BaseModel):
    """Account-wide notification inbox filter and cursor pagination request."""

    model_config = ConfigDict(extra="forbid")

    read_status: NotificationReadStatusFilter = "all"
    category: NotificationCategoryFilter = "all"
    event_type: Optional[NotificationV1EventType] = None
    workspace_id: Optional[uuid.UUID] = None
    page_size: int = Field(default=30, ge=1, le=100)
    cursor: Optional[str] = Field(default=None, max_length=768)

    @field_validator("page_size", mode="before")
    @classmethod
    def require_strict_int_page_size(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("page_size must be an integer")
        return value

    @model_validator(mode="after")
    def validate_event_category_compatibility(self) -> "NotificationListingRequest":
        if self.event_type is not None and self.category != "all":
            expected = "research" if self.event_type in _RESEARCH_EVENTS else "documents"
            if self.category != expected:
                raise ValueError("event_type is incompatible with category")
        return self


class NotificationNavigationTarget(BaseModel):
    """Safe internal destination metadata derived from verified resource state."""

    model_config = ConfigDict(extra="forbid")

    available: bool
    target_type: NotificationNavigationTargetType
    workspace_id: Optional[uuid.UUID] = None
    resource_id: Optional[uuid.UUID] = None
    related_project_id: Optional[uuid.UUID] = None
    path: Optional[str] = None


class NotificationItem(BaseModel):
    """Public notification item projection excluding persistence and security internals."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    event_type: NotificationV1EventType
    category: NotificationCategory
    workspace_id: uuid.UUID
    workspace_name: Optional[str] = None
    resource_type: NotificationResourceType
    resource_id: uuid.UUID
    resource_label: Optional[str] = None
    related_project_id: Optional[uuid.UUID] = None
    failure_code: Optional[NotificationFailureClassification] = None
    created_at: datetime
    occurred_at: datetime
    read_at: Optional[datetime] = None
    is_read: bool
    navigation: NotificationNavigationTarget


class NotificationListingResponse(BaseModel):
    """Keyset-paginated notification listing response."""

    model_config = ConfigDict(extra="forbid")

    items: list[NotificationItem]
    page_size: int
    has_more: bool
    next_cursor: Optional[str] = None


class NotificationUnreadCountResponse(BaseModel):
    """Authoritative account-wide unread notification count."""

    model_config = ConfigDict(extra="forbid")

    unread_count: int
    generated_at: datetime


class NotificationStateResponse(BaseModel):
    """Compact account notification polling and change-detection state."""

    model_config = ConfigDict(extra="forbid")

    unread_count: int
    latest_notification_id: Optional[uuid.UUID] = None
    latest_created_at: Optional[datetime] = None
    latest_is_read: Optional[bool] = None
    workspace_scope_token: str
    generated_at: datetime


class NotificationMarkReadResponse(BaseModel):
    """Authoritative result of marking one notification as read."""

    model_config = ConfigDict(extra="forbid")

    notification_id: uuid.UUID
    read_at: datetime
    is_read: Literal[True] = True


class NotificationMarkAllReadResponse(BaseModel):
    """Authoritative result of marking all currently visible unread notifications read."""

    model_config = ConfigDict(extra="forbid")

    marked_count: int
    unread_count: int
    generated_at: datetime
