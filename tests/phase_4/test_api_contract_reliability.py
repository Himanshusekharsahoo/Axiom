"""Focused test suite for AXIOM Backend API Contract, Validation & Error Handling Reliability.

Validates:
1. Standardized 422 RequestValidationError payload format (code: VALIDATION_ERROR, detail, errors).
2. Query parameter boundary enforcement (skip < 0, limit > 100).
3. Blank / whitespace-only string rejection on entity creation (workspaces, projects, research jobs).
4. Generic unhandled 500 exception redaction (no tracebacks or leaks; code: INTERNAL_SERVER_ERROR).
5. Standard Starlette HTTP exceptions formatting (404 NOT_FOUND, 405 METHOD_NOT_ALLOWED).
6. Retired engine submission rejection (400 BAD_REQUEST).
7. List job artifacts 404 contract on non-existent jobs.
8. Strongly typed ResearchArtifactResponse contract on artifact listing.
9. Sanitized Content-Disposition headers on artifact downloads.
10. Strongly typed LogoutResponse contract.
11. SQL-level offset/limit pagination on research jobs.
"""

import uuid
from pathlib import Path
from unittest.mock import patch
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.artifacts import ResearchArtifact
from app.db.models.identity import User
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.workspaces import Workspace
from app.modules.research.schemas import ResearchArtifactResponse


@pytest.mark.asyncio
async def test_request_validation_error_structured_format(client: AsyncClient):
    """Verify that Pydantic RequestValidationError returns structured JSON with code: VALIDATION_ERROR."""
    # Send registration request with missing password and invalid email
    res = await client.post("/api/v1/auth/register", json={"email": "invalid-email"})
    assert res.status_code == 422
    data = res.json()
    assert data["code"] == "VALIDATION_ERROR"
    assert "detail" in data
    assert isinstance(data["detail"], str)
    assert "errors" in data
    assert isinstance(data["errors"], list)
    assert len(data["errors"]) >= 1


