"""Request and response contracts for the read-only workspace Activity API."""

from datetime import datetime, timezone
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.activity.domain import ActivityCategory, ActivityEventType


class ActivityListingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search: str | None = Field(default=None, max_length=200)
    category: ActivityCategory | None = None
    event_type: ActivityEventType | None = None
    project_id: uuid.UUID | None = None
    occurred_from: datetime | None = None
    occurred_before: datetime | None = None
    sort: Literal["newest", "oldest"] = "newest"
    page_size: int = Field(default=30, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=768)

    @field_validator("search")
    @classmethod
    def normalize_search(cls, value: str | None) -> str | None:
        normalized = " ".join(value.split()) if value else None
        return normalized or None

    @field_validator("occurred_from", "occurred_before")
    @classmethod
    def normalize_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Activity date filters must include a timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def validate_filters(self) -> "ActivityListingRequest":
        if self.occurred_from and self.occurred_before and self.occurred_from >= self.occurred_before:
            raise ValueError("occurred_from must be earlier than occurred_before")
        if self.event_type is not None:
            prefix = self.event_type.value.split(".", 1)[0]
            expected = {"research": "research", "project": "projects", "document": "documents", "workspace": "workspace"}[prefix]
            if self.category is not None and self.category.value != expected:
                raise ValueError("event_type is incompatible with category")
        return self


class ActivityListingItem(BaseModel):
    """Explicit public projection; excludes persistence and authorization internals."""

    id: uuid.UUID
    category: str
    event_type: str
    schema_version: int
    occurred_at: datetime
    actor_type: str
    actor_display_name: str | None = None
    resource_type: str
    resource_id: uuid.UUID
    resource_label: str | None = None
    related_project_id: uuid.UUID | None = None
    related_project_name: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)
    metadata_supported: bool = True
    navigation_available: bool = False
    navigation_path: str | None = None
    related_project_navigation_path: str | None = None


class ActivityListingResponse(BaseModel):
    items: list[ActivityListingItem]
    has_more: bool
    next_cursor: str | None = None
    page_size: int
