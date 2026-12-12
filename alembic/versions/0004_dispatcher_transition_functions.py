"""Keep terminal rows out of dispatcher SELECT while authorizing transitions.

Revision ID: 0004_dispatcher_transition_functions
Revises: 0003_secure_dispatcher_role
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0004_dispatcher_transition_functions"
down_revision: Union[str, None] = "0003_secure_dispatcher_role"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # SELECT policies also gate rows needed by UPDATE. Keep terminal rows private to
    # the non-login owner and expose only narrowly scoped state-transition functions.
    op.execute("DROP POLICY outbox_events_dispatcher_policy ON public.outbox_events")
    op.execute("CREATE POLICY outbox_events_dispatcher_select_policy ON public.outbox_events FOR SELECT TO storm_dispatcher USING (status IN ('pending','processing'))")
    op.execute("CREATE POLICY outbox_events_dispatcher_update_policy ON public.outbox_events FOR UPDATE TO storm_dispatcher USING (status IN ('pending','processing')) WITH CHECK (status IN ('pending','processing','published','failed'))")
    op.execute("REVOKE SELECT ON public.outbox_events FROM storm_dispatcher")
    op.execute("GRANT SELECT (id, aggregate_id, workspace_id, created_at, retry_count, status, updated_at) ON public.outbox_events TO storm_dispatcher")
    op.execute("REVOKE UPDATE (retry_count, last_error, published_at) ON public.outbox_events FROM storm_dispatcher")

    op.execute("DROP POLICY research_jobs_dispatcher_policy ON public.research_jobs")
    op.execute("REVOKE SELECT (id, workspace_id, status, heartbeat_at, updated_at), UPDATE (status, completed_at, error_message, updated_at) ON public.research_jobs FROM storm_dispatcher")

    op.execute("CREATE POLICY outbox_events_owner_select_policy ON public.outbox_events FOR SELECT TO storm_schema_owner USING (status IN ('pending','processing','published','failed'))")
    op.execute("CREATE POLICY outbox_events_owner_update_policy ON public.outbox_events FOR UPDATE TO storm_schema_owner USING (status IN ('pending','processing')) WITH CHECK (status IN ('pending','processing','published','failed'))")
    op.execute("CREATE POLICY research_jobs_owner_select_policy ON public.research_jobs FOR SELECT TO storm_schema_owner USING (status IN ('running','dispatching','failed'))")
    op.execute("CREATE POLICY research_jobs_owner_update_policy ON public.research_jobs FOR UPDATE TO storm_schema_owner USING (status IN ('running','dispatching')) WITH CHECK (status='failed')")

    op.execute("""
        CREATE FUNCTION public.mark_outbox_published(p_event_id uuid, p_published_at timestamptz)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        DECLARE changed integer;
        BEGIN
            IF p_event_id IS NULL OR p_published_at IS NULL THEN
                RAISE EXCEPTION 'event id and publish time are required' USING ERRCODE='22023';
            END IF;
            UPDATE public.outbox_events
               SET status='published', published_at=p_published_at, last_error=NULL, updated_at=clock_timestamp()
             WHERE id=p_event_id AND status='processing';
            GET DIAGNOSTICS changed = ROW_COUNT;
            RETURN changed=1;
        END;
        $$
    """)
    op.execute("ALTER FUNCTION public.mark_outbox_published(uuid,timestamptz) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.mark_outbox_published(uuid,timestamptz) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.mark_outbox_published(uuid,timestamptz) TO storm_dispatcher")

    op.execute("""
        CREATE FUNCTION public.record_outbox_failure(p_event_id uuid, p_error text, p_max_retries integer)
        RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
        DECLARE resulting_status text;
        BEGIN
            IF p_event_id IS NULL OR p_error IS NULL OR p_max_retries IS NULL OR p_max_retries NOT BETWEEN 1 AND 100 THEN
                RAISE EXCEPTION 'invalid outbox failure input' USING ERRCODE='22023';
            END IF;
            UPDATE public.outbox_events
               SET retry_count=retry_count+1,
                   last_error=left(p_error,1000),
                   status=CASE WHEN retry_count+1 >= p_max_retries THEN 'failed' ELSE 'pending' END,
                   updated_at=clock_timestamp()
             WHERE id=p_event_id AND status='processing'
             RETURNING status INTO resulting_status;
            RETURN resulting_status;
        END;
        $$
    """)
    op.execute("ALTER FUNCTION public.record_outbox_failure(uuid,text,integer) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.record_outbox_failure(uuid,text,integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.record_outbox_failure(uuid,text,integer) TO storm_dispatcher")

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


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("DROP FUNCTION public.recover_stale_research_jobs(timestamptz,timestamptz,text)")
    op.execute("DROP FUNCTION public.record_outbox_failure(uuid,text,integer)")
    op.execute("DROP FUNCTION public.mark_outbox_published(uuid,timestamptz)")
    for policy in (
        "outbox_events_owner_select_policy", "outbox_events_owner_update_policy",
        "research_jobs_owner_select_policy", "research_jobs_owner_update_policy",
        "outbox_events_dispatcher_select_policy", "outbox_events_dispatcher_update_policy",
    ):
        table = "research_jobs" if policy.startswith("research_jobs") else "outbox_events"
        op.execute(f"DROP POLICY {policy} ON public.{table}")

    op.execute("GRANT SELECT ON public.outbox_events TO storm_dispatcher")
    op.execute("GRANT UPDATE (status, retry_count, last_error, published_at, updated_at) ON public.outbox_events TO storm_dispatcher")
    op.execute("GRANT SELECT (id, workspace_id, status, heartbeat_at, updated_at), UPDATE (status, completed_at, error_message, updated_at) ON public.research_jobs TO storm_dispatcher")
    op.execute("CREATE POLICY research_jobs_dispatcher_policy ON public.research_jobs TO storm_dispatcher USING (status IN ('running','dispatching')) WITH CHECK (status='failed')")
    op.execute("CREATE POLICY outbox_events_dispatcher_policy ON public.outbox_events TO storm_dispatcher USING (status IN ('pending','processing')) WITH CHECK (status IN ('pending','processing','published','failed'))")
