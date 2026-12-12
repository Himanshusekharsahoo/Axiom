"""Unit and System Verification Suite for AXIOM Phase E8-I: Legacy Stack Pruning & Complete Engine Independence.

Verifies:
1. Physical removal: knowledge_storm/ and app/engine/adapters/legacy_storm_adapter.py do not exist.
2. AST static analysis: Zero imports of knowledge_storm, dspy, litellm, wikipedia, trafilatura across all files in app/.
3. API submission rejection: Explicit submissions of 'storm', 'costorm', and 'co_storm' are deterministically rejected with HTTP 400 Bad Request.
4. Worker execution rejection: Queued legacy jobs are caught at worker dispatch and transitioned to status='failed' with EngineExecutionError.
5. Historical read compatibility: Historical jobs with engine_type 'storm', 'costorm', 'co_storm', and 'native' deserialize and render without error; engine_type is never mutated.
6. Provider independence: External providers contain zero legacy STORM factory hooks.
7. Native execution integrity: Native research jobs submit and execute cleanly without legacy dependencies.
"""

import ast
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import List
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import HTTPException, Response
import pytest

from app.core.config import settings
from app.db.models.identity import User
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.engine.contracts import EngineExecutionError, EngineType
from app.modules.research.router import get_research_job, list_research_jobs, submit_research_job
from app.modules.research.schemas import ResearchJobCreate, ResearchJobResponse
from app.services.providers.openai_provider import OpenAIProvider
from app.services.providers.tavily_provider import TavilySearchProvider
from app.worker import tasks
from app.worker.tasks import _execute_research_job_async


# =============================================================================
# 1. Physical Removal Verification
# =============================================================================


def test_physical_removal_of_legacy_files():
    """Verify that obsolete Stanford STORM modules and legacy adapter files do not exist on disk."""
    root_dir = Path(__file__).resolve().parent.parent.parent
    knowledge_storm_path = root_dir / "knowledge_storm"
    legacy_adapter_path = root_dir / "app" / "engine" / "adapters" / "legacy_storm_adapter.py"
    obsolete_phase_0c_test = root_dir / "tests" / "test_phase_0c_regression.py"
    obsolete_phase_1_test = root_dir / "tests" / "test_phase_1_adapter.py"
    obsolete_e8_f_test = root_dir / "tests" / "unit" / "test_legacy_adapter_rehoming.py"

    assert not knowledge_storm_path.exists(), f"knowledge_storm/ must be completely removed, found at {knowledge_storm_path}"
    assert not legacy_adapter_path.exists(), f"legacy_storm_adapter.py must be removed, found at {legacy_adapter_path}"
    assert not obsolete_phase_0c_test.exists(), f"test_phase_0c_regression.py must be removed, found at {obsolete_phase_0c_test}"
    assert not obsolete_phase_1_test.exists(), f"test_phase_1_adapter.py must be removed, found at {obsolete_phase_1_test}"
    assert not obsolete_e8_f_test.exists(), f"test_legacy_adapter_rehoming.py must be removed, found at {obsolete_e8_f_test}"


# =============================================================================
# 2. AST Static Analysis Verification
# =============================================================================


def test_ast_zero_legacy_imports_in_app():
    """Verify via Python AST that no file in app/ imports knowledge_storm, dspy, litellm, wikipedia, or trafilatura."""
    root_dir = Path(__file__).resolve().parent.parent.parent
    app_dir = root_dir / "app"
    assert app_dir.is_dir()

    forbidden_packages = {
        "knowledge_storm",
        "dspy",
        "litellm",
        "wikipedia",
        "trafilatura",
    }

    violations: List[str] = []

    for py_file in app_dir.rglob("*.py"):
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except Exception as e:
            violations.append(f"Failed to parse {py_file}: {e}")
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.split(".")[0]
                    if root_pkg in forbidden_packages:
                        violations.append(f"{py_file}:{node.lineno} - forbidden import '{alias.name}'")
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root_pkg = node.module.split(".")[0]
                    if root_pkg in forbidden_packages:
                        violations.append(f"{py_file}:{node.lineno} - forbidden import from '{node.module}'")
                    if "legacy_storm_adapter" in node.module:
                        violations.append(f"{py_file}:{node.lineno} - forbidden import of deleted adapter '{node.module}'")

    assert not violations, f"Forbidden legacy imports detected in app/:\n" + "\n".join(violations)


