"""Harden Outbox and Dispatcher Row-Level Security policies.

Revision ID: 0002_harden_outbox_and_dispatcher_rls
Revises: 0001_initial_schema_and_rls
Create Date: 2026-11-08 20:55:00.000000

"""
from typing import Sequence, Union
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002_harden_outbox_and_dispatcher_rls"
down_revision: Union[str, None] = "0001_initial_schema_and_rls"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Allow internal outbox dispatcher to select and update pending events across workspaces
        # without requiring superuser or BYPASSRLS privileges.
        op.execute("DROP POLICY IF EXISTS outbox_events_isolation_policy ON outbox_events;")
        op.execute(
            """
            CREATE POLICY outbox_events_isolation_policy ON outbox_events
            USING (
                workspace_id = current_setting('app.current_workspace_id', true)::uuid
                OR current_setting('app.is_internal_dispatcher', true) = 'true'
            )
            WITH CHECK (
                workspace_id = current_setting('app.current_workspace_id', true)::uuid
                OR current_setting('app.is_internal_dispatcher', true) = 'true'
            );
            """
        )

        # Allow internal recovery service to identify and fail orphaned jobs across workspaces
        op.execute("DROP POLICY IF EXISTS research_jobs_isolation_policy ON research_jobs;")
        op.execute(
            """
            CREATE POLICY research_jobs_isolation_policy ON research_jobs
            USING (
                workspace_id = current_setting('app.current_workspace_id', true)::uuid
                OR current_setting('app.is_internal_dispatcher', true) = 'true'
            )
            WITH CHECK (
                workspace_id = current_setting('app.current_workspace_id', true)::uuid
                OR current_setting('app.is_internal_dispatcher', true) = 'true'
            );
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS research_jobs_isolation_policy ON research_jobs;")
        op.execute(
            """
            CREATE POLICY research_jobs_isolation_policy ON research_jobs
            USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid)
            WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true)::uuid);
            """
        )
        op.execute("DROP POLICY IF EXISTS outbox_events_isolation_policy ON outbox_events;")
        op.execute(
            """
            CREATE POLICY outbox_events_isolation_policy ON outbox_events
            USING (workspace_id = current_setting('app.current_workspace_id', true)::uuid)
            WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true)::uuid);
            """
        )
