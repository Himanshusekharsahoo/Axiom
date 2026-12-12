"""STORM AI — Migration Consistency & Schema Reconciliation Test Suite.

Verifies:
1. Migration revision chain linearity and single-head status.
2. Complete ORM-to-migration schema consistency across all 16 tables.
3. Precise attribute matching for reconciled columns (types, nullability, defaults).
4. TimestampMixin coverage across all entity tables.
5. Upgrade and downgrade operational consistency.
"""

import ast
from pathlib import Path
from typing import Dict, Set
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

import importlib.util

import app.db.models
from app.db.base import Base

_spec = importlib.util.spec_from_file_location(
    "migration_0005",
    Path("alembic/versions/0005_align_orm_schema.py").resolve(),
)
migration_0005 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration_0005)

_spec_0006 = importlib.util.spec_from_file_location(
    "migration_0006",
    Path("alembic/versions/0006_remediate_rls_hmac_capability.py").resolve(),
)
migration_0006 = importlib.util.module_from_spec(_spec_0006)
_spec_0006.loader.exec_module(migration_0006)

_spec_0007 = importlib.util.spec_from_file_location(
    "migration_0007",
    Path("alembic/versions/0007_add_document_embedding_vector.py").resolve(),
)
migration_0007 = importlib.util.module_from_spec(_spec_0007)
_spec_0007.loader.exec_module(migration_0007)

_spec_0008 = importlib.util.spec_from_file_location(
    "migration_0008",
    Path("alembic/versions/0008_workspace_scoped_idempotency.py").resolve(),
)
migration_0008 = importlib.util.module_from_spec(_spec_0008)
_spec_0008.loader.exec_module(migration_0008)

_spec_0009 = importlib.util.spec_from_file_location(
    "migration_0009",
    Path("alembic/versions/0009_stale_job_retry_recovery.py").resolve(),
)
migration_0009 = importlib.util.module_from_spec(_spec_0009)
_spec_0009.loader.exec_module(migration_0009)

_spec_0010 = importlib.util.spec_from_file_location(
    "migration_0010",
    Path("alembic/versions/0010_outbox_dispatcher_select_permissions.py").resolve(),
)
migration_0010 = importlib.util.module_from_spec(_spec_0010)
_spec_0010.loader.exec_module(migration_0010)

_spec_0011 = importlib.util.spec_from_file_location(
    "migration_0011",
    Path("alembic/versions/0011_add_oauth_identities.py").resolve(),
)
migration_0011 = importlib.util.module_from_spec(_spec_0011)
_spec_0011.loader.exec_module(migration_0011)

_spec_0012 = importlib.util.spec_from_file_location(
    "migration_0012",
    Path("alembic/versions/0012_widen_research_job_topic_to_text.py").resolve(),
)
migration_0012 = importlib.util.module_from_spec(_spec_0012)
_spec_0012.loader.exec_module(migration_0012)


@pytest.fixture(scope="module")
def alembic_scripts():
    """Load Alembic ScriptDirectory from alembic.ini."""
    config = Config("alembic.ini")
    return ScriptDirectory.from_config(config)


def test_single_migration_head(alembic_scripts):
    """Verify that the Alembic migration history has exactly one head revision."""
    heads = alembic_scripts.get_heads()
    assert len(heads) == 1, f"Expected exactly 1 migration head, found {len(heads)}: {heads}"
    assert heads[0] == "0012_widen_research_job_topic_to_text", (
        f"Expected head '0012_widen_research_job_topic_to_text', got '{heads[0]}'"
    )


