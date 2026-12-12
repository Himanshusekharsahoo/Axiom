"""Harden recovery checkpoint selector SECURITY DEFINER search path.

Revision ID: 0023_harden_recovery_checkpoint_search_path
Revises: 0022_finalize_dispatch_authority_and_artifact_publication

Corrects the fixed search path of public.select_recovery_checkpoint
(uuid, uuid, uuid, text, integer) to explicitly end with pg_temp, matching
the convention used by all other protected SECURITY DEFINER recovery
functions in migrations 0015, 0016, and 0022.

This is an additive forward-only migration: it alters only proconfig on the
existing function. No tables, columns, constraints, ownership, grants, or
function body are changed.

The downgrade is intentionally forward-only and raises rather than silently
restoring the weaker `pg_catalog, public` search path.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0023_harden_recovery_checkpoint_search_path"
down_revision: Union[str, None] = "0022_finalize_dispatch_authority_and_artifact_publication"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        """
        ALTER FUNCTION public.select_recovery_checkpoint(
            uuid,
            uuid,
            uuid,
            text,
            integer
        )
        SET search_path = pg_catalog, public, pg_temp
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    raise RuntimeError(
        "Migration 0023 is forward-only: restoring the weaker "
        "pg_catalog, public search path on the protected "
        "select_recovery_checkpoint function would reintroduce the "
        "search-path hardening gap identified as blocker O-2. "
        "Use a separately reviewed forward migration if adjustment is required."
    )