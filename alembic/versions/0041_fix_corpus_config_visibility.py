"""Remove the unnecessary row lock from immutable execution configuration lookup."""

from typing import Sequence, Union

from alembic import op


revision: str = "0041_fix_corpus_config_visibility"
down_revision: Union[str, None] = "0040_fix_activity_and_corpus_rls"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FUNCTION_SIGNATURE = "public.capture_research_execution_corpus(uuid,uuid,uuid)"


def _replace_capture_function(definition: str) -> None:
    op.execute(definition)
    op.execute(f"ALTER FUNCTION {_FUNCTION_SIGNATURE} OWNER TO storm_schema_owner")
    op.execute(
        f"REVOKE ALL ON FUNCTION {_FUNCTION_SIGNATURE} "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION {_FUNCTION_SIGNATURE} TO storm_app")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    _replace_capture_function(r"""CREATE OR REPLACE FUNCTION public.capture_research_execution_corpus(
            p_workspace_id uuid, p_research_job_id uuid, p_project_id uuid
        ) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_workspace_id uuid;
            v_job public.research_jobs%ROWTYPE;
            v_project public.projects%ROWTYPE;
            v_workspace public.workspaces%ROWTYPE;
            v_config public.research_execution_configs%ROWTYPE;
            v_document_ids uuid[];
            v_count integer;
            v_canonical text;
            v_sha256 text;
            v_mock_mode boolean;
            v_embedding_provider text;
            v_embedding_model text;
        BEGIN
            IF session_user <> 'storm_app' THEN
                RAISE EXCEPTION 'corpus capture is restricted to the application role' USING ERRCODE = '42501';
            END IF;
            v_workspace_id := public.current_authorized_workspace_id();
            IF v_workspace_id IS NULL OR p_workspace_id IS DISTINCT FROM v_workspace_id THEN
                RAISE EXCEPTION 'workspace authorization failed for corpus capture' USING ERRCODE = '42501';
            END IF;

            -- Lock order matches the submission and association service paths.
            SELECT * INTO v_project
              FROM public.projects
             WHERE workspace_id = p_workspace_id AND id = p_project_id
             FOR UPDATE;
            IF NOT FOUND OR v_project.deleted_at IS NOT NULL THEN
                RAISE EXCEPTION 'project is missing, outside the workspace, or inactive' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_workspace
              FROM public.workspaces
             WHERE id = p_workspace_id
             FOR UPDATE;
            IF NOT FOUND OR v_workspace.deleted_at IS NOT NULL THEN
                RAISE EXCEPTION 'workspace is missing or inactive' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_job
              FROM public.research_jobs
             WHERE workspace_id = p_workspace_id AND id = p_research_job_id
             FOR UPDATE;
            IF NOT FOUND OR v_job.project_id IS DISTINCT FROM p_project_id
               OR v_job.engine_type <> 'native' OR NOT v_job.requires_document_corpus
               OR v_job.status <> 'queued' THEN
                RAISE EXCEPTION 'job is not eligible for corpus capture' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_config
              FROM public.research_execution_configs
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id;
            IF NOT FOUND OR v_config.schema_version <> 1 OR v_config.engine_type <> 'native'
               OR v_config.config_json->>'workspace_id' <> p_workspace_id::text
               OR v_config.config_json->>'project_id' <> p_project_id::text
               OR v_config.config_json->>'research_job_id' <> p_research_job_id::text
               OR v_config.config_json->>'engine_type' <> 'native' THEN
                RAISE EXCEPTION 'execution configuration is missing or inconsistent' USING ERRCODE = '42501';
            END IF;

            IF v_config.config_json #>> '{provider_profile,mock_mode}' IS NULL
               OR v_config.config_json #>> '{provider_profile,mock_mode}' NOT IN ('true', 'false')
               OR v_config.config_json #>> '{request,is_offline}' IS NULL
               OR v_config.config_json #>> '{request,is_offline}' NOT IN ('true', 'false') THEN
                RAISE EXCEPTION 'execution mode is missing from the persisted configuration' USING ERRCODE = '42501';
            END IF;
            v_mock_mode := (v_config.config_json #>> '{provider_profile,mock_mode}')::boolean;
            IF (v_config.config_json #>> '{request,is_offline}')::boolean IS DISTINCT FROM v_mock_mode THEN
                RAISE EXCEPTION 'execution mode fields are inconsistent' USING ERRCODE = '42501';
            END IF;
            v_embedding_provider := v_config.config_json #>> '{provider_profile,embedding_provider}';
            v_embedding_model := v_config.config_json #>> '{provider_profile,embedding_model}';
            IF NOT v_mock_mode AND (nullif(v_embedding_provider, '') IS NULL OR nullif(v_embedding_model, '') IS NULL) THEN
                RAISE EXCEPTION 'embedding compatibility is missing from the persisted configuration' USING ERRCODE = '42501';
            END IF;

            -- Project lock serializes with association attachment/detachment.
            -- Eligible rows are locked before their complete set is derived.
            PERFORM d.id
              FROM public.documents d
              JOIN public.document_project_associations a
                ON a.workspace_id = d.workspace_id AND a.document_id = d.id
               AND a.project_id = p_project_id AND a.deleted_at IS NULL
             WHERE d.workspace_id = p_workspace_id
               AND d.deleted_at IS NULL
               AND d.parsing_status = 'completed'
               AND EXISTS (
                    SELECT 1 FROM public.document_chunks ch
                     WHERE ch.workspace_id = d.workspace_id AND ch.document_id = d.id
                       AND ch.deleted_at IS NULL
                       AND (v_mock_mode OR (
                           ch.embedding IS NOT NULL
                           AND ch.embedding_provider = v_embedding_provider
                           AND ch.embedding_model = v_embedding_model
                       ))
               )
             ORDER BY d.id
             FOR SHARE OF d, a;

            SELECT coalesce(array_agg(d.id ORDER BY d.id), ARRAY[]::uuid[])
              INTO v_document_ids
              FROM public.documents d
              JOIN public.document_project_associations a
                ON a.workspace_id = d.workspace_id AND a.document_id = d.id
               AND a.project_id = p_project_id AND a.deleted_at IS NULL
             WHERE d.workspace_id = p_workspace_id
               AND d.deleted_at IS NULL
               AND d.parsing_status = 'completed'
               AND EXISTS (
                    SELECT 1 FROM public.document_chunks ch
                     WHERE ch.workspace_id = d.workspace_id AND ch.document_id = d.id
                       AND ch.deleted_at IS NULL
                       AND (v_mock_mode OR (
                           ch.embedding IS NOT NULL
                           AND ch.embedding_provider = v_embedding_provider
                           AND ch.embedding_model = v_embedding_model
                       ))
               );
            v_count := cardinality(v_document_ids);
            SELECT coalesce('[' || string_agg(pg_catalog.to_json(document_id)::text, ',' ORDER BY document_id) || ']', '[]')
              INTO v_canonical
              FROM unnest(v_document_ids) AS eligible(document_id);

            v_sha256 := pg_catalog.encode(public.digest(pg_catalog.convert_to(v_canonical, 'UTF8'), 'sha256'), 'hex');
            INSERT INTO public.research_execution_corpora(
                workspace_id, research_job_id, schema_version, document_count, corpus_sha256
            ) VALUES (p_workspace_id, p_research_job_id, 1, v_count, v_sha256);
            INSERT INTO public.research_execution_corpus_documents(workspace_id, research_job_id, document_id)
            SELECT p_workspace_id, p_research_job_id, eligible.document_id
              FROM unnest(v_document_ids) AS eligible(document_id)
             ORDER BY eligible.document_id;
        END
        $function$""")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    _replace_capture_function(r"""CREATE OR REPLACE FUNCTION public.capture_research_execution_corpus(
            p_workspace_id uuid, p_research_job_id uuid, p_project_id uuid
        ) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_workspace_id uuid;
            v_job public.research_jobs%ROWTYPE;
            v_project public.projects%ROWTYPE;
            v_workspace public.workspaces%ROWTYPE;
            v_config public.research_execution_configs%ROWTYPE;
            v_document_ids uuid[];
            v_count integer;
            v_canonical text;
            v_sha256 text;
            v_mock_mode boolean;
            v_embedding_provider text;
            v_embedding_model text;
        BEGIN
            IF session_user <> 'storm_app' THEN
                RAISE EXCEPTION 'corpus capture is restricted to the application role' USING ERRCODE = '42501';
            END IF;
            v_workspace_id := public.current_authorized_workspace_id();
            IF v_workspace_id IS NULL OR p_workspace_id IS DISTINCT FROM v_workspace_id THEN
                RAISE EXCEPTION 'workspace authorization failed for corpus capture' USING ERRCODE = '42501';
            END IF;

            -- Lock order matches the submission and association service paths.
            SELECT * INTO v_project
              FROM public.projects
             WHERE workspace_id = p_workspace_id AND id = p_project_id
             FOR UPDATE;
            IF NOT FOUND OR v_project.deleted_at IS NOT NULL THEN
                RAISE EXCEPTION 'project is missing, outside the workspace, or inactive' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_workspace
              FROM public.workspaces
             WHERE id = p_workspace_id
             FOR UPDATE;
            IF NOT FOUND OR v_workspace.deleted_at IS NOT NULL THEN
                RAISE EXCEPTION 'workspace is missing or inactive' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_job
              FROM public.research_jobs
             WHERE workspace_id = p_workspace_id AND id = p_research_job_id
             FOR UPDATE;
            IF NOT FOUND OR v_job.project_id IS DISTINCT FROM p_project_id
               OR v_job.engine_type <> 'native' OR NOT v_job.requires_document_corpus
               OR v_job.status <> 'queued' THEN
                RAISE EXCEPTION 'job is not eligible for corpus capture' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO v_config
              FROM public.research_execution_configs
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
             FOR SHARE;
            IF NOT FOUND OR v_config.schema_version <> 1 OR v_config.engine_type <> 'native'
               OR v_config.config_json->>'workspace_id' <> p_workspace_id::text
               OR v_config.config_json->>'project_id' <> p_project_id::text
               OR v_config.config_json->>'research_job_id' <> p_research_job_id::text
               OR v_config.config_json->>'engine_type' <> 'native' THEN
                RAISE EXCEPTION 'execution configuration is missing or inconsistent' USING ERRCODE = '42501';
            END IF;

            IF v_config.config_json #>> '{provider_profile,mock_mode}' IS NULL
               OR v_config.config_json #>> '{provider_profile,mock_mode}' NOT IN ('true', 'false')
               OR v_config.config_json #>> '{request,is_offline}' IS NULL
               OR v_config.config_json #>> '{request,is_offline}' NOT IN ('true', 'false') THEN
                RAISE EXCEPTION 'execution mode is missing from the persisted configuration' USING ERRCODE = '42501';
            END IF;
            v_mock_mode := (v_config.config_json #>> '{provider_profile,mock_mode}')::boolean;
            IF (v_config.config_json #>> '{request,is_offline}')::boolean IS DISTINCT FROM v_mock_mode THEN
                RAISE EXCEPTION 'execution mode fields are inconsistent' USING ERRCODE = '42501';
            END IF;
            v_embedding_provider := v_config.config_json #>> '{provider_profile,embedding_provider}';
            v_embedding_model := v_config.config_json #>> '{provider_profile,embedding_model}';
            IF NOT v_mock_mode AND (nullif(v_embedding_provider, '') IS NULL OR nullif(v_embedding_model, '') IS NULL) THEN
                RAISE EXCEPTION 'embedding compatibility is missing from the persisted configuration' USING ERRCODE = '42501';
            END IF;

            -- Project lock serializes with association attachment/detachment.
            -- Eligible rows are locked before their complete set is derived.
            PERFORM d.id
              FROM public.documents d
              JOIN public.document_project_associations a
                ON a.workspace_id = d.workspace_id AND a.document_id = d.id
               AND a.project_id = p_project_id AND a.deleted_at IS NULL
             WHERE d.workspace_id = p_workspace_id
               AND d.deleted_at IS NULL
               AND d.parsing_status = 'completed'
               AND EXISTS (
                    SELECT 1 FROM public.document_chunks ch
                     WHERE ch.workspace_id = d.workspace_id AND ch.document_id = d.id
                       AND ch.deleted_at IS NULL
                       AND (v_mock_mode OR (
                           ch.embedding IS NOT NULL
                           AND ch.embedding_provider = v_embedding_provider
                           AND ch.embedding_model = v_embedding_model
                       ))
               )
             ORDER BY d.id
             FOR SHARE OF d, a;

            SELECT coalesce(array_agg(d.id ORDER BY d.id), ARRAY[]::uuid[])
              INTO v_document_ids
              FROM public.documents d
              JOIN public.document_project_associations a
                ON a.workspace_id = d.workspace_id AND a.document_id = d.id
               AND a.project_id = p_project_id AND a.deleted_at IS NULL
             WHERE d.workspace_id = p_workspace_id
               AND d.deleted_at IS NULL
               AND d.parsing_status = 'completed'
               AND EXISTS (
                    SELECT 1 FROM public.document_chunks ch
                     WHERE ch.workspace_id = d.workspace_id AND ch.document_id = d.id
                       AND ch.deleted_at IS NULL
                       AND (v_mock_mode OR (
                           ch.embedding IS NOT NULL
                           AND ch.embedding_provider = v_embedding_provider
                           AND ch.embedding_model = v_embedding_model
                       ))
               );
            v_count := cardinality(v_document_ids);
            SELECT coalesce('[' || string_agg(pg_catalog.to_json(document_id)::text, ',' ORDER BY document_id) || ']', '[]')
              INTO v_canonical
              FROM unnest(v_document_ids) AS eligible(document_id);

            v_sha256 := pg_catalog.encode(public.digest(pg_catalog.convert_to(v_canonical, 'UTF8'), 'sha256'), 'hex');
            INSERT INTO public.research_execution_corpora(
                workspace_id, research_job_id, schema_version, document_count, corpus_sha256
            ) VALUES (p_workspace_id, p_research_job_id, 1, v_count, v_sha256);
            INSERT INTO public.research_execution_corpus_documents(workspace_id, research_job_id, document_id)
            SELECT p_workspace_id, p_research_job_id, eligible.document_id
              FROM unnest(v_document_ids) AS eligible(document_id)
             ORDER BY eligible.document_id;
        END
        $function$""")