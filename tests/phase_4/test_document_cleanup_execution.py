"""Source regression coverage for secure, inactive document cleanup execution."""

import hashlib
import json
import os
import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.worker_capability import WorkerExecutionCapabilityClaims
from app.modules.documents.cleanup_storage import (
    CleanupTarget,
    DocumentCleanupError,
    DocumentCleanupStorage,
)
from app.services.outbox_dispatcher import OutboxDispatcherService


def _target(root, content=b"authorized source bytes"):
    workspace_id, project_id, document_id, operation_id = (uuid.uuid4() for _ in range(4))
    file_type = "pdf"
    path = root / str(workspace_id) / str(project_id)
    path.mkdir(parents=True)
    file_path = path / f"{document_id}.{file_type}"
    file_path.write_bytes(content)
    target = CleanupTarget(
        operation_id=operation_id,
        workspace_id=workspace_id,
        project_id=project_id,
        document_id=document_id,
        file_type=file_type,
        storage_key=f"documents/{workspace_id}/{project_id}/{document_id}.{file_type}",
        sha256_checksum=hashlib.sha256(content).hexdigest(),
    )
    return target, file_path


def test_cleanup_target_requires_exact_canonical_identity():
    operation_id, workspace_id, project_id, document_id = (uuid.uuid4() for _ in range(4))
    target = CleanupTarget.from_claim({
        "id": operation_id,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "document_id": document_id,
        "file_type": "pdf",
        "storage_key": f"documents/{workspace_id}/{project_id}/{document_id}.pdf",
        "sha256_checksum": "a" * 64,
    })
    assert target.operation_id == operation_id
    with pytest.raises(DocumentCleanupError, match="canonical"):
        CleanupTarget.from_claim({
            "id": operation_id,
            "workspace_id": workspace_id,
            "project_id": project_id,
            "document_id": document_id,
            "file_type": "pdf",
            "storage_key": "../../outside.pdf",
            "sha256_checksum": "a" * 64,
        })


def test_cleanup_removes_only_checksum_verified_canonical_file(tmp_path, monkeypatch):
    root = tmp_path / "documents-root"
    target, path = _target(root)
    monkeypatch.setattr("app.modules.documents.cleanup_storage.settings.DOCUMENT_STORAGE_DIR", str(root))

    outcome = DocumentCleanupStorage.remove_verified_target(target)

    assert outcome == "removed"
    assert not path.exists()
    assert list(path.parent.iterdir()) == []


def test_cleanup_treats_confirmed_absence_as_idempotent(tmp_path, monkeypatch):
    root = tmp_path / "documents-root"
    root.mkdir()
    target, path = _target(root)
    path.unlink()
    monkeypatch.setattr("app.modules.documents.cleanup_storage.settings.DOCUMENT_STORAGE_DIR", str(root))
    assert DocumentCleanupStorage.remove_verified_target(target) == "already_absent"


@pytest.mark.skipif(os.name == "nt", reason="Windows cleanup deletes the exact opened handle without quarantine")
def test_cleanup_recovers_deterministic_operation_quarantine_after_interruption(tmp_path, monkeypatch):
    root = tmp_path / "documents-root"
    target, path = _target(root)
    monkeypatch.setattr("app.modules.documents.cleanup_storage.settings.DOCUMENT_STORAGE_DIR", str(root))
    quarantine = path.parent / f".axiom-cleanup-{target.operation_id.hex}.pending"
    path.rename(quarantine)

    assert DocumentCleanupStorage.remove_verified_target(target) == "removed"
    assert not path.exists()
    assert not quarantine.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows cleanup deletes the exact opened handle without quarantine")
def test_cleanup_recovers_interruption_after_no_replace_quarantine_link(tmp_path, monkeypatch):
    root = tmp_path / "documents-root"
    target, path = _target(root)
    monkeypatch.setattr("app.modules.documents.cleanup_storage.settings.DOCUMENT_STORAGE_DIR", str(root))
    quarantine = path.parent / f".axiom-cleanup-{target.operation_id.hex}.pending"
    os.link(path, quarantine)

    assert DocumentCleanupStorage.remove_verified_target(target) == "removed"
    assert not path.exists()
    assert not quarantine.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows cleanup deletes the exact opened handle without quarantine")
def test_cleanup_refuses_unrelated_operation_quarantine_without_overwriting_or_deleting_it(tmp_path, monkeypatch):
    root = tmp_path / "documents-root"
    target, path = _target(root)
    monkeypatch.setattr("app.modules.documents.cleanup_storage.settings.DOCUMENT_STORAGE_DIR", str(root))
    quarantine = path.parent / f".axiom-cleanup-{target.operation_id.hex}.pending"
    quarantine.write_bytes(b"unrelated quarantine data")

    with pytest.raises(DocumentCleanupError) as exc:
        DocumentCleanupStorage.remove_verified_target(target)

    assert exc.value.failure_code == "unsafe_target"
    assert path.read_bytes() == b"authorized source bytes"
    assert quarantine.read_bytes() == b"unrelated quarantine data"


def test_cleanup_refuses_checksum_mismatch_without_deleting_target(tmp_path, monkeypatch):
    root = tmp_path / "documents-root"
    target, path = _target(root, b"different bytes")
    monkeypatch.setattr("app.modules.documents.cleanup_storage.settings.DOCUMENT_STORAGE_DIR", str(root))
    with pytest.raises(DocumentCleanupError) as exc:
        DocumentCleanupStorage.remove_verified_target(target)
    assert exc.value.failure_code == "identity_mismatch"
    assert path.exists()


