"""Focused worker lifecycle consistency regressions."""

import asyncio
import hashlib
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.base import Base
from app.db.models.artifacts import ResearchArtifact
from app.db.models.activity import ActivityEvent
from app.db.models.citations import Citation
from app.db.models.identity import User
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.research_execution import ResearchExecutionConfig, ResearchExecutionCorpus
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.research.service import _build_native_execution_snapshot
from app.engine.native.orchestrator import NativeResearchResult
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportSection,
    ResearchReport,
)
from app.services.event_stream import EventStreamService, EventType
from app.services.recovery import StaleJobRecoveryService
from app.worker import tasks


def _completed_native_result(
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    title: str = "Lifecycle Test Report",
) -> NativeResearchResult:
    report = ResearchReport(
        title=title,
        abstract="Verified abstract.",
        executive_summary="Verified summary.",
        methodology="Native methodology.",
        sections=[ReportSection(title="Findings", content="Verified body.")],
        citations=[
            ReportCitation(
                citation_number=1,
                marker="[1]",
                evidence_id="ev-1",
                title="Verified Source",
                url="https://example.org/verified",
                source_type="web",
                snippet="Verified snippet",
            )
        ],
        metadata=ReportMetadata(topic=title, research_objective="Verify lifecycle"),
    )
    return NativeResearchResult(
        status="completed",
        job_id=job_id,
        workspace_id=workspace_id,
        report=report,
        evidence=None,
    )


def _find_active_heartbeat_tasks():
    return [
        t
        for t in asyncio.all_tasks()
        if not t.done() and t.get_coro().__qualname__.startswith("_heartbeat_worker")
    ]


async def _create_native_research_job(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    created_by_user_id: uuid.UUID,
    idempotency_key: str,
    topic: str,
    status: str = "queued",
    attempt_count: int = 1,
    job_id: Optional[uuid.UUID] = None,
) -> ResearchJob:
    """Create a Native ResearchJob with its immutable config and captured corpus."""
    job = ResearchJob(
        id=job_id or uuid.uuid4(),
        workspace_id=workspace_id,
        project_id=project_id,
        created_by_user_id=created_by_user_id,
        idempotency_key=idempotency_key,
        topic=topic,
        engine_type="native",
        requires_document_corpus=True,
        status=status,
        attempt_count=attempt_count,
    )
    session.add(job)
    await session.flush()

    snapshot = _build_native_execution_snapshot(
        workspace_id=workspace_id,
        project_id=project_id,
        job_id=job.id,
        topic=job.topic,
        parameters={},
    )
    session.add(
        ResearchExecutionConfig(
            workspace_id=workspace_id,
            research_job_id=job.id,
            schema_version=snapshot.schema_version,
            engine_type=snapshot.engine_type,
            config_json=snapshot.model_dump(mode="json"),
            config_sha256=snapshot.config_sha256,
        )
    )
    session.add(
        ResearchExecutionCorpus(
            workspace_id=workspace_id,
            research_job_id=job.id,
            schema_version=1,
            document_count=0,
            corpus_sha256=hashlib.sha256(b"[]").hexdigest(),
        )
    )
    await session.commit()
    return job


