"""Support bounded stale-job retry recovery and outbox redispatch under RLS.

Revision ID: 0009_stale_job_retry_recovery
Revises: 0008_workspace_scoped_idempotency
Create Date: 2026-11-25 21:05:00.000000

Updates storm_schema_owner RLS policies on research_jobs and outbox_events and
extends public.recover_stale_research_jobs to:
- Retry eligible stale running/dispatching jobs up to p_max_attempts actual
  executions by transitioning them atomically to 'queued' and inserting a
  corresponding pending 'job.dispatch' outbox event in the same transaction.
- Mark stale jobs that have reached the execution limit permanently 'failed'.
- Finalize abandoned 'cancel_requested' jobs to 'cancelled' without retrying.
- Lock candidate rows with FOR UPDATE SKIP LOCKED to avoid concurrent recovery
  duplication or interfering with live worker commits.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0009_stale_job_retry_recovery"
down_revision: Union[str, None] = "0008_workspace_scoped_idempotency"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Allow SECURITY DEFINER owner functions to read/update queued, cancel_requested,
    # and cancelled jobs during atomic recovery while keeping direct table access
    # revoked from storm_dispatcher.
    op.execute("DROP POLICY IF EXISTS research_jobs_owner_select_policy ON public.research_jobs")
    op.execute(
        "CREATE POLICY research_jobs_owner_select_policy ON public.research_jobs "
        "FOR SELECT TO storm_schema_owner "
        "USING (status IN ('queued','running','dispatching','cancel_requested','failed','cancelled'))"
    )

    op.execute("DROP POLICY IF EXISTS research_jobs_owner_update_policy ON public.research_jobs")
    op.execute(
        "CREATE POLICY research_jobs_owner_update_policy ON public.research_jobs "
        "FOR UPDATE TO storm_schema_owner "
        "USING (status IN ('running','dispatching','cancel_requested')) "
        "WITH CHECK (status IN ('queued','failed','cancelled'))"
    )

    op.execute("DROP POLICY IF EXISTS outbox_events_owner_insert_policy ON public.outbox_events")
    op.execute(
        "CREATE POLICY outbox_events_owner_insert_policy ON public.outbox_events "
        "FOR INSERT TO storm_schema_owner "
        "WITH CHECK (status = 'pending' AND aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')"
    )

    op.execute("DROP FUNCTION IF EXISTS public.recover_stale_research_jobs(timestamptz,timestamptz,text)")
    op.execute("""
        CREATE FUNCTION public.recover_stale_research_jobs(
            p_cutoff timestamptz,
            p_completed_at timestamptz,
            p_error text,
            p_max_attempts integer
        )
        RETURNS TABLE(
            research_job_id uuid,
            workspace_id uuid,
            resulting_status text,
            resulting_attempt_count integer
        )
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        DECLARE
            v_job record;
            v_max_stored_attempt_count integer;
            v_payload json;
        BEGIN
            IF p_cutoff IS NULL
               OR p_completed_at IS NULL
               OR p_error IS NULL
               OR p_max_attempts IS NULL
               OR p_max_attempts NOT BETWEEN 1 AND 20 THEN
                RAISE EXCEPTION 'invalid stale recovery input' USING ERRCODE='22023';
            END IF;

            -- ResearchJob.attempt_count starts at 1 in 'queued' and increments +1 on each
            -- worker claim (1st execution = 2, 2nd = 3, 3rd = 4). Thus p_max_attempts
            -- actual executions correspond to stored attempt_count = p_max_attempts + 1.
            v_max_stored_attempt_count := p_max_attempts + 1;

            FOR v_job IN
                SELECT
                    job.id,
                    job.workspace_id,
                    job.project_id,
                    job.topic,
                    job.engine_type,
                    job.status,
                    job.attempt_count
                FROM public.research_jobs AS job
                WHERE (
                    job.status IN ('running', 'dispatching')
                    AND COALESCE(job.heartbeat_at, job.updated_at) < p_cutoff
                ) OR (
                    job.status = 'cancel_requested'
                    AND GREATEST(COALESCE(job.heartbeat_at, job.updated_at), job.updated_at) < p_cutoff
                )
                ORDER BY job.updated_at ASC, job.id ASC
                FOR UPDATE SKIP LOCKED
            LOOP
                IF v_job.status = 'cancel_requested' THEN
                    UPDATE public.research_jobs
                       SET status = 'cancelled',
                           completed_at = p_completed_at,
                           error_message = 'Job cancelled by user request',
                           heartbeat_at = NULL,
                           updated_at = p_completed_at
                     WHERE id = v_job.id
                       AND status = 'cancel_requested';

                    IF FOUND THEN
                        research_job_id := v_job.id;
                        workspace_id := v_job.workspace_id;
                        resulting_status := 'cancelled';
                        resulting_attempt_count := v_job.attempt_count;
                        RETURN NEXT;
                    END IF;
                ELSIF v_job.attempt_count < v_max_stored_attempt_count THEN
                    UPDATE public.research_jobs
                       SET status = 'queued',
                           heartbeat_at = NULL,
                           celery_task_id = NULL,
                           error_message = NULL,
                           updated_at = p_completed_at
                     WHERE id = v_job.id
                       AND status IN ('running', 'dispatching');

                    IF FOUND THEN
                        v_payload := NULL;
                        SELECT oe.payload
                          INTO v_payload
                          FROM public.outbox_events AS oe
                         WHERE oe.workspace_id = v_job.workspace_id
                           AND oe.aggregate_type = 'research_jobs'
                           AND oe.aggregate_id = v_job.id
                           AND oe.event_type = 'job.dispatch'
                         ORDER BY oe.created_at DESC, oe.id DESC
                         LIMIT 1;

                        IF v_payload IS NULL THEN
                            v_payload := pg_catalog.json_build_object(
                                'job_id', v_job.id::text,
                                'workspace_id', v_job.workspace_id::text,
                                'project_id', v_job.project_id::text,
                                'topic', v_job.topic,
                                'engine_type', v_job.engine_type,
                                'parameters', '{}'::json
                            );
                        END IF;

                        INSERT INTO public.outbox_events (
                            id,
                            event_type,
                            aggregate_type,
                            aggregate_id,
                            workspace_id,
                            payload,
                            status,
                            retry_count,
                            created_at,
                            updated_at
                        )
                        SELECT
                            pg_catalog.gen_random_uuid(),
                            'job.dispatch',
                            'research_jobs',
                            v_job.id,
                            v_job.workspace_id,
                            v_payload,
                            'pending',
                            0,
                            p_completed_at,
                            p_completed_at
                        WHERE NOT EXISTS (
                            SELECT 1
                              FROM public.outbox_events AS active_oe
                             WHERE active_oe.workspace_id = v_job.workspace_id
                               AND active_oe.aggregate_type = 'research_jobs'
                               AND active_oe.aggregate_id = v_job.id
                               AND active_oe.event_type = 'job.dispatch'
                               AND active_oe.status IN ('pending', 'processing')
                        );

                        research_job_id := v_job.id;
                        workspace_id := v_job.workspace_id;
                        resulting_status := 'queued';
                        resulting_attempt_count := v_job.attempt_count;
                        RETURN NEXT;
                    END IF;
                ELSE
                    UPDATE public.research_jobs
                       SET status = 'failed',
                           completed_at = p_completed_at,
                           error_message = left(p_error, 1000),
                           heartbeat_at = NULL,
                           updated_at = p_completed_at
                     WHERE id = v_job.id
                       AND status IN ('running', 'dispatching');

                    IF FOUND THEN
                        research_job_id := v_job.id;
                        workspace_id := v_job.workspace_id;
                        resulting_status := 'failed';
                        resulting_attempt_count := v_job.attempt_count;
                        RETURN NEXT;
                    END IF;
                END IF;
            END LOOP;
        END;
        $$
    """)
    op.execute(
        "ALTER FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text,integer) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text,integer) "
        "FROM PUBLIC, storm_app"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text,integer) "
        "TO storm_dispatcher"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("DROP FUNCTION IF EXISTS public.recover_stale_research_jobs(timestamptz,timestamptz,text,integer)")
    op.execute("DROP POLICY IF EXISTS outbox_events_owner_insert_policy ON public.outbox_events")
    op.execute("DROP POLICY IF EXISTS research_jobs_owner_select_policy ON public.research_jobs")
    op.execute("DROP POLICY IF EXISTS research_jobs_owner_update_policy ON public.research_jobs")

    op.execute(
        "CREATE POLICY research_jobs_owner_select_policy ON public.research_jobs "
        "FOR SELECT TO storm_schema_owner USING (status IN ('running','dispatching','failed'))"
    )
    op.execute(
        "CREATE POLICY research_jobs_owner_update_policy ON public.research_jobs "
        "FOR UPDATE TO storm_schema_owner USING (status IN ('running','dispatching')) WITH CHECK (status='failed')"
    )

    op.execute("""
        CREATE FUNCTION public.recover_stale_research_jobs(p_cutoff timestamptz, p_completed_at timestamptz, p_error text)
        RETURNS TABLE(research_job_id uuid, workspace_id uuid)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        BEGIN
            IF p_cutoff IS NULL OR p_completed_at IS NULL OR p_error IS NULL THEN
                RAISE EXCEPTION 'invalid stale recovery input' USING ERRCODE='22023';
            END IF;
            RETURN QUERY
            UPDATE public.research_jobs AS job
               SET status='failed', completed_at=p_completed_at,
                   error_message=left(p_error,1000), updated_at=p_completed_at
             WHERE job.status IN ('running','dispatching')
               AND COALESCE(job.heartbeat_at,job.updated_at) < p_cutoff
             RETURNING job.id, job.workspace_id;
        END;
        $$
    """)
    op.execute("ALTER FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text) TO storm_dispatcher")
