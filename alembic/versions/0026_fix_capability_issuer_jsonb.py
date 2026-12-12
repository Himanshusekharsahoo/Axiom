"""Fix json ? text operator mismatch in issue_worker_execution_capability.

Revision ID: 0026_fix_capability_issuer_jsonb
Revises: 0025_fence_worker_documents_to_job_corpus

Migration 0017 injected `IF v_event.payload ? 'checkpoint_restore' THEN` into
`public.issue_worker_execution_capability(uuid, uuid)`. Because `outbox_events.payload`
is typed as PostgreSQL `json` rather than `jsonb`, PostgreSQL rejects `?` with:
  operator does not exist: json ? unknown (SQLSTATE 42883)
for both `document.ingest` and `job.dispatch` outbox events.

This forward migration replaces only `public.issue_worker_execution_capability(uuid, uuid)`
to convert `v_event.payload` to `jsonb` (`v_event.payload::jsonb`) locally within the
function, preserving the table schema, function signature, security attributes,
ownership, ACLs, and authorization semantics.

Downgrade note:
`downgrade()` restores the exact pre-0026 (0022) function body, ownership, and
grants without modifying table data or schema, which reintroduces the `42883`
`json ? unknown` failure if capability issuance executes against `json` payloads.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0026_fix_capability_issuer_jsonb"
down_revision: Union[str, None] = "0025_fence_worker_documents_to_job_corpus"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_POST_0026_ISSUE_CAPABILITY_SQL = r"""
CREATE OR REPLACE FUNCTION public.issue_worker_execution_capability(p_event_id uuid, p_task_id uuid)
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
    v_payload_jsonb jsonb;
    v_restore jsonb;
    v_checkpoint public.research_checkpoints%ROWTYPE;
    v_producing public.research_execution_attempts%ROWTYPE;
    v_checkpoint_id uuid;
    v_producing_attempt_id uuid;
