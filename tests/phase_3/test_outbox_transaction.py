"""Tests for transactional outbox atomicity, idempotency, and research job submission."""

import asyncio
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from unittest.mock import patch

from app.db.base import Base
from app.db.models.identity import User
from app.db.models.outbox import OutboxEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.db.session import get_db_session
from app.main import app
from app.modules.research import service as research_service_mod
from app.modules.research.schemas import ResearchJobCreate
from app.modules.research.service import ResearchService


@pytest.mark.asyncio
async def test_atomic_research_job_and_outbox_event(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
):
    """Test that submitting a research job atomically creates a ResearchJob and an OutboxEvent."""
    user = await create_user_helper(email="outbox_user@example.com")
    headers = await auth_headers_helper(user)

    # 1. Create Workspace and Project
    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Outbox Workspace", "slug": "outbox-ws"},
        headers=headers,
    )
    workspace_id = ws_res.json()["id"]

    proj_res = await client.post(
        f"/api/v1/workspaces/{workspace_id}/projects",
        json={"name": "Outbox Project"},
        headers=headers,
    )
    project_id = proj_res.json()["id"]

    # 2. Submit Research Job
    job_payload = {
        "project_id": project_id,
        "topic": "Autonomous Multi-Agent Coordination",
        "engine_type": "native",
        "idempotency_key": "idemp-atomic-1",
        "parameters": {"max_conv_turn": 3},
    }
    submit_res = await client.post(
        f"/api/v1/workspaces/{workspace_id}/research",
        json=job_payload,
        headers=headers,
    )
    assert submit_res.status_code == 201
    job_data = submit_res.json()
    job_id = uuid.UUID(job_data["id"])
    assert job_data["status"] == "queued"
    assert job_data["topic"] == "Autonomous Multi-Agent Coordination"

    # 3. Verify OutboxEvent exists in DB and was committed atomically
    outbox_stmt = select(OutboxEvent).where(
        OutboxEvent.aggregate_id == job_id,
        OutboxEvent.workspace_id == uuid.UUID(workspace_id),
    )
    outbox_res = await db_session.execute(outbox_stmt)
    event = outbox_res.scalar_one_or_none()

    assert event is not None
    assert event.aggregate_type == "research_jobs"
    assert event.event_type == "job.dispatch"
    assert event.status == "pending"
    assert event.payload["job_id"] == str(job_id)
    assert event.payload["topic"] == "Autonomous Multi-Agent Coordination"


@pytest.mark.asyncio
async def test_idempotent_job_submission(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
):
    """Test that submitting with identical idempotency key returns the existing job and avoids duplicate outbox events."""
    user = await create_user_helper(email="idemp_user@example.com")
    headers = await auth_headers_helper(user)

    ws_res = await client.post(
        "/api/v1/workspaces",
        json={"name": "Idemp Workspace", "slug": "idemp-ws"},
        headers=headers,
    )
    workspace_id = ws_res.json()["id"]

    proj_res = await client.post(
        f"/api/v1/workspaces/{workspace_id}/projects",
        json={"name": "Idemp Project"},
        headers=headers,
    )
    project_id = proj_res.json()["id"]

    job_payload = {
        "project_id": project_id,
        "topic": "Idempotent Research Topic",
        "idempotency_key": "idemp-key-unique-999",
    }

    # First submission
    res_1 = await client.post(
        f"/api/v1/workspaces/{workspace_id}/research",
        json=job_payload,
        headers=headers,
    )
    assert res_1.status_code == 201
    job_1_id = res_1.json()["id"]

    # Second submission with the same idempotency key
    res_2 = await client.post(
        f"/api/v1/workspaces/{workspace_id}/research",
        json=job_payload,
        headers=headers,
    )
    assert res_2.status_code == 201
    assert res_2.json()["id"] == job_1_id

    # Verify only ONE outbox event was created
    outbox_stmt = select(OutboxEvent).where(
        OutboxEvent.aggregate_id == uuid.UUID(job_1_id)
    )
    outbox_res = await db_session.execute(outbox_stmt)
    events = list(outbox_res.scalars().all())
    assert len(events) == 1


