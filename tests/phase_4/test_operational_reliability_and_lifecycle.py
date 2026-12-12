"""Operational reliability, background execution, and job lifecycle regression tests.

Verifies:
1. Cancellation during execution persists 'cancelled' status (never 'failed').
2. Terminal 'completed' status is preserved even if subsequent event publishing fails.
3. Document parsing 'completed' status is preserved even if post-processing fails.
4. Outbox per-event commit prevents duplicate dispatch on batch failure.
5. Stale job recovery commits DB updates even if Redis publishing fails.
6. Celery task ID is recorded on research job claiming.
7. Duplicate execution on running or terminal jobs is safely skipped.
8. Soft time limit exceeded produces clear, sanitized error messages.
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.documents import Document
from app.db.models.outbox import OutboxEvent
from app.db.models.research import ResearchJob
from app.services.event_stream import EventStreamService, EventType
from app.services.outbox_dispatcher import OutboxDispatcherService
from app.services.recovery import StaleJobRecoveryService
from app.worker import tasks


@pytest.mark.asyncio
async def test_cancellation_during_execution_persists_cancelled_status_not_failed(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
    fake_redis_async,
):
    """If a job is cancelled while running, worker must finalize status to 'cancelled', NOT 'failed'."""
    user = await create_user_helper(email="worker_cancel_midway@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-cancel-{uuid.uuid4().hex}",
        topic="Mid-execution cancellation test",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    class CancellingOrchestrator:
        async def execute_async(self, request, context):
            # Simulate cooperative or asyncio cancellation during long research execution
            # Mark cancel in Redis
            await EventStreamService.set_cancelled_async(fake_redis_async, job.id)
            raise asyncio.CancelledError("Simulated task cancellation")

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CancellingOrchestrator())
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    published_events = []

    async def publish_event(redis, workspace_id, job_id, event_type, payload):
        published_events.append(event_type)

    monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)

    # Note: tasks._execute_research_job_async re-raises asyncio.CancelledError when cancelled
    with pytest.raises(asyncio.CancelledError):
        await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "cancelled"
    assert job.completed_at is not None
    assert "cancelled by user" in job.error_message.lower()
    assert EventType.JOB_CANCELLED in published_events
    assert EventType.JOB_FAILED not in published_events


@pytest.mark.asyncio
async def test_completed_job_preserves_completed_status_when_event_publishing_fails(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """If Redis event publishing fails after job completion is committed, job stays 'completed'."""
    user = await create_user_helper(email="worker_complete_redis_fail@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-complete-redis-{uuid.uuid4().hex}",
        topic="Completed job with Redis publishing failure",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    class CompletedOrchestrator:
        async def execute_async(self, request, context):
            return object()

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletedOrchestrator())
    monkeypatch.setattr(
        tasks,
        "_normalize_native_result",
        lambda result: ("# Completed", {"title": "Completed", "sections": []}, [], None, None),
    )
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    async def failing_publish_event(redis, workspace_id, job_id, event_type, payload):
        if event_type == EventType.JOB_COMPLETED:
            raise ConnectionError("Redis connection dropped during completion event publishing")

    monkeypatch.setattr(EventStreamService, "publish_event_async", failing_publish_event)

    # Execution should finish cleanly without error escaping or reverting to failed
    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "completed"
    assert job.completed_at is not None
    assert job.error_message is None


@pytest.mark.asyncio
async def test_celery_task_id_recorded_on_job_claim(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """When a job is claimed by worker, the Celery task ID is persisted to celery_task_id."""
    user = await create_user_helper(email="worker_task_id@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-task-id-{uuid.uuid4().hex}",
        topic="Celery task ID recording test",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    class SimpleOrchestrator:
        async def execute_async(self, request, context):
            return object()

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: SimpleOrchestrator())
    monkeypatch.setattr(
        tasks,
        "_normalize_native_result",
        lambda result: ("# Report", {"title": "Report", "sections": []}, [], None, None),
    )
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    test_task_id = "celery-uuid-abc-12345"
    await tasks._execute_research_job_async(job.id, workspace.id, celery_task_id=test_task_id)

    await db_session.refresh(job)
    assert job.celery_task_id == test_task_id
    assert job.status == "completed"


@pytest.mark.asyncio
async def test_duplicate_execution_on_running_job_is_safely_skipped(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """If another worker attempts to claim a job that is already 'running', it skips execution."""
    user = await create_user_helper(email="worker_dup_running@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-dup-run-{uuid.uuid4().hex}",
        topic="Duplicate execution on running job",
        engine_type="native",
        status="running",
        attempt_count=1,
    )
    db_session.add(job)
    await db_session.commit()

    orchestrator_called = False

    class TrackingOrchestrator:
        async def execute_async(self, request, context):
            nonlocal orchestrator_called
            orchestrator_called = True
            return object()

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: TrackingOrchestrator())

    await tasks._execute_research_job_async(job.id, workspace.id)

    assert orchestrator_called is False
    await db_session.refresh(job)
    assert job.status == "running"
    assert job.attempt_count == 1


@pytest.mark.asyncio
async def test_duplicate_execution_on_terminal_job_is_safely_skipped(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """If a worker receives a task for an already completed/failed job, it exits safely."""
    user = await create_user_helper(email="worker_dup_terminal@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-dup-term-{uuid.uuid4().hex}",
        topic="Duplicate execution on terminal job",
        engine_type="native",
        status="completed",
        completed_at=datetime.now(timezone.utc),
    )
    db_session.add(job)
    await db_session.commit()

    orchestrator_called = False

    class TrackingOrchestrator:
        async def execute_async(self, request, context):
            nonlocal orchestrator_called
            orchestrator_called = True
            return object()

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: TrackingOrchestrator())

    await tasks._execute_research_job_async(job.id, workspace.id)

    assert orchestrator_called is False
    await db_session.refresh(job)
    assert job.status == "completed"


@pytest.mark.asyncio
async def test_soft_time_limit_exceeded_handling(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """SoftTimeLimitExceeded is caught, sanitized error is saved, and status becomes 'failed'."""
    user = await create_user_helper(email="worker_timeout@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-timeout-{uuid.uuid4().hex}",
        topic="Timeout handling test",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    class TimingOutOrchestrator:
        async def execute_async(self, request, context):
            raise SoftTimeLimitExceeded("Celery soft time limit reached")

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: TimingOutOrchestrator())
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    with pytest.raises(SoftTimeLimitExceeded):
        await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "failed"
    assert "time limit exceeded" in job.error_message.lower()


@pytest.mark.asyncio
async def test_stale_job_recovery_commits_db_even_if_redis_fails(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
):
    """If Redis fails during StaleJobRecoveryService, the DB failure update is still committed."""
    user = await create_user_helper(email="stale_redis_fail@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    one_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"stale-redis-{uuid.uuid4().hex}",
        topic="Stale job with Redis failure",
        engine_type="native",
        status="running",
        attempt_count=4,
    )
    db_session.add(job)
    await db_session.commit()

    job.updated_at = one_hour_ago
    await db_session.commit()

    async def broken_publish(*args, **kwargs):
        raise ConnectionError("Redis is offline during stale recovery")

    monkeypatch.setattr(EventStreamService, "publish_event_async", broken_publish)

    recovered = await StaleJobRecoveryService.recover_stale_jobs(db_session, stale_threshold_seconds=1800)
    assert recovered == 1

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "terminated unexpectedly" in job.error_message


@pytest.mark.asyncio
async def test_outbox_per_event_commit_prevents_duplicate_dispatch_on_batch_failure(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Events in an outbox batch commit immediately so a failure on event 2 does not revert event 1."""
    user = await create_user_helper(email="outbox_batch_fail@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    job1_id = uuid.uuid4()
    job2_id = uuid.uuid4()

    event1 = OutboxEvent(
        workspace_id=workspace.id,
        aggregate_type="research_jobs",
        aggregate_id=job1_id,
        event_type="job.dispatch",
        payload={"job_id": str(job1_id), "workspace_id": str(workspace.id)},
        status="pending",
    )
    event2 = OutboxEvent(
        workspace_id=workspace.id,
        aggregate_type="research_jobs",
        aggregate_id=job2_id,
        event_type="job.dispatch",
        payload={"job_id": str(job2_id), "workspace_id": str(workspace.id)},
        status="pending",
    )
    db_session.add_all([event1, event2])
    await db_session.commit()

    call_count = 0

    def mock_send_task(task_name, kwargs=None, queue=None):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise RuntimeError("Broker crashed on second task")

    with patch("app.services.outbox_dispatcher.celery_app.send_task", side_effect=mock_send_task):
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 1

    await db_session.refresh(event1)
    await db_session.refresh(event2)

    # Event 1 was successfully dispatched and COMMITTED
    assert event1.status == "published"
    assert event1.published_at is not None

    # Event 2 failed and its retry was tracked and COMMITTED
    assert event2.status == "pending"
    assert event2.retry_count == 1
    assert "Broker crashed on second task" in event2.last_error


@pytest.mark.asyncio
async def test_document_completed_status_preserved_on_subsequent_failure(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """If document text extraction succeeds and marks 'completed', a subsequent exception does not revert status to 'failed'."""
    user = await create_user_helper(email="doc_terminal_preserve@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    doc = Document(
        workspace_id=workspace.id,
        project_id=project.id,
        title="Test Doc",
        original_filename="test.txt",
        file_type="txt",
        file_size_bytes=100,
        s3_key=f"uploads/{workspace.id}/test.txt",
        parsing_status="pending",
    )
    db_session.add(doc)
    await db_session.commit()

    dummy_file = tmp_path / "test.txt"
    dummy_file.write_text("Test document content")

    monkeypatch.setattr(tasks.DocumentStorageService, "resolve_document_path", lambda *args, **kwargs: dummy_file)
    monkeypatch.setattr(tasks, "extract_document_text", lambda *args, **kwargs: "Test document content")

    class DummyChunk:
        chunk_index = 0
        chunk_text = "Test chunk"
        token_count = 2
        metadata = {}

    class DummyChunker:
        def chunk_document(self, *args, **kwargs):
            return [DummyChunk()]

    monkeypatch.setattr(tasks, "DeterministicChunker", lambda: DummyChunker())

    class DummyProvider:
        provider_name = "openai"
        model_name = "text-embedding-3-small"
        dimension = 1536
        is_normalized = True

        def embed_texts(self, texts):
            return [[0.0] * 1536]

    monkeypatch.setattr(tasks, "get_embedding_provider", lambda: DummyProvider())

    orig_info = tasks.logger.info

    def failing_info(msg, *args, **kwargs):
        if "Successfully ingested document" in str(msg):
            raise RuntimeError("Simulated crash right after committing completed status")
        orig_info(msg, *args, **kwargs)

    monkeypatch.setattr(tasks.logger, "info", failing_info)

    with pytest.raises(RuntimeError):
        await tasks._ingest_document_async(doc.id, workspace.id)

    await db_session.refresh(doc)
    # The document must remain "completed", not reverted to "failed"
    assert doc.parsing_status == "completed"


@pytest.mark.asyncio
async def test_document_duplicate_ingestion_on_completed_skipped(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
):
    """If a document is already completed, worker safely skips duplicate ingestion."""
    user = await create_user_helper(email="doc_dup_skip@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    doc = Document(
        workspace_id=workspace.id,
        project_id=project.id,
        title="Completed Doc",
        original_filename="completed.txt",
        file_type="txt",
        file_size_bytes=100,
        s3_key=f"uploads/{workspace.id}/completed.txt",
        parsing_status="completed",
    )
    db_session.add(doc)
    await db_session.commit()

    called = False

    def mock_resolve(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(tasks.DocumentStorageService, "resolve_document_path", mock_resolve)

    await tasks._ingest_document_async(doc.id, workspace.id)

    assert called is False
    await db_session.refresh(doc)
    assert doc.parsing_status == "completed"
