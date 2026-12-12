"""Add bounded document-cleanup dispatch reconciliation and operator recovery.

Revision ID: 0028_document_cleanup_execution_recovery
Revises: 0027_durable_document_cleanup_foundation
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0028_document_cleanup_execution_recovery"
down_revision: Union[str, None] = "0027_durable_document_cleanup_foundation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # SECURITY DEFINER maintenance routines need the same per-operation lock as
    # the Worker. Runtime roles still have no direct cleanup-table privileges.
    op.execute("""
        CREATE POLICY document_cleanup_owner_internal_dispatch_policy
        ON public.document_cleanup_operations FOR ALL TO storm_schema_owner
        USING (
            pg_catalog.current_setting('app.is_internal_dispatcher', true) = 'true'
            OR workspace_id = public.current_authorized_workspace_id()
        )
        WITH CHECK (
            pg_catalog.current_setting('app.is_internal_dispatcher', true) = 'true'
            OR workspace_id = public.current_authorized_workspace_id()
        )
    """)
    op.execute("""
        CREATE POLICY outbox_events_cleanup_owner_select_policy
        ON public.outbox_events FOR SELECT TO storm_schema_owner
        USING (aggregate_type = 'document_cleanup_operations'
               AND event_type = 'document.cleanup'
               AND status IN ('pending','processing','published','failed'))
    """)
    op.execute("""
        CREATE POLICY outbox_events_cleanup_owner_update_policy
        ON public.outbox_events FOR UPDATE TO storm_schema_owner
        USING (aggregate_type = 'document_cleanup_operations'
               AND event_type = 'document.cleanup'
               AND status IN ('pending','processing','published','failed'))
        WITH CHECK (aggregate_type = 'document_cleanup_operations'
                    AND event_type = 'document.cleanup'
                    AND status IN ('pending','processing','published','failed'))
    """)

    op.execute(r"""
        CREATE OR REPLACE FUNCTION private_security.guard_document_cleanup_operation()
        RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'cleanup obligations are retained' USING ERRCODE = '42501';
            END IF;
            IF TG_OP = 'UPDATE' THEN
                IF current_user <> 'storm_schema_owner'
                   OR ROW(NEW.id,NEW.workspace_id,NEW.document_id,NEW.project_id,NEW.file_type,
                          NEW.storage_key,NEW.sha256_checksum,NEW.outbox_event_id,NEW.created_at)
                      IS DISTINCT FROM
                      ROW(OLD.id,OLD.workspace_id,OLD.document_id,OLD.project_id,OLD.file_type,
                          OLD.storage_key,OLD.sha256_checksum,OLD.outbox_event_id,OLD.created_at)
                   OR NOT (
                      (OLD.status IN ('pending','retryable') AND NEW.status='processing') OR
                      (OLD.status IN ('pending','retryable') AND NEW.status='exhausted'
                       AND NEW.attempt_count = OLD.attempt_count) OR
                      (OLD.status='processing' AND NEW.status IN ('retryable','completed','exhausted')) OR
                      (OLD.status='exhausted' AND NEW.status='retryable'
                       AND NEW.max_attempts > OLD.max_attempts AND NEW.max_attempts <= 10
                       AND NEW.attempt_count = OLD.attempt_count)
                   )
                   OR (NEW.max_attempts <> OLD.max_attempts AND NOT (
                       OLD.status='exhausted' AND NEW.status='retryable'
                       AND NEW.max_attempts > OLD.max_attempts AND NEW.max_attempts <= 10
                       AND NEW.attempt_count = OLD.attempt_count
                   )) THEN
                    RAISE EXCEPTION 'invalid cleanup operation mutation' USING ERRCODE = '42501';
                END IF;
                RETURN NEW;
            END IF;
            IF current_user <> 'storm_schema_owner' OR NEW.status <> 'pending'
               OR NEW.attempt_count <> 0 OR NEW.claim_task_id IS NOT NULL
               OR NEW.claim_expires_at IS NOT NULL OR NEW.completed_at IS NOT NULL THEN
                RAISE EXCEPTION 'cleanup obligations must be created pending by the trusted function' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.guard_document_cleanup_operation() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.guard_document_cleanup_operation() FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")

    # State transitions are valid only from the same PostgreSQL backend that
    # owns the operation-scoped session lock held across filesystem work.
    op.execute(r"""
        CREATE FUNCTION private_security.document_cleanup_lock_held(p_operation_id uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
            SELECT p_operation_id IS NOT NULL AND EXISTS (
                SELECT 1 FROM pg_catalog.pg_locks
                 WHERE locktype='advisory' AND pid=pg_catalog.pg_backend_pid()
                   AND granted AND objsubid=1
                   AND classid=(((pg_catalog.hashtextextended(p_operation_id::text, 731991) >> 32) & 4294967295)::oid)
                   AND objid=((pg_catalog.hashtextextended(p_operation_id::text, 731991) & 4294967295)::oid)
            )
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.document_cleanup_lock_held(uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.document_cleanup_lock_held(uuid) FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.claim_document_cleanup_operation(p_operation_id uuid)
        RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb; o public.document_cleanup_operations%ROWTYPE;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text
               OR NOT private_security.document_cleanup_lock_held(p_operation_id) THEN
                RAISE EXCEPTION 'cleanup scope or execution fence rejected' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO o FROM public.document_cleanup_operations WHERE id=p_operation_id
             AND workspace_id=(c->>'workspace_id')::uuid FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup operation unavailable' USING ERRCODE = '42501'; END IF;
            IF o.status='processing' AND o.claim_task_id=(c->>'task_id')::uuid
               AND o.claim_expires_at > pg_catalog.clock_timestamp() THEN
                RETURN pg_catalog.jsonb_build_object('id',o.id,'workspace_id',o.workspace_id,'document_id',o.document_id,
                    'project_id',o.project_id,'file_type',o.file_type,'storage_key',o.storage_key,'sha256_checksum',o.sha256_checksum);
            END IF;
            IF o.status NOT IN ('pending','retryable') OR o.retry_after > pg_catalog.clock_timestamp()
               OR o.attempt_count >= o.max_attempts THEN RAISE EXCEPTION 'cleanup operation is not claimable' USING ERRCODE = '40001'; END IF;
            UPDATE public.document_cleanup_operations SET status='processing', attempt_count=attempt_count+1,
                claim_task_id=(c->>'task_id')::uuid, claim_expires_at=pg_catalog.clock_timestamp()+interval '30 minutes',
                failure_code=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=o.id AND workspace_id=o.workspace_id AND status=o.status;
            RETURN pg_catalog.jsonb_build_object('id',o.id,'workspace_id',o.workspace_id,'document_id',o.document_id,
                'project_id',o.project_id,'file_type',o.file_type,'storage_key',o.storage_key,'sha256_checksum',o.sha256_checksum);
        END;
        $function$
    """)
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.complete_document_cleanup_operation(p_operation_id uuid)
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text
               OR NOT private_security.document_cleanup_lock_held(p_operation_id) THEN
                RAISE EXCEPTION 'cleanup scope or execution fence rejected' USING ERRCODE = '42501';
            END IF;
            UPDATE public.document_cleanup_operations SET status='completed', completed_at=pg_catalog.clock_timestamp(),
                claim_task_id=NULL, claim_expires_at=NULL, failure_code=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=p_operation_id AND workspace_id=(c->>'workspace_id')::uuid AND status='processing'
               AND claim_task_id=(c->>'task_id')::uuid AND claim_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup claim is stale or no longer owned' USING ERRCODE = '40001'; END IF;
            RETURN true;
        END;
        $function$
    """)
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.fail_document_cleanup_operation(
            p_operation_id uuid, p_failure_code text
        ) RETURNS text LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb; o public.document_cleanup_operations%ROWTYPE; next_status text;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            IF p_failure_code NOT IN ('permission_denied','temporary_io','unsafe_target','identity_mismatch','other') THEN
                RAISE EXCEPTION 'unsupported cleanup failure classification' USING ERRCODE = '22023';
            END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text
               OR NOT private_security.document_cleanup_lock_held(p_operation_id) THEN
                RAISE EXCEPTION 'cleanup scope or execution fence rejected' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO o FROM public.document_cleanup_operations WHERE id=p_operation_id
             AND workspace_id=(c->>'workspace_id')::uuid AND status='processing'
             AND claim_task_id=(c->>'task_id')::uuid AND claim_expires_at > pg_catalog.clock_timestamp() FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup claim is stale or no longer owned' USING ERRCODE = '40001'; END IF;
            next_status := CASE WHEN p_failure_code IN ('unsafe_target','identity_mismatch')
                                  OR o.attempt_count >= o.max_attempts THEN 'exhausted' ELSE 'retryable' END;
            UPDATE public.document_cleanup_operations SET status=next_status, failure_code=p_failure_code,
                retry_after=pg_catalog.clock_timestamp()+make_interval(
                    secs => LEAST(1800, 10 * (2 ^ LEAST(o.attempt_count, 7))::integer
                )),
                claim_task_id=NULL, claim_expires_at=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=o.id AND workspace_id=o.workspace_id;
            RETURN next_status;
        END;
        $function$
    """)
    for signature in (
        "claim_document_cleanup_operation(uuid)",
        "complete_document_cleanup_operation(uuid)",
        "fail_document_cleanup_operation(uuid,text)",
    ):
        op.execute(f"ALTER FUNCTION public.{signature} OWNER TO storm_schema_owner")
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC, storm_app, storm_dispatcher")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO storm_worker")

    op.execute(r"""
        CREATE FUNCTION public.reconcile_document_cleanup_dispatches(
            p_limit integer, p_minimum_age_seconds integer
        ) RETURNS integer LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE r record; changed integer := 0; lock_key bigint; acquired boolean;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100
               OR p_minimum_age_seconds IS NULL OR p_minimum_age_seconds NOT BETWEEN 30 AND 86400 THEN
                RAISE EXCEPTION 'invalid cleanup reconciliation bounds' USING ERRCODE = '22023';
            END IF;
            PERFORM pg_catalog.set_config('app.is_internal_dispatcher', 'true', true);
            FOR r IN
                SELECT o.id AS operation_id, o.workspace_id, o.status AS operation_status,
                       o.attempt_count, o.max_attempts, o.claim_expires_at,
                       e.id AS event_id, e.status AS event_status
                  FROM public.document_cleanup_operations o
                  JOIN public.outbox_events e ON e.id=o.outbox_event_id AND e.workspace_id=o.workspace_id
                 WHERE e.aggregate_type='document_cleanup_operations'
                   AND e.event_type='document.cleanup'
                   AND (o.attempt_count < o.max_attempts
                        OR (o.status='processing' AND o.claim_expires_at <= pg_catalog.clock_timestamp()))
                   AND (
                       (o.status IN ('pending','retryable') AND o.retry_after <= pg_catalog.clock_timestamp())
                       OR (o.status='processing' AND o.claim_expires_at <= pg_catalog.clock_timestamp())
                   )
                   AND (
                       e.status='pending'
                       OR (e.status='processing' AND e.updated_at <= pg_catalog.clock_timestamp() - make_interval(secs => p_minimum_age_seconds))
                       OR (e.status='published' AND e.published_at <= pg_catalog.clock_timestamp() - make_interval(secs => p_minimum_age_seconds))
                       OR (e.status='failed' AND o.status IN ('pending','retryable','processing'))
                   )
                 ORDER BY o.retry_after, o.created_at
                 LIMIT p_limit
                 FOR UPDATE OF o, e SKIP LOCKED
            LOOP
                lock_key := pg_catalog.hashtextextended(r.operation_id::text, 731991);
                acquired := pg_catalog.pg_try_advisory_lock(lock_key);
                IF NOT acquired THEN CONTINUE; END IF;
                BEGIN
                    IF r.operation_status='processing' THEN
                        UPDATE public.document_cleanup_operations
                           SET status=CASE WHEN attempt_count >= max_attempts THEN 'exhausted' ELSE 'retryable' END,
                               failure_code='temporary_io',
                               retry_after=pg_catalog.clock_timestamp(), claim_task_id=NULL,
                               claim_expires_at=NULL, updated_at=pg_catalog.clock_timestamp()
                         WHERE id=r.operation_id AND workspace_id=r.workspace_id
                           AND status='processing' AND claim_expires_at <= pg_catalog.clock_timestamp();
                    ELSIF r.event_status='failed' THEN
                        UPDATE public.document_cleanup_operations
                           SET status='exhausted', failure_code='temporary_io',
                               retry_after=pg_catalog.clock_timestamp(), updated_at=pg_catalog.clock_timestamp()
                         WHERE id=r.operation_id AND workspace_id=r.workspace_id
                           AND status IN ('pending','retryable') AND attempt_count < max_attempts;
                    END IF;
                    IF (r.event_status <> 'failed'
                        OR (r.operation_status='processing' AND r.attempt_count < r.max_attempts))
                       AND NOT (r.operation_status='processing' AND r.attempt_count >= r.max_attempts) THEN
                        UPDATE public.outbox_events
                           SET status='pending', retry_count=0, last_error=NULL, published_at=NULL,
                               authorized_task_id=NULL, authorized_generation=NULL,
                               capability_issued_at=NULL, capability_expires_at=NULL,
                               updated_at=pg_catalog.clock_timestamp()
                         WHERE id=r.event_id AND workspace_id=r.workspace_id
                           AND status IN ('pending','processing','published','failed')
                           AND aggregate_type='document_cleanup_operations' AND event_type='document.cleanup';
                        IF FOUND THEN changed := changed + 1; END IF;
                    ELSIF r.operation_status='processing' AND r.attempt_count >= r.max_attempts THEN
                        changed := changed + 1;
                    ELSIF r.event_status='failed' THEN
                        changed := changed + 1;
                    END IF;
                    PERFORM pg_catalog.pg_advisory_unlock(lock_key);
                EXCEPTION WHEN OTHERS THEN
                    PERFORM pg_catalog.pg_advisory_unlock(lock_key);
                    RAISE;
                END;
            END LOOP;
            RETURN changed;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.reconcile_document_cleanup_dispatches(integer,integer) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.reconcile_document_cleanup_dispatches(integer,integer) FROM PUBLIC, storm_app, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.reconcile_document_cleanup_dispatches(integer,integer) TO storm_dispatcher")

    op.execute(r"""
        CREATE FUNCTION public.inspect_document_cleanup_recovery(p_workspace_id uuid, p_operation_id uuid)
        RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE o public.document_cleanup_operations%ROWTYPE; active_lock boolean;
        BEGIN
            IF session_user <> 'storm_app' OR p_workspace_id IS NULL OR p_operation_id IS NULL
               OR public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'authorized workspace and cleanup operation required' USING ERRCODE='42501';
            END IF;
            SELECT * INTO o FROM public.document_cleanup_operations
             WHERE workspace_id=p_workspace_id AND id=p_operation_id;
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup operation not found in workspace' USING ERRCODE='P0002'; END IF;
            active_lock := NOT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtextextended(o.id::text, 731991));
            IF NOT active_lock THEN PERFORM pg_catalog.pg_advisory_unlock(pg_catalog.hashtextextended(o.id::text, 731991)); END IF;
            RETURN pg_catalog.jsonb_build_object(
                'operation_id',o.id,'workspace_id',o.workspace_id,'status',o.status,
                'attempt_count',o.attempt_count,'max_attempts',o.max_attempts,
                'failure_code',o.failure_code,'retry_after',o.retry_after,
                'claim_expires_at',o.claim_expires_at,'active_claim',active_lock,
                'recovery_permitted', (o.status='exhausted' AND o.failure_code NOT IN ('unsafe_target','identity_mismatch') AND NOT active_lock),
                'blocker', CASE WHEN active_lock THEN 'active_execution'
                    WHEN o.status <> 'exhausted' THEN 'operation_not_exhausted'
                    WHEN o.failure_code IN ('unsafe_target','identity_mismatch') THEN 'manual_target_review_required'
                    ELSE NULL END
            );
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.inspect_document_cleanup_recovery(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.inspect_document_cleanup_recovery(uuid,uuid) FROM PUBLIC, storm_dispatcher, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.inspect_document_cleanup_recovery(uuid,uuid) TO storm_app")

    op.execute(r"""
        CREATE FUNCTION public.request_document_cleanup_recovery(
            p_workspace_id uuid, p_operation_id uuid, p_additional_attempts integer
        ) RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE o public.document_cleanup_operations%ROWTYPE; lock_key bigint;
        BEGIN
            IF session_user <> 'storm_app' OR p_workspace_id IS NULL OR p_operation_id IS NULL
               OR public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'authorized workspace and cleanup operation required' USING ERRCODE='42501';
            END IF;
            IF p_additional_attempts IS NULL OR p_additional_attempts NOT BETWEEN 1 AND 3 THEN
                RAISE EXCEPTION 'recovery budget must be between one and three attempts' USING ERRCODE='22023';
            END IF;
            SELECT * INTO o FROM public.document_cleanup_operations
             WHERE workspace_id=p_workspace_id AND id=p_operation_id FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup operation not found in workspace' USING ERRCODE='P0002'; END IF;
            IF o.status <> 'exhausted' THEN RAISE EXCEPTION 'only exhausted operations may be recovered' USING ERRCODE='42501'; END IF;
            IF o.failure_code IN ('unsafe_target','identity_mismatch') THEN
                RAISE EXCEPTION 'unsafe target classifications require separate operator resolution' USING ERRCODE='42501';
            END IF;
            IF o.max_attempts + p_additional_attempts > 10 THEN
                RAISE EXCEPTION 'cleanup recovery attempt ceiling would be exceeded' USING ERRCODE='22023';
            END IF;
            lock_key := pg_catalog.hashtextextended(o.id::text, 731991);
            IF NOT pg_catalog.pg_try_advisory_lock(lock_key) THEN
                RAISE EXCEPTION 'cleanup execution is active' USING ERRCODE='40001';
            END IF;
            PERFORM pg_catalog.pg_advisory_unlock(lock_key);
            UPDATE public.document_cleanup_operations
               SET status='retryable', max_attempts=max_attempts+p_additional_attempts,
                   failure_code=NULL, retry_after=pg_catalog.clock_timestamp(), updated_at=pg_catalog.clock_timestamp()
             WHERE id=o.id AND workspace_id=o.workspace_id AND status='exhausted';
            UPDATE public.outbox_events SET status='pending', retry_count=0, last_error=NULL,
                published_at=NULL, authorized_task_id=NULL, authorized_generation=NULL,
                capability_issued_at=NULL, capability_expires_at=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=o.outbox_event_id AND workspace_id=o.workspace_id
               AND aggregate_id=o.id AND aggregate_type='document_cleanup_operations'
               AND event_type='document.cleanup' AND status IN ('pending','processing','published','failed');
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup dispatch event is unavailable' USING ERRCODE='40001'; END IF;
            RETURN pg_catalog.jsonb_build_object('operation_id',o.id,'status','retryable',
                'attempt_count',o.attempt_count,'max_attempts',o.max_attempts+p_additional_attempts,
                'event_id',o.outbox_event_id);
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.request_document_cleanup_recovery(uuid,uuid,integer) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.request_document_cleanup_recovery(uuid,uuid,integer) FROM PUBLIC, storm_dispatcher, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.request_document_cleanup_recovery(uuid,uuid,integer) TO storm_app")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # The table is FORCE RLS; use the migration connection's transaction-local
    # owner policy branch so the guard sees outstanding rows across workspaces.
    op.execute("SELECT pg_catalog.set_config('app.is_internal_dispatcher', 'true', true)")
    unresolved = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM public.document_cleanup_operations WHERE status <> 'completed')"
    )).scalar_one()
    if unresolved:
        raise RuntimeError(
            "Cannot downgrade 0028 while document cleanup obligations are outstanding; "
            "resolve or preserve them before a separately authorized downgrade."
        )
    op.execute("DROP FUNCTION IF EXISTS public.request_document_cleanup_recovery(uuid,uuid,integer)")
    op.execute("DROP FUNCTION IF EXISTS public.inspect_document_cleanup_recovery(uuid,uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.reconcile_document_cleanup_dispatches(integer,integer)")
    op.execute("DROP FUNCTION IF EXISTS private_security.document_cleanup_lock_held(uuid)")
    op.execute("DROP POLICY IF EXISTS outbox_events_cleanup_owner_update_policy ON public.outbox_events")
    op.execute("DROP POLICY IF EXISTS outbox_events_cleanup_owner_select_policy ON public.outbox_events")
    op.execute("DROP POLICY IF EXISTS document_cleanup_owner_internal_dispatch_policy ON public.document_cleanup_operations")
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.fail_document_cleanup_operation(p_operation_id uuid, p_failure_code text)
        RETURNS text LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb; o public.document_cleanup_operations%ROWTYPE; next_status text;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            IF p_failure_code NOT IN ('permission_denied','temporary_io','unsafe_target','identity_mismatch','other') THEN
                RAISE EXCEPTION 'unsupported cleanup failure classification' USING ERRCODE = '22023';
            END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text THEN RAISE EXCEPTION 'cleanup scope rejected' USING ERRCODE = '42501'; END IF;
            SELECT * INTO o FROM public.document_cleanup_operations WHERE id=p_operation_id
             AND workspace_id=(c->>'workspace_id')::uuid AND status='processing'
             AND claim_task_id=(c->>'task_id')::uuid AND claim_expires_at > pg_catalog.clock_timestamp() FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup claim is stale or no longer owned' USING ERRCODE = '40001'; END IF;
            next_status := CASE WHEN o.attempt_count >= o.max_attempts THEN 'exhausted' ELSE 'retryable' END;
            UPDATE public.document_cleanup_operations SET status=next_status, failure_code=p_failure_code,
                retry_after=pg_catalog.clock_timestamp()+make_interval(secs => LEAST(1800, 10 * (2 ^ LEAST(o.attempt_count, 7))::integer)),
                claim_task_id=NULL, claim_expires_at=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=o.id AND workspace_id=o.workspace_id;
            RETURN next_status;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.fail_document_cleanup_operation(uuid,text) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.fail_document_cleanup_operation(uuid,text) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.fail_document_cleanup_operation(uuid,text) TO storm_worker")
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.claim_document_cleanup_operation(p_operation_id uuid)
        RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb; o public.document_cleanup_operations%ROWTYPE;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text THEN RAISE EXCEPTION 'cleanup scope rejected' USING ERRCODE = '42501'; END IF;
            SELECT * INTO o FROM public.document_cleanup_operations WHERE id=p_operation_id
             AND workspace_id=(c->>'workspace_id')::uuid FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup operation unavailable' USING ERRCODE = '42501'; END IF;
            IF o.status='processing' AND o.claim_task_id=(c->>'task_id')::uuid
               AND o.claim_expires_at > pg_catalog.clock_timestamp() THEN
                RETURN pg_catalog.jsonb_build_object('id',o.id,'workspace_id',o.workspace_id,'document_id',o.document_id,
                    'project_id',o.project_id,'file_type',o.file_type,'storage_key',o.storage_key,'sha256_checksum',o.sha256_checksum);
            END IF;
            IF o.status NOT IN ('pending','retryable') OR o.retry_after > pg_catalog.clock_timestamp()
               OR o.attempt_count >= o.max_attempts THEN RAISE EXCEPTION 'cleanup operation is not claimable' USING ERRCODE = '40001'; END IF;
            UPDATE public.document_cleanup_operations SET status='processing', attempt_count=attempt_count+1,
                claim_task_id=(c->>'task_id')::uuid, claim_expires_at=pg_catalog.clock_timestamp()+interval '30 minutes',
                failure_code=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=o.id AND workspace_id=o.workspace_id AND status=o.status;
            RETURN pg_catalog.jsonb_build_object('id',o.id,'workspace_id',o.workspace_id,'document_id',o.document_id,
                'project_id',o.project_id,'file_type',o.file_type,'storage_key',o.storage_key,'sha256_checksum',o.sha256_checksum);
        END;
        $function$
    """)
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.complete_document_cleanup_operation(p_operation_id uuid)
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text THEN RAISE EXCEPTION 'cleanup scope rejected' USING ERRCODE = '42501'; END IF;
            UPDATE public.document_cleanup_operations SET status='completed', completed_at=pg_catalog.clock_timestamp(),
                claim_task_id=NULL, claim_expires_at=NULL, failure_code=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=p_operation_id AND workspace_id=(c->>'workspace_id')::uuid AND status='processing'
               AND claim_task_id=(c->>'task_id')::uuid AND claim_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup claim is stale or no longer owned' USING ERRCODE = '40001'; END IF;
            RETURN true;
        END;
        $function$
    """)
    op.execute(r"""
        CREATE OR REPLACE FUNCTION private_security.guard_document_cleanup_operation()
        RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'cleanup obligations are retained' USING ERRCODE = '42501'; END IF;
            IF TG_OP = 'UPDATE' THEN
                IF current_user <> 'storm_schema_owner'
                   OR ROW(NEW.id,NEW.workspace_id,NEW.document_id,NEW.project_id,NEW.file_type,NEW.storage_key,
                          NEW.sha256_checksum,NEW.outbox_event_id,NEW.max_attempts,NEW.created_at)
                      IS DISTINCT FROM
                      ROW(OLD.id,OLD.workspace_id,OLD.document_id,OLD.project_id,OLD.file_type,OLD.storage_key,
                          OLD.sha256_checksum,OLD.outbox_event_id,OLD.max_attempts,OLD.created_at)
                   OR NOT ((OLD.status IN ('pending','retryable') AND NEW.status='processing') OR
                           (OLD.status='processing' AND NEW.status IN ('retryable','completed','exhausted'))) THEN
                    RAISE EXCEPTION 'invalid cleanup operation mutation' USING ERRCODE = '42501';
                END IF;
                RETURN NEW;
            END IF;
            IF current_user <> 'storm_schema_owner' OR NEW.status <> 'pending' OR NEW.attempt_count <> 0
               OR NEW.claim_task_id IS NOT NULL OR NEW.claim_expires_at IS NOT NULL OR NEW.completed_at IS NOT NULL THEN
                RAISE EXCEPTION 'cleanup obligations must be created pending by the trusted function' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.guard_document_cleanup_operation() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.guard_document_cleanup_operation() FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")