@pytest.mark.asyncio
async def test_research_job_atomic_rollback_on_failure(
    db_session: AsyncSession,
    create_user_helper,
):
    """Test that failure during transaction rolls back both ResearchJob and OutboxEvent."""
    user = await create_user_helper(email="rollback_user@example.com")
    workspace_id = uuid.uuid4()
    project_id = uuid.uuid4()

    job_create = ResearchJobCreate(
        project_id=project_id,
        topic="Failure Simulation Topic",
        idempotency_key="idemp-rollback-test",
    )

    # Calling with nonexistent project will raise NotFoundError without committing
    with pytest.raises(Exception):
        await ResearchService.create_research_job_atomic(
            session=db_session,
            workspace_id=workspace_id,
            user=user,
            data=job_create,
        )

    # Verify nothing was committed
    job_stmt = select(ResearchJob).where(ResearchJob.idempotency_key == "idemp-rollback-test")
    res = await db_session.execute(job_stmt)
    assert res.scalar_one_or_none() is None


@pytest.mark.asyncio
async def test_idempotency_key_reusable_across_workspaces_and_isolated(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
):
    """Submitting the same idempotency_key in Workspace A and Workspace B creates two isolated jobs and outbox events."""
    user_a = await create_user_helper(email="idemp_ws_a@example.com")
    user_b = await create_user_helper(email="idemp_ws_b@example.com")
    headers_a = await auth_headers_helper(user_a)
    headers_b = await auth_headers_helper(user_b)

    ws_a = (
        await client.post("/api/v1/workspaces", json={"name": "WS A", "slug": f"ws-a-{uuid.uuid4().hex[:6]}"}, headers=headers_a)
    ).json()["id"]
    proj_a = (
        await client.post(f"/api/v1/workspaces/{ws_a}/projects", json={"name": "Proj A"}, headers=headers_a)
    ).json()["id"]

    ws_b = (
        await client.post("/api/v1/workspaces", json={"name": "WS B", "slug": f"ws-b-{uuid.uuid4().hex[:6]}"}, headers=headers_b)
    ).json()["id"]
    proj_b = (
        await client.post(f"/api/v1/workspaces/{ws_b}/projects", json={"name": "Proj B"}, headers=headers_b)
    ).json()["id"]

    shared_key = "shared-client-idempotency-key"
    res_a = await client.post(
        f"/api/v1/workspaces/{ws_a}/research",
        json={"project_id": proj_a, "topic": "Topic A", "idempotency_key": shared_key},
        headers=headers_a,
    )
    res_b = await client.post(
        f"/api/v1/workspaces/{ws_b}/research",
        json={"project_id": proj_b, "topic": "Topic B", "idempotency_key": shared_key},
        headers=headers_b,
    )

    assert res_a.status_code == 201
    assert res_b.status_code == 201
    job_a_id = res_a.json()["id"]
    job_b_id = res_b.json()["id"]
    assert job_a_id != job_b_id
    assert res_a.json()["workspace_id"] == ws_a
    assert res_b.json()["workspace_id"] == ws_b

    # Verify two distinct outbox events exist
    outbox_rows = list(
        (
            await db_session.execute(
                select(OutboxEvent).where(OutboxEvent.aggregate_id.in_([uuid.UUID(job_a_id), uuid.UUID(job_b_id)]))
            )
        )
        .scalars()
        .all()
    )
    assert len(outbox_rows) == 2

    # Neither workspace can retrieve the other's job
    cross_ab = await client.get(f"/api/v1/workspaces/{ws_b}/research/{job_a_id}", headers=headers_b)
    cross_ba = await client.get(f"/api/v1/workspaces/{ws_a}/research/{job_b_id}", headers=headers_a)
    cross_member = await client.get(f"/api/v1/workspaces/{ws_a}/research/{job_a_id}", headers=headers_b)
    assert cross_ab.status_code == 404
    assert cross_ba.status_code == 404
    assert cross_member.status_code == 403


