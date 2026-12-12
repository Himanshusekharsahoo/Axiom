"""Add persistent account-wide user preferences."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0033_user_preferences"
down_revision: Union[str, None] = "0032_password_and_session_management"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.create_table(
        "user_preferences",
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("theme_preference", sa.String(length=16), server_default="system", nullable=False),
        sa.Column("max_search_results", sa.Integer(), server_default="10", nullable=False),
        sa.Column("max_perspective_count", sa.Integer(), server_default="3", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "theme_preference IN ('light', 'dark', 'system')", name="ck_user_preferences_theme"
        ),
        sa.CheckConstraint(
            "max_search_results BETWEEN 3 AND 30", name="ck_user_preferences_search_results"
        ),
        sa.CheckConstraint(
            "max_perspective_count BETWEEN 1 AND 8", name="ck_user_preferences_perspective_count"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["public.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
        schema="public",
    )
    op.execute("ALTER TABLE public.user_preferences OWNER TO storm_schema_owner")
    op.execute(
        "REVOKE ALL PRIVILEGES ON TABLE public.user_preferences "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON TABLE public.user_preferences TO storm_app"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    # Downgrade permanently removes all preferences stored since this migration.
    op.drop_table("user_preferences", schema="public")
