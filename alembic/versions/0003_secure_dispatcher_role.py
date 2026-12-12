"""Use a dedicated database identity for cross-workspace dispatch operations.

Revision ID: 0003_secure_dispatcher_role
Revises: 0002_harden_outbox_and_dispatcher_rls
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0003_secure_dispatcher_role"
down_revision: Union[str, None] = "0002_harden_outbox_and_dispatcher_rls"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TENANT_TABLES = (
    "workspaces", "workspace_members", "projects", "research_jobs", "outbox_events",
    "citations", "research_artifacts", "documents", "document_chunks", "usage_records",
)
TABLES = (
    "organizations", "organization_members", "users", "refresh_token_records",
    *TENANT_TABLES, "research_sessions", "audit_logs",
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # This migration must run as a database administrator; runtime credentials must not own RLS tables.
    op.execute("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'storm_schema_owner') THEN CREATE ROLE storm_schema_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT; END IF; END $$")
    op.execute("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'storm_dispatcher') THEN CREATE ROLE storm_dispatcher LOGIN PASSWORD 'storm_dispatcher_dev_password_only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT; END IF; END $$")
    op.execute("ALTER ROLE storm_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT")
    op.execute("ALTER ROLE storm_dispatcher LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT")
    op.execute("ALTER ROLE storm_schema_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT")
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_auth_members m WHERE m.member IN (SELECT oid FROM pg_roles WHERE rolname IN ('storm_app', 'storm_dispatcher')) OR m.roleid IN (SELECT oid FROM pg_roles WHERE rolname IN ('storm_app', 'storm_dispatcher'))) THEN RAISE EXCEPTION 'Runtime roles have role memberships; remove or review them before migration'; END IF; END $$")
    op.execute("GRANT CONNECT ON DATABASE storm_ai TO storm_app, storm_dispatcher")
    op.execute("GRANT USAGE ON SCHEMA public TO storm_app, storm_dispatcher")
    op.execute("GRANT USAGE, CREATE ON SCHEMA public TO storm_schema_owner")
    op.execute("REVOKE CREATE ON SCHEMA public FROM storm_app, storm_dispatcher, PUBLIC")
    op.execute("ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON TABLES FROM storm_app")
    op.execute("ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON SEQUENCES FROM storm_app")
    op.execute("ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO storm_app")
    op.execute("ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO storm_app")

    for table in TABLES:
        op.execute(f"ALTER TABLE public.{table} OWNER TO storm_schema_owner")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC, storm_app, storm_dispatcher")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO storm_app")

    op.execute("GRANT SELECT ON public.outbox_events TO storm_dispatcher")
    op.execute("GRANT UPDATE (status, retry_count, last_error, published_at, updated_at) ON public.outbox_events TO storm_dispatcher")
    op.execute("GRANT SELECT (id, workspace_id, status, heartbeat_at, updated_at), UPDATE (status, completed_at, error_message, updated_at) ON public.research_jobs TO storm_dispatcher")
    op.execute("REVOKE ALL ON public.outbox_events, public.research_jobs FROM PUBLIC")

    for table in ("outbox_events", "research_jobs"):
        op.execute(f"DROP POLICY IF EXISTS {table}_isolation_policy ON public.{table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_dispatcher_policy ON public.{table}")
        op.execute(
            f"CREATE POLICY {table}_isolation_policy ON public.{table} TO storm_app "
            "USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid) "
            "WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true)::uuid)"
        )
    op.execute(
        "CREATE POLICY outbox_events_dispatcher_policy ON public.outbox_events TO storm_dispatcher "
        "USING (status IN ('pending', 'processing')) "
        "WITH CHECK (status IN ('pending', 'processing', 'published', 'failed'))"
    )
    op.execute(
        "CREATE POLICY research_jobs_dispatcher_policy ON public.research_jobs TO storm_dispatcher "
        "USING (status IN ('running', 'dispatching')) WITH CHECK (status = 'failed')"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP POLICY IF EXISTS research_jobs_dispatcher_policy ON public.research_jobs")
    op.execute("DROP POLICY IF EXISTS outbox_events_dispatcher_policy ON public.outbox_events")
    op.execute("DROP POLICY IF EXISTS research_jobs_isolation_policy ON public.research_jobs")
    op.execute("CREATE POLICY research_jobs_isolation_policy ON public.research_jobs USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid OR current_setting('app.is_internal_dispatcher', true) = 'true') WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true)::uuid OR current_setting('app.is_internal_dispatcher', true) = 'true')")
    op.execute("DROP POLICY IF EXISTS outbox_events_isolation_policy ON public.outbox_events")
    op.execute("CREATE POLICY outbox_events_isolation_policy ON public.outbox_events USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid OR current_setting('app.is_internal_dispatcher', true) = 'true') WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true)::uuid OR current_setting('app.is_internal_dispatcher', true) = 'true')")
    for table in TABLES:
        op.execute(f"ALTER TABLE public.{table} OWNER TO storm_app")
    op.execute("GRANT USAGE, CREATE ON SCHEMA public TO storm_app")
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM storm_dispatcher")
    op.execute("REVOKE ALL ON DATABASE storm_ai FROM storm_dispatcher")
    op.execute("REVOKE ALL ON SCHEMA public FROM storm_dispatcher, storm_schema_owner")
    op.execute("DROP ROLE storm_dispatcher")
    op.execute("DROP ROLE storm_schema_owner")
