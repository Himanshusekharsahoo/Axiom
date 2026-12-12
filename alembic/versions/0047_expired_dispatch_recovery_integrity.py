"""Make expired dispatch recovery fair, bounded, and RLS-compatible."""

from typing import Sequence, Union

from alembic import op


revision: str = "0047_expired_dispatch_recovery_integrity"
down_revision: Union[str, None] = "0046_research_preclaim_failure_diagnostic"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SIGNATURE = "public.recover_expired_worker_dispatches(timestamptz,timestamptz,integer,integer)"
_PUBLISH_SIGNATURE = "public.mark_outbox_published(uuid,timestamptz)"


def _install_recovery_function(definition: str) -> None:
    op.execute(definition)
    op.execute(f"ALTER FUNCTION {_SIGNATURE} OWNER TO storm_schema_owner")
    op.execute(f"REVOKE ALL ON FUNCTION {_SIGNATURE} FROM PUBLIC, storm_app, storm_worker")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SIGNATURE} TO storm_dispatcher")


def _install_publish_function(definition: str) -> None:
    op.execute(definition)
    op.execute(f"ALTER FUNCTION {_PUBLISH_SIGNATURE} OWNER TO storm_schema_owner")
    op.execute(f"REVOKE ALL ON FUNCTION {_PUBLISH_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_PUBLISH_SIGNATURE} TO storm_dispatcher")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # The single cursor advances through bounded pages so permanently ineligible
    # historical events cannot occupy every invocation's first batch forever.
    op.execute("""
        CREATE TABLE private_security.dispatch_recovery_cursor (
            cursor_name text PRIMARY KEY CHECK (cursor_name = 'expired_worker_dispatches'),
            cursor_updated_at timestamptz,
            cursor_event_id uuid,
            scan_ceiling_updated_at timestamptz,
            scan_ceiling_event_id uuid,
            CHECK ((cursor_updated_at IS NULL) = (cursor_event_id IS NULL)),
            CHECK ((scan_ceiling_updated_at IS NULL) = (scan_ceiling_event_id IS NULL))
        )
    """)
    op.execute("ALTER TABLE private_security.dispatch_recovery_cursor OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON TABLE private_security.dispatch_recovery_cursor FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("INSERT INTO private_security.dispatch_recovery_cursor (cursor_name) VALUES ('expired_worker_dispatches')")

    op.execute("""
        CREATE POLICY outbox_events_superseded_dispatch_owner_select_policy
        ON public.outbox_events FOR SELECT TO storm_schema_owner
        USING (
            status = 'superseded'
            AND superseded_by_event_id IS NOT NULL
            AND workspace_id = public.current_authorized_workspace_id()
            AND (
                (aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                OR (aggregate_type = 'documents' AND event_type = 'document.ingest')
            )
        )
    """)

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
            candidate_changed integer := 0;
            row_count integer := 0;
            scanned integer := 0;
            scan_pass integer := 0;
            candidate_failure_count integer := 0;
            diagnostic_write_count integer := 0;
            diagnostic_row_count integer := 0;
            candidate_failure_sqlstate text;
            candidate_failure_message text;
            last_diagnostic_sqlstate text;
            replacement_payload jsonb;
            scan_updated_at timestamptz;
            scan_event_id uuid;
            v_scan_ceiling_updated_at timestamptz;
            v_scan_ceiling_event_id uuid;
            last_scanned_at timestamptz;
            last_scanned_id uuid;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_now IS NULL OR p_processing_cutoff IS NULL
               OR p_limit NOT BETWEEN 1 AND 1000
               OR p_max_redispatches NOT BETWEEN 0 AND 3 THEN
                RAISE EXCEPTION 'invalid dispatch recovery input' USING ERRCODE = '22023';
            END IF;

            SELECT cursor_updated_at, cursor_event_id,
                   scan_ceiling_updated_at, scan_ceiling_event_id
              INTO scan_updated_at, scan_event_id,
                   v_scan_ceiling_updated_at, v_scan_ceiling_event_id
              FROM private_security.dispatch_recovery_cursor
             WHERE cursor_name = 'expired_worker_dispatches'
             FOR UPDATE SKIP LOCKED;
            IF NOT FOUND THEN
                RETURN 0;
            END IF;

            IF v_scan_ceiling_updated_at IS NULL THEN
                SELECT updated_at, id
                  INTO v_scan_ceiling_updated_at, v_scan_ceiling_event_id
                  FROM public.outbox_events
                 WHERE ((aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                     OR (aggregate_type = 'documents' AND event_type = 'document.ingest'))
                   AND ((status = 'processing' AND updated_at < p_processing_cutoff)
                     OR (status = 'published' AND capability_expires_at IS NOT NULL
                         AND capability_expires_at <= p_now))
                 ORDER BY updated_at DESC, id DESC
                 LIMIT 1;
            END IF;

            -- One bounded page is examined per invocation. If the cursor has
            -- reached the end, wrap once and examine the first page.
            LOOP
                scanned := 0;
                last_scanned_at := NULL;
                last_scanned_id := NULL;
                FOR candidate IN
                    SELECT id, workspace_id, aggregate_type, event_type, aggregate_id, updated_at
                      FROM public.outbox_events
                     WHERE (
                         (aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                         OR (aggregate_type = 'documents' AND event_type = 'document.ingest')
                     )
                       AND (
                           (status = 'processing' AND updated_at < p_processing_cutoff)
                           OR (status = 'published' AND capability_expires_at IS NOT NULL
                               AND capability_expires_at <= p_now)
                       )
                       AND (
                           scan_updated_at IS NULL
                           OR (updated_at, id) > (scan_updated_at, scan_event_id)
                       )
                       AND (
                           v_scan_ceiling_updated_at IS NULL
                           OR (updated_at, id) <= (v_scan_ceiling_updated_at, v_scan_ceiling_event_id)
                       )
                     ORDER BY updated_at, id
                     LIMIT p_limit
                LOOP
                    scanned := scanned + 1;
                    last_scanned_at := candidate.updated_at;
                    last_scanned_id := candidate.id;
                    candidate_changed := 0;

                    -- Establish the signed workspace context outside the
                    -- candidate subtransaction so authorization failures are
                    -- systemic and cannot be mistaken for candidate failures.
                    PERFORM private_security.set_dispatcher_workspace_context(candidate.workspace_id);

                    -- All candidate mutations (including trigger side effects)
                    -- roll back together if a row-specific integrity constraint
                    -- rejects this candidate. The cursor key above remains in
                    -- the outer transaction and can still advance.
                    <<candidate_work>>
                    BEGIN

                    IF candidate.aggregate_type = 'research_jobs' AND candidate.event_type = 'job.dispatch' THEN
                        SELECT * INTO job_row FROM public.research_jobs
                         WHERE workspace_id = candidate.workspace_id AND id = candidate.aggregate_id
                         FOR UPDATE SKIP LOCKED;
                        IF NOT FOUND OR job_row.status NOT IN ('queued', 'dispatching')
                           OR job_row.celery_task_id IS NOT NULL THEN EXIT candidate_work; END IF;
                        IF EXISTS (
                            SELECT 1 FROM public.research_execution_attempts a
                             WHERE a.workspace_id = job_row.workspace_id
                               AND a.research_job_id = job_row.id AND a.state = 'running'
                        ) THEN EXIT candidate_work; END IF;
                        SELECT * INTO event_row FROM public.outbox_events
                         WHERE id = candidate.id AND workspace_id = candidate.workspace_id
                         FOR UPDATE;
                        IF NOT FOUND OR event_row.superseded_by_event_id IS NOT NULL
                           OR job_row.current_dispatch_event_id IS DISTINCT FROM event_row.id THEN EXIT candidate_work; END IF;
                        IF event_row.status = 'processing' THEN
                            IF event_row.updated_at >= p_processing_cutoff
                               OR (event_row.authorized_task_id IS NOT NULL AND
                                   (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                               OR (event_row.authorized_task_id IS NOT NULL AND
                                   event_row.authorized_generation IS DISTINCT FROM job_row.attempt_count) THEN
                                EXIT candidate_work;
                            END IF;
                            IF event_row.authorized_task_id IS NULL THEN
                                UPDATE public.outbox_events SET status = 'pending',
                                    capability_issued_at = NULL, capability_expires_at = NULL,
                                    authorized_generation = NULL, updated_at = p_now
                                 WHERE id = event_row.id AND status = 'processing'
                                   AND superseded_by_event_id IS NULL;
                                GET DIAGNOSTICS row_count = ROW_COUNT;
                                candidate_changed := row_count;
                                EXIT candidate_work;
                            END IF;
                            IF event_row.redispatch_count >= p_max_redispatches THEN
                                EXIT candidate_work;
                            END IF;
                        ELSIF event_row.status = 'published' THEN
                            IF event_row.capability_expires_at IS NULL
                               OR event_row.capability_expires_at > p_now
                               OR event_row.authorized_generation IS DISTINCT FROM job_row.attempt_count THEN EXIT candidate_work; END IF;
                            IF event_row.redispatch_count >= p_max_redispatches THEN
                                IF event_row.last_error IS NULL THEN
                                    UPDATE public.outbox_events
                                       SET last_error = 'research_dispatch_recovery_exhausted'
                                     WHERE id = event_row.id AND last_error IS NULL;
                                END IF;
                                EXIT candidate_work;
                            END IF;
                        ELSE
                            EXIT candidate_work;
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
                        candidate_changed := 1;
                    ELSE
                        IF candidate.aggregate_type <> 'documents'
                           OR candidate.event_type <> 'document.ingest' THEN EXIT candidate_work; END IF;
                        -- Preserve canonical document-before-outbox lock ordering.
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
                            EXIT candidate_work;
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
                               event_row.authorized_generation IS DISTINCT FROM doc_row.ingestion_generation) THEN
                            EXIT candidate_work;
                        END IF;
                        IF event_row.redispatch_count >= p_max_redispatches THEN
                            EXIT candidate_work;
                        END IF;
                        IF event_row.status = 'processing' AND event_row.authorized_task_id IS NULL THEN
                            UPDATE public.outbox_events
                               SET status = 'pending', capability_issued_at = NULL,
                                   capability_expires_at = NULL, authorized_generation = NULL,
                                   updated_at = p_now
                             WHERE id = event_row.id AND status = 'processing'
                               AND superseded_by_event_id IS NULL;
                            GET DIAGNOSTICS row_count = ROW_COUNT;
                            candidate_changed := row_count;
                            EXIT candidate_work;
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
                        candidate_changed := 1;
                    END IF;
                    EXCEPTION
                        -- 42501 is isolated only after dispatcher identity and
                        -- workspace context were established outside this block,
                        -- and only for PostgreSQL's row-level policy rejection.
                        -- Integrity failures are restricted to row-level codes.
                        WHEN SQLSTATE '42501' OR SQLSTATE '23502' OR SQLSTATE '23503'
                          OR SQLSTATE '23505' OR SQLSTATE '23514' THEN
                            GET STACKED DIAGNOSTICS candidate_failure_sqlstate = RETURNED_SQLSTATE;
                            IF candidate_failure_sqlstate = '42501' THEN
                                GET STACKED DIAGNOSTICS candidate_failure_message = MESSAGE_TEXT;
                                IF candidate_failure_message NOT LIKE
                                   'new row violates row-level security policy for table %' THEN
                                    RAISE;
                                END IF;
                            END IF;
                            candidate_changed := 0;
                            candidate_failure_count := candidate_failure_count + 1;
                            -- Keep only a fixed marker and SQLSTATE; never store
                            -- exception text, task payloads, or query parameters.
                            -- Existing R-02B/pre-claim evidence is preserved.
                            UPDATE public.outbox_events
                               SET last_error = 'dispatch_recovery_candidate_failed:' || candidate_failure_sqlstate
                             WHERE id = candidate.id
                               AND workspace_id = candidate.workspace_id
                               AND last_error IS NULL;
                            GET DIAGNOSTICS diagnostic_row_count = ROW_COUNT;
                            diagnostic_write_count := diagnostic_write_count + diagnostic_row_count;
                            IF diagnostic_row_count > 0 THEN
                                last_diagnostic_sqlstate := candidate_failure_sqlstate;
                            END IF;
                    END candidate_work;
                    changed := changed + candidate_changed;
                END LOOP;

                IF scanned > 0 THEN
                    EXIT;
                ELSIF scan_pass = 0 THEN
                    scan_updated_at := NULL;
                    scan_event_id := NULL;
                    v_scan_ceiling_updated_at := NULL;
                    v_scan_ceiling_event_id := NULL;
                    SELECT updated_at, id
                      INTO v_scan_ceiling_updated_at, v_scan_ceiling_event_id
                      FROM public.outbox_events
                     WHERE ((aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                         OR (aggregate_type = 'documents' AND event_type = 'document.ingest'))
                       AND ((status = 'processing' AND updated_at < p_processing_cutoff)
                         OR (status = 'published' AND capability_expires_at IS NOT NULL
                             AND capability_expires_at <= p_now))
                     ORDER BY updated_at DESC, id DESC
                     LIMIT 1;
                    scan_pass := 1;
                ELSE
                    EXIT;
                END IF;
            END LOOP;

            UPDATE private_security.dispatch_recovery_cursor
               SET cursor_updated_at = last_scanned_at,
                   cursor_event_id = last_scanned_id,
                   scan_ceiling_updated_at = v_scan_ceiling_updated_at,
                   scan_ceiling_event_id = v_scan_ceiling_event_id
             WHERE cursor_name = 'expired_worker_dispatches';
            IF diagnostic_write_count > 0 THEN
                RAISE WARNING 'expired dispatch recovery isolated % candidate failure(s), recorded % diagnostic marker(s) (sqlstate=%)',
                    candidate_failure_count, diagnostic_write_count, last_diagnostic_sqlstate;
            END IF;
            RETURN changed;
        END;
        $function$
    """)

    # Keep only the existing validated R-02B worker diagnostic and the exact
    # bounded recovery-failure marker across processing-to-published. All
    # ordinary dispatcher errors continue to be cleared as in revision 0046.
    _install_publish_function(r"""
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
                        AND last_error ~ '^preclaim_diagnostic stage=(required_task_metadata_validation|execution_capability_binding|worker_configuration_validation|worker_resource_initialization|worker_context_establishment|research_job_lookup_and_current_dispatch_validation|research_job_lookup_and_configuration_validation|execution_admission|execution_attempt_and_claim_transition|precommit_corpus_configuration_and_attempt_validation|execution_attempt_establishment|claim_transaction_commit) failure_class=(authorization_rejected|database_connection_failure|database_integrity_rejected|database_transaction_conflict|worker_execution_failure)'
                       THEN last_error
                       WHEN last_error ~ '^dispatch_recovery_candidate_failed:(42501|23502|23503|23505|23514)$'
                        AND ((aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                          OR (aggregate_type = 'documents' AND event_type = 'document.ingest'))
                       THEN last_error
                       ELSE NULL
                   END,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = p_event_id AND status = 'processing';

            GET DIAGNOSTICS changed = ROW_COUNT;
            RETURN changed = 1;
        END;
        $function$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Restore the exact effective 0043 function body (its upgrade definition).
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
                           SET status = 'pending', capability_issued_at = NULL,
                               capability_expires_at = NULL, authorized_generation = NULL,
                               updated_at = p_now
                         WHERE id = event_row.id AND status = 'processing'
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

    # Restore the exact effective 0046 publication contract.
    _install_publish_function(r"""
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
                        AND last_error ~ '^preclaim_diagnostic stage=(required_task_metadata_validation|execution_capability_binding|worker_configuration_validation|worker_resource_initialization|worker_context_establishment|research_job_lookup_and_current_dispatch_validation|research_job_lookup_and_configuration_validation|execution_admission|execution_attempt_and_claim_transition|precommit_corpus_configuration_and_attempt_validation|execution_attempt_establishment|claim_transaction_commit) failure_class=(authorization_rejected|database_connection_failure|database_integrity_rejected|database_transaction_conflict|worker_execution_failure)'
                       THEN last_error
                       ELSE NULL
                   END,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = p_event_id AND status = 'processing';

            GET DIAGNOSTICS changed = ROW_COUNT;
            RETURN changed = 1;
        END;
        $function$
    """)

    op.execute("DROP POLICY outbox_events_superseded_dispatch_owner_select_policy ON public.outbox_events")
    op.execute("DROP TABLE private_security.dispatch_recovery_cursor")
