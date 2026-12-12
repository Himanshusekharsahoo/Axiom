"""Create persistent account notifications, signed account context, and forced RLS.

Revision ID: 0034_persistent_notifications
Revises: 0033_user_preferences

No historical events are backfilled and no notification generation paths are activated.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0034_persistent_notifications"
down_revision: Union[str, None] = "0033_user_preferences"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ELIGIBLE_EVENT_TYPES_SQL = (
    "'research.completed','research.failed','research.cancelled',"
    "'document.indexed','document.processing_failed'"
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.create_unique_constraint(
        "uq_activity_events_workspace_id", "activity_events", ["workspace_id", "id"]
    )

    op.create_table(
        "user_notifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("activity_event_id", sa.Uuid(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_user_notifications"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_notifications_user", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["activity_event_id"],
            ["activity_events.id"],
            name="fk_user_notifications_activity_event",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("activity_event_id", name="uq_user_notifications_activity_event"),
        sa.UniqueConstraint("id", "user_id", "activity_event_id", name="uq_user_notifications_binding"),
    )
    op.execute(
        "CREATE INDEX ix_user_notifications_user_created "
        "ON public.user_notifications (user_id, created_at DESC, id DESC)"
    )
    op.execute(
        "CREATE INDEX ix_user_notifications_user_unread "
        "ON public.user_notifications (user_id, created_at DESC, id DESC) "
        "WHERE read_at IS NULL"
    )
    op.execute("ALTER TABLE public.user_notifications OWNER TO storm_schema_owner")
    op.execute("ALTER TABLE public.user_notifications ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.user_notifications FORCE ROW LEVEL SECURITY")
    op.execute(
        "REVOKE ALL PRIVILEGES ON TABLE public.user_notifications "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )
    op.execute("GRANT SELECT ON TABLE public.user_notifications TO storm_app")
    op.execute("REVOKE UPDATE (read_at) ON TABLE public.user_notifications FROM storm_app")

    # Verify signed, transaction-scoped account context against private secrets
    # and live user + session state without exposing HMAC keys to storm_app.
    op.execute(r"""
        CREATE FUNCTION private_security.verified_account_context()
        RETURNS jsonb
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_user_raw text;
            v_session_raw text;
            v_tv_raw text;
            v_token text;
            v_expiry_raw text;
            v_nonce text;
            v_key_id text;
            v_user_id uuid;
            v_session_id uuid;
            v_tv integer;
            v_expiry_epoch bigint;
            v_now_epoch bigint;
            v_secret bytea;
            v_derived_key bytea;
            v_message text;
            v_expected_hmac text;
            v_user_ok boolean;
            v_total bigint;
            v_revoked bigint;
            v_unrotated bigint;
            v_valid_heads bigint;
        BEGIN
            IF session_user <> 'storm_app' THEN
                RETURN NULL;
            END IF;

            v_user_raw := pg_catalog.current_setting('app.current_user_id', true);
            v_session_raw := pg_catalog.current_setting('app.current_session_id', true);
            v_tv_raw := pg_catalog.current_setting('app.current_token_version', true);
            v_token := pg_catalog.current_setting('app.account_context_token', true);
            v_expiry_raw := pg_catalog.current_setting('app.account_context_expiry', true);
            v_nonce := pg_catalog.current_setting('app.account_context_nonce', true);
            v_key_id := pg_catalog.current_setting('app.account_context_key_id', true);

            IF v_user_raw IS NULL OR v_session_raw IS NULL OR v_tv_raw IS NULL
               OR v_token IS NULL OR v_expiry_raw IS NULL OR v_nonce IS NULL OR v_key_id IS NULL THEN
                RETURN NULL;
            END IF;

            IF v_user_raw !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR v_session_raw !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR v_tv_raw !~ '^[1-9][0-9]{0,9}$'
               OR v_expiry_raw !~ '^[0-9]{10,12}$'
               OR v_nonce !~ '^[0-9a-f]{16}$'
               OR v_token !~ '^[0-9a-f]{64}$'
               OR v_key_id !~ '^[A-Za-z0-9_-]{1,32}$' THEN
                RETURN NULL;
            END IF;

            v_user_id := v_user_raw::uuid;
            v_session_id := v_session_raw::uuid;
            v_tv := v_tv_raw::integer;
            v_expiry_epoch := v_expiry_raw::bigint;
            v_now_epoch := pg_catalog.date_part('epoch', pg_catalog.clock_timestamp())::bigint;

            IF v_expiry_epoch < v_now_epoch OR v_expiry_epoch > v_now_epoch + 86400 THEN
                RETURN NULL;
            END IF;

            SELECT secret_key INTO v_secret
              FROM private_security.tenant_hmac_secrets
             WHERE key_id = v_key_id AND is_active = true AND retired_at IS NULL;
            IF v_secret IS NULL THEN
                RETURN NULL;
            END IF;

            v_derived_key := public.hmac(
                pg_catalog.convert_to('storm-account-context-key:v1', 'UTF8'),
                v_secret,
                'sha256'
            );
            v_message := 'storm-account-context:v1:' || v_key_id || ':' || v_user_raw || ':'
                         || v_session_raw || ':' || v_tv_raw || ':' || v_expiry_raw || ':' || v_nonce;
            v_expected_hmac := pg_catalog.lower(pg_catalog.encode(
                public.hmac(pg_catalog.convert_to(v_message, 'UTF8'), v_derived_key, 'sha256'),
                'hex'
            ));
            IF public.digest(v_token, 'sha256') <> public.digest(v_expected_hmac, 'sha256') THEN
                RETURN NULL;
            END IF;

            SELECT EXISTS (
                SELECT 1
                  FROM public.users u
                 WHERE u.id = v_user_id
                   AND u.deleted_at IS NULL
                   AND u.is_active = true
                   AND u.token_version = v_tv
            ) INTO v_user_ok;
            IF NOT v_user_ok THEN
                RETURN NULL;
            END IF;

            SELECT pg_catalog.count(r.id),
                   pg_catalog.coalesce(pg_catalog.sum(CASE WHEN r.is_revoked THEN 1 ELSE 0 END), 0),
                   pg_catalog.coalesce(pg_catalog.sum(CASE WHEN r.rotated_at IS NULL THEN 1 ELSE 0 END), 0),
                   pg_catalog.coalesce(pg_catalog.sum(CASE WHEN r.rotated_at IS NULL AND r.is_revoked = false AND r.expires_at > pg_catalog.clock_timestamp() THEN 1 ELSE 0 END), 0)
              INTO v_total, v_revoked, v_unrotated, v_valid_heads
              FROM public.refresh_token_records r
             WHERE r.user_id = v_user_id
               AND r.family_id = v_session_id;

            IF v_total < 1 OR v_revoked <> 0 OR v_unrotated <> 1 OR v_valid_heads <> 1 THEN
                RETURN NULL;
            END IF;

            RETURN pg_catalog.jsonb_build_object(
                'user_id', v_user_raw,
                'session_id', v_session_raw,
                'token_version', v_tv
            );
        EXCEPTION WHEN OTHERS THEN
            RETURN NULL;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.verified_account_context() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.verified_account_context() "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )

    op.execute("""
        CREATE FUNCTION public.current_authorized_user_id()
        RETURNS uuid
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $$
            SELECT (private_security.verified_account_context()->>'user_id')::uuid;
        $$
    """)
    op.execute("ALTER FUNCTION public.current_authorized_user_id() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.current_authorized_user_id() "
        "FROM PUBLIC, storm_dispatcher, storm_worker"
    )
    op.execute("GRANT EXECUTE ON FUNCTION public.current_authorized_user_id() TO storm_app")

    op.execute("""
        CREATE FUNCTION public.current_authorized_session_id()
        RETURNS uuid
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $$
            SELECT (private_security.verified_account_context()->>'session_id')::uuid;
        $$
    """)
    op.execute("ALTER FUNCTION public.current_authorized_session_id() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.current_authorized_session_id() "
        "FROM PUBLIC, storm_dispatcher, storm_worker"
    )
    op.execute("GRANT EXECUTE ON FUNCTION public.current_authorized_session_id() TO storm_app")

    # Leaf schema-owner SELECT policy on activity_events and user_notifications so
    # SECURITY DEFINER visibility helpers remain strictly non-recursive.
    op.execute("""
        CREATE POLICY activity_events_owner_select_policy ON public.activity_events
        FOR SELECT TO storm_schema_owner USING (true)
    """)
    op.execute("""
        CREATE POLICY user_notifications_owner_select_policy ON public.user_notifications
        FOR SELECT TO storm_schema_owner USING (true)
    """)
    op.execute("""
        CREATE POLICY user_notifications_owner_insert_policy ON public.user_notifications
        FOR INSERT TO storm_schema_owner WITH CHECK (true)
    """)
    op.execute("""
        CREATE POLICY user_notifications_owner_update_policy ON public.user_notifications
        FOR UPDATE TO storm_schema_owner USING (true) WITH CHECK (true)
    """)

    op.execute(f"""
        CREATE FUNCTION public.notification_activity_visible(p_activity_event_id uuid)
        RETURNS boolean
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_uid uuid;
        BEGIN
            v_uid := public.current_authorized_user_id();
            IF v_uid IS NULL OR p_activity_event_id IS NULL THEN
                RETURN false;
            END IF;
            RETURN EXISTS (
                SELECT 1
                  FROM public.activity_events ae
                  JOIN public.workspaces w ON w.id = ae.workspace_id
                  JOIN public.workspace_members m ON m.workspace_id = w.id AND m.user_id = v_uid
                 WHERE ae.id = p_activity_event_id
                   AND ae.event_type IN ({ELIGIBLE_EVENT_TYPES_SQL})
                   AND w.deleted_at IS NULL
                   AND m.deleted_at IS NULL
                   AND m.is_active = true
            );
        EXCEPTION WHEN OTHERS THEN
            RETURN false;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.notification_activity_visible(uuid) OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.notification_activity_visible(uuid) "
        "FROM PUBLIC, storm_dispatcher, storm_worker"
    )
    op.execute("GRANT EXECUTE ON FUNCTION public.notification_activity_visible(uuid) TO storm_app")

    op.execute("""
        CREATE FUNCTION public.notification_event_visible_to_current_user(
            p_activity_event_id uuid,
            p_workspace_id uuid
        )
        RETURNS boolean
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_uid uuid;
        BEGIN
            v_uid := public.current_authorized_user_id();
            IF v_uid IS NULL OR p_activity_event_id IS NULL OR p_workspace_id IS NULL THEN
                RETURN false;
            END IF;
            RETURN EXISTS (
                SELECT 1
                  FROM public.user_notifications n
                  JOIN public.workspaces w ON w.id = p_workspace_id
                  JOIN public.workspace_members m ON m.workspace_id = w.id AND m.user_id = v_uid
                 WHERE n.activity_event_id = p_activity_event_id
                   AND n.user_id = v_uid
                   AND w.deleted_at IS NULL
                   AND m.deleted_at IS NULL
                   AND m.is_active = true
            );
        EXCEPTION WHEN OTHERS THEN
            RETURN false;
        END;
        $function$
    """)
    op.execute(
        "ALTER FUNCTION public.notification_event_visible_to_current_user(uuid,uuid) "
        "OWNER TO storm_schema_owner"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.notification_event_visible_to_current_user(uuid,uuid) "
        "FROM PUBLIC, storm_dispatcher, storm_worker"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.notification_event_visible_to_current_user(uuid,uuid) "
        "TO storm_app"
    )

    op.execute(f"""
        CREATE POLICY activity_events_app_notification_select_policy ON public.activity_events
        FOR SELECT TO storm_app
        USING (
            event_type IN ({ELIGIBLE_EVENT_TYPES_SQL})
            AND public.notification_event_visible_to_current_user(id, workspace_id)
        )
    """)

    op.execute("""
        CREATE POLICY user_notifications_app_select_policy ON public.user_notifications
        FOR SELECT TO storm_app
        USING (
            user_id = public.current_authorized_user_id()
            AND public.notification_activity_visible(activity_event_id)
        )
    """)
    op.execute("""
        CREATE POLICY user_notifications_app_update_policy ON public.user_notifications
        FOR UPDATE TO storm_app
        USING (
            user_id = public.current_authorized_user_id()
            AND read_at IS NULL
            AND public.notification_activity_visible(activity_event_id)
        )
        WITH CHECK (
            user_id = public.current_authorized_user_id()
            AND read_at IS NOT NULL
            AND public.notification_activity_visible(activity_event_id)
        )
    """)

    op.execute(r"""
        CREATE FUNCTION private_security.guard_user_notification()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF current_user <> 'storm_schema_owner' OR NEW.read_at IS NOT NULL THEN
                    RAISE EXCEPTION 'notifications must be created unread by the trusted delivery writer' USING ERRCODE = '42501';
                END IF;
                RETURN NEW;
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.activity_event_id IS DISTINCT FROM OLD.activity_event_id
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'immutable notification columns cannot be modified' USING ERRCODE = '42501';
            END IF;
            IF OLD.read_at IS NOT NULL THEN
                RAISE EXCEPTION 'notification first read_at timestamp is immutable' USING ERRCODE = '42501';
            END IF;
            IF NEW.read_at IS NULL THEN
                RAISE EXCEPTION 'notification read_at cannot be cleared' USING ERRCODE = '22023';
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION private_security.guard_user_notification() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION private_security.guard_user_notification() "
        "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker"
    )
    op.execute("""
        CREATE TRIGGER user_notifications_guard
        BEFORE INSERT OR UPDATE ON public.user_notifications
        FOR EACH ROW EXECUTE FUNCTION private_security.guard_user_notification()
    """)

    op.execute(r"""
        CREATE FUNCTION public.mark_notification_read(p_notification_id uuid)
        RETURNS timestamptz
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_uid uuid;
            v_row public.user_notifications%ROWTYPE;
            v_marked timestamptz;
        BEGIN
            IF session_user <> 'storm_app' THEN
                RAISE EXCEPTION 'application database identity required' USING ERRCODE = '42501';
            END IF;
            v_uid := public.current_authorized_user_id();
            IF v_uid IS NULL OR p_notification_id IS NULL THEN
                RAISE EXCEPTION 'authorized account context and notification identity required' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO v_row
              FROM public.user_notifications n
             WHERE n.id = p_notification_id
               AND n.user_id = v_uid
               AND public.notification_activity_visible(n.activity_event_id)
             FOR UPDATE;
            IF NOT FOUND THEN
                RETURN NULL;
            END IF;
            IF v_row.read_at IS NOT NULL THEN
                RETURN v_row.read_at;
            END IF;
            UPDATE public.user_notifications
               SET read_at = pg_catalog.clock_timestamp()
             WHERE id = v_row.id
               AND user_id = v_uid
               AND read_at IS NULL
             RETURNING read_at INTO v_marked;
            RETURN COALESCE(v_marked, v_row.read_at);
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.mark_notification_read(uuid) OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.mark_notification_read(uuid) "
        "FROM PUBLIC, storm_dispatcher, storm_worker"
    )
    op.execute("GRANT EXECUTE ON FUNCTION public.mark_notification_read(uuid) TO storm_app")

    op.execute(r"""
        CREATE FUNCTION public.mark_all_notifications_read()
        RETURNS integer
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            v_uid uuid;
            v_updated integer := 0;
        BEGIN
            IF session_user <> 'storm_app' THEN
                RAISE EXCEPTION 'application database identity required' USING ERRCODE = '42501';
            END IF;
            v_uid := public.current_authorized_user_id();
            IF v_uid IS NULL THEN
                RAISE EXCEPTION 'authorized account context required' USING ERRCODE = '42501';
            END IF;
            UPDATE public.user_notifications n
               SET read_at = pg_catalog.clock_timestamp()
             WHERE n.user_id = v_uid
               AND n.read_at IS NULL
               AND public.notification_activity_visible(n.activity_event_id);
            GET DIAGNOSTICS v_updated = ROW_COUNT;
            RETURN v_updated;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION public.mark_all_notifications_read() OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL ON FUNCTION public.mark_all_notifications_read() "
        "FROM PUBLIC, storm_dispatcher, storm_worker"
    )
    op.execute("GRANT EXECUTE ON FUNCTION public.mark_all_notifications_read() TO storm_app")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    has_notifications = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM public.user_notifications)"
    )).scalar_one()
    if has_notifications:
        raise RuntimeError(
            "Cannot downgrade 0034 while persistent notifications exist; "
            "dropping them would erase user notification history."
        )
    op.execute("DROP FUNCTION IF EXISTS public.mark_all_notifications_read()")
    op.execute("DROP FUNCTION IF EXISTS public.mark_notification_read(uuid)")
    op.execute("DROP TRIGGER IF EXISTS user_notifications_guard ON public.user_notifications")
    op.execute("DROP FUNCTION IF EXISTS private_security.guard_user_notification()")
    op.execute("DROP POLICY IF EXISTS user_notifications_app_update_policy ON public.user_notifications")
    op.execute("DROP POLICY IF EXISTS user_notifications_app_select_policy ON public.user_notifications")
    op.execute("DROP POLICY IF EXISTS user_notifications_owner_update_policy ON public.user_notifications")
    op.execute("DROP POLICY IF EXISTS user_notifications_owner_insert_policy ON public.user_notifications")
    op.execute("DROP POLICY IF EXISTS user_notifications_owner_select_policy ON public.user_notifications")
    op.execute("DROP POLICY IF EXISTS activity_events_app_notification_select_policy ON public.activity_events")
    op.execute("DROP POLICY IF EXISTS activity_events_owner_select_policy ON public.activity_events")
    op.execute("DROP FUNCTION IF EXISTS public.notification_event_visible_to_current_user(uuid,uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.notification_activity_visible(uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.current_authorized_session_id()")
    op.execute("DROP FUNCTION IF EXISTS public.current_authorized_user_id()")
    op.execute("DROP FUNCTION IF EXISTS private_security.verified_account_context()")
    op.drop_table("user_notifications")
    op.drop_constraint("uq_activity_events_workspace_id", "activity_events", type_="unique")
