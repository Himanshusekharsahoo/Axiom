"""Fence research-worker document visibility to immutable job corpora.

Revision ID: 0025_fence_worker_documents_to_job_corpus
Revises: 0024_workspace_document_project_associations
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0025_fence_worker_documents_to_job_corpus"
down_revision: Union[str, None] = "0024_workspace_document_project_associations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION public.worker_document_allowed(p_workspace_id uuid, p_document_id uuid)
        RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
            SELECT coalesce(
                (c->>'workspace_id' = p_workspace_id::text AND c->>'purpose' = 'document_ingest'
                    AND c->>'document_id' = p_document_id::text)
                OR
                (c->>'workspace_id' = p_workspace_id::text AND c->>'purpose' = 'research_job'
                    AND EXISTS (
                        SELECT 1 FROM public.research_jobs j
                         JOIN public.documents d
                           ON d.workspace_id = j.workspace_id AND d.id = p_document_id
                         WHERE j.workspace_id = p_workspace_id
                           AND j.id::text = c->>'job_id'
                           AND j.project_id::text = c->>'project_id'
                           AND j.engine_type = 'native'
                           AND d.deleted_at IS NULL
                           AND d.parsing_status = 'completed'
                           AND EXISTS (
                               SELECT 1 FROM public.document_chunks ch
                                WHERE ch.workspace_id = d.workspace_id
                                  AND ch.document_id = d.id AND ch.deleted_at IS NULL
                           )
                           AND (
                               (j.requires_document_corpus IS TRUE
                                AND EXISTS (
                                    SELECT 1
                                      FROM public.research_execution_corpora rc
                                      JOIN public.research_execution_corpus_documents cd
                                        ON cd.workspace_id = rc.workspace_id
                                       AND cd.research_job_id = rc.research_job_id
                                     WHERE rc.workspace_id = j.workspace_id
                                       AND rc.research_job_id = j.id
                                       AND cd.document_id = d.id
                                ))
                               OR
                               (j.requires_document_corpus IS FALSE
                                AND d.project_id = j.project_id
                                AND NOT EXISTS (
                                    SELECT 1 FROM public.research_execution_corpora rc
                                     WHERE rc.workspace_id = j.workspace_id
                                       AND rc.research_job_id = j.id
                                ))
                           )
                    )),
                false
            ) FROM (SELECT public.worker_execution_scope() AS c) s
        $function$
    """)
    op.execute("ALTER FUNCTION public.worker_document_allowed(uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.worker_document_allowed(uuid,uuid) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.worker_document_allowed(uuid,uuid) TO storm_worker, storm_schema_owner")

    op.execute("DROP POLICY IF EXISTS documents_worker_execution_policy ON public.documents")
    op.execute("DROP POLICY IF EXISTS documents_worker_research_select_policy ON public.documents")
    op.execute("DROP POLICY IF EXISTS documents_worker_ingest_policy ON public.documents")
    op.execute("""
        CREATE POLICY documents_worker_research_select_policy ON public.documents
        FOR SELECT TO storm_worker
        USING (
            public.worker_execution_scope()->>'purpose' = 'research_job'
            AND public.worker_document_allowed(workspace_id, id)
        )
    """)
    op.execute("""
        CREATE POLICY documents_worker_ingest_policy ON public.documents
        FOR ALL TO storm_worker
        USING (
            public.worker_execution_scope()->>'purpose' = 'document_ingest'
            AND public.worker_document_allowed(workspace_id, id)
        )
        WITH CHECK (
            public.worker_execution_scope()->>'purpose' = 'document_ingest'
            AND public.worker_document_allowed(workspace_id, id)
        )
    """)
    op.execute("DROP POLICY IF EXISTS document_chunks_worker_execution_policy ON public.document_chunks")
    op.execute("DROP POLICY IF EXISTS document_chunks_worker_research_select_policy ON public.document_chunks")
    op.execute("DROP POLICY IF EXISTS document_chunks_worker_ingest_policy ON public.document_chunks")
    op.execute("""
        CREATE POLICY document_chunks_worker_research_select_policy ON public.document_chunks
        FOR SELECT TO storm_worker
        USING (
            public.worker_execution_scope()->>'purpose' = 'research_job'
            AND public.worker_document_allowed(workspace_id, document_id)
        )
    """)
    op.execute("""
        CREATE POLICY document_chunks_worker_ingest_policy ON public.document_chunks
        FOR ALL TO storm_worker
        USING (
            public.worker_execution_scope()->>'purpose' = 'document_ingest'
            AND public.worker_document_allowed(workspace_id, document_id)
        )
        WITH CHECK (
            public.worker_execution_scope()->>'purpose' = 'document_ingest'
            AND public.worker_document_allowed(workspace_id, document_id)
        )
    """)
    op.execute("DROP POLICY IF EXISTS document_project_associations_worker_select ON public.document_project_associations")
    op.execute("""
        CREATE POLICY document_project_associations_worker_select ON public.document_project_associations
        FOR SELECT TO storm_worker
        USING (
            workspace_id = public.current_authorized_workspace_id()
            AND EXISTS (
                SELECT 1 FROM public.research_execution_corpus_documents cd
                 WHERE cd.workspace_id = document_project_associations.workspace_id
                   AND cd.research_job_id::text = (public.worker_execution_scope()->>'job_id')
                   AND cd.document_id = document_project_associations.document_id
            )
            AND public.worker_project_allowed(workspace_id, project_id)
        )
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        raise RuntimeError(
            "Migration 0025 is forward-only: restoring project-origin document authorization "
            "would deny shared corpus members and can invalidate worker isolation."
        )