@pytest.mark.asyncio
async def test_completion_event_failure_does_not_revert_committed_job(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    user = await create_user_helper(email="worker_terminal_consistency@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-terminal-{uuid.uuid4().hex}",
        topic="Terminal state consistency",
        status="queued",
    )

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

    published_events = []

    async def publish_event(redis, workspace_id, job_id, event_type, payload):
        published_events.append(event_type)
        if event_type == EventType.JOB_COMPLETED:
            raise RuntimeError("simulated completion event transport failure")

    monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "completed"
    assert job.completed_at is not None
    assert job.error_message is None
    assert published_events == [EventType.JOB_STARTED, EventType.JOB_COMPLETED]
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_normal_worker_completion_succeeds_while_running(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """Normal worker completion succeeds when the job remains in 'running' status."""
    user = await create_user_helper(email="worker_normal_complete@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-normal-{uuid.uuid4().hex}",
        topic="Normal Completion",
        status="queued",
    )

    class CompletedOrchestrator:
        async def execute_async(self, request, context):
            return _completed_native_result(job.id, workspace.id, "Normal Completion")

    published_events = []

    async def publish_event(redis, ws_id, j_id, event_type, payload):
        published_events.append(event_type)

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletedOrchestrator())
    monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "completed"
    assert job.completed_at is not None
    assert job.polished_article is not None and "Normal Completion" in job.polished_article
    assert job.error_message is None
    assert published_events == [EventType.JOB_STARTED, EventType.JOB_COMPLETED]

    cit_res = await db_session.execute(select(Citation).where(Citation.research_job_id == job.id))
    assert len(list(cit_res.scalars().all())) == 1
    art_res = await db_session.execute(select(ResearchArtifact).where(ResearchArtifact.research_job_id == job.id))
    assert len(list(art_res.scalars().all())) >= 1
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_stale_recovery_before_completion_cannot_be_overwritten_and_handles_zero_rows(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
    caplog,
):
    """If stale recovery marks a job failed before completion commit, worker cannot overwrite it."""
    caplog.set_level(logging.WARNING, logger="storm_ai.worker")

    user = await create_user_helper(email="race_loss@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"worker-race-loss-{uuid.uuid4().hex}",
        topic="Stale Recovery Race Loss",
        status="queued",
        attempt_count=3,
    )

    class CompletedOrchestrator:
        async def execute_async(self, request, context):
            return _completed_native_result(job.id, workspace.id, "Stale Recovery Race Loss")

    published_events = []

    async def publish_event(redis, ws_id, j_id, event_type, payload):
        published_events.append(event_type)

    recovery_ran = False
    orig_set_ws = tasks.set_workspace_context
    ctx_calls = 0

    async def set_ws_with_stale_recovery(session, ws_id):
        nonlocal ctx_calls, recovery_ran
        ctx_calls += 1
        await orig_set_ws(session, ws_id)
        # ctx_calls == 1 is the initial claim; ctx_calls == 2 is the completion DB transaction.
        if ctx_calls == 2:
            async with tasks.get_worker_session_factory()() as rec_session:
                stale_job = (
                    await rec_session.execute(select(ResearchJob).where(ResearchJob.id == job.id))
                ).scalar_one()
                stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
                stale_job.heartbeat_at = stale_ts
                stale_job.updated_at = stale_ts
                await rec_session.commit()

                recovered = await StaleJobRecoveryService.recover_stale_jobs(
                    rec_session, stale_threshold_seconds=60
                )
                assert recovered == 1
                recovery_ran = True

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletedOrchestrator())
    monkeypatch.setattr(tasks, "set_workspace_context", set_ws_with_stale_recovery)
    monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert recovery_ran is True
    assert job.status == "failed"
    assert "Worker process terminated unexpectedly; job timed out after 60s" in (job.error_message or "")
    assert job.polished_article is None
    assert job.draft_article is None

    # No misleading success records created in DB
    cit_res = await db_session.execute(select(Citation).where(Citation.research_job_id == job.id))
    assert list(cit_res.scalars().all()) == []
    art_res = await db_session.execute(select(ResearchArtifact).where(ResearchArtifact.research_job_id == job.id))
    assert list(art_res.scalars().all()) == []

    # Worker did not emit JOB_COMPLETED and did not overwrite durable artifacts on disk
    assert EventType.JOB_COMPLETED not in published_events
    assert any("Skipped completion transition" in rec.message for rec in caplog.records)

    durable_article = tmp_path / "artifacts" / str(workspace.id) / str(job.id) / "article.md"
    assert not durable_article.exists()
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_concurrent_worker_completion_and_stale_recovery_race(
    monkeypatch,
    tmp_path,
    fake_redis_async,
    fake_redis_sync,
):
    """Exercise competing worker completion and stale recovery on independent SQLite sessions."""
    db_path = tmp_path / "concurrent_race.db"
    race_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    RaceSessionLocal = async_sessionmaker(
        bind=race_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    try:
        async with race_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        user_id = uuid.uuid4()
        ws_id = uuid.uuid4()
        proj_id = uuid.uuid4()
        job_id = uuid.uuid4()

        async with RaceSessionLocal() as setup_session:
            user = User(
                id=user_id,
                email="concurrent_race@example.com",
                hashed_password="hashed_password",
                full_name="Race User",
                is_active=True,
                is_verified=True,
            )
            ws = Workspace(id=ws_id, name="Race WS", slug=f"race-{uuid.uuid4().hex[:8]}")
            setup_session.add_all([user, ws])
            await setup_session.flush()
            setup_session.add(
                WorkspaceMember(workspace_id=ws_id, user_id=user_id, role="workspace_admin", is_active=True)
            )
            setup_session.add(Project(id=proj_id, workspace_id=ws_id, name="Race Project"))
            await _create_native_research_job(
                setup_session,
                job_id=job_id,
                workspace_id=ws_id,
                project_id=proj_id,
                created_by_user_id=user_id,
                idempotency_key=f"race-{uuid.uuid4().hex}",
                topic="Concurrent Completion vs Recovery",
                status="queued",
                attempt_count=3,
            )

        monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: RaceSessionLocal)
        monkeypatch.setattr(tasks, "get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: fake_redis_sync)
        monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
        monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

        class CompletedOrchestrator:
            async def execute_async(self, request, context):
                return _completed_native_result(job_id, ws_id, "Concurrent Completion vs Recovery")

        monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletedOrchestrator())

        published_events = []

        async def publish_event(redis, w_id, j_id, event_type, payload):
            published_events.append(event_type)

        monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)

        entered_completion_phase = asyncio.Event()
        release_worker_completion = asyncio.Event()
        orig_set_ws = tasks.set_workspace_context
        call_num = 0

        async def barrier_set_ws(session, w_id):
            nonlocal call_num
            call_num += 1
            await orig_set_ws(session, w_id)
            if call_num == 2:
                entered_completion_phase.set()
                await release_worker_completion.wait()

        monkeypatch.setattr(tasks, "set_workspace_context", barrier_set_ws)

        async def run_recovery_competitor():
            await entered_completion_phase.wait()
            async with RaceSessionLocal() as rec_session:
                stale_job = (
                    await rec_session.execute(select(ResearchJob).where(ResearchJob.id == job_id))
                ).scalar_one()
                stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
                stale_job.heartbeat_at = stale_ts
                stale_job.updated_at = stale_ts
                await rec_session.commit()

                recovered = await StaleJobRecoveryService.recover_stale_jobs(
                    rec_session, stale_threshold_seconds=60
                )
            release_worker_completion.set()
            return recovered

        worker_coro = tasks._execute_research_job_async(job_id, ws_id)
        _, recovered_count = await asyncio.gather(worker_coro, run_recovery_competitor())

        assert recovered_count == 1
        async with RaceSessionLocal() as verify_session:
            final_job = (
                await verify_session.execute(select(ResearchJob).where(ResearchJob.id == job_id))
            ).scalar_one()
            assert final_job.status == "failed"
            assert "Worker process terminated unexpectedly; job timed out after 60s" in (final_job.error_message or "")
            assert final_job.polished_article is None

            cit_rows = list(
                (await verify_session.execute(select(Citation).where(Citation.research_job_id == job_id)))
                .scalars()
                .all()
            )
            art_rows = list(
                (await verify_session.execute(select(ResearchArtifact).where(ResearchArtifact.research_job_id == job_id)))
                .scalars()
                .all()
            )
            assert cit_rows == []
            assert art_rows == []

        assert EventType.JOB_COMPLETED not in published_events
        assert _find_active_heartbeat_tasks() == []
    finally:
        await race_engine.dispose()


