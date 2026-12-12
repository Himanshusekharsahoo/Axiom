"""Phase 2N: Comprehensive tests for Citations Retrieval API and tenant isolation."""

import uuid
from datetime import datetime, timezone
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.models as models


@pytest.mark.asyncio
async def test_list_citations_authenticated_success(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test retrieving citations for a research job with deterministic ordering."""
    user = await create_user_helper(email="citations_success@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # 1. Create a research job
    job = models.ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=str(uuid.uuid4()),
        topic="Quantum Computing Scalability",
        engine_type="storm",
        status="completed",
    )
    db_session.add(job)
    await db_session.flush()

    # 2. Insert citations in non-sequential order (3, 1, 2) to test deterministic sort
    c3 = models.Citation(
        workspace_id=ws.id,
        research_job_id=job.id,
        citation_index=3,
        title="Source Three: Error Correction",
        url="https://example.com/quantum3",
        snippet="Surface codes enable fault tolerance.",
        verification_status="verified",
        match_similarity=0.92,
    )
    c1 = models.Citation(
        workspace_id=ws.id,
        research_job_id=job.id,
        citation_index=1,
        title="Source One: Qubit Coherence",
        url="https://example.com/quantum1",
        snippet="Superconducting qubits achieve longer T1 times.",
        verification_status="discovered",
        match_similarity=0.88,
    )
    c2 = models.Citation(
        workspace_id=ws.id,
        research_job_id=job.id,
        citation_index=2,
        title="Source Two: Cryogenic Controls",
        url="https://example.com/quantum2",
        snippet="CMOS controllers operate at 4 Kelvin.",
        verification_status="discovered",
        match_similarity=None,
    )
    db_session.add_all([c3, c1, c2])
    await db_session.commit()

    # 3. Call GET endpoint
    resp = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/citations",
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 3

    # Verify deterministic ordering by citation_index
    assert [c["citation_index"] for c in data] == [1, 2, 3]
    assert data[0]["title"] == "Source One: Qubit Coherence"
    assert data[0]["url"] == "https://example.com/quantum1"
    assert data[0]["snippet"] == "Superconducting qubits achieve longer T1 times."
    assert data[0]["verification_status"] == "discovered"
    assert data[0]["match_similarity"] == 0.88
    assert data[0]["research_job_id"] == str(job.id)
    assert data[0]["workspace_id"] == str(ws.id)
    assert "created_at" in data[0]
    assert "updated_at" in data[0]

    assert data[1]["title"] == "Source Two: Cryogenic Controls"
    assert data[1]["match_similarity"] is None

    assert data[2]["title"] == "Source Three: Error Correction"
    assert data[2]["verification_status"] == "verified"


@pytest.mark.asyncio
async def test_list_citations_empty_returns_empty_list(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test that a completed research job with zero citations returns an empty list cleanly."""
    user = await create_user_helper(email="citations_empty@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = models.ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=str(uuid.uuid4()),
        topic="Emergent Phenomena",
        engine_type="storm",
        status="completed",
    )
    db_session.add(job)
    await db_session.commit()

    resp = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/citations",
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) == 0


