"""Pure request, cursor, and response-metadata contract tests for Activity listing."""

from datetime import datetime, timezone
import uuid

import pytest
from pydantic import ValidationError

from app.modules.activity.domain import ActivityCategory, ActivityEventType
from app.modules.activity.schemas import ActivityListingRequest
from app.modules.activity.service import _cursor_context, _decode_cursor, _encode_cursor, _safe_metadata


def test_activity_listing_defaults_and_normalizes_filters() -> None:
    request = ActivityListingRequest(search="  review   of   evidence ", occurred_from="2026-01-01T01:00:00+01:00")
    assert request.page_size == 30
    assert request.sort == "newest"
    assert request.search == "review of evidence"
    assert request.occurred_from == datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("page_size", [0, 101])
def test_activity_listing_rejects_out_of_range_page_size(page_size: int) -> None:
    with pytest.raises(ValidationError):
        ActivityListingRequest(page_size=page_size)


def test_activity_listing_rejects_incompatible_category_and_event_type() -> None:
    with pytest.raises(ValidationError):
        ActivityListingRequest(category=ActivityCategory.DOCUMENTS, event_type=ActivityEventType.RESEARCH_FAILED)


def test_activity_listing_rejects_naive_or_reversed_date_ranges() -> None:
    with pytest.raises(ValidationError):
        ActivityListingRequest(occurred_from="2026-01-01T00:00:00")
    with pytest.raises(ValidationError):
        ActivityListingRequest(
            occurred_from="2026-02-01T00:00:00Z",
            occurred_before="2026-01-01T00:00:00Z",
        )


def test_cursor_round_trip_and_context_binding() -> None:
    workspace_id = uuid.uuid4()
    request = ActivityListingRequest(search="  a term ", sort="oldest")
    context = _cursor_context(workspace_id, request)
    event_id = uuid.uuid4()
    occurred_at = datetime(2026, 3, 4, 5, 6, 7, 123456, tzinfo=timezone.utc)
    cursor = _encode_cursor(occurred_at, event_id, context)

    assert _decode_cursor(cursor, expected_context=context) == (occurred_at, event_id)
    with pytest.raises(Exception):
        _decode_cursor(cursor, expected_context="different-workspace-or-filter")


def test_cursor_rejects_malformed_and_oversized_values() -> None:
    with pytest.raises(Exception):
        _decode_cursor("not-a-cursor", expected_context="context")
    with pytest.raises(Exception):
        _decode_cursor("A" * 769, expected_context="context")


def test_response_metadata_is_allowlisted_and_unknown_schema_is_hidden() -> None:
    assert _safe_metadata("project.renamed", 1, {"previous_name": "Old", "new_name": "New"}) == (
        {"previous_name": "Old", "new_name": "New"}, True
    )
    assert _safe_metadata("research.failed", 1, {"failure_code": "timeout", "exception": "private"}) == ({}, False)
    assert _safe_metadata("research.failed", 2, {"failure_code": "timeout"}) == ({}, False)

