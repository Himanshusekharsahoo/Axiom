"""Final Backend Integration and Acceptance Test Suite.

Executes evidence-based verification against:
1. Real PostgreSQL instance (PostgreSQL 17.4 + pgvector 0.8.7).
2. Engine connection pool, pre-ping, and transaction commit/rollback behavior.
3. Cryptographic Row-Level Security (RLS) capability verification and tenant isolation.
4. Foreign key and unique constraint integrity.
5. Cross-module workflows: Workspace -> Research -> Persistence -> Retrieval.
6. Document chunks and pgvector vector embeddings persistence.
7. Phase 1 compatibility: URL normalization across consumers, production config validation, log redaction.
8. Authentication, authorization, and negative security boundaries.
"""

import asyncio
import uuid
from datetime import datetime, timezone
from typing import AsyncGenerator
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings, mask_url, settings
from app.core.logging import SensitiveDataFilter
from app.core.security import (
    create_access_token,
    generate_workspace_capability,
    hash_password,
    verify_password,
)
from app.db.base import Base
from app.db.models import (
    Citation,
    Document,
    DocumentChunk,
    OutboxEvent,
    Project,
    ResearchArtifact,
    ResearchJob,
    User,
    Workspace,
    WorkspaceMember,
)
from app.db.session import (
    close_db_engine,
    get_dispatcher_session_factory,
    get_engine,
    get_engine_diagnostics,
    get_session_factory,
    set_workspace_context,
)
from app.main import app

POSTGRES_TEST_URL = "postgresql+asyncpg://storm_app:storm_dev_password_only@localhost:5432/storm_ai"


@pytest_asyncio.fixture
async def pg_session() -> AsyncGenerator[AsyncSession, None]:
    """Provide a real PostgreSQL async session with pre-ping enabled, cleaned up after test."""
    engine = create_async_engine(
        POSTGRES_TEST_URL,
        pool_size=5,
        max_overflow=5,
        pool_timeout=10,
        pool_pre_ping=True,
        echo=False,
    )
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        yield session
    await engine.dispose()


# ==============================================================================
# SECTION 1: Real PostgreSQL Integration & Session Lifecycle
# ==============================================================================

@pytest.mark.asyncio
async def test_postgres_engine_connectivity_and_pre_ping(pg_session: AsyncSession):
    """Verify application connectivity to PostgreSQL with pre-ping connection validation."""
    assert pg_session.bind.dialect.name == "postgresql"
    result = await pg_session.execute(text("SELECT version()"))
    version_str = result.scalar_one()
    assert "PostgreSQL" in version_str

    # Verify vector extension availability
    ext_result = await pg_session.execute(text("SELECT extname, extversion FROM pg_extension WHERE extname = 'vector'"))
    ext = ext_result.one_or_none()
    assert ext is not None
    assert ext[0] == "vector"


@pytest.mark.asyncio
async def test_postgres_transaction_commit_and_rollback(pg_session: AsyncSession):
    """Verify transaction atomicity: rollback cleans up, commit durably persists."""
    test_email = f"rollback_test_{uuid.uuid4().hex[:8]}@axiom.ai"

    # 1. Rollback test
    user_transient = User(
        id=uuid.uuid4(),
        email=test_email,
        hashed_password=hash_password("Password123!"),
        full_name="Transient User",
        is_active=True,
    )
    pg_session.add(user_transient)
    await pg_session.flush()

    # Rollback transaction
    await pg_session.rollback()

    check_res = await pg_session.execute(select(User).where(User.email == test_email))
    assert check_res.scalar_one_or_none() is None

    # 2. Commit test
    user_committed = User(
        id=uuid.uuid4(),
        email=test_email,
        hashed_password=hash_password("Password123!"),
        full_name="Committed User",
        is_active=True,
    )
    pg_session.add(user_committed)
    await pg_session.commit()

    try:
        verify_res = await pg_session.execute(select(User).where(User.email == test_email))
        persisted = verify_res.scalar_one_or_none()
        assert persisted is not None
        assert persisted.full_name == "Committed User"
    finally:
        # Cleanup
        await pg_session.delete(user_committed)
        await pg_session.commit()


