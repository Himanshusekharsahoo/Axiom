"""PostgreSQL behavioral and concurrency regression tests for J-11C.2.2B.

These tests target an isolated PostgreSQL test database upgraded through revision
`0047_expired_dispatch_recovery_integrity` and are skipped unless explicitly configured.
They cover:
- Initial claim consumption and sequential replay rejection
- Two-retry budget enforcement and single-use retry credentials
- Concurrent retry credential consumption serialization
- Wrong credential, wrong ordinal, cross-document/workspace, and wrong event/task/generation rejections
- Stale invocation failure/mutation rejection and repeated failure rejection
- Transaction rollback consistency
- Dispatcher republication preserving budget and never restoring consumed initial authorization
- Controlled recovery superseding previous credentials and resetting budget
- Capability renewal non-restoration of consumed authorization
- Runtime role direct-write restrictions on retry counters and credential digests
- Transactional document.indexed notification provenance and non-notifying failed ingestion
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.security import generate_workspace_capability
from _isolated_workspace_context import isolated_test_target, read_isolated_workspace_hmac, set_isolated_workspace_context

APP_URL = os.getenv("STORM_DEF01_APP_DATABASE_URL") or os.getenv("STORM_SECURITY_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_DEF01_ADMIN_DATABASE_URL") or os.getenv("STORM_SECURITY_ADMIN_DATABASE_URL")
WORKER_URL = os.getenv("STORM_SECURITY_WORKER_DATABASE_URL")
DISPATCHER_URL = os.getenv("STORM_SECURITY_DISPATCHER_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not (APP_URL and ADMIN_URL and WORKER_URL and DISPATCHER_URL),
    reason="PostgreSQL J-11C.2.2B document fencing roles are not configured",
)


async def _set_app_workspace(conn, workspace_id: uuid.UUID) -> None:
    key_id, secret_hex = await read_isolated_workspace_hmac(ADMIN_URL)
    token, expiry_str, nonce, kid = generate_workspace_capability(
        workspace_id=workspace_id,
        secret_hex=secret_hex,
        key_id=key_id,
        ttl_seconds=300,
    )
    await conn.execute(
        text("""
            SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                   pg_catalog.set_config('app.workspace_capability_token', :tok, true),
                   pg_catalog.set_config('app.workspace_token_expiry', :exp, true),
                   pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                   pg_catalog.set_config('app.workspace_key_id', :kid, true)
        """),
        {"ws": str(workspace_id).lower(), "tok": token, "exp": expiry_str, "nonce": nonce, "kid": kid},
    )


async def _seed_document_fixture(admin_engine, app_engine):
    user_id, workspace_id, project_id, doc_id, event_id = (uuid.uuid4() for _ in range(5))
    now = datetime.now(timezone.utc)
    async with admin_engine.begin() as conn:
        db_name, is_super = (await conn.execute(
            text("SELECT current_database(), rolsuper FROM pg_roles WHERE rolname = current_user")
        )).one()
        assert db_name == isolated_test_target(ADMIN_URL)[2] and is_super
        await conn.execute(text("""
            INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version)
            VALUES (:uid, :email, 'unused', true, true, 1)
        """), {"uid": user_id, "email": f"doc-fence-{user_id.hex}@example.test"})
        await conn.execute(text("""
            INSERT INTO public.workspaces (id, name, slug)
            VALUES (:ws, 'Doc Fencing WS', :slug)
        """), {"ws": workspace_id, "slug": f"df-{workspace_id.hex}"})
        await conn.execute(text("""
            INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active)
            VALUES (:mid, :ws, :uid, 'researcher', true)
        """), {"mid": uuid.uuid4(), "ws": workspace_id, "uid": user_id})
        await conn.execute(text("""
            INSERT INTO public.projects (id, workspace_id, name)
            VALUES (:pid, :ws, 'Doc Fencing Proj')
        """), {"pid": project_id, "ws": workspace_id})

    async with app_engine.begin() as conn:
        await _set_app_workspace(conn, workspace_id)
        await conn.execute(text("""
            INSERT INTO public.documents (
                id, workspace_id, project_id, title, original_filename, file_type,
                s3_key, sha256_checksum, file_size_bytes, parsing_status
            ) VALUES (
                :did, :ws, :pid, 'Fenced Doc', 'fenced.txt', 'txt',
                :s3_key, :sha, 128, 'pending'
            )
        """), {
            "did": doc_id,
            "ws": workspace_id,
            "pid": project_id,
            "s3_key": f"documents/{workspace_id}/{project_id}/{doc_id}.txt",
            "sha": "a" * 64,
        })
        await conn.execute(text("""
            INSERT INTO public.document_project_associations (workspace_id, project_id, document_id)
            VALUES (:ws, :pid, :did)
        """), {"ws": workspace_id, "pid": project_id, "did": doc_id})
        await conn.execute(text("""
            INSERT INTO public.outbox_events (
                id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count
            ) VALUES (
                :eid, :ws, 'documents', :did, 'document.ingest', CAST(:payload AS json), 'pending', 0
            )
        """), {
            "eid": event_id,
            "ws": workspace_id,
            "did": doc_id,
            "payload": json.dumps({"document_id": str(doc_id), "workspace_id": str(workspace_id)}),
        })
        await conn.execute(text("""
            INSERT INTO public.activity_events (
                id, workspace_id, category, event_type, schema_version, occurred_at,
                actor_type, actor_user_id, resource_type, resource_id, related_project_id,
                resource_label, metadata, idempotency_key
            ) VALUES (
                :aid, :ws, 'documents', 'document.uploaded', 1, :now,
                'user', :uid, 'document', :did, :pid, 'Fenced Doc', '{}'::jsonb, :ikey
            )
        """), {
            "aid": uuid.uuid4(),
            "ws": workspace_id,
            "now": now,
            "uid": user_id,
            "did": doc_id,
            "pid": project_id,
            "ikey": uuid.uuid4(),
        })
    return user_id, workspace_id, project_id, doc_id, event_id


async def _cleanup_workspace(admin_engine, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM public.notification_delivery_operations WHERE workspace_id = :ws"), {"ws": workspace_id})
        await conn.execute(text("DELETE FROM public.user_notifications WHERE user_id = :uid"), {"uid": user_id})
        await conn.execute(text("DELETE FROM public.activity_events WHERE workspace_id = :ws"), {"ws": workspace_id})
        await conn.execute(text("DELETE FROM public.document_chunks WHERE workspace_id = :ws"), {"ws": workspace_id})
        await conn.execute(text("DELETE FROM public.document_project_associations WHERE workspace_id = :ws"), {"ws": workspace_id})
        await set_isolated_workspace_context(conn, workspace_id, ADMIN_URL)
        await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
        await conn.execute(text("DELETE FROM public.documents WHERE workspace_id = :ws"), {"ws": workspace_id})
        await conn.execute(text("RESET ROLE"))
        await conn.execute(text("DELETE FROM public.outbox_events WHERE workspace_id = :ws"), {"ws": workspace_id})
        await conn.execute(text("DELETE FROM public.projects WHERE workspace_id = :ws"), {"ws": workspace_id})
        await conn.execute(text("DELETE FROM public.workspace_members WHERE workspace_id = :ws"), {"ws": workspace_id})
        await conn.execute(text("DELETE FROM public.workspaces WHERE id = :ws"), {"ws": workspace_id})
        await conn.execute(text("DELETE FROM public.users WHERE id = :uid"), {"uid": user_id})


async def _restore_recovery_cursor(admin_engine, cursor) -> None:
    if cursor is None:
        return
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE private_security.dispatch_recovery_cursor "
                 "SET cursor_updated_at = :at, cursor_event_id = :eid, "
                 "scan_ceiling_updated_at = :ceiling_at, scan_ceiling_event_id = :ceiling_id "
                 "WHERE cursor_name = 'expired_worker_dispatches'"),
            {"at": cursor.cursor_updated_at, "eid": cursor.cursor_event_id,
             "ceiling_at": cursor.scan_ceiling_updated_at,
             "ceiling_id": cursor.scan_ceiling_event_id},
        )


async def _run_test_cleanup(original_error, *steps) -> None:
    failures = []
    for step in steps:
        if step is None:
            continue
        try:
            await step
        except Exception as exc:
            failures.append(exc)
    if failures:
        types = ", ".join(type(exc).__name__ for exc in failures)
        cleanup_error = RuntimeError(f"{len(failures)} test cleanup step(s) failed: {types}")
        cleanup_error.cleanup_errors = tuple(failures)
        if original_error is not None:
            raise cleanup_error from original_error
        raise cleanup_error from failures[0]


async def _dispatch_document_event(dispatcher_engine, event_id: uuid.UUID) -> tuple[uuid.UUID, str]:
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
        await conn.execute(
            text("SELECT public.mark_outbox_published(:eid, :now)"),
            {"eid": event_id, "now": datetime.now(timezone.utc)},
        )
    return task_id, ticket


@pytest.mark.asyncio
async def test_expired_document_dispatch_recovery_supersedes_old_authorization():
    """Expired pre-claim document dispatches are replaced under dispatcher RLS and fencing."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    user_id, workspace_id, _project_id, document_id, event_id = await _seed_document_fixture(admin_engine, app_engine)
    saved_cursor = None
    body_error = None
    try:
        async with admin_engine.begin() as conn:
            saved_cursor = (
                await conn.execute(
                    text("SELECT cursor_updated_at, cursor_event_id, scan_ceiling_updated_at, scan_ceiling_event_id FROM private_security.dispatch_recovery_cursor WHERE cursor_name = 'expired_worker_dispatches'")
                )
            ).one()
            await conn.execute(
                text("UPDATE private_security.dispatch_recovery_cursor SET cursor_updated_at = NULL, cursor_event_id = NULL, scan_ceiling_updated_at = NULL, scan_ceiling_event_id = NULL WHERE cursor_name = 'expired_worker_dispatches'")
            )

        old_task_id, old_capability = await _dispatch_document_event(dispatcher_engine, event_id)
        now = datetime.now(timezone.utc)
        expired_at = now - timedelta(minutes=10)
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET capability_issued_at = :issued, capability_expires_at = :expired WHERE id = :eid"),
                {"issued": expired_at - timedelta(minutes=5), "expired": expired_at, "eid": event_id},
            )

        async with dispatcher_engine.begin() as conn:
            recovered = await conn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 10, 3)"),
                {"now": now, "cutoff": now - timedelta(minutes=5)},
            )
            assert recovered == 1

        async with admin_engine.connect() as conn:
            old_status, replacement_id, old_count = (
                await conn.execute(
                    text("SELECT status, superseded_by_event_id, redispatch_count FROM public.outbox_events WHERE id = :eid"),
                    {"eid": event_id},
                )
            ).one()
            new_status, new_count = (
                await conn.execute(
                    text("SELECT status, redispatch_count FROM public.outbox_events WHERE id = :eid"),
                    {"eid": replacement_id},
                )
            ).one()
            active_event, generation = (
                await conn.execute(
                    text("SELECT active_ingestion_event_id, ingestion_generation FROM public.documents WHERE id = :did"),
                    {"did": document_id},
                )
            ).one()
            assert (old_status, old_count) == ("superseded", 0)
            assert replacement_id is not None and (new_status, new_count) == ("pending", 1)
            assert active_event == replacement_id and generation == 2

        # Verify same-workspace superseded document dispatch visibility under
        # the schema-owner role and FORCE RLS policy.
        async with admin_engine.begin() as conn:
            await set_isolated_workspace_context(conn, workspace_id, ADMIN_URL)
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            assert await conn.scalar(
                text("SELECT count(*) FROM public.outbox_events WHERE id = :eid"),
                {"eid": event_id},
            ) == 1

        with pytest.raises(DBAPIError):
            async with worker_engine.begin() as conn:
                await conn.execute(
                    text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                    {"cap": old_capability, "tid": str(old_task_id)},
                )
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        await _run_test_cleanup(
            body_error,
            _cleanup_workspace(admin_engine, workspace_id, user_id),
            _restore_recovery_cursor(admin_engine, saved_cursor),
            worker_engine.dispose(),
            dispatcher_engine.dispose(),
            app_engine.dispose(),
            admin_engine.dispose(),
        )


