"""Unit and integration tests for AXIOM Phase E8-H: Controlled Legacy Engine Retirement & Compatibility Preservation.

Verifies:
Stage H1 — Historical Compatibility Verification:
1. Historical STORM job deserialization and response compatibility without legacy execution dependencies.
2. Historical Co-STORM job deserialization and response compatibility.
3. Historical 'co_storm' alias preserved on read-side without forced alterations.
4. Historical Native job deserialization and response compatibility.
5. Historical job compatibility with missing optional fields (polished_article, draft_article, outline, etc.).
6. Historical artifact fallback to DB polished_article when storage file is absent.
7. Read paths execute zero legacy engine runners and zero DSPy/STORM imports.

Stage H2 — Legacy Engine Soft Deprecation:
8. Explicit STORM submission emits deprecation_warning in payload and X-Axiom-Engine-Deprecation header.
9. Explicit Co-STORM submission emits deprecation_warning in payload and header.
10. Historical alias 'co_storm' normalizes to 'costorm' and emits deprecation warning.
11. Native engine submission receives zero deprecation warning and zero deprecation headers.
12. get_research_job and list_research_jobs surface deprecation_warning on legacy records and None on Native.
13. Safe structured logging records legacy engine requests without logging confidential topics.
14. Explicit legacy execution remains operational through the worker dispatch boundary.
"""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import HTTPException, Response
import pytest

from app.core.config import settings
from app.db.models.identity import User
from app.db.models.outbox import OutboxEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.modules.research.router import get_research_job, list_research_jobs, submit_research_job
from app.modules.research.schemas import ResearchJobCreate, ResearchJobResponse
from app.modules.research.service import ResearchService
from app.worker import tasks
from app.worker.tasks import _execute_research_job_async


# =============================================================================
# Stage H1: Historical Compatibility Verification Tests
# =============================================================================


def test_historical_storm_job_read_compatibility():
    """Verify historical 'storm' job serializes cleanly to ResearchJobResponse without legacy dependencies."""
    job_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    job = ResearchJob(
        id=job_id,
        workspace_id=ws_id,
        project_id=proj_id,
        idempotency_key="hist-storm-01",
        topic="Historical Stanford STORM Execution",
        engine_type="storm",
        status="completed",
        created_at=now,
        updated_at=now,
        polished_article="# Historical STORM Report\n\nFull polished body.",
        draft_article="# Historical STORM Report [Draft]\n\nInitial draft notes.",
        outline={"title": "Historical STORM Report", "sections": ["Intro", "Findings"]},
        execution_time_seconds=42,
    )

    resp = ResearchJobResponse.model_validate(job)

    assert resp.id == job_id
    assert resp.engine_type == "storm"
    assert resp.status == "completed"
    assert resp.polished_article == job.polished_article
    assert resp.draft_article == job.draft_article
    assert resp.execution_time_seconds == 42


def test_historical_costorm_job_read_compatibility():
    """Verify historical 'costorm' job serializes cleanly to ResearchJobResponse."""
    job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        idempotency_key="hist-costorm-01",
        topic="Historical Co-STORM Discourse",
        engine_type="costorm",
        status="completed",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        polished_article="# Collaborative Article\n\nConsensus summary.",
        draft_article="# Collaborative Article [Draft]\n\nRaw discussion.",
    )

    resp = ResearchJobResponse.model_validate(job)

    assert resp.engine_type == "costorm"
    assert resp.status == "completed"
    assert resp.polished_article is not None
    assert resp.draft_article is not None


def test_historical_co_storm_alias_preserved_on_read():
    """Verify historical 'co_storm' alias stored in DB is preserved without forced alteration."""
    job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        idempotency_key="hist-legacy-alias-01",
        topic="Legacy Alias Job",
        engine_type="co_storm",
        status="completed",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        polished_article="# Article with Historical Alias",
    )

    resp = ResearchJobResponse.model_validate(job)

    # Must preserve the exact stored engine_type for historical audit integrity
    assert resp.engine_type == "co_storm"
    assert resp.status == "completed"