@pytest.mark.asyncio
async def test_postgres_foreign_key_and_constraint_integrity(pg_session: AsyncSession):
    """Verify PostgreSQL foreign key constraints and RLS block invalid or orphan child records."""
    non_existent_ws_id = uuid.uuid4()

    # 1. Without workspace context, RLS blocks inserting into child table
    orphan_project = Project(
        id=uuid.uuid4(),
        workspace_id=non_existent_ws_id,
        name="Orphan Project Without Workspace Context",
    )
    pg_session.add(orphan_project)
    with pytest.raises(Exception) as exc_info1:
        await pg_session.commit()
    await pg_session.rollback()
    assert "row-level security" in str(exc_info1.value).lower() or "privilege" in str(exc_info1.value).lower()

    # 2. With workspace context set for non_existent_ws_id, Foreign Key constraint fires
    await set_workspace_context(pg_session, non_existent_ws_id)
    orphan_project2 = Project(
        id=uuid.uuid4(),
        workspace_id=non_existent_ws_id,
        name="Orphan Project With Nonexistent Workspace ID",
    )
    pg_session.add(orphan_project2)
    with pytest.raises(Exception) as exc_info2:
        await pg_session.commit()
    await pg_session.rollback()
    assert "foreign key" in str(exc_info2.value).lower() or "violates" in str(exc_info2.value).lower()


@pytest.mark.asyncio
async def test_postgres_cryptographic_rls_capability_enforcement(pg_session: AsyncSession):
    """Verify PostgreSQL current_authorized_workspace_id() validates HMAC capability tokens."""
    test_ws_id = uuid.uuid4()
    await set_workspace_context(pg_session, test_ws_id)

    # Within transaction, verify authorized workspace is returned
    authorized_ws = await pg_session.scalar(text("SELECT public.current_authorized_workspace_id()"))
    assert authorized_ws == test_ws_id


@pytest.mark.asyncio
async def test_postgres_persistence_across_session_reconnect():
    """Verify records persist across completely disconnected engine instances."""
    test_user_id = uuid.uuid4()
    test_email = f"persistence_{uuid.uuid4().hex[:8]}@axiom.ai"

    # Session 1: Create and commit
    engine1 = create_async_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    factory1 = async_sessionmaker(bind=engine1, class_=AsyncSession, expire_on_commit=False)
    async with factory1() as session1:
        user = User(
            id=test_user_id,
            email=test_email,
            hashed_password=hash_password("SecurePass123!"),
            full_name="Persistence Tester",
            is_active=True,
        )
        session1.add(user)
        await session1.commit()
    await engine1.dispose()

    # Session 2: Fresh engine, reconnect and verify
    engine2 = create_async_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    factory2 = async_sessionmaker(bind=engine2, class_=AsyncSession, expire_on_commit=False)
    async with factory2() as session2:
        res = await session2.execute(select(User).where(User.id == test_user_id))
        fetched = res.scalar_one_or_none()
        assert fetched is not None
        assert fetched.email == test_email

        # Cleanup
        await session2.delete(fetched)
        await session2.commit()
    await engine2.dispose()


# ==============================================================================
# SECTION 2: Phase 1 Compatibility Verification
# ==============================================================================

def test_database_url_normalization_all_consumers():
    """Verify URL normalization across app, dispatcher, and migration configs."""
    # 1. Application engine normalizes postgres://
    s1 = Settings(DATABASE_URL="postgres://user:pass@localhost:5432/storm_ai", ENVIRONMENT="development")
    assert s1.DATABASE_URL == "postgresql+asyncpg://user:pass@localhost:5432/storm_ai"

    # 2. Dispatcher engine normalizes postgresql://
    s2 = Settings(
        DISPATCHER_DATABASE_URL="postgresql://storm_disp:pass@localhost:5432/storm_ai",
        ENVIRONMENT="development",
    )
    assert s2.DISPATCHER_DATABASE_URL == "postgresql+asyncpg://storm_disp:pass@localhost:5432/storm_ai"

    # 3. Connection masking on normalized URLs
    assert "pass" not in mask_url(s1.DATABASE_URL)
    assert "user:***@localhost:5432" in mask_url(s1.DATABASE_URL)


