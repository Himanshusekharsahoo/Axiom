"""Unit and source-contract regression tests for J-11C.2.2B document ingestion fencing."""

from __future__ import annotations

import ast
import io
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from celery.exceptions import Retry
from pydantic import ValidationError
from sqlalchemy import CheckConstraint, ForeignKeyConstraint

from app.core.config import settings
from app.core.worker_capability import WorkerExecutionCapability, WorkerExecutionCapabilityClaims
from app.db.models.documents import Document
from app.modules.documents.schemas import (
    DocumentChunkResponse,
    DocumentResponse,
    DocumentStatusResponse,
)
from app.modules.documents.service import DocumentService
from app.services.storage import DocumentStorageService
from app.worker import tasks

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_0036 = ROOT / "alembic" / "versions" / "0036_document_ingestion_execution_fencing.py"


def _doc_claims(**overrides):
    base = {
        "v": 1,
        "aud": "storm_worker",
        "purpose": "document_ingest",
        "workspace_id": uuid.uuid4(),
        "project_id": uuid.uuid4(),
        "job_id": None,
        "document_id": uuid.uuid4(),
        "cleanup_operation_id": None,
        "delivery_id": None,
        "activity_event_id": None,
        "event_id": uuid.uuid4(),
        "generation": 1,
        "origin": "document_ingest",
        "task_id": uuid.uuid4(),
        "iat": 1_700_000_000,
        "exp": 1_700_000_300,
        "nonce": "0123456789abcdef",
        "key_id": "v1",
    }
    base.update(overrides)
    return WorkerExecutionCapabilityClaims.model_validate(base)


# ----------------------------------------------------------------------------
# Unit Tests: Persistence Model, Capability Schema, Secrets & Celery Retry
# ----------------------------------------------------------------------------


