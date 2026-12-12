"""Behavioral PostgreSQL coverage for the 0038 notification SQL corrections.

Requires an isolated database upgraded through 0038 and configured Dispatcher
and Worker roles. These tests are source-only in this remediation batch.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

ADMIN_URL = os.getenv("STORM_DEF01_ADMIN_DATABASE_URL") or os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
DISPATCHER_URL = os.getenv("STORM_SECURITY_DISPATCHER_DATABASE_URL")
WORKER_URL = os.getenv("STORM_SECURITY_WORKER_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and DISPATCHER_URL and WORKER_URL),
    reason="Isolated notification PostgreSQL role URLs are not configured",
)


async def _seed_failed_research_notification(admin_engine, dispatcher_engine):
    """Use the guarded stale-research transition to create a genuine delivery obligation."""
    from app.db.models.identity import User
    from app.db.models.projects import Project
    from app.db.models.research import ResearchJob
    from app.db.models.workspaces import Workspace, WorkspaceMember

    user_id, workspace_id, project_id, job_id = (uuid.uuid4() for _ in range(4))
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    now = datetime.now(timezone.utc)
    async with admin_engine.begin() as conn:
        await conn.execute(User.__table__.insert().values(
            id=user_id,
            email=f"delivery-sql-{user_id.hex}@example.test",
            hashed_password="unused",
            is_active=True,
            is_verified=True,
            token_version=1,
        ))
        await conn.execute(Workspace.__table__.insert().values(
            id=workspace_id, name="Delivery SQL regression", slug=f"ds-{workspace_id.hex}",
        ))
        await conn.execute(Project.__table__.insert().values(
            id=project_id, workspace_id=workspace_id, name="Delivery SQL project",
        ))
        await conn.execute(WorkspaceMember.__table__.insert().values(
            workspace_id=workspace_id, user_id=user_id, role="researcher", is_active=True,
        ))
        await conn.execute(ResearchJob.__table__.insert().values(
            id=job_id,
            workspace_id=workspace_id,
            project_id=project_id,
            created_by_user_id=user_id,
            idempotency_key=f"delivery-sql-{job_id}",
            topic="notification retry regression",
            engine_type="native",
            status="running",
            attempt_count=2,
            heartbeat_at=old,
            updated_at=old,
            celery_task_id="stale-delivery-test",
        ))

    async with dispatcher_engine.begin() as conn:
        assert await conn.scalar(text("SELECT session_user")) == "storm_dispatcher"
        result = (await conn.execute(text(
            "SELECT research_job_id, resulting_status "
            "FROM public.recover_stale_research_jobs(:cutoff, :now, :error, :max_attempts)"
        ), {
            "cutoff": now - timedelta(minutes=30),
            "now": now,
            "error": "sanitized delivery SQL test",
            "max_attempts": 1,
        })).one()
        assert result.research_job_id == job_id
        assert result.resulting_status == "failed"

    async with admin_engine.connect() as conn:
        row = (await conn.execute(text("""
            SELECT o.id AS delivery_id, o.outbox_event_id AS event_id
              FROM public.notification_delivery_operations o
              JOIN public.activity_events a ON a.id = o.activity_event_id
             WHERE o.workspace_id = :workspace_id
               AND a.resource_id = :job_id
               AND a.event_type = 'research.failed'
        """), {"workspace_id": workspace_id, "job_id": job_id})).one()
    return user_id, workspace_id, project_id, job_id, row.delivery_id, row.event_id


async def _cleanup_seed(admin_engine, ids):
    user_id, workspace_id, project_id, job_id, delivery_id, event_id = ids
    async with admin_engine.begin() as conn:
        # The isolated admin fixture is a superuser and may clean up test-owned rows.
        await conn.execute(text(
            "DELETE FROM public.notification_delivery_operations WHERE id = :id"
        ), {"id": delivery_id})
        await conn.execute(text(
            "DELETE FROM public.outbox_events WHERE id = :id"
        ), {"id": event_id})
        await conn.execute(text(
            "DELETE FROM public.activity_events WHERE workspace_id = :id"
        ), {"id": workspace_id})
        await conn.execute(text(
            "DELETE FROM public.research_jobs WHERE id = :id"
        ), {"id": job_id})
        await conn.execute(text(
            "DELETE FROM public.projects WHERE id = :id"
        ), {"id": project_id})
        await conn.execute(text(
            "DELETE FROM public.workspace_members WHERE workspace_id = :id"
        ), {"id": workspace_id})
        await conn.execute(text(
            "DELETE FROM public.workspaces WHERE id = :id"
        ), {"id": workspace_id})
        await conn.execute(text(
            "DELETE FROM public.users WHERE id = :id"
        ), {"id": user_id})


@pytest.mark.asyncio
async def test_0038_worker_failure_branch_schedules_bounded_retry_with_authorized_capability():
    """Exercise fail_notification_delivery_operation through a DB-issued task ticket."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    ids = None
    try:
        ids = await _seed_failed_research_notification(admin_engine, dispatcher_engine)
        _, _, _, _, delivery_id, event_id = ids
        task_id = uuid.uuid4()

        async with admin_engine.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            await conn.execute(text("""
                UPDATE public.outbox_events
                   SET status = 'processing', updated_at = pg_catalog.clock_timestamp()
                 WHERE id = :event_id
            """), {"event_id": event_id})

        async with dispatcher_engine.begin() as conn:
            ticket = await conn.scalar(text(
                "SELECT public.issue_notification_delivery_capability(:event_id, :task_id)"
            ), {"event_id": event_id, "task_id": task_id})
            assert isinstance(ticket, str) and ticket

        async with worker_engine.begin() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_worker"
            await conn.scalar(text(
                "SELECT public.establish_notification_delivery_context(:ticket, :task_id)"
            ), {"ticket": ticket, "task_id": str(task_id)})
            claim = await conn.scalar(text(
                "SELECT public.claim_notification_delivery_operation(:delivery_id)"
            ), {"delivery_id": delivery_id})
            assert claim is not None
            state = await conn.scalar(text(
                "SELECT public.fail_notification_delivery_operation(:delivery_id, 'other')"
            ), {"delivery_id": delivery_id})
            assert state == "retryable"

        async with admin_engine.connect() as conn:
            operation = (await conn.execute(text("""
                SELECT status, attempt_count, max_attempts, failure_code, retry_after
                  FROM public.notification_delivery_operations WHERE id = :delivery_id
            """), {"delivery_id": delivery_id})).one()
            assert operation.status == "retryable"
            assert operation.attempt_count == 1
            assert operation.attempt_count < operation.max_attempts
            assert operation.failure_code == "other"
            delay = (operation.retry_after - datetime.now(timezone.utc)).total_seconds()
            assert 0 < delay <= 30
    finally:
        if ids is not None:
            await _cleanup_seed(admin_engine, ids)
        await worker_engine.dispose()
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_0038_dispatcher_reconciliation_caps_redispatch_count():
    """Exercise the published-event reconciliation branch and its LEAST upper bound."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    ids = None
    try:
        ids = await _seed_failed_research_notification(admin_engine, dispatcher_engine)
        _, _, _, _, delivery_id, event_id = ids
        stale_time = datetime.now(timezone.utc) - timedelta(hours=1)
        task_id = uuid.uuid4()
        async with admin_engine.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            await conn.execute(text("""
                UPDATE public.notification_delivery_operations
                   SET retry_after = :stale_time
                 WHERE id = :delivery_id
            """), {"stale_time": stale_time, "delivery_id": delivery_id})
            await conn.execute(text("""
                UPDATE public.outbox_events
                   SET status = 'published', published_at = :stale_time,
                       authorized_task_id = :task_id, authorized_generation = 1,
                       capability_issued_at = :stale_time,
                       capability_expires_at = :stale_time,
                       updated_at = :stale_time
                 WHERE id = :event_id
            """), {"stale_time": stale_time, "task_id": task_id, "event_id": event_id})

        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_dispatcher"
            changed = await conn.scalar(text(
                "SELECT public.reconcile_notification_delivery_dispatches(1, 30)"
            ))
            assert changed == 1

        async with admin_engine.connect() as conn:
            event = (await conn.execute(text(
                "SELECT status, redispatch_count FROM public.outbox_events WHERE id = :id"
            ), {"id": event_id})).one()
            assert event.status == "pending"
            assert event.redispatch_count == 1
    finally:
        if ids is not None:
            await _cleanup_seed(admin_engine, ids)
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_0038_preserves_effective_function_signatures_owners_and_security_attributes():
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            rows = (await conn.execute(text("""
                SELECT p.oid::regprocedure::text AS signature,
                       pg_catalog.pg_get_userbyid(p.proowner) AS owner,
                       p.provolatile, p.prosecdef, p.proconfig, p.prosrc,
                       has_function_privilege('storm_app', p.oid, 'EXECUTE') AS app_exec,
                       has_function_privilege('storm_worker', p.oid, 'EXECUTE') AS worker_exec,
                       has_function_privilege('storm_dispatcher', p.oid, 'EXECUTE') AS dispatcher_exec,
                       NOT EXISTS (
                           SELECT 1 FROM pg_catalog.aclexplode(
                               COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))
                           ) acl
                           WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
                       ) AS public_exec_revoked
                  FROM pg_catalog.pg_proc p
                  JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                 WHERE n.nspname = 'public'
                   AND p.proname IN ('fail_notification_delivery_operation',
                                     'reconcile_notification_delivery_dispatches')
                 ORDER BY p.proname
            """)).all())
            assert [row.signature.replace(" ", "").rsplit(".", 1)[-1] for row in rows] == [
                "fail_notification_delivery_operation(uuid,text)",
                "reconcile_notification_delivery_dispatches(integer,integer)",
            ]
            assert all(row.owner == "storm_schema_owner" for row in rows)
            assert all(row.provolatile == "v" and row.prosecdef for row in rows)
            assert all("search_path=pg_catalog, public, private_security, pg_temp" in row.proconfig for row in rows)
            assert rows[0].worker_exec and not rows[0].dispatcher_exec
            assert rows[1].dispatcher_exec and not rows[1].worker_exec
            assert all(not row.app_exec for row in rows)
            assert all(row.public_exec_revoked for row in rows)
            assert all("pg_catalog.least" not in row.prosrc.lower() for row in rows)
    finally:
        await admin_engine.dispose()