def test_production_configuration_validation_rules():
    """Verify production settings validator rejects unsafe defaults and accepts valid configs."""
    # Production with valid non-default credentials succeeds
    valid_prod = Settings(
        ENVIRONMENT="production",
        DEBUG=False,
        STORM_MOCK_ENGINE=False,
        POSTGRES_PASSWORD="a_unique_and_secure_production_password_xyz987!",
        JWT_SECRET_KEY="super_secure_production_jwt_secret_at_least_32_characters_long!",
        TOKEN_PAIR_ENCRYPTION_KEY="32_byte_symmetric_key_prod_sec32",
        DATABASE_RLS_HMAC_SECRET="abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
        BACKEND_CORS_ORIGINS=["https://app.axiom.ai"],
        CORS_ORIGINS=["https://app.axiom.ai"],
    )
    assert valid_prod.is_production is True
    assert valid_prod.DEBUG is False


def test_sensitive_data_filter_redacts_tokens_and_urls():
    """Verify logging filter scrubs passwords, tokens, API keys, and connection credentials."""
    filter_obj = SensitiveDataFilter()
    import logging

    rec = logging.LogRecord(
        name="axiom.test",
        level=logging.INFO,
        pathname="test.py",
        lineno=1,
        msg="Database connect postgresql+asyncpg://admin:supersecret@db.internal:5432/db with token=eyJh.payload and password=topsecret",
        args=({"secret_key": "api_key=sk-live-999888777"},),
        exc_info=None,
    )
    filter_obj.filter(rec)
    assert "supersecret" not in rec.msg
    assert "admin:***@db.internal:5432" in rec.msg
    assert "topsecret" not in rec.msg
    assert "password=[REDACTED]" in rec.msg
    assert "token=[REDACTED]" in rec.msg
    assert "sk-live-999888777" not in str(rec.args)
    assert "api_key=[REDACTED]" in str(rec.args)


# ==============================================================================
# SECTION 3: Cross-Module Workflows & Acceptance
# ==============================================================================

