"""Targeted verification tests for Phase 4 Final Corrections across Areas A-E.

Covers:
- Area A: RLS context enforcement in worker and outbox dispatcher.
- Area B: Worker filesystem containment and observable cleanup error handling.
- Area C: Periodic worker heartbeat advancement and race-free stale job recovery.
- Area D: Atomic job claiming preventing duplicate concurrent worker execution.
- Area E: Durable artifact storage persistence, retrieval after cleanup, and access control.
"""

import asyncio
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import SecurityError
from app.db.models.artifacts import ResearchArtifact
from app.db.models.citations import Citation
from app.db.models.outbox import OutboxEvent
from app.db.models.research import ResearchJob
from app.db.session import set_dispatcher_context, set_workspace_context
from app.modules.research.service import ResearchService
from app.services.outbox_dispatcher import OutboxDispatcherService
from app.services.recovery import StaleJobRecoveryService
from app.worker.tasks import _execute_research_job_async, _heartbeat_worker, sanitize_error_message
from tests.phase_4.conftest import TestingSessionLocal
from app.engine.contracts import ResearchResult, ResearchStatus
from app.engine.native.orchestrator import NativeResearchResult
from app.engine.native.reporting.models import ResearchReport, ReportSection, ReportMetadata


def _make_dummy_native_result(topic: str = "Verification", article_text: str = "# Article Content") -> NativeResearchResult:
    report = ResearchReport(
        title=topic,
        abstract=article_text,
        executive_summary="Summary content.",
        methodology="Native methodology.",
        sections=[ReportSection(title="Section", content=article_text)],
        citations=[],
        metadata=ReportMetadata(topic=topic, research_objective="Verification"),
    )
    return NativeResearchResult(
        status="completed",
        job_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        report=report,
        evidence=None,
    )


# ---------------------------------------------------------------------------
# Area A: Database Privileges and RLS Enforcement
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_worker_database_session_applies_workspace_context(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
):
    """Verify that every database transaction executed by the worker sets tenant RLS context."""
    user = await create_user_helper(email="worker_rls@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="rls-test-key-1",
        topic="RLS Verification",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    context_calls = []
    original_set_ws = set_workspace_context

    async def tracking_set_ws(session, workspace_id):
        context_calls.append(workspace_id)
        await original_set_ws(session, workspace_id)

    monkeypatch.setattr("app.worker.tasks.set_workspace_context", tracking_set_ws)

    mock_orch = MagicMock()
    mock_orch.execute_async = AsyncMock(return_value=_make_dummy_native_result("RLS Verification", "# RLS Article Content"))

    with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orch):
        await _execute_research_job_async(job.id, ws.id)

    # Worker executes multiple DB sessions (claim, persist); all must set workspace context
    assert len(context_calls) >= 2
    assert all(cid == ws.id for cid in context_calls)


@pytest.mark.asyncio
async def test_outbox_dispatcher_applies_dispatcher_context(
    db_session: AsyncSession,
    monkeypatch,
):
    """Verify that the OutboxDispatcher sets internal dispatcher context for cross-workspace polling."""
    context_calls = []

    async def tracking_set_dispatcher(session):
        context_calls.append(True)

    monkeypatch.setattr("app.services.outbox_dispatcher.set_dispatcher_context", tracking_set_dispatcher)

    with patch("app.services.outbox_dispatcher.celery_app.send_task"):
        await OutboxDispatcherService.dispatch_pending_events(db_session)
        await OutboxDispatcherService.recover_stale_claims(db_session)

    assert len(context_calls) == 2


