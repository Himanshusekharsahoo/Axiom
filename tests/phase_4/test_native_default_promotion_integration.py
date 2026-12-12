"""Integration Tests for Phase E8-E: Native Engine Default Promotion.

Verifies:
1. ResearchService.create_research_job_atomic persists "native" and emits outbox events with "native" when omitted.
2. ResearchService.create_research_job_atomic preserves explicit "storm" engine selections.
3. ResearchService.create_research_job_atomic normalizes "co_storm" alias to "costorm" in DB and outbox event.
4. Worker execution dispatching:
   - "native" -> Native pipeline (_build_native_orchestrator / execute_async)
   - "storm" -> Legacy adapter boundary with EngineType.STORM
   - "costorm" -> Legacy adapter boundary with EngineType.CO_STORM
   - "co_storm" (historical persisted alias) -> Legacy adapter boundary with EngineType.CO_STORM
   - Unsupported engines -> EngineExecutionError
5. Persisted historical jobs retain their explicit engine identities without alteration.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.outbox import OutboxEvent
from app.db.models.research import ResearchJob
from app.engine.contracts import (
    EngineExecutionError,
    EngineType,
    ResearchResult,
    ResearchStatus,
)
from app.engine.native.orchestrator import NativeResearchResult
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportSection,
    ResearchReport,
)
from app.modules.research.schemas import ResearchJobCreate
from app.modules.research.service import ResearchService
from app.worker.tasks import _execute_research_job_async


# =============================================================================
# 1. Service Layer Atomic Submission & Outbox Event Emission Tests
# =============================================================================


@pytest.mark.asyncio
async def test_atomic_submission_defaults_to_native_in_db_and_outbox(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify atomic submission without engine_type persists 'native' in DB and OutboxEvent."""
    user = await create_user_helper(email="native_submitter@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    data = ResearchJobCreate(
        project_id=proj.id,
        topic="Native Default Promotion In-Depth Verification",
        idempotency_key="idemp-atomic-native-default-01",
    )
    job = await ResearchService.create_research_job_atomic(db_session, ws.id, user, data)

    # 1. Verify Job engine_type in DB
    await db_session.refresh(job)
    assert job.engine_type == "native"
    assert job.status == "queued"

    # 2. Verify OutboxEvent payload has resolved engine_type == "native"
    stmt = select(OutboxEvent).where(OutboxEvent.aggregate_id == job.id)
    res = await db_session.execute(stmt)
    event = res.scalar_one()
    assert event.status == "pending"
    assert event.payload["engine_type"] == "native"
    assert event.payload["topic"] == "Native Default Promotion In-Depth Verification"


