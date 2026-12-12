"""Allow capability-fenced research terminal transitions after status update.

Revision ID: 0049_fix_research_terminal_transition_fencing
Revises: 0048_fix_research_admission_counter_adjustment
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0049_fix_research_terminal_transition_fencing"
down_revision: Union[str, None] = "0048_fix_research_admission_counter_adjustment"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _install_scope_function(definition: str) -> None:
    op.execute(definition)
    op.execute("ALTER FUNCTION public.worker_execution_scope() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.worker_execution_scope() "
        "FROM PUBLIC, storm_app, storm_dispatcher"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.worker_execution_scope() "
        "TO storm_worker, storm_schema_owner"
    )


def _install_transition_function(definition: str) -> None:
    op.execute(definition)
    op.execute(
        "ALTER FUNCTION private_security.capture_notification_research_transition() "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.capture_notification_research_transition() "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )


_SCOPE_0048 = r"""
CREATE OR REPLACE FUNCTION public.worker_execution_scope()
RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, private_security, pg_temp
AS $function$
DECLARE
    c jsonb;
    j public.research_jobs%ROWTYPE;
    d public.documents%ROWTYPE;
    e public.outbox_events%ROWTYPE;
    v_now bigint;
BEGIN
    c := private_security.worker_ticket_claims(false);
    IF c IS NULL THEN RETURN NULL; END IF;
    SELECT * INTO e FROM public.outbox_events
     WHERE id = (c->>'event_id')::uuid AND workspace_id = (c->>'workspace_id')::uuid
       AND status IN ('processing', 'published');
    IF NOT FOUND THEN RETURN NULL; END IF;
    v_now := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
    IF c->>'purpose' = 'research_job' THEN
        SELECT * INTO j FROM public.research_jobs
         WHERE workspace_id = (c->>'workspace_id')::uuid AND id = (c->>'job_id')::uuid;
        IF NOT FOUND OR j.project_id::text <> c->>'project_id'
           OR j.engine_type <> 'native' THEN RETURN NULL; END IF;
        IF j.status IN ('queued', 'dispatching', 'cancel_requested', 'failed', 'cancelled')
           AND j.attempt_count = (c->>'generation')::integer
           AND j.current_dispatch_event_id = e.id
           AND e.superseded_by_event_id IS NULL
           AND e.authorized_task_id::text = c->>'task_id'
           AND e.authorized_generation = (c->>'generation')::integer
           AND e.capability_expires_at IS NOT NULL
           AND pg_catalog.date_part('epoch', e.capability_expires_at)::bigint = (c->>'exp')::bigint
           AND (c->>'exp')::bigint >= v_now THEN RETURN c; END IF;
        IF j.status IN ('running', 'cancel_requested')
           AND j.attempt_count = (c->>'generation')::integer + 1
           AND j.celery_task_id = c->>'task_id'
           AND j.current_dispatch_event_id = e.id
           AND e.superseded_by_event_id IS NULL
           AND e.authorized_task_id::text = c->>'task_id'
           AND e.authorized_generation = (c->>'generation')::integer
           AND e.capability_expires_at IS NOT NULL
           AND pg_catalog.date_part('epoch', e.capability_expires_at)::bigint = (c->>'exp')::bigint
           AND (c->>'exp')::bigint >= v_now THEN RETURN c; END IF;
        IF j.status IN ('completed', 'failed')
           AND j.attempt_count = (c->>'generation')::integer + 1
           AND j.celery_task_id = c->>'task_id'
           AND j.current_dispatch_event_id = e.id
           AND e.superseded_by_event_id IS NULL
           AND e.authorized_task_id::text = c->>'task_id'
           AND e.authorized_generation = (c->>'generation')::integer
           AND e.capability_expires_at IS NOT NULL
           AND pg_catalog.date_part('epoch', e.capability_expires_at)::bigint = (c->>'exp')::bigint
           AND (c->>'exp')::bigint >= v_now
           AND EXISTS (
               SELECT 1 FROM private_security.notification_transition_proofs p
                WHERE p.transaction_id = pg_catalog.txid_current()
                  AND p.workspace_id = j.workspace_id
                  AND p.resource_type = 'research_job'
                  AND p.resource_id = j.id
                  AND p.event_type = 'research.' || j.status
                  AND p.generation = (c->>'generation')::integer
                  AND p.transition_seen
                  AND NOT p.activity_seen
           ) THEN RETURN c; END IF;
        RETURN NULL;
    ELSIF c->>'purpose' = 'document_ingest' THEN
        SELECT * INTO d FROM public.documents
         WHERE workspace_id = (c->>'workspace_id')::uuid
           AND id = (c->>'document_id')::uuid
           AND project_id::text = c->>'project_id'
           AND deleted_at IS NULL;
        IF NOT FOUND
           OR e.aggregate_type <> 'documents'
           OR e.event_type <> 'document.ingest'
           OR e.aggregate_id <> d.id
           OR e.superseded_by_event_id IS NOT NULL
           OR e.authorized_task_id::text IS DISTINCT FROM c->>'task_id'
           OR e.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
           OR e.capability_expires_at IS NULL
           OR pg_catalog.date_part('epoch', e.capability_expires_at)::bigint <> (c->>'exp')::bigint
           OR (c->>'exp')::bigint < v_now
           OR d.active_ingestion_event_id IS DISTINCT FROM e.id THEN
            RETURN NULL;
        END IF;
        IF (
            d.parsing_status IN ('pending', 'failed')
            AND d.active_ingestion_claim_id IS NULL
            AND d.ingestion_retry_count = 0
            AND d.pending_ingestion_retry_token_hash IS NULL
            AND d.ingestion_generation = (c->>'generation')::integer
        ) OR (
            d.parsing_status = 'failed'
            AND d.active_ingestion_claim_id IS NULL
            AND d.ingestion_retry_count BETWEEN 1 AND 2
            AND d.pending_ingestion_retry_token_hash IS NOT NULL
            AND d.ingestion_generation = (c->>'generation')::integer + d.ingestion_retry_count
        ) OR (
            d.parsing_status = 'processing'
            AND d.active_ingestion_claim_id IS NOT NULL
            AND d.ingestion_generation = (c->>'generation')::integer + 1 + d.ingestion_retry_count
        ) OR (
            d.parsing_status IN ('completed', 'failed')
            AND d.active_ingestion_claim_id IS NULL
            AND EXISTS (
                SELECT 1 FROM private_security.document_claim_sessions s
                 WHERE s.transaction_id = pg_catalog.txid_current()
                   AND s.workspace_id = d.workspace_id
                   AND s.document_id = d.id
                   AND s.event_id = e.id
                   AND s.task_id = e.authorized_task_id
                   AND s.generation = d.ingestion_generation
            )
        ) THEN
            RETURN c;
        END IF;
        RETURN NULL;
    END IF;
    RETURN NULL;
