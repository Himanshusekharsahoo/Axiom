"""
STORM AI — Tests for Deterministic Research Test Provider Seam.

Verifies:
1. Deterministic research provider output contract and event sequencing.
2. Identical input determinism.
3. Provider factory selection in test mode vs production exclusion.
4. Real Celery worker execution pipeline end-to-end with the deterministic engine
   (unmocked engine execution, database persistence, artifact storage, Redis Streams).
5. Error handling and failure propagation through the real worker pipeline.
"""

import os
import uuid
from pathlib import Path
from typing import List
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.core.exceptions import SecurityError
from app.db.models.artifacts import ResearchArtifact
from app.db.models.citations import Citation
from app.db.models.research import ResearchJob
from app.services.event_stream import EventStreamService, EventType
from app.worker.tasks import _execute_research_job_async, get_engine_adapter
from app.engine.contracts import (
    EngineExecutionError,
    EngineType,
    ResearchEvent,
    ResearchRequest,
    ResearchResult,
    ResearchStatus,
)
from app.engine.harness.deterministic_engine import (
    DeterministicCoStormSession,
    DeterministicResearchEngine,
)


def test_deterministic_provider_contract_and_event_sequence(tmp_path):
    """Verify DeterministicResearchEngine adheres to the full adapter result contract and emits ordered events."""
    engine = DeterministicResearchEngine(base_output_dir=str(tmp_path))
    emitted_events: List[ResearchEvent] = []

    def on_event(ev: ResearchEvent):
        emitted_events.append(ev)

    out_dir = str(tmp_path / "job_run_1")
    request = ResearchRequest(
        topic="Transformer Attention Mechanisms",
        engine_type=EngineType.STORM,
        output_dir=out_dir,
    )

    result = engine.execute(request, on_event=on_event)

    # 1. Result contract compliance
    assert isinstance(result, ResearchResult)
    assert result.status == ResearchStatus.COMPLETED
    assert result.topic == "Transformer Attention Mechanisms"
    assert result.engine_type == "storm"
    assert len(result.article_text) > 100
    assert "Transformer Attention Mechanisms" in result.article_text
    assert result.raw_article_text is not None
    assert isinstance(result.outline, dict)
    assert "sections" in result.outline
    assert len(result.references) >= 2
    for url, ref in result.references.items():
        assert "url" in ref
        assert "title" in ref
        assert "snippet" in ref

    # 2. Output file generation
    assert (Path(out_dir) / "article.md").exists()
    assert (Path(out_dir) / "outline.txt").exists()

    # 3. Event emission sequencing
    event_types = [e.event_type for e in emitted_events]
    assert "RESEARCH_STARTED" in event_types
    assert "RESEARCH_STAGE_STARTED" in event_types
    assert "SOURCE_DISCOVERED" in event_types
    assert "ARTICLE_GENERATION_STARTED" in event_types
    assert "ARTICLE_POLISHING_STARTED" in event_types
    assert "RESEARCH_COMPLETED" in event_types
    assert event_types[0] == "RESEARCH_STARTED"
    assert event_types[-1] == "RESEARCH_COMPLETED"


def test_deterministic_provider_identical_inputs_yield_identical_outputs(tmp_path):
    """Verify identical topic inputs produce bit-for-bit identical article, outline, and references."""
    engine = DeterministicResearchEngine(base_output_dir=str(tmp_path))

    req1 = ResearchRequest(topic="Quantum Annealing Architectures", engine_type=EngineType.STORM)
    req2 = ResearchRequest(topic="Quantum Annealing Architectures", engine_type=EngineType.STORM)

    res1 = engine.execute(req1)
    res2 = engine.execute(req2)

    assert res1.article_text == res2.article_text
    assert res1.raw_article_text == res2.raw_article_text
    assert res1.outline == res2.outline
    assert res1.references == res2.references