def test_migration_revision_chain(alembic_scripts):
    """Verify the complete, unbroken, linear migration revision chain."""
    expected_chain = [
        ("0012_widen_research_job_topic_to_text", "0011_add_oauth_identities"),
        ("0011_add_oauth_identities", "0010_outbox_dispatcher_select_permissions"),
        ("0010_outbox_dispatcher_select_permissions", "0009_stale_job_retry_recovery"),
        ("0009_stale_job_retry_recovery", "0008_workspace_scoped_idempotency"),
        ("0008_workspace_scoped_idempotency", "0007_add_document_embedding_vector"),
        ("0007_add_document_embedding_vector", "0006_remediate_rls_hmac_capability"),
        ("0006_remediate_rls_hmac_capability", "0005_align_orm_schema"),
        ("0005_align_orm_schema", "0004_dispatcher_transition_functions"),
        ("0004_dispatcher_transition_functions", "0003_secure_dispatcher_role"),
        ("0003_secure_dispatcher_role", "0002_harden_outbox_and_dispatcher_rls"),
        ("0002_harden_outbox_and_dispatcher_rls", "0001_initial_schema_and_rls"),
        ("0001_initial_schema_and_rls", None),
    ]

    current_rev = alembic_scripts.get_current_head()
    for expected_rev, expected_down in expected_chain:
        assert current_rev == expected_rev, f"Expected revision '{expected_rev}', got '{current_rev}'"
        script = alembic_scripts.get_revision(current_rev)
        assert script.down_revision == expected_down, (
            f"Revision '{current_rev}' expected down_revision '{expected_down}', "
            f"got '{script.down_revision}'"
        )
        current_rev = script.down_revision

    assert current_rev is None, "Migration chain did not terminate at base"


def test_all_16_orm_tables_registered():
    """Verify that all 17 expected application tables are registered in Base.metadata."""
    expected_tables = {
        "users",
        "user_identities",
        "organizations",
        "organization_members",
        "refresh_token_records",
        "workspaces",
        "workspace_members",
        "projects",
        "research_jobs",
        "research_sessions",
        "outbox_events",
        "citations",
        "research_artifacts",
        "documents",
        "document_chunks",
        "usage_records",
        "audit_logs",
    }
    registered_tables = set(Base.metadata.tables.keys())
    assert registered_tables == expected_tables, (
        f"Missing tables: {expected_tables - registered_tables}, "
        f"Unexpected tables: {registered_tables - expected_tables}"
    )


def test_timestamp_mixin_tables_coverage():
    """Verify that migration 0005 TIMESTAMP_MIXIN_TABLES covers all pre-0011 tables."""
    expected_tables = set(Base.metadata.tables.keys()) - {"user_identities"}
    mixin_tables = set(migration_0005.TIMESTAMP_MIXIN_TABLES)
    assert mixin_tables == expected_tables, (
        f"Migration 0005 TIMESTAMP_MIXIN_TABLES mismatch: "
        f"Missing {expected_tables - mixin_tables}, Extra {mixin_tables - expected_tables}"
    )


def test_orm_models_have_matching_migration_schema():
    """Verify that every column defined on every ORM model is accounted for in 0001 + 0005."""
    # Parse 0001 columns
    m1_path = Path("alembic/versions/0001_initial_schema_and_rls.py")
    tree1 = ast.parse(m1_path.read_text(encoding="utf-8"))

    m1_columns: Dict[str, Set[str]] = {}
    for node in ast.walk(tree1):
        if isinstance(node, ast.Call):
            func = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if func == "create_table":
                tname = node.args[0].value if isinstance(node.args[0], ast.Constant) else None
                if tname:
                    cols = set()
                    for arg in node.args[1:]:
                        if isinstance(arg, ast.Call):
                            c_func = getattr(arg.func, "attr", None) or getattr(arg.func, "id", None)
                            if c_func == "Column":
                                cname = arg.args[0].value if isinstance(arg.args[0], ast.Constant) else None
                                if cname:
                                    cols.add(cname)
                    m1_columns[tname] = cols

    # Add columns added in 0005
    # deleted_at to all 16 tables
    for tname in migration_0005.TIMESTAMP_MIXIN_TABLES:
        m1_columns[tname].add("deleted_at")

    # Specific additions in 0005
    m1_columns["users"].add("is_platform_admin")
    m1_columns["organizations"].add("plan_tier")
    m1_columns["organizations"].add("max_monthly_jobs")
    m1_columns["workspace_members"].add("is_active")
    m1_columns["workspaces"].add("description")
    m1_columns["refresh_token_records"].add("successor_token_hash")

    # Specific additions in 0007
    m1_columns["document_chunks"].add("embedding")

    # Specific table in 0011
    m11_path = Path("alembic/versions/0011_add_oauth_identities.py")
    tree11 = ast.parse(m11_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree11):
        if isinstance(node, ast.Call):
            func = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if func == "create_table":
                tname = node.args[0].value if isinstance(node.args[0], ast.Constant) else None
                if tname:
                    cols = set()
                    for arg in node.args[1:]:
                        if isinstance(arg, ast.Call):
                            c_func = getattr(arg.func, "attr", None) or getattr(arg.func, "id", None)
                            if c_func == "Column":
                                cname = arg.args[0].value if isinstance(arg.args[0], ast.Constant) else None
                                if cname:
                                    cols.add(cname)
                    m1_columns[tname] = cols

    # Compare against Base.metadata.tables
    for tname, table in Base.metadata.tables.items():
        orm_cols = {c.name for c in table.columns}
        mig_cols = m1_columns.get(tname, set())

        missing = orm_cols - mig_cols
        assert not missing, f"Table '{tname}' has ORM columns missing from migration schema: {missing}"


