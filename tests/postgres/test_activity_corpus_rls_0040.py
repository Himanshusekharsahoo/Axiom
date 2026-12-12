"""PostgreSQL regressions for migration 0040's narrow security fixes.

Run only against the isolated storm_ai_test database with its role URLs set.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.engine import make_url

from app.core.config import settings
from app.db.models.documents import Document, DocumentChunk, DocumentProjectAssociation
from app.db.models.identity import RefreshTokenRecord, User
from app.db.models.research import ResearchJob
from app.db.models.research_execution import ResearchExecutionConfig, ResearchExecutionCorpusDocument
from app.db.models.projects import Project
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.db.session import set_account_context, set_workspace_context
from app.modules.research.schemas import ResearchJobCreate
from app.modules.research.service import ResearchService, _build_native_execution_snapshot
from app.core.exceptions import NotFoundError
from _isolated_workspace_context import read_isolated_workspace_hmac, set_isolated_workspace_context


APP_URL = os.getenv("STORM_DEF02_APP_DATABASE_URL")
ADMIN_URL = os.getenv("STORM_DEF02_ADMIN_DATABASE_URL")
WORKER_URL = os.getenv("STORM_SECURITY_WORKER_DATABASE_URL")
DISPATCHER_URL = os.getenv("STORM_SECURITY_DISPATCHER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not all((APP_URL, ADMIN_URL, WORKER_URL, DISPATCHER_URL)),
    reason="Set isolated app, admin, worker, and dispatcher PostgreSQL role URLs",
)


def _require_test_endpoint(url: str) -> None:
    parsed = make_url(url)
    assert (parsed.host, parsed.port, parsed.database) == (
        "127.0.0.1", 55432, "storm_ai_test"
    ), "Refusing migration 0040 regression against a non-disposable database"


@pytest.mark.asyncio
async def test_activity_claim_helper_is_narrow_and_invoker_trigger_stays_restricted():
    for url in (APP_URL, ADMIN_URL, WORKER_URL, DISPATCHER_URL):
        _require_test_endpoint(url)
    admin = create_async_engine(ADMIN_URL, poolclass=NullPool)
    worker = create_async_engine(WORKER_URL, poolclass=NullPool)
    app = create_async_engine(APP_URL, poolclass=NullPool)
    dispatcher = create_async_engine(DISPATCHER_URL, poolclass=NullPool)
    try:
        async with admin.connect() as conn:
            assert await conn.scalar(text("SELECT current_database()")) == "storm_ai_test"
            helper = await conn.execute(text("""
                SELECT p.prosecdef, pg_catalog.pg_get_userbyid(p.proowner),
                       p.proconfig, p.proacl::text
                  FROM pg_catalog.pg_proc p
                 WHERE p.oid = 'public.validate_document_activity_claim(uuid,uuid,text)'::regprocedure
            """))
            prosecdef, owner, config, acl = helper.one()
            assert prosecdef is True and owner == "storm_schema_owner"
            assert "search_path=pg_catalog, public, pg_temp" in config
            assert "storm_worker=X" in acl
            assert "storm_app=X" not in acl and "storm_dispatcher=X" not in acl
            assert await conn.scalar(text("""
                SELECT NOT EXISTS (
                    SELECT 1 FROM pg_catalog.aclexplode(p.proacl) AS acl
                     WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'
                )
                  FROM pg_catalog.pg_proc p
                 WHERE p.oid = 'public.validate_document_activity_claim(uuid,uuid,text)'::regprocedure
            """)) is True
            trigger = await conn.execute(text("""
                SELECT p.prosecdef, pg_catalog.pg_get_userbyid(p.proowner), p.proconfig
                  FROM pg_catalog.pg_proc p
                 WHERE p.oid = 'public.validate_activity_event_insert()'::regprocedure
            """))
            trigger_definer, trigger_owner, trigger_config = trigger.one()
            assert trigger_definer is False and trigger_owner == "storm_schema_owner"
            assert "search_path=pg_catalog, public, pg_temp" in trigger_config
            for role in ("storm_app", "storm_worker", "storm_dispatcher"):
                assert await conn.scalar(text(
                    "SELECT pg_catalog.has_schema_privilege(:role, 'private_security', 'USAGE')"
                ), {"role": role}) is False
            assert await conn.scalar(text("""
                SELECT pg_catalog.has_function_privilege(
                    'storm_app', 'public.validate_document_activity_claim(uuid,uuid,text)', 'EXECUTE'
                )
            """)) is False
            assert await conn.scalar(text("""
                SELECT pg_catalog.has_function_privilege(
                    'storm_dispatcher', 'public.validate_document_activity_claim(uuid,uuid,text)', 'EXECUTE'
                )
            """)) is False
            for table in ("projects", "workspaces"):
                row_security, force_row_security = (await conn.execute(text("""
                    SELECT c.relrowsecurity, c.relforcerowsecurity
                      FROM pg_catalog.pg_class c
                      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public' AND c.relname = :table
                """), {"table": table})).one()
                assert row_security and force_row_security
                policy = (await conn.execute(text("""
                    SELECT roles, qual, with_check
                      FROM pg_catalog.pg_policies
                     WHERE schemaname = 'public' AND tablename = :table
                       AND policyname = :policy
                """), {
                    "table": table,
                    "policy": f"{table}_owner_workspace_update_policy",
                })).one()
                assert "storm_schema_owner" in policy.roles
                assert "storm_app" in policy.qual and "current_authorized_workspace_id" in policy.qual
                assert "storm_app" in policy.with_check and "current_authorized_workspace_id" in policy.with_check
        async with worker.begin() as conn:
            assert await conn.scalar(text("""
                SELECT public.validate_document_activity_claim(
                    :workspace_id, :document_id, 'document.indexed'
                )
            """), {"workspace_id": uuid.uuid4(), "document_id": uuid.uuid4()}) is False
        async with app.begin() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("""
                    SELECT public.validate_document_activity_claim(
                        :workspace_id, :document_id, 'document.indexed'
                    )
                """), {"workspace_id": uuid.uuid4(), "document_id": uuid.uuid4()})
        async with dispatcher.begin() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text("""
                    SELECT public.validate_document_activity_claim(
                        :workspace_id, :document_id, 'document.indexed'
                    )
                """), {"workspace_id": uuid.uuid4(), "document_id": uuid.uuid4()})
        for engine in (app, worker, dispatcher):
            async with engine.begin() as conn:
                with pytest.raises(DBAPIError):
                    await conn.execute(text(
                        "SELECT 1 FROM private_security.document_claim_sessions LIMIT 0"
                    ))
    finally:
        await dispatcher.dispose()
        await app.dispose()
        await worker.dispose()
        await admin.dispose()


@pytest.mark.asyncio
async def test_signed_app_can_capture_active_project_corpus_without_direct_update_grants(monkeypatch):
    for url in (APP_URL, ADMIN_URL):
        _require_test_endpoint(url)
    key_id, secret_hex = await read_isolated_workspace_hmac(ADMIN_URL)
    monkeypatch.setattr(settings, "DATABASE_RLS_HMAC_SECRET", secret_hex)
    monkeypatch.setattr(settings, "DATABASE_RLS_KEY_ID", key_id)
    admin = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_sessions = async_sessionmaker(admin, expire_on_commit=False)
    app_connection = await app_engine.connect()
    app_transaction = await app_connection.begin()
    app_sessions = async_sessionmaker(
        app_connection, expire_on_commit=False, autoflush=False,
        join_transaction_mode="create_savepoint",
    )
    user_id, workspace_id, other_workspace_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    account_session_id = uuid.uuid4()
    project_id, foreign_project_id, inactive_project_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    eligible_document_id, incomplete_document_id = uuid.uuid4(), uuid.uuid4()
    job_ids = []
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", True)
    try:
        async with admin_sessions() as session:
            session.add_all([
                User(id=user_id, email=f"migration-0040-{user_id.hex}@example.test",
                     hashed_password="unused", is_active=True, is_verified=True),
                RefreshTokenRecord(
                    user_id=user_id,
                    family_id=account_session_id,
                    token_hash=uuid.uuid4().hex * 2,
                    expires_at=datetime.now(timezone.utc) + timedelta(days=7),
                ),
                Workspace(id=workspace_id, name="Migration 0040", slug=f"m0040-{workspace_id.hex}"),
                Workspace(id=other_workspace_id, name="Migration 0040 other",
                          slug=f"m0040-other-{other_workspace_id.hex}"),
                WorkspaceMember(id=uuid.uuid4(), workspace_id=workspace_id, user_id=user_id,
                                role="researcher", is_active=True),
                Project(id=project_id, workspace_id=workspace_id, name="Active project"),
                Project(id=foreign_project_id, workspace_id=other_workspace_id, name="Foreign project"),
                Project(id=inactive_project_id, workspace_id=workspace_id, name="Inactive project",
                        deleted_at=datetime.now(timezone.utc)),
            ])
            await session.commit()
            session.add_all([
                Document(
                    id=eligible_document_id, workspace_id=workspace_id, project_id=project_id,
                    title="Eligible source", original_filename="eligible.txt", file_type="txt",
                    s3_key=f"test/{eligible_document_id}.txt", parsing_status="pending",
                ),
                Document(
                    id=incomplete_document_id, workspace_id=workspace_id, project_id=project_id,
                    title="Incomplete source", original_filename="incomplete.txt", file_type="txt",
                    s3_key=f"test/{incomplete_document_id}.txt", parsing_status="pending",
                ),
                DocumentProjectAssociation(
                    workspace_id=workspace_id, project_id=project_id, document_id=eligible_document_id,
                ),
                DocumentProjectAssociation(
                    workspace_id=workspace_id, project_id=project_id, document_id=incomplete_document_id,
                ),
                DocumentChunk(
                    id=uuid.uuid4(), workspace_id=workspace_id, document_id=eligible_document_id,
                    chunk_index=0, chunk_text="Eligible captured evidence.", token_count=4,
                ),
                DocumentChunk(
                    id=uuid.uuid4(), workspace_id=workspace_id, document_id=incomplete_document_id,
                    chunk_index=0, chunk_text="Incomplete evidence is excluded.", token_count=5,
                ),
            ])
            await session.commit()

        async with admin.begin() as conn:
            await set_isolated_workspace_context(conn, workspace_id, ADMIN_URL)
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            await conn.execute(text(
                "UPDATE public.documents SET parsing_status = 'completed' WHERE id = :doc_id"
            ), {"doc_id": eligible_document_id})
            await conn.execute(text(
                "UPDATE public.documents SET parsing_status = 'processing' WHERE id = :doc_id"
            ), {"doc_id": incomplete_document_id})

        async with app_sessions() as session:
            await set_workspace_context(session, workspace_id)
            await set_account_context(
                session,
                user_id=user_id,
                session_id=account_session_id,
                token_version=1,
                access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            user = User(id=user_id, email=f"migration-0040-{user_id.hex}@example.test",
                        hashed_password="unused", is_active=True, is_verified=True)
            created = await ResearchService.create_research_job_atomic(
                session, workspace_id, user,
                ResearchJobCreate(project_id=project_id, topic="0040 scoped corpus capture", engine_type="native"),
            )
            job_id = created.id
            job_ids.append(job_id)
            await set_workspace_context(session, workspace_id)
            corpus_count = await session.scalar(text("""
                SELECT count(*) FROM public.research_execution_corpora
                 WHERE workspace_id = :workspace_id AND research_job_id = :job_id
            """), {"workspace_id": workspace_id, "job_id": job_id})
            assert corpus_count == 1
            corpus_document_ids = list((await session.scalars(
                select(ResearchExecutionCorpusDocument.document_id).where(
                    ResearchExecutionCorpusDocument.workspace_id == workspace_id,
                    ResearchExecutionCorpusDocument.research_job_id == job_id,
                )
            )).all())
            assert corpus_document_ids == [eligible_document_id]

        # Edit Research submits a new job through this same creation contract.
        async with app_sessions() as session:
            await set_workspace_context(session, workspace_id)
            await set_account_context(
                session,
                user_id=user_id,
                session_id=account_session_id,
                token_version=1,
                access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            edited = await ResearchService.create_research_job_atomic(
                session, workspace_id, user,
                ResearchJobCreate(project_id=project_id, topic="0040 edited topic", engine_type="native"),
            )
            edit_job_id = edited.id
            job_ids.append(edit_job_id)
            assert edit_job_id != job_id
            await set_workspace_context(session, workspace_id)
            assert await session.scalar(text("""
                SELECT count(*) FROM public.research_execution_corpora
                 WHERE workspace_id = :workspace_id AND research_job_id = :job_id
            """), {"workspace_id": workspace_id, "job_id": edit_job_id}) == 1
            edit_corpus_document_ids = list((await session.scalars(
                select(ResearchExecutionCorpusDocument.document_id).where(
                    ResearchExecutionCorpusDocument.workspace_id == workspace_id,
                    ResearchExecutionCorpusDocument.research_job_id == edit_job_id,
                )
            )).all())
            assert edit_corpus_document_ids == [eligible_document_id]
        async with app_sessions() as session:
            await set_workspace_context(session, workspace_id)
            await set_account_context(
                session,
                user_id=user_id,
                session_id=account_session_id,
                token_version=1,
                access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            with pytest.raises(NotFoundError):
                await ResearchService.create_research_job_atomic(
                    session, workspace_id, user,
                    ResearchJobCreate(project_id=foreign_project_id,
                                      topic="cross-workspace project rejected", engine_type="native"),
                )
            await session.rollback()

        async with app_sessions() as session:
            await set_workspace_context(session, workspace_id)
            await set_account_context(
                session,
                user_id=user_id,
                session_id=account_session_id,
                token_version=1,
                access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            with pytest.raises(NotFoundError):
                await ResearchService.create_research_job_atomic(
                    session, workspace_id, user,
                    ResearchJobCreate(project_id=inactive_project_id,
                                      topic="inactive project rejected", engine_type="native"),
                )
            await session.rollback()

        async with app_sessions() as session:
            with pytest.raises(NotFoundError):
                await ResearchService.create_research_job_atomic(
                    session, workspace_id, user,
                    ResearchJobCreate(project_id=project_id,
                                      topic="missing signed context rejected", engine_type="native"),
                )
            await session.rollback()

        async with app_engine.connect() as conn:
            assert await conn.scalar(text("""
                SELECT pg_catalog.has_table_privilege('storm_worker', 'public.projects', 'UPDATE')
                    OR pg_catalog.has_any_column_privilege('storm_worker', 'public.projects', 'UPDATE')
            """)) is False
            assert await conn.scalar(text("""
                SELECT pg_catalog.has_table_privilege('storm_worker', 'public.workspaces', 'UPDATE')
                    OR pg_catalog.has_any_column_privilege('storm_worker', 'public.workspaces', 'UPDATE')
            """)) is False
    finally:
        if app_transaction.is_active:
            await app_transaction.rollback()
        await app_connection.close()
        async with admin.begin() as conn:
            for cleanup_job_id in job_ids:
                await conn.execute(text("DELETE FROM public.outbox_events WHERE aggregate_id = :job_id"),
                                   {"job_id": cleanup_job_id})
                await conn.execute(text("DELETE FROM public.activity_events WHERE resource_id = :job_id"),
                                   {"job_id": cleanup_job_id})
                await conn.execute(text("DELETE FROM public.research_execution_corpus_documents WHERE research_job_id = :job_id"),
                                   {"job_id": cleanup_job_id})
                await conn.execute(text("DELETE FROM public.research_execution_corpora WHERE research_job_id = :job_id"),
                                   {"job_id": cleanup_job_id})
                await conn.execute(text("DELETE FROM public.research_execution_configs WHERE research_job_id = :job_id"),
                                   {"job_id": cleanup_job_id})
                await conn.execute(text("DELETE FROM public.research_jobs WHERE id = :job_id"), {"job_id": cleanup_job_id})
            await conn.execute(text(
                "DELETE FROM public.document_project_associations WHERE document_id IN (:eligible, :incomplete)"
            ), {"eligible": eligible_document_id, "incomplete": incomplete_document_id})
            await set_isolated_workspace_context(conn, workspace_id, ADMIN_URL)
            await conn.execute(text("SET LOCAL ROLE storm_schema_owner"))
            await conn.execute(text(
                "DELETE FROM public.documents WHERE id IN (:eligible, :incomplete)"
            ), {"eligible": eligible_document_id, "incomplete": incomplete_document_id})
            await conn.execute(text("RESET ROLE"))
            await conn.execute(text("DELETE FROM public.workspace_members WHERE workspace_id IN (:ws, :other_ws)"),
                               {"ws": workspace_id, "other_ws": other_workspace_id})
            await conn.execute(text("DELETE FROM public.projects WHERE id IN (:project, :foreign_project)"),
                               {"project": project_id, "foreign_project": foreign_project_id})
            await conn.execute(text("DELETE FROM public.workspaces WHERE id IN (:ws, :other_ws)"),
                               {"ws": workspace_id, "other_ws": other_workspace_id})
            await conn.execute(text("DELETE FROM public.users WHERE id = :user_id"), {"user_id": user_id})
        await app_engine.dispose()
        await admin.dispose()


@pytest.mark.asyncio
async def test_corpus_capture_rejects_missing_or_mismatched_execution_configuration(monkeypatch):
    for url in (APP_URL, ADMIN_URL):
        _require_test_endpoint(url)
    key_id, secret_hex = await read_isolated_workspace_hmac(ADMIN_URL)
    monkeypatch.setattr(settings, "DATABASE_RLS_HMAC_SECRET", secret_hex)
    monkeypatch.setattr(settings, "DATABASE_RLS_KEY_ID", key_id)
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", True)
    admin = create_async_engine(ADMIN_URL, poolclass=NullPool)
    app_engine = create_async_engine(APP_URL, poolclass=NullPool)
    admin_sessions = async_sessionmaker(admin, expire_on_commit=False)
    app_sessions = async_sessionmaker(app_engine, expire_on_commit=False)
    workspace_id, foreign_workspace_id = uuid.uuid4(), uuid.uuid4()
    project_id, foreign_project_id = uuid.uuid4(), uuid.uuid4()
    missing_config_job_id, mismatched_config_job_id = uuid.uuid4(), uuid.uuid4()
    mismatched_snapshot = _build_native_execution_snapshot(
        workspace_id=workspace_id,
        project_id=foreign_project_id,
        job_id=mismatched_config_job_id,
        topic="mismatched execution config",
        parameters={},
    )
    try:
        async with admin_sessions() as session:
            session.add_all([
                Workspace(id=workspace_id, name="Corpus config", slug=f"cc-{workspace_id.hex}"),
                Workspace(id=foreign_workspace_id, name="Corpus config foreign",
                          slug=f"ccf-{foreign_workspace_id.hex}"),
                Project(id=project_id, workspace_id=workspace_id, name="Corpus project"),
                Project(id=foreign_project_id, workspace_id=foreign_workspace_id,
                        name="Foreign corpus project"),
                ResearchJob(
                    id=missing_config_job_id, workspace_id=workspace_id, project_id=project_id,
                    idempotency_key=f"missing-config-{missing_config_job_id.hex}",
                    topic="missing execution config", engine_type="native",
                    requires_document_corpus=True, status="queued",
                ),
                ResearchJob(
                    id=mismatched_config_job_id, workspace_id=workspace_id, project_id=project_id,
                    idempotency_key=f"mismatched-config-{mismatched_config_job_id.hex}",
                    topic="mismatched execution config", engine_type="native",
                    requires_document_corpus=True, status="queued",
                ),
            ])
            await session.commit()

        # Persist job and parent rows first so this reaches the target function's
        # configuration-identity validation rather than failing an immediate FK.
        async with admin_sessions() as session:
            session.add(ResearchExecutionConfig(
                workspace_id=workspace_id,
                research_job_id=mismatched_config_job_id,
                schema_version=mismatched_snapshot.schema_version,
                engine_type=mismatched_snapshot.engine_type,
                config_json=mismatched_snapshot.model_dump(mode="json"),
                config_sha256=mismatched_snapshot.config_sha256,
            ))
            await session.commit()

        for job_id in (missing_config_job_id, mismatched_config_job_id):
            async with app_sessions() as session:
                await set_workspace_context(session, workspace_id)
                with pytest.raises(DBAPIError, match="execution configuration is missing or inconsistent"):
                    await session.execute(text(
                        "SELECT public.capture_research_execution_corpus("
                        ":workspace_id, :job_id, :project_id)"
                    ), {
                        "workspace_id": workspace_id,
                        "job_id": job_id,
                        "project_id": project_id,
                    })
                await session.rollback()

        async with admin.connect() as conn:
            assert await conn.scalar(text("""
                SELECT count(*) FROM public.research_execution_corpora
                 WHERE workspace_id = :workspace_id
                   AND research_job_id IN (:missing_id, :mismatched_id)
            """), {
                "workspace_id": workspace_id,
                "missing_id": missing_config_job_id,
                "mismatched_id": mismatched_config_job_id,
            }) == 0
    finally:
        async with admin.begin() as conn:
            for job_id in (missing_config_job_id, mismatched_config_job_id):
                await conn.execute(text(
                    "DELETE FROM public.research_execution_configs WHERE workspace_id = :ws AND research_job_id = :job"
                ), {"ws": workspace_id, "job": job_id})
                await conn.execute(text(
                    "DELETE FROM public.research_jobs WHERE workspace_id = :ws AND id = :job"
                ), {"ws": workspace_id, "job": job_id})
            await conn.execute(text(
                "DELETE FROM public.projects WHERE id IN (:project, :foreign_project)"
            ), {"project": project_id, "foreign_project": foreign_project_id})
            await conn.execute(text(
                "DELETE FROM public.workspaces WHERE id IN (:ws, :foreign_ws)"
            ), {"ws": workspace_id, "foreign_ws": foreign_workspace_id})
        await app_engine.dispose()
        await admin.dispose()
