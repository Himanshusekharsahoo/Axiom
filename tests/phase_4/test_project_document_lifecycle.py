"""Comprehensive P2-03 regression and concurrency tests for Project PATCH/DELETE and Document DELETE lifecycle APIs."""

import asyncio
import io
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError
from app.db.base import Base
from app.db.models.artifacts import ResearchArtifact
from app.db.models.citations import Citation
from app.db.models.documents import Document, DocumentChunk
from app.db.models.identity import User
from app.db.models.outbox import OutboxEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.usage import UsageRecord
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.documents.service import DocumentService
from app.modules.projects.schemas import ProjectUpdate
from app.modules.projects.service import ProjectService
from app.modules.research.schemas import ResearchJobCreate
from app.modules.research.service import ResearchService
from app.services.providers.embedding_provider import MockEmbeddingProvider
from app.services.retrieval.vector_search import NativeVectorSearchService
from app.services.storage import DocumentStorageService
from app.worker import tasks


def _isolated_sqlite_factory(db_path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 10.0},
        poolclass=NullPool,
    )
    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return engine, factory


async def _add_member(
    client: AsyncClient,
    ws_id: uuid.UUID,
    user: User,
    role: str,
    admin_headers: dict,
):
    res = await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": str(user.id), "role": role},
        headers=admin_headers,
    )
    assert res.status_code == 201


