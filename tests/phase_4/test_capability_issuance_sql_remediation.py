"""Regression tests for J-05 secure capability issuer JSON->JSONB SQL fix and recovery."""

from __future__ import annotations

import hashlib
import hmac as py_hmac
import importlib.util
import io
import json
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import JSON, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.worker_capability import WorkerExecutionCapability
from app.db.models.documents import Document, DocumentProjectAssociation
from app.db.models.outbox import OutboxEvent
from app.modules.documents.service import DocumentService
from app.services.outbox_dispatcher import OutboxDispatcherService
from app.services.storage import DocumentStorageService

_MIGRATION_0026_PATH = Path("alembic/versions/0026_fix_capability_issuer_jsonb.py")
_PG_CAPABILITY_TEST_ENV = (
    "STORM_PG_CAPABILITY_TEST_ADMIN_URL",
    "STORM_PG_CAPABILITY_TEST_DISPATCHER_URL",
)


def _load_migration_0026():
    spec = importlib.util.spec_from_file_location("migration_0026", _MIGRATION_0026_PATH.resolve())
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _build_signed_ticket(claims: dict) -> str:
    payload_bytes = json.dumps(claims, separators=(",", ":")).encode("utf-8")
    payload_hex = payload_bytes.hex()
    # Match WorkerExecutionCapability.from_database_ticket format (<payload_hex>.<64-hex-hmac>).
    sig = py_hmac.new(
        hashlib.sha256(b"test-signing-key").digest(),
        f"storm-worker-ticket:v1:{payload_hex}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    # Ensure base64/text clean check
    assert len(sig) == 64
    return f"{payload_hex}.{sig}"


def test_forward_migration_0026_descends_cleanly_from_0025_and_preserves_security_contract():
    """Verify linear Alembic head, JSON payload column preservation, and SQL fix scope."""
    script_dir = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = script_dir.get_heads()
    assert heads == ["0026_fix_capability_issuer_jsonb"]
    rev = script_dir.get_revision("0026_fix_capability_issuer_jsonb")
    assert rev.down_revision == "0025_fence_worker_documents_to_job_corpus"

    # ORM OutboxEvent.payload remains JSON (no whole-column type rewrite required).
    assert isinstance(OutboxEvent.__table__.columns["payload"].type, JSON)

    mig = _load_migration_0026()
    sql = mig._POST_0026_ISSUE_CAPABILITY_SQL
    assert "v_payload_jsonb jsonb;" in sql
    assert "v_payload_jsonb := v_event.payload::jsonb;" in sql
    assert "IF v_payload_jsonb ? 'checkpoint_restore' THEN" in sql
    assert "v_event.payload ?" not in sql
    assert "SECURITY DEFINER" in sql
    assert "SET search_path = pg_catalog, public, private_security, pg_temp" in sql

    executed: list[str] = []
    mock_op = MagicMock()
    mock_op.get_bind.return_value.dialect.name = "postgresql"
    mock_op.execute.side_effect = executed.append

    original_op = mig.op
    try:
        mig.op = mock_op
        mig.upgrade()
        upgrade_sql = "\n".join(executed)
        assert "OWNER TO storm_schema_owner" in upgrade_sql
        assert "REVOKE ALL ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) FROM PUBLIC, storm_app, storm_worker" in upgrade_sql
        assert "GRANT EXECUTE ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) TO storm_dispatcher" in upgrade_sql
        assert "ALTER TABLE" not in upgrade_sql

        executed.clear()
        mig.downgrade()
        downgrade_sql = "\n".join(executed)
        assert "CREATE OR REPLACE FUNCTION public.issue_worker_execution_capability" in downgrade_sql
        assert "GRANT EXECUTE ON FUNCTION public.issue_worker_execution_capability(uuid,uuid) TO storm_dispatcher" in downgrade_sql
    finally:
        mig.op = original_op


@pytest.mark.asyncio
async def test_dispatcher_capability_issuance_enforces_scope_and_task_binding(monkeypatch):
    """Verify OutboxDispatcherService accepts matching doc/job capabilities and rejects mismatches."""
    monkeypatch.setattr(settings, "WORKER_REQUIRE_JOB_CAPABILITY", True)
    workspace_id = uuid.uuid4()
    other_workspace_id = uuid.uuid4()
    project_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    event_id = uuid.uuid4()
    other_id = uuid.uuid4()
    now = int(time.time())

    def _base_claims(task_id: str, *, purpose: str, ws: uuid.UUID, eid: uuid.UUID) -> dict:
        base = {
            "v": 1,
            "aud": "storm_worker",
            "purpose": purpose,
            "workspace_id": str(ws),
            "project_id": str(project_id),
            "document_id": str(doc_id) if purpose == "document_ingest" else None,
            "job_id": str(job_id) if purpose == "research_job" else None,
            "event_id": str(eid),
            "generation": 1,
            "origin": "document_ingest" if purpose == "document_ingest" else "initial",
            "task_id": task_id,
            "key_id": "k1",
            "iat": now,
            "exp": now + 86400,
            "nonce": "0123456789abcdef",
        }
        return base

    async def _call_issue(claims_builder, aggregate_type: str, event_type: str, aggregate_id: uuid.UUID):
        async def scalar(_stmt, params):
            claims = claims_builder(params["task_id"])
            return _build_signed_ticket(claims) if claims is not None else None

        session = SimpleNamespace(
            bind=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
            scalar=AsyncMock(side_effect=scalar),
        )
        return await OutboxDispatcherService._issue_worker_capability(
            session, event_id, aggregate_type, event_type, aggregate_id, workspace_id
        )

    # 1. Valid document ingestion capability issuance
    tid, tok = await _call_issue(
        lambda tid: _base_claims(tid, purpose="document_ingest", ws=workspace_id, eid=event_id),
        "documents",
        "document.ingest",
        doc_id,
    )
    assert uuid.UUID(tid)
    assert len(tok) > 64

    # 2. Valid research execution capability issuance
    tid_job, tok_job = await _call_issue(
        lambda tid: _base_claims(tid, purpose="research_job", ws=workspace_id, eid=event_id),
        "research_jobs",
        "job.dispatch",
        job_id,
    )
    assert uuid.UUID(tid_job)
    assert len(tok_job) > 64

    # 3. Cross-workspace mismatch rejected
    with pytest.raises(PermissionError):
        await _call_issue(
            lambda tid: _base_claims(tid, purpose="document_ingest", ws=other_workspace_id, eid=event_id),
            "documents",
            "document.ingest",
            doc_id,
        )

    # 4. Invalid document/job scope or mismatched event/task rejected
    for mutator in (
        lambda c: {**c, "document_id": str(other_id)},
        lambda c: {**c, "event_id": str(other_id)},
        lambda c: {**c, "task_id": str(other_id)},
        lambda c: {**c, "purpose": "research_job", "job_id": str(job_id), "document_id": None, "generation": 1},
    ):
        with pytest.raises(PermissionError):
            await _call_issue(
                lambda tid, fn=mutator: fn(_base_claims(tid, purpose="document_ingest", ws=workspace_id, eid=event_id)),
                "documents",
                "document.ingest",
                doc_id,
            )

    with pytest.raises(PermissionError):
        await _call_issue(lambda _tid: None, "documents", "document.ingest", doc_id)


@pytest.mark.asyncio
async def test_failed_recovery_outbox_event_is_preserved_and_allows_fresh_recovery(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    monkeypatch,
    tmp_path: Path,
):
    """Verify terminal Dispatcher publication failure does not block a fresh recovery event."""
    user = await create_user_helper(email=f"failed-recovery-{uuid.uuid4()}@example.com")
    workspace, project = await create_workspace_and_project_helper(user)
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    document_id = uuid.uuid4()
    s3_key = DocumentStorageService.get_canonical_s3_key(
        workspace.id, project.id, document_id, ".txt"
    )
    _, _, checksum, size = DocumentStorageService.save_document_stream(
        stream=io.BytesIO(b"Preserved source for subsequent recovery."),
        workspace_id=workspace.id,
        project_id=project.id,
        document_id=document_id,
        original_filename="failed-retry.txt",
    )
    document = Document(
        id=document_id,
        workspace_id=workspace.id,
        project_id=project.id,
        title="Failed Event Document",
        original_filename="failed-retry.txt",
        file_type="txt",
        s3_key=s3_key,
        sha256_checksum=checksum,
        file_size_bytes=size,
        parsing_status="pending",
    )
    association = DocumentProjectAssociation(
        workspace_id=workspace.id, project_id=project.id, document_id=document_id
    )
    terminal_failed_event = OutboxEvent(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        aggregate_type="documents",
        aggregate_id=document_id,
        event_type="document.ingest",
        payload={"document_id": str(document_id), "workspace_id": str(workspace.id)},
        status="failed",
        retry_count=settings.OUTBOX_MAX_RETRIES,
        last_error="(ProgrammingError) operator does not exist: json ? unknown",
        authorized_task_id=None,
    )
    db_session.add_all([document, association, terminal_failed_event])
    await db_session.commit()

    dry_run_result = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document_id, execute=False
    )
    assert dry_run_result.outcome == "eligible"

    exec_result = await DocumentService.recover_document_ingestion(
        db_session, workspace.id, document_id, execute=True
    )
    assert exec_result.outcome == "event_created"
    assert exec_result.outbox_event_id is not None
    assert exec_result.outbox_event_id != terminal_failed_event.id

    # Original failed event remains unmodified in audit history; new event is cleanly pending.
    preserved_failed = await db_session.get(OutboxEvent, terminal_failed_event.id)
    fresh_event = await db_session.get(OutboxEvent, exec_result.outbox_event_id)
    assert preserved_failed is not None and preserved_failed.status == "failed"
    assert preserved_failed.retry_count == settings.OUTBOX_MAX_RETRIES
    assert fresh_event is not None and fresh_event.status == "pending"
    assert fresh_event.authorized_task_id is None
    assert await db_session.scalar(
        select(func.count()).select_from(OutboxEvent).where(OutboxEvent.aggregate_id == document_id)
    ) == 2


