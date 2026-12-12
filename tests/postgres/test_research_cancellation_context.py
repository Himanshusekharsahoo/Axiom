"""PostgreSQL RLS regression for cancellation's post-commit refresh."""

import asyncio
import contextlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import fakeredis.aioredis
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.security import create_access_token
from app.core.config import settings
from app.db.models.identity import RefreshTokenRecord, User
from app.db.models.activity import ActivityEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.db.session import get_db_session, set_account_context, set_workspace_context
from app.main import app
from app.modules.research import service as research_service
from app.modules.research.schemas import ResearchJobCreate
from app.core.exceptions import ConflictError
from app.services.event_stream import get_cancellation_key, get_stream_key
from _isolated_workspace_context import isolated_test_target, read_isolated_workspace_hmac

APP_URL = os.getenv("STORM_DEF02_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_DEF02_ADMIN_DATABASE_URL")
WORKER_URL = os.getenv("STORM_SECURITY_WORKER_DATABASE_URL")
DISPATCHER_URL = os.getenv("STORM_SECURITY_DISPATCHER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not APP_URL or not ADMIN_URL or not WORKER_URL or not DISPATCHER_URL,
    reason="Set isolated app, admin, worker, and dispatcher PostgreSQL role URLs",
)


@pytest.mark.asyncio
async def test_cancel_endpoint_reapplies_workspace_context_after_commit(monkeypatch):
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_a, user_b = uuid.uuid4(), uuid.uuid4()
    workspace_a, workspace_b = uuid.uuid4(), uuid.uuid4()
    project_a, project_b = uuid.uuid4(), uuid.uuid4()
    job_id = uuid.uuid4()
    family_a, family_b = uuid.uuid4(), uuid.uuid4()
    seeded = False
    observed: dict[str, list] = {
        "post_commit_set": [],
        "refresh": [],
        "fresh_transaction": [],
    }
    redis_server = fakeredis.FakeServer()

    def get_fake_redis():
        return fakeredis.aioredis.FakeRedis(
            server=redis_server, decode_responses=True
        )

    try:
        key_id, secret_hex = await read_isolated_workspace_hmac(ADMIN_URL)
        monkeypatch.setattr(settings, "DATABASE_RLS_HMAC_SECRET", secret_hex)
        monkeypatch.setattr(settings, "DATABASE_RLS_KEY_ID", key_id)
        async with app_engine.connect() as conn:
            db_name, role = (
                await conn.execute(text("SELECT current_database(), current_user"))
            ).one()
        async with admin_engine.connect() as conn:
            admin_db, is_superuser = (
                await conn.execute(
                    text(
                        "SELECT current_database(), rolsuper "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).one()
        assert db_name == admin_db == isolated_test_target(ADMIN_URL)[2], "Refusing to use a non-test database"
        assert role == "storm_app", "The API connection must authenticate as storm_app"
        assert is_superuser, "The isolated fixture connection must be a database administrator"

        async with admin_sessions() as session:
            session.add_all(
                [
                    User(id=user_a, email=f"def02-{user_a}@example.test", hashed_password="unused", is_active=True, is_verified=True),
                    User(id=user_b, email=f"def02-{user_b}@example.test", hashed_password="unused", is_active=True, is_verified=True),
                    RefreshTokenRecord(user_id=user_a, family_id=family_a, token_hash=uuid.uuid4().hex * 2,
                                       expires_at=datetime.now(timezone.utc) + timedelta(days=7)),
                    RefreshTokenRecord(user_id=user_b, family_id=family_b, token_hash=uuid.uuid4().hex * 2,
                                       expires_at=datetime.now(timezone.utc) + timedelta(days=7)),
                    Workspace(id=workspace_a, name="DEF-02 A", slug=f"def02-a-{workspace_a.hex}"),
                    Workspace(id=workspace_b, name="DEF-02 B", slug=f"def02-b-{workspace_b.hex}"),
                    Project(id=project_a, workspace_id=workspace_a, name="DEF-02 Project A"),
                    Project(id=project_b, workspace_id=workspace_b, name="DEF-02 Project B"),
                    WorkspaceMember(workspace_id=workspace_a, user_id=user_a, role="researcher", is_active=True),
                    WorkspaceMember(workspace_id=workspace_b, user_id=user_b, role="researcher", is_active=True),
                    ResearchJob(
                        id=job_id,
                        workspace_id=workspace_a,
                        project_id=project_a,
                        created_by_user_id=user_a,
                        idempotency_key=f"def02-{job_id}",
                        topic="DEF-02 cancellation context regression",
                        engine_type="storm",
                        status="queued",
                    ),
                ]
            )
            await session.commit()
        seeded = True

        # Under DEF-01, SET LOCAL is cleared by COMMIT, causing
        # current_authorized_workspace_id() to return NULL so zero rows are returned
        # (under the legacy unauthenticated GUC policy, an unhandled 22P02 cast error was raised).
        async with app_engine.connect() as conn:
            async with AsyncSession(bind=conn, expire_on_commit=False) as session:
                await set_workspace_context(session, workspace_a)
                await session.commit()
                res = await session.execute(
                    text(
                        "SELECT id FROM public.research_jobs WHERE id = :job_id"
                    ),
                    {"job_id": job_id},
                )
                assert res.scalar_one_or_none() is None, "Committed session without re-applied context must see 0 rows"
                await session.rollback()

        original_set_context = research_service.set_workspace_context

        async def observe_set_context(session, workspace_id):
            post_commit = workspace_id == workspace_a
            was_in_transaction = session.in_transaction() if post_commit else None
            await original_set_context(session, workspace_id)
            if post_commit:
                value, xid = (
                    await session.execute(
                        text(
                            "SELECT current_setting('app.current_workspace_id', true), "
                            "txid_current()"
                        )
                    )
                ).one()
                observed["post_commit_set"].append((was_in_transaction, value, xid))

        async def override_get_db_session():
            async with app_sessions() as session:
                original_refresh = session.refresh

                async def observe_refresh(instance, *args, **kwargs):
                    if isinstance(instance, ResearchJob) and instance.id == job_id:
                        value, xid = (
                            await session.execute(
                                text(
                                    "SELECT current_setting('app.current_workspace_id', true), "
                                    "txid_current()"
                                )
                            )
                        ).one()
                        observed["refresh"].append((value, xid))
                    return await original_refresh(instance, *args, **kwargs)

                session.refresh = observe_refresh
                rolled_back = False
                try:
                    yield session
                except Exception:
                    rolled_back = True
                    await session.rollback()
                    value = await session.scalar(
                        text("SELECT current_setting('app.current_workspace_id', true)")
                    )
                    observed["fresh_transaction"].append(value)
                    await session.rollback()
                    raise
                if not rolled_back:
                    await session.commit()
                    value = await session.scalar(
                        text("SELECT current_setting('app.current_workspace_id', true)")
                    )
                    observed["fresh_transaction"].append(value)
                    await session.rollback()

        app.dependency_overrides[get_db_session] = override_get_db_session
        with (
            patch.object(research_service, "set_workspace_context", observe_set_context),
            patch("app.services.event_stream.get_async_redis_client", side_effect=get_fake_redis),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    f"/api/v1/workspaces/{workspace_a}/research/{job_id}/cancel",
                    headers={
                        "Authorization": f"Bearer {create_access_token(str(user_a), session_id=str(family_a), token_version=1)}"
                    },
                )
                assert response.status_code == 200, response.text
                assert response.json()["status"] == "cancel_requested"

                repeated = await client.post(
                    f"/api/v1/workspaces/{workspace_a}/research/{job_id}/cancel",
                    headers={
                        "Authorization": f"Bearer {create_access_token(str(user_a), session_id=str(family_a), token_version=1)}"
                    },
                )
                assert repeated.status_code == 200
                assert repeated.json()["status"] == "cancel_requested"

                other_workspace = await client.post(
                    f"/api/v1/workspaces/{workspace_b}/research/{job_id}/cancel",
                    headers={
                        "Authorization": f"Bearer {create_access_token(str(user_b), session_id=str(family_b), token_version=1)}"
                    },
                )
                assert other_workspace.status_code == 404

        assert len(observed["post_commit_set"]) == 2
        assert all(not was_in_transaction for was_in_transaction, _, _ in observed["post_commit_set"])
        assert all(value == str(workspace_a) for _, value, _ in observed["post_commit_set"])
        assert observed["refresh"] == [
            (value, xid) for _, value, xid in observed["post_commit_set"]
        ]
        assert len(observed["fresh_transaction"]) == 3
        assert all(value in (None, "") for value in observed["fresh_transaction"])

        async with app_sessions() as session:
            await set_workspace_context(session, workspace_a)
            saved = await session.get(ResearchJob, job_id)
            assert saved is not None
            assert saved.status == "cancel_requested"

        redis_inspector = get_fake_redis()
        assert await redis_inspector.exists(get_cancellation_key(job_id)) == 1
        assert await redis_inspector.xlen(get_stream_key(workspace_a, job_id)) == 0
        await redis_inspector.aclose()
    finally:
        app.dependency_overrides.pop(get_db_session, None)
        if seeded:
            async with admin_engine.begin() as conn:
                workspaces = [workspace_a, workspace_b]
                users = [user_a, user_b]
                await conn.execute(
                    text("UPDATE public.research_jobs SET current_dispatch_event_id = NULL WHERE workspace_id = ANY(:ws)"),
                    {"ws": workspaces},
                )
                await conn.execute(
                    text("DELETE FROM public.notification_delivery_operations WHERE workspace_id = ANY(:ws)"),
                    {"ws": workspaces},
                )
                await conn.execute(
                    text("DELETE FROM public.user_notifications WHERE user_id = ANY(:uids)"),
                    {"uids": users},
                )
                await conn.execute(
                    text("DELETE FROM public.activity_events WHERE workspace_id = ANY(:ws)"),
                    {"ws": workspaces},
                )
                await conn.execute(
                    text("DELETE FROM public.research_jobs WHERE workspace_id = ANY(:ws)"),
                    {"ws": workspaces},
                )
                await conn.execute(
                    text("DELETE FROM public.outbox_events WHERE workspace_id = ANY(:ws)"),
                    {"ws": workspaces},
                )
                await conn.execute(
                    text("DELETE FROM public.projects WHERE workspace_id = ANY(:ws)"),
                    {"ws": workspaces},
                )
                await conn.execute(
                    text("DELETE FROM public.workspace_members WHERE workspace_id = ANY(:ws)"),
                    {"ws": workspaces},
                )
                await conn.execute(
                    text("DELETE FROM public.workspaces WHERE id = ANY(:ws)"),
                    {"ws": workspaces},
                )
                await conn.execute(
                    text("DELETE FROM public.users WHERE id = ANY(:uids)"),
                    {"uids": users},
                )
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_terminal_worker_transition_wins_while_cancellation_waits_for_row_lock(monkeypatch):
    """PostgreSQL row locking must refresh the status after a competing terminal commit."""
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, workspace_id, project_id, family_id = (uuid.uuid4() for _ in range(4))
    task_id = uuid.uuid4()
    job_id = None
    seeded = False
    cancel_task = None
    worker_tx = None
    try:
        key_id, secret_hex = await read_isolated_workspace_hmac(ADMIN_URL)
        monkeypatch.setattr(settings, "DATABASE_RLS_HMAC_SECRET", secret_hex)
        monkeypatch.setattr(settings, "DATABASE_RLS_KEY_ID", key_id)
        async with app_engine.connect() as conn:
            db_name, role = (await conn.execute(text("SELECT current_database(), current_user"))).one()
        async with admin_engine.connect() as conn:
            admin_db, is_superuser = (
                await conn.execute(
                    text("SELECT current_database(), rolsuper FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
        assert db_name == admin_db == isolated_test_target(ADMIN_URL)[2], "Refusing to use a non-test database"
        assert role == "storm_app", "The API connection must authenticate as storm_app"
        assert is_superuser, "The isolated fixture connection must be a database administrator"

        async with admin_sessions() as session:
            session.add_all(
                [
                    User(id=user_id, email=f"cancel-lock-{user_id}@example.test", hashed_password="unused", is_active=True),
                    RefreshTokenRecord(
                        user_id=user_id,
                        family_id=family_id,
                        token_hash=uuid.uuid4().hex * 2,
                        expires_at=datetime.now(timezone.utc) + timedelta(days=7),
                    ),
                    Workspace(id=workspace_id, name="Cancellation lock", slug=f"cancel-lock-{workspace_id.hex}"),
                    Project(id=project_id, workspace_id=workspace_id, name="Cancellation lock project"),
                    WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role="researcher", is_active=True),
                ]
            )
            await session.commit()
        seeded = True

        job_id, config_id, event_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        async with admin_engine.begin() as conn:
            await conn.execute(text("""
                INSERT INTO public.research_jobs (
                    id, workspace_id, project_id, created_by_user_id, idempotency_key,
                    topic, engine_type, requires_document_corpus, status, attempt_count
                ) VALUES (
                    :jid, :ws, :pid, :uid, :idem, 'Cancellation row-lock race',
                    'native', false, 'queued', 1
                )
            """), {"jid": job_id, "ws": workspace_id, "pid": project_id, "uid": user_id,
                  "idem": f"cancel-lock-{uuid.uuid4()}"})
            await conn.execute(text("""
                INSERT INTO public.research_execution_configs (
                    id, workspace_id, research_job_id, schema_version, engine_type, config_json, config_sha256
                ) VALUES (:cid, :ws, :jid, 1, 'native', '{}'::jsonb, :sha)
            """), {"cid": config_id, "ws": workspace_id, "jid": job_id, "sha": "a" * 64})
        seeded = True

        async with app_sessions() as submit_session:
            await set_workspace_context(submit_session, workspace_id)
            await set_account_context(
                submit_session,
                user_id=user_id,
                session_id=family_id,
                token_version=1,
                access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            await submit_session.execute(text("""
                INSERT INTO public.outbox_events (
                    id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count
                ) VALUES (
                    :eid, :ws, 'research_jobs', :jid, 'job.dispatch',
                    jsonb_build_object('research_job_id', CAST(:job_id_text AS text)), 'pending', 0
                )
            """), {"eid": event_id, "ws": workspace_id, "jid": job_id, "job_id_text": str(job_id)})
            await submit_session.commit()

        async with admin_engine.connect() as conn:
            bound_event_id = await conn.scalar(
                text("SELECT current_dispatch_event_id FROM public.research_jobs WHERE id = :jid"),
                {"jid": job_id},
            )
            assert bound_event_id == event_id

        async with dispatcher_engine.connect() as dispatcher_conn:
            await dispatcher_conn.execute(text("UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"), {"eid": event_id})
            capability = await dispatcher_conn.scalar(
                text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                {"eid": event_id, "tid": task_id},
            )
            await dispatcher_conn.commit()

        async with worker_engine.connect() as conn:
            worker_tx = await conn.begin()
            await conn.execute(
                text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                {"cap": capability, "tid": str(task_id)},
            )
            generation = await conn.scalar(
                text("SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"),
                {"ws": workspace_id, "jid": job_id, "pid": project_id, "tid": task_id},
            )
            assert generation == 2
            attempt_id = await conn.scalar(
                text("SELECT public.start_research_execution_attempt(:ws, :jid, :gen, 'initial', :tid)"),
                {"ws": workspace_id, "jid": job_id, "gen": generation, "tid": str(task_id)},
            )

            async with app_sessions() as cancel_session:
                await set_workspace_context(cancel_session, workspace_id)
                app_pid = await cancel_session.scalar(text("SELECT pg_backend_pid()"))
                cancel_task = asyncio.create_task(
                    research_service.ResearchService.cancel_research_job(
                        cancel_session, workspace_id, job_id, actor_user_id=user_id
                    )
                )
                deadline = asyncio.get_running_loop().time() + 5
                async with admin_engine.connect() as monitor_conn:
                    while True:
                        waiting = await monitor_conn.scalar(
                            text("SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = :pid AND wait_event_type = 'Lock')"),
                            {"pid": app_pid},
                        )
                        if waiting:
                            break
                        if asyncio.get_running_loop().time() >= deadline:
                            cancel_task.cancel()
                            await worker_tx.rollback()
                            worker_tx = None
                            pytest.fail("Cancellation request did not block on the worker-owned PostgreSQL job row")
                        await asyncio.sleep(0.01)

                completed_at = datetime.now(timezone.utc)
                changed = await conn.execute(
                    text("""
                        UPDATE public.research_jobs
                           SET status = 'completed', completed_at = :now, updated_at = :now
                         WHERE workspace_id = :ws AND id = :jid AND status = 'running'
                           AND attempt_count = :generation AND celery_task_id = :task_id
                    """),
                    {"now": completed_at, "ws": workspace_id, "jid": job_id,
                     "generation": generation, "task_id": str(task_id)},
                )
                assert changed.rowcount == 1
                await conn.execute(
                    text("""
                        INSERT INTO public.activity_events (
                            id, workspace_id, category, event_type, schema_version, occurred_at,
                            actor_type, resource_type, resource_id, related_project_id,
                            resource_label, metadata, idempotency_key
                        ) VALUES (
                            :aid, :ws, 'research', 'research.completed', 1, :now,
                            'worker', 'research_job', :jid, :pid, 'Cancellation row-lock race',
                            '{}'::jsonb, :idem
                        )
                    """),
                    {"aid": uuid.uuid4(), "ws": workspace_id, "now": completed_at,
                     "jid": job_id, "pid": project_id, "idem": uuid.uuid4()},
                )
                await conn.execute(
                    text("SELECT public.finish_research_execution_attempt(:ws, :jid, :aid, :gen, 'completed', NULL, NULL)"),
                    {"ws": workspace_id, "jid": job_id, "aid": attempt_id, "gen": generation},
                )
                await worker_tx.commit()
                worker_tx = None
                with pytest.raises(ConflictError):
                    await asyncio.wait_for(cancel_task, timeout=5)

        async with admin_sessions() as session:
            saved_status = await session.scalar(
                select(ResearchJob.status).where(ResearchJob.id == job_id)
            )
            cancellation_events = await session.scalar(
                select(func.count(ActivityEvent.id)).where(
                    ActivityEvent.workspace_id == workspace_id,
                    ActivityEvent.resource_id == job_id,
                    ActivityEvent.event_type == "research.cancellation_requested",
                )
            )
        assert saved_status == "completed"
        assert cancellation_events == 0
    finally:
        if cancel_task is not None and not cancel_task.done():
            cancel_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cancel_task
        if worker_tx is not None and worker_tx.is_active:
            await worker_tx.rollback()
        if seeded:
            async with admin_engine.begin() as conn:
                await conn.execute(text("DELETE FROM public.notification_delivery_operations WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.user_notifications WHERE user_id = :uid"), {"uid": user_id})
                await conn.execute(text("DELETE FROM public.activity_events WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.research_execution_corpus_documents WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.research_execution_corpora WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.research_execution_attempts WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.research_execution_configs WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("UPDATE public.research_jobs SET current_dispatch_event_id = NULL WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.research_jobs WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.outbox_events WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.projects WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.workspace_members WHERE workspace_id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.workspaces WHERE id = :ws"), {"ws": workspace_id})
                await conn.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
        await worker_engine.dispose()
        await dispatcher_engine.dispose()
        await app_engine.dispose()
        await admin_engine.dispose()
