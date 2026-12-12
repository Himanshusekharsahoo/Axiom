"""Focused regression coverage for explicit, one-document ingestion recovery."""

import io
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.citations import Citation
from app.db.models.documents import Document, DocumentChunk, DocumentProjectAssociation
from app.db.models.outbox import OutboxEvent
from app.db.models.research import ResearchJob
from app.modules.documents import recovery as recovery_cli
from app.modules.documents.service import DocumentService
from app.services.outbox_dispatcher import OutboxDispatcherService
from app.services.storage import DocumentStorageService


async def _create_recovery_document(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path: Path,
    *,
    status: str = "pending",
):
    user = await create_user_helper(email=f"recovery-{uuid.uuid4()}@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))
    document_id = uuid.uuid4()
    _key, source_path, checksum, size = DocumentStorageService.save_document_stream(
        stream=io.BytesIO(b"Original recovery fixture content."),
        workspace_id=workspace.id,
        project_id=project.id,
        document_id=document_id,
        original_filename="recovery.txt",
    )
    document = Document(
        id=document_id,
        workspace_id=workspace.id,
        project_id=project.id,
        title="Recovery fixture",
        original_filename="recovery.txt",
        file_type="txt",
        s3_key=DocumentStorageService.get_canonical_s3_key(
            workspace.id, project.id, document_id, ".txt"
        ),
        sha256_checksum=checksum,
        file_size_bytes=size,
        parsing_status=status,
    )
    association = DocumentProjectAssociation(
        workspace_id=workspace.id, project_id=project.id, document_id=document_id
    )
    db_session.add_all([document, association])
    await db_session.commit()
    return workspace, project, document, association, source_path


@pytest.mark.asyncio
async def test_recovery_dry_run_is_read_only_and_requires_eligible_source(
    db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
):
    workspace, _project, document, _association, source_path = await _create_recovery_document(
        db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
    )
    result = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document.id, execute=False
    )
    assert result.outcome == "eligible"
    assert source_path.is_file()
    assert await db_session.scalar(select(func.count()).select_from(OutboxEvent)) == 0
    assert (await db_session.get(Document, document.id)).parsing_status == "pending"


@pytest.mark.asyncio
async def test_pending_recovery_creates_one_fresh_event_and_preserves_history(
    db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
):
    workspace, _project, document, association, _ = await _create_recovery_document(
        db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
    )
    chunk = DocumentChunk(
        id=uuid.uuid4(), workspace_id=workspace.id, document_id=document.id,
        chunk_index=0, chunk_text="Existing chunk remains until worker persistence.", token_count=6,
        embedding_provider="mock", embedding_model="mock", embedding_dimension=1536,
        is_normalized=False, embedding=None, chunk_metadata={},
    )
    db_session.add(chunk)
    historical = OutboxEvent(
        workspace_id=workspace.id,
        aggregate_type="documents",
        aggregate_id=document.id,
        event_type="document.ingest",
        payload={"document_id": str(document.id), "workspace_id": str(workspace.id)},
        status="published",
        published_at=datetime.now(timezone.utc) - timedelta(days=2),
    )
    db_session.add(historical)
    await db_session.commit()

    result = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document.id, execute=True
    )
    assert result.outcome == "event_created"
    event = await db_session.get(OutboxEvent, result.outbox_event_id)
    assert event.status == "pending"
    assert event.aggregate_type == "documents" and event.event_type == "document.ingest"
    assert event.aggregate_id == document.id and event.workspace_id == workspace.id
    assert event.payload["project_id"] == str(document.project_id)
    assert event.authorized_task_id is None  # Only the trusted Dispatcher issues a fresh ticket.
    assert await db_session.get(OutboxEvent, historical.id) is not None
    assert (await db_session.get(Document, document.id)).parsing_status == "pending"
    assert await db_session.get(DocumentProjectAssociation, (workspace.id, association.project_id, document.id))
    assert await db_session.get(DocumentChunk, chunk.id) is not None

    repeated = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document.id, execute=True
    )
    assert repeated.outcome == "already_queued"
    assert await db_session.scalar(
        select(func.count()).select_from(OutboxEvent).where(
            OutboxEvent.aggregate_id == document.id,
            OutboxEvent.status == "pending",
            OutboxEvent.event_type == "document.ingest",
        )
    ) == 1


