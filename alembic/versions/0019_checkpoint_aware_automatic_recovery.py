"""Add trusted stale execution attempt reconciliation for automatic recovery.

Revision ID: 0019_checkpoint_aware_automatic_recovery
Revises: 0018_durable_manual_resume_requests

This additive migration introduces a SECURITY DEFINER function that the
dispatcher-bound recovery service can use to reconcile abandoned durable
execution attempts left in 'running' state after a worker crash. It does not
create roles, credentials, or tables. The function is granted only to
storm_dispatcher and operates exclusively on stale jobs selected by the
existing recovery service.

Checkpoint-aware automatic recovery remains gated by
NATIVE_CHECKPOINT_INTEGRATION_ENABLED and NATIVE_CHECKPOINT_RUNTIME_READY
(both false by default). This migration does not activate any recovery path.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0019_checkpoint_aware_automatic_recovery"
down_revision: Union[str, None] = "0018_durable_manual_resume_requests"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        """
        CREATE FUNCTION public.reconcile_stale_execution_attempt(
            p_workspace_id uuid,
            p_research_job_id uuid,
            p_fence_generation integer
        ) RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        DECLARE
            v_attempt public.research_execution_attempts%ROWTYPE;
        BEGIN
            IF p_workspace_id IS NULL OR p_research_job_id IS NULL
               OR p_fence_generation IS NULL OR p_fence_generation < 1 THEN
                RAISE EXCEPTION 'invalid stale attempt reconciliation input'
                USING ERRCODE = '22023';
            END IF;

            SELECT * INTO v_attempt
              FROM public.research_execution_attempts
             WHERE workspace_id = p_workspace_id
               AND research_job_id = p_research_job_id
               AND fence_generation = p_fence_generation
             FOR UPDATE;

            IF NOT FOUND THEN
                RETURN NULL;
            END IF;

            IF v_attempt.state = 'running' THEN
                UPDATE public.research_execution_attempts
                   SET state = 'interrupted',
                       ended_at = pg_catalog.clock_timestamp(),
                       failure_code = 'worker_interrupted',
                       failure_message =
                           'Execution attempt abandoned due to worker process termination',
                       updated_at = pg_catalog.clock_timestamp()
                 WHERE workspace_id = p_workspace_id
                   AND research_job_id = p_research_job_id
                   AND id = v_attempt.id
                   AND state = 'running';
            END IF;

            RETURN v_attempt.id;
        END;
        $function$;
        """
    )

    op.execute(
        "ALTER FUNCTION public.reconcile_stale_execution_attempt(uuid,uuid,integer) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.reconcile_stale_execution_attempt(uuid,uuid,integer) "
        "FROM PUBLIC, storm_app, storm_worker"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.reconcile_stale_execution_attempt(uuid,uuid,integer) "
        "TO storm_dispatcher"
    )

    # ------------------------------------------------------------------
    # 2. select_recovery_checkpoint
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE FUNCTION public.select_recovery_checkpoint(
            p_workspace_id uuid,
            p_research_job_id uuid,
            p_execution_config_id uuid,
            p_config_sha256 text,
            p_current_attempt_count integer
        ) RETURNS TABLE(
            checkpoint_id uuid,
            producing_attempt_id uuid,
            completed_stage text,
            checkpoint_created_at timestamptz
        )
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            v_checkpoint record;
        BEGIN
            IF p_workspace_id IS NULL OR p_research_job_id IS NULL
               OR p_execution_config_id IS NULL OR p_config_sha256 IS NULL
               OR p_current_attempt_count IS NULL THEN
                RAISE EXCEPTION 'invalid recovery checkpoint selection input'
                USING ERRCODE = '22023';
            END IF;

            FOR v_checkpoint IN
                SELECT
                    ck.id,
                    ck.producing_attempt_id,
                    ck.completed_stage,
                    ck.created_at
                FROM public.research_checkpoints AS ck
                JOIN public.research_execution_attempts AS att
                  ON att.workspace_id = ck.workspace_id
                 AND att.research_job_id = ck.research_job_id
                 AND att.id = ck.producing_attempt_id
                WHERE ck.workspace_id = p_workspace_id
                  AND ck.research_job_id = p_research_job_id
                  AND ck.execution_config_id = p_execution_config_id
                  AND ck.execution_config_sha256 = p_config_sha256
                  AND ck.engine_type = 'native'
                  AND ck.schema_version = 1
                  AND ck.pipeline_compatibility_version = 'native-e2e9-v2'
                  AND ck.completed_stage IN ('evidence_ready', 'knowledge_ready', 'report_ready')
                  AND ck.payload_bytes BETWEEN 1 AND 8388608
                  AND att.state IN ('failed', 'interrupted')
                  AND att.fence_generation <= p_current_attempt_count
                ORDER BY
                    CASE ck.completed_stage
                        WHEN 'report_ready' THEN 3
                        WHEN 'knowledge_ready' THEN 2
                        WHEN 'evidence_ready' THEN 1
                        ELSE 0
                    END DESC,
                    att.fence_generation DESC,
                    ck.created_at DESC,
                    ck.id DESC
                LIMIT 25
            LOOP
                checkpoint_id := v_checkpoint.id;
                producing_attempt_id := v_checkpoint.producing_attempt_id;
                completed_stage := v_checkpoint.completed_stage;
                checkpoint_created_at := v_checkpoint.created_at;
                RETURN NEXT;
            END LOOP;
        END;
        $function$;
        """
    )

    op.execute(
        "ALTER FUNCTION public.select_recovery_checkpoint(uuid,uuid,uuid,text,integer) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.select_recovery_checkpoint(uuid,uuid,uuid,text,integer) "
        "FROM PUBLIC, storm_app, storm_worker"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.select_recovery_checkpoint(uuid,uuid,uuid,text,integer) "
        "TO storm_dispatcher"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        "REVOKE ALL ON FUNCTION public.reconcile_stale_execution_attempt(uuid,uuid,integer) "
        "FROM PUBLIC, storm_dispatcher"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS public.reconcile_stale_execution_attempt(uuid,uuid,integer)"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.select_recovery_checkpoint(uuid,uuid,uuid,text,integer) "
        "FROM PUBLIC, storm_dispatcher"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS public.select_recovery_checkpoint(uuid,uuid,uuid,text,integer)"
    )