@pytest.mark.asyncio
async def test_list_citations_cross_workspace_forbidden(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test cross-workspace isolation: user cannot access citations belonging to another workspace."""
    user_a = await create_user_helper(email="user_a_citations@example.com")
    ws_a, proj_a = await create_workspace_and_project_helper(user_a)

    user_b = await create_user_helper(email="user_b_citations@example.com")
    ws_b, proj_b = await create_workspace_and_project_helper(user_b)
    headers_b = await auth_headers_helper(user_b)

    # Job belongs to Workspace A
    job_a = models.ResearchJob(
        workspace_id=ws_a.id,
        project_id=proj_a.id,
        created_by_user_id=user_a.id,
        idempotency_key=str(uuid.uuid4()),
        topic="Confidential Workspace A Topic",
        engine_type="storm",
        status="completed",
    )
    db_session.add(job_a)
    await db_session.flush()

    cit = models.Citation(
        workspace_id=ws_a.id,
        research_job_id=job_a.id,
        citation_index=1,
        title="Workspace A Internal Citation",
        url="https://internal.example.com",
        snippet="Confidential data",
        verification_status="verified",
    )
    db_session.add(cit)
    await db_session.commit()

    # User B attempts to access Workspace A's citations
    resp = await client.get(
        f"/api/v1/workspaces/{ws_a.id}/research/{job_a.id}/citations",
        headers=headers_b,
    )
    # User B is not a member of Workspace A -> 403 Forbidden
    assert resp.status_code == 403
    assert "access denied" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_list_citations_cross_job_isolation(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test that citations from Job A do not leak into queries for Job B within the same workspace."""
    user = await create_user_helper(email="citations_isolation@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job_1 = models.ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=str(uuid.uuid4()),
        topic="Topic 1",
        engine_type="storm",
        status="completed",
    )
    job_2 = models.ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=str(uuid.uuid4()),
        topic="Topic 2",
        engine_type="storm",
        status="completed",
    )
    db_session.add_all([job_1, job_2])
    await db_session.flush()

    c_job1_1 = models.Citation(
        workspace_id=ws.id,
        research_job_id=job_1.id,
        citation_index=1,
        title="Job 1 Citation 1",
        url="https://job1.com/1",
        snippet="Snippet 1-1",
    )
    c_job1_2 = models.Citation(
        workspace_id=ws.id,
        research_job_id=job_1.id,
        citation_index=2,
        title="Job 1 Citation 2",
        url="https://job1.com/2",
        snippet="Snippet 1-2",
    )
    c_job2_1 = models.Citation(
        workspace_id=ws.id,
        research_job_id=job_2.id,
        citation_index=1,
        title="Job 2 Citation 1",
        url="https://job2.com/1",
        snippet="Snippet 2-1",
    )
    db_session.add_all([c_job1_1, c_job1_2, c_job2_1])
    await db_session.commit()

    # Query Job 1 -> exactly 2 citations
    resp1 = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job_1.id}/citations",
        headers=headers,
    )
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert len(data1) == 2
    assert {c["title"] for c in data1} == {"Job 1 Citation 1", "Job 1 Citation 2"}

    # Query Job 2 -> exactly 1 citation
    resp2 = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job_2.id}/citations",
        headers=headers,
    )
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert len(data2) == 1
    assert data2[0]["title"] == "Job 2 Citation 1"