BEGIN
    IF session_user <> 'storm_dispatcher' THEN
        RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
    END IF;
    IF p_event_id IS NULL OR p_task_id IS NULL THEN
        RAISE EXCEPTION 'dispatch event and task identity are required' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO v_event FROM public.outbox_events
     WHERE id = p_event_id AND status = 'processing';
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
        v_payload_jsonb := v_event.payload::jsonb;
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
           AND status IN ('queued', 'dispatching', 'cancel_requested') FOR UPDATE;
        IF NOT FOUND OR v_job.engine_type <> 'native'
           OR v_job.current_dispatch_event_id IS DISTINCT FROM v_event.id
           OR v_event.superseded_by_event_id IS NOT NULL THEN
            RAISE EXCEPTION 'research dispatch is not the current authorized event' USING ERRCODE = '42501';
        END IF;
        SELECT * INTO v_event FROM public.outbox_events
         WHERE id = p_event_id AND workspace_id = v_job.workspace_id
           AND status = 'processing' AND superseded_by_event_id IS NULL FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'research dispatch was superseded before authorization' USING ERRCODE = '42501';
        END IF;
        v_payload_jsonb := v_event.payload::jsonb;
        v_purpose := 'research_job';
        v_origin := CASE
            WHEN v_job.attempt_count > 1
                 AND v_payload_jsonb->>'execution_origin' = 'manual_resume' THEN 'manual_resume'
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
    IF v_payload_jsonb ? 'checkpoint_restore' THEN
        IF v_purpose <> 'research_job'
           OR v_origin NOT IN ('manual_resume', 'automatic_retry')
           OR v_payload_jsonb->>'execution_origin' IS DISTINCT FROM v_origin THEN
            RAISE EXCEPTION 'checkpoint restore intent is not authorized' USING ERRCODE = '42501';
        END IF;
        v_restore := v_payload_jsonb->'checkpoint_restore';
        IF pg_catalog.jsonb_typeof(v_restore) <> 'object'
           OR pg_catalog.jsonb_object_length(v_restore) <> 2
           OR NOT (v_restore ? 'checkpoint_id')
           OR NOT (v_restore ? 'producing_attempt_id')
           OR (v_restore->>'checkpoint_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
           OR (v_restore->>'producing_attempt_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
            RAISE EXCEPTION 'checkpoint restore identity is malformed' USING ERRCODE = '22023';
        END IF;
        v_checkpoint_id := (v_restore->>'checkpoint_id')::uuid;
        v_producing_attempt_id := (v_restore->>'producing_attempt_id')::uuid;
        SELECT * INTO v_checkpoint FROM public.research_checkpoints
         WHERE workspace_id = v_job.workspace_id AND research_job_id = v_job.id
           AND id = v_checkpoint_id;
        SELECT * INTO v_producing FROM public.research_execution_attempts
         WHERE workspace_id = v_job.workspace_id AND research_job_id = v_job.id
           AND id = v_producing_attempt_id;
        IF NOT FOUND OR v_checkpoint.id IS NULL
           OR v_checkpoint.producing_attempt_id <> v_producing_attempt_id
           OR v_checkpoint.engine_type <> 'native'
           OR v_checkpoint.schema_version <> 1
           OR v_checkpoint.pipeline_compatibility_version <> 'native-e2e9-v2'
           OR v_checkpoint.completed_stage NOT IN ('evidence_ready', 'knowledge_ready', 'report_ready')
           OR v_checkpoint.payload_bytes NOT BETWEEN 1 AND 8388608
           OR v_checkpoint.payload_sha256 !~ '^[0-9a-f]{64}$'
           OR v_checkpoint.execution_config_id IS DISTINCT FROM v_cfg.id
           OR v_checkpoint.execution_config_sha256 IS DISTINCT FROM v_cfg.config_sha256
           OR v_producing.id IS NULL
           OR v_producing.state NOT IN ('failed', 'interrupted')
           OR v_producing.fence_generation >= v_job.attempt_count + 1 THEN
            RAISE EXCEPTION 'checkpoint is not compatible with this execution' USING ERRCODE = '22023';
        END IF;
        v_claims := v_claims || pg_catalog.jsonb_build_object(
            'checkpoint_id', v_checkpoint_id,
            'producing_attempt_id', v_producing_attempt_id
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
    UPDATE public.outbox_events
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
    RETURN v_payload_hex || '.' || v_signature;
END;
$function$;
"""

_PRE_0026_ISSUE_CAPABILITY_SQL = r"""
CREATE OR REPLACE FUNCTION public.issue_worker_execution_capability(p_event_id uuid, p_task_id uuid)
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
    v_restore jsonb;
    v_checkpoint public.research_checkpoints%ROWTYPE;
    v_producing public.research_execution_attempts%ROWTYPE;
    v_checkpoint_id uuid;
    v_producing_attempt_id uuid;
BEGIN
    IF session_user <> 'storm_dispatcher' THEN
        RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
    END IF;
    IF p_event_id IS NULL OR p_task_id IS NULL THEN
        RAISE EXCEPTION 'dispatch event and task identity are required' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO v_event FROM public.outbox_events
     WHERE id = p_event_id AND status = 'processing';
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
           AND status IN ('queued', 'dispatching', 'cancel_requested') FOR UPDATE;
        IF NOT FOUND OR v_job.engine_type <> 'native'
           OR v_job.current_dispatch_event_id IS DISTINCT FROM v_event.id
           OR v_event.superseded_by_event_id IS NOT NULL THEN
            RAISE EXCEPTION 'research dispatch is not the current authorized event' USING ERRCODE = '42501';
        END IF;
        SELECT * INTO v_event FROM public.outbox_events
         WHERE id = p_event_id AND workspace_id = v_job.workspace_id
           AND status = 'processing' AND superseded_by_event_id IS NULL FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'research dispatch was superseded before authorization' USING ERRCODE = '42501';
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
    IF v_event.payload ? 'checkpoint_restore' THEN
        IF v_purpose <> 'research_job'
           OR v_origin NOT IN ('manual_resume', 'automatic_retry')
           OR v_event.payload->>'execution_origin' IS DISTINCT FROM v_origin THEN
            RAISE EXCEPTION 'checkpoint restore intent is not authorized' USING ERRCODE = '42501';
        END IF;
        v_restore := v_event.payload->'checkpoint_restore';
        IF pg_catalog.jsonb_typeof(v_restore) <> 'object'
           OR pg_catalog.jsonb_object_length(v_restore) <> 2
           OR NOT (v_restore ? 'checkpoint_id')
           OR NOT (v_restore ? 'producing_attempt_id')
           OR (v_restore->>'checkpoint_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
           OR (v_restore->>'producing_attempt_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
            RAISE EXCEPTION 'checkpoint restore identity is malformed' USING ERRCODE = '22023';
        END IF;
        v_checkpoint_id := (v_restore->>'checkpoint_id')::uuid;
        v_producing_attempt_id := (v_restore->>'producing_attempt_id')::uuid;
        SELECT * INTO v_checkpoint FROM public.research_checkpoints
         WHERE workspace_id = v_job.workspace_id AND research_job_id = v_job.id
           AND id = v_checkpoint_id;
        SELECT * INTO v_producing FROM public.research_execution_attempts
         WHERE workspace_id = v_job.workspace_id AND research_job_id = v_job.id
           AND id = v_producing_attempt_id;
        IF NOT FOUND OR v_checkpoint.id IS NULL
           OR v_checkpoint.producing_attempt_id <> v_producing_attempt_id
           OR v_checkpoint.engine_type <> 'native'
           OR v_checkpoint.schema_version <> 1
           OR v_checkpoint.pipeline_compatibility_version <> 'native-e2e9-v2'
           OR v_checkpoint.completed_stage NOT IN ('evidence_ready', 'knowledge_ready', 'report_ready')
           OR v_checkpoint.payload_bytes NOT BETWEEN 1 AND 8388608
           OR v_checkpoint.payload_sha256 !~ '^[0-9a-f]{64}$'
           OR v_checkpoint.execution_config_id IS DISTINCT FROM v_cfg.id
           OR v_checkpoint.execution_config_sha256 IS DISTINCT FROM v_cfg.config_sha256
           OR v_producing.id IS NULL
           OR v_producing.state NOT IN ('failed', 'interrupted')
           OR v_producing.fence_generation >= v_job.attempt_count + 1 THEN
            RAISE EXCEPTION 'checkpoint is not compatible with this execution' USING ERRCODE = '22023';
        END IF;
        v_claims := v_claims || pg_catalog.jsonb_build_object(
            'checkpoint_id', v_checkpoint_id,
            'producing_attempt_id', v_producing_attempt_id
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
    UPDATE public.outbox_events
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
    RETURN v_payload_hex || '.' || v_signature;
END;
$function$;
"""


def _restore_acl_and_owner() -> None:
    op.execute("ALTER FUNCTION public.issue_worker_execution_capability(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) FROM PUBLIC, storm_app, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) TO storm_dispatcher")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(_POST_0026_ISSUE_CAPABILITY_SQL)
    _restore_acl_and_owner()


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(_PRE_0026_ISSUE_CAPABILITY_SQL)
    _restore_acl_and_owner()