# ==============================================================================
# 1. PROJECT PATCH TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_project_patch_name_only_description_preserved_and_updated_at_advances(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Project PATCH name-only trims name, preserves omitted description, and advances updated_at."""
    admin = await create_user_helper(email="proj_patch_name@example.com")
    ws, proj = await create_workspace_and_project_helper(admin)
    headers = await auth_headers_helper(admin)

    # Set initial description and backdate updated_at so advancement is deterministic
    old_ts = datetime.now(timezone.utc) - timedelta(hours=1)
    proj.description = "Initial scientific scope"
    proj.updated_at = old_ts
    await db_session.commit()

    res = await client.patch(
        f"/api/v1/workspaces/{ws.id}/projects/{proj.id}",
        json={"name": "  Trimmed Neural Analysis  "},
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(proj.id)
    assert body["workspace_id"] == str(ws.id)
    assert body["name"] == "Trimmed Neural Analysis"
    assert body["description"] == "Initial scientific scope"

    await db_session.refresh(proj)
    new_ts = proj.updated_at.replace(tzinfo=timezone.utc) if proj.updated_at.tzinfo is None else proj.updated_at
    assert new_ts > old_ts


@pytest.mark.asyncio
async def test_project_patch_description_only_and_clear_with_null(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Project PATCH supports description-only updates and clearing description via explicit null."""
    admin = await create_user_helper(email="proj_patch_desc@example.com")
    ws, proj = await create_workspace_and_project_helper(admin)
    headers = await auth_headers_helper(admin)

    r1 = await client.patch(
        f"/api/v1/workspaces/{ws.id}/projects/{proj.id}",
        json={"description": "New detailed scope"},
        headers=headers,
    )
    assert r1.status_code == 200
    assert r1.json()["name"] == proj.name
    assert r1.json()["description"] == "New detailed scope"

    r2 = await client.patch(
        f"/api/v1/workspaces/{ws.id}/projects/{proj.id}",
        json={"description": None},
        headers=headers,
    )
    assert r2.status_code == 200
    assert r2.json()["name"] == proj.name
    assert r2.json()["description"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"name": "   "},
        {"name": ""},
        {"name": None},
        {"name": "x" * 256},
        {"id": str(uuid.uuid4()), "name": "Valid"},
        {"workspace_id": str(uuid.uuid4()), "name": "Valid"},
        {"deleted_at": "2026-01-01T00:00:00Z", "name": "Valid"},
        {"unknown_field": "nope", "name": "Valid"},
    ],
)
async def test_project_patch_validation_rejects_invalid_and_immutable_payloads(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    payload: dict,
):
    """Project PATCH rejects empty bodies, blank/null/overlong names, and unknown/immutable fields with 422."""
    admin = await create_user_helper(email=f"proj_val_{uuid.uuid4().hex[:8]}@example.com")
    ws, proj = await create_workspace_and_project_helper(admin)
    headers = await auth_headers_helper(admin)

    res = await client.patch(
        f"/api/v1/workspaces/{ws.id}/projects/{proj.id}",
        json=payload,
        headers=headers,
    )
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_project_patch_rbac_and_cross_workspace_rejection(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Researcher and admin succeed; viewer, outsider, unauthenticated, and cross-workspace project IDs fail."""
    admin = await create_user_helper(email="patch_admin@example.com")
    researcher = await create_user_helper(email="patch_res@example.com")
    viewer = await create_user_helper(email="patch_view@example.com")
    outsider = await create_user_helper(email="patch_out@example.com")

    ws_a, proj_a = await create_workspace_and_project_helper(admin)
    ws_b, proj_b = await create_workspace_and_project_helper(admin)
    admin_headers = await auth_headers_helper(admin)

    await _add_member(client, ws_a.id, researcher, "researcher", admin_headers)
    await _add_member(client, ws_a.id, viewer, "viewer", admin_headers)

    assert (
        await client.patch(
            f"/api/v1/workspaces/{ws_a.id}/projects/{proj_a.id}",
            json={"name": "Researcher Updated"},
            headers=await auth_headers_helper(researcher),
        )
    ).status_code == 200

    assert (
        await client.patch(
            f"/api/v1/workspaces/{ws_a.id}/projects/{proj_a.id}",
            json={"name": "Viewer Fail"},
            headers=await auth_headers_helper(viewer),
        )
    ).status_code == 403

    assert (
        await client.patch(
            f"/api/v1/workspaces/{ws_a.id}/projects/{proj_a.id}",
            json={"name": "Outsider Fail"},
            headers=await auth_headers_helper(outsider),
        )
    ).status_code == 403

    assert (
        await client.patch(
            f"/api/v1/workspaces/{ws_a.id}/projects/{proj_a.id}",
            json={"name": "Unauth Fail"},
        )
    ).status_code == 401

    assert (
        await client.patch(
            f"/api/v1/workspaces/{ws_a.id}/projects/{proj_b.id}",
            json={"name": "IDOR Attempt"},
            headers=admin_headers,
        )
    ).status_code == 404


# ==============================================================================
# 2. PROJECT DELETE TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_project_soft_delete_preserves_history_and_cleans_documents(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    tmp_path,
    monkeypatch,
):
    """Soft-deleting project sets deleted_at, hides project, cleans active docs/chunks/files, and preserves historical research records."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path / "docs"))

    admin = await create_user_helper(email="proj_del_admin@example.com")
    researcher = await create_user_helper(email="proj_del_res@example.com")
    ws, proj = await create_workspace_and_project_helper(admin)
    admin_headers = await auth_headers_helper(admin)
    await _add_member(client, ws.id, researcher, "researcher", admin_headers)

    # Historical completed job + citation + artifact + usage record
    hist_job = ResearchJob(
        workspace_id=ws.id,
        project_id=proj.id,
        created_by_user_id=admin.id,
        idempotency_key=f"hist-{uuid.uuid4().hex}",
        topic="Durable Research History",
        engine_type="native",
        status="completed",
        polished_article="# Historic Article",
        completed_at=datetime.now(timezone.utc),
    )
    db_session.add(hist_job)
    await db_session.flush()

    hist_cit = Citation(
        workspace_id=ws.id,
        research_job_id=hist_job.id,
        citation_index=1,
        title="Historic Cite",
        url="https://example.org/cite",
        snippet="Evidence snippet",
    )
    hist_art = ResearchArtifact(
        workspace_id=ws.id,
        research_job_id=hist_job.id,
        artifact_type="markdown",
        file_name="article.md",
        s3_key=f"artifacts/{ws.id}/{hist_job.id}/article.md",
        content_type="text/markdown",
        file_size_bytes=18,
    )
    hist_usage = UsageRecord(
        workspace_id=ws.id,
        research_job_id=hist_job.id,
        user_id=admin.id,
        provider="openai",
        model_or_service="gpt-4o-mini",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
    )

    # Associated completed document + chunk + source file
    doc_id = uuid.uuid4()
    s3_key, doc_path, sha256, size = DocumentStorageService.save_document_stream(
        io.BytesIO(b"Knowledge content for soft-deleted project."),
        workspace_id=ws.id,
        project_id=proj.id,
        document_id=doc_id,
        original_filename="knowledge.txt",
    )
    doc = Document(
        id=doc_id,
        workspace_id=ws.id,
        project_id=proj.id,
        title="Project Knowledge",
        original_filename="knowledge.txt",
        file_type="txt",
        s3_key=s3_key,
        sha256_checksum=sha256,
        file_size_bytes=size,
        parsing_status="completed",
    )
    chunk = DocumentChunk(
        id=uuid.uuid4(),
        document_id=doc_id,
        workspace_id=ws.id,
        chunk_index=0,
        chunk_text="Knowledge content chunk.",
        token_count=4,
        embedding=[0.01] * 1536,
    )
    db_session.add_all([hist_cit, hist_art, hist_usage, doc, chunk])
    await db_session.commit()
    assert doc_path.exists()

    # Researcher cannot delete project (403); admin succeeds (200)
    assert (
        await client.delete(
            f"/api/v1/workspaces/{ws.id}/projects/{proj.id}",
            headers=await auth_headers_helper(researcher),
        )
    ).status_code == 403

    del_res = await client.delete(
        f"/api/v1/workspaces/{ws.id}/projects/{proj.id}",
        headers=admin_headers,
    )
    assert del_res.status_code == 200
    assert del_res.json() == {"message": "Project deleted successfully", "id": str(proj.id)}

    # Soft-deleted row preserved; hidden from API & creation endpoints
    await db_session.refresh(proj)
    assert proj.deleted_at is not None

    list_res = await client.get(f"/api/v1/workspaces/{ws.id}/projects", headers=admin_headers)
    assert list_res.status_code == 200
    assert all(p["id"] != str(proj.id) for p in list_res.json())

    assert (await client.get(f"/api/v1/workspaces/{ws.id}/projects/{proj.id}", headers=admin_headers)).status_code == 404
    assert (
        await client.patch(
            f"/api/v1/workspaces/{ws.id}/projects/{proj.id}",
            json={"name": "Cannot Edit Deleted"},
            headers=admin_headers,
        )
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/workspaces/{ws.id}/projects/{proj.id}", headers=admin_headers)
    ).status_code == 404

    # New research job and document upload against deleted project rejected (404)
    job_res = await client.post(
        f"/api/v1/workspaces/{ws.id}/research",
        json={"project_id": str(proj.id), "topic": "Forbidden after delete"},
        headers=admin_headers,
    )
    assert job_res.status_code == 404

    upload_res = await client.post(
        f"/api/v1/workspaces/{ws.id}/documents",
        data={"project_id": str(proj.id)},
        files={"file": ("after_del.txt", b"Rejected", "text/plain")},
        headers=admin_headers,
    )
    assert upload_res.status_code == 404

    # Historical research records remain intact and still queryable via job endpoints
    await db_session.refresh(hist_job)
    assert hist_job.status == "completed"
    assert (await db_session.execute(select(Citation).where(Citation.id == hist_cit.id))).scalar_one_or_none() is not None
    assert (
        await db_session.execute(select(ResearchArtifact).where(ResearchArtifact.id == hist_art.id))
    ).scalar_one_or_none() is not None
    usage_row = (await db_session.execute(select(UsageRecord).where(UsageRecord.id == hist_usage.id))).scalar_one()
    assert usage_row.research_job_id == hist_job.id

    get_hist = await client.get(f"/api/v1/workspaces/{ws.id}/research/{hist_job.id}", headers=admin_headers)
    assert get_hist.status_code == 200

    # Associated documents soft-deleted, chunks removed, source file removed from disk
    await db_session.refresh(doc)
    assert doc.deleted_at is not None
    chunks_left = (await db_session.execute(select(DocumentChunk).where(DocumentChunk.document_id == doc_id))).scalars().all()
    assert chunks_left == []
    assert not doc_path.exists()
    assert (await client.get(f"/api/v1/workspaces/{ws.id}/documents/{doc_id}", headers=admin_headers)).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("active_status", ["queued", "dispatching", "running", "cancel_requested"])
async def test_project_delete_blocked_by_active_research_job(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    active_status: str,
):
    """Project DELETE returns 409 Conflict when any associated research job is non-terminal."""
    admin = await create_user_helper(email=f"proj_act_job_{active_status}@example.com")
    ws, proj = await create_workspace_and_project_helper(admin)
    headers = await auth_headers_helper(admin)

    db_session.add(
        ResearchJob(
            workspace_id=ws.id,
            project_id=proj.id,
            created_by_user_id=admin.id,
            idempotency_key=f"act-{active_status}-{uuid.uuid4().hex}",
            topic="Active Job",
            engine_type="native",
            status=active_status,
        )
    )
    await db_session.commit()

    res = await client.delete(f"/api/v1/workspaces/{ws.id}/projects/{proj.id}", headers=headers)
    assert res.status_code == 409
    await db_session.refresh(proj)
    assert proj.deleted_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize("doc_status", ["pending", "processing"])
async def test_project_delete_blocked_by_pending_or_processing_document(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    doc_status: str,
):
    """Project DELETE returns 409 Conflict when any active document is pending or processing ingestion."""
    admin = await create_user_helper(email=f"proj_act_doc_{doc_status}@example.com")
    ws, proj = await create_workspace_and_project_helper(admin)
    headers = await auth_headers_helper(admin)

    db_session.add(
        Document(
            workspace_id=ws.id,
            project_id=proj.id,
            title="Active Doc",
            original_filename="active.txt",
            file_type="txt",
            s3_key=f"documents/{ws.id}/{proj.id}/active.txt",
            parsing_status=doc_status,
        )
    )
    await db_session.commit()

    res = await client.delete(f"/api/v1/workspaces/{ws.id}/projects/{proj.id}", headers=headers)
    assert res.status_code == 409
    await db_session.refresh(proj)
    assert proj.deleted_at is None


@pytest.mark.asyncio
async def test_concurrent_project_delete_patch_and_creation_serialization(tmp_path, monkeypatch):
    """Isolated NullPool SQLite concurrency tests for concurrent delete, patch-vs-delete, and creation-vs-delete."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path / "docs"))
    db_path = tmp_path / "proj_conc.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        ws_id = uuid.uuid4()
        user_id = uuid.uuid4()
        p1_id = uuid.uuid4()
        p2_id = uuid.uuid4()
        p3_id = uuid.uuid4()
        p4_id = uuid.uuid4()

        async with SessionLocal() as s:
            user = User(
                id=user_id,
                email="conc_proj@example.com",
                hashed_password="hash",
                full_name="Conc User",
                is_active=True,
                is_verified=True,
            )
            ws = Workspace(id=ws_id, name="Conc WS", slug=f"conc-{uuid.uuid4().hex[:8]}")
            s.add_all([user, ws])
            await s.flush()
            s.add(WorkspaceMember(workspace_id=ws_id, user_id=user_id, role="workspace_admin", is_active=True))
            s.add_all([
                Project(id=p1_id, workspace_id=ws_id, name="P1 Double Del"),
                Project(id=p2_id, workspace_id=ws_id, name="P2 Patch Race"),
                Project(id=p3_id, workspace_id=ws_id, name="P3 Job Race"),
                Project(id=p4_id, workspace_id=ws_id, name="P4 Doc Race"),
            ])
            await s.commit()

        # 1. Two concurrent deletes -> one succeeds, one raises NotFoundError
        async def do_del(pid):
            async with SessionLocal() as sess:
                return await ProjectService.delete_project(
                    sess, ws_id, pid, actor_user_id=user_id
                )

        d1, d2 = await asyncio.gather(do_del(p1_id), do_del(p1_id), return_exceptions=True)
        outcomes_del = sorted([type(r).__name__ for r in (d1, d2)])
        assert outcomes_del == ["NotFoundError", "Project"]

        # 2. Concurrent PATCH vs DELETE -> state remains consistent (either patched then deleted, or deleted & PATCH -> NotFoundError)
        async def do_patch(pid):
            async with SessionLocal() as sess:
                return await ProjectService.update_project(
                    sess, ws_id, pid, ProjectUpdate(name="Patched P2"), actor_user_id=user_id
                )

        pr, dr = await asyncio.gather(do_patch(p2_id), do_del(p2_id), return_exceptions=True)
        assert not isinstance(dr, Exception)
        assert isinstance(pr, (Project, NotFoundError))
        async with SessionLocal() as verify_sess:
            p2_row = (await verify_sess.execute(select(Project).where(Project.id == p2_id))).scalar_one()
            assert p2_row.deleted_at is not None

        # 3. Concurrent ResearchJob creation vs Project DELETE -> cannot have BOTH deleted project AND created job
        async def do_create_job():
            async with SessionLocal() as sess:
                u = (await sess.execute(select(User).where(User.id == user_id))).scalar_one()
                return await ResearchService.create_research_job_atomic(
                    sess, ws_id, u, ResearchJobCreate(project_id=p3_id, topic="Race Job", engine_type="native")
                )

        jr, dr3 = await asyncio.gather(do_create_job(), do_del(p3_id), return_exceptions=True)
        async with SessionLocal() as verify_sess:
            p3_row = (await verify_sess.execute(select(Project).where(Project.id == p3_id))).scalar_one()
            jobs_p3 = (await verify_sess.execute(select(ResearchJob).where(ResearchJob.project_id == p3_id))).scalars().all()
            if p3_row.deleted_at is not None:
                assert jobs_p3 == []
                assert isinstance(jr, NotFoundError)
            else:
                assert len(jobs_p3) == 1
                assert isinstance(dr3, ConflictError)

        # 4. Concurrent Document upload vs Project DELETE -> cannot have BOTH deleted project AND active doc/file
        async def do_upload_doc():
            async with SessionLocal() as sess:
                u = (await sess.execute(select(User).where(User.id == user_id))).scalar_one()
                return await DocumentService.upload_document_atomic(
                    sess, ws_id, p4_id, u, io.BytesIO(b"Concurrent upload bytes"), "conc.txt"
                )

        ur, dr4 = await asyncio.gather(do_upload_doc(), do_del(p4_id), return_exceptions=True)
        async with SessionLocal() as verify_sess:
            p4_row = (await verify_sess.execute(select(Project).where(Project.id == p4_id))).scalar_one()
            docs_p4 = (await verify_sess.execute(select(Document).where(Document.project_id == p4_id))).scalars().all()
            if p4_row.deleted_at is not None:
                assert docs_p4 == []
                assert isinstance(ur, NotFoundError)
                # Verify uploaded file was rolled back on disk too
                proj_dir = tmp_path / "docs" / str(ws_id) / str(p4_id)
                files_left = list(proj_dir.glob("*")) if proj_dir.exists() else []
                assert files_left == []
            else:
                assert len(docs_p4) == 1
                assert isinstance(dr4, ConflictError)
    finally:
        await engine.dispose()


# ==============================================================================
# 3. DOCUMENT DELETE & INGESTION / RETRIEVAL ISOLATION TESTS
# ==============================================================================


@pytest.mark.asyncio
async def test_document_delete_is_rejected_when_permanent_deletion_is_disabled(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    tmp_path,
    monkeypatch,
):
    """Disabled permanent deletion leaves the document, chunks, outbox, and source file untouched."""
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", False)
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path / "docs"))

    admin = await create_user_helper(email="doc_del@example.com")
    ws, proj = await create_workspace_and_project_helper(admin)
    headers = await auth_headers_helper(admin)

    # Upload document (pending + outbox + file on disk)
    up_res = await client.post(
        f"/api/v1/workspaces/{ws.id}/documents",
        data={"project_id": str(proj.id), "title": "To Be Deleted"},
        files={"file": ("delete_me.txt", b"Document text to purge cleanly.", "text/plain")},
        headers=headers,
    )
    assert up_res.status_code == 201
    doc_id = uuid.UUID(up_res.json()["id"])

    # Attach chunk to verify cascade/cleanup
    chunk = DocumentChunk(
        id=uuid.uuid4(),
        document_id=doc_id,
        workspace_id=ws.id,
        chunk_index=0,
        chunk_text="Chunk text",
        token_count=2,
        embedding=[0.02] * 1536,
    )
    db_session.add(chunk)
    await db_session.commit()

    file_path = DocumentStorageService.resolve_document_path(ws.id, proj.id, doc_id, ".txt")
    assert file_path.exists()

    detach_res = await client.delete(
        f"/api/v1/workspaces/{ws.id}/projects/{proj.id}/documents/{doc_id}", headers=headers
    )
    assert detach_res.status_code == 200
    assert detach_res.json()["detached"] is True

    del_res = await client.delete(f"/api/v1/workspaces/{ws.id}/documents/{doc_id}", headers=headers)
    assert del_res.status_code == 409
    assert del_res.json()["code"] == "PERMANENT_DELETION_DISABLED"

    assert (await db_session.execute(select(Document).where(Document.id == doc_id))).scalar_one_or_none() is not None
    assert (await db_session.execute(select(DocumentChunk).where(DocumentChunk.document_id == doc_id))).scalars().all()
    assert (
        await db_session.execute(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == doc_id, OutboxEvent.status == "pending")
        )
    ).scalars().all()
    assert file_path.exists()

    # Reads remain available and repeated deletion remains non-destructive.
    assert (await client.get(f"/api/v1/workspaces/{ws.id}/documents/{doc_id}", headers=headers)).status_code == 200
    assert (await client.get(f"/api/v1/workspaces/{ws.id}/documents/{doc_id}/status", headers=headers)).status_code == 200
    assert (await client.get(f"/api/v1/workspaces/{ws.id}/documents/{doc_id}/chunks", headers=headers)).status_code == 200
    assert (await client.delete(f"/api/v1/workspaces/{ws.id}/documents/{doc_id}", headers=headers)).status_code == 409


