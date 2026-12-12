"""Bind issued worker tickets to current dispatches and recover only expired tickets.

Revision ID: 0022_finalize_dispatch_authority_and_artifact_publication
Revises: 0021_attempt_scoped_artifact_paths

This additive migration stores non-secret dispatch authorization metadata,
enforces same-generation dispatch identity at the protected worker scope, and
adds bounded expiry-driven replacement. It also tightens the dispatch FK to
include workspace identity. Artifact attempt identity already has a composite
workspace/job/attempt FK in 0021; completed artifact selection is derived from
the unique completed attempt at the job's authoritative generation.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0022_finalize_dispatch_authority_and_artifact_publication"
down_revision: Union[str, None] = "0021_attempt_scoped_artifact_paths"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.add_column("outbox_events", sa.Column("authorized_task_id", sa.Uuid(), nullable=True))
    op.add_column("outbox_events", sa.Column("authorized_generation", sa.Integer(), nullable=True))
    op.add_column("outbox_events", sa.Column("capability_issued_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("outbox_events", sa.Column("capability_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("outbox_events", sa.Column("redispatch_count", sa.Integer(), nullable=False, server_default="0"))
    op.create_check_constraint(
        "ck_outbox_events_dispatch_capability_pair",
        "outbox_events",
        "(authorized_task_id IS NULL AND capability_issued_at IS NULL AND capability_expires_at IS NULL) "
        "OR (authorized_task_id IS NOT NULL AND capability_issued_at IS NOT NULL "
        "AND capability_expires_at > capability_issued_at)",
    )
    op.create_check_constraint(
        "ck_outbox_events_dispatch_generation",
        "outbox_events",
        "authorized_generation IS NULL OR authorized_generation >= 1",
    )
    op.create_check_constraint(
        "ck_outbox_events_redispatch_count",
        "outbox_events",
        "redispatch_count BETWEEN 0 AND 3",
    )

    # Existing single-column FK remains as defense in depth; this composite FK
    # prevents a job from referencing another workspace's otherwise valid event.
    op.create_foreign_key(
        "fk_research_jobs_current_dispatch_ws_event",
        "research_jobs",
        "outbox_events",
        ["workspace_id", "current_dispatch_event_id"],
        ["workspace_id", "id"],
        ondelete="RESTRICT",
    )

    op.execute("ALTER TABLE public.outbox_events OWNER TO storm_schema_owner")
    op.execute("ALTER TABLE public.research_jobs OWNER TO storm_schema_owner")
    op.execute("GRANT SELECT (authorized_task_id, authorized_generation, capability_issued_at, capability_expires_at, redispatch_count, superseded_by_event_id) ON public.outbox_events TO storm_worker, storm_schema_owner")
    op.execute("GRANT UPDATE (current_dispatch_event_id) ON public.research_jobs TO storm_app, storm_schema_owner")
    op.execute("CREATE POLICY outbox_events_supersede_owner_update ON public.outbox_events FOR UPDATE TO storm_schema_owner USING (status IN ('pending', 'processing', 'published')) WITH CHECK (status IN ('pending', 'processing', 'published', 'superseded'))")

    op.execute(r"""
        CREATE FUNCTION private_security.set_dispatcher_workspace_context(p_workspace_id uuid)
        RETURNS void LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp AS $function$
        DECLARE
            k_id text;
            secret bytea;
            now_epoch bigint;
            expiry_epoch bigint;
            nonce_value text;
            derived_key bytea;
            message_value text;
            token_value text;
        BEGIN
            IF session_user <> 'storm_dispatcher' OR p_workspace_id IS NULL THEN
                RAISE EXCEPTION 'dispatcher workspace context is not authorized' USING ERRCODE = '42501';
            END IF;
            SELECT key_id, secret_key INTO k_id, secret
              FROM private_security.tenant_hmac_secrets
             WHERE is_active AND retired_at IS NULL
             ORDER BY created_at DESC LIMIT 1;
            IF secret IS NULL THEN RAISE EXCEPTION 'workspace capability key unavailable' USING ERRCODE = '55000'; END IF;
            now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            expiry_epoch := now_epoch + 300;
            nonce_value := pg_catalog.encode(public.gen_random_bytes(8), 'hex');
            derived_key := public.hmac(pg_catalog.convert_to('storm-capability-key:v1', 'UTF8'), secret, 'sha256');
            message_value := k_id || ':' || p_workspace_id::text || ':' || expiry_epoch::text || ':' || nonce_value;
            token_value := pg_catalog.encode(public.hmac(pg_catalog.convert_to(message_value, 'UTF8'), derived_key, 'sha256'), 'hex');
            PERFORM pg_catalog.set_config('app.current_workspace_id', p_workspace_id::text, true);
            PERFORM pg_catalog.set_config('app.workspace_capability_token', token_value, true);
            PERFORM pg_catalog.set_config('app.workspace_token_expiry', expiry_epoch::text, true);
            PERFORM pg_catalog.set_config('app.workspace_token_nonce', nonce_value, true);
            PERFORM pg_catalog.set_config('app.workspace_key_id', k_id, true);
            IF public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'dispatcher workspace capability rejected' USING ERRCODE = '42501';
            END IF;
        END
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.set_dispatcher_workspace_context(uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.set_dispatcher_workspace_context(uuid) FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION private_security.set_dispatcher_workspace_context(uuid) TO storm_schema_owner")

    # Replace only exact known function fragments. The migration fails closed if
    # the deployed definitions differ from the reviewed 0016/0017 contracts.
    op.execute(r"""
        DO $migration$
        DECLARE
            v_definition text;
            v_old text;
        BEGIN
            v_definition := pg_catalog.pg_get_functiondef(
                'public.issue_worker_execution_capability(uuid,uuid)'::regprocedure
            );
            v_old := $old$WHERE id = p_event_id AND status = 'processing' FOR SHARE;$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'issue_worker_execution_capability source differs from reviewed 0016 contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$WHERE id = p_event_id AND status = 'processing';$new$);
            v_old := $old$WHERE workspace_id = v_event.workspace_id AND id = v_event.aggregate_id
                   AND status IN ('queued', 'dispatching', 'cancel_requested');$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'research dispatch issuer source differs from reviewed 0016 contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$WHERE workspace_id = v_event.workspace_id AND id = v_event.aggregate_id
                   AND status IN ('queued', 'dispatching', 'cancel_requested') FOR UPDATE;$new$);
            v_old := $old$IF NOT FOUND OR v_job.engine_type <> 'native' THEN
                    RAISE EXCEPTION 'research job is not eligible for native dispatch' USING ERRCODE = '42501';
                END IF;$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'research dispatch issuer eligibility source differs from reviewed contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$IF NOT FOUND OR v_job.engine_type <> 'native'
                   OR v_job.current_dispatch_event_id IS DISTINCT FROM v_event.id
                   OR v_event.superseded_by_event_id IS NOT NULL THEN
                    RAISE EXCEPTION 'research dispatch is not the current authorized event' USING ERRCODE = '42501';
                END IF;
                SELECT * INTO v_event FROM public.outbox_events
                 WHERE id = p_event_id AND workspace_id = v_job.workspace_id
                   AND status = 'processing' AND superseded_by_event_id IS NULL FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'research dispatch was superseded before authorization' USING ERRCODE = '42501';
                END IF;$new$);
            v_old := $old$RETURN v_payload_hex || '.' || v_signature;$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'capability return source differs from reviewed contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$UPDATE public.outbox_events
                   SET authorized_task_id = p_task_id,
                       authorized_generation = CASE WHEN v_purpose = 'research_job'
                           THEN (v_claims->>'generation')::integer ELSE NULL END,
                       capability_issued_at = pg_catalog.to_timestamp((v_claims->>'iat')::bigint),
                       capability_expires_at = pg_catalog.to_timestamp((v_claims->>'exp')::bigint),
                       updated_at = pg_catalog.clock_timestamp()
                 WHERE id = p_event_id AND status = 'processing' AND superseded_by_event_id IS NULL;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'dispatch authorization metadata could not be persisted' USING ERRCODE = '40001';
                END IF;
                RETURN v_payload_hex || '.' || v_signature;$new$);
            EXECUTE v_definition;

            v_definition := pg_catalog.pg_get_functiondef('public.worker_execution_scope()'::regprocedure);
            v_old := $old$AND j.attempt_count = (c->>'generation')::integer
                   AND (c->>'exp')::bigint >= v_now THEN RETURN c; END IF;$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'worker_execution_scope preclaim source differs from reviewed 0016 contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$AND j.attempt_count = (c->>'generation')::integer
                   AND j.current_dispatch_event_id = e.id
                   AND e.superseded_by_event_id IS NULL
                   AND e.authorized_task_id::text = c->>'task_id'
                   AND e.authorized_generation = (c->>'generation')::integer
                   AND e.capability_expires_at IS NOT NULL
                   AND pg_catalog.date_part('epoch', e.capability_expires_at)::bigint = (c->>'exp')::bigint
                   AND (c->>'exp')::bigint >= v_now THEN RETURN c; END IF;$new$);
            v_old := $old$IF j.status IN ('running', 'cancel_requested', 'completed', 'failed', 'cancelled')
                   AND j.attempt_count = (c->>'generation')::integer + 1
                   AND j.celery_task_id = c->>'task_id' THEN RETURN c; END IF;$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'worker_execution_scope running source differs from reviewed 0016 contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$IF j.status IN ('running', 'cancel_requested')
                   AND j.attempt_count = (c->>'generation')::integer + 1
                   AND j.celery_task_id = c->>'task_id'
                   AND j.current_dispatch_event_id = e.id
                   AND e.superseded_by_event_id IS NULL
                   AND e.authorized_task_id::text = c->>'task_id'
                   AND e.authorized_generation = (c->>'generation')::integer
                   AND e.capability_expires_at IS NOT NULL
                   AND pg_catalog.date_part('epoch', e.capability_expires_at)::bigint = (c->>'exp')::bigint
                   AND (c->>'exp')::bigint >= v_now THEN RETURN c; END IF;$new$);
            v_old := $old$AND deleted_at IS NULL AND parsing_status IN ('pending', 'failed', 'processing', 'completed');
                IF FOUND THEN RETURN c; END IF;$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'worker_execution_scope document source differs from reviewed 0016 contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$AND deleted_at IS NULL AND parsing_status IN ('pending', 'failed', 'processing', 'completed')
                   AND e.superseded_by_event_id IS NULL
                   AND e.authorized_task_id::text = c->>'task_id'
                   AND e.capability_expires_at IS NOT NULL
                   AND pg_catalog.date_part('epoch', e.capability_expires_at)::bigint = (c->>'exp')::bigint;
                IF FOUND THEN RETURN c; END IF;$new$);
            EXECUTE v_definition;

            v_definition := pg_catalog.pg_get_functiondef(
                'public.establish_worker_execution_context(text,text)'::regprocedure
            );
            v_old := $old$IF v_job.status IN ('queued', 'dispatching', 'cancel_requested')
                   AND v_job.attempt_count = (c->>'generation')::integer THEN
                    IF v_job.attempt_count <> (c->>'generation')::integer
                       OR (c->>'exp')::bigint < v_now THEN RAISE EXCEPTION 'pre-claim capability expired or stale' USING ERRCODE = '42501'; END IF;$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'worker context preclaim source differs from reviewed 0016 contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$IF v_job.status IN ('queued', 'dispatching', 'cancel_requested')
                   AND v_job.attempt_count = (c->>'generation')::integer THEN
                    IF v_job.current_dispatch_event_id IS DISTINCT FROM v_event.id
                       OR v_event.superseded_by_event_id IS NOT NULL
                       OR v_event.authorized_task_id IS DISTINCT FROM p_task_id::uuid
                       OR v_event.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
                       OR v_event.capability_expires_at IS NULL
                       OR pg_catalog.date_part('epoch', v_event.capability_expires_at)::bigint <> (c->>'exp')::bigint
                       OR v_job.attempt_count <> (c->>'generation')::integer
                       OR (c->>'exp')::bigint < v_now THEN
                        RAISE EXCEPTION 'pre-claim capability is expired, superseded, or stale' USING ERRCODE = '42501';
                    END IF;$new$);
            v_old := $old$IF NOT FOUND OR v_doc.parsing_status NOT IN ('pending', 'failed', 'processing') THEN
                    RAISE EXCEPTION 'document scope rejected' USING ERRCODE = '42501';
                END IF;$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'worker context document source differs from reviewed 0016 contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$IF NOT FOUND OR v_doc.parsing_status NOT IN ('pending', 'failed', 'processing')
                   OR v_event.superseded_by_event_id IS NOT NULL
                   OR v_event.authorized_task_id IS DISTINCT FROM p_task_id::uuid
                   OR v_event.capability_expires_at IS NULL
                   OR pg_catalog.date_part('epoch', v_event.capability_expires_at)::bigint <> (c->>'exp')::bigint THEN
                    RAISE EXCEPTION 'document dispatch is expired, superseded, or bound to another task' USING ERRCODE = '42501';
                END IF;$new$);
            v_old := $old$v_new_claims := c || pg_catalog.jsonb_build_object('exp', v_now + 86400);$old$;
            IF pg_catalog.strpos(v_definition, v_old) = 0 THEN
                RAISE EXCEPTION 'worker capability renewal source differs from reviewed 0016 contract';
            END IF;
            v_definition := pg_catalog.replace(v_definition, v_old,
                $new$UPDATE public.outbox_events
                   SET capability_expires_at = pg_catalog.to_timestamp(v_now + 86400),
                       updated_at = pg_catalog.clock_timestamp()
                 WHERE id = v_event.id AND workspace_id = v_ws
                   AND authorized_task_id = p_task_id::uuid
                   AND superseded_by_event_id IS NULL
                   AND status IN ('processing', 'published');
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'worker dispatch identity changed during capability renewal' USING ERRCODE = '40001';
                END IF;
                v_new_claims := c || pg_catalog.jsonb_build_object('exp', v_now + 86400);$new$);
            EXECUTE v_definition;
        END
        $migration$;
    """)

    # Dispatcher-only protected helper. It locks job first, then event, creates
    # a fresh event identity only after the database-issued capability expired.
    op.execute(r"""
        CREATE FUNCTION public.recover_expired_worker_dispatches(
            p_now timestamptz, p_processing_cutoff timestamptz, p_limit integer,
            p_max_redispatches integer
        ) RETURNS integer LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            candidate record;
            job_row public.research_jobs%ROWTYPE;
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
                    -- Document ingest has no research-job generation. It may be
                    -- retried only after expiry and only while the document remains unclaimed.
                    SELECT * INTO event_row FROM public.outbox_events
                     WHERE id = candidate.id AND workspace_id = candidate.workspace_id
                     FOR UPDATE SKIP LOCKED;
                    IF NOT FOUND OR event_row.status NOT IN ('processing', 'published')
                       OR (event_row.status = 'published' AND
                           (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                       OR (event_row.status = 'processing' AND event_row.updated_at >= p_processing_cutoff)
                       OR (event_row.authorized_task_id IS NOT NULL AND
                           (event_row.capability_expires_at IS NULL OR event_row.capability_expires_at > p_now))
                       OR event_row.redispatch_count >= p_max_redispatches THEN CONTINUE; END IF;
                    PERFORM private_security.set_dispatcher_workspace_context(event_row.workspace_id);
                    IF NOT EXISTS (
                        SELECT 1 FROM public.documents d WHERE d.workspace_id = event_row.workspace_id
                          AND d.id = event_row.aggregate_id AND d.deleted_at IS NULL
                          AND d.parsing_status IN ('pending', 'failed')
                    ) THEN CONTINUE; END IF;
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
        END
        $function$;
    """)
    op.execute("ALTER FUNCTION public.recover_expired_worker_dispatches(timestamptz,timestamptz,integer,integer) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.recover_expired_worker_dispatches(timestamptz,timestamptz,integer,integer) FROM PUBLIC, storm_app, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.recover_expired_worker_dispatches(timestamptz,timestamptz,integer,integer) TO storm_dispatcher")

    # Dispatch inserts bind themselves to the job atomically, including the
    # protected 0009 stale-job recovery function and initial/resume submissions.
    op.execute(r"""
        CREATE FUNCTION private_security.bind_inserted_research_dispatch()
        RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp AS $function$
        DECLARE
            old_event_id uuid;
            job_exists boolean;
        BEGIN
            IF NEW.aggregate_type <> 'research_jobs' OR NEW.event_type <> 'job.dispatch' THEN
                RETURN NEW;
            END IF;
            IF session_user NOT IN ('storm_app', 'storm_dispatcher', 'storm_schema_owner') THEN
                RAISE EXCEPTION 'unauthorized dispatch event creator' USING ERRCODE = '42501';
            END IF;
            IF session_user = 'storm_dispatcher' THEN
                PERFORM private_security.set_dispatcher_workspace_context(NEW.workspace_id);
            END IF;
            SELECT current_dispatch_event_id INTO old_event_id
              FROM public.research_jobs
             WHERE workspace_id = NEW.workspace_id AND id = NEW.aggregate_id
               AND status IN ('queued', 'dispatching')
             FOR UPDATE;
            job_exists := FOUND;
            IF NOT job_exists THEN
                RAISE EXCEPTION 'research job is not eligible for dispatch identity binding' USING ERRCODE = '42501';
            END IF;
            UPDATE public.research_jobs
               SET current_dispatch_event_id = NEW.id,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE workspace_id = NEW.workspace_id AND id = NEW.aggregate_id
               AND status IN ('queued', 'dispatching');
            IF old_event_id IS NOT NULL THEN
                UPDATE public.outbox_events
                   SET status = 'superseded', superseded_by_event_id = NEW.id,
                       updated_at = pg_catalog.clock_timestamp()
                 WHERE id = old_event_id AND workspace_id = NEW.workspace_id
                   AND status = 'published' AND superseded_by_event_id IS NULL;
            END IF;
            RETURN NEW;
        END
        $function$;
    """)
    op.execute("ALTER FUNCTION private_security.bind_inserted_research_dispatch() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.bind_inserted_research_dispatch() FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")
    op.execute("CREATE TRIGGER outbox_bind_research_dispatch AFTER INSERT ON public.outbox_events FOR EACH ROW EXECUTE FUNCTION private_security.bind_inserted_research_dispatch()")

    # Recovery may need to attach a newly selected compatible checkpoint to the
    # pending event created by 0009. If authorization was already issued, replace
    # the event identity rather than mutating an authorized payload.
    op.execute(r"""
        CREATE FUNCTION public.prepare_recovery_dispatch(
            p_workspace_id uuid, p_job_id uuid, p_event_id uuid, p_payload jsonb
        ) RETURNS uuid LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp AS $function$
        DECLARE
            j public.research_jobs%ROWTYPE;
            e public.outbox_events%ROWTYPE;
            replacement_id uuid;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_job_id IS NULL OR p_event_id IS NULL
               OR pg_catalog.jsonb_typeof(p_payload) <> 'object' THEN
                RAISE EXCEPTION 'invalid recovery dispatch input' USING ERRCODE = '22023';
            END IF;
            PERFORM private_security.set_dispatcher_workspace_context(p_workspace_id);
            SELECT * INTO j FROM public.research_jobs
             WHERE workspace_id = p_workspace_id AND id = p_job_id
             FOR UPDATE;
            IF NOT FOUND OR j.status NOT IN ('queued', 'dispatching') THEN
                RAISE EXCEPTION 'recovered job is no longer dispatchable' USING ERRCODE = '40001';
            END IF;
            UPDATE public.research_jobs SET current_dispatch_event_id = p_event_id,
                updated_at = pg_catalog.clock_timestamp()
             WHERE workspace_id = p_workspace_id AND id = p_job_id
               AND status IN ('queued', 'dispatching');
            SELECT * INTO e FROM public.outbox_events
             WHERE workspace_id = p_workspace_id AND id = p_event_id
               AND aggregate_type = 'research_jobs' AND aggregate_id = p_job_id
               AND event_type = 'job.dispatch' AND status IN ('pending', 'processing')
               AND superseded_by_event_id IS NULL
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'recovery dispatch is no longer active' USING ERRCODE = '40001'; END IF;
            IF e.status = 'pending' AND e.authorized_task_id IS NULL THEN
                UPDATE public.outbox_events SET payload = p_payload,
                    updated_at = pg_catalog.clock_timestamp()
                 WHERE id = e.id AND status = 'pending' AND authorized_task_id IS NULL;
                RETURN e.id;
            END IF;
            IF e.redispatch_count >= 3 THEN
                RAISE EXCEPTION 'recovery dispatch replacement budget exhausted' USING ERRCODE = '54000';
            END IF;
            replacement_id := pg_catalog.gen_random_uuid();
            UPDATE public.outbox_events SET status = 'superseded', updated_at = pg_catalog.clock_timestamp()
             WHERE id = e.id AND superseded_by_event_id IS NULL;
            INSERT INTO public.outbox_events (
                id, event_type, aggregate_type, aggregate_id, workspace_id, payload,
                status, retry_count, redispatch_count, created_at, updated_at
            ) VALUES (
                replacement_id, e.event_type, e.aggregate_type, e.aggregate_id,
                e.workspace_id, p_payload, 'pending', 0, e.redispatch_count + 1,
                pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp()
            );
            UPDATE public.outbox_events SET superseded_by_event_id = replacement_id
             WHERE id = e.id;
            RETURN replacement_id;
        END
        $function$;
    """)
    op.execute("ALTER FUNCTION public.prepare_recovery_dispatch(uuid,uuid,uuid,jsonb) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.prepare_recovery_dispatch(uuid,uuid,uuid,jsonb) FROM PUBLIC, storm_app, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.prepare_recovery_dispatch(uuid,uuid,uuid,jsonb) TO storm_dispatcher")

    # The actual preclaim transition locks the job and validates event/task/
    # expiry in one protected transaction. This closes the stale-snapshot race
    # between a worker UPDATE and concurrent dispatch supersession.
    op.execute(r"""
        CREATE FUNCTION public.claim_research_job_execution(
            p_workspace_id uuid, p_job_id uuid, p_project_id uuid,
            p_expected_generation integer, p_task_id uuid
        ) RETURNS integer LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            j public.research_jobs%ROWTYPE;
            e public.outbox_events%ROWTYPE;
            now_epoch bigint;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'worker workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            c := private_security.worker_ticket_claims(false);
            IF c IS NULL OR c->>'purpose' <> 'research_job'
               OR c->>'workspace_id' <> p_workspace_id::text
               OR c->>'job_id' <> p_job_id::text
               OR c->>'project_id' <> p_project_id::text
               OR c->>'task_id' <> p_task_id::text
               OR (c->>'generation')::integer <> p_expected_generation THEN
                RAISE EXCEPTION 'worker dispatch claims do not match claim request' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO j FROM public.research_jobs
             WHERE workspace_id = p_workspace_id AND id = p_job_id
             FOR UPDATE;
            IF NOT FOUND OR j.project_id <> p_project_id OR j.engine_type <> 'native'
               OR j.status NOT IN ('queued', 'dispatching')
               OR j.attempt_count <> p_expected_generation
               OR j.current_dispatch_event_id IS DISTINCT FROM (c->>'event_id')::uuid THEN
                RAISE EXCEPTION 'research job is not owned by the current dispatch' USING ERRCODE = '40001';
            END IF;
            SELECT * INTO e FROM public.outbox_events
             WHERE workspace_id = p_workspace_id AND id = j.current_dispatch_event_id
             FOR UPDATE;
            now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            IF NOT FOUND OR e.aggregate_type <> 'research_jobs' OR e.aggregate_id <> j.id
               OR e.event_type <> 'job.dispatch' OR e.status NOT IN ('processing', 'published')
               OR e.superseded_by_event_id IS NOT NULL
               OR e.authorized_task_id IS DISTINCT FROM p_task_id
               OR e.authorized_generation IS DISTINCT FROM p_expected_generation
               OR e.capability_expires_at IS NULL
               OR pg_catalog.date_part('epoch', e.capability_expires_at)::bigint <> (c->>'exp')::bigint
               OR (c->>'exp')::bigint < now_epoch THEN
                RAISE EXCEPTION 'worker dispatch is expired or superseded' USING ERRCODE = '42501';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.research_execution_attempts a
                 WHERE a.workspace_id = p_workspace_id AND a.research_job_id = p_job_id
                   AND a.state = 'running'
            ) THEN
                RAISE EXCEPTION 'research job already has an active execution attempt' USING ERRCODE = '23505';
            END IF;
            UPDATE public.research_jobs SET status = 'running',
                heartbeat_at = pg_catalog.clock_timestamp(),
                attempt_count = attempt_count + 1,
                celery_task_id = p_task_id::text,
                updated_at = pg_catalog.clock_timestamp()
             WHERE workspace_id = p_workspace_id AND id = p_job_id
               AND current_dispatch_event_id = e.id
               AND status IN ('queued', 'dispatching')
               AND attempt_count = p_expected_generation;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'research job claim lost its dispatch fence' USING ERRCODE = '40001';
            END IF;
            RETURN p_expected_generation + 1;
        END
        $function$;
    """)
    op.execute("ALTER FUNCTION public.claim_research_job_execution(uuid,uuid,uuid,integer,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.claim_research_job_execution(uuid,uuid,uuid,integer,uuid) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_research_job_execution(uuid,uuid,uuid,integer,uuid) TO storm_worker")


def downgrade() -> None:
    raise RuntimeError(
        "Migration 0022 is forward-only: dispatch authorization metadata and replacement history "
        "must not be removed after issuance. Use a reviewed forward migration."
    )
