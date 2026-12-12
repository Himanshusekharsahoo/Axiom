"""Focused source-contract tests for the dormant document-cleanup A1 foundation."""

from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

from app.core.worker_capability import WorkerExecutionCapabilityClaims
from app.db.models.document_cleanup import DocumentCleanupOperation
from app.services.outbox_dispatcher import OutboxDispatcherService


def _claims(purpose: str, **overrides):
    workspace_id = uuid4()
    base = {
        "v": 1,
        "aud": "storm_worker",
        "purpose": purpose,
        "workspace_id": workspace_id,
        "project_id": uuid4(),
        "job_id": None,
        "document_id": uuid4(),
        "event_id": uuid4(),
        "generation": 1 if purpose == "document_ingest" else None,
        "origin": "document_cleanup" if purpose == "document_cleanup" else "document_ingest",
        "task_id": uuid4(),
        "iat": 1_700_000_000,
        "exp": 1_700_000_300,
        "nonce": "0123456789abcdef",
        "key_id": "test-key",
    }
    base.update(overrides)
    return WorkerExecutionCapabilityClaims.model_validate(base)


def test_cleanup_claim_requires_exact_operation_and_document_scope():
    operation_id = uuid4()
    claims = _claims("document_cleanup", cleanup_operation_id=operation_id)
    assert claims.cleanup_operation_id == operation_id
    assert claims.document_id is not None

    with pytest.raises(ValidationError):
        _claims("document_cleanup")
    with pytest.raises(ValidationError):
        _claims("document_cleanup", cleanup_operation_id=operation_id, job_id=uuid4(), generation=1)
    with pytest.raises(ValidationError):
        _claims("document_cleanup", cleanup_operation_id=operation_id, origin="document_ingest")


def test_existing_research_and_ingestion_claim_shapes_remain_valid():
    research = _claims(
        "research_job",
        origin="initial",
        job_id=uuid4(),
        document_id=None,
        generation=1,
    )
    ingestion = _claims("document_ingest", origin="document_ingest")
    assert research.job_id is not None and research.cleanup_operation_id is None
    assert ingestion.document_id is not None and ingestion.cleanup_operation_id is None
    with pytest.raises(ValidationError):
        _claims("document_ingest", origin="document_cleanup")


def test_cleanup_model_is_independent_of_document_and_project_rows():
    table = DocumentCleanupOperation.__table__
    foreign_keys = [constraint for constraint in table.constraints if isinstance(constraint, ForeignKeyConstraint)]
    targets = {element.target_fullname for constraint in foreign_keys for element in constraint.elements}
    assert "workspaces.id" in targets
    assert "outbox_events.workspace_id" in targets
    assert not any(target.startswith("documents.") or target.startswith("projects.") for target in targets)
    assert any(
        isinstance(c, UniqueConstraint)
        and {"workspace_id", "document_id"}.issubset(c.columns.keys())
        for c in table.constraints
    )


def test_cleanup_model_declares_lifecycle_and_immutable_target_metadata():
    table = DocumentCleanupOperation.__table__
    checks = {constraint.name: str(constraint.sqltext) for constraint in table.constraints if isinstance(constraint, CheckConstraint)}
    assert "ck_document_cleanup_status" in checks
    assert "processing" in checks["ck_document_cleanup_status"]
    assert "ck_document_cleanup_claim" in checks
    assert "ck_document_cleanup_completion" in checks
    assert "ck_document_cleanup_failure_state" in checks
    assert "retry_after" in table.c
    assert "claim_task_id" in table.c
    assert "storage_key" in table.c and "sha256_checksum" in table.c


def test_migration_has_scoped_security_and_guarded_downgrade_source():
    migration = Path(__file__).parents[2] / "alembic" / "versions" / "0027_durable_document_cleanup_foundation.py"
    source = migration.read_text(encoding="utf-8")
    assert 'revision: str = "0027_durable_document_cleanup_foundation"' in source
    assert 'down_revision: Union[str, None] = "0026_fix_capability_issuer_jsonb"' in source
    assert "ENABLE ROW LEVEL SECURITY" in source and "FORCE ROW LEVEL SECURITY" in source
    assert "issue_document_cleanup_capability" in source
    assert "claim_document_cleanup_operation" in source
    assert "complete_document_cleanup_operation" in source
    assert "fail_document_cleanup_operation" in source
    assert "WHERE status <> 'completed'" in source


def test_migration_source_binds_dispatch_and_worker_transitions_to_operation():
    migration = Path(__file__).parents[2] / "alembic" / "versions" / "0027_durable_document_cleanup_foundation.py"
    source = migration.read_text(encoding="utf-8")
    assert "session_user <> 'storm_dispatcher'" in source
    assert "session_user <> 'storm_worker'" in source
    assert "e.aggregate_id <> o.id" in source
    assert "o.outbox_event_id = e.id" in source
    assert "authorized_task_id IS DISTINCT FROM (c->>'task_id')::uuid" in source
    assert "cleanup_operation_id" in source and "purpose', 'document_cleanup'" in source
    assert "document row still exists; cleanup authorization is premature" in source
    assert "FROM PUBLIC, storm_app, storm_dispatcher, storm_worker" in source


def test_unregistered_cleanup_event_cannot_fall_through_to_research_dispatch(monkeypatch):
    from app.services import outbox_dispatcher

    monkeypatch.setattr(
        outbox_dispatcher.celery_app,
        "send_task",
        lambda *args, **kwargs: pytest.fail("unregistered event must not publish a Celery task"),
    )
    with pytest.raises(ValueError, match="no registered task route"):
        OutboxDispatcherService._send_celery_task(
            "document_cleanup_operations",
            "document.cleanup",
            uuid4(),
            uuid4(),
        )
