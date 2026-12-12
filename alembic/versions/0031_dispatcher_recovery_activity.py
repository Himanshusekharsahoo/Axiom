"""Record Activity for Dispatcher-owned stale research transitions.

Revision ID: 0031_dispatcher_recovery_activity
Revises: 0030_persistent_workspace_activity

The Dispatcher receives no direct Activity table privileges. Its existing
schema-owner SECURITY DEFINER recovery function writes only the three
transition events that are inseparable from its locked state changes.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0031_dispatcher_recovery_activity"
down_revision: Union[str, None] = "0030_persistent_workspace_activity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # FORCE RLS applies to storm_schema_owner. This policy permits only system
    # research-transition snapshots that match the authoritative post-transition
    # job state and timestamp. storm_dispatcher still has no table privileges.
    op.execute("""
        CREATE POLICY activity_events_recovery_insert_policy
        ON public.activity_events FOR INSERT TO storm_schema_owner
        WITH CHECK (
            category = 'research'
            AND resource_type = 'research_job'
            AND actor_type = 'system'
            AND actor_user_id IS NULL
            AND event_type IN ('research.recovered','research.failed','research.cancelled')
            AND EXISTS (
                SELECT 1
                  FROM public.research_jobs AS job
                 WHERE job.id = activity_events.resource_id
                   AND job.workspace_id = activity_events.workspace_id
                   AND job.updated_at = occurred_at
                   AND (
                       (event_type = 'research.recovered' AND job.status = 'queued')
                       OR (event_type = 'research.failed' AND job.status = 'failed')
                       OR (event_type = 'research.cancelled' AND job.status = 'cancelled')
                   )
            )
            AND (
                (event_type = 'research.failed'
                    AND metadata = '{"failure_code":"timeout"}'::jsonb)
                OR (event_type <> 'research.failed' AND metadata = '{}'::jsonb)
            )
        )
    """)

    # Add a narrow Dispatcher branch to the existing insert validator. It is
    # reachable only inside the schema-owner recovery function: the runtime
    # Dispatcher has no INSERT privilege on activity_events. The transition
    # state, timestamp, actor, event type, and metadata are independently
    # checked here as defense in depth alongside the FORCE-RLS policy.
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.validate_activity_event_insert()
        RETURNS trigger LANGUAGE plpgsql VOLATILE
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            scope jsonb;
            resource_exists boolean := false;
            project_exists boolean := true;
        BEGIN
            IF session_user = 'storm_app' THEN
                IF public.current_authorized_workspace_id() IS DISTINCT FROM NEW.workspace_id THEN
                    RAISE EXCEPTION 'Activity workspace authorization rejected' USING ERRCODE='42501';
                END IF;
                IF NEW.actor_type = 'user' THEN
                    IF NEW.actor_user_id IS NULL OR NOT EXISTS (
                        SELECT 1 FROM public.workspace_members m
                         WHERE m.workspace_id=NEW.workspace_id AND m.user_id=NEW.actor_user_id AND m.is_active
                    ) THEN
                        RAISE EXCEPTION 'Activity user actor is not an active workspace member' USING ERRCODE='42501';
                    END IF;
                ELSIF NEW.actor_type <> 'system' OR NEW.actor_user_id IS NOT NULL THEN
                    RAISE EXCEPTION 'Activity application actor classification rejected' USING ERRCODE='42501';
                END IF;
            ELSIF session_user = 'storm_worker' THEN
                scope := public.worker_execution_scope();
                IF scope IS NULL OR NEW.actor_type <> 'worker'
                   OR scope->>'workspace_id' <> NEW.workspace_id::text
                   OR NOT (
                       (NEW.resource_type='research_job' AND scope->>'purpose'='research_job' AND scope->>'job_id'=NEW.resource_id::text)
                       OR (NEW.resource_type='document' AND scope->>'purpose'='document_ingest' AND scope->>'document_id'=NEW.resource_id::text)
                   )
                   OR NEW.event_type NOT IN (
                       'research.started','research.completed','research.failed','research.cancelled','research.report_generated',
                       'document.processing_started','document.indexed','document.processing_failed'
                   ) THEN
                    RAISE EXCEPTION 'Activity worker capability binding rejected' USING ERRCODE='42501';
                END IF;
                IF NEW.related_project_id IS NOT NULL
                   AND public.worker_project_allowed(NEW.workspace_id, NEW.related_project_id) IS DISTINCT FROM true THEN
                    RAISE EXCEPTION 'Activity related project is outside the worker capability' USING ERRCODE='42501';
                END IF;
            ELSIF session_user = 'storm_dispatcher' THEN
                IF current_user <> 'storm_schema_owner'
                   OR NEW.category <> 'research'
                   OR NEW.resource_type <> 'research_job'
                   OR NEW.actor_type <> 'system'
                   OR NEW.actor_user_id IS NOT NULL
                   OR NEW.related_project_id IS NOT NULL
                   OR NEW.event_type NOT IN ('research.recovered','research.failed','research.cancelled')
                   OR NOT EXISTS (
                       SELECT 1 FROM public.research_jobs AS job
                        WHERE job.id = NEW.resource_id
                          AND job.workspace_id = NEW.workspace_id
                          AND job.updated_at = NEW.occurred_at
                          AND (
                              (NEW.event_type = 'research.recovered' AND job.status = 'queued')
                              OR (NEW.event_type = 'research.failed' AND job.status = 'failed')
                              OR (NEW.event_type = 'research.cancelled' AND job.status = 'cancelled')
                          )
                   ) THEN
                    RAISE EXCEPTION 'Activity dispatcher transition binding rejected' USING ERRCODE='42501';
                END IF;
            ELSE
                RAISE EXCEPTION 'Activity writer role rejected' USING ERRCODE='42501';
            END IF;

            IF session_user = 'storm_app' THEN
                IF NEW.resource_type='workspace' THEN
                    resource_exists := NEW.resource_id=NEW.workspace_id AND EXISTS (
                        SELECT 1 FROM public.workspaces w WHERE w.id=NEW.workspace_id
                    );
                ELSIF NEW.resource_type='project' THEN
                    SELECT EXISTS (SELECT 1 FROM public.projects p WHERE p.id=NEW.resource_id AND p.workspace_id=NEW.workspace_id) INTO resource_exists;
                ELSIF NEW.resource_type='document' THEN
                    SELECT EXISTS (SELECT 1 FROM public.documents d WHERE d.id=NEW.resource_id AND d.workspace_id=NEW.workspace_id) INTO resource_exists;
                ELSIF NEW.resource_type='research_job' THEN
                    SELECT EXISTS (SELECT 1 FROM public.research_jobs j WHERE j.id=NEW.resource_id AND j.workspace_id=NEW.workspace_id) INTO resource_exists;
                END IF;
                IF NOT resource_exists THEN
                    RAISE EXCEPTION 'Activity resource does not belong to the authorized workspace' USING ERRCODE='23503';
                END IF;
                IF NEW.related_project_id IS NOT NULL THEN
                    SELECT EXISTS (SELECT 1 FROM public.projects p WHERE p.id=NEW.related_project_id AND p.workspace_id=NEW.workspace_id) INTO project_exists;
                    IF NOT project_exists THEN
                        RAISE EXCEPTION 'Activity related project does not belong to the authorized workspace' USING ERRCODE='23503';
                    END IF;
                END IF;
            END IF;

            IF octet_length(NEW.metadata::text) > 2048 THEN
                RAISE EXCEPTION 'Activity metadata exceeds its size limit' USING ERRCODE='22001';
            END IF;
            IF NEW.event_type IN ('project.renamed','workspace.renamed') THEN
                IF NEW.metadata - 'previous_name' - 'new_name' <> '{}'::jsonb
                   OR NOT (NEW.metadata ? 'previous_name' AND NEW.metadata ? 'new_name')
                   OR jsonb_typeof(NEW.metadata->'previous_name') IS DISTINCT FROM 'string'
                   OR jsonb_typeof(NEW.metadata->'new_name') IS DISTINCT FROM 'string'
                   OR length(btrim(NEW.metadata->>'previous_name')) NOT BETWEEN 1 AND 255
                   OR length(btrim(NEW.metadata->>'new_name')) NOT BETWEEN 1 AND 255 THEN
                    RAISE EXCEPTION 'Activity rename metadata rejected' USING ERRCODE='22023';
                END IF;
            ELSIF NEW.event_type IN ('research.failed','document.processing_failed') THEN
                IF NEW.metadata - 'failure_code' <> '{}'::jsonb
                   OR NOT (NEW.metadata ? 'failure_code')
                   OR jsonb_typeof(NEW.metadata->'failure_code') IS DISTINCT FROM 'string'
                   OR NEW.metadata->>'failure_code' NOT IN ('validation','provider','timeout','storage','unsupported','other') THEN
                    RAISE EXCEPTION 'Activity failure metadata rejected' USING ERRCODE='22023';
                END IF;
            ELSIF NEW.metadata <> '{}'::jsonb THEN
                RAISE EXCEPTION 'Activity event metadata is not approved for this event type' USING ERRCODE='22023';
            END IF;

            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.validate_activity_event_insert() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.validate_activity_event_insert() "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )

    # This is the existing protected transition function, extended only to
    # insert its matching Activity row after each successful guarded update.
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.recover_stale_research_jobs(
            p_cutoff timestamptz,
            p_completed_at timestamptz,
            p_error text,
            p_max_attempts integer
        ) RETURNS TABLE(
            research_job_id uuid,
            workspace_id uuid,
            resulting_status text,
            resulting_attempt_count integer
        ) LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            v_job record;
            v_max_stored_attempt_count integer;
            v_payload json;
            v_event_type text;
            v_failure_metadata jsonb;
            v_label text;
            v_idempotency_key uuid;
        BEGIN
            IF session_user <> 'storm_dispatcher' OR current_user <> 'storm_schema_owner' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE='42501';
            END IF;
            IF p_cutoff IS NULL OR p_completed_at IS NULL OR p_error IS NULL
               OR p_max_attempts IS NULL OR p_max_attempts NOT BETWEEN 1 AND 20 THEN
                RAISE EXCEPTION 'invalid stale recovery input' USING ERRCODE='22023';
            END IF;
            v_max_stored_attempt_count := p_max_attempts + 1;

            FOR v_job IN
                SELECT job.id, job.workspace_id, job.project_id, job.topic,
                       job.engine_type, job.status, job.attempt_count
                  FROM public.research_jobs AS job
                 WHERE (job.status IN ('running','dispatching')
                        AND COALESCE(job.heartbeat_at, job.updated_at) < p_cutoff)
                    OR (job.status = 'cancel_requested'
                        AND GREATEST(COALESCE(job.heartbeat_at, job.updated_at), job.updated_at) < p_cutoff)
                 ORDER BY job.updated_at ASC, job.id ASC
                 FOR UPDATE SKIP LOCKED
            LOOP
                v_event_type := NULL;
                v_failure_metadata := '{}'::jsonb;
                IF v_job.status = 'cancel_requested' THEN
                    UPDATE public.research_jobs AS target
                       SET status='cancelled', completed_at=p_completed_at,
                           error_message='Job cancelled by user request', heartbeat_at=NULL,
                           updated_at=p_completed_at
                     WHERE target.id=v_job.id AND target.workspace_id=v_job.workspace_id
                       AND target.status='cancel_requested';
                    IF FOUND THEN
                        v_event_type := 'research.cancelled';
                        research_job_id := v_job.id;
                        workspace_id := v_job.workspace_id;
                        resulting_status := 'cancelled';
                        resulting_attempt_count := v_job.attempt_count;
                        v_label := pg_catalog.regexp_replace(pg_catalog.btrim(v_job.topic), '[[:space:]]+', ' ', 'g');
                        IF v_label = '' THEN v_label := NULL;
                        ELSIF pg_catalog.char_length(v_label) > 160 THEN v_label := pg_catalog.left(v_label,159) || '…'; END IF;
                        v_idempotency_key := pg_catalog.md5(v_job.workspace_id::text || ':' || v_job.id::text || ':' || v_job.attempt_count::text || ':' || v_event_type || ':' || pg_catalog.to_char(p_completed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'))::uuid;
                        INSERT INTO public.activity_events (
                            id,workspace_id,category,event_type,schema_version,occurred_at,
                            actor_type,actor_user_id,resource_type,resource_id,related_project_id,
                            resource_label,metadata,idempotency_key
                        ) VALUES (
                            pg_catalog.gen_random_uuid(),v_job.workspace_id,'research',v_event_type,1,
                            p_completed_at,'system',NULL,'research_job',v_job.id,NULL,
                            v_label,'{}'::jsonb,v_idempotency_key
                        );
                        RETURN NEXT;
                    END IF;
                ELSIF v_job.attempt_count < v_max_stored_attempt_count THEN
                    UPDATE public.research_jobs AS target
                       SET status='queued', heartbeat_at=NULL, celery_task_id=NULL,
                           error_message=NULL, updated_at=p_completed_at
                     WHERE target.id=v_job.id AND target.workspace_id=v_job.workspace_id
                       AND target.status IN ('running','dispatching');
                    IF FOUND THEN
                        v_event_type := 'research.recovered';
                        v_label := pg_catalog.regexp_replace(pg_catalog.btrim(v_job.topic), '[[:space:]]+', ' ', 'g');
                        IF v_label = '' THEN v_label := NULL;
                        ELSIF pg_catalog.char_length(v_label) > 160 THEN v_label := pg_catalog.left(v_label,159) || '…'; END IF;
                        v_idempotency_key := pg_catalog.md5(v_job.workspace_id::text || ':' || v_job.id::text || ':' || v_job.attempt_count::text || ':' || v_event_type || ':' || pg_catalog.to_char(p_completed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'))::uuid;
                        INSERT INTO public.activity_events (
                            id,workspace_id,category,event_type,schema_version,occurred_at,
                            actor_type,actor_user_id,resource_type,resource_id,related_project_id,
                            resource_label,metadata,idempotency_key
                        ) VALUES (
                            pg_catalog.gen_random_uuid(),v_job.workspace_id,'research',v_event_type,1,
                            p_completed_at,'system',NULL,'research_job',v_job.id,NULL,
                            v_label,'{}'::jsonb,v_idempotency_key
                        );
                        v_payload := NULL;
                        SELECT oe.payload INTO v_payload
                          FROM public.outbox_events AS oe
                         WHERE oe.workspace_id=v_job.workspace_id
                           AND oe.aggregate_type='research_jobs'
                           AND oe.aggregate_id=v_job.id AND oe.event_type='job.dispatch'
                         ORDER BY oe.created_at DESC, oe.id DESC LIMIT 1;
                        IF v_payload IS NULL THEN
                            v_payload := pg_catalog.json_build_object(
                                'job_id',v_job.id::text,'workspace_id',v_job.workspace_id::text,
                                'project_id',v_job.project_id::text,'topic',v_job.topic,
                                'engine_type',v_job.engine_type,'parameters','{}'::json
                            );
                        END IF;
                        INSERT INTO public.outbox_events (
                            id,event_type,aggregate_type,aggregate_id,workspace_id,payload,
                            status,retry_count,created_at,updated_at
                        )
                        SELECT pg_catalog.gen_random_uuid(),'job.dispatch','research_jobs',
                               v_job.id,v_job.workspace_id,v_payload,'pending',0,
                               p_completed_at,p_completed_at
                         WHERE NOT EXISTS (
                            SELECT 1 FROM public.outbox_events AS active_oe
                             WHERE active_oe.workspace_id=v_job.workspace_id
                               AND active_oe.aggregate_type='research_jobs'
                               AND active_oe.aggregate_id=v_job.id
                               AND active_oe.event_type='job.dispatch'
                               AND active_oe.status IN ('pending','processing')
                         );
                        research_job_id := v_job.id;
                        workspace_id := v_job.workspace_id;
                        resulting_status := 'queued';
                        resulting_attempt_count := v_job.attempt_count;
                        RETURN NEXT;
                    END IF;
                ELSE
                    UPDATE public.research_jobs AS target
                       SET status='failed', completed_at=p_completed_at,
                           error_message=left(p_error,1000), heartbeat_at=NULL,
                           updated_at=p_completed_at
                     WHERE target.id=v_job.id AND target.workspace_id=v_job.workspace_id
                       AND target.status IN ('running','dispatching');
                    IF FOUND THEN
                        v_event_type := 'research.failed';
                        v_failure_metadata := '{"failure_code":"timeout"}'::jsonb;
                        research_job_id := v_job.id;
                        workspace_id := v_job.workspace_id;
                        resulting_status := 'failed';
                        resulting_attempt_count := v_job.attempt_count;
                        v_label := pg_catalog.regexp_replace(pg_catalog.btrim(v_job.topic), '[[:space:]]+', ' ', 'g');
                        IF v_label = '' THEN v_label := NULL;
                        ELSIF pg_catalog.char_length(v_label) > 160 THEN v_label := pg_catalog.left(v_label,159) || '…'; END IF;
                        v_idempotency_key := pg_catalog.md5(v_job.workspace_id::text || ':' || v_job.id::text || ':' || v_job.attempt_count::text || ':' || v_event_type || ':' || pg_catalog.to_char(p_completed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'))::uuid;
                        INSERT INTO public.activity_events (
                            id,workspace_id,category,event_type,schema_version,occurred_at,
                            actor_type,actor_user_id,resource_type,resource_id,related_project_id,
                            resource_label,metadata,idempotency_key
                        ) VALUES (
                            pg_catalog.gen_random_uuid(),v_job.workspace_id,'research',v_event_type,1,
                            p_completed_at,'system',NULL,'research_job',v_job.id,NULL,
                            v_label,v_failure_metadata,v_idempotency_key
                        );
                        RETURN NEXT;
                    END IF;
                END IF;
            END LOOP;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text,integer) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text,integer) "
        "FROM PUBLIC, storm_app, storm_worker"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text,integer) "
        "TO storm_dispatcher"
    )

def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Downgrade 0031 is intentionally blocked: it must not silently replace the "
        "Activity-aware stale transition with the 0030-era recovery function"
    )