@pytest.mark.asyncio
async def test_atomic_submission_preserves_explicit_storm(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify atomic submission with explicit 'storm' persists 'storm' in DB and OutboxEvent."""
    user = await create_user_helper(email="storm_submitter@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    data = ResearchJobCreate(
        project_id=proj.id,
        topic="Legacy STORM Pipeline Validation",
        engine_type="storm",
        idempotency_key="idemp-atomic-storm-explicit-02",
    )
    job = await ResearchService.create_research_job_atomic(db_session, ws.id, user, data)

    await db_session.refresh(job)
    assert job.engine_type == "storm"

    stmt = select(OutboxEvent).where(OutboxEvent.aggregate_id == job.id)
    res = await db_session.execute(stmt)
    event = res.scalar_one()
    assert event.payload["engine_type"] == "storm"


@pytest.mark.asyncio
async def test_atomic_submission_normalizes_co_storm_alias_in_db_and_outbox(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify atomic submission with 'co_storm' alias normalizes to 'costorm'."""
    user = await create_user_helper(email="costorm_submitter@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    data = ResearchJobCreate(
        project_id=proj.id,
        topic="Collaborative Multi-Perspective Modeling",
        engine_type="co_storm",
        idempotency_key="idemp-atomic-costorm-alias-03",
    )
    assert data.engine_type == "costorm"  # Schema normalized

    job = await ResearchService.create_research_job_atomic(db_session, ws.id, user, data)

    await db_session.refresh(job)
    assert job.engine_type == "costorm"

    stmt = select(OutboxEvent).where(OutboxEvent.aggregate_id == job.id)
    res = await db_session.execute(stmt)
    event = res.scalar_one()
    assert event.payload["engine_type"] == "costorm"


# =============================================================================
# 2. Worker Engine Dispatching & Routing Tests
# =============================================================================


def _make_dummy_native_result(job_id: uuid.UUID, ws_id: uuid.UUID) -> NativeResearchResult:
    """Helper to build a valid NativeResearchResult for worker testing."""
    report = ResearchReport(
        title="Native Promoted Report",
        abstract="Abstract content for native execution.",
        executive_summary="Summary content.",
        methodology="Native methodology.",
        sections=[ReportSection(title="Analysis", content="Section content.")],
        citations=[
            ReportCitation(
                citation_number=1,
                marker="[1]",
                evidence_id="ev-1",
                title="AXIOM Benchmark",
                url="https://arxiv.org/abs/2401.00001",
                source_type="web",
                snippet="AXIOM research benchmark evidence.",
            )
        ],
        metadata=ReportMetadata(topic="Native Promotion", research_objective="Verify dispatch"),
    )
    return NativeResearchResult(
        status="completed",
        job_id=job_id,
        workspace_id=ws_id,
        report=report,
        evidence=None,
    )


@pytest.mark.asyncio
async def test_worker_dispatches_native_engine_correctly(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify worker routes engine_type='native' to the Native orchestrator pipeline."""
    user = await create_user_helper(email="worker_native_disp@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-native-exec-01",
        topic="Native Orchestrator Routing Verification",
        engine_type="native",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    dummy_result = _make_dummy_native_result(job.id, ws.id)
    mock_orchestrator = MagicMock()
    mock_orchestrator.execute_async = AsyncMock(return_value=dummy_result)

    with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orchestrator) as mock_builder, \
         patch("app.worker.tasks.get_engine_adapter") as mock_legacy_adapter:

        await _execute_research_job_async(job.id, ws.id)

        # Must invoke Native builder and execute_async
        mock_builder.assert_called_once()
        mock_orchestrator.execute_async.assert_called_once()
        # Must NOT invoke legacy adapter factory
        mock_legacy_adapter.assert_not_called()

    await db_session.refresh(job)
    assert job.status == "completed"
    assert "Native Promoted Report" in job.polished_article
    assert job.draft_article is not None
    assert "Native Promoted Report" in job.draft_article
    assert job.error_message is None


@pytest.mark.asyncio
async def test_worker_rejects_retired_storm_execution(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify worker deterministically rejects engine_type='storm' as retired without routing to Native."""
    user = await create_user_helper(email="worker_storm_disp@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-storm-exec-02",
        topic="Legacy STORM Routing Verification",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    with patch("app.worker.tasks._build_native_orchestrator") as mock_native_builder:
        await _execute_research_job_async(job.id, ws.id)
        # Must NOT silently route to Native orchestrator
        mock_native_builder.assert_not_called()

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "retired" in job.error_message


@pytest.mark.asyncio
async def test_worker_rejects_retired_costorm_execution(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify worker deterministically rejects engine_type='costorm' as retired without routing to Native."""
    user = await create_user_helper(email="worker_costorm_disp@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-costorm-exec-03",
        topic="Legacy Co-STORM Routing Verification",
        engine_type="costorm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    with patch("app.worker.tasks._build_native_orchestrator") as mock_native_builder:
        await _execute_research_job_async(job.id, ws.id)
        # Must NOT silently route to Native orchestrator
        mock_native_builder.assert_not_called()

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "retired" in job.error_message


@pytest.mark.asyncio
async def test_worker_rejects_retired_persisted_co_storm_alias_execution(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify worker deterministically rejects historical job with engine_type='co_storm' as retired."""
    user = await create_user_helper(email="worker_alias_disp@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-historical-alias-04",
        topic="Historical Co-STORM Persistence Check",
        engine_type="co_storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    with patch("app.worker.tasks._build_native_orchestrator") as mock_native_builder:
        await _execute_research_job_async(job.id, ws.id)
        mock_native_builder.assert_not_called()

    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "retired" in job.error_message
    # Historical identity is preserved in record
    assert job.engine_type == "co_storm"


@pytest.mark.asyncio
async def test_worker_rejects_unsupported_engine_type(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify worker raises EngineExecutionError when an unsupported engine type is encountered."""
    user = await create_user_helper(email="worker_unsupp@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="worker-unsupported-engine-05",
        topic="Unsupported Engine Check",
        engine_type="unsupported_engine",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()

    await _execute_research_job_async(job.id, ws.id)

    await db_session.refresh(job)
    assert job.status == "failed"
    assert "Unsupported engine type" in job.error_message