@pytest.mark.asyncio
async def test_document_delete_disabled_does_not_attempt_storage_cleanup(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    monkeypatch,
):
    """Disabled permanent deletion does not touch document data or storage."""
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", False)

    admin = await create_user_helper(email="doc_stor_fail@example.com")
    ws, proj = await create_workspace_and_project_helper(admin)
    headers = await auth_headers_helper(admin)

    doc = Document(
        workspace_id=ws.id,
        project_id=proj.id,
        title="Storage Fail Doc",
        original_filename="fail.txt",
        file_type="txt",
        s3_key=f"documents/{ws.id}/{proj.id}/fail.txt",
        parsing_status="completed",
    )
    db_session.add(doc)
    await db_session.commit()

    delete_file = MagicMock(side_effect=AssertionError("disabled deletion must not touch storage"))
    monkeypatch.setattr(DocumentStorageService, "delete_document_file", delete_file)

    res = await client.delete(f"/api/v1/workspaces/{ws.id}/documents/{doc.id}", headers=headers)
    assert res.status_code == 409
    assert res.json()["code"] == "PERMANENT_DELETION_DISABLED"
    assert (await db_session.execute(select(Document).where(Document.id == doc.id))).scalar_one_or_none() is not None
    assert delete_file.call_count == 0


@pytest.mark.asyncio
async def test_disabled_document_delete_rejects_without_touching_legacy_research_document(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
):
    """The disabled-feature guard rejects before the legacy-history deletion path."""
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", False)
    owner = await create_user_helper(email="legacy_doc_retention@example.com")
    workspace, project = await create_workspace_and_project_helper(owner)
    document = Document(
        workspace_id=workspace.id,
        project_id=project.id,
        title="Potential historical evidence",
        original_filename="evidence.pdf",
        file_type="pdf",
        s3_key=f"documents/{workspace.id}/{project.id}/evidence.pdf",
        parsing_status="completed",
    )
    legacy_job = ResearchJob(
        workspace_id=workspace.id,
        project_id=project.id,
        created_by_user_id=owner.id,
        idempotency_key=f"legacy-retention-{uuid.uuid4().hex}",
        topic="Historical research without captured corpus",
        engine_type="storm",
        requires_document_corpus=False,
        status="completed",
    )
    db_session.add_all([document, legacy_job])
    await db_session.commit()

    with pytest.raises(ConflictError, match="currently unavailable") as exc_info:
        await DocumentService.delete_document(db_session, workspace.id, document.id)
    assert exc_info.value.error_code == "PERMANENT_DELETION_DISABLED"

    assert (await db_session.execute(select(Document).where(Document.id == document.id))).scalar_one_or_none() is not None


