"""Grant minimum outbox routing SELECT privileges and native flag helper to storm_dispatcher.

Revision ID: 0010_outbox_dispatcher_select_permissions
Revises: 0009_stale_job_retry_recovery
Create Date: 2026-11-25 21:30:00.000000

Migration 0004 revoked table-level SELECT on public.outbox_events from storm_dispatcher
and only granted (id, aggregate_id, workspace_id, created_at, retry_count, status, updated_at).
OutboxDispatcherService.dispatch_pending_events subsequently added routing via
aggregate_type/event_type and enable_native_perspective_discovery propagation.

This migration preserves payload confidentiality (keeping payload SELECT revoked from
storm_dispatcher and FORCE ROW LEVEL SECURITY intact) while:
1. Granting column-level SELECT only on routing metadata (aggregate_type, event_type).
2. Exposing a narrow SECURITY DEFINER helper public.get_outbox_native_discovery_flag(uuid)
   owned by storm_schema_owner to return only the enable_native_perspective_discovery flag
   for active ('pending'/'processing') outbox rows without exposing full payload/topic data.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0010_outbox_dispatcher_select_permissions"
down_revision: Union[str, None] = "0009_stale_job_retry_recovery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # 1. Grant minimum column-level SELECT for routing columns; keep payload SELECT revoked.
    op.execute("GRANT SELECT (aggregate_type, event_type) ON public.outbox_events TO storm_dispatcher")

    # 2. Narrow SECURITY DEFINER accessor returning only enable_native_perspective_discovery
    #    for non-terminal ('pending', 'processing') outbox events.
    op.execute("""
        CREATE FUNCTION public.get_outbox_native_discovery_flag(p_event_id uuid)
        RETURNS text
        LANGUAGE plpgsql
        STABLE
        SECURITY DEFINER
        SET search_path=pg_catalog,public
        AS $$
        DECLARE
            v_payload json;
            v_flag text;
        BEGIN
            IF p_event_id IS NULL THEN
                RAISE EXCEPTION 'event id is required' USING ERRCODE='22023';
            END IF;

            SELECT oe.payload
              INTO v_payload
              FROM public.outbox_events AS oe
             WHERE oe.id = p_event_id
               AND oe.status IN ('pending', 'processing');

            IF v_payload IS NULL OR pg_catalog.json_typeof(v_payload) <> 'object' THEN
                RETURN NULL;
            END IF;

            IF (v_payload -> 'parameters') IS NOT NULL
               AND pg_catalog.json_typeof(v_payload -> 'parameters') = 'object' THEN
                v_flag := (v_payload -> 'parameters') ->> 'enable_native_perspective_discovery';
            END IF;

            IF v_flag IS NULL THEN
                v_flag := v_payload ->> 'enable_native_perspective_discovery';
            END IF;

            RETURN v_flag;
        END;
        $$
    """)
    op.execute("ALTER FUNCTION public.get_outbox_native_discovery_flag(uuid) OWNER TO storm_schema_owner")
    op.execute("REVOKE ALL ON FUNCTION public.get_outbox_native_discovery_flag(uuid) FROM PUBLIC, storm_app")
    op.execute("GRANT EXECUTE ON FUNCTION public.get_outbox_native_discovery_flag(uuid) TO storm_dispatcher")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("DROP FUNCTION IF EXISTS public.get_outbox_native_discovery_flag(uuid)")
    op.execute("REVOKE SELECT (aggregate_type, event_type) ON public.outbox_events FROM storm_dispatcher")
