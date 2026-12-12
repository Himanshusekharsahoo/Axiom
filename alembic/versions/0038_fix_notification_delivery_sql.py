"""Correct PostgreSQL LEAST expression syntax in notification delivery functions.

Revision ID: 0038_fix_notification_delivery_sql
Revises: 0037_fix_account_context_verifier

Downgrade restores the 0035 function bodies and reintroduces the confirmed
pg_catalog.least defects; it is not a safe operational recovery.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0038_fix_notification_delivery_sql"
down_revision: Union[str, None] = "0037_fix_account_context_verifier"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FAIL_DELIVERY_SQL = r"""
CREATE OR REPLACE FUNCTION public.fail_notification_delivery_operation(p_delivery_id uuid, p_failure_code text)
        RETURNS text
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            o public.notification_delivery_operations%ROWTYPE;
            next_status text;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_failure_code NOT IN ('temporary_io', 'transient_db', 'capability_error', 'other') THEN
                RAISE EXCEPTION 'unsupported notification delivery failure classification' USING ERRCODE = '22023';
            END IF;
            c := public.notification_delivery_execution_scope();
            IF c IS NULL OR c->>'delivery_id' <> p_delivery_id::text THEN
                RAISE EXCEPTION 'notification delivery scope rejected' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO o
              FROM public.notification_delivery_operations
             WHERE id = p_delivery_id
               AND workspace_id = (c->>'workspace_id')::uuid
               AND status = 'processing'
               AND claim_task_id = (c->>'task_id')::uuid
               AND execution_generation = (c->>'generation')::integer
               AND claim_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification delivery claim is stale or no longer owned' USING ERRCODE = '40001';
            END IF;

            next_status := CASE WHEN o.attempt_count >= o.max_attempts THEN 'exhausted' ELSE 'retryable' END;
            UPDATE public.notification_delivery_operations
               SET status = next_status,
                   failure_code = p_failure_code,
                   retry_after = pg_catalog.clock_timestamp()
                       + pg_catalog.make_interval(secs => LEAST(1800, 10 * (2 ^ LEAST(o.attempt_count, 7))::integer)),
                   claim_task_id = NULL,
                   claim_expires_at = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = o.id
               AND workspace_id = o.workspace_id;
            RETURN next_status;
        END;
        $function$