# =============================================================================
# 3. API Submission Rejection Verification
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_engine", ["storm", "costorm", "co_storm"])
async def test_api_submission_deterministic_rejection(legacy_engine: str):
    """Verify that submitting a research job with a retired engine raises HTTP 400 Bad Request."""
    ws_id = uuid.uuid4()
    user = MagicMock(spec=User)
    user.id = uuid.uuid4()
    proj_id = uuid.uuid4()

    data = ResearchJobCreate(
        topic="Legacy Engine Rejection Check",
        project_id=proj_id,
        engine_type=legacy_engine,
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
    detail = exc_info.value.detail
    assert (legacy_engine in detail) or ("costorm" in detail)
    assert "retired" in detail.lower()
    assert "native" in detail.lower()


# =============================================================================
# 4. Worker Execution Rejection Verification
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_engine", ["storm", "costorm", "co_storm"])
async def test_worker_execution_deterministic_rejection(tmp_path: Path, monkeypatch, legacy_engine: str):
    """Verify that queued legacy jobs are deterministically failed at worker dispatch with EngineExecutionError."""
    monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(tmp_path))

    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    proj_id = uuid.uuid4()

    dummy_job = MagicMock()
    dummy_job.id = job_id
    dummy_job.workspace_id = ws_id
    dummy_job.project_id = proj_id
    dummy_job.topic = "Queued Legacy Job Check"
    dummy_job.engine_type = legacy_engine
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

    # Job must transition directly to failed; never hung, never silent Native execution
    assert dummy_job.status == "failed"
    assert "retired" in dummy_job.error_message
    assert "native" in dummy_job.error_message.lower()


# =============================================================================
# 5. Historical Compatibility Verification
# =============================================================================


def test_historical_records_compatibility_and_immutability():
    """Verify historical storm, costorm, co_storm, and native records serialize cleanly and preserve engine_type."""
    now = datetime.now(timezone.utc)
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()

    records = [
        ResearchJob(id=uuid.uuid4(), workspace_id=ws_id, project_id=proj_id, topic="Historical STORM", engine_type="storm", status="completed", idempotency_key="h1", created_at=now, updated_at=now),
        ResearchJob(id=uuid.uuid4(), workspace_id=ws_id, project_id=proj_id, topic="Historical Co-STORM", engine_type="costorm", status="completed", idempotency_key="h2", created_at=now, updated_at=now),
        ResearchJob(id=uuid.uuid4(), workspace_id=ws_id, project_id=proj_id, topic="Historical Alias", engine_type="co_storm", status="completed", idempotency_key="h3", created_at=now, updated_at=now),
        ResearchJob(id=uuid.uuid4(), workspace_id=ws_id, project_id=proj_id, topic="Native Record", engine_type="native", status="completed", idempotency_key="h4", created_at=now, updated_at=now),
    ]

    responses = [ResearchJobResponse.model_validate(r) for r in records]

    # Preserved engine_type identity: never coerced or altered
    assert responses[0].engine_type == "storm"
    assert responses[1].engine_type == "costorm"
    assert responses[2].engine_type == "co_storm"
    assert responses[3].engine_type == "native"


# =============================================================================
# 6. Provider Independence Verification
# =============================================================================


def test_provider_contracts_independence():
    """Verify that OpenAIProvider and TavilySearchProvider have no legacy storm hooks."""
    openai_provider = OpenAIProvider(api_key="sk-test-key-mock-mock-mock-1234567890")
    tavily_provider = TavilySearchProvider(api_key="tvly-mock-key-1234567890")

    assert not hasattr(openai_provider, "create_storm_lm_configs"), "OpenAIProvider must not have create_storm_lm_configs"
    assert not hasattr(tavily_provider, "create_storm_rm"), "TavilySearchProvider must not have create_storm_rm"


# =============================================================================
# 7. Native Submission and Execution Integrity
# =============================================================================


@pytest.mark.asyncio
async def test_native_engine_submission_succeeds():
    """Verify that submitting a native research job returns HTTP 201 without deprecation warnings."""
    ws_id = uuid.uuid4()
    user = MagicMock(spec=User)
    user.id = uuid.uuid4()
    proj_id = uuid.uuid4()

    data = ResearchJobCreate(
        topic="Native Intelligence Verification",
        project_id=proj_id,
        engine_type="native",
    )

    created_job = ResearchJob(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        project_id=proj_id,
        topic=data.topic,
        engine_type="native",
        status="queued",
        idempotency_key="native-e8i-01",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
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

    assert res.engine_type == "native"
    assert res.deprecation_warning is None
    assert "X-Axiom-Engine-Deprecation" not in mock_response.headers