EXCEPTION WHEN OTHERS THEN RETURN NULL;
END;
$function$
"""


_TRANSITION_0048 = r"""
CREATE OR REPLACE FUNCTION private_security.capture_notification_research_transition()
RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, private_security, pg_temp
AS $function$
DECLARE scope jsonb; v_event_type text; v_generation integer;
BEGIN
    IF NEW.status NOT IN ('completed', 'failed', 'cancelled') OR OLD.status = NEW.status THEN
        RETURN NEW;
    END IF;
    v_event_type := 'research.' || NEW.status;
    IF session_user = 'storm_worker' THEN
        scope := public.worker_execution_scope();
        IF scope IS NULL OR scope->>'purpose' <> 'research_job'
           OR scope->>'workspace_id' <> NEW.workspace_id::text
           OR scope->>'job_id' <> NEW.id::text
           OR scope->>'task_id' IS DISTINCT FROM NEW.celery_task_id
           OR scope->>'generation' IS NULL
           OR (scope->>'generation')::integer + 1 <> NEW.attempt_count
           OR (NEW.status = 'completed' AND OLD.status <> 'running')
           OR (NEW.status = 'failed' AND OLD.status <> 'running')
           OR (NEW.status = 'cancelled' AND OLD.status NOT IN ('running', 'cancel_requested')) THEN
            RAISE EXCEPTION 'research notification transition is not capability-fenced' USING ERRCODE = '42501';
        END IF;
        v_generation := (scope->>'generation')::integer;
    ELSIF session_user = 'storm_dispatcher' THEN
        IF NEW.status = 'completed'
           OR (NEW.status = 'failed' AND OLD.status NOT IN ('running', 'dispatching'))
           OR (NEW.status = 'cancelled' AND OLD.status <> 'cancel_requested') THEN
            RAISE EXCEPTION 'research recovery notification transition is not guarded' USING ERRCODE = '42501';
        END IF;
        v_generation := NEW.attempt_count;
    ELSE
        RAISE EXCEPTION 'research terminal transition writer is not authorized' USING ERRCODE = '42501';
    END IF;

    INSERT INTO private_security.notification_transition_proofs (
        transaction_id, workspace_id, resource_type, resource_id, event_type,
        generation, activity_event_id, activity_seen, transition_seen
    ) VALUES (
        pg_catalog.txid_current(), NEW.workspace_id, 'research_job', NEW.id,
        v_event_type, v_generation, NULL, false, true
    )
    ON CONFLICT (transaction_id, workspace_id, resource_type, resource_id, event_type)
    DO UPDATE SET transition_seen = true
     WHERE private_security.notification_transition_proofs.generation = EXCLUDED.generation
       AND NOT private_security.notification_transition_proofs.transition_seen;

    PERFORM private_security.finish_notification_transition_if_ready(
        NEW.workspace_id, NEW.id, v_event_type
    );
    RETURN NEW;