@pytest.mark.asyncio
async def test_heartbeat_remains_active_during_artifact_write_and_completion_commit(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """Heartbeat stays active during durable artifact writes and completion commit, then stops."""
    user = await create_user_helper(email="hb_lifecycle@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"hb-lifecycle-{uuid.uuid4().hex}",
        topic="Heartbeat Lifecycle",
        status="queued",
    )

    class CompletedOrchestrator:
        async def execute_async(self, request, context):
            return _completed_native_result(job.id, workspace.id, "Heartbeat Lifecycle")

    hb_state = {"started": 0, "exited": 0, "stop_event": None, "task": None}
    orig_hb_worker = tasks._heartbeat_worker

    async def tracked_hb_worker(session_factory, ws_id, j_id, stop_event, interval_seconds=15):
        hb_state["started"] += 1
        hb_state["stop_event"] = stop_event
        hb_state["task"] = asyncio.current_task()
        try:
            await orig_hb_worker(session_factory, ws_id, j_id, stop_event, interval_seconds=interval_seconds)
        finally:
            hb_state["exited"] += 1

    observed_during_artifact_write = {}
    observed_during_completion_tx = {}

    orig_write_bytes = Path.write_bytes

    def checked_write_bytes(self: Path, data: bytes) -> int:
        if self.name == "article.md":
            observed_during_artifact_write["exited"] = hb_state["exited"]
            observed_during_artifact_write["stop_set"] = hb_state["stop_event"].is_set()
            observed_during_artifact_write["task_done"] = hb_state["task"].done()
        return orig_write_bytes(self, data)

    orig_set_ws = tasks.set_workspace_context
    ws_calls = 0

    async def checked_set_ws(session, ws_id):
        nonlocal ws_calls
        ws_calls += 1
        if ws_calls == 2:
            observed_during_completion_tx["exited"] = hb_state["exited"]
            observed_during_completion_tx["stop_set"] = hb_state["stop_event"].is_set()
            observed_during_completion_tx["task_done"] = hb_state["task"].done()
        await orig_set_ws(session, ws_id)

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletedOrchestrator())
    monkeypatch.setattr(tasks, "_heartbeat_worker", tracked_hb_worker)
    monkeypatch.setattr(tasks, "set_workspace_context", checked_set_ws)
    monkeypatch.setattr(Path, "write_bytes", checked_write_bytes)
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    await tasks._execute_research_job_async(job.id, workspace.id)

    assert hb_state["started"] == 1
    assert observed_during_artifact_write == {"exited": 0, "stop_set": False, "task_done": False}
    assert observed_during_completion_tx == {"exited": 0, "stop_set": False, "task_done": False}
    assert hb_state["exited"] == 1
    assert hb_state["task"].done() is True
    assert hb_state["stop_event"].is_set() is True
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_heartbeat_stopped_after_artifact_persistence_failure(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """Heartbeat is reliably stopped if durable artifact persistence fails."""
    user = await create_user_helper(email="hb_art_fail@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"hb-art-fail-{uuid.uuid4().hex}",
        topic="Artifact Persistence Failure",
        status="queued",
    )

    class CompletedOrchestrator:
        async def execute_async(self, request, context):
            return _completed_native_result(job.id, workspace.id, "Artifact Persistence Failure")

    def failing_write_bytes(self: Path, data: bytes) -> int:
        if self.name == "article.md":
            raise OSError("Simulated disk full error")
        return 0

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletedOrchestrator())
    monkeypatch.setattr(Path, "write_bytes", failing_write_bytes)
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "failed"
    assert "disk full" in (job.error_message or "").lower()
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_heartbeat_stopped_after_completion_commit_failure(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """Heartbeat is reliably stopped if the completion DB commit fails."""
    user = await create_user_helper(email="hb_commit_fail@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"hb-commit-fail-{uuid.uuid4().hex}",
        topic="Commit Failure",
        status="queued",
    )

    class CompletedOrchestrator:
        async def execute_async(self, request, context):
            return _completed_native_result(job.id, workspace.id, "Commit Failure")

    orig_factory = tasks.get_worker_session_factory()
    session_open_count = 0

    class CommitFailingSessionFactory:
        def __call__(self):
            nonlocal session_open_count
            session_open_count += 1
            current_open = session_open_count
            cm = orig_factory()

            class WrappedSessionCM:
                async def __aenter__(self):
                    session = await cm.__aenter__()
                    if current_open == 2:
                        orig_commit = session.commit

                        async def failing_commit():
                            raise RuntimeError("Simulated completion commit failure")

                        session.commit = failing_commit
                        session._orig_commit = orig_commit
                    return session

                async def __aexit__(self, exc_type, exc_val, exc_tb):
                    return await cm.__aexit__(exc_type, exc_val, exc_tb)

            return WrappedSessionCM()

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletedOrchestrator())
    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: CommitFailingSessionFactory())
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "failed"
    assert "commit failure" in (job.error_message or "").lower()
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_worker_cancellation_exception_stops_heartbeat_and_preserves_failure(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """Uncancelled asyncio.CancelledError transitions to failed, re-raises, and stops heartbeat."""
    user = await create_user_helper(email="cancel_interrupt@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"cancel-interrupt-{uuid.uuid4().hex}",
        topic="Interrupted Execution",
        status="queued",
    )

    class InterruptingOrchestrator:
        async def execute_async(self, request, context):
            raise asyncio.CancelledError("Worker shutdown")

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: InterruptingOrchestrator())
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    with pytest.raises(asyncio.CancelledError):
        await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.error_message == "Worker execution interrupted before completion"
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_failure_persistence_succeeds_when_worker_owns_eligible_transition(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """Failure persistence updates status/error and emits JOB_FAILED once when worker owns transition."""
    user = await create_user_helper(email="fail_own@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"fail-own-{uuid.uuid4().hex}",
        topic="Eligible Failure Transition",
        status="queued",
    )

    class FailingOrchestrator:
        async def execute_async(self, request, context):
            raise RuntimeError("Upstream provider error sk-secretkey1234567890")

    published_events = []

    async def publish_event(redis, ws_id, j_id, event_type, payload):
        published_events.append((event_type, payload))

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: FailingOrchestrator())
    monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "[REDACTED_API_KEY]" in (job.error_message or "")
    assert "sk-secretkey" not in (job.error_message or "")
    assert [ev for ev, _ in published_events] == [EventType.JOB_STARTED, EventType.JOB_FAILED]
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_failure_handler_losing_race_to_recovery_preserves_state_and_skips_event(
    monkeypatch,
    tmp_path,
    fake_redis_async,
    fake_redis_sync,
):
    """When stale recovery wins before failure persistence commits, worker cannot overwrite error or emit JOB_FAILED."""
    db_path = tmp_path / "failure_race.db"
    race_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    RaceSessionLocal = async_sessionmaker(
        bind=race_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    try:
        async with race_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        user_id = uuid.uuid4()
        ws_id = uuid.uuid4()
        proj_id = uuid.uuid4()
        job_id = uuid.uuid4()

        async with RaceSessionLocal() as setup_session:
            user = User(
                id=user_id,
                email="fail_race@example.com",
                hashed_password="hashed_password",
                full_name="Fail Race User",
                is_active=True,
                is_verified=True,
            )
            ws = Workspace(id=ws_id, name="Fail Race WS", slug=f"fail-race-{uuid.uuid4().hex[:8]}")
            setup_session.add_all([user, ws])
            await setup_session.flush()
            setup_session.add(
                WorkspaceMember(workspace_id=ws_id, user_id=user_id, role="workspace_admin", is_active=True)
            )
            setup_session.add(Project(id=proj_id, workspace_id=ws_id, name="Fail Race Project"))
            await _create_native_research_job(
                setup_session,
                job_id=job_id,
                workspace_id=ws_id,
                project_id=proj_id,
                created_by_user_id=user_id,
                idempotency_key=f"fail-race-{uuid.uuid4().hex}",
                topic="Failure Race vs Recovery",
                status="queued",
                attempt_count=3,
            )

        monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: RaceSessionLocal)
        monkeypatch.setattr(tasks, "get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: fake_redis_sync)
        monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
        monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

        class FailingOrchestrator:
            async def execute_async(self, request, context):
                raise RuntimeError("Worker exception occurring after stale timeout")

        monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: FailingOrchestrator())

        worker_published = []

        async def track_worker_publish(redis, w_id, j_id, event_type, payload):
            worker_published.append((event_type, payload))

        monkeypatch.setattr(EventStreamService, "publish_event_async", track_worker_publish)

        entered_failure_tx = asyncio.Event()
        release_failure_tx = asyncio.Event()
        orig_set_ws = tasks.set_workspace_context
        ctx_calls = 0

        async def barrier_set_ws(session, w_id):
            nonlocal ctx_calls
            ctx_calls += 1
            await orig_set_ws(session, w_id)
            if ctx_calls == 2:
                entered_failure_tx.set()
                await release_failure_tx.wait()

        monkeypatch.setattr(tasks, "set_workspace_context", barrier_set_ws)

        async def run_recovery_competitor():
            await entered_failure_tx.wait()
            async with RaceSessionLocal() as rec_session:
                stale_job = (
                    await rec_session.execute(select(ResearchJob).where(ResearchJob.id == job_id))
                ).scalar_one()
                stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
                stale_job.heartbeat_at = stale_ts
                stale_job.updated_at = stale_ts
                await rec_session.commit()

                recovered = await StaleJobRecoveryService.recover_stale_jobs(
                    rec_session, stale_threshold_seconds=60
                )
            release_failure_tx.set()
            return recovered

        worker_coro = tasks._execute_research_job_async(job_id, ws_id)
        _, recovered_count = await asyncio.gather(worker_coro, run_recovery_competitor())

        assert recovered_count == 1
        async with RaceSessionLocal() as verify_session:
            final_job = (
                await verify_session.execute(select(ResearchJob).where(ResearchJob.id == job_id))
            ).scalar_one()
            assert final_job.status == "failed"
            assert "Worker process terminated unexpectedly; job timed out after 60s" in (final_job.error_message or "")

        # Worker emitted only JOB_STARTED; recovery emitted the single JOB_FAILED event
        assert [ev for ev, _ in worker_published] == [EventType.JOB_STARTED, EventType.JOB_FAILED]
        recovery_payload = worker_published[1][1]
        assert recovery_payload.get("recovered") is True
        assert recovery_payload.get("requeued") is False
        assert recovery_payload.get("attempt_count") == 4
        assert recovery_payload.get("recovery_origin") == "retry_exhausted"
        assert "max 3 execution attempts exhausted" in (recovery_payload.get("error") or "")
        assert _find_active_heartbeat_tasks() == []
    finally:
        await race_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prior_status, prior_error",
    [
        ("failed", "Original recovery failure reason"),
        ("cancelled", "Original user cancellation reason"),
    ],
)
async def test_failure_handler_does_not_overwrite_existing_terminal_states(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
    prior_status: str,
    prior_error: str,
):
    """If job is already terminal ('failed' or 'cancelled'), worker exception handler preserves it and emits no terminal event."""
    user = await create_user_helper(email=f"term_{prior_status}@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    prior_completed_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"term-preserve-{prior_status}-{uuid.uuid4().hex}",
        topic="Preserve Terminal State on Failure",
        status="queued",
    )

    class FailingOrchestrator:
        async def execute_async(self, request, context):
            # Simulate another actor transitioning the job to terminal mid-execution
            async with tasks.get_worker_session_factory()() as other_session:
                target = (
                    await other_session.execute(select(ResearchJob).where(ResearchJob.id == job.id))
                ).scalar_one()
                target.status = prior_status
                target.completed_at = prior_completed_at
                target.error_message = prior_error
                await other_session.commit()
            raise RuntimeError("Late worker exception that must not overwrite")

    published_events = []

    async def publish_event(redis, ws_id, j_id, event_type, payload):
        published_events.append(event_type)

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: FailingOrchestrator())
    monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == prior_status
    assert job.error_message == prior_error
    assert published_events == [EventType.JOB_STARTED]
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_failure_handler_respects_concurrent_cancel_requested_transition(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """If DB status transitioned to 'cancel_requested' without Redis flag, failure handler finalizes as 'cancelled'."""
    user = await create_user_helper(email="cancel_req_race@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"cancel-req-race-{uuid.uuid4().hex}",
        topic="Cancel Requested Transition",
        status="queued",
    )

    class FailingOrchestrator:
        async def execute_async(self, request, context):
            async with tasks.get_worker_session_factory()() as cancel_session:
                target = (
                    await cancel_session.execute(select(ResearchJob).where(ResearchJob.id == job.id))
                ).scalar_one()
                target.status = "cancel_requested"
                await cancel_session.commit()
            raise RuntimeError("Worker interrupted after cancel_requested committed")

    published_events = []

    async def publish_event(redis, ws_id, j_id, event_type, payload):
        published_events.append(event_type)

    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: FailingOrchestrator())
    monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert job.status == "cancelled"
    assert job.error_message == "Job cancelled by user request"
    assert published_events == [EventType.JOB_STARTED, EventType.JOB_CANCELLED]
    assert _find_active_heartbeat_tasks() == []


