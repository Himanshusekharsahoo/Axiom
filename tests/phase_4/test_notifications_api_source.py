"""Focused unit, API-contract, and source-contract regression tests for J-11C.3 notification APIs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import uuid

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, generate_random_token, hash_token
from app.db.models.activity import ActivityEvent
from app.db.models.documents import Document
from app.db.models.identity import RefreshTokenRecord, User
from app.db.models.notifications import NotificationDeliveryOperation, UserNotification
from app.db.models.outbox import OutboxEvent
from app.db.models.research import ResearchJob
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.notifications.router import router as notifications_router
from app.modules.notifications.schemas import NotificationListingRequest
from app.modules.notifications.service import (
    _cursor_context,
    _decode_cursor,
    _encode_cursor,
    _safe_failure_code,
    _safe_resource_label,
)

ROOT = Path(__file__).resolve().parents[2]


async def _seed_notification(
    db_session: AsyncSession,
    *,
    user: User,
    workspace: Workspace,
    event_type: str = "research.completed",
    resource_type: str = "research_job",
    resource_id: uuid.UUID | None = None,
    related_project_id: uuid.UUID | None = None,
    resource_label: str | None = "AI Safety Benchmark",
    metadata: dict | None = None,
    created_at: datetime | None = None,
    occurred_at: datetime | None = None,
    read_at: datetime | None = None,
) -> UserNotification:
    now = datetime.now(timezone.utc)
    ev_created = created_at or now
    ev_occurred = occurred_at or (ev_created - timedelta(seconds=5))
    category = "documents" if event_type.startswith("document.") else "research"
    ae_id = uuid.uuid4()
    res_id = resource_id or uuid.uuid4()

    activity = ActivityEvent(
        id=ae_id,
        workspace_id=workspace.id,
        category=category,
        event_type=event_type,
        schema_version=1,
        occurred_at=ev_occurred,
        recorded_at=ev_occurred,
        actor_type="worker",
        actor_user_id=None,
        resource_type=resource_type,
        resource_id=res_id,
        related_project_id=related_project_id,
        resource_label=resource_label,
        event_metadata=metadata or {},
        idempotency_key=uuid.uuid4(),
    )
    notif = UserNotification(
        id=uuid.uuid4(),
        user_id=user.id,
        activity_event_id=ae_id,
        read_at=read_at,
        created_at=ev_created,
    )
    db_session.add_all([activity, notif])
    await db_session.commit()
    await db_session.refresh(notif)
    return notif


# ----------------------------------------------------------------------------
# Unit Tests: Schemas, Cursor Binding & Metadata Sanitization
# ----------------------------------------------------------------------------


def test_listing_request_validation_and_v1_event_restrictions():
    req = NotificationListingRequest()
    assert req.read_status == "all"
    assert req.category == "all"
    assert req.event_type is None
    assert req.workspace_id is None
    assert req.page_size == 30

    with pytest.raises(ValidationError):
        NotificationListingRequest(user_id=uuid.uuid4())
    with pytest.raises(ValidationError):
        NotificationListingRequest(sort="oldest")
    with pytest.raises(ValidationError):
        NotificationListingRequest(event_type="document.processing_failed")
    with pytest.raises(ValidationError):
        NotificationListingRequest(category="documents", event_type="research.completed")
    with pytest.raises(ValidationError):
        NotificationListingRequest(category="research", event_type="document.indexed")

    for bad_size in (0, -1, 101, True, 5.5, "10"):
        with pytest.raises(ValidationError):
            NotificationListingRequest(page_size=bad_size)


def test_cursor_roundtrip_tampering_and_cross_account_rejection():
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    req_a = NotificationListingRequest(read_status="unread", category="research", page_size=10)
    ctx_a = _cursor_context(user_a, req_a)
    ctx_b = _cursor_context(user_b, req_a)
    ctx_other_filter = _cursor_context(user_a, NotificationListingRequest(read_status="read"))

    ts = datetime(2026, 6, 1, 12, 0, 0, 654321, tzinfo=timezone.utc)
    nid = uuid.uuid4()
    cursor = _encode_cursor(ts, nid, ctx_a)

    assert _decode_cursor(cursor, expected_context=ctx_a) == (ts, nid)
    for bad_expected in (ctx_b, ctx_other_filter):
        with pytest.raises(Exception):
            _decode_cursor(cursor, expected_context=bad_expected)
    for malformed in ("", "not-valid-base64!", "A" * 769):
        with pytest.raises(Exception):
            _decode_cursor(malformed, expected_context=ctx_a)


def test_metadata_and_resource_label_sanitization():
    assert _safe_failure_code("research.failed", 1, {"failure_code": "timeout"}) == "timeout"
    assert _safe_failure_code("research.failed", 1, {"failure_code": "timeout", "trace": "raw"}) is None
    assert _safe_failure_code("research.failed", 2, {"failure_code": "timeout"}) is None
    assert _safe_failure_code("research.completed", 1, {"failure_code": "timeout"}) is None
    assert _safe_resource_label("  Line1\n\tLine2\x00 ") == "Line1 Line2"
    assert len(_safe_resource_label("x" * 300) or "") == 255


# ----------------------------------------------------------------------------
# API Contract Tests: Auth, Isolation, Visibility, Pagination & Read Mutations
# ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_notification_endpoints_require_active_valid_session_and_reject_revocation(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
):
    user = await create_user_helper(email=f"notif-auth-{uuid.uuid4()}@example.test")
    family_id = uuid.uuid4()
    refresh_rec = RefreshTokenRecord(
        user_id=user.id,
        family_id=family_id,
        token_hash=hash_token(generate_random_token()),
        expires_at=datetime.now(timezone.utc) + timedelta(days=7),
    )
    db_session.add(refresh_rec)
    await db_session.commit()

    valid_token = create_access_token(
        subject=str(user.id),
        session_id=str(family_id),
        token_version=user.token_version,
    )
    headers = {"Authorization": f"Bearer {valid_token}"}

    # Unauthenticated requests fail closed.
    assert (await client.post("/api/v1/notifications/listing", json={})).status_code == 401
    assert (await client.get("/api/v1/notifications/unread-count")).status_code == 401
    assert (await client.get("/api/v1/notifications/state")).status_code == 401
    assert (await client.post("/api/v1/notifications/read-all")).status_code == 401
    assert (await client.post(f"/api/v1/notifications/{uuid.uuid4()}/read")).status_code == 401

    # Valid session succeeds and enforces private/no-store cache headers.
    ok_res = await client.get("/api/v1/notifications/unread-count", headers=headers)
    assert ok_res.status_code == 200
    assert ok_res.headers.get("cache-control") == "private, no-store"
    assert ok_res.headers.get("pragma") == "no-cache"

    # Caller-supplied user_id rejected strictly on listing.
    bad_payload = await client.post(
        "/api/v1/notifications/listing",
        headers=headers,
        json={"user_id": str(user.id)},
    )
    assert bad_payload.status_code == 422

    # Stale token_version fails closed.
    stale_tv_token = create_access_token(
        subject=str(user.id),
        session_id=str(family_id),
        token_version=user.token_version + 1,
    )
    assert (
        await client.get(
            "/api/v1/notifications/state",
            headers={"Authorization": f"Bearer {stale_tv_token}"},
        )
    ).status_code == 401

    # Revoked session loses notification access immediately.
    refresh_rec.is_revoked = True
    await db_session.commit()
    assert (await client.get("/api/v1/notifications/unread-count", headers=headers)).status_code == 401
    assert (await client.post("/api/v1/notifications/read-all", headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_account_isolation_workspace_visibility_and_restoration_preserve_read_state(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
    create_workspace_and_project_helper,
):
    user_a = await create_user_helper(email=f"notif-iso-a-{uuid.uuid4()}@example.test")
    user_b = await create_user_helper(email=f"notif-iso-b-{uuid.uuid4()}@example.test")
    headers_a = await auth_headers_helper(user_a)
    headers_b = await auth_headers_helper(user_b)

    ws_a1, proj_a1 = await create_workspace_and_project_helper(user_a)
    ws_a2, _ = await create_workspace_and_project_helper(user_a)
    ws_b, _ = await create_workspace_and_project_helper(user_b)

    job_a1 = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=ws_a1.id,
        project_id=proj_a1.id,
        created_by_user_id=user_a.id,
        idempotency_key=f"job-{uuid.uuid4()}",
        topic="Accessible Research",
        engine_type="native",
        status="completed",
    )
    db_session.add(job_a1)
    await db_session.commit()

    t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
    n_a1 = await _seed_notification(
        db_session,
        user=user_a,
        workspace=ws_a1,
        event_type="research.completed",
        resource_type="research_job",
        resource_id=job_a1.id,
        related_project_id=proj_a1.id,
        created_at=t0 + timedelta(seconds=10),
    )
    n_a2 = await _seed_notification(
        db_session,
        user=user_a,
        workspace=ws_a2,
        event_type="document.indexed",
        resource_type="document",
        resource_id=uuid.uuid4(),
        created_at=t0 + timedelta(seconds=20),
    )
    n_b = await _seed_notification(
        db_session,
        user=user_b,
        workspace=ws_b,
        event_type="research.failed",
        resource_type="research_job",
        metadata={"failure_code": "provider"},
        created_at=t0 + timedelta(seconds=30),
    )

    # Pending/exhausted delivery operations MUST NOT affect unread count or listing.
    db_session.add(
        OutboxEvent(
            id=(pending_ob := uuid.uuid4()),
            workspace_id=ws_a1.id,
            aggregate_type="notification_deliveries",
            aggregate_id=(pending_del := uuid.uuid4()),
            event_type="notification.deliver",
            payload={"delivery_id": str(pending_del)},
            status="pending",
        )
    )
    db_session.add(
        ActivityEvent(
            id=(pending_ae := uuid.uuid4()),
            workspace_id=ws_a1.id,
            category="research",
            event_type="research.cancelled",
            schema_version=1,
            occurred_at=t0,
            actor_type="system",
            resource_type="research_job",
            resource_id=uuid.uuid4(),
            resource_label="Pending Delivery",
            event_metadata={},
            idempotency_key=uuid.uuid4(),
        )
    )
    db_session.add(
        NotificationDeliveryOperation(
            id=pending_del,
            workspace_id=ws_a1.id,
            user_id=user_a.id,
            activity_event_id=pending_ae,
            outbox_event_id=pending_ob,
            status="pending",
        )
    )
    await db_session.commit()

    # Cross-account isolation on listing, counts, and mark-read.
    assert (await client.get("/api/v1/notifications/unread-count", headers=headers_a)).json()["unread_count"] == 2
    assert (await client.get("/api/v1/notifications/unread-count", headers=headers_b)).json()["unread_count"] == 1
    assert (await client.post(f"/api/v1/notifications/{n_b.id}/read", headers=headers_a)).status_code == 404
    assert (await client.post(f"/api/v1/notifications/{n_a1.id}/read", headers=headers_b)).status_code == 404

    # Unauthorized workspace narrowing filter discloses nothing.
    hidden_ws_filter = await client.post(
        "/api/v1/notifications/listing",
        headers=headers_a,
        json={"workspace_id": str(ws_b.id)},
    )
    assert hidden_ws_filter.status_code == 200
    assert hidden_ws_filter.json()["items"] == []

    # Mark n_a1 read, then remove membership in ws_a1 -> excluded from listing/count/mark-read.
    mark_one = await client.post(f"/api/v1/notifications/{n_a1.id}/read", headers=headers_a)
    assert mark_one.status_code == 200
    first_read_at = mark_one.json()["read_at"]

    member_a1 = await db_session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == ws_a1.id,
            WorkspaceMember.user_id == user_a.id,
        )
    )
    member_a1.is_active = False
    await db_session.commit()

    list_hidden = await client.post("/api/v1/notifications/listing", headers=headers_a, json={})
    assert [item["id"] for item in list_hidden.json()["items"]] == [str(n_a2.id)]
    assert (await client.post(f"/api/v1/notifications/{n_a1.id}/read", headers=headers_a)).status_code == 404

    # Soft-delete ws_a2 -> inbox is empty and unread_count is 0, records retained.
    ws_a2.deleted_at = datetime.now(timezone.utc)
    await db_session.commit()
    assert (await client.get("/api/v1/notifications/unread-count", headers=headers_a)).json()["unread_count"] == 0
    assert (await client.post("/api/v1/notifications/listing", headers=headers_a, json={})).json()["items"] == []

    # Restore membership in ws_a1 -> n_a1 becomes visible again with read_at preserved!
    member_a1.is_active = True
    await db_session.commit()
    restored = await client.post("/api/v1/notifications/listing", headers=headers_a, json={})
    assert len(restored.json()["items"]) == 1
    assert restored.json()["items"][0]["id"] == str(n_a1.id)
    assert restored.json()["items"][0]["read_at"] == first_read_at
    assert restored.json()["items"][0]["is_read"] is True


@pytest.mark.asyncio
async def test_keyset_pagination_filters_navigation_and_mark_all_semantics(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
    create_workspace_and_project_helper,
):
    user = await create_user_helper(email=f"notif-page-{uuid.uuid4()}@example.test")
    other = await create_user_helper(email=f"notif-page-other-{uuid.uuid4()}@example.test")
    headers = await auth_headers_helper(user)
    other_headers = await auth_headers_helper(other)
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=f"job-{uuid.uuid4()}",
        topic="Full research topic prompt not exposed directly",
        engine_type="native",
        status="failed",
    )
    doc = Document(
        id=uuid.uuid4(),
        workspace_id=ws.id,
        project_id=proj.id,
        title="Indexed Paper",
        original_filename="paper.pdf",
        file_type="pdf",
        s3_key=f"documents/{ws.id}/{proj.id}/paper.pdf",
        parsing_status="completed",
    )
    db_session.add_all([job, doc])
    await db_session.commit()

    tie_time = datetime(2026, 6, 2, 8, 0, 0, tzinfo=timezone.utc)
    n1 = await _seed_notification(
        db_session,
        user=user,
        workspace=ws,
        event_type="research.failed",
        resource_type="research_job",
        resource_id=job.id,
        related_project_id=proj.id,
        metadata={"failure_code": "timeout", "internal_trace": "must-not-leak"},
        created_at=tie_time,
    )
    n2 = await _seed_notification(
        db_session,
        user=user,
        workspace=ws,
        event_type="document.indexed",
        resource_type="document",
        resource_id=doc.id,
        related_project_id=proj.id,
        created_at=tie_time,
    )
    n3 = await _seed_notification(
        db_session,
        user=user,
        workspace=ws,
        event_type="research.cancelled",
        resource_type="research_job",
        resource_id=uuid.uuid4(),  # Missing/deleted resource
        created_at=tie_time - timedelta(seconds=10),
    )

    ordered_ids = sorted([n1.id, n2.id], reverse=True) + [n3.id]

    page1 = await client.post("/api/v1/notifications/listing", headers=headers, json={"page_size": 2})
    assert page1.status_code == 200
    body1 = page1.json()
    assert body1["has_more"] is True
    assert body1["next_cursor"] is not None
    assert [i["id"] for i in body1["items"]] == [str(ordered_ids[0]), str(ordered_ids[1])]

    # Verify navigation targets and field confidentiality.
    by_id = {item["id"]: item for item in body1["items"]}
    for item in body1["items"]:
        assert set(item.keys()) == {
            "id",
            "event_type",
            "category",
            "workspace_id",
            "workspace_name",
            "resource_type",
            "resource_id",
            "resource_label",
            "related_project_id",
            "failure_code",
            "created_at",
            "occurred_at",
            "read_at",
            "is_read",
            "navigation",
        }
        assert "user_id" not in item

    res_item = by_id[str(n1.id)]
    assert res_item["navigation"] == {
        "available": True,
        "target_type": "research_detail",
        "workspace_id": str(ws.id),
        "resource_id": str(job.id),
        "related_project_id": str(proj.id),
        "path": f"/w/{ws.id}/research/{job.id}",
    }
    # Invalid extra key in n1 metadata causes safe fail-closed failure_code=None.
    assert res_item["failure_code"] is None

    doc_item = by_id[str(n2.id)]
    assert doc_item["navigation"] == {
        "available": True,
        "target_type": "knowledge_base",
        "workspace_id": str(ws.id),
        "resource_id": str(doc.id),
        "related_project_id": str(proj.id),
        "path": f"/w/{ws.id}/knowledge",
    }

    # Cursor continuation retrieves final page without duplicates, plus unavailable nav target for n3.
    page2 = await client.post(
        "/api/v1/notifications/listing",
        headers=headers,
        json={"page_size": 2, "cursor": body1["next_cursor"]},
    )
    assert page2.status_code == 200
    body2 = page2.json()
    assert body2["has_more"] is False
    assert body2["next_cursor"] is None
    assert [i["id"] for i in body2["items"]] == [str(n3.id)]
    assert body2["items"][0]["navigation"] == {
        "available": False,
        "target_type": "unavailable",
        "workspace_id": None,
        "resource_id": None,
        "related_project_id": None,
        "path": None,
    }

    # Cursor rejected for mismatched filter or different user.
    assert (
        await client.post(
            "/api/v1/notifications/listing",
            headers=headers,
            json={"read_status": "unread", "cursor": body1["next_cursor"]},
        )
    ).status_code == 400
    assert (
        await client.post(
            "/api/v1/notifications/listing",
            headers=other_headers,
            json={"cursor": body1["next_cursor"]},
        )
    ).status_code == 400

    # Mark one is idempotent and preserves first read_at; polling state tracks change.
    state_before = (await client.get("/api/v1/notifications/state", headers=headers)).json()
    assert state_before["unread_count"] == 3
    first_mark = (await client.post(f"/api/v1/notifications/{n1.id}/read", headers=headers)).json()
    repeat_mark = (await client.post(f"/api/v1/notifications/{n1.id}/read", headers=headers)).json()
    assert first_mark["read_at"] == repeat_mark["read_at"]

    # Mark-all affects remaining unread notifications and preserves n1.read_at.
    mark_all = await client.post("/api/v1/notifications/read-all", headers=headers)
    assert mark_all.status_code == 200
    assert mark_all.json()["marked_count"] == 2
    assert mark_all.json()["unread_count"] == 0
    await db_session.refresh(n1)
    assert n1.read_at is not None


# ----------------------------------------------------------------------------
# Source-Contract Checks
# ----------------------------------------------------------------------------


def test_notification_router_order_security_and_frozen_scope_source_contracts():
    route_paths = [route.path for route in notifications_router.routes]
    assert route_paths.index("/notifications/read-all") < route_paths.index("/notifications/{notification_id}/read")
    assert "/notifications/listing" in route_paths
    assert "/notifications/unread-count" in route_paths
    assert "/notifications/state" in route_paths

    router_src = (ROOT / "app" / "modules" / "notifications" / "router.py").read_text(encoding="utf-8")
    service_src = (ROOT / "app" / "modules" / "notifications" / "service.py").read_text(encoding="utf-8")
    schemas_src = (ROOT / "app" / "modules" / "notifications" / "schemas.py").read_text(encoding="utf-8")
    api_router_src = (ROOT / "app" / "api" / "router.py").read_text(encoding="utf-8")

    assert "notifications_router" in api_router_src
    assert "Depends(get_current_active_user)" in router_src
    assert "private, no-store" in router_src
    assert "set_authenticated_account_context" in service_src
    assert "public.current_authorized_user_id()" in service_src
    assert "public.mark_notification_read(:nid)" in service_src
    assert "public.mark_all_notifications_read()" in service_src
    assert "public.list_user_workspaces(:uid)" in service_src
    assert "update(UserNotification)" in service_src  # SQLite fallback only
    assert "document.processing_failed" not in schemas_src
    assert "delete" not in route_paths
