"""Add user_identities table and allow passwordless OAuth users.

Revision ID: 0011_add_oauth_identities
Revises: 0010_outbox_dispatcher_select_permissions
Create Date: 2026-11-25 23:55:00.000000

Implements:
1. Makes public.users.hashed_password nullable to support Google OIDC users without a local password.
2. Creates public.user_identities mapping external OIDC subjects (provider, provider_subject)
   to individual AXIOM user accounts with strict uniqueness constraints.
3. Preserves PostgreSQL ownership and least-privilege permissions (owned by storm_schema_owner,
   DML granted to storm_app, revoked from PUBLIC and storm_dispatcher).
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0011_add_oauth_identities"
down_revision: Union[str, None] = "0010_outbox_dispatcher_select_permissions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "hashed_password",
            existing_type=sa.String(length=255),
            nullable=True,
        )

    op.create_table(
        "user_identities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("provider_subject", sa.String(length=255), nullable=False),
        sa.Column("provider_email", sa.String(length=255), nullable=True),
        sa.Column("email_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_subject", name="uq_user_identities_provider_subject"),
        sa.UniqueConstraint("user_id", "provider", name="uq_user_identities_user_provider"),
    )
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"])

    if is_postgres:
        op.execute("ALTER TABLE public.user_identities OWNER TO storm_schema_owner")
        op.execute("REVOKE ALL ON public.user_identities FROM PUBLIC, storm_app, storm_dispatcher")
        op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.user_identities TO storm_app")


def downgrade() -> None:
    bind = op.get_bind()
    passwordless_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM users WHERE hashed_password IS NULL")
    ).scalar_one()
    if passwordless_count > 0:
        raise RuntimeError(
            "Cannot downgrade 0011_add_oauth_identities while users with NULL hashed_password exist."
        )

    op.drop_index("ix_user_identities_user_id", table_name="user_identities")
    op.drop_table("user_identities")

    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "hashed_password",
            existing_type=sa.String(length=255),
            nullable=False,
        )
