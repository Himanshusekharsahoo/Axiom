"""Fix negative-delta per-user research admission counter adjustments."""

from typing import Sequence, Union

from alembic import op


revision: str = "0048_fix_research_admission_counter_adjustment"
down_revision: Union[str, None] = "0047_expired_dispatch_recovery_integrity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FUNCTION = "private_security.adjust_research_admission_counts(uuid,integer,integer)"


def _install_adjustment_function(definition: str) -> None:
    op.execute(definition)
    op.execute(f"ALTER FUNCTION {_FUNCTION} OWNER TO storm_schema_owner")
    op.execute(
        f"REVOKE ALL ON FUNCTION {_FUNCTION} "
        "FROM PUBLIC, storm_app, storm_worker, storm_dispatcher"
    )


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    _install_adjustment_function(r"""
        CREATE OR REPLACE FUNCTION private_security.adjust_research_admission_counts(
            p_user_id uuid,
            p_queued_delta integer,
            p_executing_delta integer
        ) RETURNS void
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        DECLARE
            user_row_count integer;
        BEGIN
            IF p_queued_delta = 0 AND p_executing_delta = 0 THEN
                RETURN;
            END IF;

            UPDATE private_security.research_admission_global
               SET queued_count = queued_count + p_queued_delta,
                   executing_count = executing_count + p_executing_delta
             WHERE singleton = true;

            IF p_user_id IS NOT NULL THEN
                UPDATE private_security.research_admission_users
                   SET queued_count = queued_count + p_queued_delta,
                       executing_count = executing_count + p_executing_delta
                 WHERE user_id = p_user_id;
                GET DIAGNOSTICS user_row_count = ROW_COUNT;

                IF user_row_count = 0 THEN
                    -- A new row is valid only for a non-negative initial
                    -- contribution. CHECK constraints reject genuine underflow.
                    INSERT INTO private_security.research_admission_users (
                        user_id, queued_count, executing_count
                    ) VALUES (
                        p_user_id, p_queued_delta, p_executing_delta
                    );
                END IF;

                DELETE FROM private_security.research_admission_users
                 WHERE user_id = p_user_id
                   AND queued_count = 0
                   AND executing_count = 0;
            END IF;
        END;
        $function$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Restore the exact pre-0048 adjustment implementation. This reinstates
    # the negative-delta UPSERT defect; downgrade is not a functional repair.
    _install_adjustment_function(r"""
        CREATE OR REPLACE FUNCTION private_security.adjust_research_admission_counts(
            p_user_id uuid, p_queued_delta integer, p_executing_delta integer
        ) RETURNS void LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, private_security, pg_temp
        AS $function$
        BEGIN
            IF p_queued_delta = 0 AND p_executing_delta = 0 THEN RETURN; END IF;
            UPDATE private_security.research_admission_global
               SET queued_count = queued_count + p_queued_delta,
                   executing_count = executing_count + p_executing_delta
             WHERE singleton = true;
            IF p_user_id IS NOT NULL THEN
                INSERT INTO private_security.research_admission_users(user_id, queued_count, executing_count)
                VALUES (p_user_id, p_queued_delta, p_executing_delta)
                ON CONFLICT (user_id) DO UPDATE
                    SET queued_count = private_security.research_admission_users.queued_count + EXCLUDED.queued_count,
                        executing_count = private_security.research_admission_users.executing_count + EXCLUDED.executing_count;
                DELETE FROM private_security.research_admission_users
                 WHERE user_id = p_user_id AND queued_count = 0 AND executing_count = 0;
            END IF;
        END
        $function$
    """)