def test_cleanup_refuses_symlink_and_directory_targets(tmp_path, monkeypatch):
    root = tmp_path / "documents-root"
    target, path = _target(root)
    path.unlink()
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"unrelated")
    path.symlink_to(outside)
    monkeypatch.setattr("app.modules.documents.cleanup_storage.settings.DOCUMENT_STORAGE_DIR", str(root))
    with pytest.raises(DocumentCleanupError) as exc:
        DocumentCleanupStorage.remove_verified_target(target)
    assert exc.value.failure_code == "unsafe_target"
    assert outside.exists()
    path.unlink()
    path.mkdir()
    with pytest.raises(DocumentCleanupError) as exc:
        DocumentCleanupStorage.remove_verified_target(target)
    assert exc.value.failure_code == "unsafe_target"


def test_cleanup_capability_shape_rejects_research_or_ingestion_reuse():
    claims = {
        "v": 1, "aud": "storm_worker", "purpose": "document_cleanup",
        "workspace_id": str(uuid.uuid4()), "project_id": str(uuid.uuid4()),
        "job_id": None, "document_id": str(uuid.uuid4()), "cleanup_operation_id": str(uuid.uuid4()),
        "event_id": str(uuid.uuid4()), "generation": None, "origin": "document_cleanup",
        "task_id": str(uuid.uuid4()), "iat": 1_700_000_000, "exp": 1_700_000_300,
        "nonce": "0123456789abcdef", "key_id": "test-key",
    }
    assert WorkerExecutionCapabilityClaims.model_validate(claims).purpose == "document_cleanup"
    with pytest.raises(ValidationError):
        WorkerExecutionCapabilityClaims.model_validate({**claims, "origin": "document_ingest"})


def test_cleanup_event_routes_only_to_dedicated_worker_task(monkeypatch):
    from app.worker.celery_app import celery_app

    sent = []
    monkeypatch.setattr(celery_app, "send_task", lambda *args, **kwargs: sent.append((args, kwargs)))
    operation_id, workspace_id = uuid.uuid4(), uuid.uuid4()
    OutboxDispatcherService._send_celery_task(
        "document_cleanup_operations", "document.cleanup", operation_id, workspace_id,
        task_id=str(uuid.uuid4()), execution_capability="opaque-ticket",
    )
    assert sent[0][0][0] == "app.worker.tasks.cleanup_document_source"
    assert sent[0][1]["kwargs"]["cleanup_operation_id"] == str(operation_id)
    assert sent[0][1]["kwargs"]["execution_capability"] == "opaque-ticket"
    assert "REDACTED" in sent[0][1]["kwargsrepr"]
    with pytest.raises(ValueError, match="invalid route identity"):
        OutboxDispatcherService._send_celery_task(
            "research_jobs", "document.cleanup", operation_id, workspace_id
        )


def test_cleanup_dispatch_uses_dedicated_issuer_and_checks_claim_bindings(monkeypatch):
    from app.core.config import settings

    operation_id, workspace_id, event_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    class Session:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def scalar(self, statement, params):
            assert "issue_document_cleanup_capability" in str(statement)
            payload = {
                "v": 1, "aud": "storm_worker", "purpose": "document_cleanup",
                "workspace_id": str(workspace_id), "project_id": str(uuid.uuid4()),
                "job_id": None, "document_id": str(uuid.uuid4()),
                "cleanup_operation_id": str(operation_id), "event_id": str(event_id),
                "generation": None, "origin": "document_cleanup",
                "task_id": params["task_id"], "iat": 1_700_000_000, "exp": 1_700_000_300,
                "nonce": "0123456789abcdef", "key_id": "cleanup-test",
            }
            return json.dumps(payload).encode().hex() + "." + ("a" * 64)

    monkeypatch.setattr(settings, "WORKER_REQUIRE_JOB_CAPABILITY", True)
    task_id, ticket = __import__("asyncio").run(
        OutboxDispatcherService._issue_worker_capability(
            Session(), event_id, "document_cleanup_operations", "document.cleanup",
            operation_id, workspace_id,
        )
    )
    assert task_id
    assert ticket.endswith("." + ("a" * 64))


def test_execution_and_recovery_use_same_database_lock_and_bounded_contracts():
    from pathlib import Path

    execution = Path(__file__).parents[2] / "app" / "modules" / "documents" / "cleanup_execution.py"
    migration = Path(__file__).parents[2] / "alembic" / "versions" / "0028_document_cleanup_execution_recovery.py"
    dispatcher = Path(__file__).parents[2] / "app" / "services" / "outbox_dispatcher.py"
    execution_source = execution.read_text(encoding="utf-8")
    migration_source = migration.read_text(encoding="utf-8")
    dispatcher_source = dispatcher.read_text(encoding="utf-8")
    assert "pg_try_advisory_lock" in execution_source
    assert "hashtextextended" in migration_source and "731991" in migration_source
    assert "p_additional_attempts NOT BETWEEN 1 AND 3" in migration_source
    assert "failure_code IN ('unsafe_target','identity_mismatch')" in migration_source
    assert "reconcile_document_cleanup_dispatches" in dispatcher_source
    assert "DOCUMENT_CLEANUP_RECONCILIATION_ENABLED" in dispatcher_source