END;
$function$
"""


_TRANSITION_0049 = r"""
CREATE OR REPLACE FUNCTION private_security.capture_notification_research_transition()
RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, private_security, pg_temp
AS $function$
DECLARE
    claims jsonb;
    dispatch public.outbox_events%ROWTYPE;
    v_event_type text;
    v_generation integer;
    v_now bigint;
BEGIN
    IF NEW.status NOT IN ('completed', 'failed', 'cancelled') OR OLD.status = NEW.status THEN
        RETURN NEW;
    END IF;
    v_event_type := 'research.' || NEW.status;
    IF session_user = 'storm_worker' THEN
        claims := private_security.worker_ticket_claims(false);
        v_now := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
        IF claims IS NOT NULL THEN
            SELECT * INTO dispatch FROM public.outbox_events
             WHERE id = (claims->>'event_id')::uuid
               AND workspace_id = (claims->>'workspace_id')::uuid
               AND status IN ('processing', 'published');
        END IF;
        IF claims IS NULL
           OR claims->>'purpose' <> 'research_job'
           OR claims->>'workspace_id' <> NEW.workspace_id::text
           OR claims->>'job_id' <> NEW.id::text
           OR claims->>'project_id' <> NEW.project_id::text
           OR claims->>'task_id' IS DISTINCT FROM NEW.celery_task_id
           OR claims->>'generation' IS NULL
           OR (claims->>'generation')::integer + 1 <> NEW.attempt_count
           OR NEW.engine_type <> 'native'
           OR dispatch.id IS NULL
           OR OLD.workspace_id IS DISTINCT FROM NEW.workspace_id
           OR OLD.id IS DISTINCT FROM NEW.id
           OR OLD.project_id IS DISTINCT FROM NEW.project_id
           OR OLD.attempt_count IS DISTINCT FROM NEW.attempt_count
           OR OLD.celery_task_id IS DISTINCT FROM claims->>'task_id'
           OR OLD.current_dispatch_event_id IS DISTINCT FROM dispatch.id
           OR NEW.current_dispatch_event_id IS DISTINCT FROM dispatch.id
           OR dispatch.aggregate_type <> 'research_jobs'
           OR dispatch.aggregate_id <> NEW.id
           OR dispatch.event_type <> 'job.dispatch'
           OR dispatch.superseded_by_event_id IS NOT NULL
           OR dispatch.authorized_task_id::text IS DISTINCT FROM claims->>'task_id'
           OR dispatch.authorized_generation IS DISTINCT FROM (claims->>'generation')::integer
           OR dispatch.capability_expires_at IS NULL
           OR pg_catalog.date_part('epoch', dispatch.capability_expires_at)::bigint <> (claims->>'exp')::bigint
           OR (claims->>'exp')::bigint < v_now
           OR (NEW.status = 'completed' AND OLD.status <> 'running')
           OR (NEW.status = 'failed' AND OLD.status <> 'running')
           OR (NEW.status = 'cancelled' AND OLD.status NOT IN ('running', 'cancel_requested')) THEN
            RAISE EXCEPTION 'research notification transition is not capability-fenced' USING ERRCODE = '42501';
        END IF;
        v_generation := (claims->>'generation')::integer;
    ELSIF session_user = 'storm_dispatcher' THEN
        IF NEW.status = 'completed'
           OR (NEW.status = 'failed' AND OLD.status NOT IN ('running', 'dispatching'))
           OR (NEW.status = 'cancelled' AND OLD.status <> 'cancel_requested') THEN
            RAISE EXCEPTION 'research recovery notification transition is not guarded' USING ERRCODE = '42501';
        END IF;
        v_generation := NEW.attempt_count;
    ELSE
        RAISE EXCEPTION 'research terminal transition writer is not authorized' USING ERRCODE = '42501';
    END IF;

    INSERT INTO private_security.notification_transition_proofs (
        transaction_id, workspace_id, resource_type, resource_id, event_type,
        generation, activity_event_id, activity_seen, transition_seen
    ) VALUES (
        pg_catalog.txid_current(), NEW.workspace_id, 'research_job', NEW.id,
        v_event_type, v_generation, NULL, false, true
    )
    ON CONFLICT (transaction_id, workspace_id, resource_type, resource_id, event_type)
    DO UPDATE SET transition_seen = true
     WHERE private_security.notification_transition_proofs.generation = EXCLUDED.generation
       AND NOT private_security.notification_transition_proofs.transition_seen;

    PERFORM private_security.finish_notification_transition_if_ready(
        NEW.workspace_id, NEW.id, v_event_type
    );
    RETURN NEW;