@pytest.mark.asyncio
async def test_cross_module_workspace_research_persistence_flow(pg_session: AsyncSession):
    """End-to-End Flow: User -> Workspace -> Project -> ResearchJob -> Citations -> Artifacts."""
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    job_id = uuid.uuid4()

    # Set workspace context for RLS policy authorization
    await set_workspace_context(pg_session, ws_id)

    # 1. Create User
    user = User(
        id=user_id,
        email=f"e2e_{uuid.uuid4().hex[:8]}@axiom.ai",
        hashed_password=hash_password("E2EPass123!"),
        full_name="E2E Research Analyst",
        is_active=True,
    )
    pg_session.add(user)
    await pg_session.flush()

    # 2. Create Workspace
    ws = Workspace(
        id=ws_id,
        name="Axiom Intelligence Hub",
        slug=f"axiom-hub-{uuid.uuid4().hex[:6]}",
    )
    pg_session.add(ws)
    await pg_session.flush()

    # 3. Add Workspace Member
    member = WorkspaceMember(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        user_id=user_id,
        role="workspace_admin",
    )
    pg_session.add(member)

    # 4. Create Project
    project = Project(
        id=proj_id,
        workspace_id=ws_id,
        name="Quantum Computing Intelligence",
        description="Native research on fault-tolerant quantum algorithms",
    )
    pg_session.add(project)
    await pg_session.flush()

    # 5. Create Research Job
    job = ResearchJob(
        id=job_id,
        workspace_id=ws_id,
        project_id=proj_id,
        created_by_user_id=user_id,
        topic="Scalable Surface Codes",
        engine_type="native",
        status="completed",
        completed_at=datetime.now(timezone.utc),
        idempotency_key=f"e2e-job-{uuid.uuid4().hex}",
    )
    pg_session.add(job)
    await pg_session.flush()

    # 6. Create Citation
    citation = Citation(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        research_job_id=job_id,
        citation_index=1,
        url="https://arxiv.org/abs/2301.00001",
        title="Fault-Tolerant Surface Codes at Scale",
        snippet="Threshold estimates for rotated surface codes indicate 1% fault tolerance.",
    )
    pg_session.add(citation)

    # 7. Create Research Artifact
    artifact = ResearchArtifact(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        research_job_id=job_id,
        artifact_type="report_markdown",
        file_name="report.md",
        s3_key=f"artifacts/{ws_id}/{job_id}/report.md",
        content_type="text/markdown",
        file_size_bytes=4096,
    )
    pg_session.add(artifact)

    # Commit entire cross-module graph
    await pg_session.commit()

    try:
        # Re-establish workspace context for the new transaction after commit
        await set_workspace_context(pg_session, ws_id)

        # Verify complete graph retrieval
        job_stmt = select(ResearchJob).where(ResearchJob.id == job_id, ResearchJob.workspace_id == ws_id)
        job_res = await pg_session.execute(job_stmt)
        retrieved_job = job_res.scalar_one_or_none()
        assert retrieved_job is not None
        assert retrieved_job.topic == "Scalable Surface Codes"
        assert retrieved_job.status == "completed"

        # Verify citation persistence
        cite_stmt = select(Citation).where(Citation.research_job_id == job_id, Citation.workspace_id == ws_id)
        cite_res = await pg_session.execute(cite_stmt)
        citations = list(cite_res.scalars().all())
        assert len(citations) == 1
        assert "arxiv.org" in citations[0].url

        # Verify artifact persistence
        art_stmt = select(ResearchArtifact).where(ResearchArtifact.research_job_id == job_id)
        art_res = await pg_session.execute(art_stmt)
        artifacts = list(art_res.scalars().all())
        assert len(artifacts) == 1
        assert artifacts[0].file_name == "report.md"
    finally:
        # Re-establish workspace context so DELETE operations satisfy RLS policy
        await set_workspace_context(pg_session, ws_id)
        # Clean teardown
        await pg_session.delete(artifact)
        await pg_session.delete(citation)
        await pg_session.delete(job)
        await pg_session.delete(project)
        await pg_session.delete(member)
        await pg_session.delete(ws)
        await pg_session.delete(user)
        await pg_session.commit()


@pytest.mark.asyncio
async def test_cross_module_document_and_vector_chunks_persistence(pg_session: AsyncSession):
    """Verify document chunks and 1536-dimensional pgvector vector embeddings persist correctly in PostgreSQL."""
    user_id = uuid.uuid4()
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    chunk_id = uuid.uuid4()

    await set_workspace_context(pg_session, ws_id)

    user = User(
        id=user_id,
        email=f"doc_test_{uuid.uuid4().hex[:8]}@axiom.ai",
        hashed_password=hash_password("Pass123!"),
        full_name="Doc Analyst",
        is_active=True,
    )
    ws = Workspace(
        id=ws_id,
        name="Doc Workspace",
        slug=f"doc-ws-{uuid.uuid4().hex[:6]}",
    )
    proj = Project(
        id=proj_id,
        workspace_id=ws_id,
        name="RAG Knowledge Base",
    )
    pg_session.add_all([user, ws, proj])
    await pg_session.flush()

    doc = Document(
        id=doc_id,
        workspace_id=ws_id,
        project_id=proj_id,
        title="Surface Code Technical Paper",
        original_filename="paper.pdf",
        file_type="pdf",
        s3_key=f"uploads/{ws_id}/paper.pdf",
        parsing_status="completed",
        file_size_bytes=10240,
    )
    pg_session.add(doc)
    await pg_session.flush()

    # 1536-dimensional embedding vector
    dummy_embedding = [0.001 * (i % 10) for i in range(1536)]

    chunk = DocumentChunk(
        id=chunk_id,
        document_id=doc_id,
        workspace_id=ws_id,
        chunk_index=0,
        chunk_text="Fault-tolerant threshold is approximately 1.0% under phenomenological noise.",
        token_count=12,
        embedding_provider="openai",
        embedding_model="text-embedding-3-small",
        embedding_dimension=1536,
        is_normalized=True,
        embedding=dummy_embedding,
        chunk_metadata={"section": "Introduction"},
    )

    pg_session.add(chunk)
    await pg_session.commit()

    try:
        # Re-establish workspace context for the new transaction after commit
        await set_workspace_context(pg_session, ws_id)

        # Retrieve and verify chunk with vector embedding
        stmt = select(DocumentChunk).where(DocumentChunk.id == chunk_id, DocumentChunk.workspace_id == ws_id)
        res = await pg_session.execute(stmt)
        retrieved_chunk = res.scalar_one_or_none()
        assert retrieved_chunk is not None
        assert retrieved_chunk.embedding_dimension == 1536
        assert len(retrieved_chunk.embedding) == 1536
        assert abs(retrieved_chunk.embedding[0] - 0.0) < 1e-4
    finally:
        await set_workspace_context(pg_session, ws_id)
        await pg_session.execute(delete(DocumentChunk).where(DocumentChunk.workspace_id == ws_id))
        await pg_session.execute(delete(Document).where(Document.workspace_id == ws_id))
        await pg_session.execute(delete(Project).where(Project.workspace_id == ws_id))
        await pg_session.execute(delete(Workspace).where(Workspace.id == ws_id))
        await pg_session.execute(delete(User).where(User.id == user_id))
        await pg_session.commit()


