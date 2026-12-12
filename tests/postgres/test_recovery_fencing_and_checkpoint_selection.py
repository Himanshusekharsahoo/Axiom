"""PostgreSQL integration tests for recovery fencing and checkpoint selection.

Targets an explicitly allowlisted isolated database upgraded through migration
`0047_expired_dispatch_recovery_integrity` (with repaired migration
`0019_checkpoint_aware_automatic_recovery`). Tests are skipped unless explicit
isolated PostgreSQL role URLs are configured.
"""

from __future__ import annotations

import json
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
    reason="Set isolated PostgreSQL role URLs for recovery and checkpoint coverage",
)


async def _assert_isolated_admin(conn) -> None:
    db_name, is_superuser = (
        await conn.execute(
            text("SELECT current_database(), rolsuper FROM pg_roles WHERE rolname = current_user")
        )
    ).one()
    assert db_name == isolated_test_target(ADMIN_URL)[2] and is_superuser, "Refusing to use a non-isolated database"


async def _set_app_workspace(conn, workspace_id: uuid.UUID) -> None:
    await set_isolated_workspace_context(conn, workspace_id, ADMIN_URL)


async def _cleanup_workspaces(admin_engine, *, workspaces: list[uuid.UUID], users: list[uuid.UUID]) -> None:
    async with admin_engine.begin() as conn:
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
            text("DELETE FROM public.research_checkpoints WHERE workspace_id = ANY(:ws)"),
            {"ws": workspaces},
        )
        await conn.execute(
            text("DELETE FROM public.research_execution_attempts WHERE workspace_id = ANY(:ws)"),
            {"ws": workspaces},
        )
        await conn.execute(
            text("DELETE FROM public.research_execution_configs WHERE workspace_id = ANY(:ws)"),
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


async def _bound_recovery_cursor_to_events(admin_engine, event_ids: list[uuid.UUID]) -> None:
    """Limit a recovery regression sweep to its own ordered fixture events."""
    async with admin_engine.begin() as conn:
        first = (
            await conn.execute(
                text("SELECT updated_at, id FROM public.outbox_events "
                     "WHERE id = ANY(:event_ids) ORDER BY updated_at, id LIMIT 1"),
                {"event_ids": event_ids},
            )
        ).one()
        last = (
            await conn.execute(
                text("SELECT updated_at, id FROM public.outbox_events "
                     "WHERE id = ANY(:event_ids) ORDER BY updated_at DESC, id DESC LIMIT 1"),
                {"event_ids": event_ids},
            )
        ).one()
        await conn.execute(
            text("UPDATE private_security.dispatch_recovery_cursor "
                 "SET cursor_updated_at = CAST(:first_at AS timestamptz) - interval '1 microsecond', "
                 "cursor_event_id = '00000000-0000-0000-0000-000000000000', "
                 "scan_ceiling_updated_at = :last_at, scan_ceiling_event_id = :last_id "
                 "WHERE cursor_name = 'expired_worker_dispatches'"),
            {"first_at": first.updated_at, "last_at": last.updated_at, "last_id": last.id},
        )


async def _drop_candidate_failure_trigger(admin_engine) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(text("DROP TRIGGER IF EXISTS test_fail_recovery_candidate_insert ON public.outbox_events"))
        await conn.execute(text("DROP FUNCTION IF EXISTS public.test_fail_recovery_candidate_insert()"))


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


@pytest.mark.asyncio
async def test_select_recovery_checkpoint_metadata_empty_smoke_and_privilege_boundaries():
    """Verify repaired select_recovery_checkpoint metadata, empty smoke query, and role isolation."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    missing = uuid.UUID(int=0)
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
                               has_function_privilege('storm_dispatcher', p.oid, 'EXECUTE') AS dispatcher_exec,
                               has_function_privilege('storm_app', p.oid, 'EXECUTE') AS app_exec,
                               has_function_privilege('storm_worker', p.oid, 'EXECUTE') AS worker_exec,
                               pg_get_function_result(p.oid) AS result_type,
                               pg_get_functiondef(p.oid) AS definition
                          FROM pg_proc p
                          JOIN pg_namespace n ON n.oid = p.pronamespace
                          JOIN pg_roles r ON r.oid = p.proowner
                         WHERE n.nspname = 'public'
                           AND p.proname = 'select_recovery_checkpoint'
                        """
                    )
                )
            ).one()
            assert meta.owner == "storm_schema_owner"
            assert meta.prosecdef is True
            assert meta.proconfig == ["search_path=pg_catalog, public, pg_temp"]
            assert meta.public_exec is False
            assert meta.dispatcher_exec is True
            assert meta.app_exec is False
            assert meta.worker_exec is False
            assert (
                "checkpoint_id uuid, producing_attempt_id uuid, completed_stage text, "
                "checkpoint_created_at timestamp with time zone"
            ) in meta.result_type
            assert "research_job_id :=" not in meta.definition
            assert "workspace_id :=" not in meta.definition
            assert "producing_attempt_id > p_current_attempt_count" not in meta.definition
            assert "att.fence_generation <= p_current_attempt_count" in meta.definition

        async with dispatcher_engine.connect() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_dispatcher"
            rows = (
                await conn.execute(
                    text(
                        """
                        SELECT checkpoint_id, producing_attempt_id, completed_stage, checkpoint_created_at
                          FROM public.select_recovery_checkpoint(:ws, :jid, :cfg, :sha, 1)
                        """
                    ),
                    {"ws": missing, "jid": missing, "cfg": missing, "sha": "0" * 64},
                )
            ).all()
            assert rows == []

        for unauthorized_engine, expected_role in ((app_engine, "storm_app"), (worker_engine, "storm_worker")):
            with pytest.raises(DBAPIError):
                async with unauthorized_engine.connect() as conn:
                    assert await conn.scalar(text("SELECT session_user")) == expected_role
                    await conn.execute(
                        text(
                            "SELECT * FROM public.select_recovery_checkpoint(:ws, :jid, :cfg, :sha, 1)"
                        ),
                        {"ws": missing, "jid": missing, "cfg": missing, "sha": "0" * 64},
                    )
    finally:
        await worker_engine.dispose()
        await app_engine.dispose()
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_select_recovery_checkpoint_candidate_selection_fencing_and_isolation():
    """Exercise repaired candidate selection, fence generation bounds, and scope isolation."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)

    user_id = uuid.uuid4()
    ws_a, ws_b = uuid.uuid4(), uuid.uuid4()
    proj_a, proj_b = uuid.uuid4(), uuid.uuid4()
    job_a, job_other, job_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cfg_a, cfg_other, cfg_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    att_1, att_2, att_3_running, att_4_future, att_other_job, att_ws_b = (
        uuid.uuid4() for _ in range(6)
    )
    cp_ev, cp_kn, cp_running_rep, cp_future_rep, cp_other_job, cp_ws_b = (
        uuid.uuid4() for _ in range(6)
    )

    sha_a = "a" * 64
    sha_other = "c" * 64
    sha_b = "d" * 64
    payload_sha = "b" * 64
    now = datetime.now(timezone.utc)
    seeded = False
    try:
        async with admin_engine.begin() as conn:
            await _assert_isolated_admin(conn)
            await conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version)
                    VALUES (:uid, :email, 'unused', true, true, 1)
                    """
                ),
                {"uid": user_id, "email": f"cp-select-{user_id.hex}@example.test"},
            )
            for wid, name in ((ws_a, "Checkpoint WS A"), (ws_b, "Checkpoint WS B")):
                await conn.execute(
                    text("INSERT INTO public.workspaces (id, name, slug) VALUES (:ws, :name, :slug)"),
                    {"ws": wid, "name": name, "slug": f"cp-{wid.hex}"},
                )
                await conn.execute(
                    text(
                        """
                        INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active)
                        VALUES (:mid, :ws, :uid, 'researcher', true)
                        """
                    ),
                    {"mid": uuid.uuid4(), "ws": wid, "uid": user_id},
                )
            await conn.execute(
                text("INSERT INTO public.projects (id, workspace_id, name) VALUES (:pid, :ws, 'Proj A'), (:pidb, :wsb, 'Proj B')"),
                {"pid": proj_a, "ws": ws_a, "pidb": proj_b, "wsb": ws_b},
            )
            for jid, wid, pid, topic in (
                (job_a, ws_a, proj_a, "Primary checkpoint job"),
                (job_other, ws_a, proj_a, "Secondary job in ws_a"),
                (job_b, ws_b, proj_b, "Cross workspace job"),
            ):
                await conn.execute(
                    text(
                        """
                        INSERT INTO public.research_jobs (
                            id, workspace_id, project_id, created_by_user_id, idempotency_key,
                            topic, engine_type, status, attempt_count
                        ) VALUES (
                            :jid, :ws, :pid, :uid, :idem, :topic, 'native', 'running', 2
                        )
                        """
                    ),
                    {"jid": jid, "ws": wid, "pid": pid, "uid": user_id, "idem": f"cp-{jid}", "topic": topic},
                )
            for cid, wid, jid, sha in (
                (cfg_a, ws_a, job_a, sha_a),
                (cfg_other, ws_a, job_other, sha_other),
                (cfg_b, ws_b, job_b, sha_b),
            ):
                await conn.execute(
                    text(
                        """
                        INSERT INTO public.research_execution_configs (
                            id, workspace_id, research_job_id, schema_version, engine_type,
                            config_json, config_sha256
                        ) VALUES (
                            :cid, :ws, :jid, 1, 'native', '{}'::jsonb, :sha
                        )
                        """
                    ),
                    {"cid": cid, "ws": wid, "jid": jid, "sha": sha},
                )
            for aid, wid, jid, gen, origin, state, ended in (
                (att_1, ws_a, job_a, 1, "initial", "interrupted", now - timedelta(minutes=20)),
                (att_2, ws_a, job_a, 2, "automatic_retry", "failed", now - timedelta(minutes=10)),
                (att_3_running, ws_a, job_a, 3, "automatic_retry", "running", None),
                (att_4_future, ws_a, job_a, 4, "automatic_retry", "interrupted", now - timedelta(minutes=5)),
                (att_other_job, ws_a, job_other, 1, "initial", "failed", now - timedelta(minutes=5)),
                (att_ws_b, ws_b, job_b, 1, "initial", "failed", now - timedelta(minutes=5)),
            ):
                await conn.execute(
                    text(
                        """
                        INSERT INTO public.research_execution_attempts (
                            id, workspace_id, research_job_id, fence_generation, origin,
                            state, started_at, ended_at
                        ) VALUES (
                            :aid, :ws, :jid, :gen, :origin, :state, :started, :ended
                        )
                        """
                    ),
                    {
                        "aid": aid,
                        "ws": wid,
                        "jid": jid,
                        "gen": gen,
                        "origin": origin,
                        "state": state,
                        "started": now - timedelta(minutes=30),
                        "ended": ended,
                    },
                )
            for cpid, wid, jid, aid, cid, stage, sha, created in (
                (cp_ev, ws_a, job_a, att_1, cfg_a, "evidence_ready", sha_a, now - timedelta(minutes=19)),
                (cp_kn, ws_a, job_a, att_2, cfg_a, "knowledge_ready", sha_a, now - timedelta(minutes=9)),
                (cp_running_rep, ws_a, job_a, att_3_running, cfg_a, "report_ready", sha_a, now - timedelta(minutes=2)),
                (cp_future_rep, ws_a, job_a, att_4_future, cfg_a, "report_ready", sha_a, now - timedelta(minutes=1)),
                (cp_other_job, ws_a, job_other, att_other_job, cfg_other, "report_ready", sha_other, now - timedelta(minutes=1)),
                (cp_ws_b, ws_b, job_b, att_ws_b, cfg_b, "report_ready", sha_b, now - timedelta(minutes=1)),
            ):
                await conn.execute(
                    text(
                        """
                        INSERT INTO public.research_checkpoints (
                            id, workspace_id, research_job_id, producing_attempt_id,
                            execution_config_id, engine_type, completed_stage, schema_version,
                            pipeline_compatibility_version, execution_config_sha256,
                            payload_sha256, payload_bytes, payload_json, created_at
                        ) VALUES (
                            :cpid, :ws, :jid, :aid, :cid, 'native', :stage, 1,
                            'native-e2e9-v2', :sha, :psha, 256, CAST(:payload_json AS jsonb), :created
                        )
                        """
                    ),
                    {
                        "cpid": cpid,
                        "ws": wid,
                        "jid": jid,
                        "aid": aid,
                        "cid": cid,
                        "stage": stage,
                        "sha": sha,
                        "psha": payload_sha,
                        "payload_json": json.dumps({"ok": True}),
                        "created": created,
                    },
                )
        seeded = True

        async with dispatcher_engine.connect() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_dispatcher"
            q = text(
                """
                SELECT checkpoint_id, producing_attempt_id, completed_stage, checkpoint_created_at
                  FROM public.select_recovery_checkpoint(:ws, :jid, :cid, :sha, :att_count)
                """
            )
            rows_gen2 = (
                await conn.execute(q, {"ws": ws_a, "jid": job_a, "cid": cfg_a, "sha": sha_a, "att_count": 2})
            ).all()
            assert [(r.checkpoint_id, r.producing_attempt_id, r.completed_stage) for r in rows_gen2] == [
                (cp_kn, att_2, "knowledge_ready"),
                (cp_ev, att_1, "evidence_ready"),
            ]
            assert rows_gen2[0].checkpoint_created_at is not None

            # Running attempt at generation 3 must remain excluded (`state IN ('failed', 'interrupted')`).
            rows_gen3 = (
                await conn.execute(q, {"ws": ws_a, "jid": job_a, "cid": cfg_a, "sha": sha_a, "att_count": 3})
            ).all()
            assert [r.checkpoint_id for r in rows_gen3] == [cp_kn, cp_ev]

            # Raising p_current_attempt_count to 4 unlocks the higher report_ready checkpoint.
            rows_gen4 = (
                await conn.execute(q, {"ws": ws_a, "jid": job_a, "cid": cfg_a, "sha": sha_a, "att_count": 4})
            ).all()
            assert [r.checkpoint_id for r in rows_gen4] == [cp_future_rep, cp_kn, cp_ev]

            # Workspace, job, execution_config, and config_sha256 restrictions fail closed.
            for bad_params in (
                {"ws": ws_b, "jid": job_a, "cid": cfg_a, "sha": sha_a, "att_count": 4},
                {"ws": ws_a, "jid": job_other, "cid": cfg_a, "sha": sha_a, "att_count": 4},
                {"ws": ws_a, "jid": job_a, "cid": cfg_other, "sha": sha_a, "att_count": 4},
                {"ws": ws_a, "jid": job_a, "cid": cfg_a, "sha": "f" * 64, "att_count": 4},
            ):
                assert (await conn.execute(q, bad_params)).all() == []
    finally:
        if seeded:
            await _cleanup_workspaces(admin_engine, workspaces=[ws_a, ws_b], users=[user_id])
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_stale_attempt_reconciliation_retry_boundary_and_terminal_preservation():
    """Verify atomic stale-job recovery, attempt reconciliation, retry exhaustion, and terminal preservation."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)

    user_id, workspace_id, project_id = (uuid.uuid4() for _ in range(3))
    job_retry, job_exhausted, job_completed = (uuid.uuid4() for _ in range(3))
    att_retry_running, cfg_retry, att_failed_gen1, cp_retry = (uuid.uuid4() for _ in range(4))
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    now = datetime.now(timezone.utc)
    sha_cfg = "e" * 64
    seeded = False
    try:
        async with admin_engine.begin() as conn:
            await _assert_isolated_admin(conn)
            await conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version)
                    VALUES (:uid, :email, 'unused', true, true, 1)
                    """
                ),
                {"uid": user_id, "email": f"recovery-fence-{user_id.hex}@example.test"},
            )
            await conn.execute(
                text("INSERT INTO public.workspaces (id, name, slug) VALUES (:ws, 'Recovery Fencing', :slug)"),
                {"ws": workspace_id, "slug": f"rec-fence-{workspace_id.hex}"},
            )
            await conn.execute(
                text("INSERT INTO public.projects (id, workspace_id, name) VALUES (:pid, :ws, 'Recovery Project')"),
                {"pid": project_id, "ws": workspace_id},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active)
                    VALUES (:mid, :ws, :uid, 'researcher', true)
                    """
                ),
                {"mid": uuid.uuid4(), "ws": workspace_id, "uid": user_id},
            )
            for jid, topic, status_val, attempt_count, completed_at in (
                (job_retry, "Retryable running job", "running", 2, None),
                (job_exhausted, "Retry exhausted job", "running", 4, None),
                (job_completed, "Already completed job", "completed", 2, old),
            ):
                await conn.execute(
                    text(
                        """
                        INSERT INTO public.research_jobs (
                            id, workspace_id, project_id, created_by_user_id, idempotency_key,
                            topic, engine_type, status, attempt_count, heartbeat_at, updated_at, completed_at
                        ) VALUES (
                            :jid, :ws, :pid, :uid, :idem, :topic, 'native', :status, :att, :old, :old, :comp
                        )
                        """
                    ),
                    {
                        "jid": jid,
                        "ws": workspace_id,
                        "pid": project_id,
                        "uid": user_id,
                        "idem": f"rec-{jid}",
                        "topic": topic,
                        "status": status_val,
                        "att": attempt_count,
                        "old": old,
                        "comp": completed_at,
                    },
                )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.research_execution_configs (
                        id, workspace_id, research_job_id, schema_version, engine_type,
                        config_json, config_sha256
                    ) VALUES (
                        :cid, :ws, :jid, 1, 'native', '{}'::jsonb, :sha
                    )
                    """
                ),
                {"cid": cfg_retry, "ws": workspace_id, "jid": job_retry, "sha": sha_cfg},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.research_execution_attempts (
                        id, workspace_id, research_job_id, fence_generation, origin,
                        state, started_at, ended_at
                    ) VALUES
                        (:aid1, :ws, :jid, 1, 'initial', 'failed', :t1, :t2),
                        (:aid2, :ws, :jid, 2, 'automatic_retry', 'running', :t2, NULL)
                    """
                ),
                {
                    "aid1": att_failed_gen1,
                    "aid2": att_retry_running,
                    "ws": workspace_id,
                    "jid": job_retry,
                    "t1": old - timedelta(minutes=10),
                    "t2": old - timedelta(minutes=5),
                },
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.research_checkpoints (
                        id, workspace_id, research_job_id, producing_attempt_id,
                        execution_config_id, engine_type, completed_stage, schema_version,
                        pipeline_compatibility_version, execution_config_sha256,
                        payload_sha256, payload_bytes, payload_json
                    ) VALUES (
                        :cpid, :ws, :jid, :aid1, :cid, 'native', 'knowledge_ready', 1,
                        'native-e2e9-v2', :sha, :psha, 128, CAST(:payload_json AS jsonb)
                    )
                    """
                ),
                {
                    "cpid": cp_retry,
                    "ws": workspace_id,
                    "jid": job_retry,
                    "aid1": att_failed_gen1,
                    "cid": cfg_retry,
                    "sha": sha_cfg,
                    "psha": "b" * 64,
                    "payload_json": json.dumps({"ok": True}),
                },
            )
        seeded = True

        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(text("SELECT session_user")) == "storm_dispatcher"
            recovered = (
                await conn.execute(
                    text(
                        """
                        SELECT research_job_id, resulting_status, resulting_attempt_count
                          FROM public.recover_stale_research_jobs(:cutoff, :now, :err, :max_attempts)
                        """
                    ),
                    {
                        "cutoff": now - timedelta(minutes=30),
                        "now": now,
                        "err": "worker heartbeat timeout",
                        "max_attempts": 3,
                    },
                )
            ).all()
            by_job = {row.research_job_id: row for row in recovered}
            assert by_job[job_retry].resulting_status == "queued"
            assert by_job[job_retry].resulting_attempt_count == 2
            assert by_job[job_exhausted].resulting_status == "failed"
            assert by_job[job_exhausted].resulting_attempt_count == 4
            assert job_completed not in by_job

            reconciled_id = await conn.scalar(
                text("SELECT public.reconcile_stale_execution_attempt(:ws, :jid, 2)"),
                {"ws": workspace_id, "jid": job_retry},
            )
            assert reconciled_id == att_retry_running

            # Bind checkpoint restoration onto the newly created pending retry outbox event.
            selected = (
                await conn.execute(
                    text(
                        """
                        SELECT checkpoint_id, producing_attempt_id
                          FROM public.select_recovery_checkpoint(:ws, :jid, :cid, :sha, 2)
                        """
                    ),
                    {"ws": workspace_id, "jid": job_retry, "cid": cfg_retry, "sha": sha_cfg},
                )
            ).one()
            assert selected.checkpoint_id == cp_retry
            assert selected.producing_attempt_id == att_failed_gen1

            retry_event_id = await conn.scalar(
                text(
                    """
                    SELECT id FROM public.outbox_events
                     WHERE workspace_id = :ws AND aggregate_id = :jid AND status = 'pending'
                    """
                ),
                {"ws": workspace_id, "jid": job_retry},
            )
            assert retry_event_id is not None

            prepared_id = await conn.scalar(
                text(
                    """
                    SELECT public.prepare_recovery_dispatch(
                        :ws, :jid, :eid,
                        jsonb_build_object(
                            'execution_origin', 'automatic_retry',
                            'checkpoint_restore', jsonb_build_object(
                                'checkpoint_id', CAST(:cpid AS text),
                                'producing_attempt_id', CAST(:aid1 AS text)
                            )
                        )
                    )
                    """
                ),
                {
                    "ws": workspace_id,
                    "jid": job_retry,
                    "eid": retry_event_id,
                    "cpid": str(cp_retry),
                    "aid1": str(att_failed_gen1),
                },
            )
            assert prepared_id == retry_event_id

        async with admin_engine.connect() as conn:
            job_rows = {
                row.id: row
                for row in (
                    await conn.execute(
                        text(
                            """
                            SELECT id, status, heartbeat_at, current_dispatch_event_id
                              FROM public.research_jobs
                             WHERE id = ANY(:jids)
                            """
                        ),
                        {"jids": [job_retry, job_exhausted, job_completed]},
                    )
                ).all()
            }
            assert job_rows[job_retry].status == "queued"
            assert job_rows[job_retry].heartbeat_at is None
            assert job_rows[job_retry].current_dispatch_event_id == retry_event_id
            assert job_rows[job_exhausted].status == "failed"
            assert job_rows[job_completed].status == "completed"

            att_row = (
                await conn.execute(
                    text(
                        """
                        SELECT state, failure_code, ended_at
                          FROM public.research_execution_attempts
                         WHERE id = :aid
                        """
                    ),
                    {"aid": att_retry_running},
                )
            ).one()
            assert att_row.state == "interrupted"
            assert att_row.failure_code == "worker_interrupted"
            assert att_row.ended_at is not None

            # Retry-exhausted job must not receive a pending retry dispatch.
            exhausted_dispatches = await conn.scalar(
                text(
                    """
                    SELECT count(*) FROM public.outbox_events
                     WHERE workspace_id = :ws AND aggregate_id = :jid AND event_type = 'job.dispatch'
                    """
                ),
                {"ws": workspace_id, "jid": job_exhausted},
            )
            assert exhausted_dispatches == 0
    finally:
        if seeded:
            await _cleanup_workspaces(admin_engine, workspaces=[workspace_id], users=[user_id])
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_duplicate_redispatch_prevention_supersession_and_superseded_worker_rejection():
    """Verify active-dispatch uniqueness, expired dispatch supersession, and superseded worker fencing."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)

    user_id, workspace_id, project_id, job_id, cfg_id, ineligible_job_id, ineligible_cfg_id = (uuid.uuid4() for _ in range(7))
    unlinked_job_id = uuid.uuid4()
    eid_1, eid_dup, task_1, task_2 = (uuid.uuid4() for _ in range(4))
    ineligible_event_id, ineligible_task_id = (uuid.uuid4() for _ in range(2))
    unrelated_event_id, unlinked_event_id = (uuid.uuid4() for _ in range(2))
    now = datetime.now(timezone.utc)
    seeded = False
    saved_recovery_cursor = None
    body_error = None
    try:
        async with admin_engine.begin() as conn:
            await _assert_isolated_admin(conn)
            saved_recovery_cursor = (
                await conn.execute(
                    text("SELECT cursor_updated_at, cursor_event_id, scan_ceiling_updated_at, scan_ceiling_event_id FROM private_security.dispatch_recovery_cursor WHERE cursor_name = 'expired_worker_dispatches'")
                )
            ).one()
            await conn.execute(
                text("UPDATE private_security.dispatch_recovery_cursor SET cursor_updated_at = NULL, cursor_event_id = NULL, scan_ceiling_updated_at = NULL, scan_ceiling_event_id = NULL WHERE cursor_name = 'expired_worker_dispatches'")
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version)
                    VALUES (:uid, :email, 'unused', true, true, 1)
                    """
                ),
                {"uid": user_id, "email": f"supersede-{user_id.hex}@example.test"},
            )
            await conn.execute(
                text("INSERT INTO public.workspaces (id, name, slug) VALUES (:ws, 'Supersession WS', :slug)"),
                {"ws": workspace_id, "slug": f"sup-{workspace_id.hex}"},
            )
            await conn.execute(
                text("INSERT INTO public.projects (id, workspace_id, name) VALUES (:pid, :ws, 'Supersession Project')"),
                {"pid": project_id, "ws": workspace_id},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active)
                    VALUES (:mid, :ws, :uid, 'researcher', true)
                    """
                ),
                {"mid": uuid.uuid4(), "ws": workspace_id, "uid": user_id},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.research_jobs (
                        id, workspace_id, project_id, created_by_user_id, idempotency_key,
                        topic, engine_type, status, attempt_count
                    ) VALUES (
                        :jid, :ws, :pid, :uid, :idem, 'dispatch supersession test',
                        'native', 'queued', 1
                    )
                    """
                ),
                {"jid": job_id, "ws": workspace_id, "pid": project_id, "uid": user_id, "idem": f"sup-{job_id}"},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.research_jobs (
                        id, workspace_id, project_id, created_by_user_id, idempotency_key,
                        topic, engine_type, status, attempt_count
                    ) VALUES (
                        :jid, :ws, :pid, :uid, :idem, 'historical ineligible dispatch',
                        'native', 'queued', 1
                    )
                    """
                ),
                {"jid": ineligible_job_id, "ws": workspace_id, "pid": project_id, "uid": user_id, "idem": f"ineligible-{ineligible_job_id}"},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.research_execution_configs (
                        id, workspace_id, research_job_id, schema_version, engine_type,
                        config_json, config_sha256
                    ) VALUES (
                        :cid, :ws, :jid, 1, 'native', '{}'::jsonb, :sha
                    )
                    """
                ),
                {"cid": cfg_id, "ws": workspace_id, "jid": job_id, "sha": "f" * 64},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.research_execution_configs (
                        id, workspace_id, research_job_id, schema_version, engine_type,
                        config_json, config_sha256
                    ) VALUES (
                        :cid, :ws, :jid, 1, 'native', '{}'::jsonb, :sha
                    )
                    """
                ),
                {"cid": ineligible_cfg_id, "ws": workspace_id, "jid": ineligible_job_id, "sha": "e" * 64},
            )
            await conn.execute(text("""
                INSERT INTO public.research_jobs (
                    id, workspace_id, project_id, created_by_user_id, idempotency_key,
                    topic, engine_type, status, attempt_count
                ) VALUES (
                    :jid, :ws, :pid, :uid, :idem,
                    'unlinked superseded policy fixture', 'native', 'queued', 1
                )
            """), {
                "jid": unlinked_job_id, "ws": workspace_id, "pid": project_id,
                "uid": user_id, "idem": f"unlinked-{unlinked_job_id}",
            })
        seeded = True

        # Create valid dispatches; the older candidate is terminalized through
        # the authorized worker path so recovery must skip it without starving eid_1.
        # Initial outbox event binds current_dispatch_event_id; a second active dispatch violates unique index.
        async with app_engine.begin() as conn:
            await _set_app_workspace(conn, workspace_id)
            await conn.execute(
                text(
                    """
                    INSERT INTO public.outbox_events (
                        id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count
                    ) VALUES (
                        :eid, :ws, 'research_jobs', :jid, 'job.dispatch', CAST(:payload AS jsonb), 'pending', 0
                    )
                    """
                ),
                {"eid": ineligible_event_id, "ws": workspace_id, "jid": ineligible_job_id,
                 "payload": json.dumps({"research_job_id": str(ineligible_job_id)})},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO public.outbox_events (
                        id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count
                    ) VALUES (
                        :eid, :ws, 'research_jobs', :jid, 'job.dispatch', CAST(:payload AS jsonb), 'pending', 0
                    )
                    """
                ),
                {"eid": eid_1, "ws": workspace_id, "jid": job_id, "payload": json.dumps({"research_job_id": str(job_id)})},
            )
        ineligible_expiry = now - timedelta(minutes=30)
        async with dispatcher_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"),
                {"eid": ineligible_event_id},
            )
            ineligible_capability = await conn.scalar(
                text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                {"eid": ineligible_event_id, "tid": ineligible_task_id},
            )
            assert await conn.scalar(
                text("SELECT public.mark_outbox_published(:eid, :published_at)"),
                {"eid": ineligible_event_id, "published_at": now - timedelta(minutes=20)},
            ) is True
        async with worker_engine.begin() as conn:
            await conn.execute(
                text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                {"cap": ineligible_capability, "tid": str(ineligible_task_id)},
            )
            claimed_generation = await conn.scalar(
                text("SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"),
                {"ws": workspace_id, "jid": ineligible_job_id, "pid": project_id,
                 "tid": ineligible_task_id},
            )
            assert claimed_generation == 2
            await conn.execute(text("""
                INSERT INTO public.activity_events (
                    id, workspace_id, category, event_type, schema_version, occurred_at,
                    actor_type, resource_type, resource_id, related_project_id,
                    resource_label, metadata, idempotency_key
                ) VALUES (
                    :aid, :ws, 'research', 'research.failed', 1, :now,
                    'worker', 'research_job', :jid, :pid,
                    'historical ineligible dispatch', '{"failure_code":"other"}'::jsonb, :idem
                )
            """), {
                "aid": uuid.uuid4(), "ws": workspace_id, "now": now,
                "jid": ineligible_job_id, "pid": project_id, "idem": uuid.uuid4(),
            })
            changed = await conn.execute(
                text("UPDATE public.research_jobs SET status = 'failed', completed_at = :now, "
                     "error_message = 'controlled recovery fixture failure' "
                     "WHERE workspace_id = :ws AND id = :jid AND status = 'running' "
                     "AND attempt_count = 2 AND celery_task_id = :tid"),
                {"now": now, "ws": workspace_id, "jid": ineligible_job_id,
                 "tid": str(ineligible_task_id)},
            )
            assert changed.rowcount == 1

        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    UPDATE public.outbox_events
                       SET capability_issued_at = :issued,
                           capability_expires_at = :expired,
                           updated_at = :old
                     WHERE id = :eid
                    """
                ),
                {"issued": ineligible_expiry - timedelta(minutes=5),
                 "expired": ineligible_expiry, "old": now - timedelta(minutes=40), "eid": ineligible_event_id},
            )
        with pytest.raises(DBAPIError):
            async with app_engine.begin() as conn:
                await _set_app_workspace(conn, workspace_id)
                await conn.execute(
                    text(
                        """
                        INSERT INTO public.outbox_events (
                            id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count
                        ) VALUES (
                            :eid, :ws, 'research_jobs', :jid, 'job.dispatch', CAST(:payload AS jsonb), 'pending', 0
                        )
                        """
                    ),
                    {"eid": eid_dup, "ws": workspace_id, "jid": job_id, "payload": json.dumps({"research_job_id": str(job_id)})},
                )

        async with dispatcher_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"),
                {"eid": eid_1},
            )
            cap_1 = await conn.scalar(
                text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                {"eid": eid_1, "tid": task_1},
            )
            published = await conn.scalar(
                text("SELECT public.mark_outbox_published(:eid, :published_at)"),
                {"eid": eid_1, "published_at": now},
            )
            assert published is True

        # Backdate capability expiration on the real eid_1 capability for the fixture.
        expired_at = now - timedelta(minutes=10)
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    UPDATE public.outbox_events
                       SET redispatch_count = 2,
                           capability_issued_at = :issued,
                           capability_expires_at = :expired,
                           updated_at = :expired
                     WHERE id = :eid
                    """
                ),
                {"issued": expired_at - timedelta(minutes=5), "expired": expired_at, "eid": eid_1},
            )

        await _bound_recovery_cursor_to_events(admin_engine, [ineligible_event_id, eid_1])

        async with dispatcher_engine.begin() as conn:
            skipped = await conn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 3)"),
                {"now": now, "cutoff": now - timedelta(minutes=5)},
            )
            assert skipped == 0
        async with admin_engine.connect() as conn:
            assert await conn.scalar(
                text("SELECT status FROM public.outbox_events WHERE id = :eid"),
                {"eid": ineligible_event_id},
            ) == "published"
        async with dispatcher_engine.begin() as conn:
            exhausted = await conn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 0)"),
                {"now": now, "cutoff": now - timedelta(minutes=5)},
            )
            assert exhausted == 0
        async with admin_engine.connect() as conn:
            assert await conn.scalar(
                text("SELECT last_error FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_1},
            ) == "research_dispatch_recovery_exhausted"
        # A prior R-02B diagnostic remains authoritative; the configured
        # redispatch count still exposes exhaustion without terminalizing the job.
        preclaim_diagnostic = (
            "preclaim_diagnostic stage=worker_context_establishment "
            "failure_class=authorization_rejected"
        )
        async with admin_engine.begin() as conn:
            await conn.execute(text("""
                UPDATE public.outbox_events SET last_error = :diagnostic WHERE id = :eid
            """), {"diagnostic": preclaim_diagnostic, "eid": eid_1})
            await conn.execute(text("""
                UPDATE private_security.dispatch_recovery_cursor
                   SET cursor_updated_at = NULL, cursor_event_id = NULL,
                       scan_ceiling_updated_at = NULL, scan_ceiling_event_id = NULL
                 WHERE cursor_name = 'expired_worker_dispatches'
            """))
        await _bound_recovery_cursor_to_events(admin_engine, [ineligible_event_id, eid_1])
        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 0)"),
                {"now": now, "cutoff": now - timedelta(minutes=5)},
            ) == 0  # Older terminal candidate is skipped first.
        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 0)"),
                {"now": now, "cutoff": now - timedelta(minutes=5)},
            ) == 0
        async with admin_engine.connect() as conn:
            assert await conn.scalar(text(
                "SELECT last_error FROM public.outbox_events WHERE id = :eid"
            ), {"eid": eid_1}) == preclaim_diagnostic
            assert await conn.scalar(text(
                "SELECT redispatch_count FROM public.outbox_events WHERE id = :eid"
            ), {"eid": eid_1}) == 2
            assert await conn.scalar(text(
                "SELECT status FROM public.research_jobs WHERE id = :jid"
            ), {"jid": job_id}) == "queued"
        async with admin_engine.begin() as conn:
            await conn.execute(text(
                "UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"
            ), {"eid": eid_1})
        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(text(
                "SELECT public.mark_outbox_published(:eid, :published_at)"
            ), {"eid": eid_1, "published_at": now}) is True
        async with admin_engine.connect() as conn:
            assert await conn.scalar(text(
                "SELECT last_error FROM public.outbox_events WHERE id = :eid"
            ), {"eid": eid_1}) == preclaim_diagnostic
        # Clear only this test fixture's diagnostic so the same event can
        # exercise the allowed third replacement under the normal limit.
        async with admin_engine.begin() as conn:
            await conn.execute(text("UPDATE public.outbox_events SET last_error = NULL WHERE id = :eid"), {"eid": eid_1})
        await _bound_recovery_cursor_to_events(admin_engine, [ineligible_event_id, eid_1])
        async with dispatcher_engine.begin() as conn:
            recovered_dispatches = await conn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 3)"),
                {"now": now, "cutoff": now - timedelta(minutes=5)},
            )
            assert recovered_dispatches == 0  # Cursor wraps once, scanning the older ineligible page.
        async with dispatcher_engine.begin() as conn:
            recovered_dispatches = await conn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 3)"),
                {"now": now, "cutoff": now - timedelta(minutes=5)},
            )
            assert recovered_dispatches >= 1

        async with admin_engine.connect() as conn:
            row_1 = (
                await conn.execute(
                    text("SELECT status, superseded_by_event_id, redispatch_count FROM public.outbox_events WHERE id = :eid"),
                    {"eid": eid_1},
                )
            ).one()
            assert row_1.status == "superseded"
            eid_2 = row_1.superseded_by_event_id
            assert eid_2 is not None
            assert row_1.redispatch_count == 2
            assert await conn.scalar(
                text("SELECT redispatch_count FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_2},
            ) == 3
            current_eid = await conn.scalar(
                text("SELECT current_dispatch_event_id FROM public.research_jobs WHERE id = :jid"),
                {"jid": job_id},
            )
            assert current_eid == eid_2

        # Exercise the added SELECT policy as the actual FORCE-RLS table
        # owner, with the same signed workspace context used by recovery.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("""
                    INSERT INTO public.outbox_events (
                        id, workspace_id, aggregate_type, aggregate_id, event_type,
                        payload, status, retry_count, superseded_by_event_id
                    ) VALUES (
                        :other, :ws, 'other', :aggregate, 'other.event', '{}'::jsonb,
                        'superseded', 0, :replacement
                    )
                """), {
                    "other": unrelated_event_id, "ws": workspace_id,
                    "aggregate": uuid.uuid4(), "replacement": eid_2,
                },
            )
        async with app_engine.begin() as conn:
            await _set_app_workspace(conn, workspace_id)
            await conn.execute(text("""
                INSERT INTO public.outbox_events (
                    id, workspace_id, aggregate_type, aggregate_id, event_type,
                    payload, status, retry_count
                ) VALUES (
                    :eid, :ws, 'research_jobs', :jid, 'job.dispatch',
                    CAST(:payload AS jsonb), 'pending', 0
                )
            """), {
                "eid": unlinked_event_id, "ws": workspace_id, "jid": unlinked_job_id,
                "payload": json.dumps({"research_job_id": str(unlinked_job_id)}),
            })
        async with admin_engine.begin() as conn:
            await conn.execute(text(
                "UPDATE public.outbox_events SET status = 'superseded', "
                "superseded_by_event_id = NULL WHERE id = :eid"
            ), {"eid": unlinked_event_id})
        async with admin_engine.begin() as conn:
            await set_isolated_workspace_context(conn, workspace_id, ADMIN_URL)
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            visible = await conn.scalar(
                text("SELECT count(id) FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_1},
            )
            assert visible == 1
            assert await conn.scalar(
                text("SELECT count(id) FROM public.outbox_events WHERE id = :eid"),
                {"eid": unrelated_event_id},
            ) == 0
            assert await conn.scalar(
                text("SELECT count(id) FROM public.outbox_events WHERE id = :eid"),
                {"eid": unlinked_event_id},
            ) == 0

        # A valid capability for another workspace and a missing capability
        # must both make the superseded event invisible to the owner role.
        async with admin_engine.begin() as conn:
            await set_isolated_workspace_context(conn, uuid.uuid4(), ADMIN_URL)
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            assert await conn.scalar(
                text("SELECT count(id) FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_1},
            ) == 0
        async with admin_engine.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            assert await conn.scalar(
                text("SELECT count(*) FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_1},
            ) == 0
        async with admin_engine.begin() as conn:
            await set_isolated_workspace_context(conn, workspace_id, ADMIN_URL)
            await conn.execute(text("SELECT pg_catalog.set_config('app.workspace_capability_token', repeat('0', 64), true)"))
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            assert await conn.scalar(
                text("SELECT count(*) FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_1},
            ) == 0

        # The new owner policy adds no application visibility. The app retains
        # its pre-existing same-workspace policy, while another workspace stays hidden.
        async with app_engine.begin() as conn:
            await _set_app_workspace(conn, workspace_id)
            assert await conn.scalar(
                text("SELECT count(*) FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_1},
            ) == 1
        async with app_engine.begin() as conn:
            await _set_app_workspace(conn, uuid.uuid4())
            assert await conn.scalar(
                text("SELECT count(*) FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_1},
            ) == 0
        async with worker_engine.begin() as conn:
            with pytest.raises(DBAPIError):
                await conn.scalar(
                    text("SELECT id FROM public.outbox_events WHERE id = :eid"),
                    {"eid": eid_1},
                )
        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT count(id) FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_1},
            ) == 0

        # Superseded worker capability cap_1 must fail when attempting to establish context / claim.
        with pytest.raises(DBAPIError):
            async with worker_engine.begin() as conn:
                await conn.execute(
                    text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                    {"cap": cap_1, "tid": str(task_1)},
                )
                await conn.execute(
                    text("SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"),
                    {"ws": workspace_id, "jid": job_id, "pid": project_id, "tid": task_1},
                )

        # Current replacement dispatch eid_2 receives fresh capability cap_2 and claims successfully.
        async with dispatcher_engine.begin() as conn:
            await conn.execute(
                text("UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"),
                {"eid": eid_2},
            )
            cap_2 = await conn.scalar(
                text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                {"eid": eid_2, "tid": task_2},
            )
            assert await conn.scalar(
                text("SELECT public.mark_outbox_published(:eid, :published_at)"),
                {"eid": eid_2, "published_at": now},
            ) is True

        async with admin_engine.connect() as conn:
            cap_2_expiry = await conn.scalar(
                text("SELECT capability_expires_at FROM public.outbox_events WHERE id = :eid"),
                {"eid": eid_2},
            )
        async with admin_engine.begin() as conn:
            await conn.execute(text("""
                UPDATE public.outbox_events
                   SET capability_issued_at = :issued,
                       capability_expires_at = :expired, updated_at = :old
                 WHERE id = :eid
            """), {"issued": now - timedelta(minutes=3), "expired": now - timedelta(minutes=1),
                   "old": now - timedelta(minutes=2), "eid": eid_2})
        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 10, 3)"),
                {"now": now, "cutoff": now - timedelta(minutes=5)},
            ) == 0
        async with admin_engine.connect() as conn:
            assert await conn.scalar(text(
                "SELECT count(*) FROM public.outbox_events WHERE aggregate_id = :jid"
            ), {"jid": job_id}) == 2
            assert await conn.scalar(text(
                "SELECT last_error FROM public.outbox_events WHERE id = :eid"
            ), {"eid": eid_2}) == "research_dispatch_recovery_exhausted"
        # Restore the actual issued capability expiry so the subsequent worker
        # claim still tests the legitimate fresh ticket, not a stale one.
        async with admin_engine.begin() as conn:
            await conn.execute(text("""
                UPDATE public.outbox_events
                   SET capability_expires_at = :expires, updated_at = :updated
                 WHERE id = :eid
            """), {"expires": cap_2_expiry, "updated": now, "eid": eid_2})

        async with worker_engine.begin() as conn:
            await conn.execute(
                text("SELECT public.establish_worker_execution_context(:cap, :tid)"),
                {"cap": cap_2, "tid": str(task_2)},
            )
            next_gen = await conn.scalar(
                text("SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"),
                {"ws": workspace_id, "jid": job_id, "pid": project_id, "tid": task_2},
            )
            assert next_gen == 2
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        await _run_test_cleanup(
            body_error,
            _cleanup_workspaces(admin_engine, workspaces=[workspace_id], users=[user_id]) if seeded else None,
            _restore_recovery_cursor(admin_engine, saved_recovery_cursor),
            worker_engine.dispose(),
            dispatcher_engine.dispose(),
            app_engine.dispose(),
            admin_engine.dispose(),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("include_article", [False, True], ids=["without-article", "with-article"])
async def test_worker_completion_notification_uses_transaction_scoped_terminal_proof(include_article):
    """An AFTER status trigger validates the claim before exposing a terminal scope."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    worker_engine = create_async_engine(WORKER_URL, poolclass=NullPool)
    user_id, workspace_id, project_id, job_id, config_id = (uuid.uuid4() for _ in range(5))
    event_id, task_id = uuid.uuid4(), uuid.uuid4()
    now = datetime.now(timezone.utc)
    seeded = False
    body_error = None
    try:
        async with admin_engine.begin() as conn:
            await _assert_isolated_admin(conn)
            await conn.execute(text(
                "INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version) "
                "VALUES (:uid, :email, 'unused', true, true, 1)"
            ), {"uid": user_id, "email": f"terminal-proof-{user_id.hex}@example.test"})
            await conn.execute(text(
                "INSERT INTO public.workspaces (id, name, slug) VALUES (:ws, 'Terminal proof', :slug)"
            ), {"ws": workspace_id, "slug": f"terminal-proof-{workspace_id.hex}"})
            await conn.execute(text(
                "INSERT INTO public.projects (id, workspace_id, name) VALUES (:pid, :ws, 'Terminal proof')"
            ), {"pid": project_id, "ws": workspace_id})
            await conn.execute(text(
                "INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active) "
                "VALUES (:mid, :ws, :uid, 'researcher', true)"
            ), {"mid": uuid.uuid4(), "ws": workspace_id, "uid": user_id})
            await conn.execute(text("""
                INSERT INTO public.research_jobs (
                    id, workspace_id, project_id, created_by_user_id, idempotency_key,
                    topic, engine_type, status, attempt_count
                ) VALUES (:jid, :ws, :pid, :uid, :idem, 'terminal proof', 'native', 'queued', 1)
            """), {"jid": job_id, "ws": workspace_id, "pid": project_id, "uid": user_id,
                  "idem": f"terminal-proof-{job_id}"})
            await conn.execute(text("""
                INSERT INTO public.research_execution_configs (
                    id, workspace_id, research_job_id, schema_version, engine_type, config_json, config_sha256
                ) VALUES (:cid, :ws, :jid, 1, 'native', '{}'::jsonb, :sha)
            """), {"cid": config_id, "ws": workspace_id, "jid": job_id, "sha": "a" * 64})
        seeded = True

        async with app_engine.begin() as conn:
            await _set_app_workspace(conn, workspace_id)
            await conn.execute(text("""
                INSERT INTO public.outbox_events (
                    id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status, retry_count
                ) VALUES (
                    :eid, :ws, 'research_jobs', :jid, 'job.dispatch',
                    CAST(:payload AS jsonb), 'pending', 0
                )
            """), {"eid": event_id, "ws": workspace_id, "jid": job_id,
                  "payload": json.dumps({"research_job_id": str(job_id)})})

        async with dispatcher_engine.begin() as conn:
            await conn.execute(text(
                "UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"
            ), {"eid": event_id})
            capability = await conn.scalar(text(
                "SELECT public.issue_worker_execution_capability(:eid, :tid)"
            ), {"eid": event_id, "tid": task_id})
            assert await conn.scalar(text(
                "SELECT public.mark_outbox_published(:eid, :published_at)"
            ), {"eid": event_id, "published_at": now}) is True

        async with worker_engine.begin() as conn:
            await conn.execute(text(
                "SELECT public.establish_worker_execution_context(:cap, :tid)"
            ), {"cap": capability, "tid": str(task_id)})
            assert await conn.scalar(text(
                "SELECT public.claim_research_job_execution(:ws, :jid, :pid, 1, :tid)"
            ), {"ws": workspace_id, "jid": job_id, "pid": project_id, "tid": task_id}) == 2
            changed = await conn.execute(text("""
                UPDATE public.research_jobs
                   SET status = 'completed', completed_at = :now, updated_at = :now
                 WHERE workspace_id = :ws AND id = :jid AND status = 'running'
                   AND attempt_count = 2 AND celery_task_id = :tid
            """), {"now": now, "ws": workspace_id, "jid": job_id, "tid": str(task_id)})
            assert changed.rowcount == 1
            if include_article:
                await conn.execute(text("""
                    INSERT INTO public.activity_events (
                        id, workspace_id, category, event_type, schema_version, occurred_at,
                        actor_type, resource_type, resource_id, related_project_id,
                        resource_label, metadata, idempotency_key
                    ) VALUES (
                        :aid, :ws, 'research', 'research.report_generated', 1, :now,
                        'worker', 'research_job', :jid, :pid, 'terminal proof', '{}'::jsonb, :idem
                    )
                """), {"aid": uuid.uuid4(), "ws": workspace_id, "now": now,
                      "jid": job_id, "pid": project_id, "idem": uuid.uuid4()})
                # The report event is worker-authorized but does not consume the
                # one-use terminal proof needed by the final completion event.
                assert await conn.scalar(text(
                    "SELECT public.worker_execution_scope() IS NOT NULL"
                )) is True
            await conn.execute(text("""
                INSERT INTO public.activity_events (
                    id, workspace_id, category, event_type, schema_version, occurred_at,
                    actor_type, resource_type, resource_id, related_project_id,
                    resource_label, metadata, idempotency_key
                ) VALUES (
                    :aid, :ws, 'research', 'research.completed', 1, :now,
                    'worker', 'research_job', :jid, :pid, 'terminal proof', '{}'::jsonb, :idem
                )
            """), {"aid": uuid.uuid4(), "ws": workspace_id, "now": now,
                  "jid": job_id, "pid": project_id, "idem": uuid.uuid4()})
            # A completed job must not retain worker scope after the trigger
            # consumes its transaction-local Activity/transition proof.
            assert await conn.scalar(text("SELECT public.worker_execution_scope()")) is None
        async with admin_engine.connect() as conn:
            assert await conn.scalar(text(
                "SELECT status FROM public.research_jobs WHERE workspace_id = :ws AND id = :jid"
            ), {"ws": workspace_id, "jid": job_id}) == "completed"
            event_types = await conn.scalar(text("""
                SELECT array_agg(event_type ORDER BY occurred_at, id)
                  FROM public.activity_events
                 WHERE workspace_id = :ws AND resource_id = :jid
                   AND event_type IN ('research.report_generated', 'research.completed')
            """), {"ws": workspace_id, "jid": job_id})
            assert set(event_types or []) == (
                {"research.report_generated", "research.completed"}
                if include_article else {"research.completed"}
            )
            notification_count = await conn.scalar(text("""
                SELECT count(*)
                  FROM public.notification_delivery_operations o
                  JOIN public.activity_events e
                    ON e.workspace_id = o.workspace_id AND e.id = o.activity_event_id
                 WHERE e.workspace_id = :ws AND e.resource_id = :jid
                   AND e.event_type = 'research.completed'
            """), {"ws": workspace_id, "jid": job_id})
            assert notification_count == 1
            assert await conn.scalar(text("""
                SELECT count(*)
                  FROM private_security.notification_transition_proofs
                 WHERE workspace_id = :ws AND resource_type = 'research_job' AND resource_id = :jid
            """), {"ws": workspace_id, "jid": job_id}) == 0
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        await _run_test_cleanup(
            body_error,
            _cleanup_workspaces(admin_engine, workspaces=[workspace_id], users=[user_id]) if seeded else None,
            worker_engine.dispose(),
            dispatcher_engine.dispose(),
            app_engine.dispose(),
            admin_engine.dispose(),
        )


@pytest.mark.asyncio
async def test_candidate_failure_rolls_back_and_cursor_continues():
    """Candidate authorization/constraint failures are isolated without pinning later work."""
    admin_engine = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher_engine = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    user_id, workspace_id, project_id = (uuid.uuid4() for _ in range(3))
    bad_job_id, good_job_id, bad_cfg_id, good_cfg_id = (uuid.uuid4() for _ in range(4))
    bad_event_id, good_event_id, bad_task_id, good_task_id = (uuid.uuid4() for _ in range(4))
    failed_candidate_id = str(bad_job_id)
    now = datetime.now(timezone.utc)
    saved_cursor = None
    seeded = False
    trigger_installed = False
    body_error = None
    try:
        async with admin_engine.begin() as conn:
            await _assert_isolated_admin(conn)
            saved_cursor = (await conn.execute(text(
                "SELECT cursor_updated_at, cursor_event_id, scan_ceiling_updated_at, scan_ceiling_event_id "
                "FROM private_security.dispatch_recovery_cursor WHERE cursor_name = 'expired_worker_dispatches'"
            ))).one()
            await conn.execute(text(
                "UPDATE private_security.dispatch_recovery_cursor SET cursor_updated_at = NULL, "
                "cursor_event_id = NULL, scan_ceiling_updated_at = NULL, scan_ceiling_event_id = NULL "
                "WHERE cursor_name = 'expired_worker_dispatches'"
            ))
            await conn.execute(text(
                "INSERT INTO public.users (id, email, hashed_password, is_active, is_verified, token_version) "
                "VALUES (:uid, :email, 'unused', true, true, 1)"
            ), {"uid": user_id, "email": f"cursor-isolation-{user_id.hex}@example.test"})
            await conn.execute(text(
                "INSERT INTO public.workspaces (id, name, slug) VALUES (:ws, 'Cursor Isolation', :slug)"
            ), {"ws": workspace_id, "slug": f"ci-{workspace_id.hex}"})
            await conn.execute(text(
                "INSERT INTO public.projects (id, workspace_id, name) VALUES (:pid, :ws, 'Cursor Isolation')"
            ), {"pid": project_id, "ws": workspace_id})
            await conn.execute(text(
                "INSERT INTO public.workspace_members (id, workspace_id, user_id, role, is_active) "
                "VALUES (:mid, :ws, :uid, 'researcher', true)"
            ), {"mid": uuid.uuid4(), "ws": workspace_id, "uid": user_id})
            for job_id, cfg_id, label in (
                (bad_job_id, bad_cfg_id, "bad candidate"),
                (good_job_id, good_cfg_id, "eligible candidate"),
            ):
                await conn.execute(text("""
                    INSERT INTO public.research_jobs (
                        id, workspace_id, project_id, created_by_user_id, idempotency_key,
                        topic, engine_type, status, attempt_count
                    ) VALUES (:jid, :ws, :pid, :uid, :idem, :topic, 'native', 'queued', 1)
                """), {
                    "jid": job_id, "ws": workspace_id, "pid": project_id, "uid": user_id,
                    "idem": f"cursor-{job_id}", "topic": label,
                })
                await conn.execute(text("""
                    INSERT INTO public.research_execution_configs (
                        id, workspace_id, research_job_id, schema_version, engine_type,
                        config_json, config_sha256
                    ) VALUES (:cid, :ws, :jid, 1, 'native', '{}'::jsonb, :sha)
                """), {
                    "cid": cfg_id, "ws": workspace_id, "jid": job_id,
                    "sha": ("a" if job_id == bad_job_id else "b") * 64,
                })
        seeded = True

        async with app_engine.begin() as conn:
            await _set_app_workspace(conn, workspace_id)
            for event_id, job_id in ((bad_event_id, bad_job_id), (good_event_id, good_job_id)):
                await conn.execute(text("""
                    INSERT INTO public.outbox_events (
                        id, workspace_id, aggregate_type, aggregate_id, event_type,
                        payload, status, retry_count
                    ) VALUES (:eid, :ws, 'research_jobs', :jid, 'job.dispatch',
                              CAST(:payload AS jsonb), 'pending', 0)
                """), {
                    "eid": event_id, "ws": workspace_id, "jid": job_id,
                    "payload": json.dumps({"research_job_id": str(job_id)}),
                })

        for event_id, task_id in ((bad_event_id, bad_task_id), (good_event_id, good_task_id)):
            async with dispatcher_engine.begin() as conn:
                await conn.execute(text("UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"), {"eid": event_id})
                await conn.scalar(text("SELECT public.issue_worker_execution_capability(:eid, :tid)"), {"eid": event_id, "tid": task_id})
                assert await conn.scalar(text("SELECT public.mark_outbox_published(:eid, :now)"), {"eid": event_id, "now": now}) is True

        async with admin_engine.begin() as conn:
            await conn.execute(text("""
                UPDATE public.outbox_events
                   SET capability_issued_at = :issued, capability_expires_at = :expired, updated_at = :updated
                 WHERE id = :eid
            """), {"issued": now - timedelta(minutes=20), "expired": now - timedelta(minutes=10),
                   "updated": now - timedelta(minutes=30), "eid": bad_event_id})
            await conn.execute(text("""
                UPDATE public.outbox_events
                   SET capability_issued_at = :issued, capability_expires_at = :expired, updated_at = :updated
                 WHERE id = :eid
            """), {"issued": now - timedelta(minutes=15), "expired": now - timedelta(minutes=10),
                   "updated": now - timedelta(minutes=20), "eid": good_event_id})
            await conn.execute(text("""
                CREATE FUNCTION public.test_fail_recovery_candidate_insert()
                RETURNS trigger LANGUAGE plpgsql AS $test$
                DECLARE
                    failure_state text;
                BEGIN
                    IF NEW.redispatch_count > 0
                       AND NEW.aggregate_id::text = pg_catalog.current_setting('test.fail_recovery_candidate', true) THEN
                        failure_state := COALESCE(
                            pg_catalog.current_setting('test.fail_recovery_sqlstate', true), '23514'
                        );
                        IF failure_state NOT IN ('23514', '42501') THEN
                            RAISE EXCEPTION 'invalid isolated-test failure code' USING ERRCODE = '22023';
                        END IF;
                        IF failure_state = '42501' THEN
                            RAISE EXCEPTION 'new row violates row-level security policy for table outbox_events'
                                USING ERRCODE = failure_state;
                        END IF;
                        RAISE EXCEPTION 'controlled isolated-test constraint failure' USING ERRCODE = failure_state;
                    END IF;
                    RETURN NEW;
                END;
                $test$
            """))
            await conn.execute(text("""
                CREATE TRIGGER test_fail_recovery_candidate_insert
                AFTER INSERT ON public.outbox_events
                FOR EACH ROW EXECUTE FUNCTION public.test_fail_recovery_candidate_insert()
            """))
        trigger_installed = True

        async with admin_engine.connect() as conn:
            eligible = (await conn.execute(text("""
                SELECT j.status job_status, j.attempt_count, j.celery_task_id,
                       j.current_dispatch_event_id, e.status event_status,
                       e.redispatch_count, e.capability_expires_at <= :now AS expired,
                       e.authorized_generation, e.last_error,
                       EXISTS (
                           SELECT 1 FROM public.research_execution_attempts a
                            WHERE a.workspace_id = j.workspace_id
                              AND a.research_job_id = j.id AND a.state = 'running'
                       ) AS active_attempt
                  FROM public.research_jobs j
                  JOIN public.outbox_events e ON e.id = :eid AND e.workspace_id = j.workspace_id
                 WHERE j.id = :jid AND j.workspace_id = :ws
            """), {"now": now, "eid": bad_event_id, "jid": bad_job_id, "ws": workspace_id})).one()
            assert (
                eligible.job_status, eligible.attempt_count, eligible.celery_task_id,
                eligible.current_dispatch_event_id, eligible.event_status,
                eligible.redispatch_count, eligible.expired, eligible.authorized_generation,
                eligible.last_error, eligible.active_attempt,
            ) == ("queued", 1, None, bad_event_id, "published", 0, True, 1, None, False)

        await _bound_recovery_cursor_to_events(admin_engine, [bad_event_id, good_event_id])

        # A second dispatcher invocation cannot skip the globally locked
        # cursor; it returns boundedly without changing recovery state.
        async with admin_engine.begin() as conn:
            await conn.execute(text(
                "SELECT cursor_name FROM private_security.dispatch_recovery_cursor "
                "WHERE cursor_name = 'expired_worker_dispatches' FOR UPDATE"
            ))
            async with dispatcher_engine.begin() as competing:
                await competing.execute(text("SELECT pg_catalog.set_config('test.fail_recovery_candidate', :job, true)"), {"job": failed_candidate_id})
                assert await competing.scalar(text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 3)"),
                                              {"now": now, "cutoff": now - timedelta(minutes=5)}) == 0

        async with dispatcher_engine.begin() as conn:
            await conn.execute(text("SELECT pg_catalog.set_config('test.fail_recovery_candidate', :job, true)"), {"job": failed_candidate_id})
            await conn.execute(text("SELECT pg_catalog.set_config('test.fail_recovery_sqlstate', '42501', true)"))
            assert await conn.scalar(text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 3)"),
                                     {"now": now, "cutoff": now - timedelta(minutes=5)}) == 0
        async with admin_engine.connect() as conn:
            bad_state = (await conn.execute(text(
                "SELECT status, superseded_by_event_id, last_error FROM public.outbox_events WHERE id = :eid"
            ), {"eid": bad_event_id})).one()
            assert bad_state.status == "published" and bad_state.superseded_by_event_id is None
            assert bad_state.last_error == "dispatch_recovery_candidate_failed:42501"
            bad_job = (await conn.execute(text(
                "SELECT status, attempt_count, current_dispatch_event_id FROM public.research_jobs WHERE id = :jid"
            ), {"jid": bad_job_id})).one()
            assert (bad_job.status, bad_job.attempt_count, bad_job.current_dispatch_event_id) == (
                "queued", 1, bad_event_id
            )
            cursor = (await conn.execute(text(
                "SELECT cursor_updated_at, cursor_event_id FROM private_security.dispatch_recovery_cursor "
                "WHERE cursor_name = 'expired_worker_dispatches'"
            ))).one()
            assert cursor.cursor_event_id == bad_event_id

        # A later processing-to-published confirmation preserves this exact
        # bounded recovery marker while retaining the 0046 publication contract.
        async with admin_engine.begin() as conn:
            await conn.execute(text("UPDATE public.outbox_events SET status = 'processing' WHERE id = :eid"), {"eid": bad_event_id})
        async with dispatcher_engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT public.mark_outbox_published(:eid, :published_at)"),
                {"eid": bad_event_id, "published_at": now},
            ) is True
        async with admin_engine.connect() as conn:
            assert await conn.scalar(
                text("SELECT last_error FROM public.outbox_events WHERE id = :eid"),
                {"eid": bad_event_id},
            ) == "dispatch_recovery_candidate_failed:42501"

        # A fresh transaction/session reaches and recovers the later candidate.
        async with dispatcher_engine.begin() as conn:
            await conn.execute(text("SELECT pg_catalog.set_config('test.fail_recovery_candidate', :job, true)"), {"job": failed_candidate_id})
            assert await conn.scalar(text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 3)"),
                                     {"now": now, "cutoff": now - timedelta(minutes=5)}) == 1

        # Wrapping the sweep retries the failed candidate without replacing its
        # diagnostic or preventing its failure from remaining isolated.
        async with dispatcher_engine.begin() as conn:
            await conn.execute(text("SELECT pg_catalog.set_config('test.fail_recovery_candidate', :job, true)"), {"job": failed_candidate_id})
            await conn.execute(text("SELECT pg_catalog.set_config('test.fail_recovery_sqlstate', '23514', true)"))
            assert await conn.scalar(text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 1, 3)"),
                                     {"now": now, "cutoff": now - timedelta(minutes=5)}) == 0
        async with admin_engine.connect() as conn:
            assert await conn.scalar(text("SELECT last_error FROM public.outbox_events WHERE id = :eid"), {"eid": bad_event_id}) == "dispatch_recovery_candidate_failed:42501"
            assert await conn.scalar(text("SELECT count(*) FROM public.outbox_events WHERE aggregate_id = :jid"), {"jid": bad_job_id}) == 1
            assert await conn.scalar(text("SELECT count(*) FROM public.outbox_events WHERE aggregate_id = :jid"), {"jid": good_job_id}) == 2

        # Invalid call-wide input is not classified as a candidate failure.
        with pytest.raises(DBAPIError):
            async with dispatcher_engine.begin() as conn:
                await conn.execute(text("SELECT public.recover_expired_worker_dispatches(:now, :cutoff, 0, 3)"),
                                   {"now": now, "cutoff": now - timedelta(minutes=5)})
    except BaseException as exc:
        body_error = exc
        raise
    finally:
        await _run_test_cleanup(
            body_error,
            _drop_candidate_failure_trigger(admin_engine) if trigger_installed else None,
            _cleanup_workspaces(admin_engine, workspaces=[workspace_id], users=[user_id]) if seeded else None,
            _restore_recovery_cursor(admin_engine, saved_cursor),
            dispatcher_engine.dispose(),
            app_engine.dispose(),
            admin_engine.dispose(),
        )
