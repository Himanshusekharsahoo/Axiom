"""Tests for Celery research worker execution, adapter integration, and failure handling."""

import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.artifacts import ResearchArtifact
from app.db.models.citations import Citation
from app.db.models.research import ResearchJob
from app.services.event_stream import EventStreamService, get_async_redis_client
from app.worker.tasks import _execute_research_job_async, execute_research_job, sanitize_error_message
from app.engine.contracts import ResearchResult, ResearchStatus
from app.engine.native.orchestrator import NativeResearchResult
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportSection,
    ResearchReport,
)


def _make_dummy_native_result(job_id: uuid.UUID, ws_id: uuid.UUID) -> NativeResearchResult:
    report = ResearchReport(
        title="Neural Network Optimizations",
        abstract="Deep learning models require sophisticated optimizers.",
        executive_summary="Summary content.",
        methodology="Native methodology.",
        sections=[ReportSection(title="Methods", content="Decoupled weight decay.")],
        citations=[
            ReportCitation(
                citation_number=1,
                marker="[1]",
                evidence_id="ev-1",
                title="AdamW Optimizer",
                url="https://arxiv.org/abs/1711.05101",
                source_type="web",
                snippet="Decoupled weight decay",
            )
        ],
        metadata=ReportMetadata(topic="Neural Network Optimizations", research_objective="Verify worker"),
    )
    return NativeResearchResult(
        status="completed",
        job_id=job_id,
        workspace_id=ws_id,
        report=report,
        evidence=None,
    )


@pytest.mark.asyncio
async def test_worker_successful_execution_and_persistence(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Test full worker execution lifecycle with Native research engine and result persistence."""
    user = await create_user_helper(email="worker_test@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-exec-test-1",
        topic="Neural Network Optimizations",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()
    await db_session.refresh(job)

    dummy_result = _make_dummy_native_result(job.id, ws.id)
    mock_orchestrator = MagicMock()
    mock_orchestrator.execute_async = AsyncMock(return_value=dummy_result)

    with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orchestrator) as mock_builder:
        await _execute_research_job_async(job.id, ws.id)
        mock_builder.assert_called_once()

    # 1. Verify Job status and fields
    await db_session.refresh(job)
    assert job.status == "completed"
    assert job.completed_at is not None
    assert "Neural Network Optimizations" in job.polished_article
    assert job.outline is not None
    assert job.error_message is None

    # 2. Verify Citation record
    cit_stmt = select(Citation).where(Citation.research_job_id == job.id)
    c_res = await db_session.execute(cit_stmt)
    citations = list(c_res.scalars().all())
    assert len(citations) == 1
    assert citations[0].title == "AdamW Optimizer"
    assert citations[0].url == "https://arxiv.org/abs/1711.05101"
    assert citations[0].citation_index == 1

    # 3. Verify Artifact record
    art_stmt = select(ResearchArtifact).where(ResearchArtifact.research_job_id == job.id)
    a_res = await db_session.execute(art_stmt)
    artifacts = list(a_res.scalars().all())
    assert len(artifacts) >= 1
    assert any(a.file_name == "article.md" for a in artifacts)


@pytest.mark.asyncio
async def test_worker_rejects_retired_storm_execution(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify worker rejects execution for retired 'storm' engine deterministically."""
    user = await create_user_helper(email="worker_reject_storm@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-reject-storm-exec-1",
        topic="Retired Research Topic",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()
    await db_session.refresh(job)

    await _execute_research_job_async(job.id, ws.id)

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "retired" in job.error_message


@pytest.mark.asyncio
async def test_worker_canary_non_boolean_rejected(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Phase 2F: Test that worker rejects non-boolean enable_native_perspective_discovery."""
    user = await create_user_helper(email="worker_canary_rej@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-canary-rej-1",
        topic="Rejected Topic",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    with pytest.raises(ValueError) as exc:
        await _execute_research_job_async(job.id, ws.id, enable_native_perspective_discovery="invalid_str")  # type: ignore
    assert "must be a boolean" in str(exc.value)


@pytest.mark.asyncio
async def test_worker_duplicate_delivery_is_idempotent(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Test that duplicate Celery task delivery for an already completed job is skipped safely."""
    user = await create_user_helper(email="worker_idemp@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-idemp-key-2",
        topic="Idempotency in Distributed Systems",
        engine_type="storm",
        status="completed",
        polished_article="Already completed article",
    )
    db_session.add(job)
    await db_session.commit()

    with patch("app.worker.tasks._build_native_orchestrator") as mock_run:
        await _execute_research_job_async(job.id, ws.id)
        mock_run.assert_not_called()  # Must not execute again

    await db_session.refresh(job)
    assert job.status == "completed"
    assert job.polished_article == "Already completed article"


@pytest.mark.asyncio
async def test_worker_failure_persistence_and_sanitization(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Test that worker exceptions are captured, sanitized, and persisted without leaking credentials."""
    user = await create_user_helper(email="worker_fail@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-fail-key-3",
        topic="Failure Handling",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    leaked_error = (
        "OpenAI API rate limit exceeded with key sk-abcdef1234567890abcdef12345678 "
        "at C:\\Users\\Administrator\\AppData\\Local\\Temp\\engine.py"
    )

    mock_orchestrator = MagicMock()
    mock_orchestrator.execute_async = AsyncMock(side_effect=RuntimeError(leaked_error))

    with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orchestrator):
        await _execute_research_job_async(job.id, ws.id)

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    # Crucial security checks: sensitive data sanitized
    assert "sk-abcdef" not in job.error_message
    assert "[REDACTED_API_KEY]" in job.error_message
    assert "C:\\Users" not in job.error_message
    assert "[SYSTEM_PATH]" in job.error_message


def test_sanitize_error_message_helper():
    """Verify error sanitization regex against sensitive patterns."""
    raw = "Failed on C:\\Windows\\System32\\file.dll with key sk-12345678901234567890123456"
    sanitized = sanitize_error_message(raw)
    assert "sk-1234" not in sanitized
    assert "[REDACTED_API_KEY]" in sanitized
    assert "C:\\Windows" not in sanitized
    assert "[SYSTEM_PATH]" in sanitized
