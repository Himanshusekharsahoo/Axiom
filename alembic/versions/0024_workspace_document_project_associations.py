"""Add workspace-scoped document associations and immutable job corpora.

Revision ID: 0024_workspace_document_project_associations
Revises: 0023_harden_recovery_checkpoint_search_path
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0024_workspace_document_project_associations"
down_revision: Union[str, None] = "0023_harden_recovery_checkpoint_search_path"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "document_project_associations",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("workspace_id", "project_id", "document_id", name="pk_document_project_associations"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "project_id"], ["projects.workspace_id", "projects.id"],
            name="fk_document_project_associations_ws_project", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"], ["documents.workspace_id", "documents.id"],
            name="fk_document_project_associations_ws_document", ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_document_project_associations_ws_document",
        "document_project_associations", ["workspace_id", "document_id", "project_id"],
    )

    op.create_table(
        "research_execution_corpora",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("research_job_id", sa.Uuid(), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("document_count", sa.Integer(), nullable=False),
        sa.Column("corpus_sha256", sa.String(64), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("workspace_id", "research_job_id", name="pk_research_execution_corpora"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id"], ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_execution_corpora_ws_job", ondelete="RESTRICT",
        ),
        sa.CheckConstraint("schema_version = 1", name="ck_research_execution_corpora_v1"),
        sa.CheckConstraint("document_count >= 0", name="ck_research_execution_corpora_count"),
        sa.CheckConstraint("length(corpus_sha256) = 64", name="ck_research_execution_corpora_hash"),
    )

    op.create_table(
        "research_execution_corpus_documents",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("research_job_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("workspace_id", "research_job_id", "document_id", name="pk_research_execution_corpus_documents"),
        sa.ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_execution_corpora.workspace_id", "research_execution_corpora.research_job_id"],
            name="fk_research_execution_corpus_documents_corpus", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"], ["documents.workspace_id", "documents.id"],
            name="fk_research_execution_corpus_documents_document", ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_research_execution_corpus_documents_ws_document",
        "research_execution_corpus_documents", ["workspace_id", "document_id"],
    )

    # Existing jobs are trusted pre-capture history; all later Native inserts are
    # marked as requiring a corpus and may not use the legacy project fallback.
    op.add_column(
        "research_jobs",
        sa.Column("requires_document_corpus", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        op.execute(sa.text("""
            INSERT INTO document_project_associations (workspace_id, project_id, document_id)
            SELECT d.workspace_id, d.project_id, d.id FROM documents d WHERE d.deleted_at IS NULL
        """))
        return

    op.execute("ALTER TABLE public.research_jobs ALTER COLUMN requires_document_corpus SET DEFAULT true")

    op.execute("""
        CREATE FUNCTION public.set_research_job_corpus_requirement()
        RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                NEW.requires_document_corpus := (NEW.engine_type = 'native');
                RETURN NEW;
            END IF;
            IF NEW.requires_document_corpus IS DISTINCT FROM OLD.requires_document_corpus
               OR (NEW.engine_type IS DISTINCT FROM OLD.engine_type
                   AND (NEW.engine_type = 'native' OR OLD.requires_document_corpus)) THEN
                RAISE EXCEPTION 'research corpus classification is immutable' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END
        $function$
    """)
    op.execute("ALTER FUNCTION public.set_research_job_corpus_requirement() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.set_research_job_corpus_requirement() FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("""
        CREATE TRIGGER research_jobs_corpus_requirement_guard
        BEFORE INSERT OR UPDATE OF engine_type, requires_document_corpus ON public.research_jobs
        FOR EACH ROW EXECUTE FUNCTION public.set_research_job_corpus_requirement()
    """)

    op.execute("""
        INSERT INTO public.document_project_associations(workspace_id, project_id, document_id)
        SELECT d.workspace_id, d.project_id, d.id
          FROM public.documents d
         WHERE d.deleted_at IS NULL
    """)

    for table in (
        "document_project_associations",
        "research_execution_corpora",
        "research_execution_corpus_documents",
    ):
        op.execute(f"ALTER TABLE public.{table} OWNER TO storm_schema_owner")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC, storm_dispatcher")
        if table in ("research_execution_corpora", "research_execution_corpus_documents"):
            op.execute(f"REVOKE ALL ON TABLE public.{table} FROM storm_app, storm_worker")
        if table == "research_execution_corpora":
            op.execute(
                f"CREATE POLICY {table}_app_policy ON public.{table} FOR SELECT TO storm_app "
                "USING (workspace_id = public.current_authorized_workspace_id())"
            )
        elif table == "research_execution_corpus_documents":
            op.execute(
                f"CREATE POLICY {table}_app_policy ON public.{table} FOR SELECT TO storm_app "
                "USING (workspace_id = public.current_authorized_workspace_id())"
            )
        else:
            op.execute(
                f"CREATE POLICY {table}_app_policy ON public.{table} TO storm_app "
                "USING (workspace_id = public.current_authorized_workspace_id()) "
                "WITH CHECK (workspace_id = public.current_authorized_workspace_id())"
            )
        op.execute(
            f"CREATE POLICY {table}_owner_select_policy ON public.{table} FOR SELECT TO storm_schema_owner "
            "USING (workspace_id = public.current_authorized_workspace_id())"
        )

    # The trusted definer validates the execution snapshot and derives the
    # complete eligible corpus in the submission transaction.
    for table in ("documents", "document_chunks", "document_project_associations"):
        op.execute(f"DROP POLICY IF EXISTS {table}_owner_select_policy ON public.{table}")
        op.execute(
            f"CREATE POLICY {table}_owner_select_policy ON public.{table} FOR SELECT TO storm_schema_owner "
            "USING (workspace_id = public.current_authorized_workspace_id())"
        )
    op.execute("DROP POLICY IF EXISTS projects_owner_select_policy ON public.projects")
    op.execute(
        "CREATE POLICY projects_owner_select_policy ON public.projects FOR SELECT TO storm_schema_owner "
        "USING (workspace_id = public.current_authorized_workspace_id())"
    )
    op.execute("""
        CREATE POLICY research_execution_corpora_owner_insert_policy
        ON public.research_execution_corpora FOR INSERT TO storm_schema_owner
        WITH CHECK (
            workspace_id = public.current_authorized_workspace_id()
            AND EXISTS (
                SELECT 1 FROM public.research_jobs j
                 WHERE j.workspace_id = research_execution_corpora.workspace_id
                   AND j.id = research_execution_corpora.research_job_id
                   AND j.engine_type = 'native'
                   AND j.requires_document_corpus
                   AND j.status = 'queued'
            )
        )
    """)
    op.execute("""
        CREATE POLICY research_execution_corpus_documents_owner_insert_policy
        ON public.research_execution_corpus_documents FOR INSERT TO storm_schema_owner
        WITH CHECK (
            workspace_id = public.current_authorized_workspace_id()
            AND EXISTS (
                SELECT 1 FROM public.research_execution_corpora c
                 WHERE c.workspace_id = research_execution_corpus_documents.workspace_id
                   AND c.research_job_id = research_execution_corpus_documents.research_job_id
            )
        )
    """)

    op.execute("""
        CREATE FUNCTION public.guard_research_execution_corpus_mutation()
        RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF current_user <> 'storm_schema_owner' THEN
                    RAISE EXCEPTION 'corpus rows may only be published by the trusted capture function' USING ERRCODE = '42501';
                END IF;
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'published research corpus is immutable' USING ERRCODE = '42501';
        END
        $function$
    """)
    op.execute("ALTER FUNCTION public.guard_research_execution_corpus_mutation() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.guard_research_execution_corpus_mutation() FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("""
        CREATE TRIGGER research_execution_corpora_immutable
        BEFORE INSERT OR UPDATE OR DELETE ON public.research_execution_corpora
        FOR EACH ROW EXECUTE FUNCTION public.guard_research_execution_corpus_mutation()
    """)
    op.execute("""
        CREATE TRIGGER research_execution_corpus_documents_immutable
        BEFORE INSERT OR UPDATE OR DELETE ON public.research_execution_corpus_documents
        FOR EACH ROW EXECUTE FUNCTION public.guard_research_execution_corpus_mutation()
    """)

    op.execute("""
        CREATE FUNCTION public.capture_research_execution_corpus(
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
        $function$
    """)
    op.execute("ALTER FUNCTION public.capture_research_execution_corpus(uuid,uuid,uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.capture_research_execution_corpus(uuid,uuid,uuid) FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.capture_research_execution_corpus(uuid,uuid,uuid) TO storm_app")

    op.execute("""
        CREATE POLICY document_project_associations_worker_select ON public.document_project_associations
        FOR SELECT TO storm_worker
        USING (
            workspace_id = public.current_authorized_workspace_id()
            AND public.worker_execution_scope()->>'purpose' = 'research_job'
            AND public.worker_project_allowed(workspace_id, project_id)
        )
    """)
    for table in ("research_execution_corpora", "research_execution_corpus_documents"):
        op.execute(f"""
            CREATE POLICY {table}_worker_select ON public.{table}
            FOR SELECT TO storm_worker
            USING (
                workspace_id = public.current_authorized_workspace_id()
                AND public.worker_execution_scope()->>'purpose' = 'research_job'
                AND public.worker_execution_scope()->>'workspace_id' = {table}.workspace_id::text
                AND public.worker_execution_scope()->>'job_id' = {table}.research_job_id::text
            )
        """)

    op.execute("GRANT SELECT, INSERT, DELETE ON public.document_project_associations TO storm_app")
    op.execute("GRANT SELECT ON public.research_execution_corpora, public.research_execution_corpus_documents TO storm_app")
    op.execute("GRANT SELECT ON public.document_project_associations, public.research_execution_corpora, public.research_execution_corpus_documents TO storm_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        raise RuntimeError(
            "Migration 0024 is forward-only: downgrade would discard project associations "
            "and immutable research corpus snapshots. Use a separately reviewed migration."
        )
    op.drop_table("research_execution_corpus_documents")
    op.drop_table("research_execution_corpora")
    op.drop_table("document_project_associations")
    op.drop_column("research_jobs", "requires_document_corpus")