@pytest.mark.asyncio
async def test_failed_document_is_recoverable_but_completed_and_processing_are_rejected(
    db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
):
    outcomes = {}
    for status in ("failed", "completed", "processing"):
        workspace, _project, document, _association, _ = await _create_recovery_document(
            db_session,
            create_user_helper,
            create_workspace_and_project_helper,
            monkeypatch,
            tmp_path / status,
            status=status,
        )
        result = await DocumentService.recover_document_ingestion(
            db_session, workspace.id, document.id, execute=False
        )
        outcomes[status] = result.outcome
    assert outcomes == {"failed": "eligible", "completed": "ineligible", "processing": "active_ingestion"}


@pytest.mark.asyncio
async def test_recovery_fails_closed_for_missing_source_and_cross_workspace(
    db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
):
    workspace, _project, document, _association, source_path = await _create_recovery_document(
        db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
    )
    source_path.unlink()
    missing_source = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document.id, execute=False
    )
    other_workspace = await create_user_helper(email=f"recovery-other-{uuid.uuid4()}@example.com")
    other_workspace, _other_project = await create_workspace_and_project_helper(other_workspace)
    mismatched = await DocumentService.recover_document_ingestion(
        db_session, other_workspace.id, document.id, execute=False
    )
    assert missing_source.outcome == "source_unavailable"
    assert mismatched.outcome == "workspace_mismatch"


@pytest.mark.asyncio
async def test_outstanding_and_unexpired_authorized_events_block_recovery(
    db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
):
    for status, expires_at, expected in (
        ("processing", None, "active_ingestion"),
        ("pending", None, "already_queued"),
        ("published", datetime.now(timezone.utc) + timedelta(hours=1), "active_ingestion"),
    ):
        workspace, _project, document, _association, _ = await _create_recovery_document(
            db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch,
            tmp_path / f"{status}-{uuid.uuid4()}",
        )
        db_session.add(OutboxEvent(
            workspace_id=workspace.id,
            aggregate_type="documents",
            aggregate_id=document.id,
            event_type="document.ingest",
            payload={"document_id": str(document.id), "workspace_id": str(workspace.id)},
            status=status,
            authorized_task_id=uuid.uuid4() if status == "published" else None,
            capability_issued_at=datetime.now(timezone.utc) if status == "published" else None,
            capability_expires_at=expires_at,
        ))
        await db_session.commit()
        result = await DocumentService.recover_document_ingestion(
            db_session, workspace.id, document.id, execute=False
        )
        assert result.outcome == expected


@pytest.mark.asyncio
async def test_active_research_and_retained_citation_block_recovery(
    db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
):
    workspace, project, document, _association, _ = await _create_recovery_document(
        db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
    )
    active_job = ResearchJob(
        id=uuid.uuid4(), workspace_id=workspace.id, project_id=project.id,
        created_by_user_id=None, idempotency_key=f"recovery-active-{uuid.uuid4()}",
        topic="Active document dependency", status="running", engine_type="native",
    )
    db_session.add(active_job)
    await db_session.commit()
    active = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document.id, execute=False
    )
    assert active.outcome == "active_ingestion"

    active_job.status = "failed"
    db_session.add(Citation(
        id=uuid.uuid4(), workspace_id=workspace.id, research_job_id=active_job.id,
        citation_index=1, source_type="local_document", title="Retained evidence",
        document_id=document.id, page=1, snippet="Existing citation provenance.",
        verification_status="verified",
    ))
    await db_session.commit()
    retained = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document.id, execute=False
    )
    assert retained.outcome == "ineligible"


@pytest.mark.asyncio
async def test_failed_transaction_rolls_back_new_recovery_event(
    db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
):
    workspace, _project, document, _association, _ = await _create_recovery_document(
        db_session, create_user_helper, create_workspace_and_project_helper, monkeypatch, tmp_path
    )
    result = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document.id, execute=True
    )
    assert result.outcome == "event_created"
    await db_session.rollback()
    assert await db_session.scalar(
        select(func.count()).select_from(OutboxEvent).where(
            OutboxEvent.aggregate_id == document.id,
            OutboxEvent.event_type == "document.ingest",
        )
    ) == 0


