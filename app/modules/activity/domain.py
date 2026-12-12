"""Typed, privacy-bounded event contract for future workspace Activity writes."""

from datetime import datetime, timezone
from enum import StrEnum
import json
import re
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.activity import ActivityEvent


class ActivityCategory(StrEnum):
    RESEARCH = "research"
    PROJECTS = "projects"
    DOCUMENTS = "documents"
    WORKSPACE = "workspace"


class ActivityActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"
    WORKER = "worker"


class ActivityResourceType(StrEnum):
    RESEARCH_JOB = "research_job"
    PROJECT = "project"
    DOCUMENT = "document"
    WORKSPACE = "workspace"


class ActivityEventType(StrEnum):
    RESEARCH_SUBMITTED = "research.submitted"
    RESEARCH_STARTED = "research.started"
    RESEARCH_COMPLETED = "research.completed"
    RESEARCH_FAILED = "research.failed"
    RESEARCH_CANCELLATION_REQUESTED = "research.cancellation_requested"
    RESEARCH_CANCELLED = "research.cancelled"
    RESEARCH_RECOVERED = "research.recovered"
    REPORT_GENERATED = "research.report_generated"
    PROJECT_CREATED = "project.created"
    PROJECT_RENAMED = "project.renamed"
    PROJECT_DESCRIPTION_UPDATED = "project.description_updated"
    PROJECT_SOFT_DELETED = "project.soft_deleted"
    DOCUMENT_UPLOADED = "document.uploaded"
    DOCUMENT_PROCESSING_STARTED = "document.processing_started"
    DOCUMENT_INDEXED = "document.indexed"
    DOCUMENT_PROCESSING_FAILED = "document.processing_failed"
    DOCUMENT_ATTACHED_TO_PROJECT = "document.attached_to_project"
    DOCUMENT_DETACHED_FROM_PROJECT = "document.detached_from_project"
    WORKSPACE_CREATED = "workspace.created"
    WORKSPACE_RENAMED = "workspace.renamed"


_EVENT_CONTRACTS = {
    **{event: (ActivityCategory.RESEARCH, ActivityResourceType.RESEARCH_JOB) for event in (
        ActivityEventType.RESEARCH_SUBMITTED,
        ActivityEventType.RESEARCH_STARTED,
        ActivityEventType.RESEARCH_COMPLETED,
        ActivityEventType.RESEARCH_FAILED,
        ActivityEventType.RESEARCH_CANCELLATION_REQUESTED,
        ActivityEventType.RESEARCH_CANCELLED,
        ActivityEventType.RESEARCH_RECOVERED,
        ActivityEventType.REPORT_GENERATED,
    )},
    **{event: (ActivityCategory.PROJECTS, ActivityResourceType.PROJECT) for event in (
        ActivityEventType.PROJECT_CREATED,
        ActivityEventType.PROJECT_RENAMED,
        ActivityEventType.PROJECT_DESCRIPTION_UPDATED,
        ActivityEventType.PROJECT_SOFT_DELETED,
    )},
    **{event: (ActivityCategory.DOCUMENTS, ActivityResourceType.DOCUMENT) for event in (
        ActivityEventType.DOCUMENT_UPLOADED,
        ActivityEventType.DOCUMENT_PROCESSING_STARTED,
        ActivityEventType.DOCUMENT_INDEXED,
        ActivityEventType.DOCUMENT_PROCESSING_FAILED,
        ActivityEventType.DOCUMENT_ATTACHED_TO_PROJECT,
        ActivityEventType.DOCUMENT_DETACHED_FROM_PROJECT,
    )},
    **{event: (ActivityCategory.WORKSPACE, ActivityResourceType.WORKSPACE) for event in (
        ActivityEventType.WORKSPACE_CREATED,
        ActivityEventType.WORKSPACE_RENAMED,
    )},
}
_RENAME_EVENTS = {ActivityEventType.PROJECT_RENAMED, ActivityEventType.WORKSPACE_RENAMED}
_FAILURE_EVENTS = {ActivityEventType.RESEARCH_FAILED, ActivityEventType.DOCUMENT_PROCESSING_FAILED}
_FAILURE_CODES = {"validation", "provider", "timeout", "storage", "unsupported", "other"}


