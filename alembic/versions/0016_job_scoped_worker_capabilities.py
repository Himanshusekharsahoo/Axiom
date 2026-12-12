"""Bind worker database access to a trusted outbox dispatch.

Revision ID: 0016_job_scoped_worker_capabilities
Revises: 0015_secure_worker_checkpoint_writer

This additive migration leaves the API workspace capability functions and the
dispatcher transition functions intact. Worker tickets are signed inside
PostgreSQL with the existing database-held HMAC key; storm_worker never gets
that key or an execution-ticket issuer grant.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0016_job_scoped_worker_capabilities"
down_revision: Union[str, None] = "0015_secure_worker_checkpoint_writer"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE FUNCTION private_security.worker_ticket_claims(p_allow_expired boolean DEFAULT false)
        RETURNS jsonb
        LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_ticket text;
            v_task_id text;
            v_payload_hex text;
            v_signature text;
            v_payload text;
            v_claims jsonb;
            v_key bytea;
            v_derived_key bytea;
            v_expected text;
            v_now bigint;
        BEGIN
            IF session_user <> 'storm_worker' THEN RETURN NULL; END IF;
            v_ticket := pg_catalog.current_setting('app.worker_execution_capability', true);
            v_task_id := pg_catalog.current_setting('app.worker_task_id', true);
            IF v_ticket IS NULL OR v_task_id IS NULL OR v_task_id = ''
               OR pg_catalog.length(v_ticket) > 16384
               OR v_ticket !~ '^[0-9a-f]+\.[0-9a-f]{64}$' THEN RETURN NULL; END IF;
            v_payload_hex := pg_catalog.split_part(v_ticket, '.', 1);
            v_signature := pg_catalog.split_part(v_ticket, '.', 2);
            IF pg_catalog.length(v_payload_hex) < 2 OR pg_catalog.length(v_payload_hex) % 2 <> 0 THEN RETURN NULL; END IF;
            v_payload := pg_catalog.convert_from(pg_catalog.decode(v_payload_hex, 'hex'), 'UTF8');
            v_claims := v_payload::jsonb;
            IF v_claims ->> 'v' <> '1'
               OR v_claims ->> 'aud' <> 'storm_worker'
               OR v_claims ->> 'task_id' <> v_task_id
               OR (v_claims ->> 'workspace_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (v_claims ->> 'project_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (v_claims ->> 'event_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (v_claims ->> 'task_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR v_claims ->> 'key_id' IS NULL
               OR v_claims ->> 'purpose' NOT IN ('research_job', 'document_ingest')
               OR v_claims ->> 'nonce' !~ '^[0-9a-f]{16}$'
               OR v_claims ->> 'key_id' !~ '^[A-Za-z0-9_-]{1,32}$'
               OR (v_claims ->> 'iat') !~ '^[0-9]{10,12}$'
               OR (v_claims ->> 'exp') !~ '^[0-9]{10,12}$' THEN RETURN NULL; END IF;
            IF (v_claims->>'purpose' = 'research_job' AND (
                    (v_claims->>'job_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                    OR (v_claims->>'generation') !~ '^[1-9][0-9]{0,9}$'
                    OR v_claims->>'document_id' IS NOT NULL
                    OR ((v_claims->>'config_id' IS NULL) <> (v_claims->>'config_sha256' IS NULL))
                    OR (v_claims->>'config_sha256' IS NOT NULL AND v_claims->>'config_sha256' !~ '^[0-9a-f]{64}$')
                )) OR (v_claims->>'purpose' = 'document_ingest' AND (
                    (v_claims->>'document_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                    OR v_claims->>'job_id' IS NOT NULL OR v_claims->>'generation' IS NOT NULL
                )) THEN RETURN NULL; END IF;
            v_now := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            IF (v_claims ->> 'iat')::bigint > v_now + 30
               OR (NOT p_allow_expired AND (v_claims ->> 'exp')::bigint < v_now)
               OR (v_claims ->> 'exp')::bigint <= (v_claims ->> 'iat')::bigint THEN RETURN NULL; END IF;
            SELECT secret_key INTO v_key
              FROM private_security.tenant_hmac_secrets
             WHERE key_id = v_claims ->> 'key_id' AND is_active = true AND retired_at IS NULL;
            IF v_key IS NULL THEN RETURN NULL; END IF;
            v_derived_key := public.hmac(
                pg_catalog.convert_to('storm-worker-execution-key:v1', 'UTF8'), v_key, 'sha256'
            );
            v_expected := pg_catalog.encode(
                public.hmac(
                    pg_catalog.convert_to('storm-worker-ticket:v1:' || v_payload_hex, 'UTF8'),
                    v_derived_key, 'sha256'
                ), 'hex'
            );
            IF public.digest(v_signature, 'sha256') <> public.digest(v_expected, 'sha256') THEN RETURN NULL; END IF;
            RETURN v_claims;
        EXCEPTION WHEN OTHERS THEN RETURN NULL;
        END;
        $function$;
    """)
    op.execute("ALTER FUNCTION private_security.worker_ticket_claims(boolean) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.worker_ticket_claims(boolean) FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")

    op.execute("""
        CREATE FUNCTION public.issue_worker_execution_capability(p_event_id uuid, p_task_id uuid)
        RETURNS text
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_event public.outbox_events%ROWTYPE;
            v_job public.research_jobs%ROWTYPE;
            v_doc public.documents%ROWTYPE;
            v_cfg public.research_execution_configs%ROWTYPE;
            v_purpose text;
            v_origin text;
            v_secret bytea;
            v_key_id text;
            v_payload text;
            v_payload_hex text;
            v_key bytea;
            v_signature text;
            v_exp text;
            v_message text;
            v_nonce text;
            v_now bigint;
            v_claims jsonb;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_event_id IS NULL OR p_task_id IS NULL THEN
                RAISE EXCEPTION 'dispatch event and task identity are required' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_event FROM public.outbox_events
             WHERE id = p_event_id AND status = 'processing' FOR SHARE;
            IF NOT FOUND THEN RAISE EXCEPTION 'outbox event is not currently claimed' USING ERRCODE = '42501'; END IF;
            v_now := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            v_nonce := pg_catalog.encode(public.gen_random_bytes(8), 'hex');
            SELECT key_id, secret_key INTO v_key_id, v_secret
              FROM private_security.tenant_hmac_secrets
             WHERE is_active = true AND retired_at IS NULL
             ORDER BY created_at DESC LIMIT 1;
            IF v_secret IS NULL THEN RAISE EXCEPTION 'worker capability issuer is not configured' USING ERRCODE = '55000'; END IF;
            v_exp := (v_now + 300)::text;
            v_key := public.hmac(pg_catalog.convert_to('storm-capability-key:v1', 'UTF8'), v_secret, 'sha256');
            v_message := v_key_id || ':' || v_event.workspace_id::text || ':' || v_exp || ':' || v_nonce;
            v_signature := pg_catalog.encode(public.hmac(pg_catalog.convert_to(v_message, 'UTF8'), v_key, 'sha256'), 'hex');
            PERFORM pg_catalog.set_config('app.current_workspace_id', v_event.workspace_id::text, true);
            PERFORM pg_catalog.set_config('app.workspace_capability_token', v_signature, true);
            PERFORM pg_catalog.set_config('app.workspace_token_expiry', v_exp, true);
            PERFORM pg_catalog.set_config('app.workspace_token_nonce', v_nonce, true);
            PERFORM pg_catalog.set_config('app.workspace_key_id', v_key_id, true);
            IF public.current_authorized_workspace_id() IS DISTINCT FROM v_event.workspace_id THEN
                RAISE EXCEPTION 'outbox workspace authorization rejected' USING ERRCODE = '42501';
            END IF;
            IF v_event.event_type <> 'document.ingest' AND NOT (
                v_event.aggregate_type = 'research_jobs' AND v_event.event_type = 'job.dispatch'
            ) THEN RAISE EXCEPTION 'unsupported worker dispatch type' USING ERRCODE = '22023'; END IF;

            IF v_event.aggregate_type = 'documents' OR v_event.event_type = 'document.ingest' THEN
                SELECT * INTO v_doc FROM public.documents
                 WHERE workspace_id = v_event.workspace_id AND id = v_event.aggregate_id
                   AND deleted_at IS NULL AND parsing_status IN ('pending', 'failed');
                IF NOT FOUND THEN RAISE EXCEPTION 'document is not eligible for dispatch' USING ERRCODE = '42501'; END IF;
                v_purpose := 'document_ingest';
                v_claims := pg_catalog.jsonb_build_object(
                    'v', 1, 'aud', 'storm_worker', 'purpose', v_purpose,
                    'workspace_id', v_doc.workspace_id, 'project_id', v_doc.project_id,
                    'document_id', v_doc.id, 'job_id', NULL, 'event_id', v_event.id,
                    'generation', NULL, 'origin', 'document_ingest', 'task_id', p_task_id,
                    'iat', v_now, 'exp', v_now + 86400, 'nonce', v_nonce
                );
            ELSE
                SELECT * INTO v_job FROM public.research_jobs
                 WHERE workspace_id = v_event.workspace_id AND id = v_event.aggregate_id
                   AND status IN ('queued', 'dispatching', 'cancel_requested');
                IF NOT FOUND OR v_job.engine_type <> 'native' THEN
                    RAISE EXCEPTION 'research job is not eligible for native dispatch' USING ERRCODE = '42501';
                END IF;
                v_purpose := 'research_job';
                v_origin := CASE
                    WHEN v_job.attempt_count > 1
                         AND v_event.payload->>'execution_origin' = 'manual_resume' THEN 'manual_resume'
                    WHEN v_job.attempt_count <= 1 THEN 'initial'
                    ELSE 'automatic_retry'
                END;
                SELECT * INTO v_cfg FROM public.research_execution_configs
                 WHERE workspace_id = v_job.workspace_id AND research_job_id = v_job.id;
                v_claims := pg_catalog.jsonb_build_object(
                    'v', 1, 'aud', 'storm_worker', 'purpose', v_purpose,
                    'workspace_id', v_job.workspace_id, 'project_id', v_job.project_id,
                    'job_id', v_job.id, 'document_id', NULL, 'event_id', v_event.id,
                    'generation', v_job.attempt_count, 'origin', v_origin, 'task_id', p_task_id,
                    'config_id', v_cfg.id, 'config_sha256', v_cfg.config_sha256,
                    'iat', v_now, 'exp', v_now + 86400, 'nonce', v_nonce
                );
            END IF;
            v_claims := v_claims || pg_catalog.jsonb_build_object('key_id', v_key_id);
            v_payload := v_claims::text;
            v_payload_hex := pg_catalog.encode(pg_catalog.convert_to(v_payload, 'UTF8'), 'hex');
            v_key := public.hmac(pg_catalog.convert_to('storm-worker-execution-key:v1', 'UTF8'), v_secret, 'sha256');
            v_signature := pg_catalog.encode(
                public.hmac(pg_catalog.convert_to('storm-worker-ticket:v1:' || v_payload_hex, 'UTF8'), v_key, 'sha256'),
                'hex'
            );
            RETURN v_payload_hex || '.' || v_signature;
        END;
        $function$;
    """)
    op.execute("ALTER FUNCTION public.issue_worker_execution_capability(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) FROM PUBLIC, storm_app, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) TO storm_dispatcher")

    op.execute("""
        CREATE FUNCTION public.worker_execution_scope()
        RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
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
                   AND (c->>'exp')::bigint >= v_now THEN RETURN c; END IF;
                IF j.status IN ('running', 'cancel_requested', 'completed', 'failed', 'cancelled')
                   AND j.attempt_count = (c->>'generation')::integer + 1
                   AND j.celery_task_id = c->>'task_id' THEN RETURN c; END IF;
                RETURN NULL;
            ELSIF c->>'purpose' = 'document_ingest' THEN
                SELECT * INTO d FROM public.documents
                 WHERE workspace_id = (c->>'workspace_id')::uuid
                   AND id = (c->>'document_id')::uuid AND project_id::text = c->>'project_id'
                   AND deleted_at IS NULL AND parsing_status IN ('pending', 'failed', 'processing', 'completed');
                IF FOUND THEN RETURN c; END IF;
            END IF;
            RETURN NULL;
        EXCEPTION WHEN OTHERS THEN RETURN NULL;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.worker_execution_scope() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.worker_execution_scope() FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.worker_execution_scope() TO storm_worker, storm_schema_owner")

    op.execute("""
        CREATE FUNCTION public.worker_job_row_allowed(
            p_workspace_id uuid, p_job_id uuid, p_project_id uuid,
            p_status text, p_generation integer, p_task_id text
        ) RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb;
        BEGIN
            c := public.worker_execution_scope();
            IF c IS NULL OR c->>'purpose' <> 'research_job' THEN RETURN false; END IF;
            IF p_workspace_id::text <> c->>'workspace_id' OR p_job_id::text <> c->>'job_id'
               OR p_project_id::text <> c->>'project_id' THEN RETURN false; END IF;
            IF p_status IN ('queued', 'dispatching', 'failed', 'cancelled', 'cancel_requested')
               AND p_generation = (c->>'generation')::integer THEN RETURN true; END IF;
            RETURN p_status IN ('running', 'cancel_requested', 'completed', 'failed', 'cancelled')
               AND p_generation = (c->>'generation')::integer + 1
               AND p_task_id = c->>'task_id';
        EXCEPTION WHEN OTHERS THEN RETURN false;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.worker_job_row_allowed(uuid,uuid,uuid,text,integer,text) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.worker_job_row_allowed(uuid,uuid,uuid,text,integer,text) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.worker_job_row_allowed(uuid,uuid,uuid,text,integer,text) TO storm_worker, storm_schema_owner")

    op.execute("""
        CREATE FUNCTION public.worker_project_allowed(p_workspace_id uuid, p_project_id uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $$
            SELECT coalesce(
                c->>'workspace_id' = p_workspace_id::text
                AND c->>'project_id' = p_project_id::text
                AND c->>'purpose' IN ('research_job', 'document_ingest'), false
            ) FROM (SELECT public.worker_execution_scope() AS c) s
        $$
    """)
    op.execute("ALTER FUNCTION public.worker_project_allowed(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.worker_project_allowed(uuid,uuid) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.worker_project_allowed(uuid,uuid) TO storm_worker, storm_schema_owner")

    op.execute("""
        CREATE FUNCTION public.worker_document_allowed(p_workspace_id uuid, p_document_id uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $$
            SELECT coalesce(c->>'workspace_id' = p_workspace_id::text AND
                c->>'purpose' = 'document_ingest' AND c->>'document_id' = p_document_id::text, false)
            FROM (SELECT public.worker_execution_scope() AS c) s
        $$
    """)
    op.execute("ALTER FUNCTION public.worker_document_allowed(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.worker_document_allowed(uuid,uuid) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.worker_document_allowed(uuid,uuid) TO storm_worker, storm_schema_owner")

    op.execute("""
        CREATE FUNCTION public.worker_event_allowed(p_workspace_id uuid, p_event_id uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $$
            SELECT coalesce(c->>'workspace_id' = p_workspace_id::text AND c->>'event_id' = p_event_id::text, false)
            FROM (SELECT public.worker_execution_scope() AS c) s
        $$
    """)
    op.execute("ALTER FUNCTION public.worker_event_allowed(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.worker_event_allowed(uuid,uuid) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.worker_event_allowed(uuid,uuid) TO storm_worker, storm_schema_owner")

    op.execute("""
        CREATE FUNCTION public.establish_worker_execution_context(p_capability text, p_task_id text)
        RETURNS text LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            v_ws uuid;
            v_secret bytea;
            v_cap_key bytea;
            v_message text;
            v_exp text;
            v_nonce text;
            v_key_id text;
            v_token text;
            v_job public.research_jobs%ROWTYPE;
            v_doc public.documents%ROWTYPE;
            v_event public.outbox_events%ROWTYPE;
            v_cfg public.research_execution_configs%ROWTYPE;
            v_now bigint;
            v_new_claims jsonb;
            v_payload text;
            v_payload_hex text;
            v_signature text;
            v_worker_key bytea;
            v_return_ticket text;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            IF p_capability IS NULL OR p_task_id IS NULL OR pg_catalog.length(p_capability) > 16384 THEN
                RAISE EXCEPTION 'dispatch authorization required' USING ERRCODE = '42501';
            END IF;
            PERFORM pg_catalog.set_config('app.worker_execution_capability', p_capability, true);
            PERFORM pg_catalog.set_config('app.worker_task_id', p_task_id, true);
            c := private_security.worker_ticket_claims(true);
            IF c IS NULL OR c->>'task_id' <> p_task_id THEN RAISE EXCEPTION 'worker capability rejected' USING ERRCODE = '42501'; END IF;
            v_ws := (c->>'workspace_id')::uuid;
            v_key_id := c->>'key_id';
            SELECT secret_key INTO v_secret FROM private_security.tenant_hmac_secrets
             WHERE key_id = v_key_id AND is_active = true AND retired_at IS NULL;
            IF v_secret IS NULL THEN RAISE EXCEPTION 'worker capability key unavailable' USING ERRCODE = '42501'; END IF;

            -- The trusted database function derives the legacy workspace context;
            -- the worker never receives or computes the workspace signing key.
            v_now := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            v_exp := (v_now + 300)::text;
            v_nonce := pg_catalog.encode(public.gen_random_bytes(8), 'hex');
            v_cap_key := public.hmac(pg_catalog.convert_to('storm-capability-key:v1', 'UTF8'), v_secret, 'sha256');
            v_message := v_key_id || ':' || v_ws::text || ':' || v_exp || ':' || v_nonce;
            v_token := pg_catalog.encode(public.hmac(pg_catalog.convert_to(v_message, 'UTF8'), v_cap_key, 'sha256'), 'hex');
            PERFORM pg_catalog.set_config('app.current_workspace_id', v_ws::text, true);
            PERFORM pg_catalog.set_config('app.workspace_capability_token', v_token, true);
            PERFORM pg_catalog.set_config('app.workspace_token_expiry', v_exp, true);
            PERFORM pg_catalog.set_config('app.workspace_token_nonce', v_nonce, true);
            PERFORM pg_catalog.set_config('app.workspace_key_id', v_key_id, true);
            IF public.current_authorized_workspace_id() IS DISTINCT FROM v_ws THEN
                RAISE EXCEPTION 'workspace authorization rejected' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_event FROM public.outbox_events
             WHERE id = (c->>'event_id')::uuid AND workspace_id = v_ws
               AND status IN ('processing', 'published');
            IF NOT FOUND THEN RAISE EXCEPTION 'dispatch event is no longer valid' USING ERRCODE = '42501'; END IF;
            IF c->>'purpose' = 'research_job' THEN
                SELECT * INTO v_job FROM public.research_jobs
                 WHERE workspace_id = v_ws AND id = (c->>'job_id')::uuid;
                IF NOT FOUND OR v_job.project_id::text <> c->>'project_id'
                   OR v_job.engine_type <> 'native' THEN RAISE EXCEPTION 'job scope rejected' USING ERRCODE = '42501'; END IF;
                IF v_job.status IN ('queued', 'dispatching', 'cancel_requested')
                   AND v_job.attempt_count = (c->>'generation')::integer THEN
                    IF v_job.attempt_count <> (c->>'generation')::integer
                       OR (c->>'exp')::bigint < v_now THEN RAISE EXCEPTION 'pre-claim capability expired or stale' USING ERRCODE = '42501'; END IF;
                ELSIF v_job.status IN ('running', 'cancel_requested') THEN
                    IF v_job.attempt_count <> (c->>'generation')::integer + 1
                       OR v_job.celery_task_id <> p_task_id THEN RAISE EXCEPTION 'worker no longer owns the job' USING ERRCODE = '40001'; END IF;
                ELSE
                    RAISE EXCEPTION 'terminal job execution is not authorized' USING ERRCODE = '42501';
                END IF;
                IF c->>'config_id' IS NOT NULL THEN
                    SELECT * INTO v_cfg FROM public.research_execution_configs
                     WHERE workspace_id = v_ws AND research_job_id = v_job.id
                       AND id = (c->>'config_id')::uuid;
                    IF NOT FOUND OR v_cfg.config_sha256 <> c->>'config_sha256' THEN
                        RAISE EXCEPTION 'execution configuration scope rejected' USING ERRCODE = '42501';
                    END IF;
                END IF;
            ELSIF c->>'purpose' = 'document_ingest' THEN
                SELECT * INTO v_doc FROM public.documents
                 WHERE workspace_id = v_ws AND id = (c->>'document_id')::uuid
                   AND project_id::text = c->>'project_id' AND deleted_at IS NULL;
                IF NOT FOUND OR v_doc.parsing_status NOT IN ('pending', 'failed', 'processing') THEN
                    RAISE EXCEPTION 'document scope rejected' USING ERRCODE = '42501';
                END IF;
            ELSE
                RAISE EXCEPTION 'unsupported worker capability purpose' USING ERRCODE = '42501';
            END IF;

            -- Expired tickets may be renewed only while the exact research task
            -- still owns the active generation. The immutable claims are retained.
            IF (c->>'exp')::bigint < v_now THEN
                IF c->>'purpose' = 'research_job' THEN
                    IF v_job.status NOT IN ('running', 'cancel_requested')
                       OR v_job.celery_task_id <> p_task_id
                       OR v_job.attempt_count <> (c->>'generation')::integer + 1 THEN
                        RAISE EXCEPTION 'expired worker capability cannot be renewed' USING ERRCODE = '42501';
                    END IF;
                ELSIF c->>'purpose' = 'document_ingest' THEN
                    IF v_doc.parsing_status <> 'processing' THEN
                        RAISE EXCEPTION 'expired document capability cannot be renewed' USING ERRCODE = '42501';
                    END IF;
                ELSE
                    RAISE EXCEPTION 'unsupported worker capability renewal' USING ERRCODE = '42501';
                END IF;
                v_new_claims := c || pg_catalog.jsonb_build_object('exp', v_now + 86400);
                v_payload := v_new_claims::text;
                v_payload_hex := pg_catalog.encode(pg_catalog.convert_to(v_payload, 'UTF8'), 'hex');
                v_worker_key := public.hmac(pg_catalog.convert_to('storm-worker-execution-key:v1', 'UTF8'), v_secret, 'sha256');
                v_signature := pg_catalog.encode(public.hmac(
                    pg_catalog.convert_to('storm-worker-ticket:v1:' || v_payload_hex, 'UTF8'), v_worker_key, 'sha256'), 'hex');
                v_return_ticket := v_payload_hex || '.' || v_signature;
                PERFORM pg_catalog.set_config('app.worker_execution_capability', v_return_ticket, true);
                RETURN v_return_ticket;
            END IF;
            RETURN p_capability;
        EXCEPTION WHEN OTHERS THEN
            RAISE;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.establish_worker_execution_context(text,text) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.establish_worker_execution_context(text,text) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.establish_worker_execution_context(text,text) TO storm_worker")

    op.execute("""
        CREATE POLICY documents_execution_owner_select_policy ON public.documents
        FOR SELECT TO storm_schema_owner
        USING (workspace_id = public.current_authorized_workspace_id())
    """)

    # The D2-B SECURITY DEFINER writers execute with schema-owner privileges.
    # These triggers bind their actual inserts/updates to the signed ticket too,
    # so calling a writer with another same-workspace job cannot bypass row RLS.
    op.execute("""
        CREATE FUNCTION private_security.guard_worker_execution_write()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            v_ws uuid;
            v_job_id uuid;
            v_attempt_id uuid;
            v_generation integer;
            v_project uuid;
            v_task text;
            v_job public.research_jobs%ROWTYPE;
            v_attempt public.research_execution_attempts%ROWTYPE;
            v_checkpoint public.research_checkpoints%ROWTYPE;
            v_row jsonb;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
            END IF;
            c := private_security.worker_ticket_claims(false);
            IF c IS NULL OR c->>'purpose' <> 'research_job' THEN
                RAISE EXCEPTION 'job-scoped worker capability required' USING ERRCODE = '42501';
            END IF;
            IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND TG_TABLE_NAME IN ('research_checkpoints', 'research_attempt_checkpoint_sources')) THEN
                RAISE EXCEPTION 'published checkpoint history is immutable' USING ERRCODE = '42501';
            END IF;
            v_row := to_jsonb(NEW);
            v_ws := (v_row->>'workspace_id')::uuid;
            v_job_id := COALESCE((v_row->>'research_job_id')::uuid, (v_row->>'job_id')::uuid);
            IF v_ws::text <> c->>'workspace_id' OR v_job_id::text <> c->>'job_id' THEN
                RAISE EXCEPTION 'worker ticket job scope mismatch' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO v_job FROM public.research_jobs
             WHERE workspace_id = v_ws AND id = v_job_id FOR SHARE;
            IF NOT FOUND OR v_job.project_id::text <> c->>'project_id'
               OR v_job.attempt_count <> (c->>'generation')::integer + 1
               OR v_job.celery_task_id <> c->>'task_id'
               OR v_job.status NOT IN ('running', 'cancel_requested', 'completed', 'failed', 'cancelled') THEN
                RAISE EXCEPTION 'worker execution fence is no longer current' USING ERRCODE = '40001';
            END IF;
            IF TG_TABLE_NAME = 'research_execution_attempts' THEN
                IF (v_row->>'fence_generation')::integer <> v_job.attempt_count THEN
                    RAISE EXCEPTION 'attempt generation mismatch' USING ERRCODE = '40001';
                END IF;
                IF TG_OP = 'INSERT' AND ((v_row->>'origin') <> c->>'origin'
                    OR v_row->>'celery_task_id' IS DISTINCT FROM c->>'task_id') THEN
                    RAISE EXCEPTION 'attempt origin or task identity does not match authorized dispatch' USING ERRCODE = '42501';
                END IF;
                IF TG_OP = 'UPDATE' AND (
                    (to_jsonb(OLD)->>'workspace_id')::uuid <> v_ws
                    OR (to_jsonb(OLD)->>'research_job_id')::uuid <> v_job_id
                    OR (to_jsonb(OLD)->>'fence_generation')::integer <> v_job.attempt_count
                ) THEN RAISE EXCEPTION 'attempt identity is immutable' USING ERRCODE = '42501'; END IF;
            ELSIF TG_TABLE_NAME = 'research_checkpoints' THEN
                IF c->>'config_id' IS NULL OR v_row->>'execution_config_id' <> c->>'config_id'
                   OR v_row->>'execution_config_sha256' <> c->>'config_sha256'
                   OR (v_row->>'producing_attempt_id') IS NULL THEN
                    RAISE EXCEPTION 'checkpoint is not bound to the authorized configuration' USING ERRCODE = '42501';
                END IF;
                SELECT * INTO v_attempt FROM public.research_execution_attempts
                 WHERE workspace_id = v_ws AND research_job_id = v_job_id
                   AND id = (v_row->>'producing_attempt_id')::uuid
                   AND fence_generation = v_job.attempt_count AND state = 'running';
                IF NOT FOUND THEN RAISE EXCEPTION 'checkpoint attempt is not active' USING ERRCODE = '40001'; END IF;
            ELSIF TG_TABLE_NAME = 'research_attempt_checkpoint_sources' THEN
                v_attempt_id := (v_row->>'attempt_id')::uuid;
                SELECT * INTO v_attempt FROM public.research_execution_attempts
                 WHERE workspace_id = v_ws AND research_job_id = v_job_id
                   AND id = v_attempt_id AND fence_generation = v_job.attempt_count AND state = 'running';
                SELECT * INTO v_checkpoint FROM public.research_checkpoints
                 WHERE workspace_id = v_ws AND research_job_id = v_job_id
                   AND id = (v_row->>'checkpoint_id')::uuid;
                IF NOT FOUND OR v_attempt.id IS NULL OR c->>'config_id' IS NULL
                   OR v_checkpoint.execution_config_id::text <> c->>'config_id'
                   OR v_checkpoint.execution_config_sha256 <> c->>'config_sha256' THEN
                    RAISE EXCEPTION 'checkpoint source is outside the authorized execution' USING ERRCODE = '42501';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.guard_worker_execution_write() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.guard_worker_execution_write() FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")
    for table in ("research_execution_attempts", "research_checkpoints", "research_attempt_checkpoint_sources"):
        op.execute(f"""
            CREATE TRIGGER {table}_worker_execution_guard
            BEFORE INSERT OR UPDATE OR DELETE ON public.{table}
            FOR EACH ROW EXECUTE FUNCTION private_security.guard_worker_execution_write()
        """)

    # Replace workspace-wide worker policies with ticket-bound row scopes.
    for table in ("projects", "research_jobs", "outbox_events", "citations", "research_artifacts", "documents", "document_chunks"):
        op.execute(f"DROP POLICY IF EXISTS {table}_worker_workspace_policy ON public.{table}")
    for table in ("research_execution_configs", "research_execution_attempts", "research_checkpoints", "research_attempt_checkpoint_sources"):
        op.execute(f"DROP POLICY IF EXISTS {table}_worker_select_policy ON public.{table}")

    op.execute("""
        CREATE POLICY projects_worker_execution_select_policy ON public.projects
        FOR SELECT TO storm_worker USING (public.worker_project_allowed(workspace_id, id))
    """)
    op.execute("""
        CREATE POLICY research_jobs_worker_execution_policy ON public.research_jobs
        FOR ALL TO storm_worker
        USING (public.worker_job_row_allowed(workspace_id, id, project_id, status, attempt_count, celery_task_id))
        WITH CHECK (public.worker_job_row_allowed(workspace_id, id, project_id, status, attempt_count, celery_task_id))
    """)
    op.execute("""
        CREATE POLICY outbox_events_worker_execution_select_policy ON public.outbox_events
        FOR SELECT TO storm_worker USING (public.worker_event_allowed(workspace_id, id))
    """)
    for table in ("citations", "research_artifacts"):
        op.execute(f"""
            CREATE POLICY {table}_worker_execution_policy ON public.{table}
            FOR ALL TO storm_worker
            USING (public.worker_job_row_allowed(workspace_id, research_job_id,
                (SELECT project_id FROM public.research_jobs j WHERE j.workspace_id = {table}.workspace_id AND j.id = {table}.research_job_id),
                (SELECT status FROM public.research_jobs j WHERE j.workspace_id = {table}.workspace_id AND j.id = {table}.research_job_id),
                (SELECT attempt_count FROM public.research_jobs j WHERE j.workspace_id = {table}.workspace_id AND j.id = {table}.research_job_id),
                (SELECT celery_task_id FROM public.research_jobs j WHERE j.workspace_id = {table}.workspace_id AND j.id = {table}.research_job_id)))
            WITH CHECK (public.worker_project_allowed(workspace_id,
                (SELECT project_id FROM public.research_jobs j WHERE j.workspace_id = {table}.workspace_id AND j.id = {table}.research_job_id))
                AND EXISTS (SELECT 1 FROM public.worker_execution_scope() c WHERE c->>'purpose' = 'research_job' AND c->>'job_id' = {table}.research_job_id::text))
        """)
    op.execute("""
        CREATE POLICY documents_worker_execution_policy ON public.documents
        FOR ALL TO storm_worker
        USING (
            (public.worker_execution_scope()->>'purpose' = 'research_job' AND public.worker_project_allowed(workspace_id, project_id))
            OR public.worker_document_allowed(workspace_id, id)
        )
        WITH CHECK (public.worker_document_allowed(workspace_id, id))
    """)
    op.execute("""
        CREATE POLICY document_chunks_worker_execution_policy ON public.document_chunks
        FOR ALL TO storm_worker
        USING (
            public.worker_document_allowed(workspace_id, document_id)
            OR (public.worker_execution_scope()->>'purpose' = 'research_job' AND EXISTS (
                SELECT 1 FROM public.documents d
                 WHERE d.workspace_id = document_chunks.workspace_id
                   AND d.id = document_chunks.document_id
                   AND public.worker_project_allowed(d.workspace_id, d.project_id)
            ))
        )
        WITH CHECK (public.worker_document_allowed(workspace_id, document_id))
    """)
    for table in ("research_execution_configs", "research_execution_attempts", "research_checkpoints", "research_attempt_checkpoint_sources"):
        op.execute(f"""
            CREATE POLICY {table}_worker_execution_select_policy ON public.{table}
            FOR SELECT TO storm_worker USING (
                workspace_id = public.current_authorized_workspace_id()
                AND EXISTS (SELECT 1 FROM public.worker_execution_scope() c
                    WHERE c->>'purpose' = 'research_job' AND c->>'job_id' = {table}.research_job_id::text)
            )
        """)

    # The dispatcher gets issuance only; no worker capability inspection or checkpoint access.
    op.execute("REVOKE ALL ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) FROM PUBLIC, storm_app, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) TO storm_dispatcher")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Migration 0016 is forward-only: downgrade would restore workspace-wide worker RLS policies. "
        "Use a separately reviewed forward migration to retire job-scoped authorization."
    )
