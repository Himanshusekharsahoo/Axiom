"""PostgreSQL security checks against an isolated, already-migrated test database.

Provision two pending outbox events and two stale jobs in different workspaces. Transition
tests mutate only these disposable fixture rows.
"""
import os
import uuid
import asyncio
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

APP_URL = os.getenv("STORM_SECURITY_APP_DATABASE_URL")
DISPATCHER_URL = os.getenv("STORM_SECURITY_DISPATCHER_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
WORKSPACE_A = os.getenv("STORM_SECURITY_WORKSPACE_A")
OUTBOX_A = os.getenv("STORM_SECURITY_OUTBOX_A")
OUTBOX_B = os.getenv("STORM_SECURITY_OUTBOX_B")
JOB_A = os.getenv("STORM_SECURITY_JOB_A")
JOB_B = os.getenv("STORM_SECURITY_JOB_B")
REQUIRED = (APP_URL, DISPATCHER_URL, ADMIN_URL, WORKSPACE_A, OUTBOX_A, OUTBOX_B, JOB_A, JOB_B)
pytestmark = pytest.mark.skipif(not all(REQUIRED), reason="PostgreSQL security fixture is not configured")


def _uuid(value: str) -> uuid.UUID:
    return uuid.UUID(value)


@pytest.mark.asyncio
async def test_application_role_cannot_impersonate_dispatcher_or_cross_tenants():
    engine = create_async_engine(APP_URL)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.is_internal_dispatcher', 'true', true)"))
            for table, first_id, second_id in (
                ("outbox_events", OUTBOX_A, OUTBOX_B),
                ("research_jobs", JOB_A, JOB_B),
            ):
                result = await conn.execute(
                    text(f"SELECT count(*) FROM public.{table} WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                    {"a": first_id, "b": second_id},
                )
                assert result.scalar_one() == 0

            # Under DEF-01, setting GUC alone returns 0 rows
            await conn.execute(text("SELECT set_config('app.current_workspace_id', :workspace, true)"), {"workspace": WORKSPACE_A})
            unauth_result = await conn.execute(
                text("SELECT count(*) FROM public.research_jobs WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                {"a": JOB_A, "b": JOB_B},
            )
            assert unauth_result.scalar_one() == 0, "GUC alone must not grant access"

            # With valid capability context, authorized workspace row is visible
            from app.core.config import settings
            from app.core.security import generate_workspace_capability
            tok, exp, nnc, kid = generate_workspace_capability(uuid.UUID(WORKSPACE_A), settings.DATABASE_RLS_HMAC_SECRET, settings.DATABASE_RLS_KEY_ID)
            await conn.execute(
                text("""
                    SELECT pg_catalog.set_config('app.current_workspace_id', :workspace, true),
                           pg_catalog.set_config('app.workspace_capability_token', :tok, true),
                           pg_catalog.set_config('app.workspace_token_expiry', :exp, true),
                           pg_catalog.set_config('app.workspace_token_nonce', :nnc, true),
                           pg_catalog.set_config('app.workspace_key_id', :kid, true)
                """),
                {"workspace": WORKSPACE_A, "tok": tok, "exp": exp, "nnc": nnc, "kid": kid},
            )
            result = await conn.execute(
                text("SELECT id FROM public.research_jobs WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                {"a": JOB_A, "b": JOB_B},
            )
            assert result.scalars().all() == [_uuid(JOB_A)]
        for statement in (
            "SET ROLE storm_dispatcher",
            "SET ROLE storm_schema_owner",
            "ALTER TABLE public.outbox_events DISABLE ROW LEVEL SECURITY",
            "ALTER TABLE public.outbox_events OWNER TO storm_app",
        ):
            async with engine.connect() as conn:
                with pytest.raises(DBAPIError):
                    await conn.execute(text(statement))
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_dispatcher_role_is_narrow_and_can_read_pending_events():
    engine = create_async_engine(DISPATCHER_URL)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(
                text("SELECT id FROM public.outbox_events WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid)) AND status = 'pending' ORDER BY id"),
                {"a": OUTBOX_A, "b": OUTBOX_B},
            )
            assert set(result.scalars().all()) == {_uuid(OUTBOX_A), _uuid(OUTBOX_B)}
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                result = await conn.execute(
                    text("UPDATE public.outbox_events SET status = 'processing' WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid)) AND status = 'pending' RETURNING id"),
                    {"a": OUTBOX_A, "b": OUTBOX_B},
                )
                assert set(result.scalars().all()) == {_uuid(OUTBOX_A), _uuid(OUTBOX_B)}
            finally:
                await transaction.rollback()
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("SELECT id FROM public.citations LIMIT 1"))
        for table in ("documents", "research_artifacts", "users", "audit_logs"):
            async with engine.connect() as conn:
                with pytest.raises(DBAPIError):
                    await conn.execute(text(f"SELECT id FROM public.{table} LIMIT 1"))
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("SELECT topic, outline FROM public.research_jobs LIMIT 1"))
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(
                    text("UPDATE public.research_jobs SET status='failed' WHERE id=CAST(:job AS uuid)"),
                    {"job": JOB_A},
                )
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(
                    text("UPDATE public.research_jobs SET topic='forbidden' WHERE id=CAST(:job AS uuid)"),
                    {"job": JOB_A},
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_dispatcher_cannot_write_terminal_outbox_state_directly():
    from datetime import datetime, timezone
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    from app.db.models.outbox import OutboxEvent

    admin = create_async_engine(ADMIN_URL)
    dispatcher = create_async_engine(DISPATCHER_URL)
    sessions = async_sessionmaker(dispatcher, class_=AsyncSession, expire_on_commit=False)
    try:
        async with admin.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET status='processing' WHERE id=CAST(:id AS uuid)"),
                {"id": OUTBOX_B},
            )
        async with sessions() as session:
            with pytest.raises(DBAPIError) as error:
                await session.execute(
                    update(OutboxEvent)
                    .where(OutboxEvent.id == _uuid(OUTBOX_B))
                    .values(status="published", published_at=datetime.now(timezone.utc))
                )
            assert error.value.orig.sqlstate == "42501"
            await session.rollback()
        async with admin.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET status='pending' WHERE id=CAST(:id AS uuid)"),
                {"id": OUTBOX_B},
            )
    finally:
        await dispatcher.dispose()
        await admin.dispose()


@pytest.mark.asyncio
async def test_runtime_roles_have_no_superuser_bypass_or_role_membership():
    engine = create_async_engine(ADMIN_URL)
    try:
        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT rolname, rolsuper, rolbypassrls, rolinherit, rolcanlogin FROM pg_roles WHERE rolname IN ('storm_app', 'storm_dispatcher', 'storm_schema_owner')")
            )
            roles = {row.rolname: (row.rolsuper, row.rolbypassrls, row.rolinherit, row.rolcanlogin) for row in result}
            assert roles == {
                "storm_app": (False, False, False, True),
                "storm_dispatcher": (False, False, False, True),
                "storm_schema_owner": (False, False, False, False),
            }
            result = await conn.execute(
                text("SELECT count(*) FROM pg_auth_members WHERE member IN (SELECT oid FROM pg_roles WHERE rolname IN ('storm_app', 'storm_dispatcher', 'storm_schema_owner')) OR roleid IN (SELECT oid FROM pg_roles WHERE rolname IN ('storm_app', 'storm_dispatcher', 'storm_schema_owner'))")
            )
            assert result.scalar_one() == 0
            result = await conn.execute(
                text("SELECT count(*) FROM pg_class WHERE relkind IN ('r','p') AND relname IN ('organizations','organization_members','users','refresh_token_records','workspaces','workspace_members','projects','research_jobs','outbox_events','citations','research_artifacts','documents','document_chunks','usage_records','research_sessions','audit_logs') AND pg_get_userbyid(relowner) <> 'storm_schema_owner'")
            )
            assert result.scalar_one() == 0
            result = await conn.execute(
                text("SELECT has_table_privilege('storm_dispatcher','public.research_jobs','SELECT'), has_table_privilege('storm_dispatcher','public.research_jobs','UPDATE'), has_table_privilege('storm_dispatcher','public.outbox_events','SELECT'), has_table_privilege('storm_dispatcher','public.outbox_events','UPDATE'), has_column_privilege('storm_dispatcher','public.outbox_events','status','SELECT'), has_column_privilege('storm_dispatcher','public.outbox_events','payload','SELECT'), has_column_privilege('storm_dispatcher','public.outbox_events','status','UPDATE'), has_column_privilege('storm_dispatcher','public.outbox_events','retry_count','UPDATE'), has_column_privilege('storm_dispatcher','public.outbox_events','last_error','UPDATE'), has_column_privilege('storm_dispatcher','public.outbox_events','published_at','UPDATE'), has_column_privilege('storm_dispatcher','public.research_jobs','topic','SELECT')")
            )
            assert result.one() == (False, False, False, False, True, False, True, False, False, False, False)
            result = await conn.execute(
                text("SELECT p.proname, pg_get_userbyid(p.proowner), p.prosecdef FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.proname IN ('mark_outbox_published','record_outbox_failure','recover_stale_research_jobs','get_outbox_native_discovery_flag')")
            )
            assert {(row.proname, row[1], row.prosecdef) for row in result} == {
                ("mark_outbox_published", "storm_schema_owner", True),
                ("record_outbox_failure", "storm_schema_owner", True),
                ("recover_stale_research_jobs", "storm_schema_owner", True),
                ("get_outbox_native_discovery_flag", "storm_schema_owner", True),
            }
            result = await conn.execute(
                text(
                    "SELECT "
                    "has_function_privilege('storm_dispatcher','public.mark_outbox_published(uuid,timestamptz)','EXECUTE'), "
                    "has_function_privilege('storm_app','public.mark_outbox_published(uuid,timestamptz)','EXECUTE'), "
                    "has_function_privilege('storm_dispatcher','public.get_outbox_native_discovery_flag(uuid)','EXECUTE'), "
                    "has_function_privilege('storm_app','public.get_outbox_native_discovery_flag(uuid)','EXECUTE'), "
                    "has_column_privilege('storm_dispatcher','public.outbox_events','aggregate_type','SELECT'), "
                    "has_column_privilege('storm_dispatcher','public.outbox_events','event_type','SELECT')"
                )
            )
            assert result.one() == (True, False, True, False, True, True)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_application_outbox_transitions_and_terminal_events_are_not_reclaimed():
    from app.services.outbox_dispatcher import OutboxDispatcherService

    engine = create_async_engine(DISPATCHER_URL)
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    try:
        with patch("app.services.outbox_dispatcher.celery_app.send_task") as send:
            async with sessions() as session:
                assert await OutboxDispatcherService.dispatch_pending_events(session, batch_size=1) == 1
                send.side_effect = ConnectionError("test broker failure")
                assert await OutboxDispatcherService.dispatch_pending_events(session, batch_size=1) == 0
                send.side_effect = None
                calls = send.call_count
                assert await OutboxDispatcherService.dispatch_pending_events(session, batch_size=1) == 0
                assert send.call_count == calls

        admin = create_async_engine(ADMIN_URL)
        try:
            async with admin.connect() as conn:
                result = await conn.execute(
                    text("SELECT id, status FROM public.outbox_events WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                    {"a": OUTBOX_A, "b": OUTBOX_B},
                )
                statuses = {row.id: row.status for row in result}
                assert statuses == {_uuid(OUTBOX_A): "published", _uuid(OUTBOX_B): "failed"}
        finally:
            await admin.dispose()

        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT id FROM public.outbox_events WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                {"a": OUTBOX_A, "b": OUTBOX_B},
            )
            assert result.scalars().all() == []
            result = await conn.execute(
                text("UPDATE public.outbox_events SET status='processing' WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                {"a": OUTBOX_A, "b": OUTBOX_B},
            )
            assert result.rowcount == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_application_stale_recovery_transitions_only_authorized_fields():
    from app.services.recovery import StaleJobRecoveryService
    import app.services.recovery as recovery

    engine = create_async_engine(DISPATCHER_URL)
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)

    class Redis:
        async def aclose(self):
            pass

    try:
        with patch.object(recovery, "get_async_redis_client", lambda: Redis()), patch.object(
            recovery.EventStreamService, "publish_event_async", new=staticmethod(lambda *a, **k: asyncio.sleep(0))
        ):
            async with sessions() as session:
                # JOB_A/JOB_B start at default attempt_count=1 -> eligible retry requeues to 'queued'
                assert await StaleJobRecoveryService.recover_stale_jobs(session, stale_threshold_seconds=60) == 2
        admin = create_async_engine(ADMIN_URL)
        try:
            async with admin.connect() as conn:
                result = await conn.execute(
                    text("SELECT id,status,topic,workspace_id,project_id FROM public.research_jobs WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                    {"a": JOB_A, "b": JOB_B},
                )
                rows = {row.id: row for row in result}
                assert rows[_uuid(JOB_A)].status == "queued"
                assert rows[_uuid(JOB_B)].status == "queued"
                assert rows[_uuid(JOB_A)].topic == "Running stale job"
                assert rows[_uuid(JOB_B)].topic == "Dispatching stale job"
                assert rows[_uuid(JOB_A)].workspace_id == _uuid(WORKSPACE_A)

                outbox_res = await conn.execute(
                    text("SELECT aggregate_id, status FROM public.outbox_events WHERE aggregate_id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                    {"a": JOB_A, "b": JOB_B},
                )
                outbox_rows = {row.aggregate_id: row.status for row in outbox_res}
                assert outbox_rows == {_uuid(JOB_A): "pending", _uuid(JOB_B): "pending"}
        finally:
            await admin.dispose()
    finally:
        await engine.dispose()
