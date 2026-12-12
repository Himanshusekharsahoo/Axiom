"""Add account token versions and logical-session head integrity."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0032_password_and_session_management"
down_revision: Union[str, None] = "0031_dispatcher_recovery_activity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.add_column(
        "users",
        sa.Column("token_version", sa.Integer(), server_default="1", nullable=False),
        schema="public",
    )
    op.create_check_constraint(
        "ck_users_token_version_positive", "users", "token_version > 0", schema="public"
    )
    op.create_index(
        "ix_refresh_token_user_family", "refresh_token_records", ["user_id", "family_id"], schema="public"
    )
    op.execute("""
        DO $$
        DECLARE conflict_row record;
        BEGIN
            SELECT user_id, family_id, count(*) AS head_count
              INTO conflict_row
              FROM public.refresh_token_records
             WHERE is_revoked = false AND rotated_at IS NULL
             GROUP BY user_id, family_id
            HAVING count(*) > 1
             LIMIT 1;
            IF FOUND THEN
                RAISE EXCEPTION 'Cannot add active session-head constraint: user %, family % has % unrotated non-revoked records; review this family before retrying migration',
                    conflict_row.user_id, conflict_row.family_id, conflict_row.head_count;
            END IF;
        END $$;
    """)
    op.create_index(
        "uq_refresh_token_active_family_head",
        "refresh_token_records",
        ["user_id", "family_id"],
        unique=True,
        schema="public",
        postgresql_where=sa.text("is_revoked = false AND rotated_at IS NULL"),
    )


def downgrade() -> None:
    raise RuntimeError(
        "Downgrade is intentionally blocked: removing account token versions and session-head "
        "integrity would weaken session revocation guarantees. Coordinate an explicit auth rollback first."
    )
