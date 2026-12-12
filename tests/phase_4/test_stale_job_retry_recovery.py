"""Comprehensive P2-02 regression tests for bounded stale-job retry recovery and worker attempt fencing."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db.base import Base
from app.db.models.artifacts import ResearchArtifact
from app.db.models.citations import Citation
from app.db.models.identity import User
from app.db.models.outbox import OutboxEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.engine.native.orchestrator import NativeResearchResult
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportParagraph,
    ReportSection,
    ResearchReport,
)
from app.modules.research.schemas import ResearchJobCreate
from app.modules.research.service import ResearchService
from app.services.event_stream import EventStreamService, EventType
from app.services.outbox_dispatcher import OutboxDispatcherService
from app.services.recovery import StaleJobRecoveryService
from app.worker import tasks


def _completed_native_result(
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    title: str,
    body: str = "Verified body.",
) -> NativeResearchResult:
    report = ResearchReport(
        title=title,
        abstract=f"Abstract for {title}",
        executive_summary=f"Summary for {title}",
        methodology="Native methodology.",
        sections=[ReportSection(title="Findings", paragraphs=[ReportParagraph(text=body)])],
        citations=[
            ReportCitation(
                citation_number=1,
                marker="[1]",
                evidence_id="ev-1",
                title=f"Source {title}",
                url="https://example.org/source",
                source_type="web",
                snippet="Verified snippet",
            )
        ],
        metadata=ReportMetadata(topic=title, research_objective="Verify recovery"),
    )
    return NativeResearchResult(
        status="completed",
        job_id=job_id,
        workspace_id=workspace_id,
        report=report,
        evidence=None,
    )


def _isolated_sqlite_factory(db_path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return engine, factory


async def _wait_for_worker_barrier(event: asyncio.Event, label: str, *worker_tasks: asyncio.Task) -> None:
    """Fail locally if a worker exits before reaching a test synchronization point."""
    event_task = asyncio.create_task(event.wait())
    try:
        done, _ = await asyncio.wait(
            [event_task, *worker_tasks], timeout=5, return_when=asyncio.FIRST_COMPLETED
        )
        if event_task in done and event.is_set():
            return
        if any(task in done for task in worker_tasks):
            pytest.fail(f"{label}: worker exited before reaching its synchronization barrier")
        pytest.fail(f"{label}: worker did not reach its synchronization barrier within 5 seconds")
    finally:
        if not event_task.done():
            event_task.cancel()
        await asyncio.gather(event_task, return_exceptions=True)


async def _seed_workspace(session: AsyncSession, email: str):
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    user = User(
        id=user_id,
        email=email,
        hashed_password="hashed_password",
        full_name="Recovery User",
        is_active=True,
        is_verified=True,
    )
    ws = Workspace(id=ws_id, name="Recovery WS", slug=f"rec-{uuid.uuid4().hex[:8]}")
    session.add_all([user, ws])
    await session.flush()
    session.add(WorkspaceMember(workspace_id=ws_id, user_id=user_id, role="workspace_admin", is_active=True))
    session.add(Project(id=proj_id, workspace_id=ws_id, name="Recovery Project"))
    await session.commit()
    return user, ws_id, proj_id


@pytest.mark.asyncio
async def test_eligible_stale_job_requeued_with_single_outbox_event_and_payload_preserved(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
):
    """1 & 4: Eligible stale job transitions to queued, creates one outbox event with preserved payload, and does not emit JOB_FAILED."""
    user = await create_user_helper(email="requeue_basic@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = await ResearchService.create_research_job_atomic(
        db_session,
        ws.id,
        user,
        ResearchJobCreate(
            project_id=proj.id,
            topic="Recoverable Topic",
            engine_type="native",
            enable_native_perspective_discovery=True,
        ),
    )
    # Mark initial outbox event as already published before simulated worker crash
    init_ev = (
        await db_session.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == job.id))
    ).scalar_one()
    init_ev.status = "published"

    stale_ts = datetime.now(timezone.utc) - timedelta(seconds=2400)
    # Simulate 1st claim (attempt_count 1 -> 2) followed by crash leaving stale heartbeat
    job.status = "running"
    job.attempt_count = 2
    job.celery_task_id = "crashed-celery-task-1"
    job.heartbeat_at = stale_ts
    job.updated_at = stale_ts
    await db_session.commit()

    published = []

    async def capture_publish(redis, w_id, j_id, event_type, payload):
        published.append((event_type, payload))

    monkeypatch.setattr(EventStreamService, "publish_event_async", capture_publish)

    recovered = await StaleJobRecoveryService.recover_stale_jobs(db_session, stale_threshold_seconds=1800)
    assert recovered == 1

    await db_session.refresh(job)
    assert job.status == "queued"
    assert job.attempt_count == 2  # Never reset retry counter during recovery
    assert job.heartbeat_at is None
    assert job.celery_task_id is None
    assert job.completed_at is None
    assert job.error_message is None

    # Exactly one pending retry outbox event created with preserved parameters
    events = list(
        (
            await db_session.execute(
                select(OutboxEvent)
                .where(OutboxEvent.aggregate_id == job.id)
                .order_by(OutboxEvent.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 2
    assert events[0].status == "published"
    assert events[1].status == "pending"
    assert events[1].retry_count == 0
    assert events[1].payload["parameters"]["enable_native_perspective_discovery"] is True
    assert job.current_dispatch_event_id == events[1].id

    # Emits JOB_QUEUED, never JOB_FAILED on retry
    assert [ev for ev, _ in published] == [EventType.JOB_QUEUED]
    assert published[0][1]["requeued"] is True

    # Repeated recovery call immediately afterwards does nothing (no duplicate outbox events)
    assert await StaleJobRecoveryService.recover_stale_jobs(db_session, stale_threshold_seconds=1800) == 0
    events_after = list(
        (await db_session.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == job.id))).scalars().all()
    )
    assert len(events_after) == 2


@pytest.mark.asyncio
async def test_three_execution_attempt_limit_exact_boundary_no_off_by_one(
    monkeypatch,
    tmp_path,
    fake_redis_async,
    fake_redis_sync,
):
    """2 & 3 & 13: Verify exact 3-execution limit (creation=1 -> exec1=2 -> exec2=3 -> exec3=4 -> failed)."""
    db_path = tmp_path / "attempt_boundary.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with SessionLocal() as setup_session:
            user, ws_id, proj_id = await _seed_workspace(setup_session, "boundary@example.com")
            job = await ResearchService.create_research_job_atomic(
                setup_session,
                ws_id,
                user,
                ResearchJobCreate(project_id=proj_id, topic="Attempt Boundary", engine_type="native"),
            )
            job_id = job.id
            assert job.attempt_count == 1
            assert settings.JOB_MAX_EXECUTION_ATTEMPTS == 3

        monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: SessionLocal)
        monkeypatch.setattr(tasks, "get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: fake_redis_sync)
        monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
        monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

        async def backdate_and_recover(expected_attempt: int) -> int:
            stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
            async with SessionLocal() as rec_sess:
                row = (await rec_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
                assert row.attempt_count == expected_attempt
                row.status = "running"
                row.heartbeat_at = stale_ts
                row.updated_at = stale_ts
                await rec_sess.commit()

                return await StaleJobRecoveryService.recover_stale_jobs(
                    rec_sess, stale_threshold_seconds=1800
                )

        # Simulate Dispatch 1 -> Claim 1 (attempt_count=2) -> Crash -> Recovery 1 (requeued)
        async with SessionLocal() as disp_sess:
            with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send:
                assert await OutboxDispatcherService.dispatch_pending_events(disp_sess) == 1
                assert mock_send.call_count == 1

        # Simulate claiming execution #1
        async with SessionLocal() as claim_sess:
            from sqlalchemy import update
            await claim_sess.execute(
                update(ResearchJob)
                .where(ResearchJob.id == job_id, ResearchJob.status == "queued")
                .values(status="running", attempt_count=ResearchJob.attempt_count + 1)
            )
            await claim_sess.commit()

        assert await backdate_and_recover(expected_attempt=2) == 1
        async with SessionLocal() as check_sess:
            j = (await check_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert j.status == "queued"
            assert j.attempt_count == 2

        # Simulate Dispatch 2 -> Claim 2 (attempt_count=3) -> Crash -> Recovery 2 (requeued)
        async with SessionLocal() as disp_sess:
            with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send:
                assert await OutboxDispatcherService.dispatch_pending_events(disp_sess) == 1
                assert mock_send.call_count == 1

        async with SessionLocal() as claim_sess:
            from sqlalchemy import update
            await claim_sess.execute(
                update(ResearchJob)
                .where(ResearchJob.id == job_id, ResearchJob.status == "queued")
                .values(status="running", attempt_count=ResearchJob.attempt_count + 1)
            )
            await claim_sess.commit()

        assert await backdate_and_recover(expected_attempt=3) == 1
        async with SessionLocal() as check_sess:
            j = (await check_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert j.status == "queued"
            assert j.attempt_count == 3

        # Simulate Dispatch 3 -> Claim 3 (attempt_count=4, 3rd actual execution) -> Crash -> Recovery 3 (permanently failed)
        async with SessionLocal() as disp_sess:
            with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send:
                assert await OutboxDispatcherService.dispatch_pending_events(disp_sess) == 1
                assert mock_send.call_count == 1

        async with SessionLocal() as claim_sess:
            from sqlalchemy import update
            await claim_sess.execute(
                update(ResearchJob)
                .where(ResearchJob.id == job_id, ResearchJob.status == "queued")
                .values(status="running", attempt_count=ResearchJob.attempt_count + 1)
            )
            await claim_sess.commit()

        assert await backdate_and_recover(expected_attempt=4) == 1
        async with SessionLocal() as verify_sess:
            final_job = (await verify_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert final_job.status == "failed"
            assert final_job.attempt_count == 4
            assert final_job.completed_at is not None
            assert "max 3 execution attempts exhausted" in (final_job.error_message or "")

            pending_outbox = list(
                (
                    await verify_sess.execute(
                        select(OutboxEvent).where(
                            OutboxEvent.aggregate_id == job_id,
                            OutboxEvent.status.in_(["pending", "processing"]),
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert pending_outbox == []

            all_outbox = list(
                (await verify_sess.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == job_id)))
                .scalars()
                .all()
            )
            assert len(all_outbox) == 3  # Initial + 2 retries; no 4th dispatch
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_recovery_processes_cannot_duplicate_redispatch(
    monkeypatch,
    tmp_path,
    fake_redis_async,
):
    """5: Two concurrent recovery processes see only 1 winner and create exactly 1 outbox event."""
    db_path = tmp_path / "concurrent_recovery.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
        async with SessionLocal() as setup_session:
            user, ws_id, proj_id = await _seed_workspace(setup_session, "conc_rec@example.com")
            job = ResearchJob(
                workspace_id=ws_id,
                project_id=proj_id,
                created_by_user_id=user.id,
                idempotency_key=f"conc-rec-{uuid.uuid4().hex}",
                topic="Concurrent Recovery",
                engine_type="native",
                status="running",
                attempt_count=2,
                heartbeat_at=stale_ts,
                updated_at=stale_ts,
            )
            setup_session.add(job)
            await setup_session.commit()
            job_id = job.id

        monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)

        async def run_one():
            async with SessionLocal() as s:
                return await StaleJobRecoveryService.recover_stale_jobs(s, stale_threshold_seconds=1800)

        r1, r2 = await asyncio.gather(run_one(), run_one())
        assert sorted([r1, r2]) == [0, 1]

        async with SessionLocal() as verify_sess:
            row = (await verify_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert row.status == "queued"
            outbox_events = list(
                (
                    await verify_sess.execute(
                        select(OutboxEvent).where(OutboxEvent.aggregate_id == job_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(outbox_events) == 1
            assert outbox_events[0].status == "pending"
            assert row.current_dispatch_event_id == outbox_events[0].id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_recovery_racing_with_heartbeat_does_not_reclaim_live_job(
    monkeypatch,
    tmp_path,
    fake_redis_async,
):
    """7: If heartbeat refreshes heartbeat_at between stale selection and recovery UPDATE, live job is NOT reclaimed."""
    db_path = tmp_path / "hb_toctou.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
        async with SessionLocal() as setup_session:
            user, ws_id, proj_id = await _seed_workspace(setup_session, "hb_race@example.com")
            job = ResearchJob(
                workspace_id=ws_id,
                project_id=proj_id,
                created_by_user_id=user.id,
                idempotency_key=f"hb-race-{uuid.uuid4().hex}",
                topic="Heartbeat TOCTOU Test",
                engine_type="native",
                status="running",
                attempt_count=2,
                heartbeat_at=stale_ts,
                updated_at=stale_ts,
            )
            setup_session.add(job)
            await setup_session.commit()
            job_id = job.id

        monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)

        async with SessionLocal() as rec_sess:
            orig_execute = rec_sess.execute
            call_idx = 0

            async def wrapped_execute(stmt, *args, **kwargs):
                nonlocal call_idx
                res = await orig_execute(stmt, *args, **kwargs)
                call_idx += 1
                # After recovery runs the candidate SELECT (#1), pulse heartbeat from an independent session
                if call_idx == 1:
                    async with SessionLocal() as hb_sess:
                        from sqlalchemy import update
                        fresh_now = datetime.now(timezone.utc)
                        await hb_sess.execute(
                            update(ResearchJob)
                            .where(ResearchJob.id == job_id)
                            .values(heartbeat_at=fresh_now, updated_at=fresh_now)
                        )
                        await hb_sess.commit()
                return res

            rec_sess.execute = wrapped_execute  # type: ignore[method-assign]
            recovered = await StaleJobRecoveryService.recover_stale_jobs(rec_sess, stale_threshold_seconds=1800)
            assert recovered == 0

        async with SessionLocal() as verify_sess:
            row = (await verify_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert row.status == "running"
            outbox_rows = list(
                (await verify_sess.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == job_id))).scalars().all()
            )
            assert outbox_rows == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_recovery_racing_with_completion_preserves_completed_status(
    monkeypatch,
    tmp_path,
    fake_redis_async,
    fake_redis_sync,
):
    """6: Recovery racing with successful completion preserves completed status and never requeues."""
    db_path = tmp_path / "comp_race.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with SessionLocal() as setup_session:
            user, ws_id, proj_id = await _seed_workspace(setup_session, "comp_race@example.com")
            job = await ResearchService.create_research_job_atomic(
                setup_session,
                ws_id,
                user,
                ResearchJobCreate(
                    project_id=proj_id,
                    topic="Completion Race",
                    engine_type="native",
                ),
            )
            job_id = job.id
            initial_dispatch = (
                await setup_session.execute(
                    select(OutboxEvent).where(OutboxEvent.aggregate_id == job_id)
                )
            ).scalar_one()
            initial_dispatch.status = "published"
            initial_dispatch_id = initial_dispatch.id
            await setup_session.commit()

        monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: SessionLocal)
        monkeypatch.setattr(tasks, "get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: fake_redis_sync)
        monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
        monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

        class CompletingOrchestrator:
            async def execute_async(self, request, context):
                return _completed_native_result(job_id, ws_id, "Completion Race")

        monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: CompletingOrchestrator())

        # Worker completes first, then recovery checks stale cutoff -> 0 recovered
        await tasks._execute_research_job_async(job_id, ws_id)

        async with SessionLocal() as rec_sess:
            from sqlalchemy import update
            stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
            await rec_sess.execute(
                update(ResearchJob)
                .where(ResearchJob.id == job_id)
                .values(heartbeat_at=stale_ts, updated_at=stale_ts)
            )
            await rec_sess.commit()

            assert await StaleJobRecoveryService.recover_stale_jobs(rec_sess, stale_threshold_seconds=1800) == 0

        async with SessionLocal() as verify_sess:
            row = (await verify_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert row.status == "completed"
            outbox_rows = list(
                (await verify_sess.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == job_id))).scalars().all()
            )
            assert len(outbox_rows) == 1
            assert outbox_rows[0].id == initial_dispatch_id
            assert outbox_rows[0].status == "published"
            assert row.current_dispatch_event_id == initial_dispatch_id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cancellation_and_abandoned_cancel_requests_never_redispatch(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """8 & 11: cancel_requested is never retried; abandoned cancel_requested is finalized to cancelled without outbox."""
    user = await create_user_helper(email="cancel_abandon@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
    recent_ts = datetime.now(timezone.utc) - timedelta(seconds=10)

    abandoned = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=f"cancel-abandoned-{uuid.uuid4().hex}",
        topic="Abandoned Cancel",
        engine_type="native",
        status="cancel_requested",
        attempt_count=2,
        heartbeat_at=stale_ts,
        updated_at=stale_ts,
    )
    active_cancel = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=f"cancel-active-{uuid.uuid4().hex}",
        topic="Fresh Cancel",
        engine_type="native",
        status="cancel_requested",
        attempt_count=2,
        heartbeat_at=stale_ts,
        updated_at=recent_ts,
    )
    db_session.add_all([abandoned, active_cancel])
    await db_session.commit()

    abandoned.heartbeat_at = stale_ts
    abandoned.updated_at = stale_ts
    active_cancel.heartbeat_at = stale_ts
    active_cancel.updated_at = recent_ts
    await db_session.commit()

    recovered = await StaleJobRecoveryService.recover_stale_jobs(db_session, stale_threshold_seconds=1800)
    assert recovered == 1

    await db_session.refresh(abandoned)
    await db_session.refresh(active_cancel)
    assert abandoned.status == "cancelled"
    assert abandoned.completed_at is not None
    assert "cancelled" in (abandoned.error_message or "").lower()
    assert active_cancel.status == "cancel_requested"

    outbox_rows = list(
        (
            await db_session.execute(
                select(OutboxEvent).where(OutboxEvent.aggregate_id.in_([abandoned.id, active_cancel.id]))
            )
        )
        .scalars()
        .all()
    )
    assert outbox_rows == []


@pytest.mark.asyncio
async def test_stale_worker_fencing_blocks_completion_failure_artifacts_and_working_dir_cleanup(
    monkeypatch,
    tmp_path,
    fake_redis_async,
    fake_redis_sync,
):
    """9 & 10: Old worker (attempt 2) cannot overwrite attempt 3 status, artifacts, working dir, or emit terminal events."""
    db_path = tmp_path / "fencing.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    worker_tasks: list[asyncio.Task] = []
    barriers: list[asyncio.Event] = []
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with SessionLocal() as setup_session:
            user, ws_id, proj_id = await _seed_workspace(setup_session, "fence@example.com")
            job = await ResearchService.create_research_job_atomic(
                setup_session,
                ws_id,
                user,
                ResearchJobCreate(
                    project_id=proj_id,
                    topic="Attempt Fencing",
                    engine_type="native",
                ),
            )
            job_id = job.id

        monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: SessionLocal)
        monkeypatch.setattr(tasks, "get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: fake_redis_sync)
        monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)
        monkeypatch.setattr(tasks.settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
        monkeypatch.setattr(tasks.settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))
        monkeypatch.setattr(tasks.settings, "WORKER_HEARTBEAT_INTERVAL_SECONDS", 1)

        w1_started = asyncio.Event()
        w1_release = asyncio.Event()
        w2_running_midflight = asyncio.Event()
        w2_allow_finish = asyncio.Event()
        barriers.extend([w1_started, w1_release, w2_running_midflight, w2_allow_finish])
        w2_working_dir_observed = {}

        class FencedOrchestrator:
            call_num = 0

            async def execute_async(self, request, context):
                type(self).call_num += 1
                my_call = type(self).call_num
                if my_call == 1:
                    w1_started.set()
                    await w1_release.wait()
                    return _completed_native_result(job_id, ws_id, "Stale Worker 1 Title", body="OLD_ATTEMPT_BODY")
                else:
                    # Verify attempt 3 has isolated temp working directory while attempt 2 still holds its own
                    w2_dir = Path(settings.RESEARCH_WORKING_DIR).resolve() / str(ws_id) / str(job_id) / "attempt_3"
                    w2_working_dir_observed["exists_during_w2"] = w2_dir.exists()
                    w2_working_dir_observed["w1_dir_still_isolated"] = (
                        Path(settings.RESEARCH_WORKING_DIR).resolve() / str(ws_id) / str(job_id) / "attempt_2"
                    ).exists()
                    w2_running_midflight.set()
                    await w2_allow_finish.wait()
                    return _completed_native_result(job_id, ws_id, "Fresh Worker 2 Title", body="NEW_ATTEMPT_BODY")

        monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: FencedOrchestrator())

        published_events = []

        async def track_publish(redis, w_id, j_id, event_type, payload):
            published_events.append((event_type, payload))

        monkeypatch.setattr(EventStreamService, "publish_event_async", track_publish)

        # Start slow Worker 1 (attempt 2)
        w1_task = asyncio.create_task(tasks._execute_research_job_async(job_id, ws_id, celery_task_id="task-attempt-2"))
        worker_tasks.append(w1_task)
        await _wait_for_worker_barrier(w1_started, "attempt 2 start", w1_task)

        # Simulate stale timeout while Worker 1 is stalled, recover -> queued
        stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
        async with SessionLocal() as rec_sess:
            from sqlalchemy import update
            await rec_sess.execute(
                update(ResearchJob)
                .where(ResearchJob.id == job_id)
                .values(heartbeat_at=stale_ts, updated_at=stale_ts)
            )
            await rec_sess.commit()
            assert await StaleJobRecoveryService.recover_stale_jobs(rec_sess, stale_threshold_seconds=1800) == 1

        # Start Worker 2 (attempt 3) and pause it while status == 'running' and attempt_count == 3
        w2_task = asyncio.create_task(tasks._execute_research_job_async(job_id, ws_id, celery_task_id="task-attempt-3"))
        worker_tasks.append(w2_task)
        await _wait_for_worker_barrier(w2_running_midflight, "attempt 3 midflight", w1_task, w2_task)
        assert w2_working_dir_observed == {"exists_during_w2": True, "w1_dir_still_isolated": True}

        # Release stale Worker 1 WHILE Worker 2 is still 'running' at attempt_count=3;
        # attempt fencing MUST block Worker 1 from completing Worker 2's active attempt or writing artifacts.
        w1_release.set()
        await w1_task

        async with SessionLocal() as mid_sess:
            mid_job = (await mid_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert mid_job.status == "running"
            assert mid_job.attempt_count == 3
            assert mid_job.polished_article is None
        assert not (tmp_path / "artifacts" / str(ws_id) / str(job_id) / "article.md").exists()
        assert [ev for ev, _ in published_events if ev == EventType.JOB_COMPLETED] == []
        # Worker 1 cleanup must NOT delete Worker 2's working directory
        assert (Path(settings.RESEARCH_WORKING_DIR).resolve() / str(ws_id) / str(job_id) / "attempt_3").exists()

        # Now allow Worker 2 to complete normally
        w2_allow_finish.set()
        await w2_task

        async with SessionLocal() as verify_sess:
            final_job = (await verify_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert final_job.status == "completed"
            assert final_job.attempt_count == 3
            assert "NEW_ATTEMPT_BODY" in (final_job.polished_article or "")
            assert "OLD_ATTEMPT_BODY" not in (final_job.polished_article or "")
            assert final_job.celery_task_id == "task-attempt-3"

            citations = list(
                (await verify_sess.execute(select(Citation).where(Citation.research_job_id == job_id))).scalars().all()
            )
            assert len(citations) == 1
            assert citations[0].title == "Source Fresh Worker 2 Title"

            artifacts = list(
                (
                    await verify_sess.execute(
                        select(ResearchArtifact).where(ResearchArtifact.research_job_id == job_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(artifacts) >= 1

        article_path = tmp_path / "artifacts" / str(ws_id) / str(job_id) / "article.md"
        article_disk = article_path.read_text(encoding="utf-8")
        assert "NEW_ATTEMPT_BODY" in article_disk
        assert "OLD_ATTEMPT_BODY" not in article_disk

        completed_events = [ev for ev, _ in published_events if ev == EventType.JOB_COMPLETED]
        assert len(completed_events) == 1

        # Test old worker failing AFTER recovery requeued (status == 'queued', attempt_count == 2) cannot fail job
        async with SessionLocal() as fail_setup:
            job2 = await ResearchService.create_research_job_atomic(
                fail_setup,
                ws_id,
                user,
                ResearchJobCreate(
                    project_id=proj_id,
                    topic="Stale Fail Fencing",
                    engine_type="native",
                ),
            )
            job2_id = job2.id

        f1_started = asyncio.Event()
        f1_release = asyncio.Event()
        barriers.extend([f1_started, f1_release])

        class StaleFailingOrchestrator:
            async def execute_async(self, request, context):
                f1_started.set()
                await f1_release.wait()
                raise RuntimeError("Late failure from stale worker")

        monkeypatch.setattr(tasks, "_build_native_orchestrator", lambda offline: StaleFailingOrchestrator())
        f1_task = asyncio.create_task(tasks._execute_research_job_async(job2_id, ws_id))
        worker_tasks.append(f1_task)
        await _wait_for_worker_barrier(f1_started, "stale failure attempt start", f1_task)

        async with SessionLocal() as rec2_sess:
            from sqlalchemy import update
            await rec2_sess.execute(
                update(ResearchJob)
                .where(ResearchJob.id == job2_id)
                .values(heartbeat_at=stale_ts, updated_at=stale_ts)
            )
            await rec2_sess.commit()
            assert await StaleJobRecoveryService.recover_stale_jobs(rec2_sess, stale_threshold_seconds=1800) == 1

        f1_release.set()
        await f1_task

        async with SessionLocal() as verify2:
            requeued_job = (await verify2.execute(select(ResearchJob).where(ResearchJob.id == job2_id))).scalar_one()
            assert requeued_job.status == "queued"
            assert requeued_job.error_message is None
    finally:
        for barrier in barriers:
            barrier.set()
        pending_workers = [task for task in worker_tasks if not task.done()]
        if pending_workers:
            try:
                await asyncio.wait_for(asyncio.gather(*pending_workers, return_exceptions=True), timeout=2)
            except asyncio.TimeoutError:
                for task in pending_workers:
                    task.cancel()
                await asyncio.gather(*pending_workers, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
async def test_fenced_heartbeat_stops_when_ownership_lost(
    monkeypatch,
    tmp_path,
):
    """Heartbeat worker exits cleanly when status or attempt_count no longer matches ownership."""
    db_path = tmp_path / "hb_fence.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with SessionLocal() as setup_session:
            user, ws_id, proj_id = await _seed_workspace(setup_session, "hbfence@example.com")
            job = ResearchJob(
                workspace_id=ws_id,
                project_id=proj_id,
                created_by_user_id=user.id,
                idempotency_key=f"hbfence-{uuid.uuid4().hex}",
                topic="Heartbeat Fencing",
                engine_type="native",
                status="running",
                attempt_count=3,
            )
            setup_session.add(job)
            await setup_session.commit()
            job_id = job.id

        stop_event = asyncio.Event()
        # Start fenced heartbeat expecting attempt_count=2 (stale attempt), while DB already holds attempt_count=3
        hb_task = asyncio.create_task(
            tasks._heartbeat_worker(
                SessionLocal,
                ws_id,
                job_id,
                stop_event,
                interval_seconds=0.02,
                expected_attempt_count=2,
            )
        )
        await asyncio.wait_for(hb_task, timeout=2.0)

        async with SessionLocal() as verify_sess:
            row = (await verify_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert row.heartbeat_at is None
            assert row.attempt_count == 3
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_failed_recovery_commit_does_not_leave_queued_job_without_outbox_event(
    monkeypatch,
    tmp_path,
    fake_redis_async,
):
    """4 & 5 (transactional atomicity): Commit failure rolls back both queued status and outbox event together."""
    db_path = tmp_path / "atomic_rollback.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        stale_ts = datetime.now(timezone.utc) - timedelta(seconds=3600)
        async with SessionLocal() as setup_session:
            user, ws_id, proj_id = await _seed_workspace(setup_session, "rollback@example.com")
            job = ResearchJob(
                workspace_id=ws_id,
                project_id=proj_id,
                created_by_user_id=user.id,
                idempotency_key=f"rollback-{uuid.uuid4().hex}",
                topic="Atomic Rollback",
                engine_type="native",
                status="running",
                attempt_count=2,
                heartbeat_at=stale_ts,
                updated_at=stale_ts,
            )
            setup_session.add(job)
            await setup_session.commit()
            job_id = job.id

        monkeypatch.setattr("app.services.recovery.get_async_redis_client", lambda: fake_redis_async)

        async with SessionLocal() as rec_sess:
            async def failing_commit():
                raise RuntimeError("Simulated DB commit failure")

            rec_sess.commit = failing_commit  # type: ignore[method-assign]
            with pytest.raises(RuntimeError, match="Simulated DB commit failure"):
                await StaleJobRecoveryService.recover_stale_jobs(rec_sess, stale_threshold_seconds=1800)
            await rec_sess.rollback()

        async with SessionLocal() as verify_sess:
            row = (await verify_sess.execute(select(ResearchJob).where(ResearchJob.id == job_id))).scalar_one()
            assert row.status == "running"
            outbox_rows = list(
                (await verify_sess.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == job_id))).scalars().all()
            )
            assert outbox_rows == []
    finally:
        await engine.dispose()