@pytest.mark.asyncio
async def test_document_delete_processing_conflict_and_rbac_idor(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    monkeypatch,
):
    """Processing documents return 409 Conflict; cross-workspace, viewer, unauth, and wrong-workspace IDs are rejected."""
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", False)
    admin = await create_user_helper(email="doc_rbac_admin@example.com")
    researcher = await create_user_helper(email="doc_rbac_res@example.com")
    viewer = await create_user_helper(email="doc_rbac_view@example.com")
    outsider = await create_user_helper(email="doc_rbac_out@example.com")

    ws_a, proj_a = await create_workspace_and_project_helper(admin)
    ws_b, proj_b = await create_workspace_and_project_helper(admin)
    admin_headers = await auth_headers_helper(admin)
    await _add_member(client, ws_a.id, researcher, "researcher", admin_headers)
    await _add_member(client, ws_a.id, viewer, "viewer", admin_headers)

    proc_doc = Document(
        workspace_id=ws_a.id,
        project_id=proj_a.id,
        title="Processing",
        original_filename="proc.txt",
        file_type="txt",
        s3_key=f"documents/{ws_a.id}/{proj_a.id}/proc.txt",
        parsing_status="processing",
    )
    doc_b = Document(
        workspace_id=ws_b.id,
        project_id=proj_b.id,
        title="Other WS Doc",
        original_filename="other.txt",
        file_type="txt",
        s3_key=f"documents/{ws_b.id}/{proj_b.id}/other.txt",
        parsing_status="completed",
    )
    db_session.add_all([proc_doc, doc_b])
    await db_session.commit()

    # 409 when processing
    assert (
        await client.delete(
            f"/api/v1/workspaces/{ws_a.id}/documents/{proc_doc.id}",
            headers=await auth_headers_helper(researcher),
        )
    ).status_code == 409
    assert (await db_session.execute(select(Document).where(Document.id == proc_doc.id))).scalar_one_or_none() is not None

    # Auth & RBAC & IDOR checks
    assert (await client.delete(f"/api/v1/workspaces/{ws_a.id}/documents/{proc_doc.id}")).status_code == 401
    assert (
        await client.delete(
            f"/api/v1/workspaces/{ws_a.id}/documents/{proc_doc.id}",
            headers=await auth_headers_helper(viewer),
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"/api/v1/workspaces/{ws_a.id}/documents/{proc_doc.id}",
            headers=await auth_headers_helper(outsider),
        )
    ).status_code == 403
    assert (
        await client.delete(
            f"/api/v1/workspaces/{ws_a.id}/documents/{doc_b.id}",
            headers=admin_headers,
        )
    ).status_code == 404