class ActivityEventInput(BaseModel):
    """Validated immutable event payload; callers choose and reuse its idempotency key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    workspace_id: uuid.UUID
    category: ActivityCategory
    event_type: ActivityEventType
    schema_version: int = Field(default=1, ge=1, le=32767)
    occurred_at: datetime
    actor_type: ActivityActorType
    actor_user_id: uuid.UUID | None = None
    resource_type: ActivityResourceType
    resource_id: uuid.UUID
    related_project_id: uuid.UUID | None = None
    resource_label: str | None = Field(default=None, max_length=255)
    metadata: dict[str, str] = Field(default_factory=dict)
    idempotency_key: uuid.UUID

    @field_validator("occurred_at")
    @classmethod
    def require_aware_utc_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value.astimezone(timezone.utc)

    @field_validator("resource_label")
    @classmethod
    def normalize_label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = re.sub(r"\s+", " ", value).strip()
        if len(normalized) > 255:
            raise ValueError("resource_label must be at most 255 characters")
        return normalized or None

    @model_validator(mode="after")
    def validate_event_contract(self) -> "ActivityEventInput":
        category, resource_type = _EVENT_CONTRACTS[self.event_type]
        if self.category != category or self.resource_type != resource_type:
            raise ValueError("event category and primary resource must match event_type")
        if self.actor_type == ActivityActorType.USER and self.actor_user_id is None:
            raise ValueError("user events require actor_user_id")
        if self.actor_type != ActivityActorType.USER and self.actor_user_id is not None:
            raise ValueError("system and worker events cannot claim a user actor")

        expected_keys: set[str] = set()
        if self.event_type in _RENAME_EVENTS:
            expected_keys = {"previous_name", "new_name"}
        elif self.event_type in _FAILURE_EVENTS:
            expected_keys = {"failure_code"}
        if set(self.metadata) != expected_keys:
            raise ValueError("metadata keys do not match the event-specific contract")
        if any(not value.strip() or len(value) > 255 for value in self.metadata.values()):
            raise ValueError("metadata values must be non-empty and at most 255 characters")
        if self.event_type in _FAILURE_EVENTS and self.metadata["failure_code"] not in _FAILURE_CODES:
            raise ValueError("failure_code is not an approved normalized classification")
        if len(json.dumps(self.metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 1024:
            raise ValueError("event metadata exceeds the bounded payload size")
        return self


class ActivityIdempotencyConflict(ValueError):
    """The same workspace idempotency key was reused for different event data."""


def research_display_label(topic: str, *, limit: int = 160) -> str | None:
    """Return a bounded short label; never store the full research prompt as event metadata."""
    if not 1 <= limit <= 160:
        raise ValueError("research display labels are limited to 160 characters")
    normalized = re.sub(r"\s+", " ", topic).strip()
    if not normalized:
        return None
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(1, limit - 1)].rstrip() + "…"


def stable_activity_key(namespace: str, *identifiers: object) -> uuid.UUID:
    """Derive an idempotency key from an already-durable logical operation identity."""
    if not namespace or not identifiers:
        raise ValueError("Activity idempotency requires a namespace and operation identity")
    identity = ":".join(str(value) for value in identifiers)
    return uuid.uuid5(uuid.NAMESPACE_URL, f"axiom-activity:v1:{namespace}:{identity}")


def _event_values(event: ActivityEventInput) -> dict:
    values = event.model_dump(mode="python")
    values["category"] = event.category.value
    values["event_type"] = event.event_type.value
    values["actor_type"] = event.actor_type.value
    values["resource_type"] = event.resource_type.value
    return values


async def append_activity_event(session: AsyncSession, event: ActivityEventInput) -> ActivityEvent:
    """Add to the caller's transaction without committing it."""
    values = _event_values(event)
    record_values = {
        **{name: values[name] for name in (
            "id", "workspace_id", "category", "event_type", "schema_version", "occurred_at",
            "actor_type", "actor_user_id", "resource_type", "resource_id", "related_project_id", "resource_label",
        )},
        "event_metadata": values["metadata"],
        "idempotency_key": values["idempotency_key"],
    }
    dialect = session.bind.dialect.name if session.bind is not None else ""
    if dialect == "postgresql":
        statement = pg_insert(ActivityEvent).values(**record_values)
    elif dialect == "sqlite":
        statement = sqlite_insert(ActivityEvent).values(**record_values)
    else:
        raise RuntimeError("Activity persistence requires a configured PostgreSQL or SQLite session")

    inserted = await session.execute(
        statement.on_conflict_do_nothing(index_elements=["workspace_id", "idempotency_key"])
        .returning(ActivityEvent)
    )
    record = inserted.scalar_one_or_none()
    if record is not None:
        return record

    existing = await session.scalar(select(ActivityEvent).where(
        ActivityEvent.workspace_id == event.workspace_id,
        ActivityEvent.idempotency_key == event.idempotency_key,
    ))
    if existing is None:
        raise RuntimeError("Activity idempotency conflict could not be resolved in the caller transaction")
    comparable = (
        "category", "event_type", "schema_version", "occurred_at", "actor_type", "actor_user_id",
        "resource_type", "resource_id", "related_project_id", "resource_label", "metadata",
    )
    if any(getattr(existing, name if name != "metadata" else "event_metadata") != values[name] for name in comparable):
        raise ActivityIdempotencyConflict("idempotency key already identifies different Activity data")
    return existing