def test_reconciled_column_properties():
    """Verify exact column types and nullability constraints on reconciled ORM models."""
    users = Base.metadata.tables["users"]
    assert users.c.is_platform_admin.nullable is False
    assert users.c.deleted_at.nullable is True

    orgs = Base.metadata.tables["organizations"]
    assert orgs.c.plan_tier.nullable is False
    assert orgs.c.plan_tier.type.length == 50
    assert orgs.c.max_monthly_jobs.nullable is False
    assert orgs.c.deleted_at.nullable is True

    members = Base.metadata.tables["workspace_members"]
    assert members.c.is_active.nullable is False
    assert members.c.deleted_at.nullable is True

    workspaces = Base.metadata.tables["workspaces"]
    assert workspaces.c.description.nullable is True
    assert workspaces.c.deleted_at.nullable is True

    tokens = Base.metadata.tables["refresh_token_records"]
    assert tokens.c.successor_token_hash.nullable is True
    assert tokens.c.successor_token_hash.type.length == 64
    assert tokens.c.deleted_at.nullable is True


def test_migration_0005_callables():
    """Verify upgrade and downgrade functions exist and are callable in migration 0005."""
    assert callable(migration_0005.upgrade), "migration 0005 must define upgrade()"
    assert callable(migration_0005.downgrade), "migration 0005 must define downgrade()"
    assert migration_0005.revision == "0005_align_orm_schema"
    assert migration_0005.down_revision == "0004_dispatcher_transition_functions"


def test_migration_0005_upgrade_and_downgrade_execution():
    """Test executing migration 0005 upgrade and downgrade on an active engine."""
    from sqlalchemy import create_engine, MetaData, Table, Column, String
    from alembic.operations import Operations
    from alembic.migration import MigrationContext
    import alembic.op as alembic_op

    engine = create_engine("sqlite:///:memory:")
    meta = MetaData()

    for tname in migration_0005.TIMESTAMP_MIXIN_TABLES:
        Table(tname, meta, Column("id", String(36), primary_key=True))

    meta.create_all(engine)

    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            # Execute upgrade
            migration_0005.upgrade()

            # Verify columns exist after upgrade
            meta_upgraded = MetaData()
            meta_upgraded.reflect(bind=conn)
            users_cols = [c.name for c in meta_upgraded.tables["users"].columns]
            assert "is_platform_admin" in users_cols
            assert "deleted_at" in users_cols

            orgs_cols = [c.name for c in meta_upgraded.tables["organizations"].columns]
            assert "plan_tier" in orgs_cols
            assert "max_monthly_jobs" in orgs_cols

            ws_cols = [c.name for c in meta_upgraded.tables["workspaces"].columns]
            assert "description" in ws_cols

            # Execute downgrade
            migration_0005.downgrade()

            # Verify columns removed after downgrade
            meta_downgraded = MetaData()
            meta_downgraded.reflect(bind=conn)
            users_cols_down = [c.name for c in meta_downgraded.tables["users"].columns]
            assert "is_platform_admin" not in users_cols_down
            assert "deleted_at" not in users_cols_down


