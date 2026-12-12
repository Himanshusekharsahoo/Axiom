"""Tests for transactional outbox dispatcher, concurrency-safe claiming, and broker retry."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.outbox import OutboxEvent
from app.services.outbox_dispatcher import OutboxDispatcherService, run_outbox_dispatcher_loop


@pytest.mark.asyncio
async def test_outbox_dispatcher_successful_publish(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Test successful claiming and publication of pending outbox events to Celery."""
    user = await create_user_helper(email="outbox_test@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job_id = uuid.uuid4()
    event = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="research_jobs",
        aggregate_id=job_id,
        event_type="job.dispatch",
        payload={"job_id": str(job_id), "workspace_id": str(ws.id)},
        status="pending",
    )
    db_session.add(event)
    await db_session.commit()

    with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send_task:
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 1
        mock_send_task.assert_called_once_with(
            "app.worker.tasks.execute_research_job",
            kwargs={"job_id": str(job_id), "workspace_id": str(ws.id)},
            queue="research_jobs",
        )

    # Verify event state in DB
    await db_session.refresh(event)
    assert event.status == "published"
    assert event.published_at is not None
    assert event.last_error is None


@pytest.mark.asyncio
async def test_outbox_dispatcher_broker_failure_and_retry(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Test that broker failure increments retry count and resets to pending or marks failed."""
    user = await create_user_helper(email="outbox_fail@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job_id = uuid.uuid4()
    event = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="research_jobs",
        aggregate_id=job_id,
        event_type="job.dispatch",
        payload={"job_id": str(job_id)},
        status="pending",
        retry_count=0,
    )
    db_session.add(event)
    await db_session.commit()

    # Simulate broker connection failure on first attempt
    with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send_task:
        mock_send_task.side_effect = ConnectionError("Celery Redis broker unreachable")
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 0

    await db_session.refresh(event)
    assert event.status == "pending"
    assert event.retry_count == 1
    assert "broker unreachable" in event.last_error.lower()

    # Fast forward to max retries - 1
    event.retry_count = settings.OUTBOX_MAX_RETRIES - 1
    await db_session.commit()

    with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send_task:
        mock_send_task.side_effect = ConnectionError("Broker still unreachable")
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 0

    await db_session.refresh(event)
    assert event.status == "failed"
    assert event.retry_count == settings.OUTBOX_MAX_RETRIES


@pytest.mark.asyncio
async def test_outbox_dispatcher_stale_claim_recovery(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Test recovering events stuck in 'processing' past the stale claim threshold."""
    user = await create_user_helper(email="outbox_stale@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    ten_minutes_ago = datetime.now(timezone.utc) - timedelta(minutes=10)
    event = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="research_jobs",
        aggregate_id=uuid.uuid4(),
        event_type="job.dispatch",
        payload={},
        status="processing",
    )
    db_session.add(event)
    await db_session.commit()

    # Force updated_at to 10 minutes ago
    event.updated_at = ten_minutes_ago
    await db_session.commit()

    recovered = await OutboxDispatcherService.recover_stale_claims(db_session)
    assert recovered == 1

    await db_session.refresh(event)
    assert event.status == "pending"


@pytest.mark.asyncio
async def test_expired_recovery_failure_does_not_block_pending_dispatch(monkeypatch):
    """A failed recovery transaction is isolated while the loop continues dispatching."""
    main_session = AsyncMock()
    recovery_session = AsyncMock()

    class SessionContext:
        def __init__(self, session):
            self.session = session
            self.exited = False

        async def __aenter__(self):
            return self.session

        async def __aexit__(self, exc_type, exc, tb):
            self.exited = True
            return False

    contexts = [SessionContext(main_session), SessionContext(recovery_session)]
    factory = MagicMock(side_effect=contexts)
    stop_event = asyncio.Event()
    stale_job_mock = AsyncMock(return_value=0)
    monkeypatch.setattr("app.services.outbox_dispatcher.get_dispatcher_session_factory", lambda: factory)
    monkeypatch.setattr("app.services.outbox_dispatcher.set_dispatcher_context", AsyncMock())
    monkeypatch.setattr("app.services.outbox_dispatcher.OutboxDispatcherService.recover_stale_claims", AsyncMock(side_effect=RuntimeError("recovery unavailable")))
    monkeypatch.setattr("app.services.outbox_dispatcher.StaleJobRecoveryService.recover_stale_jobs", stale_job_mock)
    monkeypatch.setattr("app.services.outbox_dispatcher._write_dispatcher_heartbeat", AsyncMock())
    monkeypatch.setattr("app.services.outbox_dispatcher.settings.DOCUMENT_CLEANUP_RECONCILIATION_ENABLED", False)
    monkeypatch.setattr("app.services.outbox_dispatcher.settings.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS", 10**9)

    async def dispatch_pending(session):
        assert session is main_session
        stop_event.set()
        return 1

    dispatch_mock = AsyncMock(side_effect=dispatch_pending)
    monkeypatch.setattr("app.services.outbox_dispatcher.OutboxDispatcherService.dispatch_pending_events", dispatch_mock)

    async def no_op_reconciliation(*args, **kwargs):
        return 0

    main_session.scalar = AsyncMock(side_effect=no_op_reconciliation)

    await run_outbox_dispatcher_loop(stop_event=stop_event, poll_interval=0)

    assert factory.call_count == 2
    assert contexts[1].exited
    recovery_session.rollback.assert_awaited_once()
    stale_job_mock.assert_awaited_once_with(main_session)
    dispatch_mock.assert_awaited_once_with(main_session)


@pytest.mark.asyncio
async def test_expired_recovery_cancellation_stops_dispatcher_iteration(monkeypatch):
    recovery_session = AsyncMock()
    main_session = AsyncMock()
    main_session.scalar = AsyncMock(return_value=0)

    class SessionContext:
        def __init__(self, session):
            self.session = session
            self.exited = False

        async def __aenter__(self):
            return self.session

        async def __aexit__(self, exc_type, exc, tb):
            self.exited = True
            return False

    recovery_context = SessionContext(recovery_session)
    factory = MagicMock(side_effect=[SessionContext(main_session), recovery_context])
    stop_event = asyncio.Event()
    stale_job_mock = AsyncMock(return_value=0)
    dispatch_mock = AsyncMock(return_value=0)
    monkeypatch.setattr("app.services.outbox_dispatcher.get_dispatcher_session_factory", lambda: factory)
    monkeypatch.setattr("app.services.outbox_dispatcher.set_dispatcher_context", AsyncMock())
    monkeypatch.setattr("app.services.outbox_dispatcher.OutboxDispatcherService.recover_stale_claims", AsyncMock(side_effect=asyncio.CancelledError()))
    monkeypatch.setattr("app.services.outbox_dispatcher.StaleJobRecoveryService.recover_stale_jobs", stale_job_mock)
    monkeypatch.setattr("app.services.outbox_dispatcher.OutboxDispatcherService.dispatch_pending_events", dispatch_mock)
    monkeypatch.setattr("app.services.outbox_dispatcher.settings.DOCUMENT_CLEANUP_RECONCILIATION_ENABLED", False)
    monkeypatch.setattr("app.services.outbox_dispatcher.settings.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS", 10**9)

    await run_outbox_dispatcher_loop(stop_event=stop_event, poll_interval=0)

    assert recovery_context.exited
    recovery_session.rollback.assert_awaited_once()
    stale_job_mock.assert_not_awaited()
    dispatch_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_outbox_dispatcher_propagates_native_flag_true(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Phase 2N: Test outbox dispatcher propagates enable_native_perspective_discovery=True to Celery."""
    user = await create_user_helper(email="outbox_native_true@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job_id = uuid.uuid4()
    event = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="research_jobs",
        aggregate_id=job_id,
        event_type="job.dispatch",
        payload={
            "job_id": str(job_id),
            "workspace_id": str(ws.id),
            "parameters": {
                "enable_native_perspective_discovery": True,
                "domain_override": "technology",
            },
        },
        status="pending",
    )
    db_session.add(event)
    await db_session.commit()

    with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send_task:
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 1
        mock_send_task.assert_called_once_with(
            "app.worker.tasks.execute_research_job",
            kwargs={
                "job_id": str(job_id),
                "workspace_id": str(ws.id),
                "enable_native_perspective_discovery": True,
            },
            queue="research_jobs",
        )


@pytest.mark.asyncio
async def test_outbox_dispatcher_propagates_native_flag_false(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Phase 2N: Test outbox dispatcher propagates explicit False flag to Celery."""
    user = await create_user_helper(email="outbox_native_false@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job_id = uuid.uuid4()
    event = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="research_jobs",
        aggregate_id=job_id,
        event_type="job.dispatch",
        payload={
            "job_id": str(job_id),
            "workspace_id": str(ws.id),
            "parameters": {
                "enable_native_perspective_discovery": False,
            },
        },
        status="pending",
    )
    db_session.add(event)
    await db_session.commit()

    with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send_task:
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 1
        mock_send_task.assert_called_once_with(
            "app.worker.tasks.execute_research_job",
            kwargs={
                "job_id": str(job_id),
                "workspace_id": str(ws.id),
                "enable_native_perspective_discovery": False,
            },
            queue="research_jobs",
        )


@pytest.mark.asyncio
async def test_outbox_dispatcher_preserves_default_when_flag_missing(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Phase 2N: Test missing enable_native_perspective_discovery preserves default behavior without error."""
    user = await create_user_helper(email="outbox_native_missing@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job_id = uuid.uuid4()
    event = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="research_jobs",
        aggregate_id=job_id,
        event_type="job.dispatch",
        payload={
            "job_id": str(job_id),
            "workspace_id": str(ws.id),
            "parameters": {
                "unrelated_param": "some_value",
            },
        },
        status="pending",
    )
    db_session.add(event)
    await db_session.commit()

    with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send_task:
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 1
        # When missing, kwargs does not include the optional flag, falling back to worker signature default
        mock_send_task.assert_called_once_with(
            "app.worker.tasks.execute_research_job",
            kwargs={
                "job_id": str(job_id),
                "workspace_id": str(ws.id),
            },
            queue="research_jobs",
        )


@pytest.mark.asyncio
async def test_outbox_dispatcher_top_level_flag_fallback(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Phase 2N: Test outbox dispatcher recognizes top-level enable_native_perspective_discovery if present."""
    user = await create_user_helper(email="outbox_top_level@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job_id = uuid.uuid4()
    event = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="research_jobs",
        aggregate_id=job_id,
        event_type="job.dispatch",
        payload={
            "job_id": str(job_id),
            "workspace_id": str(ws.id),
            "enable_native_perspective_discovery": True,
        },
        status="pending",
    )
    db_session.add(event)
    await db_session.commit()

    with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send_task:
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 1
        mock_send_task.assert_called_once_with(
            "app.worker.tasks.execute_research_job",
            kwargs={
                "job_id": str(job_id),
                "workspace_id": str(ws.id),
                "enable_native_perspective_discovery": True,
            },
            queue="research_jobs",
        )
