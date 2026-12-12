"""Add least-privilege worker reads and atomic fenced checkpoint operations.

Revision ID: 0015_secure_worker_checkpoint_writer
Revises: 0014_durable_research_checkpoints

The migration requires storm_worker to be provisioned externally first. It does
not create roles or credentials. Checkpoint and attempt writes are exposed only
through SECURITY DEFINER functions owned by storm_schema_owner.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0015_secure_worker_checkpoint_writer"
down_revision: Union[str, None] = "0014_durable_research_checkpoints"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("""
        DO $migration$
        DECLARE
            v_role pg_catalog.pg_roles%ROWTYPE;
        BEGIN
            SELECT * INTO v_role FROM pg_catalog.pg_roles WHERE rolname = 'storm_worker';
            IF NOT FOUND THEN
                RAISE EXCEPTION 'storm_worker must be provisioned before migration 0015';
            END IF;
            IF NOT v_role.rolcanlogin OR v_role.rolsuper OR v_role.rolcreatedb
               OR v_role.rolcreaterole OR v_role.rolreplication OR v_role.rolbypassrls
               OR v_role.rolinherit THEN
                RAISE EXCEPTION 'storm_worker role attributes do not meet the required least-privilege contract';
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_auth_members m
                WHERE m.member = v_role.oid OR m.roleid = v_role.oid
            ) THEN
                RAISE EXCEPTION 'storm_worker must not have or grant role memberships';
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relowner = v_role.oid
            ) THEN
                RAISE EXCEPTION 'storm_worker must not own public database objects';
            END IF;
        END;
        $migration$;
    """)
    op.execute("DO $grant$ BEGIN EXECUTE pg_catalog.format('GRANT CONNECT ON DATABASE %I TO storm_worker', pg_catalog.current_database()); END; $grant$;")
    op.execute("GRANT USAGE ON SCHEMA public TO storm_worker")
    op.execute("GRANT EXECUTE ON FUNCTION public.current_authorized_workspace_id() TO storm_worker, storm_schema_owner")

    # Worker policies stay workspace-scoped and are additive to storm_app policies.
    for table in (
        "projects",
        "research_jobs",
        "outbox_events",
        "citations",
        "research_artifacts",
        "documents",
        "document_chunks",
    ):
        op.execute(f"""
            CREATE POLICY {table}_worker_workspace_policy ON public.{table}
            FOR ALL TO storm_worker
            USING (workspace_id = public.current_authorized_workspace_id())
            WITH CHECK (workspace_id = public.current_authorized_workspace_id())
        """)

    for table in (
        "research_execution_configs",
        "research_execution_attempts",
        "research_checkpoints",
        "research_attempt_checkpoint_sources",
    ):
        op.execute(f"""
            CREATE POLICY {table}_worker_select_policy ON public.{table}
            FOR SELECT TO storm_worker
            USING (workspace_id = public.current_authorized_workspace_id())
        """)

    # Fixed lock order for all writer functions is research_jobs, attempt,
    # configuration/checkpoint, then insert target.
    op.create_unique_constraint(
        "uq_research_checkpoints_attempt_stage",
        "research_checkpoints",
        ["workspace_id", "research_job_id", "producing_attempt_id", "completed_stage"],
    )

    # RLS owner policies are required because FORCE RLS also applies to the
    # non-login SECURITY DEFINER owner. They deliberately omit DELETE.
    for name, table, command in (
        ("research_execution_configs_owner_select_policy", "research_execution_configs", "SELECT"),
        ("research_execution_attempts_owner_select_policy", "research_execution_attempts", "SELECT"),
        ("research_execution_attempts_owner_insert_policy", "research_execution_attempts", "INSERT"),
        ("research_execution_attempts_owner_update_policy", "research_execution_attempts", "UPDATE"),
        ("research_checkpoints_owner_select_policy", "research_checkpoints", "SELECT"),
        ("research_checkpoints_owner_insert_policy", "research_checkpoints", "INSERT"),
        ("research_attempt_checkpoint_sources_owner_select_policy", "research_attempt_checkpoint_sources", "SELECT"),
        ("research_attempt_checkpoint_sources_owner_insert_policy", "research_attempt_checkpoint_sources", "INSERT"),
    ):
        clause = (
            "USING (workspace_id = public.current_authorized_workspace_id()) "
            "WITH CHECK (workspace_id = public.current_authorized_workspace_id())"
            if command == "UPDATE"
            else (
                "USING (workspace_id = public.current_authorized_workspace_id())"
                if command == "SELECT"
                else "WITH CHECK (workspace_id = public.current_authorized_workspace_id())"
            )
        )
        op.execute(f"CREATE POLICY {name} ON public.{table} FOR {command} TO storm_schema_owner {clause}")

    op.execute("""
        CREATE POLICY research_jobs_execution_owner_select_policy
        ON public.research_jobs FOR SELECT TO storm_schema_owner
        USING (workspace_id = public.current_authorized_workspace_id())
    """)

    op.execute("""
        CREATE POLICY research_jobs_execution_owner_update_policy
        ON public.research_jobs FOR UPDATE TO storm_schema_owner
        USING (
            workspace_id = public.current_authorized_workspace_id()
            AND status IN ('queued', 'running', 'dispatching', 'cancel_requested', 'completed', 'failed', 'cancelled')
        )
        WITH CHECK (
            workspace_id = public.current_authorized_workspace_id()
            AND status IN ('queued', 'running', 'dispatching', 'cancel_requested', 'completed', 'failed', 'cancelled')
        )
    """)

    # Existing worker application operations, kept narrower than storm_app.
    op.execute("GRANT SELECT ON public.projects, public.documents, public.document_chunks, public.research_jobs TO storm_worker")
    op.execute("GRANT UPDATE (status, heartbeat_at, attempt_count, updated_at, celery_task_id, completed_at, polished_article, draft_article, outline, execution_time_seconds, error_message) ON public.research_jobs TO storm_worker")
    op.execute("GRANT UPDATE (parsing_status, updated_at) ON public.documents TO storm_worker")
    op.execute("GRANT SELECT, INSERT, DELETE ON public.document_chunks TO storm_worker")
    op.execute("GRANT SELECT, INSERT, DELETE ON public.citations TO storm_worker")
    op.execute("GRANT UPDATE (source_type, title, url, document_id, chunk_id, page, snippet, verification_status, updated_at, deleted_at) ON public.citations TO storm_worker")
    op.execute("GRANT SELECT, INSERT, DELETE ON public.research_artifacts TO storm_worker")
    op.execute("GRANT SELECT (workspace_id, aggregate_id, aggregate_type, created_at, payload) ON public.outbox_events TO storm_worker")
    op.execute("GRANT SELECT ON public.research_execution_configs, public.research_execution_attempts, public.research_checkpoints, public.research_attempt_checkpoint_sources TO storm_worker")

    # Keep the worker's authoritative generation increment constrained to the
    # existing queued/dispatching -> running claim transition.
    op.execute("""
        CREATE FUNCTION private_security.guard_worker_research_job_update()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RETURN NEW;
            END IF;
            IF NEW.attempt_count IS DISTINCT FROM OLD.attempt_count THEN
                IF OLD.status NOT IN ('queued', 'dispatching')
                   OR NEW.status <> 'running'
                   OR NEW.attempt_count <> OLD.attempt_count + 1 THEN
                    RAISE EXCEPTION 'invalid worker execution generation transition' USING ERRCODE = '42501';
                END IF;
            END IF;
            IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
                (OLD.status IN ('queued', 'dispatching') AND NEW.status IN ('running', 'cancelled', 'failed'))
                OR (OLD.status = 'running' AND NEW.status IN ('completed', 'failed', 'cancelled'))
                OR (OLD.status = 'cancel_requested' AND NEW.status IN ('cancelled', 'failed'))
            ) THEN
                RAISE EXCEPTION 'invalid worker research job transition' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END;
        $function$;
    """)
    op.execute("ALTER FUNCTION private_security.guard_worker_research_job_update() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.guard_worker_research_job_update() FROM PUBLIC")
    op.execute("CREATE TRIGGER research_jobs_worker_transition_guard BEFORE UPDATE ON public.research_jobs FOR EACH ROW EXECUTE FUNCTION private_security.guard_worker_research_job_update()")

    op.execute("""
        CREATE FUNCTION public.start_research_execution_attempt(
            p_workspace_id uuid,
            p_research_job_id uuid,
            p_fence_generation integer,
            p_origin text,
            p_celery_task_id text
        ) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        DECLARE
            v_job public.research_jobs%ROWTYPE;
            v_config public.research_execution_configs%ROWTYPE;
            v_existing public.research_execution_attempts%ROWTYPE;
            v_attempt_id uuid;
            v_scope uuid;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            v_scope := public.current_authorized_workspace_id();
            IF v_scope IS NULL OR v_scope <> p_workspace_id THEN
                RAISE EXCEPTION 'workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_research_job_id IS NULL
               OR p_fence_generation IS NULL OR p_fence_generation < 2
               OR p_origin IS NULL OR p_origin NOT IN ('initial', 'automatic_retry', 'manual_resume')
               OR (p_celery_task_id IS NOT NULL AND pg_catalog.length(p_celery_task_id) > 255) THEN
                RAISE EXCEPTION 'invalid attempt input' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_job FROM public.research_jobs
             WHERE workspace_id = p_workspace_id AND id = p_research_job_id
             FOR UPDATE;
            IF NOT FOUND OR v_job.engine_type <> 'native' OR v_job.status <> 'running'
               OR v_job.attempt_count <> p_fence_generation THEN
                RAISE EXCEPTION 'execution owner is not current' USING ERRCODE = '40001';
            END IF;
            SELECT * INTO v_config FROM public.research_execution_configs
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id;
            IF NOT FOUND OR v_config.engine_type <> 'native'
               OR v_config.schema_version <> 1 THEN
                RAISE EXCEPTION 'compatible execution configuration is missing' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_existing FROM public.research_execution_attempts
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND fence_generation = p_fence_generation
             FOR UPDATE;
            IF FOUND THEN
                IF v_existing.state = 'running' AND v_existing.origin = p_origin
                   AND v_existing.celery_task_id IS NOT DISTINCT FROM p_celery_task_id THEN
                    RETURN v_existing.id;
                END IF;
                RAISE EXCEPTION 'execution generation already has a different attempt' USING ERRCODE = '23505';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.research_execution_attempts
                 WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
                   AND state = 'running'
            ) THEN
                RAISE EXCEPTION 'another active execution attempt exists' USING ERRCODE = '23505';
            END IF;
            v_attempt_id := pg_catalog.gen_random_uuid();
            INSERT INTO public.research_execution_attempts (
                id, workspace_id, research_job_id, fence_generation, origin, state,
                celery_task_id, started_at, created_at, updated_at
            ) VALUES (
                v_attempt_id, p_workspace_id, p_research_job_id, p_fence_generation,
                p_origin, 'running', p_celery_task_id, pg_catalog.clock_timestamp(),
                pg_catalog.clock_timestamp(), pg_catalog.clock_timestamp()
            );
            RETURN v_attempt_id;
        END;
        $function$;
    """)

    op.execute("""
        CREATE FUNCTION public.finish_research_execution_attempt(
            p_workspace_id uuid,
            p_research_job_id uuid,
            p_attempt_id uuid,
            p_fence_generation integer,
            p_terminal_state text,
            p_failure_code text,
            p_failure_message text
        ) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        DECLARE
            v_job public.research_jobs%ROWTYPE;
            v_attempt public.research_execution_attempts%ROWTYPE;
            v_scope uuid;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            v_scope := public.current_authorized_workspace_id();
            IF v_scope IS NULL OR v_scope <> p_workspace_id THEN
                RAISE EXCEPTION 'workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_research_job_id IS NULL OR p_attempt_id IS NULL
               OR p_fence_generation IS NULL OR p_terminal_state IS NULL
               OR p_terminal_state NOT IN ('completed', 'failed', 'cancelled', 'interrupted')
               OR (p_failure_code IS NOT NULL AND pg_catalog.length(p_failure_code) > 100)
               OR (p_failure_message IS NOT NULL AND pg_catalog.length(p_failure_message) > 500) THEN
                RAISE EXCEPTION 'invalid attempt finalization input' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_job FROM public.research_jobs
             WHERE workspace_id = p_workspace_id AND id = p_research_job_id
             FOR UPDATE;
            IF NOT FOUND OR v_job.attempt_count <> p_fence_generation THEN
                RAISE EXCEPTION 'execution owner is no longer current' USING ERRCODE = '40001';
            END IF;
            IF NOT (
                (p_terminal_state = 'completed' AND v_job.status = 'completed')
                OR (p_terminal_state = 'failed' AND v_job.status = 'failed')
                OR (p_terminal_state = 'cancelled' AND v_job.status = 'cancelled')
                OR (p_terminal_state = 'interrupted' AND v_job.status IN ('queued', 'failed'))
            ) THEN
                RAISE EXCEPTION 'job and attempt terminal states do not agree' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_attempt FROM public.research_execution_attempts
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND id = p_attempt_id FOR UPDATE;
            IF NOT FOUND OR v_attempt.fence_generation <> p_fence_generation THEN
                RAISE EXCEPTION 'attempt identity or generation mismatch' USING ERRCODE = '40001';
            END IF;
            IF v_attempt.state <> 'running' THEN
                IF v_attempt.state = p_terminal_state
                   AND v_attempt.failure_code IS NOT DISTINCT FROM p_failure_code
                   AND v_attempt.failure_message IS NOT DISTINCT FROM p_failure_message THEN
                    RETURN v_attempt.id;
                END IF;
                RAISE EXCEPTION 'terminal attempt is immutable' USING ERRCODE = '23505';
            END IF;
            UPDATE public.research_execution_attempts
               SET state = p_terminal_state,
                   ended_at = pg_catalog.clock_timestamp(),
                   failure_code = p_failure_code,
                   failure_message = p_failure_message,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND id = p_attempt_id AND state = 'running';
            RETURN p_attempt_id;
        END;
        $function$;
    """)

    op.execute("""
        CREATE FUNCTION public.publish_research_checkpoint(
            p_workspace_id uuid,
            p_project_id uuid,
            p_research_job_id uuid,
            p_attempt_id uuid,
            p_fence_generation integer,
            p_execution_config_id uuid,
            p_engine_type text,
            p_completed_stage text,
            p_schema_version integer,
            p_pipeline_version text,
            p_config_sha256 text,
            p_payload_canonical bytea
        ) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        DECLARE
            v_job public.research_jobs%ROWTYPE;
            v_attempt public.research_execution_attempts%ROWTYPE;
            v_config public.research_execution_configs%ROWTYPE;
            v_existing public.research_checkpoints%ROWTYPE;
            v_payload jsonb;
            v_payload_bytes integer;
            v_payload_sha256 text;
            v_checkpoint_id uuid;
            v_scope uuid;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            v_scope := public.current_authorized_workspace_id();
            IF v_scope IS NULL OR v_scope <> p_workspace_id THEN
                RAISE EXCEPTION 'workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_project_id IS NULL OR p_research_job_id IS NULL
               OR p_attempt_id IS NULL OR p_fence_generation IS NULL OR p_execution_config_id IS NULL
               OR p_engine_type IS NULL OR p_completed_stage IS NULL OR p_schema_version IS NULL
               OR p_pipeline_version IS NULL OR p_config_sha256 IS NULL
               OR p_engine_type <> 'native' OR p_completed_stage NOT IN ('evidence_ready', 'knowledge_ready', 'report_ready')
               OR p_schema_version <> 1 OR p_pipeline_version <> 'native-e2e9-v1'
               OR p_config_sha256 !~ '^[0-9a-f]{64}$' OR p_payload_canonical IS NULL THEN
                RAISE EXCEPTION 'unsupported checkpoint contract' USING ERRCODE = '22023';
            END IF;
            v_payload_bytes := pg_catalog.octet_length(p_payload_canonical);
            IF v_payload_bytes < 1 OR v_payload_bytes > 8388608 THEN
                RAISE EXCEPTION 'checkpoint payload exceeds configured size limit' USING ERRCODE = '22023';
            END IF;
            v_payload := pg_catalog.convert_from(p_payload_canonical, 'UTF8')::jsonb;
            IF pg_catalog.jsonb_typeof(v_payload) <> 'object' THEN
                RAISE EXCEPTION 'checkpoint payload must be a JSON object' USING ERRCODE = '22023';
            END IF;
            v_payload_sha256 := pg_catalog.encode(public.digest(p_payload_canonical, 'sha256'), 'hex');
            SELECT * INTO v_job FROM public.research_jobs
             WHERE workspace_id = p_workspace_id AND id = p_research_job_id
             FOR UPDATE;
            IF NOT FOUND OR v_job.status <> 'running' OR v_job.engine_type <> 'native'
               OR v_job.project_id <> p_project_id OR v_job.attempt_count <> p_fence_generation THEN
                RAISE EXCEPTION 'execution owner is no longer current' USING ERRCODE = '40001';
            END IF;
            SELECT * INTO v_attempt FROM public.research_execution_attempts
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND id = p_attempt_id FOR UPDATE;
            IF NOT FOUND OR v_attempt.state <> 'running'
               OR v_attempt.fence_generation <> p_fence_generation THEN
                RAISE EXCEPTION 'active execution attempt is not current' USING ERRCODE = '40001';
            END IF;
            SELECT * INTO v_config FROM public.research_execution_configs
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND id = p_execution_config_id;
            IF NOT FOUND OR v_config.engine_type <> p_engine_type OR v_config.schema_version <> p_schema_version
               OR v_config.config_sha256 <> p_config_sha256
               OR v_config.config_json ->> 'project_id' <> p_project_id::text THEN
                RAISE EXCEPTION 'execution configuration identity is incompatible' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_existing FROM public.research_checkpoints
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND producing_attempt_id = p_attempt_id AND completed_stage = p_completed_stage;
            IF FOUND THEN
                IF v_existing.execution_config_id = p_execution_config_id
                   AND v_existing.execution_config_sha256 = p_config_sha256
                   AND v_existing.payload_sha256 = v_payload_sha256
                   AND v_existing.payload_bytes = v_payload_bytes THEN
                    RETURN v_existing.id;
                END IF;
                RAISE EXCEPTION 'conflicting immutable checkpoint already exists' USING ERRCODE = '23505';
            END IF;
            v_checkpoint_id := pg_catalog.gen_random_uuid();
            INSERT INTO public.research_checkpoints (
                id, workspace_id, research_job_id, producing_attempt_id, execution_config_id,
                engine_type, completed_stage, schema_version, pipeline_compatibility_version,
                execution_config_sha256, payload_sha256, payload_bytes, payload_json, created_at
            ) VALUES (
                v_checkpoint_id, p_workspace_id, p_research_job_id, p_attempt_id, p_execution_config_id,
                p_engine_type, p_completed_stage, p_schema_version, p_pipeline_version,
                p_config_sha256, v_payload_sha256, v_payload_bytes, v_payload,
                pg_catalog.clock_timestamp()
            ) ON CONFLICT (workspace_id, research_job_id, producing_attempt_id, completed_stage)
              DO NOTHING;
            IF NOT FOUND THEN
                SELECT * INTO v_existing FROM public.research_checkpoints
                 WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
                   AND producing_attempt_id = p_attempt_id AND completed_stage = p_completed_stage;
                IF v_existing.execution_config_id = p_execution_config_id
                   AND v_existing.execution_config_sha256 = p_config_sha256
                   AND v_existing.payload_sha256 = v_payload_sha256
                   AND v_existing.payload_bytes = v_payload_bytes THEN
                    RETURN v_existing.id;
                END IF;
                RAISE EXCEPTION 'conflicting immutable checkpoint already exists' USING ERRCODE = '23505';
            END IF;
            RETURN v_checkpoint_id;
        END;
        $function$;
    """)

    op.execute("""
        CREATE FUNCTION public.associate_research_attempt_checkpoint(
            p_workspace_id uuid,
            p_research_job_id uuid,
            p_consuming_attempt_id uuid,
            p_fence_generation integer,
            p_checkpoint_id uuid,
            p_config_sha256 text
        ) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        DECLARE
            v_job public.research_jobs%ROWTYPE;
            v_consuming public.research_execution_attempts%ROWTYPE;
            v_producing public.research_execution_attempts%ROWTYPE;
            v_checkpoint public.research_checkpoints%ROWTYPE;
            v_source_id uuid;
            v_scope uuid;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            v_scope := public.current_authorized_workspace_id();
            IF v_scope IS NULL OR v_scope <> p_workspace_id THEN
                RAISE EXCEPTION 'workspace capability rejected' USING ERRCODE = '42501';
            END IF;
            IF p_workspace_id IS NULL OR p_research_job_id IS NULL
               OR p_consuming_attempt_id IS NULL OR p_fence_generation IS NULL
               OR p_checkpoint_id IS NULL OR p_config_sha256 IS NULL THEN
                RAISE EXCEPTION 'invalid checkpoint source input' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_job FROM public.research_jobs
             WHERE workspace_id = p_workspace_id AND id = p_research_job_id
             FOR UPDATE;
            IF NOT FOUND OR v_job.status <> 'running' OR v_job.engine_type <> 'native'
               OR v_job.attempt_count <> p_fence_generation THEN
                RAISE EXCEPTION 'consuming execution owner is no longer current' USING ERRCODE = '40001';
            END IF;
            SELECT * INTO v_consuming FROM public.research_execution_attempts
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND id = p_consuming_attempt_id FOR UPDATE;
            IF NOT FOUND OR v_consuming.state <> 'running'
               OR v_consuming.fence_generation <> p_fence_generation THEN
                RAISE EXCEPTION 'consuming attempt is not active' USING ERRCODE = '40001';
            END IF;
            SELECT * INTO v_checkpoint FROM public.research_checkpoints
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND id = p_checkpoint_id;
            IF NOT FOUND OR v_checkpoint.engine_type <> 'native' OR v_checkpoint.schema_version <> 1
               OR v_checkpoint.pipeline_compatibility_version <> 'native-e2e9-v1'
               OR v_checkpoint.execution_config_sha256 <> p_config_sha256
               OR v_checkpoint.payload_bytes NOT BETWEEN 1 AND 8388608
               OR v_checkpoint.payload_sha256 !~ '^[0-9a-f]{64}$'
               OR v_checkpoint.producing_attempt_id = p_consuming_attempt_id THEN
                RAISE EXCEPTION 'checkpoint is missing or incompatible' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO v_producing FROM public.research_execution_attempts
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND id = v_checkpoint.producing_attempt_id;
            IF NOT FOUND OR v_producing.fence_generation >= p_fence_generation
               OR v_producing.state NOT IN ('failed', 'interrupted') THEN
                RAISE EXCEPTION 'checkpoint producer is not a prior recoverable attempt' USING ERRCODE = '22023';
            END IF;
            SELECT id INTO v_source_id FROM public.research_attempt_checkpoint_sources
             WHERE workspace_id = p_workspace_id AND research_job_id = p_research_job_id
               AND attempt_id = p_consuming_attempt_id;
            IF FOUND THEN
                IF EXISTS (
                    SELECT 1 FROM public.research_attempt_checkpoint_sources
                     WHERE id = v_source_id AND checkpoint_id = p_checkpoint_id
                ) THEN
                    RETURN v_source_id;
                END IF;
                RAISE EXCEPTION 'consuming attempt already references a different checkpoint' USING ERRCODE = '23505';
            END IF;
            v_source_id := pg_catalog.gen_random_uuid();
            INSERT INTO public.research_attempt_checkpoint_sources (
                id, workspace_id, research_job_id, attempt_id, checkpoint_id, created_at
            ) VALUES (
                v_source_id, p_workspace_id, p_research_job_id, p_consuming_attempt_id,
                p_checkpoint_id, pg_catalog.clock_timestamp()
            );
            RETURN v_source_id;
        END;
        $function$;
    """)

    for signature in (
        "public.start_research_execution_attempt(uuid,uuid,integer,text,text)",
        "public.finish_research_execution_attempt(uuid,uuid,uuid,integer,text,text,text)",
        "public.publish_research_checkpoint(uuid,uuid,uuid,uuid,integer,uuid,text,text,integer,text,text,bytea)",
        "public.associate_research_attempt_checkpoint(uuid,uuid,uuid,integer,uuid,text)",
    ):
        op.execute(f"ALTER FUNCTION {signature} OWNER TO storm_schema_owner")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC, storm_app, storm_dispatcher")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO storm_worker")

    op.execute("ALTER FUNCTION private_security.guard_worker_research_job_update() OWNER TO storm_schema_owner")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("DROP TRIGGER IF EXISTS research_jobs_worker_transition_guard ON public.research_jobs")
    op.execute("DROP FUNCTION IF EXISTS private_security.guard_worker_research_job_update()")
    for signature in (
        "public.associate_research_attempt_checkpoint(uuid,uuid,uuid,integer,uuid,text)",
        "public.publish_research_checkpoint(uuid,uuid,uuid,uuid,integer,uuid,text,text,integer,text,text,bytea)",
        "public.finish_research_execution_attempt(uuid,uuid,uuid,integer,text,text,text)",
        "public.start_research_execution_attempt(uuid,uuid,integer,text,text)",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {signature}")
    op.execute("REVOKE EXECUTE ON FUNCTION public.current_authorized_workspace_id() FROM storm_worker, storm_schema_owner")
    op.execute("REVOKE SELECT ON public.research_execution_configs, public.research_execution_attempts, public.research_checkpoints, public.research_attempt_checkpoint_sources FROM storm_worker")
    op.execute("REVOKE SELECT, INSERT, DELETE ON public.research_artifacts, public.citations, public.document_chunks FROM storm_worker")
    op.execute("REVOKE UPDATE (source_type, title, url, document_id, chunk_id, page, snippet, verification_status, updated_at, deleted_at) ON public.citations FROM storm_worker")
    op.execute("REVOKE UPDATE (parsing_status, updated_at) ON public.documents FROM storm_worker")
    op.execute("REVOKE UPDATE (status, heartbeat_at, attempt_count, updated_at, celery_task_id, completed_at, polished_article, draft_article, outline, execution_time_seconds, error_message) ON public.research_jobs FROM storm_worker")
    op.execute("REVOKE SELECT ON public.projects, public.documents, public.research_jobs FROM storm_worker")
    op.execute("REVOKE SELECT (workspace_id, aggregate_id, aggregate_type, created_at, payload) ON public.outbox_events FROM storm_worker")
    op.execute("REVOKE ALL PRIVILEGES ON public.projects, public.research_jobs, public.outbox_events, public.citations, public.research_artifacts, public.documents, public.document_chunks, public.research_execution_configs, public.research_execution_attempts, public.research_checkpoints, public.research_attempt_checkpoint_sources FROM storm_worker")

    for table in (
        "projects", "research_jobs", "outbox_events", "citations", "research_artifacts",
        "documents", "document_chunks", "research_execution_configs",
        "research_execution_attempts", "research_checkpoints",
        "research_attempt_checkpoint_sources",
    ):
        policy = f"{table}_worker_workspace_policy"
        op.execute(f"DROP POLICY IF EXISTS {policy} ON public.{table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_worker_select_policy ON public.{table}")

    for policy, table in (
        ("research_execution_configs_owner_select_policy", "research_execution_configs"),
        ("research_execution_attempts_owner_select_policy", "research_execution_attempts"),
        ("research_execution_attempts_owner_insert_policy", "research_execution_attempts"),
        ("research_execution_attempts_owner_update_policy", "research_execution_attempts"),
        ("research_checkpoints_owner_select_policy", "research_checkpoints"),
        ("research_checkpoints_owner_insert_policy", "research_checkpoints"),
        ("research_attempt_checkpoint_sources_owner_select_policy", "research_attempt_checkpoint_sources"),
        ("research_attempt_checkpoint_sources_owner_insert_policy", "research_attempt_checkpoint_sources"),
    ):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON public.{table}")
    op.execute("DROP POLICY IF EXISTS research_jobs_execution_owner_select_policy ON public.research_jobs")
    op.execute("DROP POLICY IF EXISTS research_jobs_execution_owner_update_policy ON public.research_jobs")

    op.drop_constraint("uq_research_checkpoints_attempt_stage", "research_checkpoints", type_="unique")
    op.execute("DO $revoke$ BEGIN EXECUTE pg_catalog.format('REVOKE CONNECT ON DATABASE %I FROM storm_worker', pg_catalog.current_database()); END; $revoke$;")
    op.execute("REVOKE USAGE ON SCHEMA public FROM storm_worker")
