"""PostgreSQL behavior tests for migration 0039 cancellation notification policy."""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from _isolated_workspace_context import isolated_test_target, set_isolated_workspace_context

ADMIN_URL = os.getenv("STORM_DEF01_ADMIN_DATABASE_URL") or os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
APP_URL = os.getenv("STORM_DEF01_APP_DATABASE_URL") or os.getenv("STORM_SECURITY_APP_DATABASE_URL")
WORKER_URL = os.getenv("STORM_SECURITY_WORKER_DATABASE_URL")
DISPATCHER_URL = os.getenv("STORM_SECURITY_DISPATCHER_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and APP_URL and WORKER_URL and DISPATCHER_URL),
    reason="Set isolated PostgreSQL role URLs for cancellation notification coverage",
)


async def _set_app_workspace(conn, workspace_id: uuid.UUID) -> None:
    await set_isolated_workspace_context(conn, workspace_id, ADMIN_URL)


@pytest.mark.asyncio
async def test_stale_cancel_recovery_keeps_activity_and_creates_no_notification_delivery():
    """Exercise the guarded cancellation transition with the actual Dispatcher role."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    user_id, workspace_id, project_id, job_id = (uuid.uuid4() for _ in range(4))
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    now = datetime.now(timezone.utc)
    try:
        async with admin_engine.begin() as conn:
            db_name, is_superuser = (
                await conn.execute(
                    text("SELECT current_database(), rolsuper FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
            assert db_name == isolated_test_target(ADMIN_URL)[2] and is_superuser
            await conn.execute(
                text("""
                    INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version)
                    VALUES (:uid, :email, 'unused', true, true, 1)
                """),
                {"uid": user_id, "email": f"cancel-notification-{user_id.hex}@example.test"},
            )
            await conn.execute(
                text("INSERT INTO public.workspaces (id, name, slug) VALUES (:ws, 'Cancellation policy', :slug)"),
                {"ws": workspace_id, "slug": f"cancel-policy-{workspace_id.hex}"},
            )
            await conn.execute(
                text("INSERT INTO public.projects (id, workspace_id, name) VALUES (:pid, :ws, 'Cancel policy project')"),
                {"pid": project_id, "ws": workspace_id},
            )
            await conn.execute(
                text("""
                    INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active)
                    VALUES (:mid, :ws, :uid, 'researcher', true)
                """),
                {"mid": uuid.uuid4(), "ws": workspace_id, "uid": user_id},
            )
            await conn.execute(
                text("""
                    INSERT INTO public.research_jobs (
                        id, workspace_id, project_id, created_by_user_id, idempotency_key,
                        topic, engine_type, status, heartbeat_at, updated_at
                    ) VALUES (
                        :jid, :ws, :pid, :uid, :idem, 'stale cancellation policy test',
                        'native', 'cancel_requested', :old, :old
                    )
                """),
                {
                    "jid": job_id,
                    "ws": workspace_id,
                    "pid": project_id,
                    "uid": user_id,
                    "idem": f"cancel-policy-{job_id}",
                    "old": old,
                },
            )

        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_dispatcher"
            recovered = (
                await conn.execute(
                    text("""
                        SELECT research_job_id, resulting_status
                          FROM public.recover_stale_research_jobs(:cutoff, :now, :error, :max_attempts)
                    """),
                    {
                        "cutoff": now - timedelta(minutes=30),
                        "now": now,
                        "error": "sanitized cancellation test",
                        "max_attempts": 3,
                    },
                )
            ).one()
            assert recovered.research_job_id == job_id
            assert recovered.resulting_status == "cancelled"

        async with admin_engine.connect() as conn:
            assert await conn.scalar(
                text("SELECT status FROM public.research_jobs WHERE id = :jid"), {"jid": job_id}
            ) == "cancelled"
            assert await conn.scalar(
                text("""
                    SELECT count(*) FROM public.activity_events
                     WHERE workspace_id = :ws AND resource_id = :jid AND event_type = 'research.cancelled'
                """),
                {"ws": workspace_id, "jid": job_id},
            ) == 1
            assert await conn.scalar(
                text("SELECT count(*) FROM public.notification_delivery_operations WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            ) == 0
            assert await conn.scalar(
                text("""
                    SELECT count(*) FROM public.outbox_events
                     WHERE workspace_id = :ws AND aggregate_type = 'notification_deliveries'
                """),
                {"ws": workspace_id},
            ) == 0
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.notification_delivery_operations WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.user_notifications WHERE user_id = :uid"), {"uid": user_id})
            await conn.execute(text("DELETE FROM public.outbox_events WHERE workspace_id = :ws AND aggregate_type = 'notification_deliveries'"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.activity_events WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.research_jobs WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.projects WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.workspace_members WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.workspaces WHERE id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_worker_capability_finalizes_preclaim_cancellation_without_notification_or_execution():
    """The real Worker role can finalize a bound pre-claim cancellation, but cannot claim it afterward."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    user_id, workspace_id, project_id, job_id, event_id, task_id = (uuid.uuid4() for _ in range(6))
    try:
        async with admin_engine.begin() as conn:
            db_name, is_superuser = (
                await conn.execute(
                    text("SELECT current_database(), rolsuper FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
            assert db_name == isolated_test_target(ADMIN_URL)[2] and is_superuser
            await conn.execute(
                text("""
                    INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version)
                    VALUES (:uid, :email, 'unused', true, true, 1)
                """),
                {"uid": user_id, "email": f"worker-cancel-{user_id.hex}@example.test"},
            )
            await conn.execute(
                text("INSERT INTO public.workspaces (id, name, slug) VALUES (:ws, 'Worker cancellation', :slug)"),
                {"ws": workspace_id, "slug": f"worker-cancel-{workspace_id.hex}"},
            )
            await conn.execute(
                text("INSERT INTO public.projects (id, workspace_id, name) VALUES (:pid, :ws, 'Worker cancel project')"),
                {"pid": project_id, "ws": workspace_id},
            )
            await conn.execute(
                text("""
                    INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active)
                    VALUES (:mid, :ws, :uid, 'researcher', true)
                """),
                {"mid": uuid.uuid4(), "ws": workspace_id, "uid": user_id},
            )
            await conn.execute(
                text("""
                    INSERT INTO public.research_jobs (
                        id, workspace_id, project_id, created_by_user_id, idempotency_key,
                        topic, engine_type, status, attempt_count
                    ) VALUES (
                        :jid, :ws, :pid, :uid, :idem, 'preclaim cancellation test',
                        'native', 'queued', 1
                    )
                """),
                {"jid": job_id, "ws": workspace_id, "pid": project_id, "uid": user_id, "idem": f"worker-cancel-{job_id}"},
            )
            admission_counts = await conn.execute(
                text("SELECT queued_count, executing_count FROM private_security.research_admission_users WHERE user_id = :uid"),
                {"uid": user_id},
            )
            assert admission_counts.one() == (1, 0)

        # Bind the outbox dispatch to the queued job through the normal application trigger.
        async with app_engine.begin() as conn:
            await _set_app_workspace(conn, workspace_id)
            await conn.execute(
                text("""
                    INSERT INTO public.outbox_events (
                        id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count
                    ) VALUES (
                        :eid, :ws, 'research_jobs', :jid, 'job.dispatch',
                        CAST(:payload AS jsonb), 'pending', 0
                    )
                """),
                {"eid": event_id, "ws": workspace_id, "jid": job_id, "payload": '{"research_job_id":"' + str(job_id) + '"}'},
            )

        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_dispatcher"
            await conn.execute(
                text("UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"),
                {"eid": event_id},
            )
            capability = await conn.scalar(
                text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                {"eid": event_id, "tid": task_id},
            )

        # Hold the row as the authenticated app cancellation takes precedence over
        # a Worker claim that is concurrently blocked on the same PostgreSQL row.
        now = datetime.now(timezone.utc)
        async with app_engine.connect() as app_conn:
            app_tx = await app_conn.begin()
            await _set_app_workspace(app_conn, workspace_id)
            await app_conn.execute(
                text("SELECT id FROM public.research_jobs WHERE id = :jid AND status = 'queued' FOR UPDATE"),
                {"jid": job_id},
            )
            async with worker_engine.connect() as claim_conn:
                claim_tx = await claim_conn.begin()
                await claim_conn.execute(
                    text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                    {"cap": capability, "tid": str(task_id)},
                )
                worker_pid = await claim_conn.scalar(text("SELECT pg_backend_pid()"))
                claim_task = asyncio.create_task(
                    claim_conn.scalar(
                        text("SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"),
                        {"ws": workspace_id, "jid": job_id, "pid": project_id, "tid": task_id},
                    )
                )
                deadline = asyncio.get_running_loop().time() + 5
                async with admin_engine.connect() as monitor_conn:
                    while True:
                        waiting = await monitor_conn.scalar(
                            text("""
                                SELECT EXISTS (
                                    SELECT 1 FROM pg_stat_activity
                                     WHERE pid = :pid AND wait_event_type = 'Lock'
                                )
                            """),
                            {"pid": worker_pid},
                        )
                        if waiting:
                            break
                        if asyncio.get_running_loop().time() >= deadline:
                            claim_task.cancel()
                            await app_tx.rollback()
                            await claim_tx.rollback()
                            pytest.fail("Worker claim did not block on the app-locked research job")
                        await asyncio.sleep(0.01)

                changed = await app_conn.execute(
                    text("""
                        UPDATE public.research_jobs SET status = 'cancel_requested', updated_at = :now
                         WHERE id = :jid AND workspace_id = :ws AND status = 'queued'
                    """),
                    {"jid": job_id, "ws": workspace_id, "now": now},
                )
                assert changed.rowcount == 1
                await app_tx.commit()
                async with admin_engine.connect() as admission_conn:
                    admission_counts = await admission_conn.execute(
                        text("SELECT queued_count, executing_count FROM private_security.research_admission_users WHERE user_id = :uid"),
                        {"uid": user_id},
                    )
                    assert admission_counts.one() == (0, 1)
                with pytest.raises(DBAPIError):
                    await asyncio.wait_for(claim_task, timeout=5)
                await claim_tx.rollback()

        # Use the real signed dispatch capability under storm_worker, without claiming an attempt.
        async with worker_engine.begin() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_worker"
            await conn.execute(
                text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                {"cap": capability, "tid": str(task_id)},
            )
            await conn.execute(
                text("""
                    INSERT INTO public.activity_events (
                        id, workspace_id, category, event_type, schema_version, occurred_at,
                        actor_type, resource_type, resource_id, related_project_id,
                        resource_label, metadata, idempotency_key
                    ) VALUES (
                        :aid, :ws, 'research', 'research.cancelled', 1, :now,
                        'worker', 'research_job', :jid, :pid,
                        'preclaim cancellation test', '{}'::jsonb, :idem
                    )
                """),
                {"aid": uuid.uuid4(), "ws": workspace_id, "now": now, "jid": job_id,
                 "pid": project_id, "idem": uuid.uuid4()},
            )
            finalized = await conn.execute(
                text("""
                    UPDATE public.research_jobs
                       SET status = 'cancelled', completed_at = :now, updated_at = :now
                     WHERE id = :jid AND workspace_id = :ws
                       AND status = 'cancel_requested' AND attempt_count = 1
                """),
                {"jid": job_id, "ws": workspace_id, "now": now},
            )
            assert finalized.rowcount == 1

        async with admin_engine.connect() as admission_conn:
            assert await admission_conn.scalar(
                text("SELECT count(*) FROM private_security.research_admission_users WHERE user_id = :uid"),
                {"uid": user_id},
            ) == 0

        # A subsequent claim with the same ticket must fail because cancellation is terminal.
        with pytest.raises(DBAPIError):
            async with worker_engine.begin() as conn:
                await conn.execute(
                    text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                    {"cap": capability, "tid": str(task_id)},
                )
                await conn.execute(
                    text("SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"),
                    {"ws": workspace_id, "jid": job_id, "pid": project_id, "tid": task_id},
                )

        async with admin_engine.connect() as conn:
            assert await conn.scalar(
                text("SELECT status FROM public.research_jobs WHERE id = :jid"), {"jid": job_id}
            ) == "cancelled"
            assert await conn.scalar(
                text("SELECT attempt_count FROM public.research_jobs WHERE id = :jid"), {"jid": job_id}
            ) == 1
            assert await conn.scalar(
                text("""
                    SELECT count(*) FROM public.research_execution_attempts
                     WHERE workspace_id = :ws AND research_job_id = :jid
                """),
                {"ws": workspace_id, "jid": job_id},
            ) == 0
            assert await conn.scalar(
                text("""
                    SELECT count(*) FROM public.activity_events
                     WHERE workspace_id = :ws AND resource_id = :jid AND event_type = 'research.cancelled'
                """),
                {"ws": workspace_id, "jid": job_id},
            ) == 1
            assert await conn.scalar(
                text("SELECT count(*) FROM public.notification_delivery_operations WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            ) == 0
            assert await conn.scalar(
                text("""
                    SELECT count(*) FROM public.outbox_events
                     WHERE workspace_id = :ws AND aggregate_type = 'notification_deliveries'
                """),
                {"ws": workspace_id},
            ) == 0
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.notification_delivery_operations WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.user_notifications WHERE user_id = :uid"), {"uid": user_id})
            await conn.execute(text("DELETE FROM public.activity_events WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.research_jobs WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.outbox_events WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.projects WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.workspace_members WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.workspaces WHERE id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})
        await dispatcher_engine.dispose()
        await worker_engine.dispose()
        await app_engine.dispose()
        await admin_engine.dispose()
