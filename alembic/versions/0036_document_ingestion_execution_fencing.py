"""Enforce durable document ingestion execution fencing, bounded retry authorization, and indexing notification provenance.

Revision ID: 0036_document_ingestion_execution_fencing
Revises: 0035_notification_outbox_delivery

Extends public.documents with execution ownership and bounded retry authorization state:
- ingestion_generation
- active_ingestion_event_id
- active_ingestion_claim_id
- ingestion_retry_count (0..2)
- pending_ingestion_retry_token_hash (nullable SHA-256 hex digest)

Enforces generation-bound ingestion capabilities, atomic initial/retry claims,
database-issued single-use retry credentials, chunk/document/Activity mutation fencing,
controlled recovery supersession, dispatcher republication safety, and transactional
document.indexed notification provenance while keeping document.processing_failed dormant.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0036_document_ingestion_execution_fencing"
down_revision: Union[str, None] = "0035_notification_outbox_delivery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # 1. Extend public.documents with the five approved execution fencing and retry fields.
    op.add_column(
        "documents",
        sa.Column("ingestion_generation", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "documents",
        sa.Column("active_ingestion_event_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("active_ingestion_claim_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("ingestion_retry_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "documents",
        sa.Column("pending_ingestion_retry_token_hash", sa.String(length=64), nullable=True),
    )

    # Backfill existing pre-0036 documents safely before enforcing state constraints.
    op.execute(r"""
        DO $migration$
        DECLARE
            r record;
            v_event public.outbox_events%ROWTYPE;
        BEGIN
            FOR r IN
                SELECT id, workspace_id, parsing_status, deleted_at
                  FROM public.documents
                 ORDER BY id
                 FOR UPDATE
            LOOP
                SELECT * INTO v_event
                  FROM public.outbox_events oe
                 WHERE oe.workspace_id = r.workspace_id
                   AND oe.aggregate_type = 'documents'
                   AND oe.aggregate_id = r.id
                   AND oe.event_type = 'document.ingest'
                   AND oe.superseded_by_event_id IS NULL
                   AND oe.status IN ('pending', 'processing', 'published')
                 ORDER BY oe.created_at DESC, oe.id DESC
                 LIMIT 1;

                IF r.deleted_at IS NULL AND r.parsing_status = 'processing' THEN
                    UPDATE public.documents
                       SET active_ingestion_event_id = v_event.id,
                           active_ingestion_claim_id = public.gen_random_uuid(),
                           ingestion_generation = 1
                     WHERE id = r.id AND workspace_id = r.workspace_id;
                ELSIF r.deleted_at IS NULL AND r.parsing_status IN ('pending', 'failed') AND v_event.id IS NOT NULL THEN
                    UPDATE public.documents
                       SET active_ingestion_event_id = v_event.id,
                           ingestion_generation = 1
                     WHERE id = r.id AND workspace_id = r.workspace_id;
                    IF v_event.authorized_task_id IS NOT NULL AND v_event.authorized_generation IS NULL THEN
                        UPDATE public.outbox_events
                           SET authorized_generation = 1
                         WHERE id = v_event.id AND workspace_id = v_event.workspace_id;
                    END IF;
                END IF;
            END LOOP;
        END;
        $migration$;
    """)

    op.create_foreign_key(
        "fk_documents_active_ingestion_ws_event",
        "documents",
        "outbox_events",
        ["workspace_id", "active_ingestion_event_id"],
        ["workspace_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_documents_ingestion_generation",
        "documents",
        "ingestion_generation >= 0",
    )
    op.create_check_constraint(
        "ck_documents_ingestion_retry_count",
        "documents",
        "ingestion_retry_count BETWEEN 0 AND 2",
    )
    op.create_check_constraint(
        "ck_documents_retry_token_hash",
        "documents",
        "pending_ingestion_retry_token_hash IS NULL OR pending_ingestion_retry_token_hash ~ '^[0-9a-f]{64}$'",
    )
    op.create_check_constraint(
        "ck_documents_active_claim_state",
        "documents",
        "(parsing_status = 'processing' AND active_ingestion_claim_id IS NOT NULL AND ingestion_generation >= 1) "
        "OR (parsing_status <> 'processing' AND active_ingestion_claim_id IS NULL)",
    )
    op.create_check_constraint(
        "ck_documents_pending_retry_state",
        "documents",
        "pending_ingestion_retry_token_hash IS NULL "
        "OR (parsing_status = 'failed' AND active_ingestion_claim_id IS NULL "
        "AND active_ingestion_event_id IS NOT NULL AND ingestion_retry_count BETWEEN 1 AND 2)",
    )
    op.create_index(
        "ix_documents_ws_active_event",
        "documents",
        ["workspace_id", "active_ingestion_event_id"],
    )

    # 2. Private transaction-scoped claim lease evidence and retry-credential cryptography.
    op.execute("""
        CREATE TABLE private_security.document_claim_sessions (
            transaction_id bigint NOT NULL,
            workspace_id uuid NOT NULL,
            document_id uuid NOT NULL,
            claim_id uuid NOT NULL,
            event_id uuid NOT NULL,
            task_id uuid NOT NULL,
            generation integer NOT NULL CHECK (generation >= 1),
            PRIMARY KEY (transaction_id, workspace_id, document_id)
        )
    """)
    op.execute("ALTER TABLE private_security.document_claim_sessions OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON TABLE private_security.document_claim_sessions "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )

    op.execute(r"""
        CREATE FUNCTION private_security.document_retry_credential_digest(
            p_workspace_id uuid,
            p_document_id uuid,
            p_event_id uuid,
            p_task_id uuid,
            p_generation integer,
            p_retry_ordinal integer,
            p_credential text
        )
        RETURNS text
        LANGUAGE sql
        IMMUTABLE
        STRICT
        SET search_path = pg_catalog, public, pg_temp
        AS $$
            SELECT pg_catalog.lower(pg_catalog.encode(
                public.digest(
                    pg_catalog.convert_to(
                        'storm-document-retry:v1:'
                        || p_workspace_id::text || ':'
                        || p_document_id::text || ':'
                        || p_event_id::text || ':'
                        || p_task_id::text || ':'
                        || p_generation::text || ':'
                        || p_retry_ordinal::text || ':'
                        || p_credential,
                        'UTF8'
                    ),
                    'sha256'
                ),
                'hex'
            ));
        $$
    """)
    op.execute(
        "ALTER FUNCTION private_security.document_retry_credential_digest(uuid,uuid,uuid,uuid,integer,integer,text) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.document_retry_credential_digest(uuid,uuid,uuid,uuid,integer,integer,text) "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )

    op.execute(r"""
        CREATE FUNCTION private_security.constant_time_hex_equal(p_left text, p_right text)
        RETURNS boolean
        LANGUAGE plpgsql
        IMMUTABLE
        SET search_path = pg_catalog, pg_temp
        AS $function$
        DECLARE
            v_diff integer := 0;
            v_i integer;
            v_len integer;
        BEGIN
            IF p_left IS NULL OR p_right IS NULL THEN
                RETURN false;
            END IF;
            v_len := pg_catalog.length(p_left);
            IF v_len = 0 OR v_len <> pg_catalog.length(p_right) THEN
                RETURN false;
            END IF;
            FOR v_i IN 1..v_len LOOP
                v_diff := v_diff | (
                    pg_catalog.ascii(pg_catalog.substr(p_left, v_i, 1))
                    # pg_catalog.ascii(pg_catalog.substr(p_right, v_i, 1))
                );
            END LOOP;
            RETURN v_diff = 0;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.constant_time_hex_equal(text,text) OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.constant_time_hex_equal(text,text) "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )

    # 3. Effective privilege restrictions, owner RLS policies, and document mutation guard.
    op.execute("REVOKE UPDATE ON public.documents FROM storm_app, storm_worker, storm_dispatcher")
    op.execute("REVOKE INSERT, DELETE ON public.documents FROM storm_worker, storm_dispatcher")
    op.execute("GRANT UPDATE (title, original_filename, updated_at, deleted_at) ON public.documents TO storm_app")
    op.execute("REVOKE SELECT ON public.documents FROM storm_worker")
    op.execute(
        "GRANT SELECT ("
        "id, project_id, workspace_id, title, original_filename, file_type, s3_key, "
        "sha256_checksum, file_size_bytes, parsing_status, created_at, updated_at, deleted_at, "
        "ingestion_generation, active_ingestion_event_id, ingestion_retry_count"
        ") ON public.documents TO storm_worker"
    )

    op.execute("""
        CREATE POLICY documents_execution_owner_update_policy ON public.documents
        FOR UPDATE TO storm_schema_owner
        USING (workspace_id = public.current_authorized_workspace_id())
        WITH CHECK (workspace_id = public.current_authorized_workspace_id())
    """)
    op.execute("""
        CREATE POLICY documents_execution_owner_delete_policy ON public.documents
        FOR DELETE TO storm_schema_owner
        USING (workspace_id = public.current_authorized_workspace_id())
    """)

    op.execute(r"""
        CREATE FUNCTION private_security.guard_document_ingestion_fields()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF current_user <> 'storm_schema_owner' THEN
                    IF NEW.parsing_status IS DISTINCT FROM 'pending'
                       OR NEW.ingestion_generation IS DISTINCT FROM 0
                       OR NEW.active_ingestion_event_id IS NOT NULL
                       OR NEW.active_ingestion_claim_id IS NOT NULL
                       OR NEW.ingestion_retry_count IS DISTINCT FROM 0
                       OR NEW.pending_ingestion_retry_token_hash IS NOT NULL THEN
                        RAISE EXCEPTION 'document ingestion ownership fields cannot be preset by runtime roles'
                            USING ERRCODE = '42501';
                    END IF;
                END IF;
                RETURN NEW;
            END IF;

            IF current_user <> 'storm_schema_owner' THEN
                IF ROW(
                    NEW.parsing_status,
                    NEW.ingestion_generation,
                    NEW.active_ingestion_event_id,
                    NEW.active_ingestion_claim_id,
                    NEW.ingestion_retry_count,
                    NEW.pending_ingestion_retry_token_hash
                ) IS DISTINCT FROM ROW(
                    OLD.parsing_status,
                    OLD.ingestion_generation,
                    OLD.active_ingestion_event_id,
                    OLD.active_ingestion_claim_id,
                    OLD.ingestion_retry_count,
                    OLD.pending_ingestion_retry_token_hash
                ) THEN
                    RAISE EXCEPTION 'document ingestion fencing fields cannot be modified directly'
                        USING ERRCODE = '42501';
                END IF;
                RETURN NEW;
            END IF;

            IF NEW.ingestion_retry_count < OLD.ingestion_retry_count
               AND NOT (
                   NEW.ingestion_retry_count = 0
                   AND NEW.active_ingestion_event_id IS DISTINCT FROM OLD.active_ingestion_event_id
                   AND NEW.active_ingestion_claim_id IS NULL
                   AND NEW.pending_ingestion_retry_token_hash IS NULL
               ) THEN
                RAISE EXCEPTION 'document ingestion retry budget cannot be reduced outside authorized recovery'
                    USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.guard_document_ingestion_fields() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.guard_document_ingestion_fields() "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )
    op.execute("""
        CREATE TRIGGER documents_ingestion_guard
        BEFORE INSERT OR UPDATE ON public.documents
        FOR EACH ROW EXECUTE FUNCTION private_security.guard_document_ingestion_fields()
    """)

    # 4. Require positive generation for document_ingest tickets.
    op.execute(r"""
        CREATE OR REPLACE FUNCTION private_security.worker_ticket_claims(p_allow_expired boolean DEFAULT false)
        RETURNS jsonb
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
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
                    OR (v_claims->>'generation') !~ '^[1-9][0-9]{0,9}$'
                    OR v_claims->>'origin' <> 'document_ingest'
                    OR v_claims->>'job_id' IS NOT NULL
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
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.worker_ticket_claims(boolean) OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.worker_ticket_claims(boolean) "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )

    # 5. Preserve outbox_events_owner_insert_policy and add document.ingest for dispatcher replacement.
    op.execute("DROP POLICY IF EXISTS outbox_events_owner_insert_policy ON public.outbox_events")
    op.execute("""
        CREATE POLICY outbox_events_owner_insert_policy ON public.outbox_events
        FOR INSERT TO storm_schema_owner WITH CHECK (
            status = 'pending' AND (
                (aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                OR (
                    aggregate_type = 'documents'
                    AND event_type = 'document.ingest'
                    AND workspace_id = public.current_authorized_workspace_id()
                )
                OR (
                    aggregate_type = 'document_cleanup_operations'
                    AND event_type = 'document.cleanup'
                    AND workspace_id = public.current_authorized_workspace_id()
                    AND payload::jsonb->>'cleanup_operation_id' = aggregate_id::text
                    AND payload::jsonb->>'workspace_id' = workspace_id::text
                )
                OR (
                    aggregate_type = 'notification_deliveries'
                    AND event_type = 'notification.deliver'
                    AND (
                        workspace_id = public.current_authorized_workspace_id()
                        OR pg_catalog.current_setting('app.is_internal_dispatcher', true) = 'true'
                    )
                    AND payload::jsonb - 'delivery_id' = '{}'::jsonb
                    AND payload::jsonb->>'delivery_id' = aggregate_id::text
                )
            )
        )
    """)

    # 6. Atomically bind newly inserted document.ingest outbox events to documents.
    op.execute(r"""
        CREATE FUNCTION private_security.bind_inserted_document_ingest_dispatch()
        RETURNS trigger
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_doc public.documents%ROWTYPE;
            v_old_event public.outbox_events%ROWTYPE;
        BEGIN
            IF NEW.aggregate_type <> 'documents' OR NEW.event_type <> 'document.ingest' THEN
                RETURN NEW;
            END IF;
            IF session_user NOT IN ('storm_app', 'storm_dispatcher', 'storm_schema_owner') THEN
                RAISE EXCEPTION 'unauthorized document ingestion event creator' USING ERRCODE = '42501';
            END IF;
            IF NEW.status <> 'pending' THEN
                RAISE EXCEPTION 'new document ingestion outbox event must start pending' USING ERRCODE = '42501';
            END IF;
            IF session_user = 'storm_dispatcher' THEN
                PERFORM private_security.set_dispatcher_workspace_context(NEW.workspace_id);
            ELSIF public.current_authorized_workspace_id() IS DISTINCT FROM NEW.workspace_id THEN
                RAISE EXCEPTION 'document ingestion event workspace authorization rejected' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_doc
              FROM public.documents
             WHERE workspace_id = NEW.workspace_id
               AND id = NEW.aggregate_id
             FOR UPDATE;
            IF NOT FOUND
               OR v_doc.deleted_at IS NOT NULL
               OR v_doc.parsing_status NOT IN ('pending', 'failed')
               OR v_doc.active_ingestion_claim_id IS NOT NULL THEN
                RAISE EXCEPTION 'document is not eligible for ingestion dispatch binding' USING ERRCODE = '42501';
            END IF;

            IF session_user = 'storm_dispatcher' THEN
                -- Dispatcher republication is allowed ONLY before the initial claim for the
                -- current logical obligation is consumed; it must never reset retry budget.
                IF v_doc.ingestion_retry_count <> 0
                   OR v_doc.pending_ingestion_retry_token_hash IS NOT NULL
                   OR v_doc.active_ingestion_event_id IS NULL THEN
                    RAISE EXCEPTION 'dispatcher republication cannot reset or bypass consumed ingestion budget'
                        USING ERRCODE = '42501';
                END IF;
                SELECT * INTO v_old_event
                  FROM public.outbox_events
                 WHERE id = v_doc.active_ingestion_event_id
                   AND workspace_id = v_doc.workspace_id;
                IF NOT FOUND
                   OR (v_old_event.authorized_generation IS NOT NULL
                       AND v_old_event.authorized_generation IS DISTINCT FROM v_doc.ingestion_generation) THEN
                    RAISE EXCEPTION 'dispatcher cannot republish after initial ingestion claim was consumed'
                        USING ERRCODE = '42501';
                END IF;
                UPDATE public.documents
                   SET active_ingestion_event_id = NEW.id,
                       ingestion_generation = v_doc.ingestion_generation + 1,
                       updated_at = pg_catalog.clock_timestamp()
                 WHERE id = v_doc.id
                   AND workspace_id = v_doc.workspace_id;
                RETURN NEW;
            END IF;

            -- storm_app / controlled recovery or initial upload: reject overlapping active events.
            IF EXISTS (
                SELECT 1
                  FROM public.outbox_events oe
                 WHERE oe.workspace_id = NEW.workspace_id
                   AND oe.aggregate_type = 'documents'
                   AND oe.aggregate_id = NEW.aggregate_id
                   AND oe.event_type = 'document.ingest'
                   AND oe.id <> NEW.id
                   AND oe.superseded_by_event_id IS NULL
                   AND (
                       oe.status IN ('pending', 'processing')
                       OR (
                           oe.status = 'published'
                           AND oe.authorized_task_id IS NOT NULL
                           AND (oe.capability_expires_at IS NULL OR oe.capability_expires_at > pg_catalog.clock_timestamp())
                       )
                   )
            ) THEN
                RAISE EXCEPTION 'an active or unexpired document ingestion outbox event already exists'
                    USING ERRCODE = '23505';
            END IF;

            IF v_doc.active_ingestion_event_id IS NOT NULL AND v_doc.active_ingestion_event_id <> NEW.id THEN
                UPDATE public.outbox_events
                   SET status = 'superseded',
                       superseded_by_event_id = NEW.id,
                       updated_at = pg_catalog.clock_timestamp()
                 WHERE id = v_doc.active_ingestion_event_id
                   AND workspace_id = v_doc.workspace_id
                   AND status IN ('pending', 'processing', 'published')
                   AND superseded_by_event_id IS NULL;
            END IF;

            UPDATE public.documents
               SET active_ingestion_event_id = NEW.id,
                   ingestion_generation = v_doc.ingestion_generation + 1,
                   active_ingestion_claim_id = NULL,
                   ingestion_retry_count = 0,
                   pending_ingestion_retry_token_hash = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = v_doc.id
               AND workspace_id = v_doc.workspace_id;

            RETURN NEW;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION private_security.bind_inserted_document_ingest_dispatch() "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.bind_inserted_document_ingest_dispatch() "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )
    op.execute("""
        CREATE TRIGGER outbox_bind_document_ingest_dispatch
        AFTER INSERT ON public.outbox_events
        FOR EACH ROW EXECUTE FUNCTION private_security.bind_inserted_document_ingest_dispatch()
    """)

    # 7. Generation-bound capability issuance (preserving research_job verbatim from 0026).
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.issue_worker_execution_capability(p_event_id uuid, p_task_id uuid)
        RETURNS text
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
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
            v_doc_gen integer;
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
                IF v_event.aggregate_type <> 'documents' OR v_event.event_type <> 'document.ingest' THEN
                    RAISE EXCEPTION 'document ingestion outbox identity mismatch' USING ERRCODE = '42501';
                END IF;
                -- Canonical lock order: documents before outbox_events.
                SELECT * INTO v_doc FROM public.documents
                 WHERE workspace_id = v_event.workspace_id AND id = v_event.aggregate_id
                 FOR UPDATE;
                IF NOT FOUND OR v_doc.deleted_at IS NOT NULL
                   OR v_doc.parsing_status NOT IN ('pending', 'failed')
                   OR v_doc.active_ingestion_event_id IS DISTINCT FROM v_event.id
                   OR v_doc.active_ingestion_claim_id IS NOT NULL
                   OR v_doc.ingestion_retry_count <> 0
                   OR v_doc.pending_ingestion_retry_token_hash IS NOT NULL
                   OR v_doc.ingestion_generation < 1 THEN
                    RAISE EXCEPTION 'document is not eligible for dispatch' USING ERRCODE = '42501';
                END IF;
                SELECT * INTO v_event FROM public.outbox_events
                 WHERE id = p_event_id AND workspace_id = v_doc.workspace_id
                   AND status = 'processing' AND superseded_by_event_id IS NULL FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'document dispatch was superseded before authorization' USING ERRCODE = '42501';
                END IF;
                IF v_event.authorized_generation IS NOT NULL
                   AND v_event.authorized_generation IS DISTINCT FROM v_doc.ingestion_generation THEN
                    RAISE EXCEPTION 'initial document ingestion authorization was already consumed' USING ERRCODE = '42501';
                END IF;
                IF v_event.authorized_generation IS NOT NULL THEN
                    v_doc_gen := v_doc.ingestion_generation + 1;
                    UPDATE public.documents
                       SET ingestion_generation = v_doc_gen,
                           updated_at = pg_catalog.clock_timestamp()
                     WHERE id = v_doc.id AND workspace_id = v_doc.workspace_id;
                ELSE
                    v_doc_gen := v_doc.ingestion_generation;
                END IF;
                v_purpose := 'document_ingest';
                v_payload_jsonb := v_event.payload::jsonb;
                v_claims := pg_catalog.jsonb_build_object(
                    'v', 1, 'aud', 'storm_worker', 'purpose', v_purpose,
                    'workspace_id', v_doc.workspace_id, 'project_id', v_doc.project_id,
                    'document_id', v_doc.id, 'job_id', NULL, 'event_id', v_event.id,
                    'generation', v_doc_gen, 'origin', 'document_ingest', 'task_id', p_task_id,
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
                   authorized_generation = (v_claims->>'generation')::integer,
                   capability_issued_at = pg_catalog.to_timestamp((v_claims->>'iat')::bigint),
                   capability_expires_at = pg_catalog.to_timestamp((v_claims->>'exp')::bigint),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = p_event_id AND status = 'processing' AND superseded_by_event_id IS NULL;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'dispatch authorization metadata could not be persisted' USING ERRCODE = '40001';
            END IF;
            RETURN v_payload_hex || '.' || v_signature;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.issue_worker_execution_capability(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) "
        "FROM PUBLIC, storm_app, storm_worker"
    )
    op.execute("GRANT EXECUTE ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) TO storm_dispatcher")

    # 8. Update recover_expired_worker_dispatches to lock documents before outbox_events and
    # republish only pre-claim document dispatches without altering retry budget.
    op.execute(r"""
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

    # 9. Update permanently_delete_document_with_cleanup so documents row is deleted before
    # pending/processing outbox_events, satisfying fk_documents_active_ingestion_ws_event.
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.permanently_delete_document_with_cleanup(
            p_workspace_id uuid, p_document_id uuid
        ) RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            d public.documents%ROWTYPE;
            initial_projects uuid[];
            current_projects uuid[];
            locked_count integer := 0;
            project_row record;
            cleanup jsonb;
        BEGIN
            IF session_user <> 'storm_app'
               OR p_workspace_id IS NULL OR p_document_id IS NULL
               OR public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'authorized workspace document deletion required' USING ERRCODE='42501';
            END IF;

            SELECT * INTO d FROM public.documents
             WHERE id=p_document_id AND workspace_id=p_workspace_id AND deleted_at IS NULL;
            IF NOT FOUND THEN RAISE EXCEPTION 'document not found in workspace' USING ERRCODE='P0002'; END IF;

            SELECT array_agg(project_id ORDER BY project_id) INTO initial_projects
              FROM (
                    SELECT DISTINCT project_id FROM public.document_project_associations
                     WHERE workspace_id=p_workspace_id AND document_id=p_document_id
                    UNION SELECT d.project_id
              ) associated;

            FOR project_row IN
                SELECT id FROM public.projects
                 WHERE workspace_id=p_workspace_id AND id=ANY(initial_projects)
                 ORDER BY id FOR UPDATE
            LOOP
                locked_count := locked_count + 1;
            END LOOP;
            IF locked_count <> cardinality(initial_projects) THEN
                RAISE EXCEPTION 'document project context changed' USING ERRCODE='40001';
            END IF;

            SELECT * INTO d FROM public.documents
             WHERE id=p_document_id AND workspace_id=p_workspace_id AND deleted_at IS NULL
             FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'document not found in workspace' USING ERRCODE='P0002'; END IF;
            IF d.parsing_status='processing' OR d.active_ingestion_claim_id IS NOT NULL THEN
                RAISE EXCEPTION 'document ingestion is processing' USING ERRCODE='23514';
            END IF;

            SELECT array_agg(project_id ORDER BY project_id) INTO current_projects
              FROM (
                    SELECT DISTINCT project_id FROM public.document_project_associations
                     WHERE workspace_id=p_workspace_id AND document_id=p_document_id
                    UNION SELECT d.project_id
              ) associated;
            IF current_projects IS DISTINCT FROM initial_projects THEN
                RAISE EXCEPTION 'document project associations changed' USING ERRCODE='40001';
            END IF;

            IF EXISTS (SELECT 1 FROM public.research_execution_corpus_documents
                        WHERE workspace_id=p_workspace_id AND document_id=p_document_id)
               OR EXISTS (SELECT 1 FROM public.research_checkpoints
                        WHERE workspace_id=p_workspace_id AND payload_json::text LIKE '%' || p_document_id::text || '%')
               OR EXISTS (SELECT 1 FROM public.citations
                        WHERE workspace_id=p_workspace_id AND document_id=p_document_id)
               OR EXISTS (SELECT 1 FROM public.research_jobs
                        WHERE workspace_id=p_workspace_id AND requires_document_corpus IS FALSE) THEN
                RAISE EXCEPTION 'document is protected by retained research' USING ERRCODE='23514';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.research_jobs j
                JOIN public.document_project_associations a
                  ON a.workspace_id=j.workspace_id AND a.project_id=j.project_id
                WHERE a.workspace_id=p_workspace_id AND a.document_id=p_document_id
                  AND j.status IN ('queued','dispatching','running','cancel_requested')
            ) THEN
                RAISE EXCEPTION 'document is protected by active research' USING ERRCODE='23514';
            END IF;
            IF d.sha256_checksum IS NULL OR d.sha256_checksum !~ '^[0-9a-f]{64}$'
               OR d.file_type !~ '^[a-z0-9]{1,16}$'
               OR d.s3_key <> 'documents/' || d.workspace_id::text || '/' || d.project_id::text || '/' || d.id::text || '.' || d.file_type THEN
                RAISE EXCEPTION 'document storage identity is not canonical' USING ERRCODE='23514';
            END IF;

            cleanup := public.create_document_cleanup_obligation(p_document_id);
            DELETE FROM public.document_project_associations
             WHERE workspace_id=p_workspace_id AND document_id=p_document_id;
            DELETE FROM public.document_chunks
             WHERE workspace_id=p_workspace_id AND document_id=p_document_id;
            DELETE FROM public.documents WHERE id=p_document_id AND workspace_id=p_workspace_id;
            IF NOT FOUND THEN RAISE EXCEPTION 'document deletion lost its locked target' USING ERRCODE='40001'; END IF;
            DELETE FROM public.outbox_events
             WHERE workspace_id=p_workspace_id AND aggregate_type='documents'
               AND aggregate_id=p_document_id AND event_type='document.ingest'
               AND status IN ('pending','processing');
            RETURN cleanup || pg_catalog.jsonb_build_object(
                'document_id',p_document_id,'status','pending',
                'associated_project_ids',pg_catalog.to_jsonb(initial_projects)
            );
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION public.permanently_delete_document_with_cleanup(uuid,uuid) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.permanently_delete_document_with_cleanup(uuid,uuid) "
        "FROM PUBLIC, storm_dispatcher, storm_worker"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.permanently_delete_document_with_cleanup(uuid,uuid) "
        "TO storm_app"
    )

    # 10. Update worker_execution_scope() and establish_worker_execution_context().
    op.execute(r"""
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
    """)
    op.execute("ALTER FUNCTION public.worker_execution_scope() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.worker_execution_scope() FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.worker_execution_scope() TO storm_worker, storm_schema_owner")

    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.establish_worker_execution_context(p_capability text, p_task_id text)
        RETURNS text
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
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
                    IF v_job.current_dispatch_event_id IS DISTINCT FROM v_event.id
                       OR v_event.superseded_by_event_id IS NOT NULL
                       OR v_event.authorized_task_id IS DISTINCT FROM p_task_id::uuid
                       OR v_event.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
                       OR v_event.capability_expires_at IS NULL
                       OR pg_catalog.date_part('epoch', v_event.capability_expires_at)::bigint <> (c->>'exp')::bigint
                       OR v_job.attempt_count <> (c->>'generation')::integer
                       OR (c->>'exp')::bigint < v_now THEN
                        RAISE EXCEPTION 'pre-claim capability is expired, superseded, or stale' USING ERRCODE = '42501';
                    END IF;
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
                IF NOT FOUND
                   OR v_event.aggregate_type <> 'documents'
                   OR v_event.event_type <> 'document.ingest'
                   OR v_event.aggregate_id <> v_doc.id
                   OR v_doc.active_ingestion_event_id IS DISTINCT FROM v_event.id
                   OR v_event.superseded_by_event_id IS NOT NULL
                   OR v_event.authorized_task_id IS DISTINCT FROM p_task_id::uuid
                   OR v_event.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
                   OR v_event.capability_expires_at IS NULL
                   OR pg_catalog.date_part('epoch', v_event.capability_expires_at)::bigint <> (c->>'exp')::bigint THEN
                    RAISE EXCEPTION 'document dispatch is expired, superseded, or bound to another task' USING ERRCODE = '42501';
                END IF;
                IF (c->>'exp')::bigint >= v_now THEN
                    IF NOT (
                        (
                            v_doc.parsing_status IN ('pending', 'failed')
                            AND v_doc.active_ingestion_claim_id IS NULL
                            AND v_doc.ingestion_retry_count = 0
                            AND v_doc.pending_ingestion_retry_token_hash IS NULL
                            AND v_doc.ingestion_generation = (c->>'generation')::integer
                        ) OR (
                            v_doc.parsing_status = 'failed'
                            AND v_doc.active_ingestion_claim_id IS NULL
                            AND v_doc.ingestion_retry_count BETWEEN 1 AND 2
                            AND v_doc.pending_ingestion_retry_token_hash IS NOT NULL
                            AND v_doc.ingestion_generation = (c->>'generation')::integer + v_doc.ingestion_retry_count
                        ) OR (
                            v_doc.parsing_status = 'processing'
                            AND v_doc.active_ingestion_claim_id IS NOT NULL
                            AND v_doc.ingestion_generation = (c->>'generation')::integer + 1 + v_doc.ingestion_retry_count
                        )
                    ) THEN
                        RAISE EXCEPTION 'document ingestion authorization is consumed, completed, or exhausted'
                            USING ERRCODE = '42501';
                    END IF;
                END IF;
            ELSE
                RAISE EXCEPTION 'unsupported worker capability purpose' USING ERRCODE = '42501';
            END IF;

            IF (c->>'exp')::bigint < v_now THEN
                IF c->>'purpose' = 'research_job' THEN
                    IF v_job.status NOT IN ('running', 'cancel_requested')
                       OR v_job.celery_task_id <> p_task_id
                       OR v_job.attempt_count <> (c->>'generation')::integer + 1 THEN
                        RAISE EXCEPTION 'expired worker capability cannot be renewed' USING ERRCODE = '42501';
                    END IF;
                ELSIF c->>'purpose' = 'document_ingest' THEN
                    IF v_doc.parsing_status <> 'processing'
                       OR v_doc.active_ingestion_claim_id IS NULL
                       OR v_doc.ingestion_generation <> (c->>'generation')::integer + 1 + v_doc.ingestion_retry_count THEN
                        RAISE EXCEPTION 'expired document capability cannot be renewed' USING ERRCODE = '42501';
                    END IF;
                ELSE
                    RAISE EXCEPTION 'unsupported worker capability renewal' USING ERRCODE = '42501';
                END IF;
                UPDATE public.outbox_events
                   SET capability_expires_at = pg_catalog.to_timestamp(v_now + 86400),
                       updated_at = pg_catalog.clock_timestamp()
                 WHERE id = v_event.id AND workspace_id = v_ws
                   AND authorized_task_id = p_task_id::uuid
                   AND superseded_by_event_id IS NULL
                   AND status IN ('processing', 'published');
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'worker dispatch identity changed during capability renewal' USING ERRCODE = '40001';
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
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.establish_worker_execution_context(text,text) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.establish_worker_execution_context(text,text) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.establish_worker_execution_context(text,text) TO storm_worker")

    # 11. Active claim fencing for document_chunks and restricted worker ingestion transitions.
    op.execute(r"""
        CREATE FUNCTION public.worker_document_claim_active(p_workspace_id uuid, p_document_id uuid)
        RETURNS boolean
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            v_lease private_security.document_claim_sessions%ROWTYPE;
            v_doc public.documents%ROWTYPE;
        BEGIN
            c := public.worker_execution_scope();
            IF c IS NULL
               OR c->>'purpose' <> 'document_ingest'
               OR c->>'workspace_id' <> p_workspace_id::text
               OR c->>'document_id' <> p_document_id::text THEN
                RETURN false;
            END IF;
            SELECT * INTO v_lease
              FROM private_security.document_claim_sessions
             WHERE transaction_id = pg_catalog.txid_current()
               AND workspace_id = p_workspace_id
               AND document_id = p_document_id;
            IF NOT FOUND
               OR v_lease.event_id::text <> c->>'event_id'
               OR v_lease.task_id::text <> c->>'task_id' THEN
                RETURN false;
            END IF;
            SELECT * INTO v_doc
              FROM public.documents
             WHERE workspace_id = p_workspace_id
               AND id = p_document_id;
            IF NOT FOUND
               OR v_doc.deleted_at IS NOT NULL
               OR v_doc.parsing_status <> 'processing'
               OR v_doc.active_ingestion_claim_id IS DISTINCT FROM v_lease.claim_id
               OR v_doc.active_ingestion_event_id IS DISTINCT FROM v_lease.event_id
               OR v_doc.ingestion_generation IS DISTINCT FROM v_lease.generation THEN
                RETURN false;
            END IF;
            RETURN true;
        EXCEPTION WHEN OTHERS THEN
            RETURN false;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.worker_document_claim_active(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.worker_document_claim_active(uuid,uuid) "
        "FROM PUBLIC, storm_app, storm_dispatcher"
    )
    op.execute("GRANT EXECUTE ON FUNCTION public.worker_document_claim_active(uuid,uuid) TO storm_worker, storm_schema_owner")

    op.execute("DROP POLICY IF EXISTS documents_worker_ingest_policy ON public.documents")
    op.execute("""
        CREATE POLICY documents_worker_ingest_policy ON public.documents
        FOR SELECT TO storm_worker
        USING (
            public.worker_execution_scope()->>'purpose' = 'document_ingest'
            AND public.worker_document_allowed(workspace_id, id)
        )
    """)

    op.execute("DROP POLICY IF EXISTS document_chunks_worker_ingest_policy ON public.document_chunks")
    op.execute("""
        CREATE POLICY document_chunks_worker_ingest_policy ON public.document_chunks
        FOR SELECT TO storm_worker
        USING (
            public.worker_execution_scope()->>'purpose' = 'document_ingest'
            AND public.worker_document_allowed(workspace_id, document_id)
        )
    """)
    op.execute("""
        CREATE POLICY document_chunks_worker_ingest_write_policy ON public.document_chunks
        FOR ALL TO storm_worker
        USING (
            public.worker_document_claim_active(workspace_id, document_id)
        )
        WITH CHECK (
            public.worker_document_claim_active(workspace_id, document_id)
        )
    """)

    op.execute(r"""
        CREATE FUNCTION private_security.guard_worker_document_chunk_write()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_ws uuid;
            v_doc_id uuid;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
            END IF;
            IF TG_OP = 'DELETE' THEN
                v_ws := OLD.workspace_id;
                v_doc_id := OLD.document_id;
            ELSE
                v_ws := NEW.workspace_id;
                v_doc_id := NEW.document_id;
                IF TG_OP = 'UPDATE' AND (OLD.workspace_id IS DISTINCT FROM NEW.workspace_id OR OLD.document_id IS DISTINCT FROM NEW.document_id) THEN
                    RAISE EXCEPTION 'document chunk ownership cannot be reassigned' USING ERRCODE = '42501';
                END IF;
            END IF;
            IF public.worker_document_claim_active(v_ws, v_doc_id) IS DISTINCT FROM true THEN
                RAISE EXCEPTION 'document chunk mutation rejected without active ingestion claim' USING ERRCODE = '40001';
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.guard_worker_document_chunk_write() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.guard_worker_document_chunk_write() "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )
    op.execute("""
        CREATE TRIGGER document_chunks_worker_claim_guard
        BEFORE INSERT OR UPDATE OR DELETE ON public.document_chunks
        FOR EACH ROW EXECUTE FUNCTION private_security.guard_worker_document_chunk_write()
    """)

    # 12. Restricted atomic claim, completion, and failure+retry SECURITY DEFINER functions.
    op.execute(r"""
        CREATE FUNCTION public.claim_document_ingestion_execution(
            p_workspace_id uuid,
            p_document_id uuid,
            p_task_id uuid,
            p_retry_credential text DEFAULT NULL
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            d public.documents%ROWTYPE;
            e public.outbox_events%ROWTYPE;
            v_now timestamptz;
            v_now_epoch bigint;
            v_claim_id uuid;
            v_new_gen integer;
            v_expected_hash text;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_document_id IS NULL OR p_task_id IS NULL THEN
                RAISE EXCEPTION 'workspace, document, and task identity required' USING ERRCODE = '22023';
            END IF;
            IF public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'worker workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            c := private_security.worker_ticket_claims(false);
            IF c IS NULL
               OR c->>'purpose' <> 'document_ingest'
               OR c->>'origin' <> 'document_ingest'
               OR c->>'workspace_id' <> p_workspace_id::text
               OR c->>'document_id' <> p_document_id::text
               OR c->>'task_id' <> p_task_id::text THEN
                RAISE EXCEPTION 'document ingestion claims do not match claim request' USING ERRCODE = '42501';
            END IF;

            -- Canonical lock order: documents before outbox_events.
            SELECT * INTO d
              FROM public.documents
             WHERE workspace_id = p_workspace_id
               AND id = p_document_id
             FOR UPDATE;
            IF NOT FOUND OR d.deleted_at IS NOT NULL THEN
                RETURN pg_catalog.jsonb_build_object('claimed', false, 'reason', 'not_found_or_deleted');
            END IF;
            IF d.project_id::text <> c->>'project_id' THEN
                RAISE EXCEPTION 'document project scope mismatch' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO e
              FROM public.outbox_events
             WHERE id = (c->>'event_id')::uuid
               AND workspace_id = p_workspace_id
             FOR UPDATE;
            v_now := pg_catalog.clock_timestamp();
            v_now_epoch := pg_catalog.date_part('epoch', v_now)::bigint;
            IF NOT FOUND
               OR e.aggregate_type <> 'documents'
               OR e.event_type <> 'document.ingest'
               OR e.aggregate_id <> d.id
               OR e.status NOT IN ('processing', 'published')
               OR e.superseded_by_event_id IS NOT NULL
               OR e.authorized_task_id IS DISTINCT FROM p_task_id
               OR e.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
               OR e.capability_expires_at IS NULL
               OR pg_catalog.date_part('epoch', e.capability_expires_at)::bigint <> (c->>'exp')::bigint
               OR (c->>'exp')::bigint < v_now_epoch
               OR d.active_ingestion_event_id IS DISTINCT FROM e.id THEN
                RAISE EXCEPTION 'document ingestion dispatch is expired, superseded, or not current'
                    USING ERRCODE = '42501';
            END IF;

            IF d.parsing_status = 'completed' THEN
                RETURN pg_catalog.jsonb_build_object('claimed', false, 'reason', 'already_completed');
            END IF;
            IF d.parsing_status = 'processing' THEN
                IF p_retry_credential IS NULL
                   AND d.ingestion_retry_count = 0
                   AND d.ingestion_generation = (c->>'generation')::integer + 1 THEN
                    RETURN pg_catalog.jsonb_build_object('claimed', false, 'reason', 'already_processing');
                END IF;
                RAISE EXCEPTION 'document ingestion is already claimed or credential already consumed'
                    USING ERRCODE = '40001';
            END IF;
            IF d.parsing_status NOT IN ('pending', 'failed') OR d.active_ingestion_claim_id IS NOT NULL THEN
                RAISE EXCEPTION 'document is not in a claimable ingestion state' USING ERRCODE = '40001';
            END IF;

            IF p_retry_credential IS NULL THEN
                IF d.ingestion_retry_count <> 0
                   OR d.pending_ingestion_retry_token_hash IS NOT NULL
                   OR d.ingestion_generation IS DISTINCT FROM (c->>'generation')::integer THEN
                    RAISE EXCEPTION 'initial ingestion authorization has already been consumed or requires a retry credential'
                        USING ERRCODE = '42501';
                END IF;
            ELSE
                IF d.parsing_status <> 'failed'
                   OR d.ingestion_retry_count NOT BETWEEN 1 AND 2
                   OR d.pending_ingestion_retry_token_hash IS NULL
                   OR d.ingestion_generation IS DISTINCT FROM ((c->>'generation')::integer + d.ingestion_retry_count)
                   OR p_retry_credential !~ '^[0-9a-f]{64}$' THEN
                    RAISE EXCEPTION 'document ingestion retry credential rejected' USING ERRCODE = '42501';
                END IF;
                v_expected_hash := private_security.document_retry_credential_digest(
                    p_workspace_id,
                    p_document_id,
                    e.id,
                    p_task_id,
                    d.ingestion_generation,
                    d.ingestion_retry_count,
                    p_retry_credential
                );
                IF NOT private_security.constant_time_hex_equal(v_expected_hash, d.pending_ingestion_retry_token_hash) THEN
                    RAISE EXCEPTION 'document ingestion retry credential verification failed' USING ERRCODE = '42501';
                END IF;
            END IF;

            v_claim_id := public.gen_random_uuid();
            v_new_gen := d.ingestion_generation + 1;

            UPDATE public.documents
               SET parsing_status = 'processing',
                   ingestion_generation = v_new_gen,
                   active_ingestion_claim_id = v_claim_id,
                   pending_ingestion_retry_token_hash = NULL,
                   updated_at = v_now
             WHERE id = d.id
               AND workspace_id = d.workspace_id
               AND deleted_at IS NULL
               AND parsing_status IN ('pending', 'failed')
               AND active_ingestion_claim_id IS NULL
               AND active_ingestion_event_id = e.id
               AND ingestion_generation = d.ingestion_generation
               AND ingestion_retry_count = d.ingestion_retry_count;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'document ingestion claim contention' USING ERRCODE = '40001';
            END IF;

            DELETE FROM private_security.document_claim_sessions
             WHERE transaction_id < pg_catalog.txid_current() - 10000;

            INSERT INTO private_security.document_claim_sessions (
                transaction_id, workspace_id, document_id, claim_id, event_id, task_id, generation
            ) VALUES (
                pg_catalog.txid_current(), p_workspace_id, p_document_id, v_claim_id, e.id, p_task_id, v_new_gen
            )
            ON CONFLICT (transaction_id, workspace_id, document_id)
            DO UPDATE SET claim_id = EXCLUDED.claim_id,
                          event_id = EXCLUDED.event_id,
                          task_id = EXCLUDED.task_id,
                          generation = EXCLUDED.generation;

            RETURN pg_catalog.jsonb_build_object(
                'claimed', true,
                'claim_id', v_claim_id,
                'claimed_at', v_now,
                'generation', v_new_gen,
                'retry_count', d.ingestion_retry_count,
                'project_id', d.project_id,
                'file_type', d.file_type,
                'title', d.title,
                'original_filename', d.original_filename
            );
        END;
        $function$
    """)

    op.execute(r"""
        CREATE FUNCTION public.begin_document_ingestion_completion(
            p_workspace_id uuid,
            p_document_id uuid,
            p_claim_id uuid
        )
        RETURNS boolean
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            d public.documents%ROWTYPE;
            e public.outbox_events%ROWTYPE;
            v_now_epoch bigint;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_document_id IS NULL OR p_claim_id IS NULL THEN
                RAISE EXCEPTION 'workspace, document, and claim identity required' USING ERRCODE = '22023';
            END IF;
            IF public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'worker workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            c := private_security.worker_ticket_claims(false);
            IF c IS NULL
               OR c->>'purpose' <> 'document_ingest'
               OR c->>'workspace_id' <> p_workspace_id::text
               OR c->>'document_id' <> p_document_id::text THEN
                RAISE EXCEPTION 'document ingestion completion scope rejected' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO d
              FROM public.documents
             WHERE workspace_id = p_workspace_id
               AND id = p_document_id
             FOR UPDATE;
            IF NOT FOUND OR d.deleted_at IS NOT NULL THEN
                RETURN false;
            END IF;

            SELECT * INTO e
              FROM public.outbox_events
             WHERE id = (c->>'event_id')::uuid
               AND workspace_id = p_workspace_id
             FOR UPDATE;
            v_now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            IF NOT FOUND
               OR e.aggregate_type <> 'documents'
               OR e.event_type <> 'document.ingest'
               OR e.aggregate_id <> d.id
               OR e.status NOT IN ('processing', 'published')
               OR e.superseded_by_event_id IS NOT NULL
               OR e.authorized_task_id::text IS DISTINCT FROM c->>'task_id'
               OR e.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
               OR e.capability_expires_at IS NULL
               OR pg_catalog.date_part('epoch', e.capability_expires_at)::bigint <> (c->>'exp')::bigint
               OR (c->>'exp')::bigint < v_now_epoch
               OR d.active_ingestion_event_id IS DISTINCT FROM e.id
               OR d.parsing_status <> 'processing'
               OR d.active_ingestion_claim_id IS DISTINCT FROM p_claim_id
               OR d.ingestion_generation IS DISTINCT FROM ((c->>'generation')::integer + 1 + d.ingestion_retry_count) THEN
                RAISE EXCEPTION 'document ingestion claim is stale or no longer owned' USING ERRCODE = '40001';
            END IF;

            INSERT INTO private_security.document_claim_sessions (
                transaction_id, workspace_id, document_id, claim_id, event_id, task_id, generation
            ) VALUES (
                pg_catalog.txid_current(),
                p_workspace_id,
                p_document_id,
                p_claim_id,
                e.id,
                e.authorized_task_id,
                d.ingestion_generation
            )
            ON CONFLICT (transaction_id, workspace_id, document_id)
            DO UPDATE SET claim_id = EXCLUDED.claim_id,
                          event_id = EXCLUDED.event_id,
                          task_id = EXCLUDED.task_id,
                          generation = EXCLUDED.generation;
            RETURN true;
        END;
        $function$
    """)

    op.execute(r"""
        CREATE FUNCTION public.complete_document_ingestion_execution(
            p_workspace_id uuid,
            p_document_id uuid,
            p_claim_id uuid
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            d public.documents%ROWTYPE;
            e public.outbox_events%ROWTYPE;
            v_lease private_security.document_claim_sessions%ROWTYPE;
            v_now timestamptz;
            v_now_epoch bigint;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_document_id IS NULL OR p_claim_id IS NULL THEN
                RAISE EXCEPTION 'workspace, document, and claim identity required' USING ERRCODE = '22023';
            END IF;
            IF public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'worker workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            c := private_security.worker_ticket_claims(false);
            IF c IS NULL
               OR c->>'purpose' <> 'document_ingest'
               OR c->>'workspace_id' <> p_workspace_id::text
               OR c->>'document_id' <> p_document_id::text THEN
                RAISE EXCEPTION 'document ingestion completion scope rejected' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_lease
              FROM private_security.document_claim_sessions
             WHERE transaction_id = pg_catalog.txid_current()
               AND workspace_id = p_workspace_id
               AND document_id = p_document_id
               AND claim_id = p_claim_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'document completion requires an active verified claim session' USING ERRCODE = '40001';
            END IF;

            SELECT * INTO d
              FROM public.documents
             WHERE workspace_id = p_workspace_id
               AND id = p_document_id
             FOR UPDATE;
            SELECT * INTO e
              FROM public.outbox_events
             WHERE id = (c->>'event_id')::uuid
               AND workspace_id = p_workspace_id
             FOR UPDATE;
            v_now := pg_catalog.clock_timestamp();
            v_now_epoch := pg_catalog.date_part('epoch', v_now)::bigint;
            IF d.id IS NULL OR d.deleted_at IS NOT NULL OR e.id IS NULL
               OR e.aggregate_type <> 'documents'
               OR e.event_type <> 'document.ingest'
               OR e.aggregate_id <> d.id
               OR e.status NOT IN ('processing', 'published')
               OR e.superseded_by_event_id IS NOT NULL
               OR e.authorized_task_id IS DISTINCT FROM (c->>'task_id')::uuid
               OR e.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
               OR e.capability_expires_at IS NULL
               OR pg_catalog.date_part('epoch', e.capability_expires_at)::bigint <> (c->>'exp')::bigint
               OR (c->>'exp')::bigint < v_now_epoch
               OR d.active_ingestion_event_id IS DISTINCT FROM e.id
               OR d.parsing_status <> 'processing'
               OR d.active_ingestion_claim_id IS DISTINCT FROM p_claim_id
               OR d.ingestion_generation IS DISTINCT FROM v_lease.generation
               OR d.ingestion_generation IS DISTINCT FROM ((c->>'generation')::integer + 1 + d.ingestion_retry_count) THEN
                RAISE EXCEPTION 'document ingestion claim is stale or no longer owned' USING ERRCODE = '40001';
            END IF;

            UPDATE public.documents
               SET parsing_status = 'completed',
                   active_ingestion_claim_id = NULL,
                   pending_ingestion_retry_token_hash = NULL,
                   updated_at = v_now
             WHERE id = d.id
               AND workspace_id = d.workspace_id
               AND deleted_at IS NULL
               AND parsing_status = 'processing'
               AND active_ingestion_claim_id = p_claim_id
               AND active_ingestion_event_id = e.id
               AND ingestion_generation = d.ingestion_generation;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'document ingestion completion lost its claim fence' USING ERRCODE = '40001';
            END IF;

            RETURN pg_catalog.jsonb_build_object(
                'completed_at', v_now,
                'project_id', d.project_id,
                'title', d.title,
                'original_filename', d.original_filename
            );
        END;
        $function$
    """)

    op.execute(r"""
        CREATE FUNCTION public.fail_document_ingestion_execution(
            p_workspace_id uuid,
            p_document_id uuid,
            p_task_id uuid,
            p_claim_id uuid,
            p_request_retry boolean DEFAULT false
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            d public.documents%ROWTYPE;
            e public.outbox_events%ROWTYPE;
            v_now timestamptz;
            v_now_epoch bigint;
            v_issue_retry boolean := false;
            v_next_retry_count integer;
            v_raw_credential text := NULL;
            v_token_hash text := NULL;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_document_id IS NULL OR p_task_id IS NULL OR p_claim_id IS NULL THEN
                RAISE EXCEPTION 'workspace, document, task, and claim identity required' USING ERRCODE = '22023';
            END IF;
            IF public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'worker workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            c := private_security.worker_ticket_claims(false);
            IF c IS NULL
               OR c->>'purpose' <> 'document_ingest'
               OR c->>'origin' <> 'document_ingest'
               OR c->>'workspace_id' <> p_workspace_id::text
               OR c->>'document_id' <> p_document_id::text
               OR c->>'task_id' <> p_task_id::text THEN
                RAISE EXCEPTION 'document ingestion failure scope rejected' USING ERRCODE = '42501';
            END IF;

            -- Canonical lock order: documents before outbox_events.
            SELECT * INTO d
              FROM public.documents
             WHERE workspace_id = p_workspace_id
               AND id = p_document_id
             FOR UPDATE;
            IF NOT FOUND OR d.deleted_at IS NOT NULL THEN
                RETURN pg_catalog.jsonb_build_object(
                    'transitioned', false,
                    'retry_authorized', false,
                    'reason', 'not_found_or_deleted'
                );
            END IF;

            SELECT * INTO e
              FROM public.outbox_events
             WHERE id = (c->>'event_id')::uuid
               AND workspace_id = p_workspace_id
             FOR UPDATE;
            v_now := pg_catalog.clock_timestamp();
            v_now_epoch := pg_catalog.date_part('epoch', v_now)::bigint;
            IF NOT FOUND
               OR e.aggregate_type <> 'documents'
               OR e.event_type <> 'document.ingest'
               OR e.aggregate_id <> d.id
               OR e.status NOT IN ('processing', 'published')
               OR e.superseded_by_event_id IS NOT NULL
               OR e.authorized_task_id IS DISTINCT FROM p_task_id
               OR e.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
               OR e.capability_expires_at IS NULL
               OR pg_catalog.date_part('epoch', e.capability_expires_at)::bigint <> (c->>'exp')::bigint
               OR (c->>'exp')::bigint < v_now_epoch
               OR d.active_ingestion_event_id IS DISTINCT FROM e.id
               OR d.parsing_status <> 'processing'
               OR d.active_ingestion_claim_id IS DISTINCT FROM p_claim_id
               OR d.ingestion_generation IS DISTINCT FROM ((c->>'generation')::integer + 1 + d.ingestion_retry_count) THEN
                RAISE EXCEPTION 'document ingestion claim is stale or no longer owned' USING ERRCODE = '40001';
            END IF;

            v_issue_retry := (p_request_retry IS TRUE) AND (d.ingestion_retry_count < 2);
            IF v_issue_retry THEN
                v_next_retry_count := d.ingestion_retry_count + 1;
                v_raw_credential := pg_catalog.encode(public.gen_random_bytes(32), 'hex');
                v_token_hash := private_security.document_retry_credential_digest(
                    p_workspace_id,
                    p_document_id,
                    e.id,
                    p_task_id,
                    d.ingestion_generation,
                    v_next_retry_count,
                    v_raw_credential
                );
            ELSE
                v_next_retry_count := d.ingestion_retry_count;
                v_raw_credential := NULL;
                v_token_hash := NULL;
            END IF;

            UPDATE public.documents
               SET parsing_status = 'failed',
                   active_ingestion_claim_id = NULL,
                   ingestion_retry_count = v_next_retry_count,
                   pending_ingestion_retry_token_hash = v_token_hash,
                   updated_at = v_now
             WHERE id = d.id
               AND workspace_id = d.workspace_id
               AND deleted_at IS NULL
               AND parsing_status = 'processing'
               AND active_ingestion_claim_id = p_claim_id
               AND active_ingestion_event_id = e.id
               AND ingestion_generation = d.ingestion_generation
               AND ingestion_retry_count = d.ingestion_retry_count;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'document ingestion failure transition contention' USING ERRCODE = '40001';
            END IF;

            INSERT INTO private_security.document_claim_sessions (
                transaction_id, workspace_id, document_id, claim_id, event_id, task_id, generation
            ) VALUES (
                pg_catalog.txid_current(),
                p_workspace_id,
                p_document_id,
                p_claim_id,
                e.id,
                p_task_id,
                d.ingestion_generation
            )
            ON CONFLICT (transaction_id, workspace_id, document_id)
            DO UPDATE SET claim_id = EXCLUDED.claim_id,
                          event_id = EXCLUDED.event_id,
                          task_id = EXCLUDED.task_id,
                          generation = EXCLUDED.generation;

            RETURN pg_catalog.jsonb_build_object(
                'transitioned', true,
                'failed_at', v_now,
                'project_id', d.project_id,
                'title', d.title,
                'original_filename', d.original_filename,
                'retry_authorized', v_issue_retry,
                'retry_count', v_next_retry_count,
                'retry_credential', v_raw_credential
            );
        END;
        $function$
    """)

    for signature in (
        "claim_document_ingestion_execution(uuid,uuid,uuid,text)",
        "begin_document_ingestion_completion(uuid,uuid,uuid)",
        "complete_document_ingestion_execution(uuid,uuid,uuid)",
        "fail_document_ingestion_execution(uuid,uuid,uuid,uuid,boolean)",
    ):
        op.execute(f"ALTER FUNCTION public.{signature} OWNER TO storm_schema_owner")
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC, storm_app, storm_dispatcher")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO storm_worker")

    # 13. Fence document Activity inserts to verified claim transactions and activate
    # transactional document.indexed notification provenance (document.processing_failed remains dormant).
    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.validate_activity_event_insert()
        RETURNS trigger LANGUAGE plpgsql VOLATILE
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            scope jsonb;
            resource_exists boolean := false;
            project_exists boolean := true;
            v_lease private_security.document_claim_sessions%ROWTYPE;
            v_doc public.documents%ROWTYPE;
        BEGIN
            IF session_user = 'storm_app' THEN
                IF public.current_authorized_workspace_id() IS DISTINCT FROM NEW.workspace_id THEN
                    RAISE EXCEPTION 'Activity workspace authorization rejected' USING ERRCODE='42501';
                END IF;
                IF NEW.event_type IN (
                    'research.started','research.completed','research.failed','research.cancelled','research.report_generated',
                    'document.processing_started','document.indexed','document.processing_failed'
                ) THEN
                    RAISE EXCEPTION 'Activity worker lifecycle event cannot be written by application role' USING ERRCODE='42501';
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
                IF NEW.resource_type = 'document' THEN
                    SELECT * INTO v_lease
                      FROM private_security.document_claim_sessions
                     WHERE transaction_id = pg_catalog.txid_current()
                       AND workspace_id = NEW.workspace_id
                       AND document_id = NEW.resource_id;
                    SELECT * INTO v_doc
                      FROM public.documents
                     WHERE workspace_id = NEW.workspace_id
                       AND id = NEW.resource_id;
                    IF v_lease.document_id IS NULL OR v_doc.id IS NULL
                       OR v_doc.deleted_at IS NOT NULL
                       OR v_lease.event_id::text <> scope->>'event_id'
                       OR v_lease.task_id::text <> scope->>'task_id'
                       OR v_doc.active_ingestion_event_id IS DISTINCT FROM v_lease.event_id
                       OR v_doc.ingestion_generation IS DISTINCT FROM v_lease.generation
                       OR NOT (
                           (NEW.event_type = 'document.processing_started' AND v_doc.parsing_status = 'processing' AND v_doc.active_ingestion_claim_id = v_lease.claim_id)
                           OR (NEW.event_type = 'document.indexed' AND v_doc.parsing_status = 'completed' AND v_doc.active_ingestion_claim_id IS NULL)
                           OR (NEW.event_type = 'document.processing_failed' AND v_doc.parsing_status = 'failed' AND v_doc.active_ingestion_claim_id IS NULL)
                       ) THEN
                        RAISE EXCEPTION 'Activity document event does not match a verified active claim transition'
                            USING ERRCODE = '42501';
                    END IF;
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

    op.execute("""
        ALTER TABLE private_security.notification_transition_proofs
        DROP CONSTRAINT IF EXISTS notification_transition_proofs_resource_type_check,
        DROP CONSTRAINT IF EXISTS notification_transition_proofs_event_type_check,
        ADD CONSTRAINT notification_transition_proofs_resource_type_check
            CHECK (resource_type IN ('research_job', 'document')),
        ADD CONSTRAINT notification_transition_proofs_event_type_check
            CHECK (event_type IN ('research.completed', 'research.failed', 'research.cancelled', 'document.indexed'))
    """)

    op.execute(r"""
        CREATE OR REPLACE FUNCTION private_security.finish_notification_transition_if_ready(
            p_workspace_id uuid, p_resource_id uuid, p_event_type text
        ) RETURNS void
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            proof private_security.notification_transition_proofs%ROWTYPE;
            previous_internal_dispatcher text;
            v_resource_type text;
        BEGIN
            v_resource_type := CASE
                WHEN p_event_type = 'document.indexed' THEN 'document'
                ELSE 'research_job'
            END;
            SELECT * INTO proof
              FROM private_security.notification_transition_proofs
             WHERE transaction_id = pg_catalog.txid_current()
               AND workspace_id = p_workspace_id
               AND resource_type = v_resource_type
               AND resource_id = p_resource_id
               AND event_type = p_event_type
             FOR UPDATE;
            IF NOT FOUND OR NOT proof.activity_seen OR NOT proof.transition_seen THEN
                RETURN;
            END IF;
            previous_internal_dispatcher := pg_catalog.current_setting('app.is_internal_dispatcher', true);
            PERFORM public.create_notification_delivery_obligation(proof.activity_event_id, false);
            IF session_user = 'storm_dispatcher' THEN
                PERFORM pg_catalog.set_config(
                    'app.is_internal_dispatcher', COALESCE(previous_internal_dispatcher, ''), true
                );
            END IF;
            DELETE FROM private_security.notification_transition_proofs
             WHERE transaction_id = proof.transaction_id
               AND workspace_id = proof.workspace_id
               AND resource_type = proof.resource_type
               AND resource_id = proof.resource_id
               AND event_type = proof.event_type
               AND activity_event_id = proof.activity_event_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification transition proof consumption failed' USING ERRCODE = '40001';
            END IF;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.finish_notification_transition_if_ready(uuid,uuid,text) OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.finish_notification_transition_if_ready(uuid,uuid,text) "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )

    op.execute(r"""
        CREATE FUNCTION private_security.capture_notification_document_transition()
        RETURNS trigger
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_lease private_security.document_claim_sessions%ROWTYPE;
            v_scope jsonb;
        BEGIN
            IF NEW.parsing_status <> 'completed' OR OLD.parsing_status = NEW.parsing_status THEN
                RETURN NEW;
            END IF;
            IF session_user <> 'storm_worker' OR current_user <> 'storm_schema_owner'
               OR OLD.parsing_status <> 'processing'
               OR NEW.deleted_at IS NOT NULL THEN
                RAISE EXCEPTION 'document indexing notification transition is not authorized' USING ERRCODE = '42501';
            END IF;
            v_scope := public.worker_execution_scope();
            SELECT * INTO v_lease
              FROM private_security.document_claim_sessions
             WHERE transaction_id = pg_catalog.txid_current()
               AND workspace_id = NEW.workspace_id
               AND document_id = NEW.id;
            IF v_scope IS NULL OR v_scope->>'purpose' <> 'document_ingest'
               OR v_scope->>'workspace_id' <> NEW.workspace_id::text
               OR v_scope->>'document_id' <> NEW.id::text
               OR v_lease.document_id IS NULL
               OR OLD.active_ingestion_claim_id IS DISTINCT FROM v_lease.claim_id
               OR NEW.active_ingestion_claim_id IS NOT NULL
               OR NEW.active_ingestion_event_id IS DISTINCT FROM v_lease.event_id
               OR NEW.ingestion_generation IS DISTINCT FROM v_lease.generation THEN
                RAISE EXCEPTION 'document indexing transition is not bound to verified active claim' USING ERRCODE = '42501';
            END IF;

            INSERT INTO private_security.notification_transition_proofs (
                transaction_id, workspace_id, resource_type, resource_id, event_type,
                generation, activity_event_id, activity_seen, transition_seen
            ) VALUES (
                pg_catalog.txid_current(), NEW.workspace_id, 'document', NEW.id,
                'document.indexed', NEW.ingestion_generation, NULL, false, true
            )
            ON CONFLICT (transaction_id, workspace_id, resource_type, resource_id, event_type)
            DO UPDATE SET transition_seen = true
             WHERE private_security.notification_transition_proofs.generation = EXCLUDED.generation
               AND NOT private_security.notification_transition_proofs.transition_seen;

            PERFORM private_security.finish_notification_transition_if_ready(
                NEW.workspace_id, NEW.id, 'document.indexed'
            );
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.capture_notification_document_transition() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.capture_notification_document_transition() "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )
    op.execute("""
        CREATE TRIGGER document_notification_provenance
        AFTER UPDATE OF parsing_status ON public.documents
        FOR EACH ROW EXECUTE FUNCTION private_security.capture_notification_document_transition()
    """)

    op.execute(r"""
        CREATE FUNCTION private_security.capture_notification_document_activity()
        RETURNS trigger
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_scope jsonb;
            v_doc public.documents%ROWTYPE;
            v_lease private_security.document_claim_sessions%ROWTYPE;
        BEGIN
            IF NEW.event_type <> 'document.indexed' THEN
                RETURN NEW;
            END IF;
            IF NEW.category <> 'documents' OR NEW.resource_type <> 'document' OR NEW.actor_type <> 'worker' THEN
                RAISE EXCEPTION 'document.indexed notification Activity contract rejected' USING ERRCODE = '42501';
            END IF;
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'document.indexed notification requires worker execution provenance' USING ERRCODE = '42501';
            END IF;

            v_scope := public.worker_execution_scope();
            SELECT * INTO v_doc
              FROM public.documents
             WHERE id = NEW.resource_id
               AND workspace_id = NEW.workspace_id;
            SELECT * INTO v_lease
              FROM private_security.document_claim_sessions
             WHERE transaction_id = pg_catalog.txid_current()
               AND workspace_id = NEW.workspace_id
               AND document_id = NEW.resource_id;
            IF v_scope IS NULL OR v_scope->>'purpose' <> 'document_ingest'
               OR v_scope->>'workspace_id' <> NEW.workspace_id::text
               OR v_scope->>'document_id' <> NEW.resource_id::text
               OR v_doc.id IS NULL OR v_doc.deleted_at IS NOT NULL
               OR v_doc.parsing_status <> 'completed'
               OR v_doc.active_ingestion_claim_id IS NOT NULL
               OR v_lease.document_id IS NULL
               OR v_doc.active_ingestion_event_id IS DISTINCT FROM v_lease.event_id
               OR v_doc.ingestion_generation IS DISTINCT FROM v_lease.generation THEN
                RAISE EXCEPTION 'document.indexed notification Activity is not bound to verified completion'
                    USING ERRCODE = '42501';
            END IF;

            INSERT INTO private_security.notification_transition_proofs (
                transaction_id, workspace_id, resource_type, resource_id, event_type,
                generation, activity_event_id, activity_seen, transition_seen
            ) VALUES (
                pg_catalog.txid_current(), NEW.workspace_id, 'document', NEW.resource_id,
                'document.indexed', v_doc.ingestion_generation, NEW.id, true, false
            )
            ON CONFLICT (transaction_id, workspace_id, resource_type, resource_id, event_type)
            DO UPDATE SET activity_event_id = EXCLUDED.activity_event_id,
                          activity_seen = true
             WHERE private_security.notification_transition_proofs.generation = EXCLUDED.generation
               AND private_security.notification_transition_proofs.activity_event_id IS NULL;

            IF NOT EXISTS (
                SELECT 1 FROM private_security.notification_transition_proofs
                 WHERE transaction_id = pg_catalog.txid_current()
                   AND workspace_id = NEW.workspace_id
                   AND resource_type = 'document'
                   AND resource_id = NEW.resource_id
                   AND event_type = 'document.indexed'
                   AND generation = v_doc.ingestion_generation
                   AND activity_event_id = NEW.id
                   AND activity_seen
            ) THEN
                RAISE EXCEPTION 'document.indexed notification proof conflicts with completion transition'
                    USING ERRCODE = '23505';
            END IF;

            PERFORM private_security.finish_notification_transition_if_ready(
                NEW.workspace_id, NEW.resource_id, 'document.indexed'
            );
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.capture_notification_document_activity() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.capture_notification_document_activity() "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )
    op.execute("""
        CREATE TRIGGER activity_event_document_notification_provenance
        AFTER INSERT ON public.activity_events
        FOR EACH ROW EXECUTE FUNCTION private_security.capture_notification_document_activity()
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    has_fenced_state = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM public.documents "
        "WHERE ingestion_generation > 0 OR active_ingestion_event_id IS NOT NULL "
        "OR active_ingestion_claim_id IS NOT NULL OR ingestion_retry_count > 0 "
        "OR pending_ingestion_retry_token_hash IS NOT NULL)"
    )).scalar_one()
    if has_fenced_state:
        raise RuntimeError(
            "Cannot downgrade 0036 while documents hold durable ingestion execution fencing "
            "or retry authorization state."
        )
    has_doc_notifications = op.get_bind().execute(sa.text(
        "SELECT EXISTS ("
        "SELECT 1 FROM public.notification_delivery_operations o "
        "JOIN public.activity_events ae ON ae.id = o.activity_event_id "
        "WHERE ae.event_type IN ('document.indexed', 'document.processing_failed')"
        ")"
    )).scalar_one()
    if has_doc_notifications:
        raise RuntimeError(
            "Cannot downgrade 0036 while document notification delivery obligations exist."
        )
    raise RuntimeError(
        "Migration 0036 is forward-only: execution fencing, privilege restrictions, and "
        "notification provenance triggers require a separately approved forward migration."
    )
