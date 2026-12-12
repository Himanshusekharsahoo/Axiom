"""Pure-domain coverage for the prospective Activity event contract (no database)."""

from datetime import datetime, timezone
import uuid

import pytest
from pydantic import ValidationError

from app.modules.activity.domain import (
    ActivityActorType,
    ActivityCategory,
    ActivityEventInput,
    ActivityEventType,
    ActivityResourceType,
    research_display_label,
    stable_activity_key,
)


def make_event(**overrides) -> ActivityEventInput:
    values = {
        "workspace_id": uuid.uuid4(),
        "category": ActivityCategory.RESEARCH,
        "event_type": ActivityEventType.RESEARCH_SUBMITTED,
        "occurred_at": datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc),
        "actor_type": ActivityActorType.USER,
        "actor_user_id": uuid.uuid4(),
        "resource_type": ActivityResourceType.RESEARCH_JOB,
        "resource_id": uuid.uuid4(),
        "resource_label": "  Example   inquiry  ",
        "idempotency_key": uuid.uuid4(),
    }
    values.update(overrides)
    return ActivityEventInput(**values)


def test_event_normalizes_timestamp_label_and_preserves_event_identity() -> None:
    event = make_event(occurred_at=datetime(2026, 1, 2, 8, 34, tzinfo=timezone.utc))

    assert event.occurred_at.utcoffset().total_seconds() == 0
    assert event.resource_label == "Example inquiry"
    assert event.idempotency_key


def test_event_rejects_naive_timestamp_and_category_resource_mismatch() -> None:
    with pytest.raises(ValidationError):
        make_event(occurred_at=datetime(2026, 1, 2, 3, 4))
    with pytest.raises(ValidationError):
        make_event(category=ActivityCategory.DOCUMENTS)
    with pytest.raises(ValidationError):
        make_event(resource_type=ActivityResourceType.DOCUMENT)


def test_event_specific_metadata_is_allowlisted_and_bounded() -> None:
    rename = make_event(
        category=ActivityCategory.PROJECTS,
        event_type=ActivityEventType.PROJECT_RENAMED,
        resource_type=ActivityResourceType.PROJECT,
        metadata={"previous_name": "Old project", "new_name": "New project"},
    )
    assert rename.metadata["new_name"] == "New project"

    with pytest.raises(ValidationError):
        make_event(metadata={"research_prompt": "private text"})
    with pytest.raises(ValidationError):
        make_event(
            event_type=ActivityEventType.RESEARCH_FAILED,
            metadata={"failure_code": "raw exception text"},
        )
    with pytest.raises(ValidationError):
        make_event(
            event_type=ActivityEventType.PROJECT_RENAMED,
            category=ActivityCategory.PROJECTS,
            resource_type=ActivityResourceType.PROJECT,
            metadata={"previous_name": "old", "new_name": "new", "secret": "not allowed"},
        )


def test_user_and_automated_actor_contracts_are_distinct() -> None:
    system_event = make_event(actor_type=ActivityActorType.SYSTEM, actor_user_id=None)
    worker_event = make_event(actor_type=ActivityActorType.WORKER, actor_user_id=None)
    assert system_event.actor_user_id is None
    assert worker_event.actor_user_id is None

    with pytest.raises(ValidationError):
        make_event(actor_user_id=None)
    with pytest.raises(ValidationError):
        make_event(actor_type=ActivityActorType.WORKER, actor_user_id=uuid.uuid4())


def test_research_display_label_is_short_and_never_returns_full_long_prompt() -> None:
    label = research_display_label("  a detailed\nresearch question " + "x" * 200)

    assert label is not None
    assert len(label) == 160
    assert label.endswith("…")
    assert research_display_label(" \n ") is None


def test_idempotency_identity_is_explicit_and_not_resource_type_event_uniqueness() -> None:
    first = make_event()
    repeated_legitimate_occurrence = make_event(
        resource_id=first.resource_id,
        event_type=ActivityEventType.RESEARCH_RECOVERED,
        idempotency_key=uuid.uuid4(),
    )

    assert first.idempotency_key != repeated_legitimate_occurrence.idempotency_key
    with pytest.raises(ValidationError):
        make_event(idempotency_key=None)


def test_stable_activity_key_repeats_for_the_same_durable_operation_identity() -> None:
    operation_id = uuid.uuid4()
    assert stable_activity_key("research.submitted", operation_id) == stable_activity_key(
        "research.submitted", operation_id
    )
    assert stable_activity_key("research.recovered", operation_id) != stable_activity_key(
        "research.submitted", operation_id
    )
    with pytest.raises(ValueError):
        stable_activity_key("research.submitted")