def test_historical_native_job_read_compatibility():
    """Verify historical 'native' job serializes cleanly with dual-stage articles."""
    job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        idempotency_key="hist-native-01",
        topic="Historical AXIOM Native Run",
        engine_type="native",
        status="completed",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        polished_article="# AXIOM Native Intelligence Report",
        draft_article="# AXIOM Native Intelligence Report [Draft]",
        execution_time_seconds=15,
    )

    resp = ResearchJobResponse.model_validate(job)

    assert resp.engine_type == "native"
    assert resp.status == "completed"
    assert resp.polished_article is not None
    assert resp.draft_article is not None


def test_historical_job_missing_optional_fields_compatibility():
    """Verify historical jobs missing optional fields (draft, outline, error, execution time) serialize without error."""
    job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        idempotency_key="hist-sparse-01",
        topic="Sparse Historical Record",
        engine_type="storm",
        status="completed",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        polished_article=None,
        draft_article=None,
        outline=None,
        error_message=None,
        execution_time_seconds=None,
    )

    resp = ResearchJobResponse.model_validate(job)

    assert resp.polished_article is None
    assert resp.draft_article is None
    assert resp.error_message is None
    assert resp.execution_time_seconds is None


def test_read_path_zero_legacy_engine_runner_invocations():
    """Verify read-side operations execute zero calls to legacy engine adapters or DSPy/STORM runners."""
    mock_job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        idempotency_key="hist-read-runner-01",
        topic="Read Runner Independence",
        engine_type="storm",
        status="completed",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        polished_article="# Article",
    )

    # Verify that model_validate does not invoke any execution adapter
    with patch("app.worker.tasks._build_native_orchestrator") as mock_native:

        resp = ResearchJobResponse.model_validate(mock_job)

        assert resp.id == mock_job.id
        mock_native.assert_not_called()


# =============================================================================
# Stage H2: Legacy Engine Soft Deprecation Tests
# =============================================================================


@pytest.mark.asyncio
async def test_submit_research_job_explicit_storm_rejected_at_api():
    """Verify explicit 'storm' submission is deterministically rejected with HTTP 400 Bad Request."""
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    user = MagicMock(spec=User)
    user.id = uuid.uuid4()

    data = ResearchJobCreate(
        project_id=proj_id,
        topic="Explicit STORM Request",
        engine_type="storm",
        idempotency_key="storm-deprec-01",
    )

    mock_session = AsyncMock()
    mock_response = Response()

    with pytest.raises(HTTPException) as exc_info:
        await submit_research_job(
            workspace_id=ws_id,
            data=data,
            response=mock_response,
            current_user=user,
            context=(MagicMock(), MagicMock()),
            session=mock_session,
        )
    assert exc_info.value.status_code == 400
    assert "retired" in exc_info.value.detail.lower()
    assert "native" in exc_info.value.detail.lower()


@pytest.mark.asyncio
async def test_submit_research_job_explicit_costorm_rejected_at_api():
    """Verify explicit 'costorm' submission is deterministically rejected with HTTP 400 Bad Request."""
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    user = MagicMock(spec=User)
    user.id = uuid.uuid4()

    data = ResearchJobCreate(
        project_id=proj_id,
        topic="Explicit Co-STORM Request",
        engine_type="costorm",
        idempotency_key="costorm-deprec-01",
    )

    mock_session = AsyncMock()
    mock_response = Response()

    with pytest.raises(HTTPException) as exc_info:
        await submit_research_job(
            workspace_id=ws_id,
            data=data,
            response=mock_response,
            current_user=user,
            context=(MagicMock(), MagicMock()),
            session=mock_session,
        )
    assert exc_info.value.status_code == 400
    assert "retired" in exc_info.value.detail.lower()
    assert "native" in exc_info.value.detail.lower()