def test_document_model_declares_five_fencing_columns_and_constraints():
    table = Document.__table__
    for column_name in (
        "ingestion_generation",
        "active_ingestion_event_id",
        "active_ingestion_claim_id",
        "ingestion_retry_count",
        "pending_ingestion_retry_token_hash",
    ):
        assert column_name in table.c

    assert table.c.ingestion_generation.nullable is False
    assert table.c.ingestion_retry_count.nullable is False
    assert table.c.active_ingestion_event_id.nullable is True
    assert table.c.active_ingestion_claim_id.nullable is True
    assert table.c.pending_ingestion_retry_token_hash.nullable is True
    assert table.c.pending_ingestion_retry_token_hash.type.length == 64

    checks = {
        c.name: str(c.sqltext)
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    }
    assert "ck_documents_ingestion_generation" in checks
    assert "ck_documents_ingestion_retry_count" in checks
    assert "BETWEEN 0 AND 2" in checks["ck_documents_ingestion_retry_count"]
    assert "ck_documents_retry_token_hash" in checks
    assert "ck_documents_active_claim_state" in checks
    assert "ck_documents_pending_retry_state" in checks

    fk_targets = {
        tuple(el.target_fullname for el in c.elements): c.ondelete
        for c in table.constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fk_targets[("outbox_events.workspace_id", "outbox_events.id")] == "RESTRICT"


def test_document_ingest_capability_requires_positive_generation():
    claims = _doc_claims(generation=2)
    assert claims.purpose == "document_ingest"
    assert claims.generation == 2

    for bad_gen in (None, 0, -1):
        with pytest.raises(ValidationError):
            _doc_claims(generation=bad_gen)

    with pytest.raises(ValidationError):
        _doc_claims(origin="initial")
    with pytest.raises(ValidationError):
        _doc_claims(job_id=uuid.uuid4())
    with pytest.raises(ValidationError):
        _doc_claims(cleanup_operation_id=uuid.uuid4())

    payload_hex = claims.model_dump_json(by_alias=True).encode("utf-8").hex()
    ticket = WorkerExecutionCapability.from_database_ticket(f"{payload_hex}.{'b' * 64}")
    assert ticket.claims.generation == 2


def test_public_document_schemas_do_not_expose_internal_fencing_or_credential_fields():
    forbidden = {
        "ingestion_generation",
        "active_ingestion_event_id",
        "active_ingestion_claim_id",
        "ingestion_retry_count",
        "pending_ingestion_retry_token_hash",
        "retry_credential",
    }
    for schema_cls in (DocumentResponse, DocumentStatusResponse, DocumentChunkResponse):
        assert forbidden.isdisjoint(set(schema_cls.model_fields.keys()))


def test_retry_credential_confidentiality_in_carrier_and_sanitization():
    raw_cred = "a" * 64
    raw_ticket = f"{'ab' * 24}.{'cd' * 32}"
    orig_exc = RuntimeError(
        f"boom execution_capability={raw_ticket} retry_credential={raw_cred} "
        f"pending_ingestion_retry_token_hash={raw_cred}"
    )
    carrier = tasks._DocumentIngestionRetryAuthorization(
        orig_exc,
        retry_credential=raw_cred,
        execution_capability=raw_ticket,
    )
    assert raw_cred not in str(carrier)
    assert raw_ticket not in str(carrier)
    assert raw_cred not in repr(carrier)
    assert raw_ticket not in repr(carrier)
    assert "[REDACTED_WORKER_CAPABILITY]" in str(carrier)
    assert "retry_credential=[REDACTED]" in str(carrier)
    assert "pending_ingestion_retry_token_hash=[REDACTED]" in str(carrier)


def test_celery_ingest_document_schedules_retry_only_with_authorized_credential(monkeypatch):
    doc_id = str(uuid.uuid4())
    ws_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    raw_cred = "f" * 64
    cap_ticket = f"{'12' * 20}.{'34' * 32}"

    assert tasks.ingest_document.max_retries == 2

    retry_calls = []

    class _SentinelRetry(Retry):
        pass

    def fake_retry(*, exc=None, countdown=None, kwargs=None, kwargsrepr=None):
        retry_calls.append({
            "exc": exc,
            "countdown": countdown,
            "kwargs": kwargs,
            "kwargsrepr": kwargsrepr,
        })
        raise _SentinelRetry("scheduled")

    async def failing_with_auth(*_args, **_kwargs):
        raise tasks._DocumentIngestionRetryAuthorization(
            RuntimeError("transient failure"),
            retry_credential=raw_cred,
            execution_capability=cap_ticket,
        )

    fake_self = SimpleNamespace(
        request=SimpleNamespace(id=task_id, retries=0),
        max_retries=2,
        retry=fake_retry,
    )
    monkeypatch.setattr(tasks, "_ingest_document_async", failing_with_auth)

    with pytest.raises(_SentinelRetry):
        tasks.ingest_document.__wrapped__(
            fake_self,
            doc_id,
            ws_id,
            execution_capability=cap_ticket,
        )

    assert len(retry_calls) == 1
    assert retry_calls[0]["countdown"] == 10
    assert retry_calls[0]["kwargs"]["retry_credential"] == raw_cred
    assert retry_calls[0]["kwargs"]["execution_capability"] == cap_ticket
    assert raw_cred not in retry_calls[0]["kwargsrepr"]
    assert cap_ticket not in retry_calls[0]["kwargsrepr"]
    assert "[REDACTED]" in retry_calls[0]["kwargsrepr"]


def test_celery_ingest_document_does_not_retry_unauthorized_rejection_or_publish_failure(monkeypatch):
    doc_id = str(uuid.uuid4())
    ws_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    raw_cred = "e" * 64

    retry_invoked = False

    def unexpected_retry(**_kwargs):
        nonlocal retry_invoked
        retry_invoked = True
        raise AssertionError("self.retry must not be called when no retry credential was authorized")

    async def unauthorized_reject(*_args, **_kwargs):
        raise PermissionError("wrong credential")

    fake_self = SimpleNamespace(
        request=SimpleNamespace(id=task_id, retries=0),
        max_retries=2,
        retry=unexpected_retry,
    )
    monkeypatch.setattr(tasks, "_ingest_document_async", unauthorized_reject)
    with pytest.raises(PermissionError, match="wrong credential"):
        tasks.ingest_document.__wrapped__(fake_self, doc_id, ws_id)
    assert retry_invoked is False

    # If retry authorization committed but Celery broker publish fails, propagate original
    # failure cleanly without fabricating success or issuing extra credentials.
    async def retry_publish_failure(*_args, **_kwargs):
        raise tasks._DocumentIngestionRetryAuthorization(
            RuntimeError("original ingestion failure"),
            retry_credential=raw_cred,
            execution_capability=None,
        )

    def broken_broker_retry(**_kwargs):
        raise ConnectionError("redis broker offline")

    fake_self_broken = SimpleNamespace(
        request=SimpleNamespace(id=task_id, retries=0),
        max_retries=2,
        retry=broken_broker_retry,
    )
    monkeypatch.setattr(tasks, "_ingest_document_async", retry_publish_failure)
    with pytest.raises(RuntimeError, match="original ingestion failure"):
        tasks.ingest_document.__wrapped__(fake_self_broken, doc_id, ws_id)


@pytest.mark.asyncio
async def test_recovery_rejects_document_with_active_claim_and_resets_sqlite_budget(
    db_session,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path: Path,
):
    user = await create_user_helper(email=f"fencing-rec-{uuid.uuid4()}@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    doc_id = uuid.uuid4()
    s3_key, _, checksum, size = DocumentStorageService.save_document_stream(
        stream=io.BytesIO(b"Recovery fencing test document."),
        workspace_id=workspace.id,
        project_id=project.id,
        document_id=doc_id,
        original_filename="fencing.txt",
    )
    doc = Document(
        id=doc_id,
        workspace_id=workspace.id,
        project_id=project.id,
        title="Fencing Doc",
        original_filename="fencing.txt",
        file_type="txt",
        s3_key=s3_key,
        sha256_checksum=checksum,
        file_size_bytes=size,
        parsing_status="failed",
        ingestion_generation=3,
        active_ingestion_claim_id=uuid.uuid4(),
        ingestion_retry_count=2,
        pending_ingestion_retry_token_hash="a" * 64,
    )
    from app.db.models.documents import DocumentProjectAssociation

    db_session.add_all([
        doc,
        DocumentProjectAssociation(workspace_id=workspace.id, project_id=project.id, document_id=doc_id),
    ])
    await db_session.commit()

    blocked = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, doc_id, execute=True
    )
    assert blocked.outcome == "active_ingestion"

    doc.active_ingestion_claim_id = None
    await db_session.commit()

    recovered = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, doc_id, execute=True
    )
    assert recovered.outcome == "event_created"
    await db_session.refresh(doc)
    assert doc.active_ingestion_event_id == recovered.outbox_event_id
    assert doc.ingestion_generation == 4
    assert doc.ingestion_retry_count == 0
    assert doc.pending_ingestion_retry_token_hash is None