@pytest.mark.asyncio
async def test_postgresql_execution_path_requests_document_row_lock(
    monkeypatch, tmp_path
):
    workspace_id, project_id, document_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    doc = SimpleNamespace(
        id=document_id,
        workspace_id=workspace_id,
        project_id=project_id,
        file_type="txt",
        parsing_status="pending",
        s3_key="documents/source.txt",
        sha256_checksum="a" * 64,
    )
    captured = []

    execute_results = iter([
        SimpleNamespace(scalar_one_or_none=lambda: doc),
        SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [project_id])),
        SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [project_id])),
        SimpleNamespace(scalar_one_or_none=lambda: doc),
        SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [project_id])),
        SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [project_id])),
        SimpleNamespace(all=lambda: []),
    ])
    scalar_values = iter([False, False, False, False])

    async def execute(statement):
        captured.append(statement)
        return next(execute_results)

    session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(side_effect=execute),
        scalar=AsyncMock(side_effect=lambda _stmt: next(scalar_values)),
        add=MagicMock(),
        flush=AsyncMock(),
    )
    source_path = tmp_path / f"{document_id}.txt"
    source_path.write_text("preserved", encoding="utf-8")
    monkeypatch.setattr(
        DocumentStorageService,
        "resolve_existing_document_path",
        classmethod(lambda cls, *_args: source_path),
    )

    result = await DocumentService.recover_document_ingestion(
        session, workspace_id, document_id, execute=True
    )
    assert result.outcome == "event_created"
    assert captured[2]._for_update_arg is not None
    assert captured[3]._for_update_arg is not None


def test_existing_dispatcher_routes_recovery_events_with_redacted_capability():
    workspace_id, document_id = uuid.uuid4(), uuid.uuid4()
    with patch("app.services.outbox_dispatcher.celery_app.send_task") as send_task:
        OutboxDispatcherService._send_celery_task(
            "documents", "document.ingest", document_id, workspace_id,
            task_id="fresh-task-id", execution_capability="test-ticket",
        )
    send_task.assert_called_once()
    name = send_task.call_args.args[0]
    kwargs = send_task.call_args.kwargs
    assert name == "app.worker.tasks.ingest_document"
    assert kwargs["kwargs"]["document_id"] == str(document_id)
    assert kwargs["kwargs"]["workspace_id"] == str(workspace_id)
    assert kwargs["kwargs"]["execution_capability"] == "test-ticket"
    assert kwargs["kwargsrepr"].endswith("'[REDACTED]'}")


def _catalog_session(
    *,
    role_name: str = "storm_app",
    rolsuper: bool = False,
    rolbypassrls: bool = False,
    tables: list[tuple[str, bool, bool, bool, bool, bool, bool]] | None = None,
    columns: list[tuple[str, str]] | None = None,
    policies: list[tuple[str, str]] | None = None,
    functions: list[tuple[str, bool, bool]] | None = None,
):
    sql_log: list[str] = []
    default_tables = [
        (tbl, True, True, True, True, True, True)
        for tbl in recovery_cli.REQUIRED_RLS_TABLES
    ]
    default_columns = list(recovery_cli.REQUIRED_SCHEMA_COLUMNS)
    default_policies = list(recovery_cli.REQUIRED_POLICIES)
    default_functions = [
        (fn, True, fn in recovery_cli.REQUIRED_APP_EXECUTE_FUNCTIONS)
        for fn in recovery_cli.REQUIRED_ALL_FUNCTIONS
    ]

    async def execute(statement, _params=None):
        sql = str(statement)
        sql_log.append(sql)
        if "SET TRANSACTION READ ONLY" in sql:
            return SimpleNamespace()
        if "pg_catalog.pg_roles" in sql:
            return SimpleNamespace(one_or_none=lambda: (role_name, rolsuper, rolbypassrls))
        if "pg_catalog.pg_class" in sql and "relforcerowsecurity" in sql:
            rows = tables if tables is not None else default_tables
            return SimpleNamespace(all=lambda: rows)
        if "pg_catalog.pg_attribute" in sql:
            rows = columns if columns is not None else default_columns
            return SimpleNamespace(all=lambda: rows)
        if "pg_catalog.pg_policy" in sql:
            rows = policies if policies is not None else default_policies
            return SimpleNamespace(all=lambda: rows)
        if "pg_catalog.pg_proc" in sql:
            rows = functions if functions is not None else default_functions
            return SimpleNamespace(all=lambda: rows)
        raise AssertionError(f"Unexpected SQL statement in recovery preflight: {sql}")

    session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(side_effect=execute),
    )
    return session, sql_log


