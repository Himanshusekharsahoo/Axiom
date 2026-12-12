"""Add atomic, guarded permanent document deletion and safe status reads.

Revision ID: 0029_atomic_document_permanent_deletion
Revises: 0028_document_cleanup_execution_recovery
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0029_atomic_document_permanent_deletion"
down_revision: Union[str, None] = "0028_document_cleanup_execution_recovery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Obligation creation is now reachable only inside the guarded delete transaction.
    op.execute("REVOKE ALL ON FUNCTION public.create_document_cleanup_obligation(uuid) FROM PUBLIC, storm_app, storm_dispatcher, storm_worker")
    # The definer can remove only unclaimed/processing ingestion events in its
    # authorized workspace; published historical events remain retained.
    op.execute("""
        CREATE POLICY outbox_events_document_ingest_delete_policy
        ON public.outbox_events FOR DELETE TO storm_schema_owner
        USING (workspace_id = public.current_authorized_workspace_id()
               AND aggregate_type = 'documents' AND event_type = 'document.ingest'
               AND status IN ('pending','processing'))
    """)
    op.execute(r"""
        CREATE FUNCTION public.permanently_delete_document_with_cleanup(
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

            -- Match project writers' project-before-document lock order, including
            -- associations to soft-deleted projects which still require cleanup.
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
            IF d.parsing_status='processing' THEN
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
            DELETE FROM public.outbox_events
             WHERE workspace_id=p_workspace_id AND aggregate_type='documents'
               AND aggregate_id=p_document_id AND event_type='document.ingest'
               AND status IN ('pending','processing');
            DELETE FROM public.documents WHERE id=p_document_id AND workspace_id=p_workspace_id;
            IF NOT FOUND THEN RAISE EXCEPTION 'document deletion lost its locked target' USING ERRCODE='40001'; END IF;
            RETURN cleanup || pg_catalog.jsonb_build_object(
                'document_id',p_document_id,'status','pending',
                'associated_project_ids',pg_catalog.to_jsonb(initial_projects)
            );
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.permanently_delete_document_with_cleanup(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.permanently_delete_document_with_cleanup(uuid,uuid) FROM PUBLIC, storm_dispatcher, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.permanently_delete_document_with_cleanup(uuid,uuid) TO storm_app")

    op.execute(r"""
        CREATE FUNCTION public.read_document_cleanup_status(p_workspace_id uuid, p_document_id uuid)
        RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE o public.document_cleanup_operations%ROWTYPE;
        BEGIN
            IF session_user <> 'storm_app' OR p_workspace_id IS NULL OR p_document_id IS NULL
               OR public.current_authorized_workspace_id() IS DISTINCT FROM p_workspace_id THEN
                RAISE EXCEPTION 'authorized workspace document status required' USING ERRCODE='42501';
            END IF;
            SELECT * INTO o FROM public.document_cleanup_operations
             WHERE workspace_id=p_workspace_id AND document_id=p_document_id;
            IF NOT FOUND THEN RETURN NULL; END IF;
            RETURN pg_catalog.jsonb_build_object(
                'document_id',o.document_id,'operation_id',o.id,'status',o.status,
                'attempt_count',o.attempt_count,'max_attempts',o.max_attempts,
                'failure_code',o.failure_code,'completed_at',o.completed_at
            );
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.read_document_cleanup_status(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.read_document_cleanup_status(uuid,uuid) FROM PUBLIC, storm_dispatcher, storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.read_document_cleanup_status(uuid,uuid) TO storm_app")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("SELECT pg_catalog.set_config('app.is_internal_dispatcher', 'true', true)")
    unresolved = op.get_bind().exec_driver_sql(
        "SELECT EXISTS (SELECT 1 FROM public.document_cleanup_operations WHERE status <> 'completed')"
    ).scalar_one()
    if unresolved:
        raise RuntimeError("Cannot downgrade 0029 while cleanup obligations remain outstanding")
    op.execute("DROP FUNCTION IF EXISTS public.read_document_cleanup_status(uuid,uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.permanently_delete_document_with_cleanup(uuid,uuid)")
    op.execute("DROP POLICY IF EXISTS outbox_events_document_ingest_delete_policy ON public.outbox_events")
    # Keep direct obligation creation revoked: it is not safe outside the atomic delete API.
