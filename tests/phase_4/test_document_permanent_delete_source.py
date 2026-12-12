"""Focused source-contract checks for the dormant A3 permanent-delete path."""

from pathlib import Path


ROOT = Path(__file__).parents[2]


def test_permanent_deletion_is_default_off_and_requires_secure_cleanup_prerequisites():
    config = (ROOT / "app" / "core" / "config.py").read_text(encoding="utf-8")
    service = (ROOT / "app" / "modules" / "documents" / "service.py").read_text(encoding="utf-8")
    assert "DOCUMENT_PERMANENT_DELETE_ENABLED: bool = False" in config
    assert "DOCUMENT_CLEANUP_RECONCILIATION_ENABLED: bool = False" in config
    assert "settings.WORKER_REQUIRE_JOB_CAPABILITY" in service
    assert "not settings.WORKER_ALLOW_LEGACY_WORKSPACE_AUTH" in service
    assert "permanently_delete_document_with_cleanup(uuid,uuid)" in service
    assert "DocumentCleanupStorage.is_supported()" in service
    assert "DOCUMENT_CLEANUP_OPERATOR_RECOVERY_ENABLED" in service
    assert 'error_code="PERMANENT_DELETION_DISABLED"' in service
    assert "_delete_document_legacy" not in service


def test_database_delete_contract_preserves_research_guards_and_atomic_cleanup():
    migration = (ROOT / "alembic" / "versions" / "0029_atomic_document_permanent_deletion.py").read_text(encoding="utf-8")
    assert "0028_document_cleanup_execution_recovery" in migration
    assert "public.create_document_cleanup_obligation(p_document_id)" in migration
    assert "requires_document_corpus IS FALSE" in migration
    assert "research_execution_corpus_documents" in migration
    assert "research_checkpoints" in migration and "public.citations" in migration
    assert "document_project_associations" in migration and "DELETE FROM public.document_chunks" in migration
    assert "DELETE FROM public.documents" in migration
    assert "outbox_events_document_ingest_delete_policy" in migration
    assert "REVOKE ALL ON FUNCTION public.create_document_cleanup_obligation(uuid)" in migration


def test_deletion_result_distinguishes_database_commit_from_file_cleanup():
    migration = (ROOT / "alembic" / "versions" / "0029_atomic_document_permanent_deletion.py").read_text(encoding="utf-8")
    router = (ROOT / "app" / "modules" / "documents" / "router.py").read_text(encoding="utf-8")
    assert "'status','pending'" in migration
    assert "read_document_cleanup_status" in migration
    assert "Source-file cleanup is pending." in router


def test_posix_quarantine_is_operation_bound_and_recoverable_without_a_scan():
    storage = (ROOT / "app" / "modules" / "documents" / "cleanup_storage.py").read_text(encoding="utf-8")
    assert 'f".axiom-cleanup-{operation_id.hex}.pending"' in storage
    assert "quarantine_exists and canonical_exists" in storage
    assert "Stored file checksum does not match cleanup ownership" in storage
    assert "os.unlink(quarantine, dir_fd=directory_fd)" in storage
