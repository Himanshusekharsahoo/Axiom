"""PostgreSQL integration tests for R-02B secure pre-claim diagnostic recording.

Targets an explicitly allowlisted isolated database upgraded through migration
`0046_research_preclaim_failure_diagnostic`. Tests remain skipped unless
isolated PostgreSQL role URLs are explicitly configured.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from _isolated_workspace_context import isolated_test_target, read_isolated_workspace_hmac, set_isolated_workspace_context

ADMIN_URL = os.getenv("STORM_DEF01_ADMIN_DATABASE_URL") or os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
APP_URL = os.getenv("STORM_DEF01_APP_DATABASE_URL") or os.getenv("STORM_SECURITY_APP_DATABASE_URL")
WORKER_URL = os.getenv("STORM_SECURITY_WORKER_DATABASE_URL")
DISPATCHER_URL = os.getenv("STORM_SECURITY_DISPATCHER_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and APP_URL and WORKER_URL and DISPATCHER_URL),
    reason="Set isolated PostgreSQL role URLs for R-02B pre-claim diagnostic coverage",
)


async def _assert_isolated_admin(conn) -> None:
    db_name, is_superuser = (
        await conn.execute(
            text("SELECT current_database(), rolsuper FROM pg_roles WHERE rolname = current_user")
        )
    ).one()
    assert db_name == isolated_test_target(ADMIN_URL)[2] and is_superuser, "Refusing non-isolated PostgreSQL target"


def _resign_worker_ticket(ticket: str, *, secret_hex: str, updates: dict) -> str:
    payload_hex, _sig = ticket.split(".", 1)
    claims = json.loads(bytes.fromhex(payload_hex).decode("utf-8"))
    claims.update(updates)
    new_payload_hex = json.dumps(claims, separators=(",", ":")).encode("utf-8").hex()
    derived_key = hmac.new(
        bytes.fromhex(secret_hex),
        b"storm-worker-execution-key:v1",
        hashlib.sha256,
    ).digest()
    new_sig = hmac.new(
        derived_key,
        f"storm-worker-ticket:v1:{new_payload_hex}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{new_payload_hex}.{new_sig}"


async def _seed_research_fixture(admin_engine, app_engine, *, job_status: str = "queued"):
    user_id, ws_id, proj_id, job_id, cfg_id, event_id = (uuid.uuid4() for _ in range(6))
    config_json = {
        "schema_version": 1,
        "workspace_id": str(ws_id),
        "project_id": str(proj_id),
        "research_job_id": str(job_id),
        "topic": "Preclaim diagnostic fixture",
        "engine_type": "native",
        "source_scope": "project_scoped_at_execution",
        "request": {
            "max_perspectives": 4,
            "budget": {"max_local_passages": 10, "max_web_results": 10},
            "is_offline": True,
        },
        "provider_profile": {
            "mock_mode": True,
            "openai_model": "gpt-4o-mini",
            "tavily_search_depth": "basic",
            "tavily_max_results": 5,
            "embedding_provider": "openai",
            "embedding_model": "text-embedding-3-small",
        },
    }
    config_sha = hashlib.sha256(
        json.dumps(config_json, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    async with admin_engine.begin() as conn:
        await _assert_isolated_admin(conn)
        await conn.execute(
            text(
                "INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version) "
                "VALUES (:uid, :email, 'unused', true, true, 1)"
            ),
            {"uid": user_id, "email": f"preclaim-{user_id.hex}@example.test"},
        )
        await conn.execute(
            text("INSERT INTO public.workspaces (id, name, slug) VALUES (:ws, 'Preclaim WS', :slug)"),
            {"ws": ws_id, "slug": f"preclaim-{ws_id.hex}"},
        )
        await conn.execute(
            text(
                "INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active) "
                "VALUES (:mid, :ws, :uid, 'researcher', true)"
            ),
            {"mid": uuid.uuid4(), "ws": ws_id, "uid": user_id},
        )
        await conn.execute(
            text("INSERT INTO public.projects (id, workspace_id, name) VALUES (:pid, :ws, 'Preclaim Proj')"),
            {"pid": proj_id, "ws": ws_id},
        )

    async with app_engine.begin() as conn:
        await set_isolated_workspace_context(conn, ws_id, ADMIN_URL)
        await conn.execute(
            text(
                "INSERT INTO public.research_jobs ("
                "id, workspace_id, project_id, created_by_user_id, idempotency_key, "
                "topic, engine_type, requires_document_corpus, status, attempt_count"
                ") VALUES ("
                ":jid, :ws, :pid, :uid, :ikey, 'Preclaim diagnostic fixture', 'native', false, :status, 1"
                ")"
            ),
            {"jid": job_id, "ws": ws_id, "pid": proj_id, "uid": user_id, "ikey": uuid.uuid4().hex, "status": job_status},
        )
        await conn.execute(
            text(
                "INSERT INTO public.research_execution_configs ("
                "id, workspace_id, research_job_id, schema_version, engine_type, config_json, config_sha256"
                ") VALUES (:cid, :ws, :jid, 1, 'native', CAST(:cjson AS jsonb), :sha)"
            ),
            {"cid": cfg_id, "ws": ws_id, "jid": job_id, "cjson": json.dumps(config_json), "sha": config_sha},
        )
        await conn.execute(
            text(
                "INSERT INTO public.outbox_events ("
                "id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count"
                ") VALUES ("
                ":eid, :ws, 'research_jobs', :jid, 'job.dispatch', CAST(:payload AS json), 'pending', 0"
                ")"
            ),
            {
                "eid": event_id,
                "ws": ws_id,
                "jid": job_id,
                "payload": json.dumps(
                    {
                        "job_id": str(job_id),
                        "workspace_id": str(ws_id),
                        "project_id": str(proj_id),
                        "topic": "Preclaim diagnostic fixture",
                        "engine_type": "native",
                        "parameters": {},
                    }
                ),
            },
        )

    return user_id, ws_id, proj_id, job_id, cfg_id, event_id


async def _dispatch_event(dispatcher_engine, event_id: uuid.UUID, *, mark_published: bool = True) -> tuple[uuid.UUID, str]:
    task_id = uuid.uuid4()
    async with dispatcher_engine.begin() as conn:
        await conn.execute(
            text("UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid AND status = 'pending'"),
            {"eid": event_id},
        )
        ticket = await conn.scalar(
            text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
            {"eid": event_id, "tid": task_id},
        )
        if mark_published:
            await conn.execute(
                text("SELECT public.mark_outbox_published(:eid, :now)"),
                {"eid": event_id, "now": datetime.now(timezone.utc)},
            )
    return task_id, ticket


async def _cleanup_fixture(admin_engine, *, workspaces: list[uuid.UUID], users: list[uuid.UUID]) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE public.research_jobs SET current_dispatch_event_id = NULL WHERE workspace_id = ANY(:ws)"),
            {"ws": workspaces},
        )
        await conn.execute(text("DELETE FROM public.notification_delivery_operations WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.user_notifications WHERE user_id = ANY(:uids)"), {"uids": users})
        await conn.execute(text("DELETE FROM public.activity_events WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.research_checkpoints WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.research_execution_attempts WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.research_execution_configs WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.research_jobs WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.documents WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.outbox_events WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.projects WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.workspace_members WHERE workspace_id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.workspaces WHERE id = ANY(:ws)"), {"ws": workspaces})
        await conn.execute(text("DELETE FROM public.users WHERE id = ANY(:uids)"), {"uids": users})


async def _snapshot_recovery_cursor(admin_engine):
    async with admin_engine.connect() as conn:
        return (
            await conn.execute(text(
                "SELECT cursor_updated_at, cursor_event_id, scan_ceiling_updated_at, scan_ceiling_event_id "
                "FROM private_security.dispatch_recovery_cursor "
                "WHERE cursor_name = 'expired_worker_dispatches'"
            ))
        ).one()


async def _restore_recovery_cursor(admin_engine, cursor) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(text(
            "UPDATE private_security.dispatch_recovery_cursor SET "
            "cursor_updated_at = :position_at, cursor_event_id = :position_id, "
            "scan_ceiling_updated_at = :ceiling_at, scan_ceiling_event_id = :ceiling_id "
            "WHERE cursor_name = 'expired_worker_dispatches'"
        ), {
            "position_at": cursor.cursor_updated_at,
            "position_id": cursor.cursor_event_id,
            "ceiling_at": cursor.scan_ceiling_updated_at,
            "ceiling_id": cursor.scan_ceiling_event_id,
        })


@pytest.mark.asyncio
async def test_processing_diagnostic_survives_successful_dispatch_publication():
    """A worker diagnostic written before publication confirmation must be retained."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    user_id, ws_id, _proj_id, _job_id, _cfg_id, event_id = await _seed_research_fixture(
        admin_engine, app_engine
    )
    try:
        task_id, capability = await _dispatch_event(
            dispatcher_engine, event_id, mark_published=False
        )
        async with worker_engine.begin() as conn:
            outcome = await conn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'worker_context_establishment', "
                    "'authorization_rejected', '42501')"
                ),
                {"cap": capability, "tid": str(task_id)},
            )
            assert outcome == "recorded"

        async with admin_engine.connect() as conn:
            before = (
                await conn.execute(
                    text(
                        "SELECT retry_count, redispatch_count, authorized_task_id, "
                        "authorized_generation, updated_at FROM public.outbox_events "
                        "WHERE id = :eid"
                    ),
                    {"eid": event_id},
                )
            ).one()
        async with dispatcher_engine.begin() as conn:
            published = await conn.scalar(
                text("SELECT public.mark_outbox_published(:eid, :now)"),
                {"eid": event_id, "now": datetime.now(timezone.utc)},
            )
            assert published is True

        async with admin_engine.connect() as conn:
            state = (
                await conn.execute(
                    text(
                        "SELECT status, published_at, last_error, retry_count, redispatch_count, "
                        "authorized_task_id, authorized_generation, updated_at "
                        "FROM public.outbox_events "
                        "WHERE id = :eid"
                    ),
                    {"eid": event_id},
                )
            ).one()
            assert state.status == "published"
            assert state.published_at is not None
            assert state.last_error == (
                "preclaim_diagnostic stage=worker_context_establishment "
                "failure_class=authorization_rejected sqlstate=42501"
            )
            assert state.retry_count == before.retry_count
            assert state.redispatch_count == before.redispatch_count
            assert state.authorized_task_id == before.authorized_task_id
            assert state.authorized_generation == before.authorized_generation
            assert state.updated_at >= before.updated_at
    finally:
        await _cleanup_fixture(admin_engine, workspaces=[ws_id], users=[user_id])
        await app_engine.dispose()
        await worker_engine.dispose()
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "existing_error",
    [
        "broker unavailable",
        "preclaimXdiagnostic stage=worker_context_establishment "
        "failure_class=authorization_rejected sqlstate=42501",
        None,
    ],
)
async def test_publication_clears_dispatcher_error_and_keeps_null(existing_error):
    """Successful publication clears ordinary errors and leaves NULL unchanged."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    user_id, ws_id, _proj_id, _job_id, _cfg_id, event_id = await _seed_research_fixture(
        admin_engine, app_engine
    )
    try:
        await _dispatch_event(dispatcher_engine, event_id, mark_published=False)
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET last_error = :error WHERE id = :eid"),
                {"error": existing_error, "eid": event_id},
            )
        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT public.mark_outbox_published(:eid, :now)"),
                {"eid": event_id, "now": datetime.now(timezone.utc)},
            ) is True
        async with admin_engine.connect() as conn:
            assert await conn.scalar(
                text("SELECT last_error FROM public.outbox_events WHERE id = :eid"),
                {"eid": event_id},
            ) is None
    finally:
        await _cleanup_fixture(admin_engine, workspaces=[ws_id], users=[user_id])
        await app_engine.dispose()
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_publication_does_not_preserve_diagnostic_for_unrelated_event_type():
    """The diagnostic preservation rule applies only to research dispatches."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    user_id, ws_id, _proj_id, _job_id, _cfg_id, event_id = await _seed_research_fixture(
        admin_engine, app_engine
    )
    try:
        await _dispatch_event(dispatcher_engine, event_id, mark_published=False)
        diagnostic = (
            "preclaim_diagnostic stage=worker_context_establishment "
            "failure_class=authorization_rejected sqlstate=42501"
        )
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE public.outbox_events SET aggregate_type = 'documents', "
                    "event_type = 'document.ingest', last_error = :error WHERE id = :eid"
                ),
                {"error": diagnostic, "eid": event_id},
            )
        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT public.mark_outbox_published(:eid, :now)"),
                {"eid": event_id, "now": datetime.now(timezone.utc)},
            ) is True
        async with admin_engine.connect() as conn:
            assert await conn.scalar(
                text("SELECT last_error FROM public.outbox_events WHERE id = :eid"),
                {"eid": event_id},
            ) is None
    finally:
        await _cleanup_fixture(admin_engine, workspaces=[ws_id], users=[user_id])
        await app_engine.dispose()
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_preclaim_diagnostic_function_privileges_and_role_isolation():
    """Verify owner, SECURITY DEFINER, hardened search_path, grants, and unauthorized role rejection."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            await _assert_isolated_admin(conn)
            meta = (
                await conn.execute(
                    text(
                        """
                        SELECT r.rolname AS owner,
                               p.prosecdef,
                               p.proconfig,
                               has_function_privilege('public', p.oid, 'EXECUTE') AS public_exec,
                               has_function_privilege('storm_app', p.oid, 'EXECUTE') AS app_exec,
                               has_function_privilege('storm_dispatcher', p.oid, 'EXECUTE') AS dispatcher_exec,
                               has_function_privilege('storm_worker', p.oid, 'EXECUTE') AS worker_exec,
                               has_column_privilege('storm_worker', 'public.outbox_events', 'last_error', 'UPDATE') AS worker_direct_update
                          FROM pg_proc p
                          JOIN pg_namespace n ON n.oid = p.pronamespace
                          JOIN pg_roles r ON r.oid = p.proowner
                         WHERE n.nspname = 'public'
                           AND p.proname = 'record_research_preclaim_diagnostic'
                        """
                    )
                )
            ).one()
            assert meta.owner == "storm_schema_owner"
            assert meta.prosecdef is True
            assert meta.proconfig == ["search_path=pg_catalog, public, private_security, pg_temp"]
            assert meta.public_exec is False
            assert meta.app_exec is False
            assert meta.dispatcher_exec is False
            assert meta.worker_exec is True
            assert meta.worker_direct_update is False

        for engine in (app_engine, dispatcher_engine):
            async with engine.connect() as conn:
                with pytest.raises(DBAPIError) as err:
                    await conn.execute(
                        text(
                            "SELECT public.record_research_preclaim_diagnostic("
                            "'cap', :tid, 'worker_context_establishment', 'authorization_rejected', '42501')"
                        ),
                        {"tid": str(uuid.uuid4())},
                    )
                assert err.value.orig.sqlstate == "42501"
                await conn.rollback()

        async with worker_engine.connect() as conn:
            with pytest.raises(DBAPIError) as err:
                await conn.execute(
                    text("UPDATE public.outbox_events SET last_error = 'direct-write' WHERE id = :id"),
                    {"id": uuid.uuid4()},
                )
            assert err.value.orig.sqlstate == "42501"
            await conn.rollback()
    finally:
        await worker_engine.dispose()
        await dispatcher_engine.dispose()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_preclaim_diagnostic_records_valid_preserves_state_and_is_idempotent():
    """Valid research capability records bounded diagnostic without mutating job, admission, or outbox lifecycle."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)

    user_id, ws_id, proj_id, job_id, _cfg_id, event_id = await _seed_research_fixture(admin_engine, app_engine)
    try:
        task_id, ticket = await _dispatch_event(dispatcher_engine, event_id, mark_published=True)
        async with admin_engine.connect() as conn:
            before_job = (
                await conn.execute(
                    text(
                        "SELECT status, attempt_count, heartbeat_at, celery_task_id, error_message, "
                        "current_dispatch_event_id FROM public.research_jobs WHERE id = :jid"
                    ),
                    {"jid": job_id},
                )
            ).one()
            before_event = (
                await conn.execute(
                    text(
                        "SELECT status, retry_count, redispatch_count, capability_expires_at, "
                        "superseded_by_event_id, updated_at, last_error FROM public.outbox_events WHERE id = :eid"
                    ),
                    {"eid": event_id},
                )
            ).one()
            before_admission = (
                await conn.execute(
                    text(
                        "SELECT g.queued_count, g.executing_count, u.queued_count AS uq, u.executing_count AS ue "
                        "FROM private_security.research_admission_global g "
                        "LEFT JOIN private_security.research_admission_users u ON u.user_id = :uid "
                        "WHERE g.singleton = true"
                    ),
                    {"uid": user_id},
                )
            ).one()

        # Deliberately invoke without calling establish_worker_execution_context first.
        async with worker_engine.begin() as wconn:
            outcome = await wconn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'worker_context_establishment', 'authorization_rejected', '42501')"
                ),
                {"cap": ticket, "tid": str(task_id)},
            )
            assert outcome == "recorded"

        async with worker_engine.begin() as wconn:
            repeat_outcome = await wconn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'worker_context_establishment', 'authorization_rejected', '42501')"
                ),
                {"cap": ticket, "tid": str(task_id)},
            )
            assert repeat_outcome == "unchanged"

        async with admin_engine.connect() as conn:
            after_job = (
                await conn.execute(
                    text(
                        "SELECT status, attempt_count, heartbeat_at, celery_task_id, error_message, "
                        "current_dispatch_event_id FROM public.research_jobs WHERE id = :jid"
                    ),
                    {"jid": job_id},
                )
            ).one()
            after_event = (
                await conn.execute(
                    text(
                        "SELECT status, retry_count, redispatch_count, capability_expires_at, "
                        "superseded_by_event_id, updated_at, last_error FROM public.outbox_events WHERE id = :eid"
                    ),
                    {"eid": event_id},
                )
            ).one()
            after_admission = (
                await conn.execute(
                    text(
                        "SELECT g.queued_count, g.executing_count, u.queued_count AS uq, u.executing_count AS ue "
                        "FROM private_security.research_admission_global g "
                        "LEFT JOIN private_security.research_admission_users u ON u.user_id = :uid "
                        "WHERE g.singleton = true"
                    ),
                    {"uid": user_id},
                )
            ).one()

            assert after_job == before_job
            assert after_admission == before_admission
            assert after_event.status == before_event.status == "published"
            assert after_event.retry_count == before_event.retry_count
            assert after_event.redispatch_count == before_event.redispatch_count
            assert after_event.capability_expires_at == before_event.capability_expires_at
            assert after_event.superseded_by_event_id is None
            assert after_event.updated_at == before_event.updated_at
            assert after_event.last_error == (
                "preclaim_diagnostic stage=worker_context_establishment "
                "failure_class=authorization_rejected sqlstate=42501"
            )
            assert ticket not in after_event.last_error
    finally:
        await _cleanup_fixture(admin_engine, workspaces=[ws_id], users=[user_id])
        await worker_engine.dispose()
        await dispatcher_engine.dispose()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_preclaim_diagnostic_rejects_invalid_inputs_capabilities_and_preserves_dispatcher_error():
    """Reject tampered/expired/wrong-purpose/wrong-task/superseded/arbitrary inputs and preserve dispatcher errors."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)

    user_id, ws_id, proj_id, job_id, _cfg_id, event_id = await _seed_research_fixture(
        admin_engine, app_engine, job_status="dispatching"
    )
    user_b, ws_b, _proj_b, job_b, _cfg_b, event_b = await _seed_research_fixture(admin_engine, app_engine)
    doc_id = uuid.uuid4()
    doc_event_id = uuid.uuid4()
    try:
        _key_id, secret_hex = await read_isolated_workspace_hmac(ADMIN_URL)
        task_id, ticket = await _dispatch_event(dispatcher_engine, event_id, mark_published=False)
        task_b, ticket_b = await _dispatch_event(dispatcher_engine, event_b, mark_published=True)

        # Preserve unrelated dispatcher publication error during 'processing'.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET last_error = 'broker unreachable' WHERE id = :eid"),
                {"eid": event_id},
            )
        async with app_engine.begin() as conn:
            await set_isolated_workspace_context(conn, ws_id, ADMIN_URL)
            await conn.execute(
                text(
                    "INSERT INTO public.documents ("
                    "id, workspace_id, project_id, title, original_filename, file_type, s3_key, sha256_checksum, "
                    "file_size_bytes, parsing_status"
                    ") VALUES (:did, :ws, :pid, 'Doc', 'doc.txt', 'txt', :key, :sha, 10, 'pending')"
                ),
                {"did": doc_id, "ws": ws_id, "pid": proj_id, "key": f"documents/{doc_id}.txt", "sha": "a" * 64},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.outbox_events ("
                    "id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count"
                    ") VALUES (:eid, :ws, 'documents', :did, 'document.ingest', CAST(:payload AS json), 'pending', 0)"
                ),
                {
                    "eid": doc_event_id,
                    "ws": ws_id,
                    "did": doc_id,
                    "payload": json.dumps({"document_id": str(doc_id), "workspace_id": str(ws_id)}),
                },
            )
        doc_task_id, doc_ticket = await _dispatch_event(dispatcher_engine, doc_event_id, mark_published=True)

        async with worker_engine.begin() as wconn:
            preserved = await wconn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'worker_context_establishment', 'worker_execution_failure', NULL)"
                ),
                {"cap": ticket, "tid": str(task_id)},
            )
            assert preserved == "preserved_existing_error"

        async with admin_engine.connect() as conn:
            assert (
                await conn.scalar(text("SELECT last_error FROM public.outbox_events WHERE id = :eid"), {"eid": event_id})
            ) == "broker unreachable"

        # SQL LIKE treats the underscore in the old reserved-prefix check as a
        # wildcard. A near-match must remain an unrelated dispatcher error.
        near_match = (
            "preclaimXdiagnostic stage=worker_context_establishment "
            "failure_class=authorization_rejected sqlstate=42501"
        )
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET last_error = :error WHERE id = :eid"),
                {"error": near_match, "eid": event_id},
            )
        async with worker_engine.begin() as wconn:
            near_match_outcome = await wconn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'worker_context_establishment', 'authorization_rejected', '42501')"
                ),
                {"cap": ticket, "tid": str(task_id)},
            )
            assert near_match_outcome == "preserved_existing_error"
        async with admin_engine.connect() as conn:
            assert (
                await conn.scalar(text("SELECT last_error FROM public.outbox_events WHERE id = :eid"), {"eid": event_id})
            ) == near_match

        # Reject arbitrary text / SQLSTATE, missing/tampered/expired/wrong-purpose/wrong-task capabilities.
        expired_ticket = _resign_worker_ticket(
            ticket_b,
            secret_hex=secret_hex,
            updates={"iat": 1000000000, "exp": 1000000010},
        )
        wrong_job_ticket = _resign_worker_ticket(
            ticket_b,
            secret_hex=secret_hex,
            updates={"job_id": str(job_id)},
        )
        wrong_ws_ticket = _resign_worker_ticket(
            ticket_b,
            secret_hex=secret_hex,
            updates={"workspace_id": str(ws_id)},
        )
        wrong_gen_ticket = _resign_worker_ticket(
            ticket_b,
            secret_hex=secret_hex,
            updates={"generation": 2},
        )

        invalid_calls = [
            (ticket_b, str(task_b), "arbitrary_stage", "worker_execution_failure", None, "22023"),
            (ticket_b, str(task_b), "worker_context_establishment", "arbitrary_class", None, "22023"),
            (ticket_b, str(task_b), "worker_context_establishment", "authorization_rejected", "bad!", "22023"),
            (None, str(task_b), "worker_context_establishment", "authorization_rejected", None, "42501"),
            ("00.bad", str(task_b), "worker_context_establishment", "authorization_rejected", None, "42501"),
            (ticket_b[:-4] + "0000", str(task_b), "worker_context_establishment", "authorization_rejected", None, "42501"),
            (expired_ticket, str(task_b), "worker_context_establishment", "authorization_rejected", None, "42501"),
            (doc_ticket, str(doc_task_id), "worker_context_establishment", "authorization_rejected", None, "42501"),
            (ticket_b, str(uuid.uuid4()), "worker_context_establishment", "authorization_rejected", None, "42501"),
        ]
        for cap, tid, stg, fcls, sqlst, expected_code in invalid_calls:
            async with worker_engine.connect() as wconn:
                with pytest.raises(DBAPIError) as err:
                    await wconn.execute(
                        text(
                            "SELECT public.record_research_preclaim_diagnostic(:cap, :tid, :stg, :fcls, :sqlst)"
                        ),
                        {"cap": cap, "tid": tid, "stg": stg, "fcls": fcls, "sqlst": sqlst},
                    )
                assert err.value.orig.sqlstate == expected_code
                await wconn.rollback()

        for forged_ticket in (wrong_job_ticket, wrong_ws_ticket, wrong_gen_ticket):
            async with worker_engine.begin() as wconn:
                res = await wconn.scalar(
                    text(
                        "SELECT public.record_research_preclaim_diagnostic("
                        ":cap, :tid, 'worker_context_establishment', 'authorization_rejected', '42501')"
                    ),
                    {"cap": forged_ticket, "tid": str(task_b)},
                )
                assert res in {"rejected_ineligible_job", "rejected_stale_dispatch"}

        # Supersede event_b and confirm rejection without modifying superseded event.
        replacement_id = uuid.uuid4()
        async with app_engine.begin() as conn:
            await set_isolated_workspace_context(conn, ws_b, ADMIN_URL)
            await conn.execute(
                text(
                    "INSERT INTO public.outbox_events ("
                    "id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count, redispatch_count"
                    ") VALUES (:rid, :ws, 'research_jobs', :jid, 'job.dispatch', CAST(:payload AS json), 'pending', 0, 1)"
                ),
                {
                    "rid": replacement_id,
                    "ws": ws_b,
                    "jid": job_b,
                    "payload": json.dumps(
                        {
                            "job_id": str(job_b),
                            "workspace_id": str(ws_b),
                            "project_id": str(_proj_b),
                            "topic": "Preclaim diagnostic fixture",
                            "engine_type": "native",
                            "parameters": {},
                        }
                    ),
                },
            )

        async with worker_engine.begin() as wconn:
            superseded_res = await wconn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'worker_context_establishment', 'authorization_rejected', '42501')"
                ),
                {"cap": ticket_b, "tid": str(task_b)},
            )
            assert superseded_res == "rejected_stale_dispatch"

        async with admin_engine.connect() as conn:
            assert (
                await conn.scalar(text("SELECT last_error FROM public.outbox_events WHERE id = :eid"), {"eid": event_b})
            ) is None
    finally:
        await _cleanup_fixture(admin_engine, workspaces=[ws_id, ws_b], users=[user_id, user_b])
        await worker_engine.dispose()
        await dispatcher_engine.dispose()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_preclaim_diagnostic_claim_rollback_committed_ownership_and_concurrency():
    """Verify rollback recording, committed-claim rejection, running-attempt rejection, and lock compatibility."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)

    saved_cursor = await _snapshot_recovery_cursor(admin_engine)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)

    user_1, ws_1, proj_1, job_1, _cfg_1, event_1 = await _seed_research_fixture(admin_engine, app_engine)
    user_2, ws_2, proj_2, job_2, _cfg_2, event_2 = await _seed_research_fixture(admin_engine, app_engine)
    try:
        task_1, ticket_1 = await _dispatch_event(dispatcher_engine, event_1, mark_published=True)
        task_2, ticket_2 = await _dispatch_event(dispatcher_engine, event_2, mark_published=True)

        # 1. Claim mutation followed by rollback -> separate diagnostic recording succeeds and preserves queued state.
        async with worker_engine.connect() as wconn:
            tx = await wconn.begin()
            await wconn.execute(
                text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                {"cap": ticket_1, "tid": str(task_1)},
            )
            new_gen = await wconn.scalar(
                text("SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"),
                {"ws": ws_1, "jid": job_1, "pid": proj_1, "tid": task_1},
            )
            assert new_gen == 2
            await tx.rollback()

        async with worker_engine.begin() as wconn:
            outcome = await wconn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'precommit_corpus_configuration_and_attempt_validation', "
                    "'worker_execution_failure', NULL)"
                ),
                {"cap": ticket_1, "tid": str(task_1)},
            )
            assert outcome == "recorded"

        # 2. Concurrent claim + diagnostic recording serialize safely without deadlock.
        async def do_claim():
            async with worker_engine.begin() as wconn:
                await wconn.execute(
                    text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                    {"cap": ticket_1, "tid": str(task_1)},
                )
                return await wconn.scalar(
                    text("SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"),
                    {"ws": ws_1, "jid": job_1, "pid": proj_1, "tid": task_1},
                )

        async def do_diag():
            async with worker_engine.begin() as wconn:
                return await wconn.scalar(
                    text(
                        "SELECT public.record_research_preclaim_diagnostic("
                        ":cap, :tid, 'execution_attempt_and_claim_transition', "
                        "'database_transaction_conflict', '40001')"
                    ),
                    {"cap": ticket_1, "tid": str(task_1)},
                )

        claim_res, diag_res = await asyncio.gather(do_claim(), do_diag())
        assert claim_res == 2
        assert diag_res in {"recorded", "rejected_ineligible_job"}

        # 3. After committed claim ownership, pre-claim diagnostic recording is always rejected.
        async with worker_engine.begin() as wconn:
            post_claim_res = await wconn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'claim_transaction_commit', 'database_connection_failure', '08006')"
                ),
                {"cap": ticket_1, "tid": str(task_1)},
            )
            assert post_claim_res == "rejected_ineligible_job"

        # 4. Active running attempt rejects pre-claim diagnostic recording even if job status were queued.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.research_execution_attempts ("
                    "id, workspace_id, research_job_id, fence_generation, state, origin, celery_task_id, started_at"
                    ") VALUES (:aid, :ws, :jid, 1, 'running', 'initial', :tid, now())"
                ),
                {"aid": uuid.uuid4(), "ws": ws_2, "jid": job_2, "tid": str(task_2)},
            )

        async with worker_engine.begin() as wconn:
            attempt_res = await wconn.scalar(
                text(
                    "SELECT public.record_research_preclaim_diagnostic("
                    ":cap, :tid, 'worker_context_establishment', 'worker_execution_failure', NULL)"
                ),
                {"cap": ticket_2, "tid": str(task_2)},
            )
            assert attempt_res == "rejected_running_attempt"

        # 5. Concurrent expired-dispatch recovery and diagnostic recording serialize cleanly.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM public.research_execution_attempts WHERE workspace_id = :ws"),
                {"ws": ws_2},
            )
            expired_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            await conn.execute(
                text("UPDATE public.outbox_events SET capability_issued_at = :issued, capability_expires_at = :expires WHERE id = :eid"),
                {"issued": expired_at - timedelta(minutes=1), "expires": expired_at, "eid": event_2},
            )

        async def do_recover():
            async with dispatcher_engine.begin() as dconn:
                return await dconn.scalar(
                    text(
                        "SELECT public.recover_expired_worker_dispatches("
                        ":now, :cutoff, 100, 3)"
                    ),
                    {
                        "now": datetime.now(timezone.utc) + timedelta(days=2),
                        "cutoff": datetime.now(timezone.utc) - timedelta(minutes=5),
                    },
                )

        async def do_expired_diag():
            async with worker_engine.begin() as wconn:
                try:
                    return await wconn.scalar(
                        text(
                            "SELECT public.record_research_preclaim_diagnostic("
                            ":cap, :tid, 'worker_context_establishment', 'authorization_rejected', '42501')"
                        ),
                        {"cap": ticket_2, "tid": str(task_2)},
                    )
                except DBAPIError as err:
                    return err.orig.sqlstate

        rec_count, exp_diag = await asyncio.gather(do_recover(), do_expired_diag())
        assert exp_diag in {"rejected_stale_dispatch", "42501"}
        # The diagnostic recorder locks the research job before the outbox row.
        # Recovery intentionally uses FOR UPDATE SKIP LOCKED on that job, so if
        # the diagnostic wins this race the first sweep may safely scan past it
        # and return zero. The following invocation wraps the persistent cursor
        # and must reconsider the now-unlocked candidate.
        if rec_count == 0:
            async with dispatcher_engine.begin() as dconn:
                rec_count = await dconn.scalar(
                    text(
                        "SELECT public.recover_expired_worker_dispatches("
                        ":now, :cutoff, 100, 3)"
                    ),
                    {
                        "now": datetime.now(timezone.utc) + timedelta(days=2),
                        "cutoff": datetime.now(timezone.utc) - timedelta(minutes=5),
                    },
                )
        assert rec_count >= 1
    finally:
        try:
            await _cleanup_fixture(admin_engine, workspaces=[ws_1, ws_2], users=[user_1, user_2])
        finally:
            try:
                await _restore_recovery_cursor(admin_engine, saved_cursor)
            finally:
                await worker_engine.dispose()
                await dispatcher_engine.dispose()
                await app_engine.dispose()
                await admin_engine.dispose()
