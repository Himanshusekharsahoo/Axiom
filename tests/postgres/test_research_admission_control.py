"""PostgreSQL coverage for durable research admission."""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.exceptions import ConflictError
from app.db.models.identity import RefreshTokenRecord, User
from app.db.models.projects import Project
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.db.session import set_account_context, set_workspace_context
from app.modules.research.schemas import ResearchJobCreate
from app.modules.research.service import ResearchService
from _isolated_workspace_context import isolated_test_target, read_isolated_workspace_hmac

APP_URL = os.getenv("STORM_DEF02_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_DEF02_ADMIN_DATABASE_URL")
WORKER_URL = os.getenv("STORM_SECURITY_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not all((APP_URL, ADMIN_URL, WORKER_URL)),
    reason="Set isolated app, administrator, and worker PostgreSQL role URLs",
)


def _require_test_endpoint(url: str) -> None:
    isolated_test_target(url)


@pytest.mark.asyncio
async def test_simultaneous_cross_workspace_submissions_share_per_user_capacity(monkeypatch):
    """The same account cannot race past its queue limit from separate workspaces."""
    for url in (APP_URL, ADMIN_URL, WORKER_URL):
        _require_test_endpoint(url)
    key_id, secret_hex = await read_isolated_workspace_hmac(ADMIN_URL)
    monkeypatch.setattr(settings, "DATABASE_RLS_HMAC_SECRET", secret_hex)
    monkeypatch.setattr(settings, "DATABASE_RLS_KEY_ID", key_id)
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", True)
    monkeypatch.setattr(settings, "RESEARCH_MAX_QUEUED_PER_USER", 1)

    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False, autoflush=False)
    admin_sessions = async_sessionmaker(admin_engine, expire_on_commit=False)
    user_id, family_id = uuid.uuid4(), uuid.uuid4()
    workspace_ids = [uuid.uuid4(), uuid.uuid4()]
    project_ids = [uuid.uuid4(), uuid.uuid4()]
    job_ids: list[uuid.UUID] = []
    seeded = False
    try:
        async with admin_engine.connect() as conn:
            initial_global_queue = await conn.scalar(text(
                "SELECT queued_count FROM private_security.research_admission_global WHERE singleton = true"
            ))
        assert initial_global_queue is not None
        monkeypatch.setattr(settings, "RESEARCH_MAX_QUEUED_GLOBAL", initial_global_queue + 1)
        async with admin_sessions() as session:
            session.add_all([
                User(id=user_id, email=f"admission-{user_id.hex}@example.test", hashed_password="unused", is_active=True, is_verified=True),
                RefreshTokenRecord(
                    user_id=user_id, family_id=family_id,
                    token_hash=uuid.uuid4().hex * 2,
                    expires_at=datetime.now(timezone.utc) + timedelta(days=1),
                ),
                Workspace(id=workspace_ids[0], name="Admission A", slug=f"admission-a-{workspace_ids[0].hex}"),
                Workspace(id=workspace_ids[1], name="Admission B", slug=f"admission-b-{workspace_ids[1].hex}"),
                WorkspaceMember(id=uuid.uuid4(), workspace_id=workspace_ids[0], user_id=user_id, role="researcher", is_active=True),
                WorkspaceMember(id=uuid.uuid4(), workspace_id=workspace_ids[1], user_id=user_id, role="researcher", is_active=True),
                Project(id=project_ids[0], workspace_id=workspace_ids[0], name="Admission project A"),
                Project(id=project_ids[1], workspace_id=workspace_ids[1], name="Admission project B"),
            ])
            await session.commit()
        seeded = True

        async def submit(index: int):
            async with app_sessions() as session:
                await set_workspace_context(session, workspace_ids[index])
                await set_account_context(
                    session,
                    user_id=user_id,
                    session_id=family_id,
                    token_version=1,
                    access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
                )
                try:
                    job = await ResearchService.create_research_job_atomic(
                        session,
                        workspace_ids[index],
                        User(id=user_id, email=f"admission-{user_id.hex}@example.test", hashed_password="unused", is_active=True),
                        ResearchJobCreate(
                            project_id=project_ids[index],
                            topic=f"Concurrent admission {index}",
                            # Queue admission is independent of Native corpus capture;
                            # legacy jobs avoid publishing immutable corpus rows in this fixture.
                            engine_type="storm",
                        ),
                    )
                    return job.id, index
                except ConflictError as exc:
                    await session.rollback()
                    assert exc.error_code == "RESEARCH_CAPACITY_REACHED"
                    return exc

        outcomes = await asyncio.gather(submit(0), submit(1))
        successful = [value for value in outcomes if isinstance(value, tuple)]
        rejected = [value for value in outcomes if isinstance(value, ConflictError)]
        assert len(successful) == 1
        assert len(rejected) == 1
        admitted_job_id, admitted_index = successful[0]
        job_ids.append(admitted_job_id)

        # The same row now fills the global queue; a separate account-level
        # allowance must not bypass the global PostgreSQL admission ceiling.
        monkeypatch.setattr(settings, "RESEARCH_MAX_QUEUED_PER_USER", 100)
        monkeypatch.setattr(settings, "RESEARCH_MAX_QUEUED_GLOBAL", initial_global_queue + 1)
        globally_rejected = await submit(1 - admitted_index)
        assert isinstance(globally_rejected, ConflictError)
        assert globally_rejected.error_code == "RESEARCH_CAPACITY_REACHED"
    finally:
        if seeded:
            async with admin_engine.begin() as conn:
                for job_id in job_ids:
                    await conn.execute(text("DELETE FROM public.outbox_events WHERE aggregate_id = :id"), {"id": job_id})
                    await conn.execute(text("DELETE FROM public.activity_events WHERE resource_id = :id"), {"id": job_id})
                    await conn.execute(text("DELETE FROM public.research_execution_corpus_documents WHERE research_job_id = :id"), {"id": job_id})
                    await conn.execute(text("DELETE FROM public.research_execution_corpora WHERE research_job_id = :id"), {"id": job_id})
                    await conn.execute(text("DELETE FROM public.research_execution_configs WHERE research_job_id = :id"), {"id": job_id})
                    await conn.execute(text("DELETE FROM public.research_jobs WHERE id = :id"), {"id": job_id})
                for project_id in project_ids:
                    await conn.execute(text("DELETE FROM public.projects WHERE id = :id"), {"id": project_id})
                for workspace_id in workspace_ids:
                    await conn.execute(text("DELETE FROM public.workspaces WHERE id = :id"), {"id": workspace_id})
                await conn.execute(text("DELETE FROM public.refresh_token_records WHERE user_id = :id"), {"id": user_id})
                await conn.execute(text("DELETE FROM public.users WHERE id = :id"), {"id": user_id})
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_worker_role_cannot_invoke_submission_admission():
    _require_test_endpoint(WORKER_URL)
    _require_test_endpoint(ADMIN_URL)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            assert await conn.scalar(text("SELECT to_regprocedure('public.admit_research_submission(uuid,integer,integer)') IS NOT NULL")) is True
            assert await conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0048_fix_research_admission_counter_adjustment"
        async with worker_engine.connect() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_worker"
            with pytest.raises(DBAPIError):
                await conn.execute(
                    text("SELECT public.admit_research_submission(:user_id, 1, 1)"),
                    {"user_id": uuid.uuid4()},
                )
            await conn.rollback()
            with pytest.raises(DBAPIError):
                await conn.execute(
                    text("SELECT public.admit_research_execution(:job_id, :task_id, 1, 1)"),
                    {"job_id": uuid.uuid4(), "task_id": uuid.uuid4()},
                )
            await conn.rollback()
    finally:
        await worker_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_research_admission_counter_adjustment_lifecycle_and_underflow_rollback():
    """Existing-row decrements avoid invalid UPSERT inputs and remain atomic with job changes."""
    _require_test_endpoint(ADMIN_URL)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    user_id, second_user_id, workspace_id, project_id = (uuid.uuid4() for _ in range(4))
    first_job_id, second_job_id, recreated_job_id = (uuid.uuid4() for _ in range(3))

    try:
        async with admin_engine.connect() as conn:
            transaction = await conn.begin()
            try:
                identity = (await conn.execute(text(
                    "SELECT current_database(), current_user, rolsuper "
                    "FROM pg_roles WHERE rolname = current_user"
                ))).one()
                assert identity == (isolated_test_target(ADMIN_URL)[2], "postgres", True)
                global_before = (await conn.execute(text(
                    "SELECT queued_count, executing_count "
                    "FROM private_security.research_admission_global WHERE singleton = true"
                ))).one()

                for uid, label in ((user_id, "counter-a"), (second_user_id, "counter-b")):
                    await conn.execute(text("""
                        INSERT INTO public.users (
                            id, email, hashed_password, is_active, is_verified, token_version
                        ) VALUES (:uid, :email, 'unused', true, true, 1)
                    """), {"uid": uid, "email": f"{label}-{uid.hex}@example.test"})
                await conn.execute(text("""
                    INSERT INTO public.workspaces (id, name, slug)
                    VALUES (:ws, 'Admission Counter Regression', :slug)
                """), {"ws": workspace_id, "slug": f"admission-counter-{workspace_id.hex}"})
                await conn.execute(text("""
                    INSERT INTO public.projects (id, workspace_id, name)
                    VALUES (:pid, :ws, 'Admission Counter Regression')
                """), {"pid": project_id, "ws": workspace_id})
                for jid, uid, label in (
                    (first_job_id, user_id, "first queued job"),
                    (second_job_id, user_id, "second queued job"),
                ):
                    await conn.execute(text("""
                        INSERT INTO public.research_jobs (
                            id, workspace_id, project_id, created_by_user_id, idempotency_key,
                            topic, engine_type, status, attempt_count
                        ) VALUES (
                            :jid, :ws, :pid, :uid, :idem, :topic,
                            'native', 'queued', 1
                        )
                    """), {
                        "jid": jid, "ws": workspace_id, "pid": project_id, "uid": uid,
                        "idem": f"admission-counter-{jid}", "topic": label,
                    })

                async def per_user(uid):
                    row = (await conn.execute(text("""
                        SELECT queued_count, executing_count
                        FROM private_security.research_admission_users WHERE user_id = :uid
                    """), {"uid": uid})).one_or_none()
                    return row

                async def global_counts():
                    return (await conn.execute(text("""
                        SELECT queued_count, executing_count
                        FROM private_security.research_admission_global WHERE singleton = true
                    """))).one()

                # First insert initializes a user row; the next increments it.
                assert await per_user(user_id) == (2, 0)
                assert await global_counts() == (global_before.queued_count + 2, global_before.executing_count)

                # An UPDATE that stays in the queued category is a zero delta.
                await conn.execute(text("""
                    UPDATE public.research_jobs SET status = 'queued' WHERE id = :jid
                """), {"jid": first_job_id})
                assert await per_user(user_id) == (2, 0)

                # Ownership changes move the queued contribution atomically.
                await conn.execute(text("""
                    UPDATE public.research_jobs SET created_by_user_id = :new_uid
                    WHERE id = :jid
                """), {"new_uid": second_user_id, "jid": second_job_id})
                assert await per_user(user_id) == (1, 0)
                assert await per_user(second_user_id) == (1, 0)
                assert await global_counts() == (global_before.queued_count + 2, global_before.executing_count)

                # Emulate an under-counted user row inside a savepoint. The
                # attempted delete must fail closed and roll back the global
                # decrement and the research-job delete with it.
                with pytest.raises(DBAPIError):
                    async with conn.begin_nested():
                        await conn.execute(text("""
                            DELETE FROM private_security.research_admission_users
                            WHERE user_id = :uid
                        """), {"uid": user_id})
                        await conn.execute(text(
                            "DELETE FROM public.research_jobs WHERE id = :jid"
                        ), {"jid": first_job_id})
                assert await per_user(user_id) == (1, 0)
                assert await global_counts() == (global_before.queued_count + 2, global_before.executing_count)
                assert await conn.scalar(text(
                    "SELECT count(*) FROM public.research_jobs WHERE id = :jid"
                ), {"jid": first_job_id}) == 1

                with pytest.raises(DBAPIError):
                    async with conn.begin_nested():
                        await conn.execute(text("""
                            UPDATE private_security.research_admission_users
                            SET queued_count = 0 WHERE user_id = :uid
                        """), {"uid": user_id})
                        await conn.execute(text(
                            "DELETE FROM public.research_jobs WHERE id = :jid"
                        ), {"jid": first_job_id})
                assert await per_user(user_id) == (1, 0)
                assert await global_counts() == (global_before.queued_count + 2, global_before.executing_count)
                assert await conn.scalar(text(
                    "SELECT count(*) FROM public.research_jobs WHERE id = :jid"
                ), {"jid": first_job_id}) == 1

                # A valid queued decrement updates the existing row; deleting
                # its final contribution removes the zero-count user row.
                await conn.execute(text(
                    "DELETE FROM public.research_jobs WHERE id = :jid"
                ), {"jid": first_job_id})
                assert await per_user(user_id) is None
                assert await global_counts() == (global_before.queued_count + 1, global_before.executing_count)

                # Queued -> running applies (-1,+1); deleting the executing
                # job applies (0,-1) and removes its zero-count row.
                await conn.execute(text(
                    "UPDATE public.research_jobs SET status = 'running' WHERE id = :jid"
                ), {"jid": second_job_id})
                assert await per_user(second_user_id) == (0, 1)
                assert await global_counts() == (global_before.queued_count, global_before.executing_count + 1)
                await conn.execute(text(
                    "DELETE FROM public.research_jobs WHERE id = :jid"
                ), {"jid": second_job_id})
                assert await per_user(second_user_id) is None
                assert await global_counts() == global_before

                # A later positive contribution recreates a deleted user row.
                await conn.execute(text("""
                    INSERT INTO public.research_jobs (
                        id, workspace_id, project_id, created_by_user_id, idempotency_key,
                        topic, engine_type, status, attempt_count
                    ) VALUES (
                        :jid, :ws, :pid, :uid, :idem, 'recreated row',
                        'native', 'queued', 1
                    )
                """), {
                    "jid": recreated_job_id, "ws": workspace_id, "pid": project_id,
                    "uid": user_id, "idem": f"admission-counter-{recreated_job_id}",
                })
                assert await per_user(user_id) == (1, 0)
                await conn.execute(text(
                    "DELETE FROM public.research_jobs WHERE id = :jid"
                ), {"jid": recreated_job_id})
                assert await per_user(user_id) is None
                assert await global_counts() == global_before
            finally:
                await transaction.rollback()
    finally:
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_research_admission_adjustment_function_security_contract():
    """The replacement retains the private SECURITY DEFINER execution boundary."""
    _require_test_endpoint(ADMIN_URL)
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            row = (await conn.execute(text("""
                SELECT pg_catalog.pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig,
                       has_function_privilege('storm_app', p.oid, 'EXECUTE'),
                       has_function_privilege('storm_worker', p.oid, 'EXECUTE'),
                       has_function_privilege('storm_dispatcher', p.oid, 'EXECUTE'),
                       EXISTS (
                           SELECT 1 FROM pg_catalog.aclexplode(
                               COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))
                           ) acl
                           WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
                       )
                  FROM pg_catalog.pg_proc p
                  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                 WHERE n.nspname = 'private_security'
                   AND p.proname = 'adjust_research_admission_counts'
                   AND p.oid =
                       'private_security.adjust_research_admission_counts(uuid,integer,integer)'::regprocedure
             """))).one()
            owner, security_definer, config, app_exec, worker_exec, dispatcher_exec, public_exec = row
            assert owner == "storm_schema_owner"
            assert security_definer is True
            assert "search_path=pg_catalog, public, private_security, pg_temp" in config
            assert not app_exec and not worker_exec and not dispatcher_exec and not public_exec
    finally:
        await admin_engine.dispose()
