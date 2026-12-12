"""Create durable notification delivery obligations and capability-fenced execution contracts.

Revision ID: 0035_notification_outbox_delivery
Revises: 0034_persistent_notifications

No historical notifications are generated and no live research/document/dispatcher/worker
notification paths are activated by this foundation migration.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0035_notification_outbox_delivery"
down_revision: Union[str, None] = "0034_persistent_notifications"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ELIGIBLE_EVENT_TYPES_SQL = (
    "'research.completed','research.failed','research.cancelled',"
    "'document.indexed','document.processing_failed'"
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.create_check_constraint(
        "ck_outbox_notification_delivery_binding",
        "outbox_events",
        "NOT (aggregate_type = 'notification_deliveries' OR event_type = 'notification.deliver') "
        "OR (aggregate_type = 'notification_deliveries' AND event_type = 'notification.deliver' "
        "AND payload::jsonb - 'delivery_id' = '{}'::jsonb "
        "AND payload::jsonb->>'delivery_id' = aggregate_id::text)",
    )
    op.create_unique_constraint(
        "uq_outbox_events_ws_id_aggregate", "outbox_events", ["workspace_id", "id", "aggregate_id"]
    )

    op.create_table(
        "notification_delivery_operations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_event_id", sa.Uuid(), nullable=False),
        sa.Column("outbox_event_id", sa.Uuid(), nullable=False),
        sa.Column("notification_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("suppression_reason", sa.String(length=64), nullable=True),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="5", nullable=False),
        sa.Column("execution_generation", sa.Integer(), server_default="0", nullable=False),
        sa.Column("preclaim_recovery_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("operator_recovery_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("claim_task_id", sa.Uuid(), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_after", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("failure_code", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suppressed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_notification_delivery_operations"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_notification_delivery_workspace",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_notification_delivery_user", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "activity_event_id"],
            ["activity_events.workspace_id", "activity_events.id"],
            name="fk_notification_delivery_ws_activity",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "outbox_event_id", "id"],
            ["outbox_events.workspace_id", "outbox_events.id", "outbox_events.aggregate_id"],
            name="fk_notification_delivery_ws_event",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["notification_id", "user_id", "activity_event_id"],
            ["user_notifications.id", "user_notifications.user_id", "user_notifications.activity_event_id"],
            name="fk_notification_delivery_notification",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("workspace_id", "id", name="uq_notification_delivery_ws_id"),
        sa.UniqueConstraint("activity_event_id", name="uq_notification_delivery_activity_event"),
        sa.UniqueConstraint("workspace_id", "outbox_event_id", name="uq_notification_delivery_ws_event"),
        sa.UniqueConstraint("notification_id", name="uq_notification_delivery_notification_id"),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'retryable', 'completed', 'suppressed', 'exhausted')",
            name="ck_notification_delivery_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts BETWEEN 1 AND 10 AND attempt_count <= max_attempts",
            name="ck_notification_delivery_attempts",
        ),
        sa.CheckConstraint(
            "execution_generation >= 0 AND preclaim_recovery_count BETWEEN 0 AND 12 "
            "AND operator_recovery_count BETWEEN 0 AND 3",
            name="ck_notification_delivery_generation",
        ),
        sa.CheckConstraint(
            "outbox_event_id IS NOT NULL",
            name="ck_notification_delivery_outbox_required",
        ),
        sa.CheckConstraint(
            "(status = 'processing' AND claim_task_id IS NOT NULL AND claim_expires_at IS NOT NULL) "
            "OR (status <> 'processing' AND claim_task_id IS NULL AND claim_expires_at IS NULL)",
            name="ck_notification_delivery_claim",
        ),
        sa.CheckConstraint(
            "(status = 'completed' AND completed_at IS NOT NULL AND notification_id IS NOT NULL) "
            "OR (status <> 'completed' AND completed_at IS NULL AND notification_id IS NULL)",
            name="ck_notification_delivery_completion",
        ),
        sa.CheckConstraint(
            "(status = 'suppressed' AND suppressed_at IS NOT NULL AND suppression_reason IS NOT NULL) "
            "OR (status <> 'suppressed' AND suppressed_at IS NULL AND suppression_reason IS NULL)",
            name="ck_notification_delivery_suppression",
        ),
        sa.CheckConstraint(
            "suppression_reason IS NULL OR suppression_reason IN "
            "('recipient_unavailable', 'recipient_inactive', 'membership_inactive', "
            "'workspace_deleted', 'document_not_terminal', 'ineligible_event', 'duplicate_notification')",
            name="ck_notification_delivery_suppression_reason",
        ),
        sa.CheckConstraint(
            "failure_code IS NULL OR failure_code IN "
            "('temporary_io', 'transient_db', 'capability_error', 'other')",
            name="ck_notification_delivery_failure_code",
        ),
        sa.CheckConstraint(
            "(status IN ('retryable', 'exhausted') AND failure_code IS NOT NULL) "
            "OR (status NOT IN ('retryable', 'exhausted') AND failure_code IS NULL)",
            name="ck_notification_delivery_failure_state",
        ),
    )
    op.create_index(
        "ix_notification_delivery_due",
        "notification_delivery_operations",
        ["status", "retry_after", "created_at"],
    )
    op.execute("ALTER TABLE public.notification_delivery_operations OWNER TO storm_schema_owner")
    op.execute("ALTER TABLE public.notification_delivery_operations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.notification_delivery_operations FORCE ROW LEVEL SECURITY")
    op.execute(
        "REVOKE ALL PRIVILEGES ON TABLE public.notification_delivery_operations "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )
    op.execute("""
        CREATE POLICY notification_delivery_owner_policy
        ON public.notification_delivery_operations FOR ALL TO storm_schema_owner
        USING (
            pg_catalog.current_setting('app.is_internal_dispatcher', true) = 'true'
            OR workspace_id = public.current_authorized_workspace_id()
        )
        WITH CHECK (
            pg_catalog.current_setting('app.is_internal_dispatcher', true) = 'true'
            OR workspace_id = public.current_authorized_workspace_id()
        )
    """)

    # Preserve existing job-dispatch and document-cleanup insert shapes and add
    # minimal payload-bound notification.deliver outbox events.
    op.execute("DROP POLICY IF EXISTS outbox_events_owner_insert_policy ON public.outbox_events")
    op.execute("""
        CREATE POLICY outbox_events_owner_insert_policy ON public.outbox_events
        FOR INSERT TO storm_schema_owner WITH CHECK (
            status = 'pending' AND (
                (aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                OR (
                    aggregate_type = 'document_cleanup_operations'
                    AND event_type = 'document.cleanup'
                    AND workspace_id = public.current_authorized_workspace_id()
                    AND payload::jsonb->>'cleanup_operation_id' = aggregate_id::text
                    AND payload::jsonb->>'workspace_id' = workspace_id::text
                )
                OR (
                    aggregate_type = 'notification_deliveries'
                    AND event_type = 'notification.deliver'
                    AND (
                        workspace_id = public.current_authorized_workspace_id()
                        OR pg_catalog.current_setting('app.is_internal_dispatcher', true) = 'true'
                    )
                    AND payload::jsonb - 'delivery_id' = '{}'::jsonb
                    AND payload::jsonb->>'delivery_id' = aggregate_id::text
                )
            )
        )
    """)
    op.execute("""
        CREATE POLICY outbox_events_notification_owner_select_policy
        ON public.outbox_events FOR SELECT TO storm_schema_owner
        USING (
            aggregate_type = 'notification_deliveries'
            AND event_type = 'notification.deliver'
            AND status IN ('pending', 'processing', 'published', 'failed')
        )
    """)
    op.execute("""
        CREATE POLICY outbox_events_notification_owner_update_policy
        ON public.outbox_events FOR UPDATE TO storm_schema_owner
        USING (
            aggregate_type = 'notification_deliveries'
            AND event_type = 'notification.deliver'
            AND status IN ('pending', 'processing', 'published', 'failed')
        )
        WITH CHECK (
            aggregate_type = 'notification_deliveries'
            AND event_type = 'notification.deliver'
            AND status IN ('pending', 'processing', 'published', 'failed')
        )
    """)

    # Trigger enforcing append/transition integrity and non-replayable terminal states.
    op.execute(r"""
        CREATE FUNCTION private_security.guard_notification_delivery_operation()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF current_user <> 'storm_schema_owner'
                   OR ROW(NEW.id, NEW.workspace_id, NEW.user_id, NEW.activity_event_id, NEW.outbox_event_id, NEW.created_at)
                      IS DISTINCT FROM
                      ROW(OLD.id, OLD.workspace_id, OLD.user_id, OLD.activity_event_id, OLD.outbox_event_id, OLD.created_at)
                   OR NOT (
                       (OLD.status IN ('pending', 'retryable') AND NEW.status = 'processing' AND NEW.attempt_count = OLD.attempt_count + 1 AND NEW.execution_generation = OLD.execution_generation AND NEW.preclaim_recovery_count = OLD.preclaim_recovery_count AND NEW.max_attempts = OLD.max_attempts AND NEW.operator_recovery_count = OLD.operator_recovery_count)
                       OR (OLD.status IN ('pending', 'retryable') AND NEW.status = 'exhausted' AND NEW.attempt_count = OLD.attempt_count AND NEW.execution_generation = OLD.execution_generation AND NEW.preclaim_recovery_count = OLD.preclaim_recovery_count AND NEW.max_attempts = OLD.max_attempts AND NEW.operator_recovery_count = OLD.operator_recovery_count)
                       OR (OLD.status = 'processing' AND NEW.status IN ('retryable', 'completed', 'suppressed', 'exhausted') AND NEW.attempt_count = OLD.attempt_count AND NEW.execution_generation = OLD.execution_generation AND NEW.preclaim_recovery_count = OLD.preclaim_recovery_count AND NEW.max_attempts = OLD.max_attempts AND NEW.operator_recovery_count = OLD.operator_recovery_count)
                       OR (OLD.status IN ('pending', 'retryable') AND NEW.status = OLD.status AND NEW.execution_generation = OLD.execution_generation + 1 AND NEW.preclaim_recovery_count = OLD.preclaim_recovery_count AND ROW(NEW.suppression_reason, NEW.attempt_count, NEW.max_attempts, NEW.operator_recovery_count, NEW.claim_task_id, NEW.claim_expires_at, NEW.retry_after, NEW.failure_code, NEW.completed_at, NEW.suppressed_at, NEW.notification_id) IS NOT DISTINCT FROM ROW(OLD.suppression_reason, OLD.attempt_count, OLD.max_attempts, OLD.operator_recovery_count, OLD.claim_task_id, OLD.claim_expires_at, OLD.retry_after, OLD.failure_code, OLD.completed_at, OLD.suppressed_at, OLD.notification_id))
                       OR (OLD.status IN ('pending', 'retryable') AND NEW.status = OLD.status AND NEW.execution_generation = OLD.execution_generation AND NEW.preclaim_recovery_count = OLD.preclaim_recovery_count + 1 AND NEW.preclaim_recovery_count <= 12 AND ROW(NEW.suppression_reason, NEW.attempt_count, NEW.max_attempts, NEW.operator_recovery_count, NEW.claim_task_id, NEW.claim_expires_at, NEW.retry_after, NEW.failure_code, NEW.completed_at, NEW.suppressed_at, NEW.notification_id) IS NOT DISTINCT FROM ROW(OLD.suppression_reason, OLD.attempt_count, OLD.max_attempts, OLD.operator_recovery_count, OLD.claim_task_id, OLD.claim_expires_at, OLD.retry_after, OLD.failure_code, OLD.completed_at, OLD.suppressed_at, OLD.notification_id))
                       OR (OLD.status = 'exhausted' AND NEW.status = 'retryable' AND NEW.attempt_count = OLD.attempt_count AND NEW.execution_generation = OLD.execution_generation AND NEW.preclaim_recovery_count = OLD.preclaim_recovery_count AND NEW.max_attempts BETWEEN OLD.max_attempts + 1 AND LEAST(10, OLD.max_attempts + 3) AND NEW.operator_recovery_count = OLD.operator_recovery_count + 1 AND NEW.operator_recovery_count <= 3 AND NEW.claim_task_id IS NULL AND NEW.claim_expires_at IS NULL AND NEW.notification_id IS NULL AND NEW.completed_at IS NULL AND NEW.suppressed_at IS NULL AND NEW.suppression_reason IS NULL AND NEW.failure_code IS NOT NULL)
                   ) THEN
                    RAISE EXCEPTION 'invalid notification delivery transition' USING ERRCODE = '42501';
                END IF;
                RETURN NEW;
            END IF;
            IF current_user <> 'storm_schema_owner'
               OR NEW.attempt_count <> 0
               OR NEW.execution_generation <> 0
               OR NEW.preclaim_recovery_count <> 0
               OR NEW.operator_recovery_count <> 0
               OR NEW.claim_task_id IS NOT NULL
               OR NEW.claim_expires_at IS NOT NULL
               OR NEW.completed_at IS NOT NULL
               OR NEW.notification_id IS NOT NULL
               OR NEW.status <> 'pending'
               OR NEW.outbox_event_id IS NULL
               OR NEW.suppressed_at IS NOT NULL
               OR NEW.suppression_reason IS NOT NULL THEN
                RAISE EXCEPTION 'notification delivery obligations must be created via the trusted function' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION private_security.guard_notification_delivery_operation() "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.guard_notification_delivery_operation() "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )
    op.execute("""
        CREATE TRIGGER notification_delivery_operation_guard
        BEFORE INSERT OR UPDATE ON public.notification_delivery_operations
        FOR EACH ROW EXECUTE FUNCTION private_security.guard_notification_delivery_operation()
    """)

    # Signed capability claims parser dedicated to notification_delivery.
    op.execute(r"""
        CREATE FUNCTION private_security.notification_delivery_ticket_claims(p_allow_expired boolean DEFAULT false)
        RETURNS jsonb
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            ticket text;
            task_id text;
            payload_hex text;
            signature text;
            payload text;
            claims jsonb;
            secret bytea;
            derived_key bytea;
            expected text;
            now_epoch bigint;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RETURN NULL;
            END IF;
            ticket := pg_catalog.current_setting('app.worker_execution_capability', true);
            task_id := pg_catalog.current_setting('app.worker_task_id', true);
            IF ticket IS NULL OR task_id IS NULL OR task_id = '' OR pg_catalog.length(ticket) > 16384
               OR ticket !~ '^[0-9a-f]+\.[0-9a-f]{64}$' THEN
                RETURN NULL;
            END IF;
            payload_hex := pg_catalog.split_part(ticket, '.', 1);
            signature := pg_catalog.split_part(ticket, '.', 2);
            IF pg_catalog.length(payload_hex) < 2 OR pg_catalog.length(payload_hex) % 2 <> 0 THEN
                RETURN NULL;
            END IF;
            payload := pg_catalog.convert_from(pg_catalog.decode(payload_hex, 'hex'), 'UTF8');
            claims := payload::jsonb;
            IF claims->>'v' <> '1'
               OR claims->>'aud' <> 'storm_worker'
               OR claims->>'purpose' <> 'notification_delivery'
               OR claims->>'origin' <> 'notification_delivery'
               OR claims->>'task_id' <> task_id
               OR claims->>'project_id' IS NOT NULL
               OR claims->>'job_id' IS NOT NULL
               OR claims->>'document_id' IS NOT NULL
               OR claims->>'cleanup_operation_id' IS NOT NULL
               OR claims->>'config_id' IS NOT NULL
               OR claims->>'config_sha256' IS NOT NULL
               OR (claims->>'workspace_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'delivery_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'activity_event_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'event_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'task_id') !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR (claims->>'generation') !~ '^[1-9][0-9]{0,2}$'
               OR (claims->>'nonce') !~ '^[0-9a-f]{16}$'
               OR (claims->>'key_id') !~ '^[A-Za-z0-9_-]{1,32}$'
               OR (claims->>'iat') !~ '^[0-9]{10,12}$'
               OR (claims->>'exp') !~ '^[0-9]{10,12}$' THEN
                RETURN NULL;
            END IF;
            now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            IF (claims->>'iat')::bigint > now_epoch + 30
               OR (NOT p_allow_expired AND (claims->>'exp')::bigint < now_epoch)
               OR (claims->>'exp')::bigint <= (claims->>'iat')::bigint THEN
                RETURN NULL;
            END IF;
            SELECT secret_key INTO secret
              FROM private_security.tenant_hmac_secrets
             WHERE key_id = claims->>'key_id' AND is_active = true AND retired_at IS NULL;
            IF secret IS NULL THEN
                RETURN NULL;
            END IF;
            derived_key := public.hmac(
                pg_catalog.convert_to('storm-worker-execution-key:v1', 'UTF8'),
                secret,
                'sha256'
            );
            expected := pg_catalog.encode(
                public.hmac(pg_catalog.convert_to('storm-worker-ticket:v1:' || payload_hex, 'UTF8'), derived_key, 'sha256'),
                'hex'
            );
            IF public.digest(signature, 'sha256') <> public.digest(expected, 'sha256') THEN
                RETURN NULL;
            END IF;
            RETURN claims;
        EXCEPTION WHEN OTHERS THEN
            RETURN NULL;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION private_security.notification_delivery_ticket_claims(boolean) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.notification_delivery_ticket_claims(boolean) "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )

    op.execute(r"""
        CREATE FUNCTION private_security.check_notification_document_terminal(
            p_workspace_id uuid,
            p_document_id uuid,
            p_event_occurred_at timestamptz,
            p_event_id uuid
        )
        RETURNS text
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_parsing_status text;
            v_deleted_at timestamptz;
        BEGIN
            SELECT d.parsing_status, d.deleted_at
              INTO v_parsing_status, v_deleted_at
              FROM public.documents d
             WHERE d.id = p_document_id
               AND d.workspace_id = p_workspace_id;
            IF NOT FOUND OR v_deleted_at IS NOT NULL OR v_parsing_status <> 'failed' THEN
                RETURN 'document_not_terminal';
            END IF;
            IF EXISTS (
                SELECT 1
                  FROM public.outbox_events oe
                 WHERE oe.workspace_id = p_workspace_id
                   AND oe.aggregate_type = 'documents'
                   AND oe.aggregate_id = p_document_id
                   AND oe.event_type = 'document.ingest'
                   AND oe.status IN ('pending', 'processing')
            ) THEN
                RETURN 'document_not_terminal';
            END IF;
            IF EXISTS (
                SELECT 1
                  FROM public.activity_events newer
                 WHERE newer.workspace_id = p_workspace_id
                   AND newer.resource_type = 'document'
                   AND newer.resource_id = p_document_id
                   AND newer.event_type IN ('document.processing_started', 'document.indexed')
                   AND (newer.occurred_at, newer.id) > (p_event_occurred_at, p_event_id)
            ) THEN
                RETURN 'document_not_terminal';
            END IF;
            RETURN NULL;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION private_security.check_notification_document_terminal(uuid,uuid,timestamptz,uuid) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.check_notification_document_terminal(uuid,uuid,timestamptz,uuid) "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )

    op.execute(r"""
        CREATE FUNCTION private_security.resolve_notification_recipient(p_activity_event_id uuid)
        RETURNS TABLE(recipient_user_id uuid, suppression_reason text)
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_event public.activity_events%ROWTYPE;
            v_ws_deleted timestamptz;
            v_candidate uuid;
            v_actor_count bigint;
            v_user_active boolean;
            v_user_deleted timestamptz;
            v_member_active boolean;
            v_member_deleted timestamptz;
        BEGIN
            SELECT * INTO v_event FROM public.activity_events WHERE id = p_activity_event_id;
            IF NOT FOUND THEN
                recipient_user_id := NULL;
                suppression_reason := 'ineligible_event';
                RETURN NEXT;
                RETURN;
            END IF;

            SELECT w.deleted_at INTO v_ws_deleted
              FROM public.workspaces w
             WHERE w.id = v_event.workspace_id;
            IF NOT FOUND OR v_ws_deleted IS NOT NULL THEN
                recipient_user_id := NULL;
                suppression_reason := 'workspace_deleted';
                RETURN NEXT;
                RETURN;
            END IF;

            IF v_event.event_type IN ('research.completed', 'research.failed', 'research.cancelled') THEN
                SELECT j.created_by_user_id INTO v_candidate
                  FROM public.research_jobs j
                 WHERE j.id = v_event.resource_id
                   AND j.workspace_id = v_event.workspace_id;
                IF NOT FOUND OR v_candidate IS NULL THEN
                    recipient_user_id := NULL;
                    suppression_reason := 'recipient_unavailable';
                    RETURN NEXT;
                    RETURN;
                END IF;
            ELSIF v_event.event_type IN ('document.indexed', 'document.processing_failed') THEN
                SELECT pg_catalog.count(DISTINCT ae.actor_user_id),
                       (pg_catalog.min(ae.actor_user_id::text))::uuid
                  INTO v_actor_count, v_candidate
                  FROM public.activity_events ae
                 WHERE ae.workspace_id = v_event.workspace_id
                   AND ae.resource_type = 'document'
                   AND ae.resource_id = v_event.resource_id
                   AND ae.event_type = 'document.uploaded'
                   AND ae.actor_type = 'user'
                   AND ae.actor_user_id IS NOT NULL;
                IF v_actor_count <> 1 OR v_candidate IS NULL THEN
                    recipient_user_id := NULL;
                    suppression_reason := 'recipient_unavailable';
                    RETURN NEXT;
                    RETURN;
                END IF;
            ELSE
                recipient_user_id := NULL;
                suppression_reason := 'ineligible_event';
                RETURN NEXT;
                RETURN;
            END IF;

            SELECT u.is_active, u.deleted_at INTO v_user_active, v_user_deleted
              FROM public.users u
             WHERE u.id = v_candidate;
            IF NOT FOUND OR v_user_deleted IS NOT NULL OR v_user_active IS DISTINCT FROM true THEN
                recipient_user_id := NULL;
                suppression_reason := 'recipient_inactive';
                RETURN NEXT;
                RETURN;
            END IF;

            SELECT m.is_active, m.deleted_at INTO v_member_active, v_member_deleted
              FROM public.workspace_members m
             WHERE m.workspace_id = v_event.workspace_id
               AND m.user_id = v_candidate;
            IF NOT FOUND OR v_member_deleted IS NOT NULL OR v_member_active IS DISTINCT FROM true THEN
                recipient_user_id := NULL;
                suppression_reason := 'membership_inactive';
                RETURN NEXT;
                RETURN;
            END IF;

            recipient_user_id := v_candidate;
            suppression_reason := NULL;
            RETURN NEXT;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION private_security.resolve_notification_recipient(uuid) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.resolve_notification_recipient(uuid) "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )

    op.execute(f"""
        CREATE FUNCTION public.create_notification_delivery_obligation(
            p_activity_event_id uuid,
            p_confirmed_terminal_failure boolean DEFAULT false
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_event public.activity_events%ROWTYPE;
            v_existing public.notification_delivery_operations%ROWTYPE;
            v_job public.research_jobs%ROWTYPE;
            v_doc public.documents%ROWTYPE;
            v_recipient uuid;
            v_suppression_reason text;
            v_delivery_id uuid;
            v_outbox_id uuid;
            v_now timestamptz;
        BEGIN
            -- The function remains private; transition triggers are its only runtime callers.
            IF current_user <> 'storm_schema_owner' THEN
                RAISE EXCEPTION 'trusted source-transition context required' USING ERRCODE = '42501';
            END IF;
            IF p_activity_event_id IS NULL THEN
                RAISE EXCEPTION 'activity event identity is required' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO v_event
              FROM public.activity_events
             WHERE id = p_activity_event_id
             FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'activity event not found' USING ERRCODE = '23503';
            END IF;
            IF session_user = 'storm_dispatcher' THEN
                PERFORM pg_catalog.set_config('app.is_internal_dispatcher', 'true', true);
            ELSIF public.current_authorized_workspace_id() IS DISTINCT FROM v_event.workspace_id THEN
                RAISE EXCEPTION 'source transition workspace context rejected' USING ERRCODE = '42501';
            END IF;

            IF v_event.event_type NOT IN ({ELIGIBLE_EVENT_TYPES_SQL}) THEN
                RAISE EXCEPTION 'activity event type is not notification-eligible' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO v_existing
              FROM public.notification_delivery_operations
             WHERE activity_event_id = v_event.id
             FOR UPDATE;
            IF FOUND THEN
                RETURN pg_catalog.jsonb_build_object(
                    'delivery_id', v_existing.id,
                    'outbox_event_id', v_existing.outbox_event_id,
                    'status', v_existing.status,
                    'suppression_reason', v_existing.suppression_reason,
                    'created', false
                );
            END IF;

            IF v_event.event_type IN ('research.completed', 'research.failed', 'research.cancelled') THEN
                IF v_event.category <> 'research' OR v_event.resource_type <> 'research_job' THEN
                    RAISE EXCEPTION 'inconsistent research activity event contract' USING ERRCODE = '22023';
                END IF;
                SELECT * INTO v_job
                  FROM public.research_jobs
                 WHERE id = v_event.resource_id
                   AND workspace_id = v_event.workspace_id;
                IF NOT FOUND OR (
                    (v_event.event_type = 'research.completed' AND v_job.status <> 'completed')
                    OR (v_event.event_type = 'research.failed' AND v_job.status <> 'failed')
                    OR (v_event.event_type = 'research.cancelled' AND v_job.status <> 'cancelled')
                ) THEN
                    RAISE EXCEPTION 'research job state does not support notification obligation' USING ERRCODE = '42501';
                END IF;
            ELSIF v_event.event_type = 'document.indexed' THEN
                IF v_event.category <> 'documents' OR v_event.resource_type <> 'document' THEN
                    RAISE EXCEPTION 'inconsistent document activity event contract' USING ERRCODE = '22023';
                END IF;
                SELECT * INTO v_doc
                  FROM public.documents
                 WHERE id = v_event.resource_id
                   AND workspace_id = v_event.workspace_id
                   AND deleted_at IS NULL
                   AND parsing_status = 'completed';
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'document state does not support indexed notification' USING ERRCODE = '42501';
                END IF;
            ELSE
                IF v_event.category <> 'documents' OR v_event.resource_type <> 'document' THEN
                    RAISE EXCEPTION 'inconsistent document failure activity event contract' USING ERRCODE = '22023';
                END IF;
                IF p_confirmed_terminal_failure IS DISTINCT FROM true THEN
                    RAISE EXCEPTION 'document failure notifications require confirmed terminal failure' USING ERRCODE = '42501';
                END IF;
                IF private_security.check_notification_document_terminal(
                    v_event.workspace_id,
                    v_event.resource_id,
                    v_event.occurred_at,
                    v_event.id
                ) IS NOT NULL THEN
                    RAISE EXCEPTION 'document failure is not confirmed terminal' USING ERRCODE = '42501';
                END IF;
            END IF;

            IF EXISTS (SELECT 1 FROM public.user_notifications n WHERE n.activity_event_id = v_event.id) THEN
                v_suppression_reason := 'duplicate_notification';
            ELSE
                SELECT r.recipient_user_id, r.suppression_reason
                  INTO v_recipient, v_suppression_reason
                  FROM private_security.resolve_notification_recipient(v_event.id) AS r;
            END IF;

            IF v_suppression_reason IS NOT NULL THEN
                RETURN pg_catalog.jsonb_build_object(
                    'delivery_id', NULL,
                    'outbox_event_id', NULL,
                    'status', 'suppressed',
                    'suppression_reason', v_suppression_reason,
                    'created', false
                );
            END IF;

            v_delivery_id := public.gen_random_uuid();
            v_now := pg_catalog.clock_timestamp();

            v_outbox_id := public.gen_random_uuid();
            INSERT INTO public.outbox_events (
                id, workspace_id, aggregate_type, aggregate_id, event_type,
                payload, status, retry_count, created_at, updated_at
            ) VALUES (
                v_outbox_id,
                v_event.workspace_id,
                'notification_deliveries',
                v_delivery_id,
                'notification.deliver',
                pg_catalog.json_build_object('delivery_id', v_delivery_id::text)::json,
                'pending',
                0,
                v_now,
                v_now
            );
            INSERT INTO public.notification_delivery_operations (
                id, workspace_id, user_id, activity_event_id, outbox_event_id, notification_id,
                status, suppression_reason, attempt_count, max_attempts,
                retry_after, created_at, updated_at
            ) VALUES (
                v_delivery_id, v_event.workspace_id, v_recipient, v_event.id, v_outbox_id, NULL,
                'pending', NULL, 0, 5,
                v_now, v_now, v_now
            );
            RETURN pg_catalog.jsonb_build_object(
                'delivery_id', v_delivery_id,
                'outbox_event_id', v_outbox_id,
                'status', 'pending',
                'suppression_reason', NULL,
                'created', true
            );
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION public.create_notification_delivery_obligation(uuid,boolean) "
        "OWNER TO storm_schema_owner"
    )
    op.execute("REVOKE ALL ON FUNCTION public.create_notification_delivery_obligation(uuid,boolean) FROM PUBLIC")
    op.execute(
        "REVOKE ALL ON FUNCTION public.create_notification_delivery_obligation(uuid,boolean) "
        "FROM storm_app, storm_worker, storm_dispatcher"
    )

    # Transition evidence is private and transaction-local in effect: every row is
    # consumed by the matching event/transition trigger or the deferred constraint
    # rejects the source transaction. Runtime roles cannot mint or inspect evidence.
    op.execute("""
        CREATE TABLE private_security.notification_transition_proofs (
            transaction_id bigint NOT NULL,
            workspace_id uuid NOT NULL,
            resource_type text NOT NULL CHECK (resource_type = 'research_job'),
            resource_id uuid NOT NULL,
            event_type text NOT NULL CHECK (event_type IN (
                'research.completed', 'research.failed', 'research.cancelled'
            )),
            generation integer NOT NULL CHECK (generation >= 0),
            activity_event_id uuid NULL,
            activity_seen boolean NOT NULL DEFAULT false,
            transition_seen boolean NOT NULL DEFAULT false,
            PRIMARY KEY (transaction_id, workspace_id, resource_type, resource_id, event_type),
            UNIQUE (transaction_id, activity_event_id),
            CHECK (activity_seen = (activity_event_id IS NOT NULL))
        )
    """)
    op.execute("ALTER TABLE private_security.notification_transition_proofs OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON TABLE private_security.notification_transition_proofs FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")

    op.execute(r"""
        CREATE FUNCTION private_security.finish_notification_transition_if_ready(
            p_workspace_id uuid, p_resource_id uuid, p_event_type text
        ) RETURNS void
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            proof private_security.notification_transition_proofs%ROWTYPE;
            previous_internal_dispatcher text;
        BEGIN
            SELECT * INTO proof
              FROM private_security.notification_transition_proofs
             WHERE transaction_id = pg_catalog.txid_current()
               AND workspace_id = p_workspace_id
               AND resource_type = 'research_job'
               AND resource_id = p_resource_id
               AND event_type = p_event_type
             FOR UPDATE;
            IF NOT FOUND OR NOT proof.activity_seen OR NOT proof.transition_seen THEN
                RETURN;
            END IF;
            previous_internal_dispatcher := pg_catalog.current_setting('app.is_internal_dispatcher', true);
            PERFORM public.create_notification_delivery_obligation(proof.activity_event_id, false);
            IF session_user = 'storm_dispatcher' THEN
                PERFORM pg_catalog.set_config(
                    'app.is_internal_dispatcher', COALESCE(previous_internal_dispatcher, ''), true
                );
            END IF;
            DELETE FROM private_security.notification_transition_proofs
             WHERE transaction_id = proof.transaction_id
               AND workspace_id = proof.workspace_id
               AND resource_type = proof.resource_type
               AND resource_id = proof.resource_id
               AND event_type = proof.event_type
               AND activity_event_id = proof.activity_event_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification transition proof consumption failed' USING ERRCODE = '40001';
            END IF;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.finish_notification_transition_if_ready(uuid,uuid,text) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.finish_notification_transition_if_ready(uuid,uuid,text) FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")

    op.execute(r"""
        CREATE FUNCTION private_security.capture_notification_research_activity()
        RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE scope jsonb; job public.research_jobs%ROWTYPE; v_generation integer;
        BEGIN
            IF NEW.event_type NOT IN ('research.completed', 'research.failed', 'research.cancelled')
               OR NEW.category <> 'research' OR NEW.resource_type <> 'research_job' THEN
                RETURN NEW;
            END IF;

            SELECT * INTO job FROM public.research_jobs
             WHERE id = NEW.resource_id AND workspace_id = NEW.workspace_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification Activity resource is unavailable' USING ERRCODE = '23503';
            END IF;

            IF session_user = 'storm_worker' THEN
                scope := public.worker_execution_scope();
                IF scope IS NULL OR scope->>'purpose' <> 'research_job'
                   OR scope->>'workspace_id' <> NEW.workspace_id::text
                   OR scope->>'job_id' <> NEW.resource_id::text
                   OR scope->>'generation' IS NULL
                   OR (scope->>'generation')::integer + 1 <> job.attempt_count
                   OR scope->>'task_id' IS DISTINCT FROM job.celery_task_id
                   OR NEW.actor_type <> 'worker' THEN
                    RAISE EXCEPTION 'notification Activity capability binding rejected' USING ERRCODE = '42501';
                END IF;
                v_generation := (scope->>'generation')::integer;
                IF (NEW.event_type = 'research.completed' AND job.status <> 'completed')
                   OR (NEW.event_type = 'research.failed' AND job.status NOT IN ('running', 'failed'))
                   OR (NEW.event_type = 'research.cancelled' AND job.status NOT IN ('running', 'cancel_requested', 'cancelled')) THEN
                    RAISE EXCEPTION 'notification Activity does not match its research transition' USING ERRCODE = '42501';
                END IF;
            ELSIF session_user = 'storm_dispatcher' THEN
                IF NEW.actor_type <> 'system'
                   OR (NEW.event_type = 'research.failed' AND job.status <> 'failed')
                   OR (NEW.event_type = 'research.cancelled' AND job.status <> 'cancelled')
                   OR NEW.event_type = 'research.completed'
                   OR NEW.occurred_at IS DISTINCT FROM job.updated_at THEN
                    RAISE EXCEPTION 'notification recovery Activity does not match its guarded transition' USING ERRCODE = '42501';
                END IF;
                v_generation := job.attempt_count;
            ELSE
                RETURN NEW;
            END IF;

            INSERT INTO private_security.notification_transition_proofs (
                transaction_id, workspace_id, resource_type, resource_id, event_type,
                generation, activity_event_id, activity_seen, transition_seen
            ) VALUES (
                pg_catalog.txid_current(), NEW.workspace_id, 'research_job', NEW.resource_id,
                NEW.event_type, v_generation, NEW.id, true, false
            )
            ON CONFLICT (transaction_id, workspace_id, resource_type, resource_id, event_type)
            DO UPDATE SET activity_event_id = EXCLUDED.activity_event_id,
                          activity_seen = true
             WHERE private_security.notification_transition_proofs.generation = EXCLUDED.generation
               AND private_security.notification_transition_proofs.activity_event_id IS NULL;

            IF NOT EXISTS (
                SELECT 1 FROM private_security.notification_transition_proofs
                 WHERE transaction_id = pg_catalog.txid_current()
                   AND workspace_id = NEW.workspace_id
                   AND resource_type = 'research_job'
                   AND resource_id = NEW.resource_id
                   AND event_type = NEW.event_type
                   AND generation = v_generation
                   AND activity_event_id = NEW.id
                   AND activity_seen
            ) THEN
                RAISE EXCEPTION 'notification Activity proof conflicts with source transition' USING ERRCODE = '23505';
            END IF;
            PERFORM private_security.finish_notification_transition_if_ready(
                NEW.workspace_id, NEW.resource_id, NEW.event_type
            );
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.capture_notification_research_activity() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.capture_notification_research_activity() FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("CREATE TRIGGER activity_event_notification_provenance AFTER INSERT ON public.activity_events FOR EACH ROW EXECUTE FUNCTION private_security.capture_notification_research_activity()")

    op.execute(r"""
        CREATE FUNCTION private_security.capture_notification_research_transition()
        RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE scope jsonb; v_event_type text; v_generation integer;
        BEGIN
            IF NEW.status NOT IN ('completed', 'failed', 'cancelled') OR OLD.status = NEW.status THEN
                RETURN NEW;
            END IF;
            v_event_type := 'research.' || NEW.status;
            IF session_user = 'storm_worker' THEN
                scope := public.worker_execution_scope();
                IF scope IS NULL OR scope->>'purpose' <> 'research_job'
                   OR scope->>'workspace_id' <> NEW.workspace_id::text
                   OR scope->>'job_id' <> NEW.id::text
                   OR scope->>'task_id' IS DISTINCT FROM NEW.celery_task_id
                   OR scope->>'generation' IS NULL
                   OR (scope->>'generation')::integer + 1 <> NEW.attempt_count
                   OR (NEW.status = 'completed' AND OLD.status <> 'running')
                   OR (NEW.status = 'failed' AND OLD.status <> 'running')
                   OR (NEW.status = 'cancelled' AND OLD.status NOT IN ('running', 'cancel_requested')) THEN
                    RAISE EXCEPTION 'research notification transition is not capability-fenced' USING ERRCODE = '42501';
                END IF;
                v_generation := (scope->>'generation')::integer;
            ELSIF session_user = 'storm_dispatcher' THEN
                IF NEW.status = 'completed'
                   OR (NEW.status = 'failed' AND OLD.status NOT IN ('running', 'dispatching'))
                   OR (NEW.status = 'cancelled' AND OLD.status <> 'cancel_requested') THEN
                    RAISE EXCEPTION 'research recovery notification transition is not guarded' USING ERRCODE = '42501';
                END IF;
                v_generation := NEW.attempt_count;
            ELSE
                RAISE EXCEPTION 'research terminal transition writer is not authorized' USING ERRCODE = '42501';
            END IF;

            INSERT INTO private_security.notification_transition_proofs (
                transaction_id, workspace_id, resource_type, resource_id, event_type,
                generation, activity_event_id, activity_seen, transition_seen
            ) VALUES (
                pg_catalog.txid_current(), NEW.workspace_id, 'research_job', NEW.id,
                v_event_type, v_generation, NULL, false, true
            )
            ON CONFLICT (transaction_id, workspace_id, resource_type, resource_id, event_type)
            DO UPDATE SET transition_seen = true
             WHERE private_security.notification_transition_proofs.generation = EXCLUDED.generation
               AND NOT private_security.notification_transition_proofs.transition_seen;

            PERFORM private_security.finish_notification_transition_if_ready(
                NEW.workspace_id, NEW.id, v_event_type
            );
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.capture_notification_research_transition() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.capture_notification_research_transition() FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("CREATE TRIGGER research_job_notification_provenance AFTER UPDATE OF status ON public.research_jobs FOR EACH ROW EXECUTE FUNCTION private_security.capture_notification_research_transition()")

    op.execute(r"""
        CREATE FUNCTION private_security.require_notification_transition_consumed()
        RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, private_security, pg_temp
        AS $function$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM private_security.notification_transition_proofs
                 WHERE transaction_id = NEW.transaction_id
                   AND workspace_id = NEW.workspace_id
                   AND resource_type = NEW.resource_type
                   AND resource_id = NEW.resource_id
                   AND event_type = NEW.event_type
            ) THEN
                RAISE EXCEPTION 'notification source transition and Activity event must be consumed atomically' USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.require_notification_transition_consumed() OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION private_security.require_notification_transition_consumed() FROM PUBLIC, storm_app, storm_worker, storm_dispatcher")
    op.execute("CREATE CONSTRAINT TRIGGER notification_transition_proof_must_be_consumed AFTER INSERT OR UPDATE ON private_security.notification_transition_proofs DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION private_security.require_notification_transition_consumed()")

    op.execute(r"""
        CREATE FUNCTION public.issue_notification_delivery_capability(p_event_id uuid, p_task_id uuid)
        RETURNS text
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            e public.outbox_events%ROWTYPE;
            o public.notification_delivery_operations%ROWTYPE;
            secret bytea;
            v_key_id text;
            nonce text;
            now_epoch bigint;
            next_generation integer;
            payload text;
            payload_hex text;
            signing_key bytea;
            signature text;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_event_id IS NULL OR p_task_id IS NULL THEN
                RAISE EXCEPTION 'dispatch identities required' USING ERRCODE = '22023';
            END IF;
            SELECT * INTO e
              FROM public.outbox_events
             WHERE id = p_event_id
               AND status = 'processing'
             FOR SHARE;
            IF NOT FOUND
               OR e.aggregate_type <> 'notification_deliveries'
               OR e.event_type <> 'notification.deliver' THEN
                RAISE EXCEPTION 'event is not an eligible notification dispatch' USING ERRCODE = '42501';
            END IF;
            IF e.payload::jsonb - 'delivery_id' <> '{}'::jsonb
               OR e.payload::jsonb->>'delivery_id' IS DISTINCT FROM e.aggregate_id::text THEN
                RAISE EXCEPTION 'notification outbox payload binding rejected' USING ERRCODE = '42501';
            END IF;

            PERFORM private_security.set_dispatcher_workspace_context(e.workspace_id);

            SELECT * INTO o
              FROM public.notification_delivery_operations
             WHERE id = e.aggregate_id
               AND workspace_id = e.workspace_id
               AND outbox_event_id = e.id
             FOR UPDATE;
            IF NOT FOUND
               OR o.status NOT IN ('pending', 'retryable')
               OR o.attempt_count >= o.max_attempts
               OR o.retry_after > pg_catalog.clock_timestamp() THEN
                RAISE EXCEPTION 'notification delivery operation is not eligible' USING ERRCODE = '42501';
            END IF;

            SELECT s.key_id, s.secret_key
              INTO v_key_id, secret
              FROM private_security.tenant_hmac_secrets AS s
             WHERE s.is_active AND s.retired_at IS NULL
             ORDER BY s.created_at DESC
             LIMIT 1;
            IF secret IS NULL THEN
                RAISE EXCEPTION 'worker capability issuer is not configured' USING ERRCODE = '55000';
            END IF;

            now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            nonce := pg_catalog.encode(public.gen_random_bytes(8), 'hex');
            next_generation := o.execution_generation + 1;
            IF next_generation > 999 THEN
                RAISE EXCEPTION 'notification delivery generation limit reached' USING ERRCODE = '54000';
            END IF;
            payload := pg_catalog.jsonb_build_object(
                'v', 1,
                'aud', 'storm_worker',
                'purpose', 'notification_delivery',
                'workspace_id', o.workspace_id,
                'project_id', NULL,
                'job_id', NULL,
                'document_id', NULL,
                'cleanup_operation_id', NULL,
                'delivery_id', o.id,
                'activity_event_id', o.activity_event_id,
                'event_id', e.id,
                'generation', next_generation,
                'origin', 'notification_delivery',
                'task_id', p_task_id,
                'iat', now_epoch,
                'exp', now_epoch + 86400,
                'nonce', nonce,
                'key_id', v_key_id
            )::jsonb::text;
            payload_hex := pg_catalog.encode(pg_catalog.convert_to(payload, 'UTF8'), 'hex');
            signing_key := public.hmac(
                pg_catalog.convert_to('storm-worker-execution-key:v1', 'UTF8'),
                secret,
                'sha256'
            );
            signature := pg_catalog.encode(
                public.hmac(pg_catalog.convert_to('storm-worker-ticket:v1:' || payload_hex, 'UTF8'), signing_key, 'sha256'),
                'hex'
            );

            UPDATE public.notification_delivery_operations
               SET execution_generation = next_generation,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = o.id
               AND workspace_id = o.workspace_id
               AND status = o.status
               AND execution_generation = o.execution_generation;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification execution generation could not be persisted' USING ERRCODE = '40001';
            END IF;

            UPDATE public.outbox_events
               SET authorized_task_id = p_task_id,
                   authorized_generation = next_generation,
                   capability_issued_at = pg_catalog.to_timestamp(now_epoch),
                   capability_expires_at = pg_catalog.to_timestamp(now_epoch + 86400),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = e.id
               AND status = 'processing'
               AND superseded_by_event_id IS NULL;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification dispatch authorization could not be persisted' USING ERRCODE = '40001';
            END IF;

            RETURN payload_hex || '.' || signature;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION public.issue_notification_delivery_capability(uuid,uuid) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.issue_notification_delivery_capability(uuid,uuid) "
        "FROM PUBLIC, storm_app, storm_worker"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.issue_notification_delivery_capability(uuid,uuid) "
        "TO storm_dispatcher"
    )

    op.execute(r"""
        CREATE FUNCTION public.establish_notification_delivery_context(p_capability text, p_task_id text)
        RETURNS text
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            ws uuid;
            secret bytea;
            v_key_id text;
            now_epoch bigint;
            nonce text;
            workspace_key bytea;
            workspace_sig text;
            event_row public.outbox_events%ROWTYPE;
            operation public.notification_delivery_operations%ROWTYPE;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_capability IS NULL OR p_task_id IS NULL OR pg_catalog.length(p_capability) > 16384 THEN
                RAISE EXCEPTION 'notification delivery authorization required' USING ERRCODE = '42501';
            END IF;
            PERFORM pg_catalog.set_config('app.worker_execution_capability', p_capability, true);
            PERFORM pg_catalog.set_config('app.worker_task_id', p_task_id, true);
            c := private_security.notification_delivery_ticket_claims(false);
            IF c IS NULL OR c->>'task_id' <> p_task_id THEN
                RAISE EXCEPTION 'notification delivery capability rejected' USING ERRCODE = '42501';
            END IF;

            ws := (c->>'workspace_id')::uuid;
            v_key_id := c->>'key_id';
            SELECT secret_key INTO secret
              FROM private_security.tenant_hmac_secrets
             WHERE tenant_hmac_secrets.key_id = v_key_id
               AND is_active
               AND retired_at IS NULL;
            IF secret IS NULL THEN
                RAISE EXCEPTION 'notification delivery capability key unavailable' USING ERRCODE = '42501';
            END IF;

            now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;
            nonce := pg_catalog.encode(public.gen_random_bytes(8), 'hex');
            workspace_key := public.hmac(
                pg_catalog.convert_to('storm-capability-key:v1', 'UTF8'),
                secret,
                'sha256'
            );
            workspace_sig := pg_catalog.encode(
                public.hmac(
                    pg_catalog.convert_to(
                        v_key_id || ':' || ws::text || ':' || (now_epoch + 300)::text || ':' || nonce,
                        'UTF8'
                    ),
                    workspace_key,
                    'sha256'
                ),
                'hex'
            );
            PERFORM pg_catalog.set_config('app.current_workspace_id', ws::text, true);
            PERFORM pg_catalog.set_config('app.workspace_capability_token', workspace_sig, true);
            PERFORM pg_catalog.set_config('app.workspace_token_expiry', (now_epoch + 300)::text, true);
            PERFORM pg_catalog.set_config('app.workspace_token_nonce', nonce, true);
            PERFORM pg_catalog.set_config('app.workspace_key_id', v_key_id, true);
            IF public.current_authorized_workspace_id() IS DISTINCT FROM ws THEN
                RAISE EXCEPTION 'notification delivery workspace rejected' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO event_row
              FROM public.outbox_events
             WHERE id = (c->>'event_id')::uuid
               AND workspace_id = ws
               AND status IN ('processing', 'published')
               AND superseded_by_event_id IS NULL
               AND authorized_task_id = (c->>'task_id')::uuid
               AND authorized_generation = (c->>'generation')::integer
               AND capability_expires_at >= pg_catalog.clock_timestamp();

            SELECT * INTO operation
              FROM public.notification_delivery_operations
             WHERE id = (c->>'delivery_id')::uuid
               AND workspace_id = ws
               AND outbox_event_id = event_row.id
               AND activity_event_id = (c->>'activity_event_id')::uuid;

            IF event_row.id IS NULL
               OR operation.id IS NULL
               OR event_row.aggregate_id <> operation.id
               OR event_row.event_type <> 'notification.deliver'
               OR event_row.aggregate_type <> 'notification_deliveries'
               OR operation.status NOT IN ('pending', 'retryable', 'processing')
               OR (c->>'generation')::integer <> operation.execution_generation
               OR (operation.status = 'processing' AND (
                    operation.attempt_count < 1
                   OR operation.claim_task_id IS DISTINCT FROM (c->>'task_id')::uuid
                   OR operation.claim_expires_at <= pg_catalog.clock_timestamp()
               )) THEN
                RAISE EXCEPTION 'notification delivery operation binding rejected' USING ERRCODE = '42501';
            END IF;

            RETURN p_capability;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION public.establish_notification_delivery_context(text,text) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.establish_notification_delivery_context(text,text) "
        "FROM PUBLIC, storm_app, storm_dispatcher"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.establish_notification_delivery_context(text,text) "
        "TO storm_worker"
    )

    op.execute(r"""
        CREATE FUNCTION public.notification_delivery_execution_scope()
        RETURNS jsonb
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            o public.notification_delivery_operations%ROWTYPE;
            e public.outbox_events%ROWTYPE;
        BEGIN
            c := private_security.notification_delivery_ticket_claims(false);
            IF c IS NULL THEN
                RETURN NULL;
            END IF;
            SELECT * INTO o
              FROM public.notification_delivery_operations
             WHERE id = (c->>'delivery_id')::uuid
               AND workspace_id = (c->>'workspace_id')::uuid;
            SELECT * INTO e
              FROM public.outbox_events
             WHERE id = (c->>'event_id')::uuid
               AND workspace_id = o.workspace_id;
            IF o.id IS NULL
               OR e.id IS NULL
               OR o.activity_event_id::text <> c->>'activity_event_id'
               OR o.outbox_event_id <> e.id
               OR e.aggregate_id <> o.id
               OR e.event_type <> 'notification.deliver'
               OR e.aggregate_type <> 'notification_deliveries'
               OR e.status NOT IN ('processing', 'published')
               OR e.superseded_by_event_id IS NOT NULL
               OR e.authorized_task_id IS DISTINCT FROM (c->>'task_id')::uuid
               OR e.authorized_generation IS DISTINCT FROM (c->>'generation')::integer
               OR e.capability_expires_at < pg_catalog.clock_timestamp()
               OR o.status NOT IN ('pending', 'retryable', 'processing')
                OR (c->>'generation')::integer <> o.execution_generation
               OR (o.status = 'processing' AND (
                    o.attempt_count < 1
                   OR o.claim_task_id IS DISTINCT FROM (c->>'task_id')::uuid
                   OR o.claim_expires_at <= pg_catalog.clock_timestamp()
               )) THEN
                RETURN NULL;
            END IF;
            RETURN c;
        EXCEPTION WHEN OTHERS THEN
            RETURN NULL;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION public.notification_delivery_execution_scope() "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.notification_delivery_execution_scope() "
        "FROM PUBLIC, storm_app, storm_dispatcher"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.notification_delivery_execution_scope() "
        "TO storm_worker"
    )

    op.execute(r"""
        CREATE FUNCTION public.claim_notification_delivery_operation(p_delivery_id uuid)
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            o public.notification_delivery_operations%ROWTYPE;
            v_gen integer;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            c := public.notification_delivery_execution_scope();
            IF c IS NULL OR c->>'delivery_id' <> p_delivery_id::text THEN
                RAISE EXCEPTION 'notification delivery scope rejected' USING ERRCODE = '42501';
            END IF;
            v_gen := (c->>'generation')::integer;

            SELECT * INTO o
              FROM public.notification_delivery_operations
             WHERE id = p_delivery_id
               AND workspace_id = (c->>'workspace_id')::uuid
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification delivery operation unavailable' USING ERRCODE = '42501';
            END IF;

            IF o.status = 'processing'
               AND o.claim_task_id = (c->>'task_id')::uuid
               AND o.execution_generation = v_gen
               AND o.attempt_count > 0
               AND o.claim_expires_at > pg_catalog.clock_timestamp() THEN
                RETURN pg_catalog.jsonb_build_object(
                    'id', o.id,
                    'workspace_id', o.workspace_id,
                    'activity_event_id', o.activity_event_id,
                    'attempt_count', o.attempt_count,
                    'generation', v_gen
                );
            END IF;

            IF o.status NOT IN ('pending', 'retryable')
               OR o.retry_after > pg_catalog.clock_timestamp()
               OR o.attempt_count >= o.max_attempts
               OR v_gen <> o.execution_generation THEN
                RAISE EXCEPTION 'notification delivery operation is not claimable' USING ERRCODE = '40001';
            END IF;

            UPDATE public.notification_delivery_operations
               SET status = 'processing',
                   attempt_count = o.attempt_count + 1,
                   claim_task_id = (c->>'task_id')::uuid,
                   claim_expires_at = pg_catalog.clock_timestamp() + interval '15 minutes',
                   failure_code = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = o.id
               AND workspace_id = o.workspace_id
               AND status = o.status
               AND attempt_count = o.attempt_count;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification delivery claim contention' USING ERRCODE = '40001';
            END IF;

            RETURN pg_catalog.jsonb_build_object(
                'id', o.id,
                'workspace_id', o.workspace_id,
                'activity_event_id', o.activity_event_id,
                'attempt_count', o.attempt_count + 1,
                'generation', v_gen
            );
        END;
        $function$
    """)

    op.execute(r"""
        CREATE FUNCTION public.complete_notification_delivery_operation(p_delivery_id uuid)
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            o public.notification_delivery_operations%ROWTYPE;
            v_event public.activity_events%ROWTYPE;
            v_recipient uuid;
            v_suppression_reason text;
            v_term_reason text;
            v_notification_id uuid;
            v_now timestamptz;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            c := public.notification_delivery_execution_scope();
            IF c IS NULL OR c->>'delivery_id' <> p_delivery_id::text THEN
                RAISE EXCEPTION 'notification delivery scope rejected' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO o
              FROM public.notification_delivery_operations
             WHERE id = p_delivery_id
               AND workspace_id = (c->>'workspace_id')::uuid
               AND status = 'processing'
               AND claim_task_id = (c->>'task_id')::uuid
               AND execution_generation = (c->>'generation')::integer
               AND claim_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification delivery claim is stale or no longer owned' USING ERRCODE = '40001';
            END IF;

            SELECT * INTO v_event
              FROM public.activity_events
             WHERE id = o.activity_event_id
               AND workspace_id = o.workspace_id;
            v_now := pg_catalog.clock_timestamp();

            IF NOT FOUND OR v_event.event_type NOT IN (""" + ELIGIBLE_EVENT_TYPES_SQL + r""") THEN
                v_suppression_reason := 'ineligible_event';
            ELSIF v_event.event_type = 'document.processing_failed' THEN
                v_term_reason := private_security.check_notification_document_terminal(
                    v_event.workspace_id,
                    v_event.resource_id,
                    v_event.occurred_at,
                    v_event.id
                );
                IF v_term_reason IS NOT NULL THEN
                    v_suppression_reason := v_term_reason;
                END IF;
            END IF;

            -- Recipient identity was resolved and bound when this obligation was created.
            -- Current workspace visibility is enforced at read time; membership loss must not
            -- permanently suppress an already-authorized notification.
            v_recipient := o.user_id;
            IF v_suppression_reason IS NULL AND NOT EXISTS (
                SELECT 1 FROM public.users u
                 WHERE u.id = o.user_id AND u.deleted_at IS NULL AND u.is_active = true
            ) THEN
                v_suppression_reason := 'recipient_inactive';
            END IF;

            IF v_suppression_reason IS NULL AND EXISTS (
                SELECT 1 FROM public.user_notifications n WHERE n.activity_event_id = v_event.id
            ) THEN
                v_suppression_reason := 'duplicate_notification';
            END IF;

            IF v_suppression_reason IS NOT NULL THEN
                UPDATE public.notification_delivery_operations
                   SET status = 'suppressed',
                       suppression_reason = v_suppression_reason,
                       suppressed_at = v_now,
                       claim_task_id = NULL,
                       claim_expires_at = NULL,
                       failure_code = NULL,
                       updated_at = v_now
                 WHERE id = o.id
                   AND workspace_id = o.workspace_id;
                RETURN pg_catalog.jsonb_build_object(
                    'delivery_id', o.id,
                    'status', 'suppressed',
                    'suppression_reason', v_suppression_reason,
                    'notification_id', NULL
                );
            END IF;

            v_notification_id := public.gen_random_uuid();
            INSERT INTO public.user_notifications (
                id, user_id, activity_event_id, read_at, created_at
            ) VALUES (
                v_notification_id, v_recipient, v_event.id, NULL, v_now
            );

            UPDATE public.notification_delivery_operations
               SET status = 'completed',
                   notification_id = v_notification_id,
                   completed_at = v_now,
                   claim_task_id = NULL,
                   claim_expires_at = NULL,
                   failure_code = NULL,
                   suppression_reason = NULL,
                   suppressed_at = NULL,
                   updated_at = v_now
             WHERE id = o.id
               AND workspace_id = o.workspace_id;

            RETURN pg_catalog.jsonb_build_object(
                'delivery_id', o.id,
                'status', 'completed',
                'suppression_reason', NULL,
                'notification_id', v_notification_id
            );
        END;
        $function$
    """)

    op.execute(r"""
        CREATE FUNCTION public.fail_notification_delivery_operation(p_delivery_id uuid, p_failure_code text)
        RETURNS text
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            o public.notification_delivery_operations%ROWTYPE;
            next_status text;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_failure_code NOT IN ('temporary_io', 'transient_db', 'capability_error', 'other') THEN
                RAISE EXCEPTION 'unsupported notification delivery failure classification' USING ERRCODE = '22023';
            END IF;
            c := public.notification_delivery_execution_scope();
            IF c IS NULL OR c->>'delivery_id' <> p_delivery_id::text THEN
                RAISE EXCEPTION 'notification delivery scope rejected' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO o
              FROM public.notification_delivery_operations
             WHERE id = p_delivery_id
               AND workspace_id = (c->>'workspace_id')::uuid
               AND status = 'processing'
               AND claim_task_id = (c->>'task_id')::uuid
               AND execution_generation = (c->>'generation')::integer
               AND claim_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification delivery claim is stale or no longer owned' USING ERRCODE = '40001';
            END IF;

            next_status := CASE WHEN o.attempt_count >= o.max_attempts THEN 'exhausted' ELSE 'retryable' END;
            UPDATE public.notification_delivery_operations
               SET status = next_status,
                   failure_code = p_failure_code,
                   retry_after = pg_catalog.clock_timestamp()
                       + pg_catalog.make_interval(secs => pg_catalog.least(1800, 10 * (2 ^ pg_catalog.least(o.attempt_count, 7))::integer)),
                   claim_task_id = NULL,
                   claim_expires_at = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = o.id
               AND workspace_id = o.workspace_id;
            RETURN next_status;
        END;
        $function$
    """)

    op.execute(r"""
        CREATE FUNCTION public.suppress_notification_delivery_operation(p_delivery_id uuid, p_suppression_reason text)
        RETURNS text
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            c jsonb;
            o public.notification_delivery_operations%ROWTYPE;
            v_event public.activity_events%ROWTYPE;
            v_verified_reason text;
        BEGIN
            IF session_user <> 'storm_worker' THEN
                RAISE EXCEPTION 'worker database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_suppression_reason NOT IN (
                'recipient_unavailable', 'recipient_inactive',
                'document_not_terminal', 'ineligible_event', 'duplicate_notification'
            ) THEN
                RAISE EXCEPTION 'unsupported notification suppression reason' USING ERRCODE = '22023';
            END IF;
            c := public.notification_delivery_execution_scope();
            IF c IS NULL OR c->>'delivery_id' <> p_delivery_id::text THEN
                RAISE EXCEPTION 'notification delivery scope rejected' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO o
              FROM public.notification_delivery_operations
             WHERE id = p_delivery_id
               AND workspace_id = (c->>'workspace_id')::uuid
               AND status = 'processing'
               AND claim_task_id = (c->>'task_id')::uuid
               AND execution_generation = (c->>'generation')::integer
               AND claim_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification delivery claim is stale or no longer owned' USING ERRCODE = '40001';
            END IF;

            SELECT * INTO v_event
              FROM public.activity_events
             WHERE id = o.activity_event_id
               AND workspace_id = o.workspace_id;

            IF NOT FOUND OR v_event.event_type NOT IN (""" + ELIGIBLE_EVENT_TYPES_SQL + r""") THEN
                v_verified_reason := 'ineligible_event';
            ELSIF EXISTS (SELECT 1 FROM public.user_notifications n WHERE n.activity_event_id = v_event.id) THEN
                v_verified_reason := 'duplicate_notification';
            ELSIF v_event.event_type = 'document.processing_failed' THEN
                v_verified_reason := private_security.check_notification_document_terminal(
                    v_event.workspace_id,
                    v_event.resource_id,
                    v_event.occurred_at,
                    v_event.id
                );
            END IF;

            IF v_verified_reason IS NULL AND v_event.id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.users u
                 WHERE u.id = o.user_id AND u.deleted_at IS NULL AND u.is_active = true
            ) THEN
                v_verified_reason := 'recipient_inactive';
            END IF;

            IF v_verified_reason IS NULL OR v_verified_reason IS DISTINCT FROM p_suppression_reason THEN
                RAISE EXCEPTION 'authoritative database checks do not confirm suppression reason' USING ERRCODE = '42501';
            END IF;

            UPDATE public.notification_delivery_operations
               SET status = 'suppressed',
                   suppression_reason = v_verified_reason,
                   suppressed_at = pg_catalog.clock_timestamp(),
                   claim_task_id = NULL,
                   claim_expires_at = NULL,
                   failure_code = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE id = o.id
               AND workspace_id = o.workspace_id;
            RETURN 'suppressed';
        END;
        $function$
    """)

    for signature in (
        "claim_notification_delivery_operation(uuid)",
        "complete_notification_delivery_operation(uuid)",
        "fail_notification_delivery_operation(uuid,text)",
        "suppress_notification_delivery_operation(uuid,text)",
    ):
        op.execute(f"ALTER FUNCTION public.{signature} OWNER TO storm_schema_owner")
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC, storm_app, storm_dispatcher")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{signature} TO storm_worker")

    op.execute(r"""
        CREATE FUNCTION private_security.recover_notification_delivery_operation(
            p_delivery_id uuid,
            p_additional_attempts integer
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            o public.notification_delivery_operations%ROWTYPE;
            e public.outbox_events%ROWTYPE;
            v_now timestamptz := pg_catalog.clock_timestamp();
        BEGIN
            IF session_user <> 'storm_schema_owner' THEN
                RAISE EXCEPTION 'controlled operator database authorization required' USING ERRCODE = '42501';
            END IF;
            IF p_delivery_id IS NULL OR p_additional_attempts IS NULL
               OR p_additional_attempts NOT BETWEEN 1 AND 3 THEN
                RAISE EXCEPTION 'invalid notification recovery request' USING ERRCODE = '22023';
            END IF;
            PERFORM pg_catalog.set_config('app.is_internal_dispatcher', 'true', true);

            SELECT * INTO o
              FROM public.notification_delivery_operations
             WHERE id = p_delivery_id
               AND status = 'exhausted'
             FOR UPDATE;
            IF NOT FOUND OR o.operator_recovery_count >= 3
               OR o.max_attempts + p_additional_attempts > 10 THEN
                RAISE EXCEPTION 'notification operation is not eligible for controlled recovery' USING ERRCODE = '42501';
            END IF;

            SELECT * INTO e
              FROM public.outbox_events
             WHERE id = o.outbox_event_id
               AND workspace_id = o.workspace_id
               AND aggregate_type = 'notification_deliveries'
               AND aggregate_id = o.id
               AND event_type = 'notification.deliver'
               AND status IN ('pending', 'processing', 'published', 'failed')
               AND superseded_by_event_id IS NULL
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification recovery outbox binding is invalid' USING ERRCODE = '23503';
            END IF;

            UPDATE public.notification_delivery_operations
               SET status = 'retryable',
                   max_attempts = max_attempts + p_additional_attempts,
                   operator_recovery_count = operator_recovery_count + 1,
                   retry_after = v_now,
                   updated_at = v_now
             WHERE id = o.id AND status = 'exhausted';
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification recovery state changed concurrently' USING ERRCODE = '40001';
            END IF;

            UPDATE public.outbox_events
               SET status = 'pending',
                   retry_count = 0,
                   redispatch_count = 0,
                   last_error = NULL,
                   published_at = NULL,
                   authorized_task_id = NULL,
                   authorized_generation = NULL,
                   capability_issued_at = NULL,
                   capability_expires_at = NULL,
                   updated_at = v_now
             WHERE id = e.id
               AND workspace_id = o.workspace_id
               AND aggregate_type = 'notification_deliveries'
               AND event_type = 'notification.deliver'
               AND status IN ('pending', 'processing', 'published', 'failed');
            IF NOT FOUND THEN
                RAISE EXCEPTION 'notification recovery dispatch state changed concurrently' USING ERRCODE = '40001';
            END IF;

            RETURN pg_catalog.jsonb_build_object(
                'delivery_id', o.id,
                'status', 'retryable',
                'attempt_count_preserved', o.attempt_count,
                'max_attempts', o.max_attempts + p_additional_attempts,
                'operator_recovery_count', o.operator_recovery_count + 1
            );
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION private_security.recover_notification_delivery_operation(uuid,integer) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.recover_notification_delivery_operation(uuid,integer) "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )

    op.execute(r"""
        CREATE FUNCTION public.reconcile_notification_delivery_dispatches(
            p_limit integer,
            p_minimum_age_seconds integer
        )
        RETURNS integer
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            r record;
            changed integer := 0;
        BEGIN
            IF session_user <> 'storm_dispatcher' THEN
                RAISE EXCEPTION 'dispatcher database identity required' USING ERRCODE = '42501';
            END IF;
            IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100
               OR p_minimum_age_seconds IS NULL OR p_minimum_age_seconds NOT BETWEEN 30 AND 86400 THEN
                RAISE EXCEPTION 'invalid notification delivery reconciliation bounds' USING ERRCODE = '22023';
            END IF;

            PERFORM pg_catalog.set_config('app.is_internal_dispatcher', 'true', true);
            FOR r IN
                SELECT o.id AS delivery_id,
                       o.workspace_id,
                       o.status AS operation_status,
                       o.attempt_count,
                       o.max_attempts,
                       o.claim_expires_at,
                       e.id AS event_id,
                       e.status AS event_status,
                       e.redispatch_count,
                       e.authorized_task_id
                  FROM public.notification_delivery_operations o
                  JOIN public.outbox_events e
                    ON e.id = o.outbox_event_id
                   AND e.workspace_id = o.workspace_id
                 WHERE e.aggregate_type = 'notification_deliveries'
                   AND e.event_type = 'notification.deliver'
                   AND o.status IN ('pending', 'retryable', 'processing')
                   AND (
                       o.attempt_count < o.max_attempts
                       OR (o.status = 'processing' AND o.claim_expires_at <= pg_catalog.clock_timestamp())
                   )
                   AND (
                       (o.status IN ('pending', 'retryable') AND o.retry_after <= pg_catalog.clock_timestamp())
                       OR (o.status = 'processing' AND o.claim_expires_at <= pg_catalog.clock_timestamp())
                   )
                   AND (
                       e.status = 'pending'
                       OR (e.status = 'processing' AND e.updated_at <= pg_catalog.clock_timestamp() - pg_catalog.make_interval(secs => p_minimum_age_seconds))
                       OR (e.status = 'published' AND e.published_at <= pg_catalog.clock_timestamp() - pg_catalog.make_interval(secs => p_minimum_age_seconds))
                       OR (e.status = 'failed' AND o.status IN ('pending', 'retryable', 'processing'))
                   )
                 ORDER BY o.retry_after, o.created_at
                 LIMIT p_limit
                 FOR UPDATE OF o, e SKIP LOCKED
            LOOP
                IF r.operation_status = 'processing' THEN
                    UPDATE public.notification_delivery_operations
                       SET status = CASE WHEN attempt_count >= max_attempts THEN 'exhausted' ELSE 'retryable' END,
                           failure_code = 'transient_db',
                           retry_after = pg_catalog.clock_timestamp(),
                           claim_task_id = NULL,
                           claim_expires_at = NULL,
                           updated_at = pg_catalog.clock_timestamp()
                     WHERE id = r.delivery_id
                       AND workspace_id = r.workspace_id
                       AND status = 'processing'
                       AND claim_expires_at <= pg_catalog.clock_timestamp();
                ELSIF r.event_status = 'failed' OR (r.event_status IN ('processing', 'published') AND r.redispatch_count >= 3) THEN
                    UPDATE public.notification_delivery_operations
                       SET status = 'exhausted',
                           failure_code = 'transient_db',
                           retry_after = pg_catalog.clock_timestamp(),
                           updated_at = pg_catalog.clock_timestamp()
                     WHERE id = r.delivery_id
                       AND workspace_id = r.workspace_id
                       AND status IN ('pending', 'retryable');
                END IF;

                IF (r.event_status <> 'failed' OR (r.operation_status = 'processing' AND r.attempt_count < r.max_attempts))
                   AND NOT (r.operation_status = 'processing' AND r.attempt_count >= r.max_attempts)
                   AND NOT (r.operation_status <> 'processing' AND r.event_status IN ('processing', 'published') AND r.redispatch_count >= 3) THEN
                    IF r.operation_status IN ('pending', 'retryable')
                       AND r.event_status IN ('processing', 'published')
                       AND r.authorized_task_id IS NOT NULL THEN
                        UPDATE public.notification_delivery_operations
                           SET preclaim_recovery_count = preclaim_recovery_count + 1,
                               updated_at = pg_catalog.clock_timestamp()
                         WHERE id = r.delivery_id
                           AND workspace_id = r.workspace_id
                           AND status IN ('pending', 'retryable')
                           AND preclaim_recovery_count < 12;
                        IF NOT FOUND THEN
                            RAISE EXCEPTION 'notification pre-claim recovery budget exhausted' USING ERRCODE = '54000';
                        END IF;
                    END IF;
                    UPDATE public.outbox_events
                       SET status = 'pending',
                           retry_count = 0,
                           redispatch_count = CASE
                               WHEN status IN ('processing', 'published') AND authorized_task_id IS NOT NULL
                                   THEN pg_catalog.least(3, redispatch_count + 1)
                               ELSE redispatch_count
                           END,
                           last_error = NULL,
                           published_at = NULL,
                           authorized_task_id = NULL,
                           authorized_generation = NULL,
                           capability_issued_at = NULL,
                           capability_expires_at = NULL,
                           updated_at = pg_catalog.clock_timestamp()
                     WHERE id = r.event_id
                       AND workspace_id = r.workspace_id
                       AND status IN ('pending', 'processing', 'published', 'failed')
                       AND aggregate_type = 'notification_deliveries'
                       AND event_type = 'notification.deliver';
                    IF FOUND THEN
                        changed := changed + 1;
                    END IF;
                ELSE
                    changed := changed + 1;
                END IF;
            END LOOP;
            RETURN changed;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION public.reconcile_notification_delivery_dispatches(integer,integer) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.reconcile_notification_delivery_dispatches(integer,integer) "
        "FROM PUBLIC, storm_app, storm_worker"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.reconcile_notification_delivery_dispatches(integer,integer) "
        "TO storm_dispatcher"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    unresolved = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM public.notification_delivery_operations "
        "WHERE status NOT IN ('completed', 'suppressed'))"
    )).scalar_one()
    if unresolved:
        raise RuntimeError(
            "Cannot downgrade 0035 while notification delivery obligations are outstanding; "
            "resolve or explicitly preserve them before a separately approved downgrade."
        )

    op.execute("DROP TRIGGER IF EXISTS notification_transition_proof_must_be_consumed ON private_security.notification_transition_proofs")
    op.execute("DROP TRIGGER IF EXISTS research_job_notification_provenance ON public.research_jobs")
    op.execute("DROP TRIGGER IF EXISTS activity_event_notification_provenance ON public.activity_events")
    op.execute("DROP FUNCTION IF EXISTS private_security.require_notification_transition_consumed()")
    op.execute("DROP FUNCTION IF EXISTS private_security.capture_notification_research_transition()")
    op.execute("DROP FUNCTION IF EXISTS private_security.capture_notification_research_activity()")
    op.execute("DROP FUNCTION IF EXISTS private_security.finish_notification_transition_if_ready(uuid,uuid,text)")
    op.execute("DROP TABLE IF EXISTS private_security.notification_transition_proofs")

    op.execute("DROP FUNCTION IF EXISTS public.reconcile_notification_delivery_dispatches(integer,integer)")
    op.execute("DROP FUNCTION IF EXISTS private_security.recover_notification_delivery_operation(uuid,integer)")
    op.execute("DROP FUNCTION IF EXISTS public.suppress_notification_delivery_operation(uuid,text)")
    op.execute("DROP FUNCTION IF EXISTS public.fail_notification_delivery_operation(uuid,text)")
    op.execute("DROP FUNCTION IF EXISTS public.complete_notification_delivery_operation(uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.claim_notification_delivery_operation(uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.notification_delivery_execution_scope()")
    op.execute("DROP FUNCTION IF EXISTS public.establish_notification_delivery_context(text,text)")
    op.execute("DROP FUNCTION IF EXISTS public.issue_notification_delivery_capability(uuid,uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.create_notification_delivery_obligation(uuid,boolean)")
    op.execute("DROP FUNCTION IF EXISTS private_security.resolve_notification_recipient(uuid)")
    op.execute("DROP FUNCTION IF EXISTS private_security.check_notification_document_terminal(uuid,uuid,timestamptz,uuid)")
    op.execute("DROP FUNCTION IF EXISTS private_security.notification_delivery_ticket_claims(boolean)")
    op.execute("DROP TRIGGER IF EXISTS notification_delivery_operation_guard ON public.notification_delivery_operations")
    op.execute("DROP FUNCTION IF EXISTS private_security.guard_notification_delivery_operation()")
    op.execute("DROP POLICY IF EXISTS outbox_events_notification_owner_update_policy ON public.outbox_events")
    op.execute("DROP POLICY IF EXISTS outbox_events_notification_owner_select_policy ON public.outbox_events")
    op.execute("DROP POLICY IF EXISTS outbox_events_owner_insert_policy ON public.outbox_events")
    op.execute("""
        CREATE POLICY outbox_events_owner_insert_policy ON public.outbox_events
        FOR INSERT TO storm_schema_owner WITH CHECK (
            status = 'pending' AND (
                (aggregate_type = 'research_jobs' AND event_type = 'job.dispatch')
                OR (
                    aggregate_type = 'document_cleanup_operations'
                    AND event_type = 'document.cleanup'
                    AND workspace_id = public.current_authorized_workspace_id()
                    AND payload::jsonb->>'cleanup_operation_id' = aggregate_id::text
                    AND payload::jsonb->>'workspace_id' = workspace_id::text
                )
            )
        )
    """)
    op.execute("DROP POLICY IF EXISTS notification_delivery_owner_policy ON public.notification_delivery_operations")
    op.drop_table("notification_delivery_operations")
    op.drop_constraint("uq_outbox_events_ws_id_aggregate", "outbox_events", type_="unique")
    op.drop_constraint("ck_outbox_notification_delivery_binding", "outbox_events", type_="check")
