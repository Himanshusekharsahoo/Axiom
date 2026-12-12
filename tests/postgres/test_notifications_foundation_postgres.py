"""PostgreSQL runtime security & durable delivery verification tests for J-11C.1.

These tests target an isolated PostgreSQL test database upgraded to revision
`0035_notification_outbox_delivery` and are skipped unless explicitly configured.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.security import generate_account_authorization_context

APP_URL = os.getenv("STORM_DEF01_APP_DATABASE_URL") or os.getenv("STORM_SECURITY_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_DEF01_ADMIN_DATABASE_URL") or os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
WORKER_URL = os.getenv("STORM_SECURITY_WORKER_DATABASE_URL")
DISPATCHER_URL = os.getenv("STORM_SECURITY_DISPATCHER_DATABASE_URL")
HMAC_SECRET = os.getenv("STORM_DEF01_HMAC_SECRET", "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
KEY_ID = os.getenv("STORM_DEF01_KEY_ID", "v1")

pytestmark = pytest.mark.skipif(
    not (APP_URL and ADMIN_URL),
    reason="PostgreSQL notification security test environment not configured",
)


@pytest.mark.asyncio
@pytest.mark.skipif(not DISPATCHER_URL, reason="Dispatcher PostgreSQL test role is not configured")
async def test_guarded_stale_research_terminal_transition_creates_one_bound_notification():
    """Exercise the real Dispatcher transition and trigger provenance on isolated PostgreSQL."""
    from app.db.models.identity import User
    from app.db.models.projects import Project
    from app.db.models.research import ResearchJob
    from app.db.models.workspaces import Workspace, WorkspaceMember

    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    user_id, workspace_id, project_id, job_id = (uuid.uuid4() for _ in range(4))
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    now = datetime.now(timezone.utc)
    try:
        async with admin_engine.begin() as conn:
            db_name, is_superuser = (await conn.execute(text(
                "SELECT current_database(), rolsuper FROM pg_roles WHERE rolname = current_user"
            ))).one()
            assert db_name == "storm_ai_test" and is_superuser
            await conn.execute(User.__table__.insert().values(
                id=user_id, email=f"notification-{user_id.hex}@example.test",
                hashed_password="unused", is_active=True, is_verified=True, token_version=1,
            ))
            await conn.execute(Workspace.__table__.insert().values(
                id=workspace_id, name="Notification provenance", slug=f"np-{workspace_id.hex}",
            ))
            await conn.execute(Project.__table__.insert().values(
                id=project_id, workspace_id=workspace_id, name="Provenance project",
            ))
            await conn.execute(WorkspaceMember.__table__.insert().values(
                workspace_id=workspace_id, user_id=user_id, role="researcher", is_active=True,
            ))
            await conn.execute(ResearchJob.__table__.insert().values(
                id=job_id, workspace_id=workspace_id, project_id=project_id,
                created_by_user_id=user_id, idempotency_key=f"notification-{job_id}",
                topic="terminal recovery test", engine_type="native", status="running",
                attempt_count=2, heartbeat_at=old, updated_at=old, celery_task_id="stale-task",
            ))

        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_dispatcher"
            recovered = (await conn.execute(text(
                "SELECT research_job_id, resulting_status FROM public.recover_stale_research_jobs(:cutoff, :now, :error, :max_attempts)"
            ), {
                "cutoff": now - timedelta(minutes=30), "now": now,
                "error": "sanitized stale test", "max_attempts": 1,
            })).one()
            assert recovered.research_job_id == job_id
            assert recovered.resulting_status == "failed"

        async with admin_engine.connect() as conn:
            delivered = (await conn.execute(text("""
                SELECT o.user_id, o.activity_event_id, o.outbox_event_id,
                       e.aggregate_type, e.event_type, e.aggregate_id, e.payload::jsonb AS payload
                  FROM public.notification_delivery_operations o
                  JOIN public.outbox_events e ON e.id = o.outbox_event_id
                 WHERE o.workspace_id = :workspace_id AND o.activity_event_id IN (
                       SELECT id FROM public.activity_events
                        WHERE workspace_id = :workspace_id AND resource_id = :job_id
                          AND event_type = 'research.failed'
                 )
            """), {"workspace_id": workspace_id, "job_id": job_id})).one()
            assert delivered.user_id == user_id
            assert delivered.aggregate_type == "notification_deliveries"
            assert delivered.event_type == "notification.deliver"
            assert str(delivered.aggregate_id) == delivered.payload["delivery_id"]
            assert await conn.scalar(text(
                "SELECT count(*) FROM public.notification_delivery_operations WHERE workspace_id = :workspace_id"
            ), {"workspace_id": workspace_id}) == 1
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.notification_delivery_operations WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.outbox_events WHERE workspace_id = :ws AND aggregate_type = 'notification_deliveries'"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.activity_events WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.research_jobs WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.projects WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.workspace_members WHERE workspace_id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.workspaces WHERE id = :ws"), {"ws": workspace_id})
            await conn.execute(text("DELETE FROM public.users WHERE id = :user"), {"user": user_id})
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_user_notifications_and_delivery_tables_have_forced_rls_and_role_isolation():
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            for table in ("user_notifications", "notification_delivery_operations"):
                row = (
                    await conn.execute(
                        text(
                            "SELECT relrowsecurity, relforcerowsecurity "
                            "FROM pg_class WHERE relname = :tbl AND relnamespace = 'public'::regnamespace"
                        ),
                        {"tbl": table},
                    )
                ).one()
                assert row.relrowsecurity is True
                assert row.relforcerowsecurity is True

            secret_access = await conn.execute(
                text(
                    "SELECT has_table_privilege('storm_app', 'private_security.tenant_hmac_secrets', 'SELECT')"
                )
            )
            assert secret_access.scalar_one() is False

        async with app_engine.begin() as conn:
            # Spoofing raw user GUCs without HMAC signature fails closed (returns NULL -> 0 rows).
            await conn.execute(text("SELECT set_config('app.current_user_id', :uid, true)"), {"uid": str(uuid.uuid4())})
            auth_uid = await conn.scalar(text("SELECT public.current_authorized_user_id()"))
            assert auth_uid is None
            visible = await conn.scalar(text("SELECT count(*) FROM public.user_notifications"))
            assert visible == 0
    finally:
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_storm_app_cannot_insert_delete_or_overwrite_read_at():
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    try:
        async with app_engine.begin() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(
                    text(
                        "INSERT INTO public.user_notifications (id, user_id, activity_event_id) "
                        "VALUES (:id, :uid, :ae_id)"
                    ),
                    {"id": uuid.uuid4(), "uid": uuid.uuid4(), "ae_id": uuid.uuid4()},
                )
        async with app_engine.begin() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("DELETE FROM public.user_notifications"))
        async with app_engine.begin() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(
                    text("UPDATE public.user_notifications SET read_at = '2000-01-01T00:00:00Z'")
                )
    finally:
        await app_engine.dispose()


@pytest.mark.asyncio
async def test_notification_account_cascades_and_runtime_mutation_grants_are_narrow():
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            cascade_edges = (
                await conn.execute(text("""
                    SELECT c.conrelid::regclass::text AS child,
                           c.confrelid::regclass::text AS parent,
                           c.confdeltype
                      FROM pg_constraint c
                     WHERE c.contype = 'f'
                       AND (c.conrelid::regclass::text, c.confrelid::regclass::text) IN (
                           ('public.user_notifications', 'public.users'),
                           ('public.notification_delivery_operations', 'public.users'),
                           ('public.notification_delivery_operations', 'public.user_notifications')
                       )
                """))
            ).all()
            assert len(cascade_edges) == 3
            assert all(row.confdeltype == "c" for row in cascade_edges)

            for role in ("storm_app", "storm_worker", "storm_dispatcher"):
                assert await conn.scalar(
                    text("SELECT has_table_privilege(:role, 'public.user_notifications', 'DELETE')"),
                    {"role": role},
                ) is False
                assert await conn.scalar(
                    text("SELECT has_table_privilege(:role, 'public.notification_delivery_operations', 'DELETE')"),
                    {"role": role},
                ) is False
            assert await conn.scalar(text(
                "SELECT has_column_privilege('storm_app', 'public.user_notifications', 'read_at', 'UPDATE')"
            )) is False
            assert await conn.scalar(text(
                "SELECT has_function_privilege('storm_app', 'public.create_notification_delivery_obligation(uuid,boolean)', 'EXECUTE')"
            )) is False
            assert await conn.scalar(text(
                "SELECT has_function_privilege('storm_worker', 'public.create_notification_delivery_obligation(uuid,boolean)', 'EXECUTE')"
            )) is False
            assert await conn.scalar(text(
                "SELECT has_function_privilege('storm_dispatcher', 'public.create_notification_delivery_obligation(uuid,boolean)', 'EXECUTE')"
            )) is False
            triggers = (
                await conn.execute(text("""
                    SELECT c.relname, pg_get_triggerdef(t.oid) AS definition
                      FROM pg_trigger t
                      JOIN pg_class c ON c.oid = t.tgrelid
                     WHERE NOT t.tgisinternal
                       AND c.relname IN ('user_notifications', 'notification_delivery_operations')
                       AND (t.tgtype & 8) = 8
                """))
            ).all()
            assert triggers == []
    finally:
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_signed_account_context_helper_rejects_unknown_session_or_token_version():
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    try:
        ctx = generate_account_authorization_context(
            user_id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            token_version=1,
            secret_hex=HMAC_SECRET,
            key_id=KEY_ID,
        )
        async with app_engine.begin() as conn:
            await conn.execute(
                text("""
                    SELECT pg_catalog.set_config('app.current_user_id', :uid, true),
                           pg_catalog.set_config('app.current_session_id', :sid, true),
                           pg_catalog.set_config('app.current_token_version', :tv, true),
                           pg_catalog.set_config('app.account_context_token', :tok, true),
                           pg_catalog.set_config('app.account_context_expiry', :exp, true),
                           pg_catalog.set_config('app.account_context_nonce', :nonce, true),
                           pg_catalog.set_config('app.account_context_key_id', :kid, true)
                """),
                {
                    "uid": ctx["user_id"],
                    "sid": ctx["session_id"],
                    "tv": ctx["token_version"],
                    "tok": ctx["token"],
                    "exp": ctx["expiry"],
                    "nonce": ctx["nonce"],
                    "kid": ctx["key_id"],
                },
            )
            # Non-existent user/session fails live users + refresh_token_records validation.
            assert await conn.scalar(text("SELECT public.current_authorized_user_id()")) is None
    finally:
        await app_engine.dispose()