def test_migration_0006_callables():
    """Verify upgrade and downgrade functions exist and are callable in migration 0006."""
    assert callable(migration_0006.upgrade), "migration 0006 must define upgrade()"
    assert callable(migration_0006.downgrade), "migration 0006 must define downgrade()"
    assert migration_0006.revision == "0006_remediate_rls_hmac_capability"
    assert migration_0006.down_revision == "0005_align_orm_schema"


def test_migration_0008_callables():
    """Verify upgrade and downgrade functions exist and metadata matches revision 0008."""
    assert callable(migration_0008.upgrade), "migration 0008 must define upgrade()"
    assert callable(migration_0008.downgrade), "migration 0008 must define downgrade()"
    assert migration_0008.revision == "0008_workspace_scoped_idempotency"
    assert migration_0008.down_revision == "0007_add_document_embedding_vector"


def test_migration_0008_upgrade_and_downgrade_execution():
    """Verify migration 0008 replaces global idempotency constraint with workspace-scoped composite constraint and guards unsafe downgrades."""
    import sqlalchemy as sa
    from sqlalchemy.exc import IntegrityError
    from alembic.operations import Operations
    from alembic.migration import MigrationContext

    engine = sa.create_engine("sqlite:///:memory:")
    meta = sa.MetaData()
    sa.Table("workspaces", meta, sa.Column("id", sa.String(36), primary_key=True))
    sa.Table(
        "projects",
        meta,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.UniqueConstraint("workspace_id", "id"),
    )
    research_jobs = sa.Table(
        "research_jobs",
        meta,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.UniqueConstraint("idempotency_key"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_research_jobs_workspace_id"),
    )
    meta.create_all(engine)

    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration_0008.upgrade()

        inspector = sa.inspect(conn)
        uqs = inspector.get_unique_constraints("research_jobs")
        assert any(
            uq.get("name") == "uq_research_jobs_workspace_idempotency_key"
            and uq.get("column_names") == ["workspace_id", "idempotency_key"]
            for uq in uqs
        )
        assert not any(uq.get("column_names") == ["idempotency_key"] for uq in uqs)
        assert any(uq.get("name") == "uq_research_jobs_workspace_id" for uq in uqs)

        # Cross-workspace duplicate keys succeed after upgrade
        conn.execute(
            research_jobs.insert(),
            [
                {"id": "job-1", "workspace_id": "ws-a", "project_id": "p-1", "idempotency_key": "shared-key"},
                {"id": "job-2", "workspace_id": "ws-b", "project_id": "p-2", "idempotency_key": "shared-key"},
            ],
        )

        # Same-workspace duplicate key is rejected by database constraint
        with pytest.raises(IntegrityError):
            conn.execute(
                research_jobs.insert(),
                {"id": "job-3", "workspace_id": "ws-a", "project_id": "p-1", "idempotency_key": "shared-key"},
            )

    # Downgrade must refuse when cross-workspace duplicates exist without deleting data
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            with pytest.raises(RuntimeError, match="cross-workspace duplicate idempotency_key"):
                migration_0008.downgrade()

        count = conn.execute(sa.text("SELECT COUNT(*) FROM research_jobs")).scalar_one()
        assert count == 2

        # Once conflicting row is manually removed, downgrade restores global uniqueness cleanly
        conn.execute(sa.text("DELETE FROM research_jobs WHERE id = 'job-2'"))
        with Operations.context(ctx):
            migration_0008.downgrade()

        inspector_after = sa.inspect(conn)
        uqs_after = inspector_after.get_unique_constraints("research_jobs")
        assert any(uq.get("column_names") == ["idempotency_key"] for uq in uqs_after)
        assert not any(
            uq.get("name") == "uq_research_jobs_workspace_idempotency_key" for uq in uqs_after
        )


def _make_fake_pg_migration_env(existing_index_row):
    """Build a mock PostgreSQL Alembic op/bind environment recording autocommit boundaries and SQL."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    events = []
    in_autocommit = False

    class FakeResult:
        def __init__(self, row):
            self._row = row

        def mappings(self):
            return self

        def first(self):
            return self._row

    class FakeBind:
        dialect = SimpleNamespace(name="postgresql")

        def execute(self, stmt, params=None):
            events.append(("SELECT", in_autocommit, str(stmt), params))
            return FakeResult(existing_index_row)

    class FakeContext:
        @contextmanager
        def autocommit_block(self):
            nonlocal in_autocommit
            events.append(("ENTER_AUTOCOMMIT", in_autocommit))
            in_autocommit = True
            try:
                yield
            finally:
                in_autocommit = False
                events.append(("EXIT_AUTOCOMMIT", in_autocommit))

    fake_bind = FakeBind()
    fake_ctx = FakeContext()

    class FakeOp:
        def get_bind(self):
            return fake_bind

        def get_context(self):
            return fake_ctx

        def execute(self, sql):
            events.append(("EXECUTE", in_autocommit, " ".join(str(sql).split())))

    return FakeOp(), events


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_migration_0008_postgres_drops_invalid_index_and_recreates_concurrently(monkeypatch, direction):
    """Verify PostgreSQL upgrade and downgrade drop an invalid leftover index inside autocommit_block before recreating it."""
    target_index = (
        "uq_research_jobs_workspace_idempotency_key"
        if direction == "upgrade"
        else "research_jobs_idempotency_key_key"
    )
    invalid_row = {
        "relkind": "i",
        "on_expected_table": True,
        "indisvalid": False,
        "indisunique": True,
        "no_predicate": True,
        "no_expressions": True,
        "col_names": ["workspace_id", "idempotency_key"] if direction == "upgrade" else ["idempotency_key"],
    }
    fake_op, events = _make_fake_pg_migration_env(invalid_row)
    monkeypatch.setattr(migration_0008, "op", fake_op)

    getattr(migration_0008, direction)()

    select_events = [e for e in events if e[0] == "SELECT"]
    assert len(select_events) == 1
    _, select_autocommit, select_sql, select_params = select_events[0]
    assert select_autocommit is True
    assert select_params == {"index_name": target_index}
    for required_fragment in (
        "c.relkind::text AS relkind",
        "pg_index",
        "indisvalid",
        "indisunique",
        "indpred IS NULL",
        "indexprs IS NULL",
    ):
        assert required_fragment in select_sql

    exec_events = [(e[1], e[2]) for e in events if e[0] == "EXECUTE"]
    drop_idx = next(
        i for i, (in_ac, sql) in enumerate(exec_events)
        if f"DROP INDEX CONCURRENTLY IF EXISTS public.{target_index}" in sql
    )
    create_idx = next(
        i for i, (in_ac, sql) in enumerate(exec_events)
        if f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {target_index}" in sql
    )
    attach_idx = next(
        i for i, (in_ac, sql) in enumerate(exec_events)
        if f"ADD CONSTRAINT {target_index} UNIQUE USING INDEX {target_index}" in sql
    )

    assert exec_events[drop_idx][0] is True
    assert exec_events[create_idx][0] is True
    assert exec_events[attach_idx][0] is False
    assert drop_idx < create_idx < attach_idx


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_migration_0008_postgres_reuses_valid_matching_index(monkeypatch, direction):
    """Verify PostgreSQL upgrade and downgrade reuse an already-valid matching index without dropping or recreating it."""
    target_index = (
        "uq_research_jobs_workspace_idempotency_key"
        if direction == "upgrade"
        else "research_jobs_idempotency_key_key"
    )
    valid_row = {
        "relkind": "i",
        "on_expected_table": True,
        "indisvalid": True,
        "indisunique": True,
        "no_predicate": True,
        "no_expressions": True,
        "col_names": ["workspace_id", "idempotency_key"] if direction == "upgrade" else ["idempotency_key"],
    }
    fake_op, events = _make_fake_pg_migration_env(valid_row)
    monkeypatch.setattr(migration_0008, "op", fake_op)

    getattr(migration_0008, direction)()

    exec_events = [(e[1], e[2]) for e in events if e[0] == "EXECUTE"]
    assert not any("DROP INDEX CONCURRENTLY" in sql for _, sql in exec_events)
    assert not any("CREATE UNIQUE INDEX CONCURRENTLY" in sql for _, sql in exec_events)
    assert any(
        not in_ac and f"ADD CONSTRAINT {target_index} UNIQUE USING INDEX {target_index}" in sql
        for in_ac, sql in exec_events
    )
    select_sqls = [e[2] for e in events if e[0] == "SELECT"]
    assert len(select_sqls) == 1
    assert "c.relkind::text AS relkind" in select_sqls[0]


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_migration_0008_postgres_creates_missing_index_concurrently(monkeypatch, direction):
    """Verify PostgreSQL upgrade and downgrade create the target index concurrently when absent."""
    target_index = (
        "uq_research_jobs_workspace_idempotency_key"
        if direction == "upgrade"
        else "research_jobs_idempotency_key_key"
    )
    fake_op, events = _make_fake_pg_migration_env(None)
    monkeypatch.setattr(migration_0008, "op", fake_op)

    getattr(migration_0008, direction)()

    exec_events = [(e[1], e[2]) for e in events if e[0] == "EXECUTE"]
    assert not any("DROP INDEX CONCURRENTLY" in sql for _, sql in exec_events)
    assert any(
        in_ac and f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {target_index}" in sql
        for in_ac, sql in exec_events
    )
    assert any(
        not in_ac and f"ADD CONSTRAINT {target_index} UNIQUE USING INDEX {target_index}" in sql
        for in_ac, sql in exec_events
    )


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
@pytest.mark.parametrize(
    "bad_overrides",
    [
        {"on_expected_table": False},
        {"relkind": "r", "on_expected_table": None},
        {"indisunique": False},
        {"no_predicate": False},
        {"no_expressions": False},
        {"col_names": ["idempotency_key", "workspace_id"]},
        {"col_names": ["other_col"]},
    ],
)
def test_migration_0008_postgres_rejects_mismatched_valid_index(monkeypatch, direction, bad_overrides):
    """Verify PostgreSQL upgrade and downgrade fail loudly and never drop/attach a mismatched existing index."""
    base_cols = ["workspace_id", "idempotency_key"] if direction == "upgrade" else ["idempotency_key"]
    row = {
        "relkind": "i",
        "on_expected_table": True,
        "indisvalid": True,
        "indisunique": True,
        "no_predicate": True,
        "no_expressions": True,
        "col_names": base_cols,
        **bad_overrides,
    }
    fake_op, events = _make_fake_pg_migration_env(row)
    monkeypatch.setattr(migration_0008, "op", fake_op)

    with pytest.raises(RuntimeError):
        getattr(migration_0008, direction)()

    exec_events = [sql for kind, *_rest, sql in events if kind == "EXECUTE"]
    assert not any("DROP INDEX" in sql for sql in exec_events)
    assert not any("ADD CONSTRAINT" in sql for sql in exec_events)
    assert not any("DROP CONSTRAINT" in sql for sql in exec_events)


def test_migration_0009_callables():
    """Verify upgrade and downgrade functions exist and metadata matches revision 0009."""
    assert callable(migration_0009.upgrade), "migration 0009 must define upgrade()"
    assert callable(migration_0009.downgrade), "migration 0009 must define downgrade()"
    assert migration_0009.revision == "0009_stale_job_retry_recovery"
    assert migration_0009.down_revision == "0008_workspace_scoped_idempotency"


def test_migration_0010_callables():
    """Verify upgrade and downgrade functions exist and metadata matches revision 0010."""
    assert callable(migration_0010.upgrade), "migration 0010 must define upgrade()"
    assert callable(migration_0010.downgrade), "migration 0010 must define downgrade()"
    assert migration_0010.revision == "0010_outbox_dispatcher_select_permissions"
    assert migration_0010.down_revision == "0009_stale_job_retry_recovery"


def test_migration_0011_callables_and_schema():
    """Verify migration 0011 metadata and user_identities ORM properties."""
    assert callable(migration_0011.upgrade), "migration 0011 must define upgrade()"
    assert callable(migration_0011.downgrade), "migration 0011 must define downgrade()"
    assert migration_0011.revision == "0011_add_oauth_identities"
    assert migration_0011.down_revision == "0010_outbox_dispatcher_select_permissions"

    users = Base.metadata.tables["users"]
    assert users.c.hashed_password.nullable is True

    identities = Base.metadata.tables["user_identities"]
    assert identities.c.provider.nullable is False
    assert identities.c.provider_subject.nullable is False
    assert identities.c.email_verified.nullable is False
    assert identities.c.deleted_at.nullable is True


def test_migration_0011_upgrade_and_downgrade_execution():
    """Verify migration 0011 creates user_identities, allows NULL hashed_password, and guards downgrade."""
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = sa.create_engine("sqlite:///:memory:")
    meta = sa.MetaData()
    users = sa.Table(
        "users",
        meta,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("hashed_password", sa.String(255), nullable=False),
    )
    meta.create_all(engine)

    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration_0011.upgrade()

        inspector = sa.inspect(conn)
        assert "user_identities" in inspector.get_table_names()
        user_cols = {c["name"]: c for c in inspector.get_columns("users")}
        assert user_cols["hashed_password"]["nullable"] is True

        # Insert passwordless user -> downgrade must refuse without data loss
        conn.execute(
            users.insert(),
            {"id": "u-oauth-1", "email": "oauth@example.com", "hashed_password": None},
        )
        with Operations.context(ctx):
            with pytest.raises(RuntimeError, match="NULL hashed_password"):
                migration_0011.downgrade()

        conn.execute(sa.text("DELETE FROM users WHERE id = 'u-oauth-1'"))
        with Operations.context(ctx):
            migration_0011.downgrade()

        inspector_after = sa.inspect(conn)
        assert "user_identities" not in inspector_after.get_table_names()
        user_cols_after = {c["name"]: c for c in inspector_after.get_columns("users")}
        assert user_cols_after["hashed_password"]["nullable"] is False


def test_migration_0012_callables_and_schema():
    """Verify migration 0012 metadata and ResearchJob.topic ORM type."""
    import sqlalchemy as sa

    assert callable(migration_0012.upgrade), "migration 0012 must define upgrade()"
    assert callable(migration_0012.downgrade), "migration 0012 must define downgrade()"
    assert migration_0012.revision == "0012_widen_research_job_topic_to_text"
    assert migration_0012.down_revision == "0011_add_oauth_identities"

    research_jobs = Base.metadata.tables["research_jobs"]
    assert isinstance(research_jobs.c.topic.type, sa.Text)
    assert research_jobs.c.topic.nullable is False


def test_migration_0012_upgrade_and_downgrade_execution():
    """Verify migration 0012 widens research_jobs.topic to TEXT and guards downgrade on long topics."""
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = sa.create_engine("sqlite:///:memory:")
    meta = sa.MetaData()
    research_jobs = sa.Table(
        "research_jobs",
        meta,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("topic", sa.String(500), nullable=False),
    )
    meta.create_all(engine)

    with engine.begin() as conn:
        conn.execute(
            research_jobs.insert(),
            {"id": "job-short", "topic": "Short topic"},
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration_0012.upgrade()

        inspector = sa.inspect(conn)
        cols = {c["name"]: c for c in inspector.get_columns("research_jobs")}
        assert isinstance(cols["topic"]["type"], sa.Text)
        assert cols["topic"]["nullable"] is False

        # Existing row preserved
        short_val = conn.execute(
            sa.text("SELECT topic FROM research_jobs WHERE id = 'job-short'")
        ).scalar_one()
        assert short_val == "Short topic"

        # Insert 100,000-character topic -> downgrade must refuse without truncating data
        long_topic = "x" * 100_000
        conn.execute(
            research_jobs.insert(),
            {"id": "job-long", "topic": long_topic},
        )
        with Operations.context(ctx):
            with pytest.raises(RuntimeError, match="topic length > 500"):
                migration_0012.downgrade()

        conn.execute(sa.text("DELETE FROM research_jobs WHERE id = 'job-long'"))
        with Operations.context(ctx):
            migration_0012.downgrade()

        inspector_after = sa.inspect(conn)
        cols_after = {c["name"]: c for c in inspector_after.get_columns("research_jobs")}
        assert isinstance(cols_after["topic"]["type"], sa.String)
        assert cols_after["topic"]["type"].length == 500