def _pg_capability_urls_configured() -> bool:
    return all(os.environ.get(name) for name in _PG_CAPABILITY_TEST_ENV)


@pytest.mark.asyncio
@pytest.mark.skipif(
    not _pg_capability_urls_configured(),
    reason="PostgreSQL capability regression suite requires dedicated admin/dispatcher test URLs.",
)
async def test_postgresql_issue_worker_execution_capability_with_json_payloads():
    """Live PostgreSQL verification contract covering 0026 replacement & security attributes."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import create_async_engine

    admin_engine = create_async_engine(os.environ["STORM_PG_CAPABILITY_TEST_ADMIN_URL"])
    dispatcher_engine = create_async_engine(os.environ["STORM_PG_CAPABILITY_TEST_DISPATCHER_URL"])

    try:
        async with admin_engine.begin() as conn:
            col_type = await conn.scalar(
                text(
                    "SELECT pg_catalog.format_type(a.atttypid, a.atttypmod) "
                    "FROM pg_catalog.pg_attribute a "
                    "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
                    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = 'outbox_events' AND a.attname = 'payload'"
                )
            )
            assert col_type == "json"

            meta = (
                await conn.execute(
                    text(
                        "SELECT r.rolname, p.prosecdef, "
                        "pg_catalog.has_function_privilege('storm_dispatcher', p.oid, 'EXECUTE'), "
                        "pg_catalog.has_function_privilege('storm_app', p.oid, 'EXECUTE'), "
                        "pg_catalog.has_function_privilege('storm_worker', p.oid, 'EXECUTE') "
                        "FROM pg_catalog.pg_proc AS p "
                        "JOIN pg_catalog.pg_roles AS r ON r.oid = p.proowner "
                        "JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace "
                        "WHERE n.nspname = 'public' AND p.proname = 'issue_worker_execution_capability'"
                    )
                )
            ).one()
            assert meta[0] == "storm_schema_owner"
            assert meta[1] is True
            assert meta[2] is True
            assert meta[3] is False
            assert meta[4] is False

        async with dispatcher_engine.begin() as dconn:
            with pytest.raises(DBAPIError) as missing_args:
                await dconn.execute(
                    text("SELECT public.issue_worker_execution_capability(NULL, :tid)"),
                    {"tid": str(uuid.uuid4())},
                )
            assert getattr(missing_args.value.orig, "sqlstate", None) == "22023"

            with pytest.raises(DBAPIError) as unclaimed:
                await dconn.execute(
                    text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                    {"eid": str(uuid.uuid4()), "tid": str(uuid.uuid4())},
                )
            assert getattr(unclaimed.value.orig, "sqlstate", None) == "42501"
    finally:
        await dispatcher_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.skipif(
    not _pg_capability_urls_configured(),
    reason="PostgreSQL end-to-end JSON payload issuance requires dedicated test fixture IDs.",
)
async def test_postgresql_json_payload_variants_issue_and_reject_as_expected():
    """Verify JSON-typed outbox payloads across valid, missing-key, JSON null, and malformed restore cases."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import create_async_engine

    doc_event_id = os.environ.get("STORM_PG_TEST_DOC_PROCESSING_EVENT_ID")
    job_event_id = os.environ.get("STORM_PG_TEST_JOB_PROCESSING_EVENT_ID")
    if not (doc_event_id and job_event_id):
        pytest.skip("Set STORM_PG_TEST_DOC_PROCESSING_EVENT_ID and STORM_PG_TEST_JOB_PROCESSING_EVENT_ID for live payload variants.")

    admin_engine = create_async_engine(os.environ["STORM_PG_CAPABILITY_TEST_ADMIN_URL"])
    dispatcher_engine = create_async_engine(os.environ["STORM_PG_CAPABILITY_TEST_DISPATCHER_URL"])

    try:
        doc_task_id = uuid.uuid4()
        job_task_id = uuid.uuid4()
        async with dispatcher_engine.begin() as dconn:
            ticket = await dconn.scalar(
                text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                {"eid": doc_event_id, "tid": str(doc_task_id)},
            )
            capability = WorkerExecutionCapability.from_database_ticket(ticket)
            assert capability.claims.purpose == "document_ingest"
            assert capability.claims.event_id == uuid.UUID(doc_event_id)
            assert capability.claims.task_id == doc_task_id

            job_ticket = await dconn.scalar(
                text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                {"eid": job_event_id, "tid": str(job_task_id)},
            )
            job_cap = WorkerExecutionCapability.from_database_ticket(job_ticket)
            assert job_cap.claims.purpose == "research_job"
            assert job_cap.claims.event_id == uuid.UUID(job_event_id)
            assert job_cap.claims.task_id == job_task_id

        async with admin_engine.begin() as aconn:
            doc_binding = (
                await aconn.execute(
                    text(
                        "SELECT authorized_task_id, authorized_generation, capability_issued_at, capability_expires_at "
                        "FROM public.outbox_events WHERE id = :eid"
                    ),
                    {"eid": doc_event_id},
                )
            ).one()
            assert doc_binding[0] == doc_task_id
            assert doc_binding[1] is None
            assert doc_binding[2] is not None and doc_binding[3] > doc_binding[2]

            await aconn.execute(
                text("UPDATE public.outbox_events SET payload = '{\"checkpoint_restore\": null}'::json WHERE id = :eid"),
                {"eid": doc_event_id},
            )
        async with dispatcher_engine.begin() as dconn:
            with pytest.raises(DBAPIError) as bad_restore:
                await dconn.execute(
                    text("SELECT public.issue_worker_execution_capability(:eid, :tid)"),
                    {"eid": doc_event_id, "tid": str(uuid.uuid4())},
                )
            assert getattr(bad_restore.value.orig, "sqlstate", None) == "42501"
    finally:
        await dispatcher_engine.dispose()
        await admin_engine.dispose()