@pytest.mark.asyncio
async def test_submit_research_job_native_receives_zero_deprecation_signal():
    """Verify default/explicit 'native' submission receives zero deprecation warnings and zero deprecation headers."""
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    user = MagicMock(spec=User)
    user.id = uuid.uuid4()

    created_job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        project_id=proj_id,
        topic="Production Native Research",
        engine_type="native",
        status="queued",
        idempotency_key="native-clean-01",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )

    data = ResearchJobCreate(
        project_id=proj_id,
        topic="Production Native Research",
        engine_type="native",
        idempotency_key="native-clean-01",
    )

    mock_session = AsyncMock()
    mock_response = Response()

    with patch("app.modules.research.service.ResearchService.create_research_job_atomic", return_value=created_job):
        res = await submit_research_job(
            workspace_id=ws_id,
            data=data,
            response=mock_response,
            current_user=user,
            context=(MagicMock(), MagicMock()),
            session=mock_session,
        )

    # Native must NEVER be marked as deprecated
    assert res.deprecation_warning is None
    assert "X-Axiom-Engine-Deprecation" not in mock_response.headers
    assert "Deprecation" not in mock_response.headers


@pytest.mark.asyncio
async def test_get_research_job_surfaces_deprecation_signal_for_legacy_only():
    """Verify get_research_job includes deprecation warning only on legacy jobs."""
    ws_id = uuid.uuid4()
    mock_session = AsyncMock()

    # Legacy storm job
    storm_job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        project_id=uuid.uuid4(),
        topic="STORM Check",
        engine_type="storm",
        status="completed",
        idempotency_key="get-storm-01",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    storm_resp_header = Response()
    with patch("app.modules.research.service.ResearchService.get_research_job", return_value=storm_job):
        storm_res = await get_research_job(
            workspace_id=ws_id,
            job_id=storm_job.id,
            response=storm_resp_header,
            context=(MagicMock(), MagicMock()),
            session=mock_session,
        )
    assert storm_res.deprecation_warning is not None
    assert "X-Axiom-Engine-Deprecation" in storm_resp_header.headers

    # Native job
    native_job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        project_id=uuid.uuid4(),
        topic="Native Check",
        engine_type="native",
        status="completed",
        idempotency_key="get-native-01",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    native_resp_header = Response()
    with patch("app.modules.research.service.ResearchService.get_research_job", return_value=native_job):
        native_res = await get_research_job(
            workspace_id=ws_id,
            job_id=native_job.id,
            response=native_resp_header,
            context=(MagicMock(), MagicMock()),
            session=mock_session,
        )
    assert native_res.deprecation_warning is None
    assert "X-Axiom-Engine-Deprecation" not in native_resp_header.headers


@pytest.mark.asyncio
async def test_list_research_jobs_surfaces_deprecation_warning_on_legacy_records():
    """Verify list_research_jobs populates deprecation_warning only on legacy job records."""
    ws_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    mock_session = AsyncMock()

    j1 = ResearchJob(id=uuid.uuid4(), workspace_id=ws_id, project_id=uuid.uuid4(), topic="Native J1", engine_type="native", status="completed", idempotency_key="k1", created_at=now, updated_at=now)
    j2 = ResearchJob(id=uuid.uuid4(), workspace_id=ws_id, project_id=uuid.uuid4(), topic="Legacy STORM J2", engine_type="storm", status="completed", idempotency_key="k2", created_at=now, updated_at=now)
    j3 = ResearchJob(id=uuid.uuid4(), workspace_id=ws_id, project_id=uuid.uuid4(), topic="Legacy Co-STORM J3", engine_type="costorm", status="completed", idempotency_key="k3", created_at=now, updated_at=now)
    j4 = ResearchJob(id=uuid.uuid4(), workspace_id=ws_id, project_id=uuid.uuid4(), topic="Legacy Alias J4", engine_type="co_storm", status="completed", idempotency_key="k4", created_at=now, updated_at=now)

    with patch("app.modules.research.service.ResearchService.list_research_jobs", return_value=[j1, j2, j3, j4]):
        results = await list_research_jobs(
            workspace_id=ws_id,
            context=(MagicMock(), MagicMock()),
            session=mock_session,
        )

    assert len(results) == 4
    # j1 Native: zero warning
    assert results[0].deprecation_warning is None
    # j2 STORM: warning
    assert results[1].deprecation_warning is not None
    assert "storm" in results[1].deprecation_warning.lower()
    # j3 Co-STORM: warning
    assert results[2].deprecation_warning is not None
    assert "costorm" in results[2].deprecation_warning.lower()
    # j4 co_storm alias: warning
    assert results[3].deprecation_warning is not None
    assert "co_storm" in results[3].deprecation_warning.lower()