# ----------------------------------------------------------------------------
# Source-Contract Checks: Linear Migration Chain, SQL Guards, Privileges & Scope
# ----------------------------------------------------------------------------


def test_migration_0036_linear_chain_and_untouched_applied_revisions():
    expected_chain = [
        ("0036_document_ingestion_execution_fencing.py", "0036_document_ingestion_execution_fencing", "0035_notification_outbox_delivery"),
        ("0035_notification_outbox_delivery.py", "0035_notification_outbox_delivery", "0034_persistent_notifications"),
        ("0034_persistent_notifications.py", "0034_persistent_notifications", "0033_user_preferences"),
    ]
    for filename, expected_rev, expected_down in expected_chain:
        src = (ROOT / "alembic" / "versions" / filename).read_text(encoding="utf-8")
        tree = ast.parse(src)
        assignments = {}
        for node in tree.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and isinstance(node.value, ast.Constant):
                assignments[node.target.id] = node.value.value
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant):
                assignments[node.targets[0].id] = node.value.value
        assert assignments["revision"] == expected_rev
        assert assignments["down_revision"] == expected_down


def test_migration_0036_source_contract_enforces_fencing_retries_and_notifications():
    sql = MIGRATION_0036.read_text(encoding="utf-8")
    for required in (
        "ingestion_generation",
        "active_ingestion_event_id",
        "active_ingestion_claim_id",
        "ingestion_retry_count",
        "pending_ingestion_retry_token_hash",
        "ck_documents_ingestion_generation",
        "ck_documents_ingestion_retry_count",
        "ck_documents_retry_token_hash",
        "ck_documents_active_claim_state",
        "ck_documents_pending_retry_state",
        "fk_documents_active_ingestion_ws_event",
        "private_security.document_claim_sessions",
        "private_security.document_retry_credential_digest",
        "private_security.constant_time_hex_equal",
        "private_security.guard_document_ingestion_fields",
        "private_security.bind_inserted_document_ingest_dispatch",
        "private_security.guard_worker_document_chunk_write",
        "public.claim_document_ingestion_execution",
        "public.begin_document_ingestion_completion",
        "public.complete_document_ingestion_execution",
        "public.fail_document_ingestion_execution",
        "public.worker_document_claim_active",
        "REVOKE UPDATE ON public.documents FROM storm_app, storm_worker, storm_dispatcher",
        "REVOKE SELECT ON public.documents FROM storm_worker",
        "document_chunks_worker_claim_guard",
        "document_notification_provenance",
        "activity_event_document_notification_provenance",
        "create_notification_delivery_obligation",
        "Cannot downgrade 0036",
    ):
        assert required in sql

    # Notification scope remains frozen: document.indexed only, never document.processing_failed.
    assert "IF NEW.event_type <> 'document.indexed' THEN" in sql
    doc_notif_section = sql[sql.index("capture_notification_document_transition"):]
    assert "document.processing_failed" not in doc_notif_section