@pytest.mark.asyncio
async def test_restricted_role_dry_run_validates_catalog_contract_without_alembic_version(monkeypatch):
    monkeypatch.setattr(settings, "APP_DB_USER", "storm_app")
    session, sql_log = _catalog_session(role_name="storm_app")

    await recovery_cli._validate_database_session(session, read_only=True)

    assert any("SET TRANSACTION READ ONLY" in stmt for stmt in sql_log)
    assert not any("alembic_version" in stmt for stmt in sql_log)


@pytest.mark.asyncio
async def test_execute_preflight_accepts_column_level_update_for_locked_documents(monkeypatch):
    monkeypatch.setattr(settings, "APP_DB_USER", "storm_app")
    tables = [
        (tbl, True, True, True, True, tbl == "projects", tbl == "documents")
        for tbl in recovery_cli.REQUIRED_RLS_TABLES
    ]
    session, sql_log = _catalog_session(tables=tables)

    await recovery_cli._validate_database_session(session, read_only=False)

    table_query = next(stmt for stmt in sql_log if "pg_catalog.pg_class" in stmt)
    assert "has_table_privilege(current_user, c.oid, 'UPDATE')" in table_query
    assert "has_any_column_privilege(current_user, c.oid, 'UPDATE')" in table_query


@pytest.mark.asyncio
async def test_execute_preflight_accepts_table_level_update_for_locked_tables(monkeypatch):
    monkeypatch.setattr(settings, "APP_DB_USER", "storm_app")
    tables = [
        (tbl, True, True, True, True, tbl in recovery_cli.EXECUTE_LOCK_TABLES, False)
        for tbl in recovery_cli.REQUIRED_RLS_TABLES
    ]
    session, _ = _catalog_session(tables=tables)

    await recovery_cli._validate_database_session(session, read_only=False)


@pytest.mark.asyncio
async def test_execute_preflight_rejects_missing_effective_update_privilege(monkeypatch):
    monkeypatch.setattr(settings, "APP_DB_USER", "storm_app")
    tables = [
        (tbl, True, True, True, True, False, False)
        for tbl in recovery_cli.REQUIRED_RLS_TABLES
    ]
    session, _ = _catalog_session(tables=tables)

    with pytest.raises(PermissionError) as exc:
        await recovery_cli._validate_database_session(session, read_only=False)

    assert getattr(exc.value, "operation", None) == "table_privilege_validation"
    assert getattr(exc.value, "category", None) == "insufficient_privilege"


@pytest.mark.asyncio
async def test_execute_preflight_still_requires_outbox_insert_privilege(monkeypatch):
    monkeypatch.setattr(settings, "APP_DB_USER", "storm_app")
    tables = [
        (tbl, True, True, True, tbl != "outbox_events", True, True)
        for tbl in recovery_cli.REQUIRED_RLS_TABLES
    ]
    session, _ = _catalog_session(tables=tables)

    with pytest.raises(PermissionError) as exc:
        await recovery_cli._validate_database_session(session, read_only=False)

    assert getattr(exc.value, "operation", None) == "table_privilege_validation"
    assert "outbox_events" in str(exc.value)


@pytest.mark.asyncio
async def test_execute_preflight_still_requires_workspace_security_function_privileges(monkeypatch):
    monkeypatch.setattr(settings, "APP_DB_USER", "storm_app")
    functions = [
        (fn, True, fn != "capture_research_execution_corpus")
        for fn in recovery_cli.REQUIRED_ALL_FUNCTIONS
    ]
    session, _ = _catalog_session(functions=functions)

    with pytest.raises(PermissionError) as exc:
        await recovery_cli._validate_database_session(session, read_only=False)

    assert getattr(exc.value, "operation", None) == "table_privilege_validation"
    assert "EXECUTE privilege" in str(exc.value)