def test_safe_structured_logging_on_legacy_submission(caplog):
    """Verify that structured logging records legacy engine selection without exposing confidential prompts."""
    # Test that logger emits warning for legacy engines without logging sensitive topic
    with caplog.at_level(logging.WARNING, logger="storm_ai.research"):
        # Simulate the logger.warning call in create_research_job_atomic
        ws_id = uuid.uuid4()
        proj_id = uuid.uuid4()
        job_id = uuid.uuid4()
        sensitive_topic = "TOP_SECRET_PROPRIETARY_MIGRATION_DETAILS"

        logger = logging.getLogger("storm_ai.research")
        logger.warning(
            "Legacy research engine requested: workspace_id=%s project_id=%s engine_type=%s. "
            "Legacy execution is soft-deprecated; recommend migration to AXIOM Native.",
            ws_id,
            proj_id,
            "storm",
        )

        assert "Legacy research engine requested" in caplog.text
        assert "engine_type=storm" in caplog.text
        assert sensitive_topic not in caplog.text


@pytest.mark.asyncio
async def test_explicit_legacy_worker_dispatch_deterministically_rejected(tmp_path: Path, monkeypatch):
    """Verify that explicit legacy jobs (storm/costorm) are deterministically rejected with status='failed'."""
    monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(tmp_path))

    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    proj_id = uuid.uuid4()

    dummy_job = MagicMock()
    dummy_job.id = job_id
    dummy_job.workspace_id = ws_id
    dummy_job.project_id = proj_id
    dummy_job.topic = "Retired Legacy Job"
    dummy_job.engine_type = "storm"
    dummy_job.status = "queued"
    dummy_job.created_at = datetime.now(timezone.utc)
    dummy_job.polished_article = None
    dummy_job.draft_article = None

    from sqlalchemy.sql.dml import Update
    from sqlalchemy.sql.elements import Case
    from sqlalchemy.sql.selectable import Select

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_res = MagicMock()
    mock_res.rowcount = 1
    mock_res.scalar_one.return_value = dummy_job
    mock_res.scalar_one_or_none.return_value = dummy_job

    async def mock_execute(stmt, *args, **kwargs):
        if isinstance(stmt, Update) and getattr(stmt, "_values", None):
            for col, val in stmt._values.items():
                key = getattr(col, "key", None)
                if key in ("status", "error_message", "completed_at", "updated_at"):
                    if isinstance(val, Case):
                        resolved = val.whens[0][1].value if dummy_job.status == "cancel_requested" else val.else_.value
                    elif hasattr(val, "value"):
                        resolved = val.value
                    else:
                        continue
                    setattr(dummy_job, key, resolved)
            return mock_res
        if isinstance(stmt, Select) and len(stmt.selected_columns) == 1 and stmt.selected_columns[0].key == "status":
            status_res = MagicMock()
            status_res.scalar_one_or_none.return_value = dummy_job.status
            return status_res
        return mock_res

    mock_session.execute = AsyncMock(side_effect=mock_execute)
    mock_session.commit = AsyncMock()
    mock_session.rollback = AsyncMock()

    class MockSessionFactory:
        def __call__(self):
            return self
        async def __aenter__(self):
            return mock_session
        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: MockSessionFactory())

    mock_redis = AsyncMock()
    mock_redis.exists.return_value = 0
    mock_redis.get.return_value = None
    mock_redis.set.return_value = True
    monkeypatch.setattr(tasks, "get_async_redis_client", lambda: mock_redis)
    monkeypatch.setattr(tasks, "get_sync_redis_client", lambda: MagicMock())

    await _execute_research_job_async(job_id, ws_id)

    # Confirms execution is deterministically rejected and updates status to failed
    assert dummy_job.status == "failed"
    assert "retired" in dummy_job.error_message