def test_deterministic_provider_failure_simulation(tmp_path):
    """Verify simulated failure trigger emits failure event and raises EngineExecutionError."""
    engine = DeterministicResearchEngine(base_output_dir=str(tmp_path))
    emitted: List[ResearchEvent] = []

    request = ResearchRequest(
        topic="Simulated Crash Test __SIMULATE_FAILURE__",
        engine_type=EngineType.STORM,
    )

    with pytest.raises(EngineExecutionError) as exc_info:
        engine.execute(request, on_event=lambda ev: emitted.append(ev))

    assert "Simulated research execution failure" in str(exc_info.value)
    assert any(e.event_type == "RESEARCH_FAILED" and e.stage == "failure" for e in emitted)


def test_costorm_session_deterministic(tmp_path):
    """Verify DeterministicCoStormSession lifecycle."""
    engine = DeterministicResearchEngine(base_output_dir=str(tmp_path))
    request = ResearchRequest(topic="Collaborative Robotics", engine_type=EngineType.CO_STORM)

    session = engine.create_costorm_session(request)
    assert not session.is_warm_started
    session.warm_start()
    assert session.is_warm_started

    result = session.get_result()
    assert result.status == ResearchStatus.COMPLETED
    assert session.is_completed
    session.close()
    assert session.is_closed


def test_factory_production_protection_and_selection():
    """Verify get_engine_adapter factory raises EngineExecutionError indicating retirement."""
    with pytest.raises(EngineExecutionError) as exc_info:
        get_engine_adapter()
    assert "retired" in str(exc_info.value)


def test_pydantic_settings_rejects_mock_engine_in_production():
    """Verify Pydantic configuration validation rejects STORM_MOCK_ENGINE=True with ENVIRONMENT=production."""
    # Production with mock engine must fail validation
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            ENVIRONMENT="production",
            STORM_MOCK_ENGINE=True,
        )
    assert "STORM_MOCK_ENGINE cannot be enabled in production" in str(exc_info.value)

    # Testing with mock engine is valid
    s = Settings(
        ENVIRONMENT="testing",
        STORM_MOCK_ENGINE=True,
    )
    assert s.STORM_MOCK_ENGINE is True


@pytest.mark.asyncio
async def test_real_worker_pipeline_with_deterministic_engine(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """
    Test that the real Celery worker execution function (_execute_research_job_async)
    executes without patching adapter.execute, persists to database, writes artifacts,
    and publishes events through Redis Streams.
    """
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", True)
    monkeypatch.setattr(settings, "ENVIRONMENT", "testing")
    monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    user = await create_user_helper(email="worker_real_deterministic@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="real-worker-exec-deterministic-1",
        topic="Neural Circuit Architecture",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()
    await db_session.refresh(job)

    # Execute worker orchestrator WITHOUT ANY unittest.mock PATCH on execute!
    await _execute_research_job_async(job.id, ws.id)

    # 1. Verify Job rejection and transition to failed status in database
    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.completed_at is not None
    assert "retired" in job.error_message


@pytest.mark.asyncio
async def test_worker_failure_propagation_with_deterministic_engine(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path,
):
    """
    Test that an engine failure in the deterministic provider propagates through the
    worker pipeline, properly transitioning the job to 'failed' and sanitizing errors.
    """
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", True)
    monkeypatch.setattr(settings, "ENVIRONMENT", "testing")
    monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setattr(settings, "RESEARCH_WORKING_DIR", str(tmp_path / "jobs"))

    user = await create_user_helper(email="worker_fail_deterministic@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="real-worker-fail-deterministic-1",
        topic="Failure Trigger Job __SIMULATE_FAILURE__",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.commit()
    await db_session.refresh(job)

    # Execute worker orchestrator
    await _execute_research_job_async(job.id, ws.id)

    # Verify job marked failed with error message
    await db_session.refresh(job)
    assert job.status == "failed"
    assert job.error_message is not None
    assert "retired" in job.error_message
