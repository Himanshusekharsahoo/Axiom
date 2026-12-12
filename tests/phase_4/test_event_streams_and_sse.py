"""Tests for Redis Streams event publishing, sequence tracking, and authenticated SSE endpoints."""

import json
import uuid
from unittest.mock import AsyncMock
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.research import ResearchJob
from app.services.event_stream import (
    EventEnvelope,
    EventHistoryExpiredError,
    EventStreamService,
    EventType,
    get_async_redis_client,
    get_stream_key,
    get_sync_redis_client,
)


def test_event_envelope_structure():
    """Verify EventEnvelope schema versioning, UUIDs, and fields."""
    job_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    envelope = EventEnvelope(
        event_type=EventType.STAGE_STARTED,
        job_id=job_id,
        workspace_id=ws_id,
        sequence=1,
        payload={"stage": "information_gathering"},
    )
    assert envelope.schema_version == "1.0"
    assert envelope.sequence == 1
    assert envelope.payload["stage"] == "information_gathering"
    assert envelope.event_id is not None
    assert envelope.timestamp is not None


@pytest.mark.asyncio
async def test_redis_stream_publishing_and_replay(fake_redis_async, fake_redis_sync):
    """Test publishing multiple events and replaying via Last-Event-ID cursor."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    # Publish 3 events
    id1 = EventStreamService.publish_event_sync(
        fake_redis_sync, ws_id, job_id, EventType.JOB_STARTED, {"turn": 1}
    )
    id2 = EventStreamService.publish_event_sync(
        fake_redis_sync, ws_id, job_id, EventType.STAGE_STARTED, {"turn": 2}
    )
    id3 = EventStreamService.publish_event_sync(
        fake_redis_sync, ws_id, job_id, EventType.JOB_COMPLETED, {"turn": 3}
    )

    assert id1 is not None and id2 is not None and id3 is not None

    # 1. Fetch all events (no cursor)
    all_events = await EventStreamService.get_replayed_events(fake_redis_async, ws_id, job_id)
    assert len(all_events) == 3
    assert all_events[0][1].sequence == 1
    assert all_events[1][1].sequence == 2
    assert all_events[2][1].sequence == 3

    # 2. Replay starting AFTER id1
    replayed = await EventStreamService.get_replayed_events(fake_redis_async, ws_id, job_id, last_event_id=id1)
    assert len(replayed) == 2
    assert replayed[0][0] == id2
    assert replayed[1][0] == id3


@pytest.mark.asyncio
async def test_sse_endpoint_authorized_connection(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    fake_redis_sync,
):
    """Test authorized client establishing SSE stream and receiving events."""
    user = await create_user_helper(email="sse_user@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="sse-test-1",
        topic="SSE Progress Tracking",
        engine_type="storm",
        status="completed",
    )
    db_session.add(job)
    await db_session.commit()

    # Pre-publish completed event to Redis Stream
    EventStreamService.publish_event_sync(
        fake_redis_sync, ws.id, job.id, EventType.JOB_COMPLETED, {"status": "done"}
    )

    # 1. Test workspace-scoped SSE route
    response = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/events",
        headers=headers,
    )
    assert response.status_code == 200
    assert "text/event-stream" in response.headers.get("content-type", "")
    assert "job.completed" in response.text

    # 2. Test direct SSE route (/api/v1/research/jobs/{job_id}/events)
    direct_response = await client.get(
        f"/api/v1/research/jobs/{job.id}/events",
        headers=headers,
    )
    assert direct_response.status_code == 200
    assert "text/event-stream" in direct_response.headers.get("content-type", "")
    assert "job.completed" in direct_response.text


@pytest.mark.asyncio
async def test_sse_endpoint_cross_workspace_unauthorized(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test that a user from Workspace B is rejected with 403 when subscribing to Workspace A events."""
    user_a = await create_user_helper(email="user_a_sse@example.com")
    user_b = await create_user_helper(email="user_b_sse@example.com")

    ws_a, proj_a = await create_workspace_and_project_helper(user_a)
    headers_b = await auth_headers_helper(user_b)

    job_a = ResearchJob(
        workspace_id=ws_a.id,
        project_id=proj_a.id,
        created_by_user_id=user_a.id,
        idempotency_key="sse-cross-test",
        topic="Secret Research",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job_a)
    await db_session.commit()

    # User B attempts to access Workspace A's SSE stream
    res = await client.get(
        f"/api/v1/workspaces/{ws_a.id}/research/{job_a.id}/events",
        headers=headers_b,
    )
    assert res.status_code == 403
    assert "not a member" in res.json()["detail"].lower()

    # User B attempts direct route for Job A
    direct_res = await client.get(
        f"/api/v1/research/jobs/{job_a.id}/events",
        headers=headers_b,
    )
    assert direct_res.status_code == 403
    assert "not a member" in direct_res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_direct_sse_rejects_workspace_before_setting_context(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    monkeypatch,
):
    """An untrusted workspace query must not mint RLS context before membership is checked."""
    from app.modules.research import router as research_router

    owner = await create_user_helper(email="direct_sse_owner@example.com")
    outsider = await create_user_helper(email="direct_sse_outsider@example.com")
    workspace, project = await create_workspace_and_project_helper(owner)
    job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=owner.id,
        idempotency_key="direct-sse-membership-before-context",
        topic="Private job",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    set_context = AsyncMock(side_effect=AssertionError("context must not be set before authorization"))
    monkeypatch.setattr(research_router, "set_workspace_context", set_context)
    response = await client.get(
        f"/api/v1/research/jobs/{job.id}/events?workspace_id={workspace.id}",
        headers=await auth_headers_helper(outsider),
    )

    assert response.status_code == 403
    set_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_sse_endpoints_return_410_for_expired_cursor(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    fake_redis_sync,
    caplog,
):
    """Both workspace-scoped and direct SSE routes must return HTTP 410 JSON before streaming starts."""
    user = await create_user_helper(email="sse_expired@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="sse-expired-410",
        topic="SSE Expired Cursor",
        engine_type="native",
        status="completed",
    )
    db_session.add(job)
    await db_session.commit()

    old_sid = EventStreamService.publish_event_sync(
        fake_redis_sync, ws.id, job.id, EventType.JOB_STARTED, {"step": 1}
    )
    retained_sid = EventStreamService.publish_event_sync(
        fake_redis_sync, ws.id, job.id, EventType.JOB_COMPLETED, {"step": 2}
    )
    assert old_sid is not None and retained_sid is not None
    fake_redis_sync.xtrim(get_stream_key(ws.id, job.id), minid=retained_sid, approximate=False)

    caplog.clear()
    ws_resp = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/events",
        headers={**headers, "Last-Event-ID": old_sid},
    )
    assert ws_resp.status_code == 410
    assert ws_resp.json()["code"] == "EVENT_HISTORY_EXPIRED"
    assert "expired" in ws_resp.json()["detail"].lower()

    direct_resp = await client.get(
        f"/api/v1/research/jobs/{job.id}/events",
        headers={**headers, "Last-Event-ID": old_sid},
    )
    assert direct_resp.status_code == 410
    assert direct_resp.json()["code"] == "EVENT_HISTORY_EXPIRED"

    cursor_ws_resp = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/events?cursor={old_sid}",
        headers=headers,
    )
    assert cursor_ws_resp.status_code == 410
    assert cursor_ws_resp.json()["code"] == "EVENT_HISTORY_EXPIRED"

    cursor_direct_resp = await client.get(
        f"/api/v1/research/jobs/{job.id}/events?cursor={old_sid}",
        headers=headers,
    )
    assert cursor_direct_resp.status_code == 410
    assert cursor_direct_resp.json()["code"] == "EVENT_HISTORY_EXPIRED"

    assert "response already started" not in caplog.text.lower()


