"""Add durable document cleanup obligations and cleanup-scoped worker authorization.

This migration is intentionally dormant with respect to document deletion: it adds
the persistence and authorization contract only. No existing document is queued.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0027_durable_document_cleanup_foundation"
down_revision: Union[str, None] = "0026_fix_capability_issuer_jsonb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.create_table(
        "document_cleanup_operations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("file_type", sa.String(16), nullable=False),
        sa.Column("storage_key", sa.String(1024), nullable=False),
        sa.Column("sha256_checksum", sa.String(64), nullable=False),
        sa.Column("outbox_event_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="5", nullable=False),
        sa.Column("claim_task_id", sa.Uuid(), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_after", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("failure_code", sa.String(40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_document_cleanup_operations"),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"],
            name="fk_document_cleanup_workspace", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "outbox_event_id"], ["outbox_events.workspace_id", "outbox_events.id"],
            name="fk_document_cleanup_outbox_event", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_document_cleanup_ws_id"),
        sa.UniqueConstraint("workspace_id", "document_id", name="uq_document_cleanup_ws_document"),
        sa.UniqueConstraint("workspace_id", "outbox_event_id", name="uq_document_cleanup_ws_event"),
        sa.CheckConstraint("file_type ~ '^[a-z0-9]{1,16}$'", name="ck_document_cleanup_file_type"),
        sa.CheckConstraint(
            "storage_key = 'documents/' || workspace_id::text || '/' || project_id::text || '/' || document_id::text || '.' || file_type",
            name="ck_document_cleanup_canonical_storage_key",
        ),
        sa.CheckConstraint("sha256_checksum ~ '^[0-9a-f]{64}$'", name="ck_document_cleanup_checksum"),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'retryable', 'completed', 'exhausted')",
            name="ck_document_cleanup_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 AND attempt_count <= max_attempts",
            name="ck_document_cleanup_attempts",
        ),
        sa.CheckConstraint(
            "(status = 'processing' AND claim_task_id IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'processing' AND claim_task_id IS NULL AND claim_expires_at IS NULL)",
            name="ck_document_cleanup_claim",
        ),
        sa.CheckConstraint(
            "(status = 'completed' AND completed_at IS NOT NULL) "
            "OR (status <> 'completed' AND completed_at IS NULL)",
            name="ck_document_cleanup_completion",
        ),
        sa.CheckConstraint(
            "failure_code IS NULL OR failure_code IN "
            "('permission_denied', 'temporary_io', 'unsafe_target', 'identity_mismatch', 'other')",
            name="ck_document_cleanup_failure_code",
        ),
        sa.CheckConstraint(
            "(status IN ('retryable', 'exhausted') AND failure_code IS NOT NULL) "
            "OR (status NOT IN ('retryable', 'exhausted') AND failure_code IS NULL)",
            name="ck_document_cleanup_failure_state",
        ),
    )
    op.create_index(
        "ix_document_cleanup_due",
        "document_cleanup_operations",
        ["status", "retry_after", "created_at"],
    )
    op.execute("ALTER TABLE public.document_cleanup_operations OWNER TO storm_schema_owner")
    op.execute("ALTER TABLE public.document_cleanup_operations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.document_cleanup_operations FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY document_cleanup_owner_workspace_policy
        ON public.document_cleanup_operations FOR ALL TO storm_schema_owner
        USING (workspace_id = public.current_authorized_workspace_id())
        WITH CHECK (workspace_id = public.current_authorized_workspace_id())
    """)
    op.execute("REVOKE ALL PRIVILEGES ON public.document_cleanup_operations FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")

    # Preserve the existing job-dispatch insert policy and add only the exact,
    # operation-bound cleanup event shape needed by the future A3 transaction.
    op.execute("DROP POLICY IF EXISTS outbox_events_owner_insert_policy ON public.outbox_events")
    op.execute("""
        CREATE POLICY outbox_events_owner_insert_policy ON public.outbox_events
        FOR INSERT TO storm_schema_owner WITH CHECK (
            status = 'pending' AND (
                (aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                OR (
                    aggregate_type = 'document_cleanup_operations'
                    AND event_type = 'document.cleanup'
                    AND workspace_id = public.current_authorized_workspace_id()
                    AND payload::jsonb->>'cleanup_operation_id' = aggregate_id::text
                    AND payload::jsonb->>'workspace_id' = workspace_id::text
                )
            )
        )
    """)

    op.execute("""
        CREATE FUNCTION private_security.document_cleanup_ticket_claims(p_allow_expired boolean DEFAULT false)
        RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            ticket text; task_id text; payload_hex text; signature text; payload text;
            claims jsonb; secret bytea; derived_key bytea; expected text; now_epoch bigint;
        BEGIN
            IF session_user <> 'storm_worker' THEN RETURN NULL; END IF;
            ticket := pg_catalog.current_setting('app.worker_execution_capability', true);
            task_id := pg_catalog.current_setting('app.worker_task_id', true);
            IF ticket IS NULL OR task_id IS NULL OR task_id = '' OR pg_catalog.length(ticket) > 16384
               OR ticket !~ '^[0-9a-f]+\.[0-9a-f]{64}$' THEN RETURN NULL; END IF;
            payload_hex := pg_catalog.split_part(ticket, '.', 1);
            signature := pg_catalog.split_part(ticket, '.', 2);
            IF pg_catalog.length(payload_hex) < 2 OR pg_catalog.length(payload_hex) % 2 <> 0 THEN RETURN NULL; END IF;
            payload := pg_catalog.convert_from(pg_catalog.decode(payload_hex, 'hex'), 'UTF8');
            claims := payload::jsonb;
            IF claims->>'v' <> '1' OR claims->>'aud' <> 'storm_worker'
               OR claims->>'purpose' <> 'document_cleanup' OR claims->>'task_id' <> task_id
               OR claims->>'origin' <> 'document_cleanup'
               OR claims->>'job_id' IS NOT NULL OR claims->>'generation' IS NOT NULL
               OR claims->>'config_id' IS NOT NULL OR claims->>'config_sha256' IS NOT NULL
               OR (claims->>'workspace_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'project_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'document_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'cleanup_operation_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'event_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR claims->>'task_id' !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR claims->>'nonce' !~ '^[0-9a-f]{16}$'
               OR claims->>'key_id' !~ '^[A-Za-z0-9_-]{1,32}$'
               OR claims->>'iat' !~ '^[0-9]{10,12}$' OR claims->>'exp' !~ '^[0-9]{10,12}$' THEN RETURN NULL; END IF;
            now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            IF (claims->>'iat')::bigint > now_epoch + 30
               OR (NOT p_allow_expired AND (claims->>'exp')::bigint < now_epoch)
               OR (claims->>'exp')::bigint <= (claims->>'iat')::bigint THEN RETURN NULL; END IF;
            SELECT secret_key INTO secret FROM private_security.tenant_hmac_secrets
             WHERE key_id = claims->>'key_id' AND is_active = true AND retired_at IS NULL;
            IF secret IS NULL THEN RETURN NULL; END IF;
            derived_key := public.hmac(pg_catalog.convert_to('storm-worker-execution-key:v1', 'UTF8'), secret, 'sha256');
            expected := pg_catalog.encode(public.hmac(
                pg_catalog.convert_to('storm-worker-ticket:v1:' || payload_hex, 'UTF8'), derived_key, 'sha256'), 'hex');
            IF public.digest(signature, 'sha256') <> public.digest(expected, 'sha256') THEN RETURN NULL; END IF;
            RETURN claims;
        EXCEPTION WHEN OTHERS THEN RETURN NULL;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.document_cleanup_ticket_claims(boolean) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.document_cleanup_ticket_claims(boolean) FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")

    op.execute("""
        CREATE FUNCTION public.create_document_cleanup_obligation(p_document_id uuid)
        RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE d public.documents%ROWTYPE; op_id uuid; event_id uuid;
        BEGIN
            IF session_user <> 'storm_app' THEN RAISE EXCEPTION 'application database identity required' USING ERRCODE = '42501'; END IF;
            IF p_document_id IS NULL THEN RAISE EXCEPTION 'document identity required' USING ERRCODE = '22023'; END IF;
            SELECT * INTO d FROM public.documents
             WHERE id = p_document_id AND workspace_id = public.current_authorized_workspace_id()
               AND deleted_at IS NULL AND parsing_status <> 'processing' FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'document is not eligible for cleanup obligation' USING ERRCODE = '42501'; END IF;
            IF d.sha256_checksum IS NULL OR d.sha256_checksum !~ '^[0-9a-f]{64}$'
               OR d.file_type !~ '^[a-z0-9]{1,16}$'
               OR d.s3_key <> 'documents/' || d.workspace_id::text || '/' || d.project_id::text || '/' || d.id::text || '.' || d.file_type THEN
                RAISE EXCEPTION 'document storage identity is not canonical' USING ERRCODE = '22023';
            END IF;
            op_id := public.gen_random_uuid(); event_id := public.gen_random_uuid();
            INSERT INTO public.outbox_events (
                id, workspace_id, aggregate_type, aggregate_id, event_type, payload, status,
                retry_count, created_at, updated_at
            ) VALUES (
                event_id, d.workspace_id, 'document_cleanup_operations', op_id, 'document.cleanup',
                pg_catalog.json_build_object('cleanup_operation_id', op_id, 'workspace_id', d.workspace_id)::json,
                'pending', 0, pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp()
            );
            INSERT INTO public.document_cleanup_operations (
                id, workspace_id, document_id, project_id, file_type, storage_key,
                sha256_checksum, outbox_event_id, status, attempt_count, max_attempts,
                retry_after, created_at, updated_at
            ) VALUES (
                op_id, d.workspace_id, d.id, d.project_id, d.file_type, d.s3_key,
                d.sha256_checksum, event_id, 'pending', 0, 5,
                pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp()
            );
            RETURN pg_catalog.jsonb_build_object('cleanup_operation_id', op_id, 'event_id', event_id);
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.create_document_cleanup_obligation(uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.create_document_cleanup_obligation(uuid) FROM PUBLIC, storm_dispatcher, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.create_document_cleanup_obligation(uuid) TO storm_app")

    op.execute("""
        CREATE FUNCTION public.issue_document_cleanup_capability(p_event_id uuid, p_task_id uuid)
        RETURNS text LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE e public.outbox_events%ROWTYPE; o public.document_cleanup_operations%ROWTYPE;
            secret bytea; v_key_id text; nonce text; now_epoch bigint; payload text;
            payload_hex text; signing_key bytea; signature text;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501'; END IF;
            IF p_event_id IS NULL OR p_task_id IS NULL THEN RAISE EXCEPTION 'dispatch identities required' USING ERRCODE = '22023'; END IF;
            SELECT * INTO e FROM public.outbox_events WHERE id = p_event_id AND status = 'processing' FOR SHARE;
            IF NOT FOUND OR e.aggregate_type <> 'document_cleanup_operations' OR e.event_type <> 'document.cleanup' THEN
                RAISE EXCEPTION 'event is not an eligible cleanup dispatch' USING ERRCODE = '42501';
            END IF;
            PERFORM pg_catalog.set_config('app.current_workspace_id', e.workspace_id::text, true);
            SELECT s.key_id, s.secret_key INTO v_key_id, secret FROM private_security.tenant_hmac_secrets AS s
             WHERE is_active AND retired_at IS NULL ORDER BY created_at DESC LIMIT 1;
            IF secret IS NULL THEN RAISE EXCEPTION 'worker capability issuer is not configured' USING ERRCODE = '55000'; END IF;
            -- The existing workspace HMAC contract validates dispatcher access before protected rows are read.
            now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            nonce := pg_catalog.encode(public.gen_random_bytes(8), 'hex');
            signing_key := public.hmac(pg_catalog.convert_to('storm-capability-key:v1', 'UTF8'), secret, 'sha256');
            signature := pg_catalog.encode(public.hmac(pg_catalog.convert_to(
                v_key_id || ':' || e.workspace_id::text || ':' || (now_epoch + 300)::text || ':' || nonce, 'UTF8'), signing_key, 'sha256'), 'hex');
            PERFORM pg_catalog.set_config('app.workspace_capability_token', signature, true);
            PERFORM pg_catalog.set_config('app.workspace_token_expiry', (now_epoch + 300)::text, true);
            PERFORM pg_catalog.set_config('app.workspace_token_nonce', nonce, true);
            PERFORM pg_catalog.set_config('app.workspace_key_id', v_key_id, true);
            IF public.current_authorized_workspace_id() IS DISTINCT FROM e.workspace_id THEN RAISE EXCEPTION 'workspace authorization rejected' USING ERRCODE = '42501'; END IF;
            SELECT * INTO o FROM public.document_cleanup_operations
             WHERE id = e.aggregate_id AND workspace_id = e.workspace_id AND outbox_event_id = e.id FOR UPDATE;
            IF NOT FOUND OR o.status NOT IN ('pending', 'retryable') OR o.attempt_count >= o.max_attempts
               OR o.retry_after > pg_catalog.clock_timestamp() THEN RAISE EXCEPTION 'cleanup operation is not eligible' USING ERRCODE = '42501'; END IF;
            IF e.payload::jsonb->>'cleanup_operation_id' <> o.id::text
               OR e.payload::jsonb->>'workspace_id' <> o.workspace_id::text THEN RAISE EXCEPTION 'cleanup event binding rejected' USING ERRCODE = '42501'; END IF;
            IF EXISTS (SELECT 1 FROM public.documents WHERE workspace_id=o.workspace_id AND id=o.document_id) THEN
                RAISE EXCEPTION 'document row still exists; cleanup authorization is premature' USING ERRCODE = '42501';
            END IF;
            payload := pg_catalog.jsonb_build_object(
                'v', 1, 'aud', 'storm_worker', 'purpose', 'document_cleanup',
                'workspace_id', o.workspace_id, 'project_id', o.project_id,
                'document_id', o.document_id, 'cleanup_operation_id', o.id,
                'job_id', NULL, 'event_id', e.id, 'generation', NULL,
                'origin', 'document_cleanup', 'task_id', p_task_id,
                'iat', now_epoch, 'exp', now_epoch + 86400, 'nonce', nonce, 'key_id', v_key_id
            )::jsonb::text;
            payload_hex := pg_catalog.encode(pg_catalog.convert_to(payload, 'UTF8'), 'hex');
            signing_key := public.hmac(pg_catalog.convert_to('storm-worker-execution-key:v1', 'UTF8'), secret, 'sha256');
            signature := pg_catalog.encode(public.hmac(pg_catalog.convert_to('storm-worker-ticket:v1:' || payload_hex, 'UTF8'), signing_key, 'sha256'), 'hex');
            UPDATE public.outbox_events SET authorized_task_id = p_task_id,
                authorized_generation = NULL, capability_issued_at = pg_catalog.to_timestamp(now_epoch),
                capability_expires_at = pg_catalog.to_timestamp(now_epoch + 86400), updated_at = pg_catalog.clock_timestamp()
             WHERE id = e.id AND status = 'processing';
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup dispatch authorization could not be persisted' USING ERRCODE = '40001'; END IF;
            RETURN pg_catalog.encode(pg_catalog.convert_to(payload, 'UTF8'), 'hex') || '.' || signature;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.issue_document_cleanup_capability(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.issue_document_cleanup_capability(uuid,uuid) FROM PUBLIC, storm_app, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.issue_document_cleanup_capability(uuid,uuid) TO storm_dispatcher")

    op.execute("""
        CREATE FUNCTION public.establish_document_cleanup_context(p_capability text, p_task_id text)
        RETURNS text LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb; ws uuid; secret bytea; v_key_id text; now_epoch bigint;
            nonce text; workspace_key bytea; workspace_sig text; event_row public.outbox_events%ROWTYPE;
            operation public.document_cleanup_operations%ROWTYPE;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            IF p_capability IS NULL OR p_task_id IS NULL OR pg_catalog.length(p_capability) > 16384 THEN RAISE EXCEPTION 'cleanup authorization required' USING ERRCODE = '42501'; END IF;
            PERFORM pg_catalog.set_config('app.worker_execution_capability', p_capability, true);
            PERFORM pg_catalog.set_config('app.worker_task_id', p_task_id, true);
            c := private_security.document_cleanup_ticket_claims(false);
            IF c IS NULL OR c->>'task_id' <> p_task_id THEN RAISE EXCEPTION 'cleanup capability rejected' USING ERRCODE = '42501'; END IF;
            ws := (c->>'workspace_id')::uuid; v_key_id := c->>'key_id';
            SELECT secret_key INTO secret FROM private_security.tenant_hmac_secrets
             WHERE tenant_hmac_secrets.key_id = v_key_id AND is_active AND retired_at IS NULL;
            IF secret IS NULL THEN RAISE EXCEPTION 'cleanup capability key unavailable' USING ERRCODE = '42501'; END IF;
            now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            nonce := pg_catalog.encode(public.gen_random_bytes(8), 'hex');
            workspace_key := public.hmac(pg_catalog.convert_to('storm-capability-key:v1', 'UTF8'), secret, 'sha256');
            workspace_sig := pg_catalog.encode(public.hmac(pg_catalog.convert_to(
                v_key_id || ':' || ws::text || ':' || (now_epoch + 300)::text || ':' || nonce, 'UTF8'), workspace_key, 'sha256'), 'hex');
            PERFORM pg_catalog.set_config('app.current_workspace_id', ws::text, true);
            PERFORM pg_catalog.set_config('app.workspace_capability_token', workspace_sig, true);
            PERFORM pg_catalog.set_config('app.workspace_token_expiry', (now_epoch + 300)::text, true);
            PERFORM pg_catalog.set_config('app.workspace_token_nonce', nonce, true);
            PERFORM pg_catalog.set_config('app.workspace_key_id', v_key_id, true);
            IF public.current_authorized_workspace_id() IS DISTINCT FROM ws THEN RAISE EXCEPTION 'cleanup workspace rejected' USING ERRCODE = '42501'; END IF;
            SELECT * INTO event_row FROM public.outbox_events WHERE id = (c->>'event_id')::uuid AND workspace_id = ws
             AND status IN ('processing', 'published')
             AND authorized_task_id = (c->>'task_id')::uuid
             AND capability_expires_at >= pg_catalog.clock_timestamp();
            SELECT * INTO operation FROM public.document_cleanup_operations WHERE id = (c->>'cleanup_operation_id')::uuid
             AND workspace_id = ws AND outbox_event_id = event_row.id;
            IF event_row.id IS NULL OR operation.id IS NULL OR event_row.aggregate_id <> operation.id
               OR event_row.event_type <> 'document.cleanup' OR event_row.aggregate_type <> 'document_cleanup_operations'
               OR operation.document_id::text <> c->>'document_id' OR operation.project_id::text <> c->>'project_id'
               OR operation.status NOT IN ('pending', 'retryable', 'processing')
               OR EXISTS (SELECT 1 FROM public.documents WHERE workspace_id=ws AND id=operation.document_id) THEN
                RAISE EXCEPTION 'cleanup operation binding rejected' USING ERRCODE = '42501';
            END IF;
            RETURN p_capability;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.establish_document_cleanup_context(text,text) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.establish_document_cleanup_context(text,text) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.establish_document_cleanup_context(text,text) TO storm_worker")

    op.execute("""
        CREATE FUNCTION public.document_cleanup_execution_scope()
        RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb; o public.document_cleanup_operations%ROWTYPE; e public.outbox_events%ROWTYPE;
        BEGIN
            c := private_security.document_cleanup_ticket_claims(false);
            IF c IS NULL THEN RETURN NULL; END IF;
            SELECT * INTO o FROM public.document_cleanup_operations
             WHERE id = (c->>'cleanup_operation_id')::uuid AND workspace_id = (c->>'workspace_id')::uuid;
            SELECT * INTO e FROM public.outbox_events WHERE id = (c->>'event_id')::uuid AND workspace_id = o.workspace_id;
            IF o.id IS NULL OR e.id IS NULL OR o.document_id::text <> c->>'document_id'
               OR o.project_id::text <> c->>'project_id' OR o.outbox_event_id <> e.id
               OR e.aggregate_id <> o.id OR e.event_type <> 'document.cleanup'
               OR e.aggregate_type <> 'document_cleanup_operations' OR e.status NOT IN ('processing','published')
               OR e.authorized_task_id IS DISTINCT FROM (c->>'task_id')::uuid
               OR e.capability_expires_at < pg_catalog.clock_timestamp()
               OR o.status NOT IN ('pending','retryable','processing')
               OR EXISTS (SELECT 1 FROM public.documents WHERE workspace_id=o.workspace_id AND id=o.document_id) THEN RETURN NULL; END IF;
            RETURN c;
        EXCEPTION WHEN OTHERS THEN RETURN NULL;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.document_cleanup_execution_scope() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.document_cleanup_execution_scope() FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.document_cleanup_execution_scope() TO storm_worker")

    op.execute("""
        CREATE FUNCTION public.claim_document_cleanup_operation(p_operation_id uuid)
        RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb; o public.document_cleanup_operations%ROWTYPE;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text THEN RAISE EXCEPTION 'cleanup scope rejected' USING ERRCODE = '42501'; END IF;
            SELECT * INTO o FROM public.document_cleanup_operations WHERE id = p_operation_id
             AND workspace_id = (c->>'workspace_id')::uuid FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup operation unavailable' USING ERRCODE = '42501'; END IF;
            IF o.status = 'processing' AND o.claim_task_id = (c->>'task_id')::uuid
               AND o.claim_expires_at > pg_catalog.clock_timestamp() THEN
                RETURN pg_catalog.jsonb_build_object('id',o.id,'workspace_id',o.workspace_id,'document_id',o.document_id,
                    'project_id',o.project_id,'file_type',o.file_type,'storage_key',o.storage_key,'sha256_checksum',o.sha256_checksum);
            END IF;
            IF o.status NOT IN ('pending','retryable') OR o.retry_after > pg_catalog.clock_timestamp()
               OR o.attempt_count >= o.max_attempts THEN RAISE EXCEPTION 'cleanup operation is not claimable' USING ERRCODE = '40001'; END IF;
            UPDATE public.document_cleanup_operations SET status='processing', attempt_count=attempt_count+1,
                claim_task_id=(c->>'task_id')::uuid, claim_expires_at=pg_catalog.clock_timestamp()+interval '30 minutes',
                failure_code=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=o.id AND workspace_id=o.workspace_id AND status=o.status;
            RETURN pg_catalog.jsonb_build_object('id',o.id,'workspace_id',o.workspace_id,'document_id',o.document_id,
                'project_id',o.project_id,'file_type',o.file_type,'storage_key',o.storage_key,'sha256_checksum',o.sha256_checksum);
        END;
        $function$
    """)
    op.execute("""
        CREATE FUNCTION public.complete_document_cleanup_operation(p_operation_id uuid)
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text THEN RAISE EXCEPTION 'cleanup scope rejected' USING ERRCODE = '42501'; END IF;
            UPDATE public.document_cleanup_operations SET status='completed', completed_at=pg_catalog.clock_timestamp(),
                claim_task_id=NULL, claim_expires_at=NULL, failure_code=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=p_operation_id AND workspace_id=(c->>'workspace_id')::uuid AND status='processing'
               AND claim_task_id=(c->>'task_id')::uuid AND claim_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup claim is stale or no longer owned' USING ERRCODE = '40001'; END IF;
            RETURN true;
        END;
        $function$
    """)
    op.execute("""
        CREATE FUNCTION public.fail_document_cleanup_operation(p_operation_id uuid, p_failure_code text)
        RETURNS text LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE c jsonb; o public.document_cleanup_operations%ROWTYPE; next_status text;
        BEGIN
            IF session_user <> 'storm_worker' THEN RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501'; END IF;
            IF p_failure_code NOT IN ('permission_denied','temporary_io','unsafe_target','identity_mismatch','other') THEN
                RAISE EXCEPTION 'unsupported cleanup failure classification' USING ERRCODE = '22023';
            END IF;
            c := public.document_cleanup_execution_scope();
            IF c IS NULL OR c->>'cleanup_operation_id' <> p_operation_id::text THEN RAISE EXCEPTION 'cleanup scope rejected' USING ERRCODE = '42501'; END IF;
            SELECT * INTO o FROM public.document_cleanup_operations WHERE id=p_operation_id
             AND workspace_id=(c->>'workspace_id')::uuid AND status='processing'
             AND claim_task_id=(c->>'task_id')::uuid AND claim_expires_at > pg_catalog.clock_timestamp() FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'cleanup claim is stale or no longer owned' USING ERRCODE = '40001'; END IF;
            next_status := CASE WHEN o.attempt_count >= o.max_attempts THEN 'exhausted' ELSE 'retryable' END;
            UPDATE public.document_cleanup_operations SET status=next_status, failure_code=p_failure_code,
                retry_after=pg_catalog.clock_timestamp()+make_interval(secs => LEAST(1800, 10 * (2 ^ LEAST(o.attempt_count, 7))::integer)),
                claim_task_id=NULL, claim_expires_at=NULL, updated_at=pg_catalog.clock_timestamp()
             WHERE id=o.id AND workspace_id=o.workspace_id;
            RETURN next_status;
        END;
        $function$
    """)

    for signature in (
        "claim_document_cleanup_operation(uuid)",
        "complete_document_cleanup_operation(uuid)",
        "fail_document_cleanup_operation(uuid,text)",
    ):
        op.execute(f"ALTER FUNCTION public.{signature} OWNER TO storm_schema_owner")
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC, storm_app, storm_dispatcher")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO storm_worker")

    op.execute("""
        CREATE FUNCTION private_security.guard_document_cleanup_operation()
        RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'cleanup obligations are retained' USING ERRCODE = '42501'; END IF;
            IF TG_OP = 'UPDATE' THEN
                IF current_user <> 'storm_schema_owner'
                   OR ROW(NEW.id,NEW.workspace_id,NEW.document_id,NEW.project_id,NEW.file_type,NEW.storage_key,
                          NEW.sha256_checksum,NEW.outbox_event_id,NEW.max_attempts,NEW.created_at)
                      IS DISTINCT FROM
                      ROW(OLD.id,OLD.workspace_id,OLD.document_id,OLD.project_id,OLD.file_type,OLD.storage_key,
                          OLD.sha256_checksum,OLD.outbox_event_id,OLD.max_attempts,OLD.created_at)
                   OR NOT (
                      (OLD.status IN ('pending','retryable') AND NEW.status='processing') OR
                      (OLD.status='processing' AND NEW.status IN ('retryable','completed','exhausted'))
                   ) THEN RAISE EXCEPTION 'invalid cleanup operation mutation' USING ERRCODE = '42501'; END IF;
                RETURN NEW;
            END IF;
            IF current_user <> 'storm_schema_owner' OR NEW.status <> 'pending' OR NEW.attempt_count <> 0
               OR NEW.claim_task_id IS NOT NULL OR NEW.claim_expires_at IS NOT NULL OR NEW.completed_at IS NOT NULL THEN
                RAISE EXCEPTION 'cleanup obligations must be created pending by the trusted function' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.guard_document_cleanup_operation() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.guard_document_cleanup_operation() FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")
    op.execute("""
        CREATE TRIGGER document_cleanup_operation_guard
        BEFORE INSERT OR UPDATE OR DELETE ON public.document_cleanup_operations
        FOR EACH ROW EXECUTE FUNCTION private_security.guard_document_cleanup_operation()
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    unresolved = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM public.document_cleanup_operations WHERE status <> 'completed')"
    )).scalar_one()
    if unresolved:
        raise RuntimeError(
            "Cannot downgrade 0027 while document cleanup obligations are outstanding; "
            "resolve or explicitly preserve them before a separately approved downgrade."
        )
    op.execute("DROP FUNCTION IF EXISTS public.fail_document_cleanup_operation(uuid,text)")
    op.execute("DROP FUNCTION IF EXISTS public.complete_document_cleanup_operation(uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.claim_document_cleanup_operation(uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.document_cleanup_execution_scope()")
    op.execute("DROP FUNCTION IF EXISTS public.establish_document_cleanup_context(text,text)")
    op.execute("DROP FUNCTION IF EXISTS public.issue_document_cleanup_capability(uuid,uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.create_document_cleanup_obligation(uuid)")
    op.execute("DROP FUNCTION IF EXISTS private_security.document_cleanup_ticket_claims(boolean)")
    op.execute("DROP TRIGGER IF EXISTS document_cleanup_operation_guard ON public.document_cleanup_operations")
    op.execute("DROP FUNCTION IF EXISTS private_security.guard_document_cleanup_operation()")
    op.execute("DROP POLICY IF EXISTS document_cleanup_owner_workspace_policy ON public.document_cleanup_operations")
    op.drop_table("document_cleanup_operations")
    op.execute("DROP POLICY IF EXISTS outbox_events_owner_insert_policy ON public.outbox_events")
    op.execute("""
        CREATE POLICY outbox_events_owner_insert_policy ON public.outbox_events
        FOR INSERT TO storm_schema_owner
        WITH CHECK (status = 'pending' AND aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
    """)