@pytest.mark.asyncio
async def test_list_citations_unauthenticated_rejected(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Test that requests lacking valid authentication headers are rejected with 401."""
    user = await create_user_helper(email="citations_unauth@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    resp = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{uuid.uuid4()}/citations",
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_list_citations_nonexistent_job_returns_404(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test that requesting citations for a nonexistent job in a valid workspace returns 404."""
    user = await create_user_helper(email="citations_404@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    fake_job_id = uuid.uuid4()
    resp = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{fake_job_id}/citations",
        headers=headers,
    )
    assert resp.status_code == 404
    assert f"'{fake_job_id}' not found" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_list_citations_job_workspace_mismatch_returns_404(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test that requesting a job with a mismatched workspace ID returns 404."""
    user = await create_user_helper(email="citations_mismatch@example.com")
    ws1, proj1 = await create_workspace_and_project_helper(user)
    ws2, proj2 = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # Job is created in workspace 1
    job = models.ResearchJob(
        workspace_id=ws1.id,
        project_id=proj1.id,
        created_by_user_id=user.id,
        idempotency_key=str(uuid.uuid4()),
        topic="Job in WS 1",
        engine_type="storm",
        status="completed",
    )
    db_session.add(job)
    await db_session.commit()

    # User is member of workspace 2, but passes job from workspace 1
    resp = await client.get(
        f"/api/v1/workspaces/{ws2.id}/research/{job.id}/citations",
        headers=headers,
    )
    assert resp.status_code == 404
    assert f"'{job.id}' not found in workspace" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_list_citations_pagination(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Test pagination skip and limit parameters on citations endpoint."""
    user = await create_user_helper(email="citations_page@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = models.ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=str(uuid.uuid4()),
        topic="Paginated Citations Topic",
        engine_type="storm",
        status="completed",
    )
    db_session.add(job)
    await db_session.flush()

    for idx in range(1, 6):
        c = models.Citation(
            workspace_id=ws.id,
            research_job_id=job.id,
            citation_index=idx,
            title=f"Source {idx}",
            url=f"https://source{idx}.org",
            snippet=f"Snippet for source {idx}",
        )
        db_session.add(c)
    await db_session.commit()

    # Query with skip=1 and limit=2 -> should return sources 2 and 3
    resp = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/citations?skip=1&limit=2",
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 2
    assert [c["citation_index"] for c in data] == [2, 3]


@pytest.mark.asyncio
async def test_local_document_citations_persisted_with_provenance_and_upsert(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify local-document citations (url=None) persist, upsert idempotently, and return via API."""
    from app.worker.tasks import _persist_job_citations_upsert

    user = await create_user_helper(email="citations_local@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    job = models.ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=user.id,
        idempotency_key=str(uuid.uuid4()),
        topic="PostgreSQL vs MySQL Local Vault Citations",
        engine_type="native",
        status="completed",
    )
    db_session.add(job)
    await db_session.flush()

    doc_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    refs = [
        {
            "citation_index": 1,
            "source_type": "local_document",
            "title": "PostgreSQL 19 Manual / postgresql-19-A4.pdf",
            "url": None,
            "document_id": str(doc_id),
            "chunk_id": str(chunk_id),
            "page": 538,
            "snippet": "PostgreSQL implements MVCC snapshot isolation.",
            "verification_status": "evidence_linked",
        },
        {
            "citation_index": 2,
            "source_type": "local_document",
            "title": "PostgreSQL 19 Manual / postgresql-19-A4.pdf",
            "url": None,
            "document_id": str(doc_id),
            "chunk_id": str(chunk_id),
            "page": 538,
            "snippet": "Same chunk cited again under a distinct citation index.",
            "verification_status": "evidence_linked",
        },
        {
            "citation_index": 3,
            "source_type": "web",
            "title": "Official Reference",
            "url": "https://example.org/docs",
            "document_id": None,
            "chunk_id": None,
            "page": None,
            "snippet": "Web reference snippet.",
            "verification_status": "evidence_linked",
        },
    ]

    inserted = await _persist_job_citations_upsert(
        session=db_session,
        workspace_id=ws.id,
        job_id=job.id,
        references=refs,
        engine_type_str="native",
    )
    assert inserted == 3

    # Repeat upsert with updated title/page to confirm conflict-safe idempotency
    refs[0]["page"] = 539
    await _persist_job_citations_upsert(
        session=db_session,
        workspace_id=ws.id,
        job_id=job.id,
        references=refs,
        engine_type_str="native",
    )
    await db_session.commit()

    resp = await client.get(
        f"/api/v1/workspaces/{ws.id}/research/{job.id}/citations",
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 3
    assert [c["citation_index"] for c in data] == [1, 2, 3]
    assert data[0]["source_type"] == "local_document"
    assert data[0]["url"] is None
    assert data[0]["document_id"] == str(doc_id)
    assert data[0]["chunk_id"] == str(chunk_id)
    assert data[0]["page"] == 539
    assert data[1]["source_type"] == "local_document"
    assert data[1]["chunk_id"] == str(chunk_id)
    assert data[2]["source_type"] == "web"
    assert data[2]["url"] == "https://example.org/docs"