@pytest.mark.asyncio
async def test_initial_claim_two_retries_exhaustion_and_replay_rejections():
    """Behavioral PG test covering initial claim, 2 retries, 3rd rejection, and replay guards."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)

    user_id, ws_id, proj_id, doc_id, event_id = await _seed_document_fixture(admin_engine, app_engine)
    try:
        task_id, ticket = await _dispatch_document_event(dispatcher_engine, event_id)

        # Even with a signed workspace context, the application role cannot
        # manufacture a worker-owned document lifecycle event.
        async with app_engine.begin() as aconn:
            await _set_app_workspace(aconn, ws_id)
            with pytest.raises(DBAPIError):
                await aconn.execute(text("""
                    INSERT INTO public.activity_events (
                        id, workspace_id, category, event_type, schema_version, occurred_at,
                        actor_type, resource_type, resource_id, related_project_id, resource_label,
                        metadata, idempotency_key
                    ) VALUES (
                        :aid, :ws, 'documents', 'document.processing_started', 1, :ts,
                        'worker', 'document', :did, :pid, 'Fenced Doc', '{}'::jsonb, :ikey
                    )
                """), {
                    "aid": uuid.uuid4(), "ws": ws_id, "ts": datetime.now(timezone.utc),
                    "did": doc_id, "pid": proj_id, "ikey": uuid.uuid4(),
                })

        # 1. Initial claim succeeds once.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            assert await wconn.scalar(text("""
                SELECT public.validate_document_activity_claim(:ws, :did, 'document.processing_started')
            """), {"ws": ws_id, "did": doc_id}) is False
            claim_1 = await wconn.scalar(
                text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, NULL)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id},
            )
            assert claim_1["claimed"] is True
            claim_1_id = uuid.UUID(str(claim_1["claim_id"]))
            # The signed capability binds the dispatch generation. The claim
            # advances the document and private transaction lease to its next
            # generation; the matching lifecycle event must use that lease.
            dispatch_generation = int(
                await wconn.scalar(text("SELECT (public.worker_execution_scope()->>'generation')::integer"))
            )
            assert claim_1["generation"] == dispatch_generation + 1
            assert await wconn.scalar(text("""
                SELECT public.validate_document_activity_claim(:ws, :other_doc, 'document.processing_started')
            """), {"ws": ws_id, "other_doc": uuid.uuid4()}) is False
            assert await wconn.scalar(text("""
                SELECT public.validate_document_activity_claim(:other_ws, :did, 'document.processing_started')
            """), {"other_ws": uuid.uuid4(), "did": doc_id}) is False
            with pytest.raises(DBAPIError):
                async with wconn.begin_nested():
                    await wconn.execute(text("""
                        INSERT INTO public.activity_events (
                            id, workspace_id, category, event_type, schema_version, occurred_at,
                            actor_type, resource_type, resource_id, related_project_id, resource_label,
                            metadata, idempotency_key
                        ) VALUES (
                            :aid, :ws, 'documents', 'document.indexed', 1, :ts,
                            'worker', 'document', :did, :pid, 'Fenced Doc', '{}'::jsonb, :ikey
                        )
                    """), {
                        "aid": uuid.uuid4(), "ws": ws_id, "ts": datetime.now(timezone.utc),
                        "did": doc_id, "pid": proj_id, "ikey": uuid.uuid4(),
                    })
            await wconn.execute(text("""
                INSERT INTO public.activity_events (
                    id, workspace_id, category, event_type, schema_version, occurred_at,
                    actor_type, resource_type, resource_id, related_project_id, resource_label,
                    metadata, idempotency_key
                ) VALUES (
                    :aid, :ws, 'documents', 'document.processing_started', 1, :ts,
                    'worker', 'document', :did, :pid, 'Fenced Doc', '{}'::jsonb, :ikey
                )
            """), {
                "aid": uuid.uuid4(), "ws": ws_id, "ts": datetime.now(timezone.utc),
                "did": doc_id, "pid": proj_id, "ikey": uuid.uuid4(),
            })

        # The lease is transaction-bound: the same valid capability in a new
        # transaction cannot authorize activity for the prior transaction's claim.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            assert await wconn.scalar(text("""
                SELECT public.validate_document_activity_claim(:ws, :did, 'document.processing_started')
            """), {"ws": ws_id, "did": doc_id}) is False

        # 2. Fail attempt 1 -> issues retry credential 1, sets retry_count=1, non-notifying.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            fail_1 = await wconn.scalar(
                text("SELECT public.fail_document_ingestion_execution(:ws, :did, :tid, :cid, true)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id, "cid": claim_1_id},
            )
            assert fail_1["transitioned"] is True
            assert fail_1["retry_authorized"] is True
            assert fail_1["retry_count"] == 1
            cred_1 = fail_1["retry_credential"]
            await wconn.execute(text("""
                INSERT INTO public.activity_events (
                    id, workspace_id, category, event_type, schema_version, occurred_at,
                    actor_type, resource_type, resource_id, related_project_id, resource_label,
                    metadata, idempotency_key
                ) VALUES (
                    :aid, :ws, 'documents', 'document.processing_failed', 1, :ts,
                    'worker', 'document', :did, :pid, 'Fenced Doc', '{"failure_code":"other"}'::jsonb, :ikey
                )
            """), {"aid": uuid.uuid4(), "ws": ws_id, "ts": fail_1["failed_at"], "did": doc_id, "pid": proj_id, "ikey": uuid.uuid4()})

        async with admin_engine.connect() as aconn:
            assert await aconn.scalar(
                text("SELECT count(*) FROM public.notification_delivery_operations WHERE workspace_id = :ws"),
                {"ws": ws_id},
            ) == 0

        # 3. Repeated failure call with claim_1_id is rejected; stale fail cannot issue another credential.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            with pytest.raises(DBAPIError):
                await wconn.execute(
                    text("SELECT public.fail_document_ingestion_execution(:ws, :did, :tid, :cid, true)"),
                    {"ws": ws_id, "did": doc_id, "tid": task_id, "cid": claim_1_id},
                )

        # 4. Replaying original initial delivery (no retry credential) after failure is rejected.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            with pytest.raises(DBAPIError):
                await wconn.execute(
                    text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, NULL)"),
                    {"ws": ws_id, "did": doc_id, "tid": task_id},
                )

        # 5. Wrong retry credential is rejected.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            with pytest.raises(DBAPIError):
                await wconn.execute(
                    text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, :cred)"),
                    {"ws": ws_id, "did": doc_id, "tid": task_id, "cred": "0" * 64},
                )

        # 6. First authorized retry succeeds, fails, and issues second credential.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            claim_2 = await wconn.scalar(
                text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, :cred)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id, "cred": cred_1},
            )
            assert claim_2["claimed"] is True
            claim_2_id = uuid.UUID(str(claim_2["claim_id"]))

        # Duplicate retry credential (cred_1) is rejected after consumption.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            with pytest.raises(DBAPIError):
                await wconn.execute(
                    text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, :cred)"),
                    {"ws": ws_id, "did": doc_id, "tid": task_id, "cred": cred_1},
                )

        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            fail_2 = await wconn.scalar(
                text("SELECT public.fail_document_ingestion_execution(:ws, :did, :tid, :cid, true)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id, "cid": claim_2_id},
            )
            assert fail_2["retry_authorized"] is True
            assert fail_2["retry_count"] == 2
            cred_2 = fail_2["retry_credential"]

        # Replaying cred_1 at ordinal 2 is rejected.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            with pytest.raises(DBAPIError):
                await wconn.execute(
                    text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, :cred)"),
                    {"ws": ws_id, "did": doc_id, "tid": task_id, "cred": cred_1},
                )

        # 7. Second authorized retry claims and fails -> third retry authorization rejected.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            claim_3 = await wconn.scalar(
                text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, :cred)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id, "cred": cred_2},
            )
            assert claim_3["claimed"] is True
            claim_3_id = uuid.UUID(str(claim_3["claim_id"]))

        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            fail_3 = await wconn.scalar(
                text("SELECT public.fail_document_ingestion_execution(:ws, :did, :tid, :cid, true)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id, "cid": claim_3_id},
            )
            assert fail_3["transitioned"] is True
            assert fail_3["retry_authorized"] is False
            assert fail_3["retry_credential"] is None
            assert fail_3["retry_count"] == 2
    finally:
        await _cleanup_workspace(admin_engine, ws_id, user_id)
        await dispatcher_engine.dispose()
        await worker_engine.dispose()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_retry_credential_consumption_permits_only_one_claim_and_completion_notifies():
    """Concurrent consumption of one retry credential permits one claim; completion creates one notification."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)

    user_id, ws_id, proj_id, doc_id, event_id = await _seed_document_fixture(admin_engine, app_engine)
    try:
        task_id, ticket = await _dispatch_document_event(dispatcher_engine, event_id)

        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            claim_1 = await wconn.scalar(
                text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, NULL)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id},
            )
            claim_1_id = uuid.UUID(str(claim_1["claim_id"]))

        # Rollback of retry authorization transaction preserves processing state & retry_count=0.
        async with worker_engine.connect() as wconn:
            tx = await wconn.begin()
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            rolled_fail = await wconn.scalar(
                text("SELECT public.fail_document_ingestion_execution(:ws, :did, :tid, :cid, true)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id, "cid": claim_1_id},
            )
            assert rolled_fail["retry_authorized"] is True
            await tx.rollback()

        async with admin_engine.connect() as aconn:
            status_after_rb, retry_after_rb = (await aconn.execute(
                text("SELECT parsing_status, ingestion_retry_count FROM public.documents WHERE id = :did"),
                {"did": doc_id},
            )).one()
            assert status_after_rb == "processing"
            assert retry_after_rb == 0

        # Commit failure and issue retry credential 1.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            fail_1 = await wconn.scalar(
                text("SELECT public.fail_document_ingestion_execution(:ws, :did, :tid, :cid, true)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id, "cid": claim_1_id},
            )
            cred_1 = fail_1["retry_credential"]

        # Concurrent retry credential consumption permits exactly one claim.
        barrier_lock = asyncio.Barrier(2)

        async def _try_claim():
            async with worker_engine.begin() as wconn:
                await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
                await barrier_lock.wait()
                return await wconn.scalar(
                    text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, :cred)"),
                    {"ws": ws_id, "did": doc_id, "tid": task_id, "cred": cred_1},
                )

        res_a, res_b = await asyncio.gather(_try_claim(), _try_claim(), return_exceptions=True)
        successes = [r for r in (res_a, res_b) if isinstance(r, dict) and r.get("claimed") is True]
        failures = [r for r in (res_a, res_b) if isinstance(r, Exception)]
        assert len(successes) == 1
        assert len(failures) == 1
        winning_claim_id = uuid.UUID(str(successes[0]["claim_id"]))

        # Complete ingestion using winning claim and verify 1 notification obligation is created.
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            assert await wconn.scalar(
                text("SELECT public.begin_document_ingestion_completion(:ws, :did, :cid)"),
                {"ws": ws_id, "did": doc_id, "cid": winning_claim_id},
            ) is True
            comp = await wconn.scalar(
                text("SELECT public.complete_document_ingestion_execution(:ws, :did, :cid)"),
                {"ws": ws_id, "did": doc_id, "cid": winning_claim_id},
            )
            with pytest.raises(DBAPIError):
                async with wconn.begin_nested():
                    await wconn.execute(text("""
                        INSERT INTO public.activity_events (
                            id, workspace_id, category, event_type, schema_version, occurred_at,
                            actor_type, resource_type, resource_id, related_project_id, resource_label,
                            metadata, idempotency_key
                        ) VALUES (
                            :aid, :other_ws, 'documents', 'document.indexed', 1, :ts,
                            'worker', 'document', :did, :pid, 'Fenced Doc', '{}'::jsonb, :ikey
                        )
                    """), {
                        "aid": uuid.uuid4(), "other_ws": uuid.uuid4(),
                        "ts": comp["completed_at"], "did": doc_id, "pid": proj_id,
                        "ikey": uuid.uuid4(),
                    })
            indexed_activity_id = uuid.uuid4()
            indexed_idempotency_key = uuid.uuid4()
            await wconn.execute(text("""
                INSERT INTO public.activity_events (
                    id, workspace_id, category, event_type, schema_version, occurred_at,
                    actor_type, resource_type, resource_id, related_project_id, resource_label,
                    metadata, idempotency_key
                ) VALUES (
                    :aid, :ws, 'documents', 'document.indexed', 1, :ts,
                    'worker', 'document', :did, :pid, 'Fenced Doc', '{}'::jsonb, :ikey
                )
            """), {"aid": indexed_activity_id, "ws": ws_id, "ts": comp["completed_at"], "did": doc_id, "pid": proj_id, "ikey": indexed_idempotency_key})
            duplicate = await wconn.execute(text("""
                INSERT INTO public.activity_events (
                    id, workspace_id, category, event_type, schema_version, occurred_at,
                    actor_type, resource_type, resource_id, related_project_id, resource_label,
                    metadata, idempotency_key
                ) VALUES (
                    :aid, :ws, 'documents', 'document.indexed', 1, :ts,
                    'worker', 'document', :did, :pid, 'Fenced Doc', '{}'::jsonb, :ikey
                ) ON CONFLICT (workspace_id, idempotency_key) DO NOTHING
                RETURNING id
            """), {
                "aid": uuid.uuid4(), "ws": ws_id, "ts": comp["completed_at"],
                "did": doc_id, "pid": proj_id, "ikey": indexed_idempotency_key,
            })
            assert duplicate.scalar_one_or_none() is None

        async with admin_engine.begin() as aconn:
            delivery = (await aconn.execute(text("""
                SELECT o.id, o.user_id, o.activity_event_id, o.outbox_event_id, o.status,
                       e.aggregate_type, e.event_type, e.aggregate_id, e.payload::jsonb AS payload
                  FROM public.notification_delivery_operations o
                  JOIN public.outbox_events e ON e.id = o.outbox_event_id
                 WHERE o.workspace_id = :ws AND o.activity_event_id = :activity_id
            """), {"ws": ws_id, "activity_id": indexed_activity_id})).one()
            assert delivery.aggregate_type == "notification_deliveries"
            assert delivery.event_type == "notification.deliver"
            assert str(delivery.aggregate_id) == delivery.payload["delivery_id"]
            assert delivery.user_id == user_id
            assert delivery.activity_event_id == indexed_activity_id
            assert delivery.status == "pending"
            assert await aconn.scalar(
                text("SELECT count(*) FROM public.notification_delivery_operations WHERE workspace_id = :ws"),
                {"ws": ws_id},
            ) == 1

            # Mirror the SECURITY DEFINER owner context under FORCE RLS: an
            # ordinary owner SELECT sees the persisted event without requiring
            # an UPDATE policy for a row-locking SELECT.
            await aconn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            assert await aconn.scalar(text("""
                SELECT id FROM public.activity_events
                 WHERE id = :activity_id AND event_type = 'document.indexed'
            """), {"activity_id": indexed_activity_id}) == indexed_activity_id

        # Original delivery replay after completion is rejected.
        async with worker_engine.begin() as wconn:
            with pytest.raises(DBAPIError):
                await wconn.execute(
                    text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                    {"cap": ticket, "tid": str(task_id)},
                )
    finally:
        await _cleanup_workspace(admin_engine, ws_id, user_id)
        await dispatcher_engine.dispose()
        await worker_engine.dispose()
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_role_write_restrictions_republication_recovery_and_renewal_guards():
    """Verify runtime role privilege restrictions, dispatcher republication, recovery supersession, and renewal."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)

    user_id, ws_id, _proj_id, doc_id, event_id = await _seed_document_fixture(admin_engine, app_engine)
    try:
        # 1. Runtime roles cannot directly modify retry counters, hashes, or claims.
        async with admin_engine.connect() as aconn:
            for role in ("storm_app", "storm_worker", "storm_dispatcher"):
                for col in (
                    "ingestion_generation",
                    "active_ingestion_event_id",
                    "active_ingestion_claim_id",
                    "ingestion_retry_count",
                    "pending_ingestion_retry_token_hash",
                ):
                    assert await aconn.scalar(
                        text("SELECT pg_catalog.has_column_privilege(:r, 'public.documents', :c, 'UPDATE')"),
                        {"r": role, "c": col},
                    ) is False
            for col in ("active_ingestion_claim_id", "pending_ingestion_retry_token_hash"):
                assert await aconn.scalar(
                    text("SELECT pg_catalog.has_column_privilege('storm_worker', 'public.documents', :c, 'SELECT')"),
                    {"c": col},
                ) is False

        task_id, ticket = await _dispatch_document_event(dispatcher_engine, event_id)
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            claim_1 = await wconn.scalar(
                text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, NULL)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id},
            )
            claim_1_id = uuid.UUID(str(claim_1["claim_id"]))

        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": ticket, "tid": str(task_id)})
            fail_1 = await wconn.scalar(
                text("SELECT public.fail_document_ingestion_execution(:ws, :did, :tid, :cid, true)"),
                {"ws": ws_id, "did": doc_id, "tid": task_id, "cid": claim_1_id},
            )
            cred_1 = fail_1["retry_credential"]

        # 2. Force capability expiry in admin fixture: renewal must fail closed on non-processing doc,
        # and dispatcher republication must NOT reset retry budget or restore initial authorization.
        past = datetime.now(timezone.utc) - timedelta(hours=2)
        async with admin_engine.begin() as aconn:
            await aconn.execute(
                text("UPDATE public.outbox_events SET capability_expires_at = :exp WHERE id = :eid"),
                {"exp": past, "eid": event_id},
            )

        async with worker_engine.begin() as wconn:
            with pytest.raises(DBAPIError):
                await wconn.execute(
                    text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                    {"cap": ticket, "tid": str(task_id)},
                )

        async with dispatcher_engine.begin() as dconn:
            republished = await dconn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cut, 10, 3)"),
                {"now": datetime.now(timezone.utc), "cut": past},
            )
            assert republished == 0

        async with admin_engine.connect() as aconn:
            rc_after = await aconn.scalar(
                text("SELECT ingestion_retry_count FROM public.documents WHERE id = :did"),
                {"did": doc_id},
            )
            assert rc_after == 1

        # 3. Controlled recovery supersedes previous event/credential and resets budget.
        rec_event_id = uuid.uuid4()
        async with app_engine.begin() as conn:
            await _set_app_workspace(conn, ws_id)
            await conn.execute(text("""
                INSERT INTO public.outbox_events (
                    id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count
                ) VALUES (
                    :eid, :ws, 'documents', :did, 'document.ingest', :payload::json, 'pending', 0
                )
            """), {
                "eid": rec_event_id,
                "ws": ws_id,
                "did": doc_id,
                "payload": json.dumps({"document_id": str(doc_id), "workspace_id": str(ws_id)}),
            })

        async with admin_engine.connect() as aconn:
            rc_rec, hash_rec, active_ev = (await aconn.execute(
                text("SELECT ingestion_retry_count, pending_ingestion_retry_token_hash, active_ingestion_event_id FROM public.documents WHERE id = :did"),
                {"did": doc_id},
            )).one()
            assert rc_rec == 0
            assert hash_rec is None
            assert active_ev == rec_event_id

        rec_task_id, rec_ticket = await _dispatch_document_event(dispatcher_engine, rec_event_id)
        async with worker_engine.begin() as wconn:
            await wconn.execute(text("SELECT public.establish_worker_execution_context(:cap, :tid)"), {"cap": rec_ticket, "tid": str(rec_task_id)})
            with pytest.raises(DBAPIError):
                await wconn.execute(
                    text("SELECT public.claim_document_ingestion_execution(:ws, :did, :tid, :cred)"),
                    {"ws": ws_id, "did": doc_id, "tid": rec_task_id, "cred": cred_1},
                )
    finally:
        await _cleanup_workspace(admin_engine, ws_id, user_id)
        await dispatcher_engine.dispose()
        await worker_engine.dispose()
        await app_engine.dispose()
        await admin_engine.dispose()