END;
$function$
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # The scope function admits a terminal row only while this transaction
    # holds the private, unconsumed proof minted by the guarded status trigger.
    scope = _SCOPE_0048
    marker = """        RETURN NULL;
    ELSIF c->>'purpose' = 'document_ingest' THEN"""
    terminal_scope = """        IF j.status IN ('completed', 'failed')
           AND j.attempt_count = (c->>'generation')::integer + 1
           AND j.celery_task_id = c->>'task_id'
           AND j.current_dispatch_event_id = e.id
           AND e.superseded_by_event_id IS NULL
           AND e.authorized_task_id::text = c->>'task_id'
           AND e.authorized_generation = (c->>'generation')::integer
           AND e.capability_expires_at IS NOT NULL
           AND pg_catalog.date_part('epoch', e.capability_expires_at)::bigint = (c->>'exp')::bigint
           AND (c->>'exp')::bigint >= v_now
           AND EXISTS (
               SELECT 1 FROM private_security.notification_transition_proofs p
                WHERE p.transaction_id = pg_catalog.txid_current()
                  AND p.workspace_id = j.workspace_id
                  AND p.resource_type = 'research_job'
                  AND p.resource_id = j.id
                  AND p.event_type = 'research.' || j.status
                  AND p.generation = (c->>'generation')::integer
                  AND p.transition_seen
                  AND NOT p.activity_seen
           ) THEN RETURN c; END IF;
        RETURN NULL;
    ELSIF c->>'purpose' = 'document_ingest' THEN"""
    if marker not in scope:
        raise RuntimeError("Could not locate the expected research scope branch")
    scope = scope.replace(marker, terminal_scope, 1)
    _install_scope_function(scope)
    _install_transition_function(_TRANSITION_0049)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # Restore migration 0036's effective scope and migration 0035's transition
    # function. The latter again contains the terminal-scope defect repaired here.
    _install_scope_function(_SCOPE_0048)
    _install_transition_function(_TRANSITION_0048)
