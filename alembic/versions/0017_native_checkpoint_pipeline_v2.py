"""Allow Native E9 pipeline v2 and bind restore intent into worker tickets.

Revision ID: 0017_native_checkpoint_pipeline_v2
Revises: 0016_job_scoped_worker_capabilities

The migration strictly patches the expected definitions of the protected
checkpoint writers and worker-ticket functions. CREATE OR REPLACE preserves
their existing owner, ACLs, SECURITY DEFINER attributes, and search paths.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0017_native_checkpoint_pipeline_v2"
down_revision: Union[str, None] = "0016_job_scoped_worker_capabilities"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(r"""
        DO $migration$
        DECLARE
            v_definition text;
        BEGIN
            v_definition := pg_catalog.pg_get_functiondef(
                'public.publish_research_checkpoint(uuid,uuid,uuid,uuid,integer,uuid,text,text,integer,text,text,bytea)'::regprocedure
            );
            IF pg_catalog.strpos(v_definition, $old$p_pipeline_version <> 'native-e2e9-v1'$old$) = 0 THEN
                RAISE EXCEPTION 'publish_research_checkpoint compatibility contract differs from expected v1 source';
            END IF;
            EXECUTE pg_catalog.replace(
                v_definition,
                $old$p_pipeline_version <> 'native-e2e9-v1'$old$,
                $new$p_pipeline_version <> 'native-e2e9-v2'$new$
            );

            v_definition := pg_catalog.pg_get_functiondef(
                'public.associate_research_attempt_checkpoint(uuid,uuid,uuid,integer,uuid,text)'::regprocedure
            );
            IF pg_catalog.strpos(v_definition, $old$v_checkpoint.pipeline_compatibility_version <> 'native-e2e9-v1'$old$) = 0 THEN
                RAISE EXCEPTION 'associate_research_attempt_checkpoint compatibility contract differs from expected v1 source';
            END IF;
            EXECUTE pg_catalog.replace(
                v_definition,
                $old$v_checkpoint.pipeline_compatibility_version <> 'native-e2e9-v1'$old$,
                $new$v_checkpoint.pipeline_compatibility_version <> 'native-e2e9-v2'$new$
            );

            v_definition := pg_catalog.pg_get_functiondef(
                'private_security.worker_ticket_claims(boolean)'::regprocedure
            );
            IF pg_catalog.strpos(v_definition,
                $old$OR (v_claims->>'config_sha256' IS NOT NULL AND v_claims->>'config_sha256' !~ '^[0-9a-f]{64}$')$old$
            ) = 0 THEN
                RAISE EXCEPTION 'worker_ticket_claims contract differs from expected source';
            END IF;
            EXECUTE pg_catalog.replace(
                v_definition,
                $old$OR (v_claims->>'config_sha256' IS NOT NULL AND v_claims->>'config_sha256' !~ '^[0-9a-f]{64}$')$old$,
                $new$OR (v_claims->>'config_sha256' IS NOT NULL AND v_claims->>'config_sha256' !~ '^[0-9a-f]{64}$')
                    OR ((v_claims->>'checkpoint_id' IS NULL) <> (v_claims->>'producing_attempt_id' IS NULL))
                    OR (v_claims->>'checkpoint_id' IS NOT NULL AND v_claims->>'checkpoint_id' !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
                    OR (v_claims->>'producing_attempt_id' IS NOT NULL AND v_claims->>'producing_attempt_id' !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')$new$
            );

            v_definition := pg_catalog.pg_get_functiondef(
                'public.issue_worker_execution_capability(uuid,uuid)'::regprocedure
            );
            IF pg_catalog.strpos(v_definition, $old$v_claims jsonb;$old$) = 0
               OR pg_catalog.strpos(v_definition,
                    $old$v_claims := v_claims || pg_catalog.jsonb_build_object('key_id', v_key_id);$old$
                  ) = 0 THEN
                RAISE EXCEPTION 'issue_worker_execution_capability contract differs from expected source';
            END IF;
            v_definition := pg_catalog.replace(
                v_definition,
                $old$v_claims jsonb;$old$,
                $new$v_claims jsonb;
            v_restore jsonb;
            v_checkpoint public.research_checkpoints%ROWTYPE;
            v_producing public.research_execution_attempts%ROWTYPE;
            v_checkpoint_id uuid;
            v_producing_attempt_id uuid;$new$
            );
            v_definition := pg_catalog.replace(
                v_definition,
                $old$v_claims := v_claims || pg_catalog.jsonb_build_object('key_id', v_key_id);$old$,
                $new$IF v_event.payload ? 'checkpoint_restore' THEN
                IF v_purpose <> 'research_job'
                   OR v_origin NOT IN ('manual_resume', 'automatic_retry')
                   OR v_event.payload->>'execution_origin' IS DISTINCT FROM v_origin THEN
                    RAISE EXCEPTION 'checkpoint restore intent is not authorized' USING ERRCODE = '42501';
                END IF;
                v_restore := v_event.payload->'checkpoint_restore';
                IF pg_catalog.jsonb_typeof(v_restore) <> 'object'
                   OR pg_catalog.jsonb_object_length(v_restore) <> 2
                   OR NOT (v_restore ? 'checkpoint_id')
                   OR NOT (v_restore ? 'producing_attempt_id')
                   OR (v_restore->>'checkpoint_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                   OR (v_restore->>'producing_attempt_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
                    RAISE EXCEPTION 'checkpoint restore identity is malformed' USING ERRCODE = '22023';
                END IF;
                v_checkpoint_id := (v_restore->>'checkpoint_id')::uuid;
                v_producing_attempt_id := (v_restore->>'producing_attempt_id')::uuid;
                SELECT * INTO v_checkpoint FROM public.research_checkpoints
                 WHERE workspace_id = v_job.workspace_id AND research_job_id = v_job.id
                   AND id = v_checkpoint_id;
                SELECT * INTO v_producing FROM public.research_execution_attempts
                 WHERE workspace_id = v_job.workspace_id AND research_job_id = v_job.id
                   AND id = v_producing_attempt_id;
                IF NOT FOUND OR v_checkpoint.id IS NULL
                   OR v_checkpoint.producing_attempt_id <> v_producing_attempt_id
                   OR v_checkpoint.engine_type <> 'native'
                   OR v_checkpoint.schema_version <> 1
                   OR v_checkpoint.pipeline_compatibility_version <> 'native-e2e9-v2'
                   OR v_checkpoint.completed_stage NOT IN ('evidence_ready', 'knowledge_ready', 'report_ready')
                   OR v_checkpoint.payload_bytes NOT BETWEEN 1 AND 8388608
                   OR v_checkpoint.payload_sha256 !~ '^[0-9a-f]{64}$'
                   OR v_checkpoint.execution_config_id IS DISTINCT FROM v_cfg.id
                   OR v_checkpoint.execution_config_sha256 IS DISTINCT FROM v_cfg.config_sha256
                   OR v_producing.id IS NULL
                   OR v_producing.state NOT IN ('failed', 'interrupted')
                   OR v_producing.fence_generation >= v_job.attempt_count + 1 THEN
                    RAISE EXCEPTION 'checkpoint is not compatible with this execution' USING ERRCODE = '22023';
                END IF;
                v_claims := v_claims || pg_catalog.jsonb_build_object(
                    'checkpoint_id', v_checkpoint_id,
                    'producing_attempt_id', v_producing_attempt_id
                );
            END IF;
            v_claims := v_claims || pg_catalog.jsonb_build_object('key_id', v_key_id);$new$
            );
            EXECUTE v_definition;
        END
        $migration$;
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Migration 0017 is forward-only: reverting writer compatibility would reject v2 checkpoints. "
        "Use a separately reviewed forward migration after preserving checkpoint history."
    )