@pytest.mark.asyncio
async def test_late_cancel_between_redis_check_and_completion_uses_cancellation_finalizer(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """A cancellation committed after the final Redis check wins over completion."""
    user = await create_user_helper(email="late_cancel_completion_race@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"late-cancel-{uuid.uuid4().hex}",
        topic="Late cancellation completion race",
        status="queued",
    )

    class CompletedOrchestrator:
        async def execute_async(self, request, context):
            return object()

    base_factory = tasks.get_worker_session_factory()
    injected = False

    class SessionFactoryWithLateCancel:
        def __call__(self):
            @asynccontextmanager
            async def session_context():
                nonlocal injected
                async with base_factory() as session:
                    original_execute = session.execute

                    async def execute_with_cancel(statement, *args, **kwargs):
                        nonlocal injected
                        values = getattr(statement, "_values", {})
                        keys = {getattr(key, "key", key) for key in values}
                        if (
                            not injected
                            and getattr(statement, "is_update", False)
                            and getattr(getattr(statement, "table", None), "name", None) == "research_jobs"
                            and "polished_article" in keys
                        ):
                            injected = True
                            async with base_factory() as cancel_session:
                                target = await cancel_session.get(ResearchJob, job.id)
                                assert target is not None and target.status == "running"
                                target.status = "cancel_requested"
                                await cancel_session.commit()
                        return await original_execute(statement, *args, **kwargs)

                    session.execute = execute_with_cancel
                    yield session

            return session_context()

    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: SessionFactoryWithLateCancel())
    monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletedOrchestrator())
    monkeypatch.setattr(
        tasks,
        "_normalize_native_result",
        lambda result: ("# Must not commit", {"title": "Must not commit", "sections": []}, [], None, None),
    )
    monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))
    published_events = []

    async def publish_event(redis, ws_id, job_id, event_type, payload):
        published_events.append(event_type)

    monkeypatch.setattr(EventStreamService, "publish_event_async", publish_event)

    await tasks._execute_research_job_async(job.id, workspace.id)

    await db_session.refresh(job)
    assert injected is True
    assert job.status == "cancelled"
    assert job.polished_article is None
    assert published_events.count(EventType.JOB_CANCELLED) == 1
    assert EventType.JOB_COMPLETED not in published_events
    activity_types = list(
        (
            await db_session.execute(
                select(ActivityEvent.event_type).where(
                    ActivityEvent.workspace_id == workspace.id,
                    ActivityEvent.resource_id == job.id,
                )
            )
        ).scalars()
    )
    assert activity_types.count("research.cancelled") == 1
    assert "research.completed" not in activity_types
    assert "research.report_generated" not in activity_types
    assert (
        await db_session.scalar(
            select(ResearchArtifact.id).where(ResearchArtifact.research_job_id == job.id)
        )
    ) is None
    assert (
        await db_session.scalar(
            select(Citation.id).where(Citation.research_job_id == job.id)
        )
    ) is None


