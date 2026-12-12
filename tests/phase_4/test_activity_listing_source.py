"""Source-contract checks for Activity listing authorization and bounded query design."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _source(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_activity_listing_route_uses_workspace_membership_and_explicit_scope() -> None:
    router = _source("app/modules/activity/router.py")
    service = _source("app/modules/activity/service.py")
    assert 'prefix="/workspaces/{workspace_id}/activity"' in router
    assert '"/listing"' in router
    assert "Depends(require_workspace_member)" in router
    assert "ActivityEvent.workspace_id == workspace_id" in service
    assert "set_workspace_context" not in service


def test_listing_filters_search_and_keyset_order_are_database_side() -> None:
    service = _source("app/modules/activity/service.py")
    assert "ActivityEvent.category == request.category.value" in service
    assert "ActivityEvent.event_type == request.event_type.value" in service
    assert "ActivityEvent.related_project_id == request.project_id" in service
    assert "ActivityEvent.occurred_at >= request.occurred_from" in service
    assert "ActivityEvent.occurred_at < request.occurred_before" in service
    assert "func.to_tsvector" in service and "func.plainto_tsquery" in service
    assert "tuple_(ActivityEvent.occurred_at, ActivityEvent.id)" in service
    assert ".limit(request.page_size + 1)" in service
    assert ".offset(" not in service


def test_cursor_context_and_response_projection_exclude_internal_fields() -> None:
    service = _source("app/modules/activity/service.py")
    schema = _source("app/modules/activity/schemas.py")
    assert '"workspace": str(workspace_id)' in service
    assert '"sort": request.sort' in service
    assert '"context": context_hash' in service
    assert "ActivityEvent.idempotency_key" not in service
    assert "ActivityEvent.recorded_at" not in service
    assert "metadata_supported" in schema
    assert "actor_display_name: str | None = None" in schema


def test_activity_listing_is_read_only_and_does_not_mask_query_errors() -> None:
    service = _source("app/modules/activity/service.py")
    router = _source("app/modules/activity/router.py")
    assert "session.commit(" not in service
    assert "session.add(" not in service
    assert "except Exception" not in service
    assert "ActivityService.list_workspace_activity" in router
