"""Add transaction-serialized research queue and execution admission."""

from typing import Sequence, Union

from alembic import op


revision: str = "0042_research_admission_control"
down_revision: Union[str, None] = "0041_fix_corpus_config_visibility"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE TABLE private_security.research_admission_global (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            queued_count integer NOT NULL DEFAULT 0 CHECK (queued_count >= 0),
            executing_count integer NOT NULL DEFAULT 0 CHECK (executing_count >= 0)
        )
    """)
    op.execute("""
        CREATE TABLE private_security.research_admission_users (
            user_id uuid PRIMARY KEY,
            queued_count integer NOT NULL DEFAULT 0 CHECK (queued_count >= 0),
            executing_count integer NOT NULL DEFAULT 0 CHECK (executing_count >= 0)
        )
    """)
    op.execute("ALTER TABLE private_security.research_admission_global OWNER TO storm_schema_owner")
    op.execute("ALTER TABLE private_security.research_admission_users OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON private_security.research_admission_global, private_security.research_admission_users FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("INSERT INTO private_security.research_admission_global(singleton) VALUES (true)")
    op.execute("""
        INSERT INTO private_security.research_admission_global(singleton, queued_count, executing_count)
        SELECT true,
               count(*) FILTER (WHERE status = 'queued')::integer,
               count(*) FILTER (WHERE status IN ('dispatching', 'running', 'cancel_requested'))::integer
          FROM public.research_jobs
        ON CONFLICT (singleton) DO UPDATE
          SET queued_count = EXCLUDED.queued_count,
              executing_count = EXCLUDED.executing_count
    """)
    op.execute("""
        INSERT INTO private_security.research_admission_users(user_id, queued_count, executing_count)
        SELECT created_by_user_id,
               count(*) FILTER (WHERE status = 'queued')::integer,
               count(*) FILTER (WHERE status IN ('dispatching', 'running', 'cancel_requested'))::integer
          FROM public.research_jobs
         WHERE created_by_user_id IS NOT NULL
         GROUP BY created_by_user_id
    """)

    op.execute(r"""
        CREATE FUNCTION private_security.adjust_research_admission_counts(
            p_user_id uuid, p_queued_delta integer, p_executing_delta integer
        ) RETURNS void LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        BEGIN
            IF p_queued_delta = 0 AND p_executing_delta = 0 THEN RETURN; END IF;
            UPDATE private_security.research_admission_global
               SET queued_count = queued_count + p_queued_delta,
                   executing_count = executing_count + p_executing_delta
             WHERE singleton = true;
            IF p_user_id IS NOT NULL THEN
                INSERT INTO private_security.research_admission_users(user_id, queued_count, executing_count)
                VALUES (p_user_id, p_queued_delta, p_executing_delta)
                ON CONFLICT (user_id) DO UPDATE
                    SET queued_count = private_security.research_admission_users.queued_count + EXCLUDED.queued_count,
                        executing_count = private_security.research_admission_users.executing_count + EXCLUDED.executing_count;
                DELETE FROM private_security.research_admission_users
                 WHERE user_id = p_user_id AND queued_count = 0 AND executing_count = 0;
            END IF;
        END
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.adjust_research_admission_counts(uuid,integer,integer) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.adjust_research_admission_counts(uuid,integer,integer) FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")

    op.execute(r"""
        CREATE FUNCTION private_security.track_research_admission_counts()
        RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            old_q integer := 0;
            old_e integer := 0;
            new_q integer := 0;
            new_e integer := 0;
            old_user uuid;
            new_user uuid;
        BEGIN
            PERFORM pg_catalog.pg_advisory_xact_lock(1380993096, 1);
            IF TG_OP <> 'INSERT' THEN
                old_user := OLD.created_by_user_id;
                old_q := CASE WHEN OLD.status = 'queued' THEN 1 ELSE 0 END;
                old_e := CASE WHEN OLD.status IN ('dispatching', 'running', 'cancel_requested') THEN 1 ELSE 0 END;
            END IF;
            IF TG_OP <> 'DELETE' THEN
                new_user := NEW.created_by_user_id;
                new_q := CASE WHEN NEW.status = 'queued' THEN 1 ELSE 0 END;
                new_e := CASE WHEN NEW.status IN ('dispatching', 'running', 'cancel_requested') THEN 1 ELSE 0 END;
            END IF;
            IF TG_OP = 'INSERT' THEN
                PERFORM private_security.adjust_research_admission_counts(new_user, new_q, new_e);
            ELSIF TG_OP = 'DELETE' THEN
                PERFORM private_security.adjust_research_admission_counts(old_user, -old_q, -old_e);
            ELSIF old_user IS DISTINCT FROM new_user THEN
                PERFORM private_security.adjust_research_admission_counts(old_user, -old_q, -old_e);
                PERFORM private_security.adjust_research_admission_counts(new_user, new_q, new_e);
            ELSE
                PERFORM private_security.adjust_research_admission_counts(
                    new_user, new_q - old_q, new_e - old_e
                );
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.track_research_admission_counts() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.track_research_admission_counts() FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("""
        CREATE TRIGGER trg_research_admission_counts_insert_delete
        AFTER INSERT OR DELETE ON public.research_jobs
        FOR EACH ROW EXECUTE FUNCTION private_security.track_research_admission_counts()
    """)
    op.execute("""
        CREATE TRIGGER trg_research_admission_counts_update
        AFTER UPDATE OF status, created_by_user_id ON public.research_jobs
        FOR EACH ROW EXECUTE FUNCTION private_security.track_research_admission_counts()
    """)

    op.execute(r"""
        CREATE FUNCTION public.admit_research_submission(
            p_user_id uuid, p_max_queued_per_user integer, p_max_queued_global integer
        ) RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_user_id uuid;
            v_user_queued integer;
            v_global_queued integer;
        BEGIN
            IF session_user <> 'storm_app' THEN
                RAISE EXCEPTION 'research submission admission is restricted to the application role' USING ERRCODE = '42501';
            END IF;
            v_user_id := public.current_authorized_user_id();
            IF v_user_id IS NULL OR p_user_id IS DISTINCT FROM v_user_id THEN
                RAISE EXCEPTION 'signed account context does not match research submitter' USING ERRCODE = '42501';
            END IF;
            IF p_max_queued_per_user NOT BETWEEN 1 AND 10000 OR p_max_queued_global NOT BETWEEN 1 AND 100000 THEN
                RAISE EXCEPTION 'research admission limits are invalid' USING ERRCODE = '22023';
            END IF;
            PERFORM pg_catalog.pg_advisory_xact_lock(1380993096, 1);
            SELECT queued_count INTO v_global_queued
              FROM private_security.research_admission_global WHERE singleton = true;
            SELECT queued_count INTO v_user_queued
              FROM private_security.research_admission_users WHERE user_id = v_user_id;
            IF coalesce(v_global_queued, 0) >= p_max_queued_global
               OR coalesce(v_user_queued, 0) >= p_max_queued_per_user THEN
                RETURN false;
            END IF;
            RETURN true;
        END
        $function$
    """)
    op.execute("ALTER FUNCTION public.admit_research_submission(uuid,integer,integer) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.admit_research_submission(uuid,integer,integer) FROM PUBLIC, storm_worker, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.admit_research_submission(uuid,integer,integer) TO storm_app")

    op.execute(r"""
        CREATE FUNCTION public.admit_research_execution(
            p_job_id uuid, p_task_id uuid, p_max_per_user integer, p_max_global integer
        ) RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_claims jsonb;
            v_workspace_id uuid;
            v_user_id uuid;
            v_user_executing integer;
            v_global_executing integer;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'research execution admission is restricted to the worker role' USING ERRCODE = '42501';
            END IF;
            IF p_max_per_user NOT BETWEEN 1 AND 1000 OR p_max_global NOT BETWEEN 1 AND 10000 THEN
                RAISE EXCEPTION 'research execution limits are invalid' USING ERRCODE = '22023';
            END IF;
            v_workspace_id := public.current_authorized_workspace_id();
            v_claims := private_security.worker_ticket_claims(false);
            IF v_workspace_id IS NULL OR v_claims IS NULL
               OR v_claims->>'purpose' <> 'research_job'
               OR v_claims->>'workspace_id' <> v_workspace_id::text
               OR v_claims->>'job_id' <> p_job_id::text
               OR v_claims->>'task_id' <> p_task_id::text THEN
                RAISE EXCEPTION 'worker dispatch capability does not match admission request' USING ERRCODE = '42501';
            END IF;
            SELECT created_by_user_id INTO v_user_id
              FROM public.research_jobs
             WHERE workspace_id = v_workspace_id AND id = p_job_id
               AND status IN ('queued', 'dispatching');
            IF NOT FOUND THEN
                RAISE EXCEPTION 'research job is not eligible for execution admission' USING ERRCODE = '40001';
            END IF;
            PERFORM pg_catalog.pg_advisory_xact_lock(1380993096, 1);
            SELECT executing_count INTO v_global_executing
              FROM private_security.research_admission_global WHERE singleton = true;
            IF v_user_id IS NOT NULL THEN
                SELECT executing_count INTO v_user_executing
                  FROM private_security.research_admission_users WHERE user_id = v_user_id;
            END IF;
            IF coalesce(v_global_executing, 0) >= p_max_global
               OR (v_user_id IS NOT NULL AND coalesce(v_user_executing, 0) >= p_max_per_user) THEN
                RETURN false;
            END IF;
            RETURN true;
        END
        $function$
    """)
    op.execute("ALTER FUNCTION public.admit_research_execution(uuid,uuid,integer,integer) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.admit_research_execution(uuid,uuid,integer,integer) FROM PUBLIC, storm_app, storm_dispatcher")
    op.execute("GRANT EXECUTE ON FUNCTION public.admit_research_execution(uuid,uuid,integer,integer) TO storm_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP FUNCTION IF EXISTS public.admit_research_execution(uuid,uuid,integer,integer)")
    op.execute("DROP FUNCTION IF EXISTS public.admit_research_submission(uuid,integer,integer)")
    op.execute("DROP TRIGGER IF EXISTS trg_research_admission_counts_insert_delete ON public.research_jobs")
    op.execute("DROP TRIGGER IF EXISTS trg_research_admission_counts_update ON public.research_jobs")
    op.execute("DROP FUNCTION IF EXISTS private_security.track_research_admission_counts()")
    op.execute("DROP FUNCTION IF EXISTS private_security.adjust_research_admission_counts(uuid,integer,integer)")
    op.execute("DROP TABLE IF EXISTS private_security.research_admission_users")
    op.execute("DROP TABLE IF EXISTS private_security.research_admission_global")
