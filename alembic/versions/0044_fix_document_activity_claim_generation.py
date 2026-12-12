"""Align document activity validation with post-claim generation leases.

Revision ID: 0044_fix_document_activity_claim_generation
Revises: 0043_durable_capacity_dispatch_recovery
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0044_fix_document_activity_claim_generation"
down_revision: Union[str, None] = "0043_durable_capacity_dispatch_recovery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FUNCTION_SIGNATURE = "public.validate_document_activity_claim(uuid,uuid,text)"


def _install_function(definition: str) -> None:
    op.execute(definition)
    op.execute(f"ALTER FUNCTION {_FUNCTION_SIGNATURE} OWNER TO storm_schema_owner")
    op.execute(
        f"REVOKE ALL ON FUNCTION {_FUNCTION_SIGNATURE} "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION {_FUNCTION_SIGNATURE} TO storm_worker")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    _install_function(r"""
        CREATE OR REPLACE FUNCTION public.validate_document_activity_claim(
            p_workspace_id uuid,
            p_document_id uuid,
            p_event_type text
        ) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        DECLARE
            v_scope jsonb;
            v_lease private_security.document_claim_sessions%ROWTYPE;
            v_doc public.documents%ROWTYPE;
        BEGIN
            IF session_user <> 'storm_worker'
               OR p_workspace_id IS NULL OR p_document_id IS NULL
               OR p_event_type IS NULL
               OR p_event_type NOT IN (
                   'document.processing_started', 'document.indexed', 'document.processing_failed'
               ) THEN
                RETURN false;
            END IF;

            v_scope := public.worker_execution_scope();
            IF v_scope IS NULL OR v_scope->>'purpose' IS DISTINCT FROM 'document_ingest'
               OR v_scope->>'workspace_id' IS DISTINCT FROM p_workspace_id::text
               OR v_scope->>'document_id' IS DISTINCT FROM p_document_id::text THEN
                RETURN false;
            END IF;

            SELECT * INTO v_lease
              FROM private_security.document_claim_sessions AS s
             WHERE s.transaction_id = pg_catalog.txid_current()
               AND s.workspace_id = p_workspace_id
               AND s.document_id = p_document_id;
            IF NOT FOUND
               OR v_lease.event_id::text IS DISTINCT FROM v_scope->>'event_id'
               OR v_lease.task_id::text IS DISTINCT FROM v_scope->>'task_id' THEN
                RETURN false;
            END IF;

            SELECT * INTO v_doc
              FROM public.documents AS d
             WHERE d.workspace_id = p_workspace_id
               AND d.id = p_document_id;
            IF NOT FOUND OR v_doc.deleted_at IS NOT NULL
               OR v_doc.active_ingestion_event_id IS DISTINCT FROM v_lease.event_id
               OR v_doc.ingestion_generation IS DISTINCT FROM v_lease.generation
               OR NOT (
                   (p_event_type = 'document.processing_started'
                    AND v_doc.parsing_status = 'processing'
                    AND v_doc.active_ingestion_claim_id = v_lease.claim_id)
                   OR (p_event_type = 'document.indexed'
                       AND v_doc.parsing_status = 'completed'
                       AND v_doc.active_ingestion_claim_id IS NULL)
                   OR (p_event_type = 'document.processing_failed'
                       AND v_doc.parsing_status = 'failed'
                       AND v_doc.active_ingestion_claim_id IS NULL)
               ) THEN
                RETURN false;
            END IF;
            RETURN true;
        EXCEPTION WHEN OTHERS THEN
            RETURN false;
        END
        $function$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Restore the exact 0040 implementation, including its generation check.
    _install_function(r"""
        CREATE OR REPLACE FUNCTION public.validate_document_activity_claim(
            p_workspace_id uuid,
            p_document_id uuid,
            p_event_type text
        ) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        DECLARE
            v_scope jsonb;
            v_lease private_security.document_claim_sessions%ROWTYPE;
            v_doc public.documents%ROWTYPE;
        BEGIN
            IF session_user <> 'storm_worker'
               OR p_workspace_id IS NULL OR p_document_id IS NULL
               OR p_event_type IS NULL
               OR p_event_type NOT IN (
                   'document.processing_started', 'document.indexed', 'document.processing_failed'
               ) THEN
                RETURN false;
            END IF;

            v_scope := public.worker_execution_scope();
            IF v_scope IS NULL OR v_scope->>'purpose' IS DISTINCT FROM 'document_ingest'
               OR v_scope->>'workspace_id' IS DISTINCT FROM p_workspace_id::text
               OR v_scope->>'document_id' IS DISTINCT FROM p_document_id::text THEN
                RETURN false;
            END IF;

            SELECT * INTO v_lease
              FROM private_security.document_claim_sessions AS s
             WHERE s.transaction_id = pg_catalog.txid_current()
               AND s.workspace_id = p_workspace_id
               AND s.document_id = p_document_id;
            IF NOT FOUND
               OR v_lease.event_id::text IS DISTINCT FROM v_scope->>'event_id'
               OR v_lease.task_id::text IS DISTINCT FROM v_scope->>'task_id'
               OR v_lease.generation::text IS DISTINCT FROM v_scope->>'generation' THEN
                RETURN false;
            END IF;

            SELECT * INTO v_doc
              FROM public.documents AS d
             WHERE d.workspace_id = p_workspace_id
               AND d.id = p_document_id;
            IF NOT FOUND OR v_doc.deleted_at IS NOT NULL
               OR v_doc.active_ingestion_event_id IS DISTINCT FROM v_lease.event_id
               OR v_doc.ingestion_generation IS DISTINCT FROM v_lease.generation
               OR NOT (
                   (p_event_type = 'document.processing_started'
                    AND v_doc.parsing_status = 'processing'
                    AND v_doc.active_ingestion_claim_id = v_lease.claim_id)
                   OR (p_event_type = 'document.indexed'
                       AND v_doc.parsing_status = 'completed'
                       AND v_doc.active_ingestion_claim_id IS NULL)
                   OR (p_event_type = 'document.processing_failed'
                       AND v_doc.parsing_status = 'failed'
                       AND v_doc.active_ingestion_claim_id IS NULL)
               ) THEN
                RETURN false;
            END IF;
            RETURN true;
        EXCEPTION WHEN OTHERS THEN
            RETURN false;
        END
        $function$
    """)