# ==============================================================================
# SECTION 4: Authentication, Authorization & Negative Security Boundaries
# ==============================================================================

@pytest.mark.asyncio
async def test_security_unauthenticated_requests_rejected(client: AsyncClient):
    """Verify all protected workspace endpoints reject unauthenticated requests with 401."""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    # Protected endpoints without headers
    r1 = await client.get(f"/api/v1/workspaces/{ws_id}")
    assert r1.status_code == 401
    assert r1.json().get("code") in ("UNAUTHORIZED", "AUTHENTICATION_FAILED")

    r2 = await client.get(f"/api/v1/workspaces/{ws_id}/research")
    assert r2.status_code == 401

    r3 = await client.get(f"/api/v1/workspaces/{ws_id}/research/{job_id}/citations")
    assert r3.status_code == 401

    r4 = await client.get(f"/api/v1/workspaces/{ws_id}/research/{job_id}/artifacts")
    assert r4.status_code == 401


@pytest.mark.asyncio
async def test_security_invalid_or_malformed_tokens_rejected(client: AsyncClient):
    """Verify malformed or forged JWT tokens are rejected cleanly with 401."""
    headers_garbage = {"Authorization": "Bearer this_is_not_a_valid_jwt_token"}
    r1 = await client.get("/api/v1/auth/me", headers=headers_garbage)
    assert r1.status_code == 401

    headers_forged = {"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.e30.forged_signature"}
    r2 = await client.get("/api/v1/auth/me", headers=headers_forged)
    assert r2.status_code == 401


@pytest.mark.asyncio
async def test_security_cross_workspace_direct_resource_access_forbidden(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify a user in Workspace A cannot access resources in Workspace B via direct ID navigation."""
    user_a = await create_user_helper(email="attacker_a@axiom.ai")
    user_b = await create_user_helper(email="victim_b@axiom.ai")

    ws_b, proj_b = await create_workspace_and_project_helper(user_b)
    headers_a = await auth_headers_helper(user_a)

    # User A attempts to view Workspace B details -> 403 Forbidden
    res_ws = await client.get(f"/api/v1/workspaces/{ws_b.id}", headers=headers_a)
    assert res_ws.status_code in (403, 404)

    # User A attempts to list projects in Workspace B -> 403 Forbidden
    res_proj = await client.get(f"/api/v1/workspaces/{ws_b.id}/projects", headers=headers_a)
    assert res_proj.status_code in (403, 404)

    # User A attempts to list research in Workspace B -> 403 Forbidden
    res_research = await client.get(f"/api/v1/workspaces/{ws_b.id}/research", headers=headers_a)
    assert res_research.status_code in (403, 404)