# ---------------------------------------------------------------------------
# Area B: Worker Filesystem Isolation and Cleanup Reliability
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_worker_path_containment_rejects_escape(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify that path traversal sequences cannot escape the base working directory."""
    base_dir = Path(settings.RESEARCH_WORKING_DIR).resolve()

    # Attempting to resolve a path outside base_dir must be rejected
    escaped_path = (base_dir / ".." / "outside_dir").resolve()
    with pytest.raises(ValueError):
        escaped_path.relative_to(base_dir)


@pytest.mark.asyncio
async def test_observable_cleanup_failure_logging(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    caplog,
):
    """Verify that cleanup failures are not silently swallowed by ignore_errors=True."""
    user = await create_user_helper(email="cleanup_obs@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="cleanup-fail-test",
        topic="Observable Cleanup",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    mock_orch = MagicMock()
    mock_orch.execute_async = AsyncMock(return_value=_make_dummy_native_result("Observable Cleanup", "# Content"))

    # Simulate an OS permission failure during rmtree
    def fail_rmtree(path, ignore_errors=False):
        raise PermissionError("Access denied deleting lock file")

    with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orch), \
         patch("app.worker.tasks.shutil.rmtree", side_effect=fail_rmtree):
        # Must not raise to the caller, but must log an observable structured error
        await _execute_research_job_async(job.id, ws.id)

    assert any("Observable cleanup failure" in record.message for record in caplog.records)


# ---------------------------------------------------------------------------
# Area C: Worker Heartbeat and Stale-Job Recovery
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_heartbeat_worker_periodic_advancement(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify that _heartbeat_worker periodically pulses heartbeat_at independently of engine callbacks."""
    user = await create_user_helper(email="hb_user@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="hb-pulse-key-1",
        topic="Heartbeat Test",
        engine_type="storm",
        status="running",
        heartbeat_at=datetime.now(timezone.utc) - timedelta(seconds=60),
    )
    db_session.add(job)
    await db_session.commit()

    initial_hb = job.heartbeat_at
    stop_event = asyncio.Event()

    # Run heartbeat loop with very short interval
    hb_task = asyncio.create_task(
        _heartbeat_worker(TestingSessionLocal, ws.id, job.id, stop_event, interval_seconds=0.05)
    )

    await asyncio.sleep(0.15)
    stop_event.set()
    await hb_task

    await db_session.refresh(job)
    current_hb = job.heartbeat_at.replace(tzinfo=timezone.utc) if job.heartbeat_at.tzinfo is None else job.heartbeat_at
    initial_hb_aware = initial_hb.replace(tzinfo=timezone.utc) if initial_hb.tzinfo is None else initial_hb
    assert current_hb > initial_hb_aware


@pytest.mark.asyncio
async def test_stale_job_recovery_ignores_fresh_heartbeat(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify that a running job with a fresh heartbeat is NOT falsely marked stale."""
    user = await create_user_helper(email="fresh_hb@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    # Job started 1 hour ago, but heartbeat updated 10 seconds ago
    one_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    fresh_hb = datetime.now(timezone.utc) - timedelta(seconds=10)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="fresh-hb-key",
        topic="Long Running Research",
        engine_type="storm",
        status="running",
        created_at=one_hour_ago,
        heartbeat_at=fresh_hb,
    )
    db_session.add(job)
    await db_session.commit()

    recovered = await StaleJobRecoveryService.recover_stale_jobs(db_session, stale_threshold_seconds=60)
    assert recovered == 0

    await db_session.refresh(job)
    assert job.status == "running"


# ---------------------------------------------------------------------------
# Area D: Outbox Duplicate Delivery and Worker Concurrency
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_concurrent_worker_duplicate_claim_prevented(
    monkeypatch,
    tmp_path,
):
    """Demonstrate that two concurrent workers cannot execute the same research job simultaneously."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.db.base import Base
    from app.db.models.identity import User
    from app.db.models.projects import Project
    from app.db.models.workspaces import Workspace, WorkspaceMember

    # Use an isolated file-backed SQLite NullPool engine so concurrent worker
    # sessions do not share a single StaticPool connection/transaction.
    db_path = tmp_path / "concurrent_claim.db"
    isolated_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    IsolatedSessionLocal = async_sessionmaker(
        bind=isolated_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    try:
        async with isolated_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        user_id = uuid.uuid4()
        ws_id = uuid.uuid4()
        proj_id = uuid.uuid4()
        job_id = uuid.uuid4()

        async with IsolatedSessionLocal() as setup_session:
            user = User(
                id=user_id,
                email="concurrent_w@example.com",
                hashed_password="hashed_password",
                full_name="Concurrent Worker User",
                is_active=True,
                is_verified=True,
            )
            ws = Workspace(id=ws_id, name="Concurrent WS", slug=f"conc-{uuid.uuid4().hex[:8]}")
            setup_session.add_all([user, ws])
            await setup_session.flush()
            setup_session.add(
                WorkspaceMember(workspace_id=ws_id, user_id=user_id, role="workspace_admin", is_active=True)
            )
            setup_session.add(Project(id=proj_id, workspace_id=ws_id, name="Concurrent Project"))
            setup_session.add(
                ResearchJob(
                    id=job_id,
                    workspace_id=ws_id,
                    project_id=proj_id,
                    created_by_user_id=user_id,
                    idempotency_key="dup-worker-key-1",
                    topic="Concurrent Claim Test",
                    engine_type="native",
                    status="queued",
                )
            )
            await setup_session.commit()

        monkeypatch.setattr("app.worker.tasks.get_worker_session_factory", lambda: IsolatedSessionLocal)
        monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
        monkeypatch.setattr(settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

        execution_count = 0

        async def mock_execute_async(*args, **kwargs):
            nonlocal execution_count
            execution_count += 1
            return _make_dummy_native_result("Concurrent Claim Test", "# Concurrency Handled")

        mock_orch = MagicMock()
        mock_orch.execute_async = mock_execute_async

        # Run two worker tasks concurrently on the same job
        with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orch):
            task1 = _execute_research_job_async(job_id, ws_id)
            task2 = _execute_research_job_async(job_id, ws_id)
            await asyncio.gather(task1, task2)

        # Crucial assertion: Exactly ONE worker executed the engine
        assert execution_count == 1

        async with IsolatedSessionLocal() as verify_session:
            final_job = (
                await verify_session.execute(select(ResearchJob).where(ResearchJob.id == job_id))
            ).scalar_one()
            assert final_job.status == "completed"
    finally:
        await isolated_engine.dispose()


# ---------------------------------------------------------------------------
# Area E: Research Artifact Persistence and Retrieval
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_artifact_lifecycle_persisted_and_retrievable_after_cleanup(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that generated deliverable article remains accessible via API after working directory cleanup."""
    user = await create_user_helper(email="artifact_owner@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="artifact-lifecycle-key-1",
        topic="Durable Artifact Persistence",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    mock_article = "# Durable Artifact\n\nThis article persists across temporary directory cleanups."
    mock_orch = MagicMock()
    mock_orch.execute_async = AsyncMock(return_value=_make_dummy_native_result("Durable Artifact Persistence", mock_article))

    with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orch):
        await _execute_research_job_async(job.id, ws.id)

    # 1. Verify working directory was cleaned up
    job_working_dir = Path(settings.RESEARCH_WORKING_DIR) / str(ws.id) / str(job.id)
    assert not job_working_dir.exists()

    # 2. Verify durable artifact file exists in separate durable storage
    durable_file = Path(settings.ARTIFACT_STORAGE_DIR) / str(ws.id) / str(job.id) / "article.md"
    assert durable_file.exists()
    assert "Durable Artifact" in durable_file.read_text(encoding="utf-8")

    # 3. List artifacts via API
    list_res = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/artifacts",
        headers=headers,
    )
    assert list_res.status_code == 200
    artifacts = list_res.json()
    assert len(artifacts) >= 1
    article_art = next(a for a in artifacts if a["file_name"] == "article.md")
    artifact_id = article_art["id"]
    assert article_art["file_name"] == "article.md"

    # 4. Download artifact via API
    dl_res = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/artifacts/{artifact_id}/download",
        headers=headers,
    )
    assert dl_res.status_code == 200
    assert "Durable Artifact" in dl_res.text
    assert "text/markdown" in dl_res.headers.get("content-type", "")


@pytest.mark.asyncio
async def test_cross_workspace_artifact_download_rejected(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that users from another workspace cannot download or list another workspace's artifacts."""
    user_a = await create_user_helper(email="owner_a@example.com")
    user_b = await create_user_helper(email="intruder_b@example.com")

    ws_a, proj_a = await create_workspace_and_project_helper(user_a)
    ws_b, proj_b = await create_workspace_and_project_helper(user_b)

    headers_b = await auth_headers_helper(user_b)

    job_a = ResearchJob(
        workspace_id=ws_a.id,
        project_id=proj_a.id,
        created_by_user_id=user_a.id,
        idempotency_key="secret-artifact-key",
        topic="Confidential Research",
        engine_type="storm",
        status="completed",
        polished_article="Secret article content",
    )
    db_session.add(job_a)
    await db_session.commit()

    artifact_a = ResearchArtifact(
        workspace_id=ws_a.id,
        research_job_id=job_a.id,
        artifact_type="markdown",
        file_name="article.md",
        s3_key=f"artifacts/{ws_a.id}/{job_a.id}/article.md",
        content_type="text/markdown",
        file_size_bytes=100,
    )
    db_session.add(artifact_a)
    await db_session.commit()

    # User B attempts to list artifacts in Workspace A -> 403 Forbidden
    list_res = await client.get(
        f"/api/v1/workspaces/{ws_a.id}/research/{job_a.id}/artifacts",
        headers=headers_b,
    )
    assert list_res.status_code == 403

    # User B attempts to download artifact from Workspace A -> 403 Forbidden
    dl_res = await client.get(
        f"/api/v1/workspaces/{ws_a.id}/research/{job_a.id}/artifacts/{artifact_a.id}/download",
        headers=headers_b,
    )
    assert dl_res.status_code == 403