@pytest.mark.asyncio
async def test_sse_endpoints_replay_valid_last_event_id_in_order(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    fake_redis_sync,
):
    """Valid Last-Event-ID cursors replay strictly subsequent events with unchanged sequence IDs."""
    user = await create_user_helper(email="sse_replay@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="sse-valid-replay",
        topic="SSE Valid Replay",
        engine_type="native",
        status="completed",
    )
    db_session.add(job)
    await db_session.commit()

    id1 = EventStreamService.publish_event_sync(
        fake_redis_sync, ws.id, job.id, EventType.JOB_STARTED, {"step": 1}
    )
    id2 = EventStreamService.publish_event_sync(
        fake_redis_sync, ws.id, job.id, EventType.STAGE_PROGRESS, {"step": 2}
    )
    id3 = EventStreamService.publish_event_sync(
        fake_redis_sync, ws.id, job.id, EventType.JOB_COMPLETED, {"step": 3}
    )
    assert id1 is not None and id2 is not None and id3 is not None

    for url in (
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/events",
        f"/api/v1/research/jobs/{job.id}/events",
    ):
        resp = await client.get(url, headers={**headers, "Last-Event-ID": id1})
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        replayed_ids = [ln[4:] for ln in resp.text.splitlines() if ln.startswith("id: ")]
        replayed_seqs = [json.loads(ln[6:])["sequence"] for ln in resp.text.splitlines() if ln.startswith("data: ")]
        assert id1 not in replayed_ids
        assert replayed_ids == [id2, id3]
        assert replayed_seqs == [2, 3]