"""

RECONCILE_SQL = r"""
CREATE OR REPLACE FUNCTION public.reconcile_notification_delivery_dispatches(
            p_limit integer,
            p_minimum_age_seconds integer
        )
        RETURNS integer
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            r record;
            changed integer := 0;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100
               OR p_minimum_age_seconds IS NULL OR p_minimum_age_seconds NOT BETWEEN 30 AND 86400 THEN
                RAISE EXCEPTION 'invalid notification delivery reconciliation bounds' USING ERRCODE = '22023';
            END IF;

            PERFORM pg_catalog.set_config('app.is_internal_dispatcher', 'true', true);
            FOR r IN
                SELECT o.id AS delivery_id,
                       o.workspace_id,
                       o.status AS operation_status,
                       o.attempt_count,
                       o.max_attempts,
                       o.claim_expires_at,
                       e.id AS event_id,
                       e.status AS event_status,
                       e.redispatch_count,
                       e.authorized_task_id
                  FROM public.notification_delivery_operations o
                  JOIN public.outbox_events e
                    ON e.id = o.outbox_event_id
                   AND e.workspace_id = o.workspace_id
                 WHERE e.aggregate_type = 'notification_deliveries'
                   AND e.event_type = 'notification.deliver'
                   AND o.status IN ('pending', 'retryable', 'processing')
                   AND (
                       o.attempt_count < o.max_attempts
                       OR (o.status = 'processing' AND o.claim_expires_at <= pg_catalog.clock_timestamp())
                   )
                   AND (
                       (o.status IN ('pending', 'retryable') AND o.retry_after <= pg_catalog.clock_timestamp())
                       OR (o.status = 'processing' AND o.claim_expires_at <= pg_catalog.clock_timestamp())
                   )
                   AND (
                       e.status = 'pending'
                       OR (e.status = 'processing' AND e.updated_at <= pg_catalog.clock_timestamp() - pg_catalog.make_interval(secs => p_minimum_age_seconds))
                       OR (e.status = 'published' AND e.published_at <= pg_catalog.clock_timestamp() - pg_catalog.make_interval(secs => p_minimum_age_seconds))
                       OR (e.status = 'failed' AND o.status IN ('pending', 'retryable', 'processing'))
                   )
                 ORDER BY o.retry_after, o.created_at
                 LIMIT p_limit
                 FOR UPDATE OF o, e SKIP LOCKED
            LOOP
                IF r.operation_status = 'processing' THEN
                    UPDATE public.notification_delivery_operations
                       SET status = CASE WHEN attempt_count >= max_attempts THEN 'exhausted' ELSE 'retryable' END,
                           failure_code = 'transient_db',
                           retry_after = pg_catalog.clock_timestamp(),
                           claim_task_id = NULL,
                           claim_expires_at = NULL,
                           updated_at = pg_catalog.clock_timestamp()
                     WHERE id = r.delivery_id
                       AND workspace_id = r.workspace_id
                       AND status = 'processing'
                       AND claim_expires_at <= pg_catalog.clock_timestamp();
                ELSIF r.event_status = 'failed' OR (r.event_status IN ('processing', 'published') AND r.redispatch_count >= 3) THEN
                    UPDATE public.notification_delivery_operations
                       SET status = 'exhausted',
                           failure_code = 'transient_db',
                           retry_after = pg_catalog.clock_timestamp(),
                           updated_at = pg_catalog.clock_timestamp()
                     WHERE id = r.delivery_id
                       AND workspace_id = r.workspace_id
                       AND status IN ('pending', 'retryable');
                END IF;

                IF (r.event_status <> 'failed' OR (r.operation_status = 'processing' AND r.attempt_count < r.max_attempts))
                   AND NOT (r.operation_status = 'processing' AND r.attempt_count >= r.max_attempts)
                   AND NOT (r.operation_status <> 'processing' AND r.event_status IN ('processing', 'published') AND r.redispatch_count >= 3) THEN
                    IF r.operation_status IN ('pending', 'retryable')
                       AND r.event_status IN ('processing', 'published')
                       AND r.authorized_task_id IS NOT NULL THEN
                        UPDATE public.notification_delivery_operations
                           SET preclaim_recovery_count = preclaim_recovery_count + 1,
                               updated_at = pg_catalog.clock_timestamp()
                         WHERE id = r.delivery_id
                           AND workspace_id = r.workspace_id
                           AND status IN ('pending', 'retryable')
                           AND preclaim_recovery_count < 12;
                        IF NOT FOUND THEN
                            RAISE EXCEPTION 'notification pre-claim recovery budget exhausted' USING ERRCODE = '54000';
                        END IF;
                    END IF;
                    UPDATE public.outbox_events
                       SET status = 'pending',
                           retry_count = 0,
                           redispatch_count = CASE
                               WHEN status IN ('processing', 'published') AND authorized_task_id IS NOT NULL
                                   THEN LEAST(3, redispatch_count + 1)
                               ELSE redispatch_count
                           END,
                           last_error = NULL,
                           published_at = NULL,
                           authorized_task_id = NULL,
                           authorized_generation = NULL,
                           capability_issued_at = NULL,
                           capability_expires_at = NULL,
                           updated_at = pg_catalog.clock_timestamp()
                     WHERE id = r.event_id
                       AND workspace_id = r.workspace_id
                       AND status IN ('pending', 'processing', 'published', 'failed')
                       AND aggregate_type = 'notification_deliveries'
                       AND event_type = 'notification.deliver';
                    IF FOUND THEN
                        changed := changed + 1;
                    END IF;
                ELSE
                    changed := changed + 1;
                END IF;
            END LOOP;
            RETURN changed;
        END;
        $function$
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(FAIL_DELIVERY_SQL)
    op.execute(RECONCILE_SQL)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # Restoring the 0035 definitions reintroduces both known SQL defects.
    op.execute(FAIL_DELIVERY_SQL.replace("LEAST(", "pg_catalog.least("))
    op.execute(RECONCILE_SQL.replace("LEAST(", "pg_catalog.least("))
