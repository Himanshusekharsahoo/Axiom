"""Add secure worker pre-claim diagnostic recording function.

Revision ID: 0046_research_preclaim_failure_diagnostic
Revises: 0045_fix_notification_activity_visibility
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0046_research_preclaim_failure_diagnostic"
down_revision: Union[str, None] = "0045_fix_notification_activity_visibility"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FUNCTION_SIGNATURE = (
    "public.record_research_preclaim_diagnostic(text,text,text,text,text)"
)
_PRECLAIM_DIAGNOSTIC_PATTERN = (
    r"^preclaim_diagnostic stage=(required_task_metadata_validation|execution_capability_binding|"
    r"worker_configuration_validation|worker_resource_initialization|worker_context_establishment|"
    r"research_job_lookup_and_current_dispatch_validation|research_job_lookup_and_configuration_validation|"
    r"execution_admission|execution_attempt_and_claim_transition|"
    r"precommit_corpus_configuration_and_attempt_validation|execution_attempt_establishment|"
    r"claim_transaction_commit) failure_class=(authorization_rejected|database_connection_failure|"
    r"database_integrity_rejected|database_transaction_conflict|worker_execution_failure)"
    r"( sqlstate=[0-9A-Z]{5})?$"
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.record_research_preclaim_diagnostic(
            p_capability text,
            p_task_id text,
            p_stage text,
            p_failure_class text,
            p_sqlstate text DEFAULT NULL
        )
        RETURNS text
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            v_ws uuid;
            v_project_id uuid;
            v_job_id uuid;
            v_event_id uuid;
            v_task_id uuid;
            v_generation integer;
            v_exp bigint;
            v_now bigint;
            v_key_id text;
            v_secret bytea;
            v_ws_exp text;
            v_nonce text;
            v_cap_key bytea;
            v_message text;
            v_token text;
            v_job public.research_jobs%ROWTYPE;
            v_event public.outbox_events%ROWTYPE;
            v_diagnostic text;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;

            IF p_stage IS NULL OR p_stage NOT IN (
                'required_task_metadata_validation',
                'execution_capability_binding',
                'worker_configuration_validation',
                'worker_resource_initialization',
                'worker_context_establishment',
                'research_job_lookup_and_current_dispatch_validation',
                'research_job_lookup_and_configuration_validation',
                'execution_admission',
                'execution_attempt_and_claim_transition',
                'precommit_corpus_configuration_and_attempt_validation',
                'execution_attempt_establishment',
                'claim_transaction_commit'
            ) OR p_failure_class IS NULL OR p_failure_class NOT IN (
                'authorization_rejected',
                'database_connection_failure',
                'database_integrity_rejected',
                'database_transaction_conflict',
                'worker_execution_failure'
            ) OR (p_sqlstate IS NOT NULL AND p_sqlstate !~ '^[0-9A-Z]{{5}}$') THEN
                RAISE EXCEPTION 'invalid pre-claim diagnostic input' USING ERRCODE = '22023';
            END IF;

            IF p_capability IS NULL OR p_task_id IS NULL OR p_task_id = ''
               OR pg_catalog.length(p_capability) > 16384 THEN
                RAISE EXCEPTION 'dispatch authorization required' USING ERRCODE = '42501';
            END IF;

            PERFORM pg_catalog.set_config('app.worker_execution_capability', p_capability, true);
            PERFORM pg_catalog.set_config('app.worker_task_id', p_task_id, true);
            c := private_security.worker_ticket_claims(false);
            IF c IS NULL OR c->>'purpose' IS DISTINCT FROM 'research_job'
               OR c->>'task_id' IS DISTINCT FROM p_task_id THEN
                RAISE EXCEPTION 'worker research capability rejected' USING ERRCODE = '42501';
            END IF;

            v_ws := (c->>'workspace_id')::uuid;
            v_project_id := (c->>'project_id')::uuid;
            v_job_id := (c->>'job_id')::uuid;
            v_event_id := (c->>'event_id')::uuid;
            v_task_id := (c->>'task_id')::uuid;
            v_generation := (c->>'generation')::integer;
            v_exp := (c->>'exp')::bigint;
            v_key_id := c->>'key_id';

            SELECT secret_key INTO v_secret
              FROM private_security.tenant_hmac_secrets
             WHERE key_id = v_key_id AND is_active = true AND retired_at IS NULL;
            IF v_secret IS NULL THEN
                RAISE EXCEPTION 'worker capability key unavailable' USING ERRCODE = '42501';
            END IF;

            -- Establish signed transaction-local workspace context so FORCE RLS owner
            -- policies on research_jobs and research_execution_attempts remain satisfied
            -- even when worker context establishment failed in an earlier transaction.
            v_now := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            v_ws_exp := (v_now + 300)::text;
            v_nonce := pg_catalog.encode(public.gen_random_bytes(8), 'hex');
            v_cap_key := public.hmac(
                pg_catalog.convert_to('storm-capability-key:v1', 'UTF8'),
                v_secret,
                'sha256'
            );
            v_message := v_key_id || ':' || v_ws::text || ':' || v_ws_exp || ':' || v_nonce;
            v_token := pg_catalog.encode(
                public.hmac(pg_catalog.convert_to(v_message, 'UTF8'), v_cap_key, 'sha256'),
                'hex'
            );

            PERFORM pg_catalog.set_config('app.current_workspace_id', v_ws::text, true);
            PERFORM pg_catalog.set_config('app.workspace_capability_token', v_token, true);
            PERFORM pg_catalog.set_config('app.workspace_token_expiry', v_ws_exp, true);
            PERFORM pg_catalog.set_config('app.workspace_token_nonce', v_nonce, true);
            PERFORM pg_catalog.set_config('app.workspace_key_id', v_key_id, true);

            IF public.current_authorized_workspace_id() IS DISTINCT FROM v_ws THEN
                RAISE EXCEPTION 'workspace authorization rejected' USING ERRCODE = '42501';
            END IF;

            -- Canonical lock order: public.research_jobs before public.outbox_events.
            SELECT * INTO v_job
              FROM public.research_jobs
             WHERE workspace_id = v_ws AND id = v_job_id
             FOR UPDATE;

            IF NOT FOUND
               OR v_job.project_id IS DISTINCT FROM v_project_id
               OR v_job.engine_type IS DISTINCT FROM 'native'
               OR v_job.status NOT IN ('queued', 'dispatching')
               OR v_job.celery_task_id IS NOT NULL
               OR v_job.attempt_count IS DISTINCT FROM v_generation THEN
                RETURN 'rejected_ineligible_job';
            END IF;

            IF v_job.current_dispatch_event_id IS DISTINCT FROM v_event_id THEN
                RETURN 'rejected_stale_dispatch';
            END IF;

            IF EXISTS (
                SELECT 1
                  FROM public.research_execution_attempts AS a
                 WHERE a.workspace_id = v_ws
                   AND a.research_job_id = v_job_id
                   AND a.state = 'running'
            ) THEN
                RETURN 'rejected_running_attempt';
            END IF;

            SELECT * INTO v_event
              FROM public.outbox_events
             WHERE workspace_id = v_ws AND id = v_event_id
             FOR UPDATE;

            v_now := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            IF NOT FOUND
               OR v_event.aggregate_type IS DISTINCT FROM 'research_jobs'
               OR v_event.aggregate_id IS DISTINCT FROM v_job_id
               OR v_event.event_type IS DISTINCT FROM 'job.dispatch'
               OR v_event.status NOT IN ('processing', 'published')
               OR v_event.superseded_by_event_id IS NOT NULL
               OR v_event.authorized_task_id IS DISTINCT FROM v_task_id
               OR v_event.authorized_generation IS DISTINCT FROM v_generation
               OR v_event.capability_expires_at IS NULL
               OR pg_catalog.date_part('epoch', v_event.capability_expires_at)::bigint IS DISTINCT FROM v_exp
               OR v_exp < v_now THEN
                RETURN 'rejected_stale_dispatch';
            END IF;

            v_diagnostic := 'preclaim_diagnostic stage=' || p_stage || ' failure_class=' || p_failure_class;
            IF p_sqlstate IS NOT NULL THEN
                v_diagnostic := v_diagnostic || ' sqlstate=' || p_sqlstate;
            END IF;

            IF v_event.last_error IS NOT DISTINCT FROM v_diagnostic THEN
                RETURN 'unchanged';
            END IF;

            IF v_event.last_error IS NOT NULL
               AND v_event.last_error !~ '{_PRECLAIM_DIAGNOSTIC_PATTERN}' THEN
                RETURN 'preserved_existing_error';
            END IF;

            UPDATE public.outbox_events
               SET last_error = v_diagnostic
             WHERE id = v_event.id
               AND workspace_id = v_ws
               AND status IN ('processing', 'published')
               AND superseded_by_event_id IS NULL;

            IF NOT FOUND THEN
                RETURN 'rejected_stale_dispatch';
            END IF;

            RETURN 'recorded';
        END;
        $function$;
    """)
    op.execute(f"ALTER FUNCTION {_FUNCTION_SIGNATURE} OWNER TO storm_schema_owner")
    op.execute(
        f"REVOKE ALL ON FUNCTION {_FUNCTION_SIGNATURE} "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION {_FUNCTION_SIGNATURE} TO storm_worker")

    # Keep only a well-formed worker diagnostic on research dispatch events.
    # Dispatcher errors remain cleared on successful publication.
    op.execute(f"""
        CREATE OR REPLACE FUNCTION public.mark_outbox_published(
            p_event_id uuid,
            p_published_at timestamptz
        )
        RETURNS boolean
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            changed integer;
        BEGIN
            IF p_event_id IS NULL OR p_published_at IS NULL THEN
                RAISE EXCEPTION 'event id and publish time are required' USING ERRCODE = '22023';
            END IF;

            UPDATE public.outbox_events
               SET status = 'published',
                   published_at = p_published_at,
                   last_error = CASE
                       WHEN aggregate_type = 'research_jobs'
                        AND event_type = 'job.dispatch'
                        AND last_error ~ '{_PRECLAIM_DIAGNOSTIC_PATTERN}'
                       THEN last_error
                       ELSE NULL
                   END,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = p_event_id AND status = 'processing';

            GET DIAGNOSTICS changed = ROW_COUNT;
            RETURN changed = 1;
        END;
        $function$;
    """)
    op.execute(
        "ALTER FUNCTION public.mark_outbox_published(uuid,timestamptz) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.mark_outbox_published(uuid,timestamptz) "
        "FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.mark_outbox_published(uuid,timestamptz) "
        "TO storm_dispatcher"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Restore the effective pre-0046 publication function from migration 0004;
    # no later source migration replaces it.
    op.execute("""
        CREATE OR REPLACE FUNCTION public.mark_outbox_published(
            p_event_id uuid,
            p_published_at timestamptz
        )
        RETURNS boolean
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            changed integer;
        BEGIN
            IF p_event_id IS NULL OR p_published_at IS NULL THEN
                RAISE EXCEPTION 'event id and publish time are required' USING ERRCODE = '22023';
            END IF;

            UPDATE public.outbox_events
               SET status = 'published',
                   published_at = p_published_at,
                   last_error = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = p_event_id AND status = 'processing';

            GET DIAGNOSTICS changed = ROW_COUNT;
            RETURN changed = 1;
        END;
        $function$;
    """)
    op.execute(
        "ALTER FUNCTION public.mark_outbox_published(uuid,timestamptz) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.mark_outbox_published(uuid,timestamptz) "
        "FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.mark_outbox_published(uuid,timestamptz) "
        "TO storm_dispatcher"
    )
    op.execute(f"DROP FUNCTION IF EXISTS {_FUNCTION_SIGNATURE}")