@pytest.mark.asyncio
async def test_query_param_validation_bounds(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that out-of-bounds pagination parameters fail validation with 422 and VALIDATION_ERROR."""
    user = await create_user_helper(email="query_bounds@example.com")
    ws, _ = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # 1. Negative skip
    res_neg_skip = await client.get(
        f"/api/v1/workspaces/{ws.id}/research?skip=-1",
        headers=headers,
    )
    assert res_neg_skip.status_code == 422
    data = res_neg_skip.json()
    assert data["code"] == "VALIDATION_ERROR"
    assert "skip" in data["detail"]

    # 2. Limit exceeding max (100)
    res_exceed_limit = await client.get(
        f"/api/v1/workspaces/{ws.id}/research?limit=101",
        headers=headers,
    )
    assert res_exceed_limit.status_code == 422
    assert res_exceed_limit.json()["code"] == "VALIDATION_ERROR"

    # 3. Limit zero (min is 1)
    res_zero_limit = await client.get(
        f"/api/v1/workspaces/{ws.id}/research?limit=0",
        headers=headers,
    )
    assert res_zero_limit.status_code == 422
    assert res_zero_limit.json()["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_blank_string_rejection(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that blank or whitespace-only strings are rejected with 422 validation errors."""
    user = await create_user_helper(email="blank_strings@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # 1. Blank workspace name
    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "   "},
        headers=headers,
    )
    assert ws_res.status_code == 422
    assert ws_res.json()["code"] == "VALIDATION_ERROR"
    assert "Workspace name cannot be empty" in str(ws_res.json())

    # 2. Blank project name
    proj_res = await client.post(
        f"/api/v1/workspaces/{ws.id}/projects",
        json={"name": "   "},
        headers=headers,
    )
    assert proj_res.status_code == 422
    assert proj_res.json()["code"] == "VALIDATION_ERROR"
    assert "Project name cannot be empty" in str(proj_res.json())

    # 3. Blank research topic
    job_res = await client.post(
        f"/api/v1/workspaces/{ws.id}/research",
        json={"project_id": str(proj.id), "topic": "   "},
        headers=headers,
    )
    assert job_res.status_code == 422
    assert job_res.json()["code"] == "VALIDATION_ERROR"
    assert "Research topic cannot be empty" in str(job_res.json())

    # 4. Empty refresh token on logout
    logout_res = await client.post("/api/v1/auth/logout", json={"refresh_token": ""})
    assert logout_res.status_code == 422
    assert logout_res.json()["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_unhandled_500_exception_redaction(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that unexpected service errors return a sanitized 500 without leaking internals."""
    user = await create_user_helper(email="unhandled_err@example.com")
    ws, _ = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    secret_error_msg = "Database deadlocks at postgresql://axiom_user:SUPER_SECRET_PW@db.internal"

    with patch(
        "app.modules.research.service.ResearchService.list_research_jobs",
        side_effect=RuntimeError(secret_error_msg),
    ):
        res = await client.get(
            f"/api/v1/workspaces/{ws.id}/research",
            headers=headers,
        )

    assert res.status_code == 500
    data = res.json()
    assert data["code"] == "INTERNAL_SERVER_ERROR"
    assert data["detail"] == "Internal server error"
    # Ensure sensitive credentials or details are never exposed to the client
    assert "SUPER_SECRET_PW" not in res.text
    assert "RuntimeError" not in res.text


@pytest.mark.asyncio
async def test_starlette_http_exceptions_formatting(client: AsyncClient):
    """Verify that Starlette HTTP exceptions (404, 405) include consistent code fields."""
    # 1. 404 Not Found for non-existent endpoint
    res_404 = await client.get("/api/v1/nonexistent-route-for-testing")
    assert res_404.status_code == 404
    data_404 = res_404.json()
    assert data_404["code"] == "NOT_FOUND"
    assert data_404["detail"] == "Not Found"

    # 2. 405 Method Not Allowed
    res_405 = await client.delete("/api/v1/auth/login")
    assert res_405.status_code == 405
    data_405 = res_405.json()
    assert data_405["code"] == "METHOD_NOT_ALLOWED"
    assert data_405["detail"] == "Method Not Allowed"


@pytest.mark.asyncio
async def test_retired_engine_submission_rejection(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that submitting retired research engines (STORM/Co-STORM) returns 400 with BAD_REQUEST."""
    user = await create_user_helper(email="retired_engine@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    for retired_engine in ("storm", "costorm"):
        res = await client.post(
            f"/api/v1/workspaces/{ws.id}/research",
            json={
                "project_id": str(proj.id),
                "topic": f"Testing {retired_engine} rejection",
                "engine_type": retired_engine,
            },
            headers=headers,
        )
        assert res.status_code == 400
        data = res.json()
        assert data["code"] == "BAD_REQUEST"
        assert "retired and is no longer available" in data["detail"]


@pytest.mark.asyncio
async def test_list_job_artifacts_non_existent_job_returns_404(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that querying artifacts for a non-existent job UUID returns 404 NOT_FOUND."""
    user = await create_user_helper(email="artifacts_404@example.com")
    ws, _ = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    non_existent_job_id = uuid.uuid4()
    res = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{non_existent_job_id}/artifacts",
        headers=headers,
    )
    assert res.status_code == 404
    data = res.json()
    assert data["code"] == "NOT_FOUND"
    assert f"Research job '{non_existent_job_id}' not found" in data["detail"]


@pytest.mark.asyncio
async def test_list_job_artifacts_response_contract(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that listing artifacts adheres to ResearchArtifactResponse contract."""
    user = await create_user_helper(email="artifacts_contract@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="contract-job-key",
        topic="Artifact Contract Topic",
        engine_type="native",
        status="completed",
    )
    db_session.add(job)
    await db_session.flush()

    art = ResearchArtifact(
        workspace_id=ws.id,
        research_job_id=job.id,
        artifact_type="markdown",
        file_name="report.md",
        s3_key=f"artifacts/{ws.id}/{job.id}/report.md",
        content_type="text/markdown",
        file_size_bytes=512,
    )
    db_session.add(art)
    await db_session.commit()

    res = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/artifacts",
        headers=headers,
    )
    assert res.status_code == 200
    items = res.json()
    assert len(items) == 1
    item = items[0]
    # Validate required fields
    assert item["id"] == str(art.id)
    assert item["research_job_id"] == str(job.id)
    assert item["workspace_id"] == str(ws.id)
    assert item["artifact_type"] == "markdown"
    assert item["file_name"] == "report.md"
    assert item["file_size_bytes"] == 512
    assert "created_at" in item


@pytest.mark.asyncio
async def test_artifact_download_content_disposition_sanitization(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    tmp_path,
    monkeypatch,
):
    """Verify that artifact download sanitizes Content-Disposition filenames."""
    monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    user = await create_user_helper(email="artifact_dl_sanitize@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key="sanitize-dl-key",
        topic="Sanitization Topic",
        engine_type="native",
        status="completed",
        polished_article="# Polished Document Content",
    )
    db_session.add(job)
    await db_session.flush()

    # Filename containing potential header injection sequences: quotes and control characters
    unsafe_filename = 'report"; malicious_header="split\r\n.md'
    art = ResearchArtifact(
        workspace_id=ws.id,
        research_job_id=job.id,
        artifact_type="markdown",
        file_name=unsafe_filename,
        s3_key=f"artifacts/{ws.id}/{job.id}/report.md",
        content_type="text/markdown",
        file_size_bytes=100,
    )
    db_session.add(art)
    await db_session.commit()

    res = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/artifacts/{art.id}/download",
        headers=headers,
    )
    assert res.status_code == 200
    cd_header = res.headers.get("content-disposition", "")
    # Verify no carriage return, newline, or unescaped injection
    assert "\r" not in cd_header
    assert "\n" not in cd_header
    assert cd_header.startswith("attachment; filename=")


@pytest.mark.asyncio
async def test_logout_response_contract(
    client: AsyncClient,
    create_user_helper,
):
    """Verify that logout adheres to strongly typed LogoutResponse contract."""
    # Logout does not require authentication header (it consumes refresh token)
    res = await client.post("/api/v1/auth/logout", json={"refresh_token": "any_refresh_token_string"})
    assert res.status_code == 200
    data = res.json()
    assert data == {"message": "Successfully logged out"}


@pytest.mark.asyncio
async def test_research_job_sql_pagination(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify that list_research_jobs executes SQL-level offset/limit pagination."""
    user = await create_user_helper(email="pagination_test@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # Create 5 research jobs
    for i in range(5):
        j = ResearchJob(
            workspace_id=ws.id,
            project_id=proj.id,
            created_by_user_id=user.id,
            idempotency_key=f"pag-key-{i}",
            topic=f"Topic {i}",
            engine_type="native",
            status="completed",
        )
        db_session.add(j)
    await db_session.commit()

    # Query page 1: skip=0, limit=2
    res_p1 = await client.get(
        f"/api/v1/workspaces/{ws.id}/research?skip=0&limit=2",
        headers=headers,
    )
    assert res_p1.status_code == 200
    items_p1 = res_p1.json()
    assert len(items_p1) == 2

    # Query page 2: skip=2, limit=2
    res_p2 = await client.get(
        f"/api/v1/workspaces/{ws.id}/research?skip=2&limit=2",
        headers=headers,
    )
    assert res_p2.status_code == 200
    items_p2 = res_p2.json()
    assert len(items_p2) == 2

    # Verify disjoint pages
    ids_p1 = {item["id"] for item in items_p1}
    ids_p2 = {item["id"] for item in items_p2}
    assert ids_p1.isdisjoint(ids_p2)

    # Query past end: skip=10, limit=2
    res_empty = await client.get(
        f"/api/v1/workspaces/{ws.id}/research?skip=10&limit=2",
        headers=headers,
    )
    assert res_empty.status_code == 200
    assert res_empty.json() == []