@pytest.mark.asyncio
async def test_concurrent_same_workspace_idempotency_resolves_without_500_or_duplicate_outbox(
    monkeypatch,
    tmp_path,
    auth_headers_helper,
):
    """Concurrent identical submissions in one workspace force IntegrityError recovery and return one canonical job."""
    db_path = tmp_path / "concurrent_same_ws_idemp.db"
    isolated_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    IsolatedSessionLocal = async_sessionmaker(
        bind=isolated_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    try:
        async with isolated_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with IsolatedSessionLocal() as setup_session:
            user = User(
                email="conc_same_ws@example.com",
                hashed_password="hashed_password",
                full_name="Concurrent User",
                is_active=True,
                is_verified=True,
            )
            ws = Workspace(name="Conc WS", slug=f"conc-ws-{uuid.uuid4().hex[:6]}")
            setup_session.add_all([user, ws])
            await setup_session.flush()
            setup_session.add(
                WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="workspace_admin", is_active=True)
            )
            proj = Project(workspace_id=ws.id, name="Conc Project")
            setup_session.add(proj)
            await setup_session.commit()
            user_obj = user
            ws_id = ws.id
            proj_id = proj.id

        headers = await auth_headers_helper(user_obj)

        async def override_get_db():
            async with IsolatedSessionLocal() as session:
                yield session

        app.dependency_overrides[get_db_session] = override_get_db

        # Force both concurrent requests to complete the pre-check SELECT while
        # neither has inserted yet, exercising the real IntegrityError race path.
        precheck_count = 0
        both_prechecked = asyncio.Event()
        orig_execute = AsyncSession.execute

        async def barrier_execute(self, stmt, *args, **kwargs):
            nonlocal precheck_count
            result = await orig_execute(self, stmt, *args, **kwargs)
            stmt_str = str(stmt)
            if (
                "FROM research_jobs" in stmt_str
                and "idempotency_key" in stmt_str
                and not getattr(self, "_idemp_precheck_seen", False)
            ):
                self._idemp_precheck_seen = True
                precheck_count += 1
                if precheck_count == 2:
                    both_prechecked.set()
                await both_prechecked.wait()
            return result

        monkeypatch.setattr(AsyncSession, "execute", barrier_execute)

        ws_context_calls = []
        orig_set_ws = research_service_mod.set_workspace_context

        async def tracked_set_ws(session, target_ws_id):
            ws_context_calls.append(target_ws_id)
            await orig_set_ws(session, target_ws_id)

        monkeypatch.setattr(research_service_mod, "set_workspace_context", tracked_set_ws)

        payload = {
            "project_id": str(proj_id),
            "topic": "Concurrent Same WS",
            "idempotency_key": "race-key-same-ws",
        }
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            res1, res2 = await asyncio.gather(
                ac.post(f"/api/v1/workspaces/{ws_id}/research", json=payload, headers=headers),
                ac.post(f"/api/v1/workspaces/{ws_id}/research", json=payload, headers=headers),
            )

        assert res1.status_code == 201
        assert res2.status_code == 201
        assert res1.json()["id"] == res2.json()["id"]

        # Both the winner (post-commit) and the loser (post-rollback) restored workspace context
        assert ws_context_calls.count(ws_id) >= 2

        async with IsolatedSessionLocal() as verify_session:
            jobs = list(
                (
                    await verify_session.execute(
                        select(ResearchJob).where(
                            ResearchJob.workspace_id == ws_id,
                            ResearchJob.idempotency_key == "race-key-same-ws",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(jobs) == 1
            outbox_events = list(
                (
                    await verify_session.execute(
                        select(OutboxEvent).where(OutboxEvent.aggregate_id == jobs[0].id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(outbox_events) == 1
    finally:
        app.dependency_overrides.clear()
        await isolated_engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_different_workspace_submissions_with_same_key_succeed(
    tmp_path,
    auth_headers_helper,
):
    """Concurrent submissions using identical idempotency keys in separate workspaces both succeed and remain isolated."""
    db_path = tmp_path / "concurrent_diff_ws_idemp.db"
    isolated_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    IsolatedSessionLocal = async_sessionmaker(
        bind=isolated_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    try:
        async with isolated_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with IsolatedSessionLocal() as setup_session:
            user_a = User(
                email="conc_diff_a@example.com",
                hashed_password="hashed_password",
                full_name="User A",
                is_active=True,
                is_verified=True,
            )
            user_b = User(
                email="conc_diff_b@example.com",
                hashed_password="hashed_password",
                full_name="User B",
                is_active=True,
                is_verified=True,
            )
            ws_a = Workspace(name="WS A", slug=f"conc-a-{uuid.uuid4().hex[:6]}")
            ws_b = Workspace(name="WS B", slug=f"conc-b-{uuid.uuid4().hex[:6]}")
            setup_session.add_all([user_a, user_b, ws_a, ws_b])
            await setup_session.flush()
            setup_session.add_all(
                [
                    WorkspaceMember(workspace_id=ws_a.id, user_id=user_a.id, role="workspace_admin", is_active=True),
                    WorkspaceMember(workspace_id=ws_b.id, user_id=user_b.id, role="workspace_admin", is_active=True),
                ]
            )
            proj_a = Project(workspace_id=ws_a.id, name="Proj A")
            proj_b = Project(workspace_id=ws_b.id, name="Proj B")
            setup_session.add_all([proj_a, proj_b])
            await setup_session.commit()
            ws_a_id, proj_a_id = ws_a.id, proj_a.id
            ws_b_id, proj_b_id = ws_b.id, proj_b.id
            headers_a = await auth_headers_helper(user_a)
            headers_b = await auth_headers_helper(user_b)

        async def override_get_db():
            async with IsolatedSessionLocal() as session:
                yield session

        app.dependency_overrides[get_db_session] = override_get_db

        shared_key = "concurrent-cross-ws-key"
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            res_a, res_b = await asyncio.gather(
                ac.post(
                    f"/api/v1/workspaces/{ws_a_id}/research",
                    json={"project_id": str(proj_a_id), "topic": "Cross A", "idempotency_key": shared_key},
                    headers=headers_a,
                ),
                ac.post(
                    f"/api/v1/workspaces/{ws_b_id}/research",
                    json={"project_id": str(proj_b_id), "topic": "Cross B", "idempotency_key": shared_key},
                    headers=headers_b,
                ),
            )

        assert res_a.status_code == 201
        assert res_b.status_code == 201
        assert res_a.json()["id"] != res_b.json()["id"]
        assert res_a.json()["workspace_id"] == str(ws_a_id)
        assert res_b.json()["workspace_id"] == str(ws_b_id)

        async with IsolatedSessionLocal() as verify_session:
            jobs = list(
                (
                    await verify_session.execute(
                        select(ResearchJob).where(ResearchJob.idempotency_key == shared_key)
                    )
                )
                .scalars()
                .all()
            )
            assert len(jobs) == 2
            assert {j.workspace_id for j in jobs} == {ws_a_id, ws_b_id}
            events = list(
                (
                    await verify_session.execute(
                        select(OutboxEvent).where(OutboxEvent.aggregate_id.in_([j.id for j in jobs]))
                    )
                )
                .scalars()
                .all()
            )
            assert len(events) == 2
            assert {e.workspace_id for e in events} == {ws_a_id, ws_b_id}
    finally:
        app.dependency_overrides.clear()
        await isolated_engine.dispose()


@pytest.mark.asyncio
async def test_blank_idempotency_key_generates_distinct_jobs_and_unrelated_integrity_error_propagates(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    auth_headers_helper,
    monkeypatch,
):
    """Blank/whitespace idempotency_key generates unique keys, and unrelated IntegrityError is not swallowed."""
    user = await create_user_helper(email="blank_key_user@example.com")
    headers = await auth_headers_helper(user)

    ws_id = (
        await client.post("/api/v1/workspaces", json={"name": "Blank Key WS", "slug": f"blank-{uuid.uuid4().hex[:6]}"}, headers=headers)
    ).json()["id"]
    proj_id = (
        await client.post(f"/api/v1/workspaces/{ws_id}/projects", json={"name": "Blank Key Proj"}, headers=headers)
    ).json()["id"]

    res_1 = await client.post(
        f"/api/v1/workspaces/{ws_id}/research",
        json={"project_id": proj_id, "topic": "Blank 1", "idempotency_key": "   "},
        headers=headers,
    )
    res_2 = await client.post(
        f"/api/v1/workspaces/{ws_id}/research",
        json={"project_id": proj_id, "topic": "Blank 2", "idempotency_key": ""},
        headers=headers,
    )
    assert res_1.status_code == 201
    assert res_2.status_code == 201
    assert res_1.json()["id"] != res_2.json()["id"]
    assert res_1.json()["idempotency_key"] != res_2.json()["idempotency_key"]

    # Unrelated IntegrityError (when no matching (workspace_id, idempotency_key) row exists)
    # must roll back, restore workspace context, and re-raise rather than masking the failure.
    restored_ws_contexts = []
    orig_set_ws = research_service_mod.set_workspace_context

    async def tracking_set_ws(session, target_ws_id):
        restored_ws_contexts.append(target_ws_id)
        await orig_set_ws(session, target_ws_id)

    monkeypatch.setattr(research_service_mod, "set_workspace_context", tracking_set_ws)

    async def unrelated_integrity_flush():
        raise IntegrityError("INSERT INTO research_jobs ...", {}, Exception("fk_violation"))

    monkeypatch.setattr(db_session, "flush", unrelated_integrity_flush)

    job_create = ResearchJobCreate(
        project_id=uuid.UUID(proj_id),
        topic="Unrelated IntegrityError",
        idempotency_key="unique-unrelated-err-key",
    )
    with pytest.raises(IntegrityError):
        await ResearchService.create_research_job_atomic(
            session=db_session,
            workspace_id=uuid.UUID(ws_id),
            user=user,
            data=job_create,
        )

    assert restored_ws_contexts == [uuid.UUID(ws_id)]