@pytest.mark.asyncio
async def test_recovery_event_payloads_distinguish_requeue_from_retry_exhaustion(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    fake_redis_async,
    monkeypatch,
):
    """Recovery SSE payloads reflect actual committed outcome without misreporting terminal jobs as requeued."""
    from sqlalchemy import update as sa_update

    user = await create_user_helper(email="recovery_payload_contract@example.com")
    workspace, project = await create_workspace_and_project_helper(user)

    requeue_job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"rec-payload-retry-{uuid.uuid4().hex}",
        topic="Recoverable Attempt",
        status="running",
        attempt_count=2,
    )
    exhausted_job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"rec-payload-exhausted-{uuid.uuid4().hex}",
        topic="Exhausted Attempt",
        status="running",
        attempt_count=4,
    )
    cancelled_job = await _create_native_research_job(
        db_session,
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key=f"rec-payload-cancel-{uuid.uuid4().hex}",
        topic="Abandoned Cancel Attempt",
        status="cancel_requested",
        attempt_count=2,
    )

    stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
    await db_session.execute(
        sa_update(ResearchJob)
        .where(ResearchJob.id.in_([requeue_job.id, exhausted_job.id, cancelled_job.id]))
        .values(heartbeat_at=stale_ts, updated_at=stale_ts)
    )
    await db_session.commit()

    published = []

    async def capture_publish(redis, ws_id, j_id, event_type, payload):
        published.append((j_id, event_type, payload))

    monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)
    monkeypatch.setattr(EventStreamService, "publish_event_async", capture_publish)

    recovered = await StaleJobRecoveryService.recover_stale_jobs(
        db_session, stale_threshold_seconds=60
    )
    assert recovered == 3

    by_job = {j_id: (ev, payload) for j_id, ev, payload in published}

    requeue_ev, requeue_payload = by_job[requeue_job.id]
    assert requeue_ev == EventType.JOB_QUEUED
    assert requeue_payload["recovered"] is True
    assert requeue_payload["requeued"] is True
    assert requeue_payload["attempt_count"] == 2
    assert requeue_payload["recovery_origin"] == "automatic_retry"

    failed_ev, failed_payload = by_job[exhausted_job.id]
    assert failed_ev == EventType.JOB_FAILED
    assert failed_payload["recovered"] is True
    assert failed_payload["requeued"] is False
    assert failed_payload["attempt_count"] == 4
    assert failed_payload["recovery_origin"] == "retry_exhausted"
    assert "max 3 execution attempts exhausted" in (failed_payload.get("error") or "")

    cancelled_ev, cancelled_payload = by_job[cancelled_job.id]
    assert cancelled_ev == EventType.JOB_CANCELLED
    assert cancelled_payload["recovered"] is True
    assert cancelled_payload["requeued"] is False
    assert cancelled_payload["attempt_count"] == 2
    assert cancelled_payload["recovery_origin"] == "abandoned_cancellation"
