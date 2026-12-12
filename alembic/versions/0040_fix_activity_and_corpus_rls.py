"""Fix Activity document claim verification and corpus capture row locking.

Revision ID: 0040_fix_activity_and_corpus_rls
Revises: 0039_disable_research_cancellation_notifications
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0040_fix_activity_and_corpus_rls"
down_revision: Union[str, None] = "0039_disable_research_cancellation_notifications"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # The invoker trigger cannot name/read private claim rows. This helper
    # exposes only a boolean for the caller's currently capability-bound doc.
    op.execute(r"""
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
    op.execute(
        "ALTER FUNCTION public.validate_document_activity_claim(uuid,uuid,text) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.validate_document_activity_claim(uuid,uuid,text) "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.validate_document_activity_claim(uuid,uuid,text) "
        "TO storm_worker"
    )

    op.execute(r"""
        CREATE OR REPLACE FUNCTION public.validate_activity_event_insert()
        RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog, public, pg_temp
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
                IF NEW.resource_type = 'document'
                   AND public.validate_document_activity_claim(
                       NEW.workspace_id, NEW.resource_id, NEW.event_type
                   ) IS DISTINCT FROM true THEN
                    RAISE EXCEPTION 'Activity document event does not match a verified active claim transition'
                        USING ERRCODE = '42501';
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
        END
        $function$
    """)
    op.execute("ALTER FUNCTION public.validate_activity_event_insert() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.validate_activity_event_insert() "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )

    # FOR UPDATE requires an UPDATE policy for the row marks. These policies
    # scope SECURITY DEFINER capture to an active row in a signed app workspace.
    op.execute("""
        CREATE POLICY projects_owner_workspace_update_policy ON public.projects
        FOR UPDATE TO storm_schema_owner
        USING (
            session_user = 'storm_app'
            AND workspace_id = public.current_authorized_workspace_id()
            AND deleted_at IS NULL
        )
        WITH CHECK (
            session_user = 'storm_app'
            AND workspace_id = public.current_authorized_workspace_id()
            AND deleted_at IS NULL
        )
    """)
    op.execute("""
        CREATE POLICY workspaces_owner_workspace_update_policy ON public.workspaces
        FOR UPDATE TO storm_schema_owner
        USING (
            session_user = 'storm_app'
            AND id = public.current_authorized_workspace_id()
            AND deleted_at IS NULL
        )
        WITH CHECK (
            session_user = 'storm_app'
            AND id = public.current_authorized_workspace_id()
            AND deleted_at IS NULL
        )
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Migration 0040 is forward-only: restoring the previous Activity trigger "
        "reintroduces the private-schema privilege failure. Downgrade requires a "
        "separately reviewed corrective migration, not restoration of the known-broken function."
    )
