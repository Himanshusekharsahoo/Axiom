"""End-to-end integration test demonstrating the full Phase 4 asynchronous research lifecycle."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.artifacts import ResearchArtifact
from app.db.models.citations import Citation
from app.db.models.outbox import OutboxEvent
from app.db.models.research import ResearchJob
from app.services.outbox_dispatcher import OutboxDispatcherService
from app.worker.tasks import _execute_research_job_async
from app.engine.native.orchestrator import NativeResearchResult
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportSection,
    ResearchReport,
)


@pytest.mark.asyncio
async def test_end_to_end_research_orchestration_lifecycle(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    fake_redis_sync,
):
    """Verify complete flow: API Submit -> Outbox Dispatch -> Worker Exec -> Redis Events -> SSE Replay -> Results."""
    user = await create_user_helper(email="e2e_researcher@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # 1. API: Submit Research Job
    submit_payload = {
        "project_id": str(proj.id),
        "topic": "Quantum Machine Learning",
        "engine_type": "native",
        "idempotency_key": "e2e-qml-job-001",
    }
    submit_res = await client.post(
        f"/api/v1/workspaces/{ws.id}/research",
        json=submit_payload,
        headers=headers,
    )
    assert submit_res.status_code == 201
    job_data = submit_res.json()
    job_id = uuid.UUID(job_data["id"])
    assert job_data["status"] == "queued"

    # Verify OutboxEvent committed atomically in DB
    outbox_stmt = select(OutboxEvent).where(OutboxEvent.aggregate_id == job_id)
    o_res = await db_session.execute(outbox_stmt)
    outbox_event = o_res.scalar_one()
    assert outbox_event.status == "pending"

    # 2. Outbox Dispatcher: Claims and publishes to Celery
    captured_celery_kwargs = {}

    def mock_send_task(task_name, kwargs=None, queue=None):
        captured_celery_kwargs.update(kwargs or {})

    with patch("app.services.outbox_dispatcher.celery_app.send_task", side_effect=mock_send_task):
        dispatched_count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert dispatched_count == 1

    await db_session.refresh(outbox_event)
    assert outbox_event.status == "published"
    assert captured_celery_kwargs["job_id"] == str(job_id)

    # 3. Worker: Executes mock research and emits real events
    dummy_result = NativeResearchResult(
        status="completed",
        job_id=job_id,
        workspace_id=ws.id,
        report=ResearchReport(
            title="Quantum Machine Learning",
            abstract="QML bridges variational quantum circuits with deep neural networks.",
            executive_summary="Summary content.",
            methodology="Native methodology.",
            sections=[ReportSection(title="Variational Quantum Eigensolver", content="QML algorithms")],
            citations=[
                ReportCitation(
                    citation_number=1,
                    marker="[1]",
                    evidence_id="ev-qml",
                    title="QML Review",
                    url="https://nature.com/articles/s41586-019-0980-2",
                    source_type="web",
                    snippet="Quantum algorithms",
                )
            ],
            metadata=ReportMetadata(topic="Quantum Machine Learning", research_objective="E2E test"),
        ),
        evidence=None,
    )
    mock_orchestrator = MagicMock()
    mock_orchestrator.execute_async = AsyncMock(return_value=dummy_result)

    with patch("app.worker.tasks._build_native_orchestrator", return_value=mock_orchestrator):
        await _execute_research_job_async(job_id, ws.id)

    # 4. Verify Final Database Persistence
    job_stmt = select(ResearchJob).where(ResearchJob.id == job_id)
    j_res = await db_session.execute(job_stmt)
    completed_job = j_res.scalar_one()
    assert completed_job.status == "completed"
    assert "variational quantum circuits" in completed_job.polished_article

    # Citations persisted
    cit_stmt = select(Citation).where(Citation.research_job_id == job_id)
    c_res = await db_session.execute(cit_stmt)
    citations = list(c_res.scalars().all())
    assert len(citations) == 1
    assert citations[0].title == "QML Review"

    # Artifacts persisted
    art_stmt = select(ResearchArtifact).where(ResearchArtifact.research_job_id == job_id)
    a_res = await db_session.execute(art_stmt)
    artifacts = list(a_res.scalars().all())
    assert len(artifacts) >= 1
    assert any(a.file_name == "article.md" for a in artifacts)
    assert artifacts[0].artifact_type == "markdown"

    # 5. SSE Client: Replays events and receives terminal event
    sse_response = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job_id}/events",
        headers=headers,
    )
    assert sse_response.status_code == 200
    assert "text/event-stream" in sse_response.headers["content-type"]
    sse_body = sse_response.text
    assert "job.started" in sse_body
    assert "job.completed" in sse_body

    # 6. API: Fetch completed job details
    get_res = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job_id}",
        headers=headers,
    )
    assert get_res.status_code == 200
    final_data = get_res.json()
    assert final_data["status"] == "completed"
    assert final_data["polished_article"] is not None
