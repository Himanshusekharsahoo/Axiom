"""Scope research_jobs idempotency_key uniqueness to workspace_id.

Revision ID: 0008_workspace_scoped_idempotency
Revises: 0007_add_document_embedding_vector
Create Date: 2026-11-25 19:30:00.000000

Replaces global UNIQUE(idempotency_key) with composite
UNIQUE(workspace_id, idempotency_key) named
uq_research_jobs_workspace_idempotency_key, establishing the composite
constraint before removing global uniqueness.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0008_workspace_scoped_idempotency"
down_revision: Union[str, None] = "0007_add_document_embedding_vector"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COMPOSITE_UQ_NAME = "uq_research_jobs_workspace_idempotency_key"
LEGACY_GLOBAL_UQ_NAME = "research_jobs_idempotency_key_key"
LEGACY_STANDALONE_INDEX = "ix_research_jobs_idempotency_key"


def _ensure_postgres_unique_index_concurrently(
    index_name: str,
    expected_columns: Sequence[str],
) -> None:
    """Ensure a valid, matching PostgreSQL unique index exists on public.research_jobs.

    Drops an invalid leftover index from an interrupted CONCURRENTLY build,
    reuses an identical valid index, and raises if an existing valid index or
    relation has an unexpected definition.
    """
    cols_list = list(expected_columns)
    cols_sql = ", ".join(cols_list)

    with op.get_context().autocommit_block():
        active_bind = op.get_bind()
        if active_bind is not None:
            inspect_stmt = sa.text(
                """
                SELECT
                    c.relkind::text AS relkind,
                    (i.indrelid = 'public.research_jobs'::regclass) AS on_expected_table,
                    i.indisvalid AS indisvalid,
                    i.indisunique AS indisunique,
                    (i.indpred IS NULL) AS no_predicate,
                    (i.indexprs IS NULL) AS no_expressions,
                    (
                        SELECT array_agg(a.attname ORDER BY ord.pos)
                        FROM unnest(i.indkey) WITH ORDINALITY AS ord(attnum, pos)
                        JOIN pg_attribute a
                          ON a.attrelid = i.indrelid
                         AND a.attnum = ord.attnum
                         AND NOT a.attisdropped
                    ) AS col_names
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                LEFT JOIN pg_index i ON i.indexrelid = c.oid
                WHERE n.nspname = 'public'
                  AND c.relname = :index_name
                """
            )
            existing = (
                active_bind.execute(inspect_stmt, {"index_name": index_name})
                .mappings()
                .first()
            )

            if existing is not None:
                if existing.get("relkind") != "i" or not existing.get("on_expected_table"):
                    raise RuntimeError(
                        f"Existing relation public.{index_name} is not an index on public.research_jobs "
                        f"(relkind={existing.get('relkind')!r}, "
                        f"on_expected_table={existing.get('on_expected_table')!r}); "
                        "refusing to drop or attach it."
                    )

                if not existing.get("indisvalid"):
                    op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS public.{index_name}")
                else:
                    actual_cols = list(existing.get("col_names") or [])
                    if (
                        not existing.get("indisunique")
                        or not existing.get("no_predicate")
                        or not existing.get("no_expressions")
                        or actual_cols != cols_list
                    ):
                        raise RuntimeError(
                            f"Existing valid index public.{index_name} does not match expected "
                            f"unique index on public.research_jobs({cols_sql}): "
                            f"indisunique={existing.get('indisunique')!r}, "
                            f"no_predicate={existing.get('no_predicate')!r}, "
                            f"no_expressions={existing.get('no_expressions')!r}, "
                            f"columns={actual_cols!r}."
                        )
                    return

        op.execute(
            f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {index_name} "
            f"ON public.research_jobs ({cols_sql})"
        )


def _attach_postgres_unique_constraint(constraint_name: str) -> None:
    """Promote an existing PostgreSQL unique index to a named constraint if absent."""
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conrelid = 'public.research_jobs'::regclass
                  AND conname = '{constraint_name}'
            ) THEN
                ALTER TABLE public.research_jobs
                    ADD CONSTRAINT {constraint_name}
                    UNIQUE USING INDEX {constraint_name};
            END IF;
        END $$;
        """
    )


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if is_postgres:
        # Build the composite unique index concurrently (cleaning up any invalid
        # leftover index from an interrupted attempt), then attach it as a named
        # unique constraint before dropping the legacy global unique constraint.
        _ensure_postgres_unique_index_concurrently(
            COMPOSITE_UQ_NAME,
            ("workspace_id", "idempotency_key"),
        )
        _attach_postgres_unique_constraint(COMPOSITE_UQ_NAME)

        # Drop any single-column unique constraint on idempotency_key by catalog inspection
        # rather than hardcoding an assumed autogenerated name.
        op.execute(
            """
            DO $$
            DECLARE
                v_attnum smallint;
                v_conname text;
            BEGIN
                SELECT attnum INTO v_attnum
                FROM pg_attribute
                WHERE attrelid = 'public.research_jobs'::regclass
                  AND attname = 'idempotency_key'
                  AND NOT attisdropped;

                IF v_attnum IS NOT NULL THEN
                    FOR v_conname IN
                        SELECT conname
                        FROM pg_constraint
                        WHERE conrelid = 'public.research_jobs'::regclass
                          AND contype = 'u'
                          AND conkey = ARRAY[v_attnum]
                    LOOP
                        EXECUTE format('ALTER TABLE public.research_jobs DROP CONSTRAINT %I', v_conname);
                    END LOOP;
                END IF;
            END $$;
            """
        )

        op.execute(f"DROP INDEX IF EXISTS public.{LEGACY_STANDALONE_INDEX}")
        return

    # SQLite / non-PostgreSQL path using batch table alteration
    inspector = sa.inspect(bind)
    existing_uqs = inspector.get_unique_constraints("research_jobs")
    single_col_uqs = [
        uq for uq in existing_uqs if uq.get("column_names") == ["idempotency_key"]
    ]
    existing_indexes = {
        idx.get("name") for idx in inspector.get_indexes("research_jobs")
    }
    has_composite_uq = any(
        uq.get("name") == COMPOSITE_UQ_NAME
        or uq.get("column_names") == ["workspace_id", "idempotency_key"]
        for uq in existing_uqs
    )

    naming_convention = {"uq": "uq_%(table_name)s_%(column_0_name)s"}
    with op.batch_alter_table("research_jobs", naming_convention=naming_convention) as batch_op:
        if not has_composite_uq:
            batch_op.create_unique_constraint(
                COMPOSITE_UQ_NAME,
                ["workspace_id", "idempotency_key"],
            )
        for uq in single_col_uqs:
            uq_name = uq.get("name") or "uq_research_jobs_idempotency_key"
            batch_op.drop_constraint(uq_name, type_="unique")
        if LEGACY_STANDALONE_INDEX in existing_indexes:
            batch_op.drop_index(LEGACY_STANDALONE_INDEX)


def downgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    if is_postgres:
        # Refuse downgrade if cross-workspace duplicate idempotency_key values exist;
        # never delete, merge, or rewrite user data.
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1
                    FROM public.research_jobs
                    GROUP BY idempotency_key
                    HAVING COUNT(*) > 1
                ) THEN
                    RAISE EXCEPTION
                        'Cannot downgrade 0008_workspace_scoped_idempotency: cross-workspace duplicate idempotency_key values exist in public.research_jobs. Resolve or archive conflicting jobs manually before retrying.';
                END IF;
            END $$;
            """
        )

        _ensure_postgres_unique_index_concurrently(
            LEGACY_GLOBAL_UQ_NAME,
            ("idempotency_key",),
        )
        _attach_postgres_unique_constraint(LEGACY_GLOBAL_UQ_NAME)
        op.execute(
            f"ALTER TABLE public.research_jobs DROP CONSTRAINT IF EXISTS {COMPOSITE_UQ_NAME}"
        )
        return

    # Non-PostgreSQL downgrade: refuse if cross-workspace duplicate keys exist
    dup_row = bind.execute(
        sa.text(
            "SELECT idempotency_key FROM research_jobs "
            "GROUP BY idempotency_key HAVING COUNT(*) > 1 LIMIT 1"
        )
    ).first()
    if dup_row is not None:
        raise RuntimeError(
            "Cannot downgrade 0008_workspace_scoped_idempotency: cross-workspace duplicate "
            "idempotency_key values exist in research_jobs. Resolve conflicting jobs manually "
            "before retrying."
        )

    inspector = sa.inspect(bind)
    existing_uqs = inspector.get_unique_constraints("research_jobs")
    has_global_uq = any(
        uq.get("column_names") == ["idempotency_key"] for uq in existing_uqs
    )
    has_composite_uq = any(
        uq.get("name") == COMPOSITE_UQ_NAME for uq in existing_uqs
    )

    with op.batch_alter_table("research_jobs") as batch_op:
        if not has_global_uq:
            batch_op.create_unique_constraint(
                "research_jobs_idempotency_key_key",
                ["idempotency_key"],
            )
        if has_composite_uq:
            batch_op.drop_constraint(COMPOSITE_UQ_NAME, type_="unique")
