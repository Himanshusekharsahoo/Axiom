"""Tests for database models, constraints, and relationships."""

import uuid
from datetime import datetime, timezone
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AuditLog,
    Citation,
    Document,
    DocumentChunk,
    Organization,
    OrganizationMember,
    OutboxEvent,
    Project,
    RefreshTokenRecord,
    ResearchArtifact,
    ResearchJob,
    ResearchSession,
    UsageRecord,
    User,
    Workspace,
    WorkspaceMember,
)


@pytest.mark.asyncio
async def test_models_persistence_and_relationships(db_session: AsyncSession):
    """Test full relational persistence flow across all core models."""
    # 1. User & Org
    user = User(
        email="test_models@example.com",
        hashed_password="hashed_pw_test",
        full_name="Model Tester",
    )
    db_session.add(user)
    await db_session.flush()

    org = Organization(name="Test Org", slug="test-org")
    db_session.add(org)
    await db_session.flush()

    org_member = OrganizationMember(
        organization_id=org.id,
        user_id=user.id,
        role="org_admin",
    )
    db_session.add(org_member)

    # 2. Workspace & Member
    ws = Workspace(name="Test WS", slug="test-ws", organization_id=org.id)
    db_session.add(ws)
    await db_session.flush()

    ws_member = WorkspaceMember(
        workspace_id=ws.id,
        user_id=user.id,
        role="workspace_admin",
    )
    db_session.add(ws_member)

    # 3. Project
    project = Project(
        workspace_id=ws.id,
        name="Test Project",
        description="Testing relational integrity",
    )
    db_session.add(project)
    await db_session.flush()

    # 4. Research Job
    job = ResearchJob(
        workspace_id=ws.id,
        project_id=project.id,
        created_by_user_id=user.id,
        idempotency_key="idemp_key_123",
        topic="AI Research Models",
        engine_type="storm",
        status="queued",
    )
    db_session.add(job)
    await db_session.flush()

    # 5. Outbox Event
    outbox = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="research_jobs",
        aggregate_id=job.id,
        event_type="job.dispatch",
        payload={"job_id": str(job.id)},
        status="pending",
    )
    db_session.add(outbox)

    # 6. Citations & Artifacts
    citation = Citation(
        workspace_id=ws.id,
        research_job_id=job.id,
        citation_index=1,
        url="https://example.com/source",
        title="Source Paper",
        snippet="Important excerpt",
    )
    db_session.add(citation)

    artifact = ResearchArtifact(
        workspace_id=ws.id,
        research_job_id=job.id,
        artifact_type="markdown",
        file_name="report.md",
        s3_key=f"jobs/{job.id}/report.md",
        content_type="text/markdown",
        file_size_bytes=1024,
    )
    db_session.add(artifact)

    # 7. Document & Chunk
    doc = Document(
        workspace_id=ws.id,
        project_id=project.id,
        title="Reference Document",
        original_filename="ref.pdf",
        file_type="pdf",
        s3_key=f"ws/{ws.id}/ref.pdf",
        file_size_bytes=2048,
        sha256_checksum="b" * 64,
    )
    db_session.add(doc)
    await db_session.flush()

    chunk = DocumentChunk(
        document_id=doc.id,
        workspace_id=ws.id,
        chunk_index=0,
        chunk_text="Introduction to the topic.",
        token_count=10,
    )
    db_session.add(chunk)

    # 8. Usage & Audit Logs
    usage = UsageRecord(
        workspace_id=ws.id,
        provider="openai",
        model_or_service="gpt-4o",
        prompt_tokens=3000,
        completion_tokens=2000,
        total_tokens=5000,
    )
    db_session.add(usage)

    audit = AuditLog(
        organization_id=org.id,
        user_id=user.id,
        action="project.created",
        target_resource=f"projects/{project.id}",
        details={"project_id": str(project.id)},
    )
    db_session.add(audit)

    await db_session.commit()

    # Verify queries
    job_stmt = select(ResearchJob).where(ResearchJob.id == job.id)
    job_res = await db_session.execute(job_stmt)
    loaded_job = job_res.scalar_one()

    assert loaded_job.topic == "AI Research Models"
    assert loaded_job.status == "queued"
    assert loaded_job.workspace_id == ws.id
    assert loaded_job.created_at is not None