@pytest.mark.asyncio
async def test_dry_run_does_not_require_update_privileges(monkeypatch):
    monkeypatch.setattr(settings, "APP_DB_USER", "storm_app")
    tables = [
        (tbl, True, True, True, False, False, False)
        for tbl in recovery_cli.REQUIRED_RLS_TABLES
    ]
    session, _ = _catalog_session(tables=tables)

    await recovery_cli._validate_database_session(session, read_only=True)


@pytest.mark.asyncio
async def test_schema_contract_rejects_pre_0025_policies_and_missing_privileges(monkeypatch):
    monkeypatch.setattr(settings, "APP_DB_USER", "storm_app")

    stale_policies = [
        pair for pair in recovery_cli.REQUIRED_POLICIES
        if pair != ("documents", "documents_worker_research_select_policy")
    ] + [("documents", "documents_worker_execution_policy")]
    stale_session, _ = _catalog_session(policies=stale_policies)
    with pytest.raises(RuntimeError) as stale_exc:
        await recovery_cli._validate_database_session(stale_session, read_only=True)
    assert getattr(stale_exc.value, "operation", None) == "schema_contract_validation"
    assert getattr(stale_exc.value, "category", None) == "schema_mismatch"

    denied_tables = [
        (tbl, True, True, tbl != "research_checkpoints", True, True, True)
        for tbl in recovery_cli.REQUIRED_RLS_TABLES
    ]
    denied_session, _ = _catalog_session(tables=denied_tables)
    with pytest.raises(PermissionError) as priv_exc:
        await recovery_cli._validate_database_session(denied_session, read_only=True)
    assert getattr(priv_exc.value, "operation", None) == "table_privilege_validation"
    assert getattr(priv_exc.value, "category", None) == "insufficient_privilege"

    super_session, _ = _catalog_session(rolsuper=True)
    with pytest.raises(PermissionError) as role_exc:
        await recovery_cli._validate_database_session(super_session, read_only=True)
    assert getattr(role_exc.value, "operation", None) == "role_identity_validation"
    assert getattr(role_exc.value, "category", None) == "role_validation_error"


@pytest.mark.asyncio
async def test_recovery_cli_emits_sanitized_operation_sqlstate_and_category_without_secrets(
    capsys, caplog
):
    secret_marker = "secret_credential_or_document_body"
    ticket_marker = "cap-ticket-should-not-leak"

    class _OrigPgError(Exception):
        sqlstate = "42501"

    db_exc = ProgrammingError(
        "SELECT * FROM sensitive_table WHERE token = :token",
        {"token": ticket_marker, "body": secret_marker},
        _OrigPgError("permission denied for secret"),
    )

    async def failing_run(_ws_id, _doc_id, *, execute, _stage_state=None):
        assert execute is False
        if _stage_state is not None:
            _stage_state["operation"] = "schema_contract_validation"
        raise db_exc

    args = recovery_cli.build_parser().parse_args([
        "--workspace-id", str(uuid.uuid4()),
        "--document-id", str(uuid.uuid4()),
        "--dry-run",
    ])
    with caplog.at_level(logging.ERROR, logger="storm_ai.documents.recovery"):
        with patch.object(recovery_cli, "run_recovery", side_effect=failing_run):
            exit_code = await recovery_cli._main(args)

    assert exit_code == 1
    out = capsys.readouterr().out
    assert "operation=schema_contract_validation" in out
    assert "category=insufficient_privilege" in out
    assert "sqlstate=42501" in out
    assert "error_type=ProgrammingError" in out
    assert "action=" in out
    assert secret_marker not in out
    assert ticket_marker not in out
    assert "sensitive_table" not in out
    assert "operation=schema_contract_validation" in caplog.text
    assert "sqlstate=42501" in caplog.text
    assert secret_marker not in caplog.text
    assert ticket_marker not in caplog.text
