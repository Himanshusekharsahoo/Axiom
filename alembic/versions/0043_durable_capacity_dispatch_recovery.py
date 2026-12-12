"""Keep expired research dispatches recoverable after capacity retry exhaustion."""

from typing import Sequence, Union

from alembic import op


revision: str = "0043_durable_capacity_dispatch_recovery"
down_revision: Union[str, None] = "0042_research_admission_control"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _install_recovery_function(definition: str) -> None:
    op.execute(definition)
    op.execute(
        "ALTER FUNCTION public.recover_expired_worker_dispatches(timestamptz,timestamptz,integer,integer) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.recover_expired_worker_dispatches(timestamptz,timestamptz,integer,integer) "
        "FROM PUBLIC, storm_app, storm_worker"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.recover_expired_worker_dispatches(timestamptz,timestamptz,integer,integer) "
        "TO storm_dispatcher"
    )


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    _install_recovery_function(r"""
        CREATE OR REPLACE FUNCTION public.recover_expired_worker_dispatches(
            p_now timestamptz,
            p_processing_cutoff timestamptz,
            p_limit integer,
            p_max_redispatches integer
        )
        RETURNS integer
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            candidate record;
            job_row public.research_jobs%ROWTYPE;
            doc_row public.documents%ROWTYPE;
            event_row public.outbox_events%ROWTYPE;
            new_event_id uuid;
            changed integer := 0;
            row_count integer := 0;
            replacement_payload jsonb;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_now IS NULL OR p_processing_cutoff IS NULL
               OR p_limit NOT BETWEEN 1 AND 1000
               OR p_max_redispatches NOT BETWEEN 0 AND 3 THEN
                RAISE EXCEPTION 'invalid dispatch recovery input' USING ERRCODE = '22023';
            END IF;
            FOR candidate IN
                SELECT id, workspace_id, aggregate_type, event_type, aggregate_id
                  FROM public.outbox_events
                 WHERE aggregate_type = 'research_jobs' AND event_type = 'job.dispatch'
                   AND ((status = 'processing' AND updated_at < p_processing_cutoff)
                    OR (status = 'published' AND capability_expires_at IS NOT NULL
                        AND capability_expires_at <= p_now))
                    OR (aggregate_type = 'documents' AND event_type = 'document.ingest'
                        AND ((status = 'processing' AND updated_at < p_processing_cutoff)
                          OR (status = 'published' AND capability_expires_at IS NOT NULL
                              AND capability_expires_at <= p_now)))
                 ORDER BY updated_at, id LIMIT p_limit
            LOOP
                IF candidate.aggregate_type = 'research_jobs' AND candidate.event_type = 'job.dispatch' THEN
                    PERFORM private_security.set_dispatcher_workspace_context(candidate.workspace_id);
                    SELECT * INTO job_row FROM public.research_jobs
                     WHERE workspace_id = candidate.workspace_id AND id = candidate.aggregate_id
                     FOR UPDATE SKIP LOCKED;
                    IF NOT FOUND OR job_row.status NOT IN ('queued', 'dispatching')
                       OR job_row.celery_task_id IS NOT NULL THEN CONTINUE; END IF;
                    IF EXISTS (
                        SELECT 1 FROM public.research_execution_attempts a
                         WHERE a.workspace_id = job_row.workspace_id
                           AND a.research_job_id = job_row.id AND a.state = 'running'
                    ) THEN CONTINUE; END IF;
                    SELECT * INTO event_row FROM public.outbox_events
                     WHERE id = candidate.id AND workspace_id = candidate.workspace_id
                     FOR UPDATE;
                    IF NOT FOUND OR event_row.superseded_by_event_id IS NOT NULL
                       OR job_row.current_dispatch_event_id IS DISTINCT FROM event_row.id THEN CONTINUE; END IF;
                    IF event_row.status = 'processing' THEN
                        IF event_row.updated_at >= p_processing_cutoff
                           OR (event_row.authorized_task_id IS NOT NULL AND
                               (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                           OR (event_row.authorized_task_id IS NOT NULL AND
                               event_row.authorized_generation IS DISTINCT FROM job_row.attempt_count) THEN
                            CONTINUE;
                        END IF;
                        IF event_row.authorized_task_id IS NULL THEN
                            UPDATE public.outbox_events SET status = 'pending',
                                capability_issued_at = NULL, capability_expires_at = NULL,
                                authorized_generation = NULL, updated_at = p_now
                             WHERE id = event_row.id AND status = 'processing'
                               AND superseded_by_event_id IS NULL;
                            GET DIAGNOSTICS row_count = ROW_COUNT;
                            changed := changed + row_count;
                            CONTINUE;
                        END IF;
                    ELSIF event_row.status = 'published' THEN
                        IF event_row.capability_expires_at IS NULL
                           OR event_row.capability_expires_at > p_now
                           OR event_row.authorized_generation IS DISTINCT FROM job_row.attempt_count THEN CONTINUE; END IF;
                    ELSE
                        CONTINUE;
                    END IF;
                    replacement_payload := event_row.payload;
                    new_event_id := pg_catalog.gen_random_uuid();
                    INSERT INTO public.outbox_events (
                        id, event_type, aggregate_type, aggregate_id, workspace_id, payload,
                        status, retry_count, redispatch_count, created_at, updated_at
                    ) VALUES (
                        new_event_id, event_row.event_type, event_row.aggregate_type,
                        event_row.aggregate_id, event_row.workspace_id, replacement_payload,
                        'pending', 0, event_row.redispatch_count + 1, p_now, p_now
                    );
                    UPDATE public.outbox_events SET status = 'superseded',
                        superseded_by_event_id = new_event_id, updated_at = p_now
                     WHERE id = event_row.id AND superseded_by_event_id IS NULL;
                    IF NOT EXISTS (
                        SELECT 1 FROM public.research_jobs j
                         WHERE j.workspace_id = job_row.workspace_id AND j.id = job_row.id
                           AND j.current_dispatch_event_id = new_event_id
                           AND j.status IN ('queued', 'dispatching')
                           AND j.attempt_count = job_row.attempt_count
                    ) THEN
                        RAISE EXCEPTION 'job dispatch changed during expired capability replacement' USING ERRCODE = '40001';
                    END IF;
                    changed := changed + 1;
                ELSE
                    IF candidate.aggregate_type <> 'documents'
                       OR candidate.event_type <> 'document.ingest' THEN CONTINUE; END IF;
                    PERFORM private_security.set_dispatcher_workspace_context(candidate.workspace_id);
                    -- Canonical lock order: documents before outbox_events.
                    SELECT * INTO doc_row FROM public.documents
                     WHERE workspace_id = candidate.workspace_id AND id = candidate.aggregate_id
                     FOR UPDATE SKIP LOCKED;
                    IF NOT FOUND
                       OR doc_row.deleted_at IS NOT NULL
                       OR doc_row.parsing_status NOT IN ('pending', 'failed')
                       OR doc_row.active_ingestion_event_id IS DISTINCT FROM candidate.id
                       OR doc_row.active_ingestion_claim_id IS NOT NULL
                       OR doc_row.ingestion_retry_count <> 0
                       OR doc_row.pending_ingestion_retry_token_hash IS NOT NULL THEN
                        CONTINUE;
                    END IF;
                    SELECT * INTO event_row FROM public.outbox_events
                     WHERE id = candidate.id AND workspace_id = candidate.workspace_id
                     FOR UPDATE;
                    IF NOT FOUND
                       OR event_row.superseded_by_event_id IS NOT NULL
                       OR event_row.status NOT IN ('processing', 'published')
                       OR (event_row.status = 'published' AND
                           (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                       OR (event_row.status = 'processing' AND event_row.updated_at >= p_processing_cutoff)
                       OR (event_row.authorized_task_id IS NOT NULL AND
                           (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                       OR (event_row.authorized_generation IS NOT NULL AND
                           event_row.authorized_generation IS DISTINCT FROM doc_row.ingestion_generation)
                       OR event_row.redispatch_count >= p_max_redispatches THEN
                        CONTINUE;
                    END IF;
                    IF event_row.status = 'processing' AND event_row.authorized_task_id IS NULL THEN
                        UPDATE public.outbox_events
                           SET status = 'pending',
                               capability_issued_at = NULL,
                               capability_expires_at = NULL,
                               authorized_generation = NULL,
                               updated_at = p_now
                         WHERE id = event_row.id
                           AND status = 'processing'
                           AND superseded_by_event_id IS NULL;
                        GET DIAGNOSTICS row_count = ROW_COUNT;
                        changed := changed + row_count;
                        CONTINUE;
                    END IF;
                    new_event_id := pg_catalog.gen_random_uuid();
                    INSERT INTO public.outbox_events (
                        id, event_type, aggregate_type, aggregate_id, workspace_id, payload,
                        status, retry_count, redispatch_count, created_at, updated_at
                    ) VALUES (
                        new_event_id, event_row.event_type, event_row.aggregate_type,
                        event_row.aggregate_id, event_row.workspace_id, event_row.payload,
                        'pending', 0, event_row.redispatch_count + 1, p_now, p_now
                    );
                    UPDATE public.outbox_events SET status = 'superseded',
                        superseded_by_event_id = new_event_id, updated_at = p_now
                     WHERE id = event_row.id AND superseded_by_event_id IS NULL;
                    changed := changed + 1;
                END IF;
            END LOOP;
            RETURN changed;
        END;
        $function$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    _install_recovery_function(r"""
        CREATE OR REPLACE FUNCTION public.recover_expired_worker_dispatches(
            p_now timestamptz,
            p_processing_cutoff timestamptz,
            p_limit integer,
            p_max_redispatches integer
        )
        RETURNS integer
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            candidate record;
            job_row public.research_jobs%ROWTYPE;
            doc_row public.documents%ROWTYPE;
            event_row public.outbox_events%ROWTYPE;
            new_event_id uuid;
            changed integer := 0;
            row_count integer := 0;
            replacement_payload jsonb;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_now IS NULL OR p_processing_cutoff IS NULL
               OR p_limit NOT BETWEEN 1 AND 1000
               OR p_max_redispatches NOT BETWEEN 0 AND 3 THEN
                RAISE EXCEPTION 'invalid dispatch recovery input' USING ERRCODE = '22023';
            END IF;
            FOR candidate IN
                SELECT id, workspace_id, aggregate_type, event_type, aggregate_id
                  FROM public.outbox_events
                 WHERE aggregate_type = 'research_jobs' AND event_type = 'job.dispatch'
                   AND ((status = 'processing' AND updated_at < p_processing_cutoff)
                    OR (status = 'published' AND capability_expires_at IS NOT NULL
                        AND capability_expires_at <= p_now))
                    OR (aggregate_type = 'documents' AND event_type = 'document.ingest'
                        AND ((status = 'processing' AND updated_at < p_processing_cutoff)
                          OR (status = 'published' AND capability_expires_at IS NOT NULL
                              AND capability_expires_at <= p_now)))
                 ORDER BY updated_at, id LIMIT p_limit
            LOOP
                IF candidate.aggregate_type = 'research_jobs' AND candidate.event_type = 'job.dispatch' THEN
                    PERFORM private_security.set_dispatcher_workspace_context(candidate.workspace_id);
                    SELECT * INTO job_row FROM public.research_jobs
                     WHERE workspace_id = candidate.workspace_id AND id = candidate.aggregate_id
                     FOR UPDATE SKIP LOCKED;
                    IF NOT FOUND OR job_row.status NOT IN ('queued', 'dispatching')
                       OR job_row.celery_task_id IS NOT NULL THEN CONTINUE; END IF;
                    IF EXISTS (
                        SELECT 1 FROM public.research_execution_attempts a
                         WHERE a.workspace_id = job_row.workspace_id
                           AND a.research_job_id = job_row.id AND a.state = 'running'
                    ) THEN CONTINUE; END IF;
                    SELECT * INTO event_row FROM public.outbox_events
                     WHERE id = candidate.id AND workspace_id = candidate.workspace_id
                     FOR UPDATE;
                    IF NOT FOUND OR event_row.superseded_by_event_id IS NOT NULL
                       OR job_row.current_dispatch_event_id IS DISTINCT FROM event_row.id THEN CONTINUE; END IF;
                    IF event_row.status = 'processing' THEN
                        IF event_row.updated_at >= p_processing_cutoff
                           OR event_row.redispatch_count >= p_max_redispatches
                           OR (event_row.authorized_task_id IS NOT NULL AND
                               (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                           OR (event_row.authorized_task_id IS NOT NULL AND
                               event_row.authorized_generation IS DISTINCT FROM job_row.attempt_count) THEN
                            CONTINUE;
                        END IF;
                        IF event_row.authorized_task_id IS NULL THEN
                            UPDATE public.outbox_events SET status = 'pending',
                                capability_issued_at = NULL, capability_expires_at = NULL,
                                authorized_generation = NULL, updated_at = p_now
                             WHERE id = event_row.id AND status = 'processing'
                               AND superseded_by_event_id IS NULL;
                            GET DIAGNOSTICS row_count = ROW_COUNT;
                            changed := changed + row_count;
                            CONTINUE;
                        END IF;
                    ELSIF event_row.status = 'published' THEN
                        IF event_row.capability_expires_at IS NULL
                           OR event_row.capability_expires_at > p_now
                           OR event_row.authorized_generation IS DISTINCT FROM job_row.attempt_count
                           OR event_row.redispatch_count >= p_max_redispatches THEN CONTINUE; END IF;
                    ELSE
                        CONTINUE;
                    END IF;
                    replacement_payload := event_row.payload;
                    new_event_id := pg_catalog.gen_random_uuid();
                    INSERT INTO public.outbox_events (
                        id, event_type, aggregate_type, aggregate_id, workspace_id, payload,
                        status, retry_count, redispatch_count, created_at, updated_at
                    ) VALUES (
                        new_event_id, event_row.event_type, event_row.aggregate_type,
                        event_row.aggregate_id, event_row.workspace_id, replacement_payload,
                        'pending', 0, event_row.redispatch_count + 1, p_now, p_now
                    );
                    UPDATE public.outbox_events SET status = 'superseded',
                        superseded_by_event_id = new_event_id, updated_at = p_now
                     WHERE id = event_row.id AND superseded_by_event_id IS NULL;
                    IF NOT EXISTS (
                        SELECT 1 FROM public.research_jobs j
                         WHERE j.workspace_id = job_row.workspace_id AND j.id = job_row.id
                           AND j.current_dispatch_event_id = new_event_id
                           AND j.status IN ('queued', 'dispatching')
                           AND j.attempt_count = job_row.attempt_count
                    ) THEN
                        RAISE EXCEPTION 'job dispatch changed during expired capability replacement' USING ERRCODE = '40001';
                    END IF;
                    changed := changed + 1;
                ELSE
                    IF candidate.aggregate_type <> 'documents'
                       OR candidate.event_type <> 'document.ingest' THEN CONTINUE; END IF;
                    PERFORM private_security.set_dispatcher_workspace_context(candidate.workspace_id);
                    -- Canonical lock order: documents before outbox_events.
                    SELECT * INTO doc_row FROM public.documents
                     WHERE workspace_id = candidate.workspace_id AND id = candidate.aggregate_id
                     FOR UPDATE SKIP LOCKED;
                    IF NOT FOUND
                       OR doc_row.deleted_at IS NOT NULL
                       OR doc_row.parsing_status NOT IN ('pending', 'failed')
                       OR doc_row.active_ingestion_event_id IS DISTINCT FROM candidate.id
                       OR doc_row.active_ingestion_claim_id IS NOT NULL
                       OR doc_row.ingestion_retry_count <> 0
                       OR doc_row.pending_ingestion_retry_token_hash IS NOT NULL THEN
                        CONTINUE;
                    END IF;
                    SELECT * INTO event_row FROM public.outbox_events
                     WHERE id = candidate.id AND workspace_id = candidate.workspace_id
                     FOR UPDATE;
                    IF NOT FOUND
                       OR event_row.superseded_by_event_id IS NOT NULL
                       OR event_row.status NOT IN ('processing', 'published')
                       OR (event_row.status = 'published' AND
                           (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                       OR (event_row.status = 'processing' AND event_row.updated_at >= p_processing_cutoff)
                       OR (event_row.authorized_task_id IS NOT NULL AND
                           (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                       OR (event_row.authorized_generation IS NOT NULL AND
                           event_row.authorized_generation IS DISTINCT FROM doc_row.ingestion_generation)
                       OR event_row.redispatch_count >= p_max_redispatches THEN
                        CONTINUE;
                    END IF;
                    IF event_row.status = 'processing' AND event_row.authorized_task_id IS NULL THEN
                        UPDATE public.outbox_events
                           SET status = 'pending',
                               capability_issued_at = NULL,
                               capability_expires_at = NULL,
                               authorized_generation = NULL,
                               updated_at = p_now
                         WHERE id = event_row.id
                           AND status = 'processing'
                           AND superseded_by_event_id IS NULL;
                        GET DIAGNOSTICS row_count = ROW_COUNT;
                        changed := changed + row_count;
                        CONTINUE;
                    END IF;
                    new_event_id := pg_catalog.gen_random_uuid();
                    INSERT INTO public.outbox_events (
                        id, event_type, aggregate_type, aggregate_id, workspace_id, payload,
                        status, retry_count, redispatch_count, created_at, updated_at
                    ) VALUES (
                        new_event_id, event_row.event_type, event_row.aggregate_type,
                        event_row.aggregate_id, event_row.workspace_id, event_row.payload,
                        'pending', 0, event_row.redispatch_count + 1, p_now, p_now
                    );
                    UPDATE public.outbox_events SET status = 'superseded',
                        superseded_by_event_id = new_event_id, updated_at = p_now
                     WHERE id = event_row.id AND superseded_by_event_id IS NULL;
                    changed := changed + 1;
                END IF;
            END LOOP;
            RETURN changed;
        END;
        $function$
    """)