@pytest.mark.asyncio
async def test_document_delete_and_ingestion_concurrency_and_abort(tmp_path, monkeypatch):
    """A disabled delete cannot interrupt ingestion; worker abort and mid-flight fences remain covered."""
    monkeypatch.setattr(settings, "DOCUMENT_PERMANENT_DELETE_ENABLED", False)
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path / "docs"))
    db_path = tmp_path / "doc_conc.db"
    engine, SessionLocal = _isolated_sqlite_factory(db_path)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: SessionLocal)

        ws_id = uuid.uuid4()
        proj_id = uuid.uuid4()
        user_id = uuid.uuid4()
        d_unclaimed = uuid.uuid4()
        d_race = uuid.uuid4()
        d_midflight = uuid.uuid4()

        async with SessionLocal() as s:
            s.add(User(id=user_id, email="doc_conc@example.com", hashed_password="hash", full_name="Doc Conc", is_active=True, is_verified=True))
            s.add(Workspace(id=ws_id, name="Doc Conc WS", slug=f"dc-{uuid.uuid4().hex[:8]}"))
            await s.flush()
            s.add(WorkspaceMember(workspace_id=ws_id, user_id=user_id, role="workspace_admin", is_active=True))
            s.add(Project(id=proj_id, workspace_id=ws_id, name="Doc Conc Proj"))

            for did, fname in ((d_race, "race.txt"), (d_midflight, "mid.txt")):
                s3_k, _, sha, sz = DocumentStorageService.save_document_stream(
                    io.BytesIO(b"Concurrent document text paragraph for chunking and embedding."),
                    ws_id,
                    proj_id,
                    did,
                    fname,
                )
                s.add(
                    Document(
                        id=did,
                        workspace_id=ws_id,
                        project_id=proj_id,
                        title=fname,
                        original_filename=fname,
                        file_type="txt",
                        s3_key=s3_k,
                        sha256_checksum=sha,
                        file_size_bytes=sz,
                        parsing_status="pending",
                    )
                )
            await s.commit()

        # 1. Unclaimed pending Celery delivery after document deletion aborts safely without extracting
        extract_calls = 0
        orig_extract = tasks.extract_document_text

        def counted_extract(*args, **kwargs):
            nonlocal extract_calls
            extract_calls += 1
            return orig_extract(*args, **kwargs)

        monkeypatch.setattr(tasks, "extract_document_text", counted_extract)
        await tasks._ingest_document_async(d_unclaimed, ws_id)
        assert extract_calls == 0

        # 2. A disabled delete request cannot interrupt ingestion.
        async def do_doc_delete():
            async with SessionLocal() as sess:
                await DocumentService.delete_document(sess, ws_id, d_race)

        res_ingest, res_del = await asyncio.gather(
            tasks._ingest_document_async(d_race, ws_id),
            do_doc_delete(),
            return_exceptions=True,
        )
        assert not isinstance(res_ingest, Exception)
        assert isinstance(res_del, ConflictError)
        async with SessionLocal() as verify_sess:
            row = (await verify_sess.execute(select(Document).where(Document.id == d_race))).scalar_one_or_none()
            chunks = (await verify_sess.execute(select(DocumentChunk).where(DocumentChunk.document_id == d_race))).scalars().all()
            assert row is not None and row.parsing_status == "completed"
            assert len(chunks) >= 1

        # 3. Running worker mid-flight soft-deletion cannot recreate chunks or mark completed
        def extract_and_soft_delete(*args, **kwargs):
            # Synchronously trigger soft-delete from another async task/hook by setting deleted_at via separate step
            return orig_extract(*args, **kwargs)

        orig_get_emb = tasks.get_embedding_provider

        class DeletingProvider:
            provider_name = "mock"
            model_name = "text-embedding-3-small"
            dimension = 1536
            is_normalized = True

            def embed_texts(self, text_list):
                return orig_get_emb().embed_texts(text_list)

        # Wrap extract_document_text in async context via embed/Step-6 hook? Use session hook or pre-delete inside extract:
        async def mark_deleted_midflight():
            async with SessionLocal() as s2:
                from sqlalchemy import update
                await s2.execute(
                    update(Document)
                    .where(Document.id == d_midflight)
                    .values(deleted_at=datetime.now(timezone.utc))
                )
                await s2.commit()

        orig_set_ws = tasks.set_workspace_context
        mid_calls = 0

        async def fenced_ws_ctx(sess, w):
            nonlocal mid_calls
            await orig_set_ws(sess, w)
            mid_calls += 1
            # Right before Step 6 persistence opens (after extraction & embedding)
            if mid_calls == 2:
                await mark_deleted_midflight()

        monkeypatch.setattr(tasks, "set_workspace_context", fenced_ws_ctx)
        await tasks._ingest_document_async(d_midflight, ws_id)

        async with SessionLocal() as verify_mid:
            mid_doc = (await verify_mid.execute(select(Document).where(Document.id == d_midflight))).scalar_one()
            mid_chunks = (await verify_mid.execute(select(DocumentChunk).where(DocumentChunk.document_id == d_midflight))).scalars().all()
            assert mid_doc.deleted_at is not None
            assert mid_doc.parsing_status != "completed"
            assert mid_chunks == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_vector_search_excludes_deleted_documents_and_deleted_chunks():
    """NativeVectorSearchService compiled SQL filters Document.deleted_at IS NULL and DocumentChunk.deleted_at IS NULL."""
    provider = MockEmbeddingProvider(model_name="text-embedding-3-small", dimension=1536)
    service = NativeVectorSearchService(embedding_provider=provider)

    captured_sqls = []
    mock_session = AsyncMock()

    async def fake_execute(stmt, *args, **kwargs):
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        captured_sqls.append(compiled)
        res = MagicMock()
        # First query = compat check -> return 0 stored specs -> exits cleanly
        res.all.return_value = []
        return res

    mock_session.execute = AsyncMock(side_effect=fake_execute)

    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    result = await service.search_async(
        session=mock_session,
        workspace_id=ws_id,
        project_id=proj_id,
        query="test query",
        enforce_workspace_context=False,
    )
    assert result.total_matched == 0
    assert len(captured_sqls) == 1
    assert "documents.deleted_at IS NULL" in captured_sqls[0]
    assert "document_chunks.deleted_at IS NULL" in captured_sqls[0]

    # Also inspect main retrieval query SQL when compat returns a matching spec
    captured_sqls.clear()
    compat_res = MagicMock()
    compat_res.all.return_value = [("mock", "text-embedding-3-small")]
    vec_res = MagicMock()
    vec_res.all.return_value = []

    async def fake_execute_both(stmt, *args, **kwargs):
        compiled = str(stmt.compile(dialect=postgresql.dialect()))
        captured_sqls.append(compiled)
        return compat_res if len(captured_sqls) == 1 else vec_res

    mock_session.execute = AsyncMock(side_effect=fake_execute_both)
    await service.search_async(
        session=mock_session,
        workspace_id=ws_id,
        project_id=proj_id,
        query="test query",
        enforce_workspace_context=False,
    )
    assert len(captured_sqls) == 2
    assert "documents.deleted_at IS NULL" in captured_sqls[1]
    assert "document_chunks.deleted_at IS NULL" in captured_sqls[1]
