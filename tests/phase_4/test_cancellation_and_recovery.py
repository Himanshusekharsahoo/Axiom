"""Tests for cooperative research job cancellation and stale worker recovery."""

import uuid
from datetime import datetime, timedelta, timezone
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.activity import ActivityEvent
from app.db.models.research import ResearchJob
from app.services.event_stream import EventStreamService, EventType, get_async_redis_client, get_cancellation_key
from app.services.recovery import StaleJobRecoveryService
from app.worker.tasks import _execute_research_job_async


@pytest.mark.asyncio
async def test_job_cancellation_endpoint(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    fake_redis_async,
):
    """Test requesting cancellation of a queued job setting cancel_requested and Redis flag."""
    user = await create_user_helper(email="cancel_user@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="cancel-test-1",
        topic="Interrupted Research",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    # Request cancellation
    response = await client.post(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/cancel",
        headers=headers,
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "cancel_requested"

    # Verify Redis flag was set
    assert await EventStreamService.is_cancelled_async(fake_redis_async, job.id) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_status", ["completed", "failed", "cancelled"])
async def test_job_cancellation_already_terminal_conflict(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    fake_redis_async,
    terminal_status: str,
):
    """Terminal states reject cancellation without Activity or Redis side effects."""
    user = await create_user_helper(email="cancel_conflict@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="cancel-conflict-2",
        topic="Finished Research",
        engine_type="storm",
        status=terminal_status,
    )
    db_session.add(job)
    await db_session.commit()

    response = await client.post(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/cancel",
        headers=headers,
    )
    assert response.status_code == 409
    assert "terminal state" in response.json()["detail"].lower()
    assert await fake_redis_async.exists(get_cancellation_key(job.id)) == 0
    cancellation_events = await db_session.scalar(
        select(func.count(ActivityEvent.id)).where(
            ActivityEvent.workspace_id == ws.id,
            ActivityEvent.resource_id == job.id,
            ActivityEvent.event_type == "research.cancellation_requested",
        )
    )
    assert cancellation_events == 0


@pytest.mark.asyncio
async def test_worker_cooperative_cancellation_execution(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    fake_redis_async,
    monkeypatch,
):
    """Test worker detecting cancel_requested state and transitioning safely to cancelled."""
    user = await create_user_helper(email="worker_cancel@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-cancel-test-3",
        topic="Stopping Early",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    published = []

    async def observe_publish(redis, workspace_id, job_id, event_type, payload):
        published.append(event_type)

    monkeypatch.setattr(EventStreamService, "publish_event_async", observe_publish)

    headers = await auth_headers_helper(user)
    response = await client.post(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/cancel",
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["status"] == "cancel_requested"

    # A queued cancellation is finalized before research execution; duplicate delivery is a no-op.
    await _execute_research_job_async(job.id, ws.id)
    await _execute_research_job_async(job.id, ws.id)

    await db_session.refresh(job)
    assert job.status == "cancelled"
    assert job.completed_at is not None
    assert published == [EventType.JOB_CANCELLED]
    assert await db_session.scalar(
        select(func.count(ActivityEvent.id)).where(
            ActivityEvent.workspace_id == ws.id,
            ActivityEvent.resource_id == job.id,
            ActivityEvent.event_type == "research.cancelled",
        )
    ) == 1


@pytest.mark.asyncio
async def test_stale_job_recovery_service(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Test recovering exhausted stale jobs vs requeueing eligible crashed jobs."""
    user = await create_user_helper(email="stale_rec@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    one_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    # Job has completed 3 actual execution attempts (initial 1 + 3 claims = attempt_count 4)
    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="stale-job-test-4",
        topic="Crashed Task Simulation",
        engine_type="storm",
        status="running",
        attempt_count=4,
    )
    db_session.add(job)
    await db_session.commit()

    # Backdate updated_at to simulate dead worker
    job.updated_at = one_hour_ago
    await db_session.commit()

    recovered_count = await StaleJobRecoveryService.recover_stale_jobs(db_session, stale_threshold_seconds=1800)
    assert recovered_count == 1

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "terminated unexpectedly" in job.error_message
