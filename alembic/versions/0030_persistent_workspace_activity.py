"""Create the persistent, workspace-scoped Activity foundation.

Revision ID: 0030_persistent_workspace_activity
Revises: 0029_atomic_document_permanent_deletion

No historical events are backfilled and no business write paths are changed.
Downgrade is guarded while Activity rows exist because dropping them loses history.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0030_persistent_workspace_activity"
down_revision: Union[str, None] = "0029_atomic_document_permanent_deletion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EVENT_TYPES = (
    "research.submitted", "research.started", "research.completed", "research.failed",
    "research.cancellation_requested", "research.cancelled", "research.recovered",
    "research.report_generated", "project.created", "project.renamed",
    "project.description_updated", "project.soft_deleted", "document.uploaded",
    "document.processing_started", "document.indexed", "document.processing_failed",
    "document.attached_to_project", "document.detached_from_project", "workspace.created",
    "workspace.renamed",
)
WORKER_EVENT_TYPES = (
    "research.started", "research.completed", "research.failed", "research.cancelled",
    "research.report_generated", "document.processing_started", "document.indexed",
    "document.processing_failed",
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.create_table(
        "activity_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("category", sa.String(length=24), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("schema_version", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("resource_type", sa.String(length=24), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("related_project_id", sa.Uuid(), nullable=True),
        sa.Column("resource_label", sa.String(length=255), nullable=True),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_activity_events"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], name="fk_activity_events_workspace", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], name="fk_activity_events_actor_user", ondelete="SET NULL"),
        sa.UniqueConstraint("workspace_id", "idempotency_key", name="uq_activity_events_ws_idempotency"),
        sa.CheckConstraint("category IN ('research','projects','documents','workspace')", name="ck_activity_events_category"),
        sa.CheckConstraint(
            "event_type IN (" + ",".join("'" + item + "'" for item in EVENT_TYPES) + ")",
            name="ck_activity_events_type",
        ),
        sa.CheckConstraint(
            "(event_type LIKE 'research.%' AND category='research' AND resource_type='research_job') OR "
            "(event_type LIKE 'project.%' AND category='projects' AND resource_type='project') OR "
            "(event_type LIKE 'document.%' AND category='documents' AND resource_type='document') OR "
            "(event_type LIKE 'workspace.%' AND category='workspace' AND resource_type='workspace')",
            name="ck_activity_events_category_resource",
        ),
        sa.CheckConstraint(
            "actor_type IN ('user','system','worker') AND (actor_type='user' OR actor_user_id IS NULL)",
            name="ck_activity_events_actor",
        ),
        sa.CheckConstraint(
            "schema_version > 0 AND (resource_label IS NULL OR length(resource_label) <= 255) "
            "AND jsonb_typeof(metadata)='object' AND octet_length(metadata::text) <= 2048",
            name="ck_activity_events_payload_bounds",
        ),
    )
    op.execute("ALTER TABLE public.activity_events OWNER TO storm_schema_owner")
    op.execute("ALTER TABLE public.activity_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.activity_events FORCE ROW LEVEL SECURITY")

    op.execute("CREATE INDEX ix_activity_events_workspace_time ON public.activity_events (workspace_id, occurred_at DESC, id DESC)")
    op.execute("CREATE INDEX ix_activity_events_workspace_category_time ON public.activity_events (workspace_id, category, occurred_at DESC, id DESC)")
    op.execute("CREATE INDEX ix_activity_events_workspace_type_time ON public.activity_events (workspace_id, event_type, occurred_at DESC, id DESC)")
    op.execute("CREATE INDEX ix_activity_events_workspace_project_time ON public.activity_events (workspace_id, related_project_id, occurred_at DESC, id DESC)")
    op.execute(
        "CREATE INDEX ix_activity_events_label_search ON public.activity_events USING gin "
        "(to_tsvector('simple'::regconfig, coalesce(resource_label, '')))"
    )

    op.execute("REVOKE ALL PRIVILEGES ON TABLE public.activity_events FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("GRANT SELECT, INSERT ON TABLE public.activity_events TO storm_app, storm_worker")
    op.execute("""
        CREATE POLICY activity_events_app_select_policy ON public.activity_events
        FOR SELECT TO storm_app
        USING (workspace_id = public.current_authorized_workspace_id())
    """)
    op.execute("""
        CREATE POLICY activity_events_app_insert_policy ON public.activity_events
        FOR INSERT TO storm_app
        WITH CHECK (workspace_id = public.current_authorized_workspace_id())
    """)
    worker_scope = "public.worker_execution_scope()"
    worker_row_scope = f"""(
        workspace_id = ({worker_scope}->>'workspace_id')::uuid AND (
            (resource_type='research_job' AND resource_id::text={worker_scope}->>'job_id' AND {worker_scope}->>'purpose'='research_job') OR
            (resource_type='document' AND resource_id::text={worker_scope}->>'document_id' AND {worker_scope}->>'purpose'='document_ingest')
        )
    )"""
    op.execute(f"""
        CREATE POLICY activity_events_worker_select_policy ON public.activity_events
        FOR SELECT TO storm_worker USING {worker_row_scope}
    """)
    op.execute(f"""
        CREATE POLICY activity_events_worker_insert_policy ON public.activity_events
        FOR INSERT TO storm_worker WITH CHECK (
            {worker_row_scope}
            AND actor_type='worker'
            AND event_type IN ({','.join("'" + t + "'" for t in WORKER_EVENT_TYPES)})
        )
    """)

    op.execute(r"""
        CREATE FUNCTION public.validate_activity_event_insert()
        RETURNS trigger LANGUAGE plpgsql VOLATILE
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            scope jsonb;
            resource_exists boolean := false;
            project_exists boolean := true;
        BEGIN
            IF session_user = 'storm_app' THEN
                IF public.current_authorized_workspace_id() IS DISTINCT FROM NEW.workspace_id THEN
                    RAISE EXCEPTION 'Activity workspace authorization rejected' USING ERRCODE='42501';
                END IF;
                IF NEW.actor_type = 'user' THEN
                    IF NEW.actor_user_id IS NULL OR NOT EXISTS (
                        SELECT 1 FROM public.workspace_members m
                         WHERE m.workspace_id=NEW.workspace_id AND m.user_id=NEW.actor_user_id AND m.is_active
                    ) THEN
                        RAISE EXCEPTION 'Activity user actor is not an active workspace member' USING ERRCODE='42501';
                    END IF;
                ELSIF NEW.actor_type <> 'system' OR NEW.actor_user_id IS NOT NULL THEN
                    RAISE EXCEPTION 'Activity application actor classification rejected' USING ERRCODE='42501';
                END IF;
            ELSIF session_user = 'storm_worker' THEN
                scope := public.worker_execution_scope();
                IF scope IS NULL OR NEW.actor_type <> 'worker'
                   OR scope->>'workspace_id' <> NEW.workspace_id::text
                   OR NOT (
                       (NEW.resource_type='research_job' AND scope->>'purpose'='research_job' AND scope->>'job_id'=NEW.resource_id::text)
                       OR (NEW.resource_type='document' AND scope->>'purpose'='document_ingest' AND scope->>'document_id'=NEW.resource_id::text)
                   )
                   OR NEW.event_type NOT IN (
                       'research.started','research.completed','research.failed','research.cancelled','research.report_generated',
                       'document.processing_started','document.indexed','document.processing_failed'
                   ) THEN
                    RAISE EXCEPTION 'Activity worker capability binding rejected' USING ERRCODE='42501';
                END IF;
                IF NEW.related_project_id IS NOT NULL
                   AND public.worker_project_allowed(NEW.workspace_id, NEW.related_project_id) IS DISTINCT FROM true THEN
                    RAISE EXCEPTION 'Activity related project is outside the worker capability' USING ERRCODE='42501';
                END IF;
            ELSE
                RAISE EXCEPTION 'Activity writer role rejected' USING ERRCODE='42501';
            END IF;

            IF session_user = 'storm_app' THEN
                IF NEW.resource_type='workspace' THEN
                    resource_exists := NEW.resource_id=NEW.workspace_id AND EXISTS (
                        SELECT 1 FROM public.workspaces w WHERE w.id=NEW.workspace_id
                    );
                ELSIF NEW.resource_type='project' THEN
                    SELECT EXISTS (SELECT 1 FROM public.projects p WHERE p.id=NEW.resource_id AND p.workspace_id=NEW.workspace_id) INTO resource_exists;
                ELSIF NEW.resource_type='document' THEN
                    SELECT EXISTS (SELECT 1 FROM public.documents d WHERE d.id=NEW.resource_id AND d.workspace_id=NEW.workspace_id) INTO resource_exists;
                ELSIF NEW.resource_type='research_job' THEN
                    SELECT EXISTS (SELECT 1 FROM public.research_jobs j WHERE j.id=NEW.resource_id AND j.workspace_id=NEW.workspace_id) INTO resource_exists;
                END IF;
                IF NOT resource_exists THEN
                    RAISE EXCEPTION 'Activity resource does not belong to the authorized workspace' USING ERRCODE='23503';
                END IF;
                IF NEW.related_project_id IS NOT NULL THEN
                    SELECT EXISTS (SELECT 1 FROM public.projects p WHERE p.id=NEW.related_project_id AND p.workspace_id=NEW.workspace_id) INTO project_exists;
                    IF NOT project_exists THEN
                        RAISE EXCEPTION 'Activity related project does not belong to the authorized workspace' USING ERRCODE='23503';
                    END IF;
                END IF;
            END IF;

            IF octet_length(NEW.metadata::text) > 2048 THEN
                RAISE EXCEPTION 'Activity metadata exceeds its size limit' USING ERRCODE='22001';
            END IF;
            IF NEW.event_type IN ('project.renamed','workspace.renamed') THEN
                IF NEW.metadata - 'previous_name' - 'new_name' <> '{}'::jsonb
                   OR NOT (NEW.metadata ? 'previous_name' AND NEW.metadata ? 'new_name')
                   OR jsonb_typeof(NEW.metadata->'previous_name') IS DISTINCT FROM 'string'
                   OR jsonb_typeof(NEW.metadata->'new_name') IS DISTINCT FROM 'string'
                   OR length(btrim(NEW.metadata->>'previous_name')) NOT BETWEEN 1 AND 255
                   OR length(btrim(NEW.metadata->>'new_name')) NOT BETWEEN 1 AND 255 THEN
                    RAISE EXCEPTION 'Activity rename metadata rejected' USING ERRCODE='22023';
                END IF;
            ELSIF NEW.event_type IN ('research.failed','document.processing_failed') THEN
                IF NEW.metadata - 'failure_code' <> '{}'::jsonb
                   OR NOT (NEW.metadata ? 'failure_code')
                   OR jsonb_typeof(NEW.metadata->'failure_code') IS DISTINCT FROM 'string'
                   OR NEW.metadata->>'failure_code' NOT IN ('validation','provider','timeout','storage','unsupported','other') THEN
                    RAISE EXCEPTION 'Activity failure metadata rejected' USING ERRCODE='22023';
                END IF;
            ELSIF NEW.metadata <> '{}'::jsonb THEN
                RAISE EXCEPTION 'Activity event metadata is not approved for this event type' USING ERRCODE='22023';
            END IF;

            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.validate_activity_event_insert() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.validate_activity_event_insert() FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("CREATE TRIGGER activity_events_validate_insert BEFORE INSERT ON public.activity_events FOR EACH ROW EXECUTE FUNCTION public.validate_activity_event_insert()")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    has_events = op.get_bind().exec_driver_sql("SELECT EXISTS (SELECT 1 FROM public.activity_events)").scalar_one()
    if has_events:
        raise RuntimeError("Cannot downgrade 0030 while Activity history exists; dropping it would erase workspace history")
    op.execute("DROP TRIGGER IF EXISTS activity_events_validate_insert ON public.activity_events")
    op.execute("DROP FUNCTION IF EXISTS public.validate_activity_event_insert()")
    op.drop_table("activity_events")
