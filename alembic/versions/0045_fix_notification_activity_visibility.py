"""Remove the RLS-incompatible lock from immutable notification source events.

Revision ID: 0045_fix_notification_activity_visibility
Revises: 0044_fix_document_activity_claim_generation
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0045_fix_notification_activity_visibility"
down_revision: Union[str, None] = "0044_fix_document_activity_claim_generation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FUNCTION_SIGNATURE = "public.create_notification_delivery_obligation(uuid,boolean)"


def _install_function(definition: str) -> None:
    op.execute(definition)
    op.execute(f"ALTER FUNCTION {_FUNCTION_SIGNATURE} OWNER TO storm_schema_owner")
    op.execute(f"REVOKE ALL ON FUNCTION {_FUNCTION_SIGNATURE} FROM PUBLIC")
    op.execute(
        f"REVOKE ALL ON FUNCTION {_FUNCTION_SIGNATURE} "
        "FROM storm_app, storm_worker, storm_dispatcher"
    )


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    _install_function(r"""
        CREATE OR REPLACE FUNCTION public.create_notification_delivery_obligation(
            p_activity_event_id uuid,
            p_confirmed_terminal_failure boolean DEFAULT false
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_event public.activity_events%ROWTYPE;
            v_existing public.notification_delivery_operations%ROWTYPE;
            v_job public.research_jobs%ROWTYPE;
            v_doc public.documents%ROWTYPE;
            v_recipient uuid;
            v_suppression_reason text;
            v_delivery_id uuid;
            v_outbox_id uuid;
            v_now timestamptz;
        BEGIN
            -- The function remains private; transition triggers are its only runtime callers.
            IF current_user <> 'storm_schema_owner' THEN
                RAISE EXCEPTION 'trusted source-transition context required' USING ERRCODE = '42501';
            END IF;
            IF p_activity_event_id IS NULL THEN
                RAISE EXCEPTION 'activity event identity is required' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO v_event
              FROM public.activity_events
             WHERE id = p_activity_event_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'activity event not found' USING ERRCODE = '23503';
            END IF;
            IF session_user = 'storm_dispatcher' THEN
                PERFORM pg_catalog.set_config('app.is_internal_dispatcher', 'true', true);
            ELSIF public.current_authorized_workspace_id() IS DISTINCT FROM v_event.workspace_id THEN
                RAISE EXCEPTION 'source transition workspace context rejected' USING ERRCODE = '42501';
            END IF;

            IF v_event.event_type NOT IN (
                'research.completed', 'research.failed', 'research.cancelled',
                'document.indexed', 'document.processing_failed'
            ) THEN
                RAISE EXCEPTION 'activity event type is not notification-eligible' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO v_existing
              FROM public.notification_delivery_operations
             WHERE activity_event_id = v_event.id
             FOR UPDATE;
            IF FOUND THEN
                RETURN pg_catalog.jsonb_build_object(
                    'delivery_id', v_existing.id,
                    'outbox_event_id', v_existing.outbox_event_id,
                    'status', v_existing.status,
                    'suppression_reason', v_existing.suppression_reason,
                    'created', false
                );
            END IF;

            IF v_event.event_type IN ('research.completed', 'research.failed', 'research.cancelled') THEN
                IF v_event.category <> 'research' OR v_event.resource_type <> 'research_job' THEN
                    RAISE EXCEPTION 'inconsistent research activity event contract' USING ERRCODE = '22023';
                END IF;
                SELECT * INTO v_job
                  FROM public.research_jobs
                 WHERE id = v_event.resource_id
                   AND workspace_id = v_event.workspace_id;
                IF NOT FOUND OR (
                    (v_event.event_type = 'research.completed' AND v_job.status <> 'completed')
                    OR (v_event.event_type = 'research.failed' AND v_job.status <> 'failed')
                    OR (v_event.event_type = 'research.cancelled' AND v_job.status <> 'cancelled')
                ) THEN
                    RAISE EXCEPTION 'research job state does not support notification obligation' USING ERRCODE = '42501';
                END IF;
            ELSIF v_event.event_type = 'document.indexed' THEN
                IF v_event.category <> 'documents' OR v_event.resource_type <> 'document' THEN
                    RAISE EXCEPTION 'inconsistent document activity event contract' USING ERRCODE = '22023';
                END IF;
                SELECT * INTO v_doc
                  FROM public.documents
                 WHERE id = v_event.resource_id
                   AND workspace_id = v_event.workspace_id
                   AND deleted_at IS NULL
                   AND parsing_status = 'completed';
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'document state does not support indexed notification' USING ERRCODE = '42501';
                END IF;
            ELSE
                IF v_event.category <> 'documents' OR v_event.resource_type <> 'document' THEN
                    RAISE EXCEPTION 'inconsistent document failure activity event contract' USING ERRCODE = '22023';
                END IF;
                IF p_confirmed_terminal_failure IS DISTINCT FROM true THEN
                    RAISE EXCEPTION 'document failure notifications require confirmed terminal failure' USING ERRCODE = '42501';
                END IF;
                IF private_security.check_notification_document_terminal(
                    v_event.workspace_id,
                    v_event.resource_id,
                    v_event.occurred_at,
                    v_event.id
                ) IS NOT NULL THEN
                    RAISE EXCEPTION 'document failure is not confirmed terminal' USING ERRCODE = '42501';
                END IF;
            END IF;

            IF EXISTS (SELECT 1 FROM public.user_notifications n WHERE n.activity_event_id = v_event.id) THEN
                v_suppression_reason := 'duplicate_notification';
            ELSE
                SELECT r.recipient_user_id, r.suppression_reason
                  INTO v_recipient, v_suppression_reason
                  FROM private_security.resolve_notification_recipient(v_event.id) AS r;
            END IF;

            IF v_suppression_reason IS NOT NULL THEN
                RETURN pg_catalog.jsonb_build_object(
                    'delivery_id', NULL,
                    'outbox_event_id', NULL,
                    'status', 'suppressed',
                    'suppression_reason', v_suppression_reason,
                    'created', false
                );
            END IF;

            v_delivery_id := public.gen_random_uuid();
            v_now := pg_catalog.clock_timestamp();

            v_outbox_id := public.gen_random_uuid();
            INSERT INTO public.outbox_events (
                id, workspace_id, aggregate_type, aggregate_id, event_type,
                payload, status, retry_count, created_at, updated_at
            ) VALUES (
                v_outbox_id,
                v_event.workspace_id,
                'notification_deliveries',
                v_delivery_id,
                'notification.deliver',
                pg_catalog.json_build_object('delivery_id', v_delivery_id::text)::json,
                'pending',
                0,
                v_now,
                v_now
            );
            INSERT INTO public.notification_delivery_operations (
                id, workspace_id, user_id, activity_event_id, outbox_event_id, notification_id,
                status, suppression_reason, attempt_count, max_attempts,
                retry_after, created_at, updated_at
            ) VALUES (
                v_delivery_id, v_event.workspace_id, v_recipient, v_event.id, v_outbox_id, NULL,
                'pending', NULL, 0, 5,
                v_now, v_now, v_now
            );
            RETURN pg_catalog.jsonb_build_object(
                'delivery_id', v_delivery_id,
                'outbox_event_id', v_outbox_id,
                'status', 'pending',
                'suppression_reason', NULL,
                'created', true
            );
        END;
        $function$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Restore the exact effective 0035 definition, including its RLS-incompatible lock.
    _install_function(r"""
        CREATE OR REPLACE FUNCTION public.create_notification_delivery_obligation(
            p_activity_event_id uuid,
            p_confirmed_terminal_failure boolean DEFAULT false
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_event public.activity_events%ROWTYPE;
            v_existing public.notification_delivery_operations%ROWTYPE;
            v_job public.research_jobs%ROWTYPE;
            v_doc public.documents%ROWTYPE;
            v_recipient uuid;
            v_suppression_reason text;
            v_delivery_id uuid;
            v_outbox_id uuid;
            v_now timestamptz;
        BEGIN
            -- The function remains private; transition triggers are its only runtime callers.
            IF current_user <> 'storm_schema_owner' THEN
                RAISE EXCEPTION 'trusted source-transition context required' USING ERRCODE = '42501';
            END IF;
            IF p_activity_event_id IS NULL THEN
                RAISE EXCEPTION 'activity event identity is required' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO v_event
              FROM public.activity_events
             WHERE id = p_activity_event_id
             FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'activity event not found' USING ERRCODE = '23503';
            END IF;
            IF session_user = 'storm_dispatcher' THEN
                PERFORM pg_catalog.set_config('app.is_internal_dispatcher', 'true', true);
            ELSIF public.current_authorized_workspace_id() IS DISTINCT FROM v_event.workspace_id THEN
                RAISE EXCEPTION 'source transition workspace context rejected' USING ERRCODE = '42501';
            END IF;

            IF v_event.event_type NOT IN (
                'research.completed', 'research.failed', 'research.cancelled',
                'document.indexed', 'document.processing_failed'
            ) THEN
                RAISE EXCEPTION 'activity event type is not notification-eligible' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO v_existing
              FROM public.notification_delivery_operations
             WHERE activity_event_id = v_event.id
             FOR UPDATE;
            IF FOUND THEN
                RETURN pg_catalog.jsonb_build_object(
                    'delivery_id', v_existing.id,
                    'outbox_event_id', v_existing.outbox_event_id,
                    'status', v_existing.status,
                    'suppression_reason', v_existing.suppression_reason,
                    'created', false
                );
            END IF;

            IF v_event.event_type IN ('research.completed', 'research.failed', 'research.cancelled') THEN
                IF v_event.category <> 'research' OR v_event.resource_type <> 'research_job' THEN
                    RAISE EXCEPTION 'inconsistent research activity event contract' USING ERRCODE = '22023';
                END IF;
                SELECT * INTO v_job
                  FROM public.research_jobs
                 WHERE id = v_event.resource_id
                   AND workspace_id = v_event.workspace_id;
                IF NOT FOUND OR (
                    (v_event.event_type = 'research.completed' AND v_job.status <> 'completed')
                    OR (v_event.event_type = 'research.failed' AND v_job.status <> 'failed')
                    OR (v_event.event_type = 'research.cancelled' AND v_job.status <> 'cancelled')
                ) THEN
                    RAISE EXCEPTION 'research job state does not support notification obligation' USING ERRCODE = '42501';
                END IF;
            ELSIF v_event.event_type = 'document.indexed' THEN
                IF v_event.category <> 'documents' OR v_event.resource_type <> 'document' THEN
                    RAISE EXCEPTION 'inconsistent document activity event contract' USING ERRCODE = '22023';
                END IF;
                SELECT * INTO v_doc
                  FROM public.documents
                 WHERE id = v_event.resource_id
                   AND workspace_id = v_event.workspace_id
                   AND deleted_at IS NULL
                   AND parsing_status = 'completed';
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'document state does not support indexed notification' USING ERRCODE = '42501';
                END IF;
            ELSE
                IF v_event.category <> 'documents' OR v_event.resource_type <> 'document' THEN
                    RAISE EXCEPTION 'inconsistent document failure activity event contract' USING ERRCODE = '22023';
                END IF;
                IF p_confirmed_terminal_failure IS DISTINCT FROM true THEN
                    RAISE EXCEPTION 'document failure notifications require confirmed terminal failure' USING ERRCODE = '42501';
                END IF;
                IF private_security.check_notification_document_terminal(
                    v_event.workspace_id,
                    v_event.resource_id,
                    v_event.occurred_at,
                    v_event.id
                ) IS NOT NULL THEN
                    RAISE EXCEPTION 'document failure is not confirmed terminal' USING ERRCODE = '42501';
                END IF;
            END IF;

            IF EXISTS (SELECT 1 FROM public.user_notifications n WHERE n.activity_event_id = v_event.id) THEN
                v_suppression_reason := 'duplicate_notification';
            ELSE
                SELECT r.recipient_user_id, r.suppression_reason
                  INTO v_recipient, v_suppression_reason
                  FROM private_security.resolve_notification_recipient(v_event.id) AS r;
            END IF;

            IF v_suppression_reason IS NOT NULL THEN
                RETURN pg_catalog.jsonb_build_object(
                    'delivery_id', NULL,
                    'outbox_event_id', NULL,
                    'status', 'suppressed',
                    'suppression_reason', v_suppression_reason,
                    'created', false
                );
            END IF;

            v_delivery_id := public.gen_random_uuid();
            v_now := pg_catalog.clock_timestamp();

            v_outbox_id := public.gen_random_uuid();
            INSERT INTO public.outbox_events (
                id, workspace_id, aggregate_type, aggregate_id, event_type,
                payload, status, retry_count, created_at, updated_at
            ) VALUES (
                v_outbox_id,
                v_event.workspace_id,
                'notification_deliveries',
                v_delivery_id,
                'notification.deliver',
                pg_catalog.json_build_object('delivery_id', v_delivery_id::text)::json,
                'pending',
                0,
                v_now,
                v_now
            );
            INSERT INTO public.notification_delivery_operations (
                id, workspace_id, user_id, activity_event_id, outbox_event_id, notification_id,
                status, suppression_reason, attempt_count, max_attempts,
                retry_after, created_at, updated_at
            ) VALUES (
                v_delivery_id, v_event.workspace_id, v_recipient, v_event.id, v_outbox_id, NULL,
                'pending', NULL, 0, 5,
                v_now, v_now, v_now
            );
            RETURN pg_catalog.jsonb_build_object(
                'delivery_id', v_delivery_id,
                'outbox_event_id', v_outbox_id,
                'status', 'pending',
                'suppression_reason', NULL,
                'created', true
            );
        END;
        $function$
    """)
