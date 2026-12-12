"""Static source-contract checks for Activity migration security (no PostgreSQL required)."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "alembic" / "versions" / "0030_persistent_workspace_activity.py"


def test_activity_migration_is_additive_and_follows_0029() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision: str = "0030_persistent_workspace_activity"' in source
    assert 'down_revision: Union[str, None] = "0029_atomic_document_permanent_deletion"' in source
    assert 'op.create_table(\n        "activity_events"' in source
    assert "historical" in source.lower()
    assert "INSERT INTO public.activity_events" not in source


def test_activity_migration_has_tenant_rls_and_restricted_writer_contracts() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "FORCE ROW LEVEL SECURITY" in source
    assert "activity_events_app_select_policy" in source
    assert "activity_events_app_insert_policy" in source
    assert "activity_events_worker_insert_policy" in source
    assert "worker_execution_scope()" in source
    assert "storm_dispatcher" in source
    assert "REVOKE ALL PRIVILEGES ON TABLE public.activity_events" in source
    assert "validate_activity_event_insert" in source
    assert "does not belong to the authorized workspace" in source
    assert "storm_worker" in source and "research.report_generated" in source
    assert "jsonb_typeof(NEW.metadata->'previous_name') IS DISTINCT FROM 'string'" in source
    assert "jsonb_typeof(NEW.metadata->'failure_code') IS DISTINCT FROM 'string'" in source


def test_activity_downgrade_refuses_to_erase_existing_history() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "SELECT EXISTS (SELECT 1 FROM public.activity_events)" in source
    assert "Cannot downgrade 0030 while Activity history exists" in source
