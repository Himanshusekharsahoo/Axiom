"""Storm AI Document Domain Service with Atomic Outbox Ingestion."""

import logging
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, List, Literal, Optional, Tuple
from sqlalchemy import cast, exists, func, select, Text, update, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import DBAPIError

from app.core.exceptions import AuthorizationError, ConflictError, NotFoundError
from app.core.config import settings
from app.db.models.documents import Document, DocumentChunk, DocumentProjectAssociation
from app.db.models.identity import User
from app.db.models.outbox import OutboxEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.research_execution import ResearchExecutionCorpusDocument, ResearchCheckpoint
from app.db.models.citations import Citation
from app.db.session import set_workspace_context
from app.services.storage import DocumentStorageService, sanitize_filename
from app.modules.documents.cleanup_storage import DocumentCleanupStorage
from app.modules.activity import (
    ActivityActorType, ActivityCategory, ActivityEventInput, ActivityEventType,
    ActivityResourceType, append_activity_event,
)

logger = logging.getLogger("storm_ai.documents")


@dataclass(frozen=True)
class DocumentIngestionRecoveryResult:
    outcome: Literal[
        "eligible",
        "ineligible",
        "already_queued",
        "active_ingestion",
        "source_unavailable",
        "workspace_mismatch",
        "event_created",
    ]
    message: str
    outbox_event_id: Optional[uuid.UUID] = None


@dataclass(frozen=True)
class DocumentDeletionResult:
    document_id: uuid.UUID
    cleanup_operation_id: Optional[uuid.UUID] = None
    cleanup_status: Optional[str] = None
    associated_project_ids: Optional[List[uuid.UUID]] = None


class DocumentService:
    """Handles document upload, atomic outbox persistence, status queries, and chunk retrieval."""

    @staticmethod
    async def upload_document_atomic(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        user: User,
        stream: BinaryIO,
        filename: str,
        title: Optional[str] = None,
    ) -> Document:
        """Atomically persist a document to disk, create its database record, and enqueue ingestion via the Outbox."""
        # 1. Verify active project exists within the workspace (lock row on PG)
        p_stmt = select(Project).where(
            Project.id == project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        )
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            p_stmt = p_stmt.with_for_update()
        p_res = await session.execute(p_stmt)
        project = p_res.scalar_one_or_none()
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found in workspace")

        document_id = uuid.uuid4()
        clean_filename = sanitize_filename(filename)
        ext = Path(clean_filename).suffix.lower()
        file_type = ext.lstrip(".") if ext else "txt"
        doc_title = title.strip() if title and title.strip() else Path(clean_filename).stem

        # 2. Save file stream atomically to disk with size/magic-byte validation
        s3_key, file_path, sha256_checksum, total_bytes = DocumentStorageService.save_document_stream(
            stream=stream,
            workspace_id=workspace_id,
            project_id=project_id,
            document_id=document_id,
            original_filename=clean_filename,
        )

        committed = False
        try:
            # 3. Create Document record
            doc = Document(
                id=document_id,
                workspace_id=workspace_id,
                project_id=project_id,
                title=doc_title[:255],
                original_filename=clean_filename,
                file_type=file_type,
                s3_key=s3_key,
                sha256_checksum=sha256_checksum,
                file_size_bytes=total_bytes,
                parsing_status="pending",
            )
            session.add(doc)
            await session.flush()

            session.add(DocumentProjectAssociation(
                workspace_id=workspace_id, project_id=project_id, document_id=document_id
            ))

            # 4. Create OutboxEvent atomically in the same database transaction
            outbox_event = OutboxEvent(
                workspace_id=workspace_id,
                aggregate_type="documents",
                aggregate_id=doc.id,
                event_type="document.ingest",
                payload={
                    "document_id": str(doc.id),
                    "workspace_id": str(workspace_id),
                    "project_id": str(project_id),
                    "file_type": file_type,
                    "s3_key": s3_key,
                    "sha256_checksum": sha256_checksum,
                },
                status="pending",
            )
            session.add(outbox_event)
            await session.flush()
            if session.bind is None or session.bind.dialect.name != "postgresql":
                doc.active_ingestion_event_id = outbox_event.id
                doc.ingestion_generation = 1
                doc.active_ingestion_claim_id = None
                doc.ingestion_retry_count = 0
                doc.pending_ingestion_retry_token_hash = None

            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.DOCUMENTS,
                event_type=ActivityEventType.DOCUMENT_UPLOADED,
                occurred_at=doc.created_at or datetime.now(timezone.utc),
                actor_type=ActivityActorType.USER,
                actor_user_id=user.id,
                resource_type=ActivityResourceType.DOCUMENT,
                resource_id=doc.id,
                related_project_id=project_id,
                resource_label=doc.title or doc.original_filename,
                idempotency_key=uuid.uuid4(),
            ))

            # Re-verify active project prior to commit (serializes against concurrent project soft-delete)
            still_active = (
                await session.execute(
                    select(Project.id).where(
                        Project.id == project_id,
                        Project.workspace_id == workspace_id,
                        Project.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if still_active is None:
                await session.rollback()
                raise NotFoundError(f"Project '{project_id}' not found in workspace")

            # 5. Commit transaction
            await session.commit()
            committed = True
            await set_workspace_context(session, workspace_id)
            await session.refresh(doc)
            logger.info("Uploaded document %s with atomic outbox event %s", doc.id, outbox_event.id)
            return doc

        except Exception as exc:
            # Keep the file when the database commit succeeded; the row and outbox
            # event now refer to it even if a later refresh fails.
            if not committed:
                logger.error("Failed to persist document %s: %s; rolling back file", document_id, exc)
                DocumentStorageService.delete_document_file(workspace_id, project_id, document_id, ext)
            raise

    @staticmethod
    async def recover_document_ingestion(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        execute: bool,
    ) -> DocumentIngestionRecoveryResult:
        """Assess or enqueue one document for ingestion through the existing outbox.

        The execution path locks affected projects in stable order, then the document
        row, before checking eligibility and inserting an event. This matches existing
        project/document lock ordering and serializes concurrent recovery invocations.
        It never changes document status, chunks, associations, or historical events.
        """
        document_stmt = select(Document).where(
            Document.id == document_id,
            Document.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
        )
        bind = session.bind
        is_postgresql = bind is not None and bind.dialect.name == "postgresql"
        document = (await session.execute(document_stmt)).scalar_one_or_none()
        if document is None:
            # RLS intentionally makes missing and cross-workspace IDs indistinguishable.
            return DocumentIngestionRecoveryResult(
                "workspace_mismatch", "Document was not found in the specified workspace."
            )
        initial_project_id = document.project_id
        initial_association_ids = set((await session.execute(
            select(DocumentProjectAssociation.project_id).where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.document_id == document_id,
                DocumentProjectAssociation.deleted_at.is_(None),
            )
        )).scalars().all())
        projects_to_lock = initial_association_ids | {initial_project_id}
        project_stmt = select(Project.id).where(
            Project.workspace_id == workspace_id,
            Project.id.in_(sorted(projects_to_lock, key=str)),
        ).order_by(Project.id)
        if execute and is_postgresql:
            # Match project-first ordering used by research submission and document attachment.
            project_stmt = project_stmt.with_for_update()
        locked_projects = set((await session.execute(project_stmt)).scalars().all())
        if locked_projects != projects_to_lock:
            return DocumentIngestionRecoveryResult(
                "ineligible", "The origin project or an associated project is unavailable in this workspace."
            )

        if execute and is_postgresql:
            document_stmt = document_stmt.with_for_update()
        document = (await session.execute(document_stmt)).scalar_one_or_none()
        if document is None:
            return DocumentIngestionRecoveryResult(
                "workspace_mismatch", "Document was not found in the specified workspace."
            )
        if document.project_id != initial_project_id:
            return DocumentIngestionRecoveryResult(
                "ineligible", "The document's origin project changed during eligibility validation."
            )
        current_association_ids = set((await session.execute(
            select(DocumentProjectAssociation.project_id).where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.document_id == document_id,
                DocumentProjectAssociation.deleted_at.is_(None),
            )
        )).scalars().all())
        if current_association_ids != initial_association_ids:
            return DocumentIngestionRecoveryResult(
                "ineligible", "Project associations changed during eligibility validation; retry the check."
            )

        if document.parsing_status == "completed":
            return DocumentIngestionRecoveryResult("ineligible", "Completed documents cannot be recovered.")
        if document.parsing_status == "processing" or getattr(document, "active_ingestion_claim_id", None) is not None:
            return DocumentIngestionRecoveryResult("active_ingestion", "Document is already processing.")
        if document.parsing_status not in {"pending", "failed"}:
            return DocumentIngestionRecoveryResult("ineligible", "Document status is not eligible for recovery.")

        valid_association_projects = set((await session.execute(
            select(Project.id).where(
                Project.workspace_id == workspace_id,
                Project.id.in_(current_association_ids),
            )
        )).scalars().all()) if current_association_ids else set()
        if current_association_ids != valid_association_projects:
            return DocumentIngestionRecoveryResult(
                "ineligible", "A project association does not match the document workspace."
            )

        try:
            source_path = DocumentStorageService.resolve_existing_document_path(
                workspace_id,
                document.project_id,
                document.id,
                document.file_type,
            )
        except Exception as exc:
            logger.warning(
                "Document recovery source resolution failed (workspace_id=%s document_id=%s error_type=%s)",
                workspace_id,
                document_id,
                type(exc).__name__,
            )
            source_path = None
        if source_path is None:
            return DocumentIngestionRecoveryResult(
                "source_unavailable", "The original document source file is unavailable."
            )

        active_job_statuses = ("queued", "dispatching", "running", "cancel_requested")
        has_active_job = await session.scalar(
            select(exists(
                select(ResearchJob.id)
                .join(
                    DocumentProjectAssociation,
                    (DocumentProjectAssociation.workspace_id == ResearchJob.workspace_id)
                    & (DocumentProjectAssociation.project_id == ResearchJob.project_id),
                )
                .where(
                    DocumentProjectAssociation.workspace_id == workspace_id,
                    DocumentProjectAssociation.document_id == document_id,
                    DocumentProjectAssociation.deleted_at.is_(None),
                    ResearchJob.status.in_(active_job_statuses),
                )
            ))
        )
        if has_active_job:
            return DocumentIngestionRecoveryResult(
                "active_ingestion", "An active research job is using this document."
            )

        has_corpus_reference = await session.scalar(select(exists().where(
            ResearchExecutionCorpusDocument.workspace_id == workspace_id,
            ResearchExecutionCorpusDocument.document_id == document_id,
        )))
        has_checkpoint_reference = await session.scalar(select(exists().where(
            ResearchCheckpoint.workspace_id == workspace_id,
            cast(ResearchCheckpoint.payload_json, Text).like(f"%{document_id}%"),
        )))
        has_citation_reference = await session.scalar(select(exists().where(
            Citation.workspace_id == workspace_id,
            Citation.document_id == document_id,
        )))
        if has_corpus_reference or has_checkpoint_reference or has_citation_reference:
            return DocumentIngestionRecoveryResult(
                "ineligible", "Research history retains this document's evidence or provenance."
            )

        now = datetime.now(timezone.utc)
        events = (await session.execute(
            select(OutboxEvent.status, OutboxEvent.authorized_task_id, OutboxEvent.capability_expires_at)
            .where(
                OutboxEvent.workspace_id == workspace_id,
                OutboxEvent.aggregate_type == "documents",
                OutboxEvent.aggregate_id == document_id,
                OutboxEvent.event_type == "document.ingest",
            )
        )).all()
        for event_status, task_id, expires_at in events:
            if event_status == "pending":
                return DocumentIngestionRecoveryResult(
                    "already_queued", "An ingestion outbox event is already pending."
                )
            if event_status == "processing":
                return DocumentIngestionRecoveryResult(
                    "active_ingestion", "An ingestion outbox event is currently being dispatched."
                )
            if event_status == "published" and task_id is not None:
                if expires_at is None:
                    return DocumentIngestionRecoveryResult(
                        "active_ingestion", "A published task has incomplete authorization metadata."
                    )
                if expires_at.tzinfo is None:
                    expires_at = expires_at.replace(tzinfo=timezone.utc)
                if expires_at > now:
                    return DocumentIngestionRecoveryResult(
                        "active_ingestion", "A previously authorized ingestion task may still execute."
                    )

        if not execute:
            return DocumentIngestionRecoveryResult(
                "eligible", "Eligible at this read-only check; execution must revalidate under a row lock."
            )

        outbox_event = OutboxEvent(
            workspace_id=workspace_id,
            aggregate_type="documents",
            aggregate_id=document_id,
            event_type="document.ingest",
            payload={
                "document_id": str(document_id),
                "workspace_id": str(workspace_id),
                "project_id": str(document.project_id),
                "file_type": document.file_type,
                "s3_key": document.s3_key,
                "sha256_checksum": document.sha256_checksum,
            },
            status="pending",
        )
        session.add(outbox_event)
        await session.flush()
        if not is_postgresql:
            document.active_ingestion_event_id = outbox_event.id
            document.ingestion_generation = (document.ingestion_generation or 0) + 1
            document.active_ingestion_claim_id = None
            document.ingestion_retry_count = 0
            document.pending_ingestion_retry_token_hash = None
        logger.info(
            "Document ingestion recovery event created (workspace_id=%s document_id=%s outbox_event_id=%s)",
            workspace_id,
            document_id,
            outbox_event.id,
        )
        return DocumentIngestionRecoveryResult(
            "event_created", "Fresh document ingestion event created; dispatcher will issue authorization.", outbox_event.id
        )

    @staticmethod
    async def get_document(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> Document:
        """Retrieve active document metadata scoped to workspace."""
        stmt = select(Document).where(
            Document.id == document_id,
            Document.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
        )
        res = await session.execute(stmt)
        doc = res.scalar_one_or_none()
        if doc is None:
            raise NotFoundError(f"Document '{document_id}' not found in workspace")
        return doc

    @staticmethod
    async def get_document_with_chunk_count(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> Tuple[Document, int]:
        """Retrieve active document and its current chunk count."""
        doc = await DocumentService.get_document(session, workspace_id, document_id)
        count_stmt = select(func.count(DocumentChunk.id)).where(
            DocumentChunk.document_id == document_id,
            DocumentChunk.workspace_id == workspace_id,
            DocumentChunk.deleted_at.is_(None),
        )
        count_res = await session.execute(count_stmt)
        chunk_count = count_res.scalar_one() or 0
        return doc, chunk_count

    @staticmethod
    async def list_documents(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: Optional[uuid.UUID] = None,
        skip: int = 0,
        limit: int = 50,
    ) -> Tuple[List[Document], int]:
        """List active documents in workspace with optional project filtering and pagination."""
        base_query = select(Document).where(
            Document.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
        )
        count_query = select(func.count(Document.id)).where(
            Document.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
        )

        if project_id:
            active_project = await session.scalar(select(Project.id).where(
                Project.id == project_id,
                Project.workspace_id == workspace_id,
                Project.deleted_at.is_(None),
            ))
            if active_project is None:
                raise NotFoundError(f"Project '{project_id}' not found in workspace")
            membership = exists(select(1).where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.project_id == project_id,
                DocumentProjectAssociation.document_id == Document.id,
                DocumentProjectAssociation.deleted_at.is_(None),
            ))
            base_query = base_query.where(membership)
            count_query = count_query.where(membership)

        # Count total
        count_res = await session.execute(count_query)
        total = count_res.scalar_one() or 0

        # Query items
        stmt = base_query.order_by(Document.created_at.desc()).offset(skip).limit(limit)
        res = await session.execute(stmt)
        docs = list(res.scalars().all())

        return docs, total

    @staticmethod
    async def association_metadata(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        document_ids: List[uuid.UUID],
        project_id: Optional[uuid.UUID] = None,
    ) -> dict[uuid.UUID, dict[str, Any]]:
        if not document_ids:
            return {}
        stmt = (
            select(DocumentProjectAssociation.document_id, DocumentProjectAssociation.project_id)
            .join(Project, Project.id == DocumentProjectAssociation.project_id)
            .where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.document_id.in_(document_ids),
                DocumentProjectAssociation.deleted_at.is_(None),
                Project.workspace_id == workspace_id,
                Project.deleted_at.is_(None),
            )
            .order_by(DocumentProjectAssociation.project_id)
        )
        rows = (await session.execute(stmt)).all()
        result: dict[uuid.UUID, dict[str, Any]] = {
            document_id: {"associated_project_ids": [], "association_count": 0, "is_attached": None}
            for document_id in document_ids
        }
        for document_id, associated_project_id in rows:
            item = result[document_id]
            item["associated_project_ids"].append(associated_project_id)
            item["association_count"] += 1
            if project_id is not None:
                item["is_attached"] = item["is_attached"] or associated_project_id == project_id
        return result

    @staticmethod
    async def deletion_association_metadata(
        session: AsyncSession, workspace_id: uuid.UUID, document_id: uuid.UUID
    ) -> tuple[List[uuid.UUID], int]:
        ids = list((await session.scalars(
            select(DocumentProjectAssociation.project_id)
            .where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.document_id == document_id,
            )
            .order_by(DocumentProjectAssociation.project_id)
        )).all())
        return ids, len(ids)

    @staticmethod
    async def attach_documents(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        document_ids: List[uuid.UUID],
        *,
        actor_user_id: uuid.UUID,
    ) -> tuple[List[uuid.UUID], List[uuid.UUID]]:
        ids = sorted(set(document_ids), key=str)
        if not ids or len(ids) != len(document_ids):
            raise ConflictError("Document selection must contain unique document IDs")
        project_stmt = select(Project.id).where(
            Project.id == project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        ).with_for_update()
        if await session.scalar(project_stmt) is None:
            raise NotFoundError(f"Project '{project_id}' not found in workspace")
        docs = list((await session.scalars(
            select(Document).where(
                Document.workspace_id == workspace_id,
                Document.id.in_(ids),
                Document.deleted_at.is_(None),
            ).order_by(Document.id).with_for_update()
        )).all())
        if len(docs) != len(ids):
            raise NotFoundError("One or more documents are unavailable in this workspace")

        existing = set((await session.scalars(select(DocumentProjectAssociation.document_id).where(
            DocumentProjectAssociation.workspace_id == workspace_id,
            DocumentProjectAssociation.project_id == project_id,
            DocumentProjectAssociation.document_id.in_(ids),
            DocumentProjectAssociation.deleted_at.is_(None),
        ))).all())
        new_ids = [doc_id for doc_id in ids if doc_id not in existing]
        if new_ids:
            values = [
                {"workspace_id": workspace_id, "project_id": project_id, "document_id": doc_id}
                for doc_id in new_ids
            ]
            dialect = session.bind.dialect.name if session.bind is not None else ""
            stmt = pg_insert(DocumentProjectAssociation).values(values) if dialect == "postgresql" else sqlite_insert(DocumentProjectAssociation).values(values)
            inserted_ids = set((await session.scalars(
                stmt.on_conflict_do_nothing(
                    index_elements=["workspace_id", "project_id", "document_id"]
                ).returning(DocumentProjectAssociation.document_id)
            )).all())
            docs_by_id = {doc.id: doc for doc in docs}
            for document_id in sorted(inserted_ids, key=str):
                document = docs_by_id[document_id]
                await append_activity_event(session, ActivityEventInput(
                    workspace_id=workspace_id,
                    category=ActivityCategory.DOCUMENTS,
                    event_type=ActivityEventType.DOCUMENT_ATTACHED_TO_PROJECT,
                    occurred_at=datetime.now(timezone.utc),
                    actor_type=ActivityActorType.USER,
                    actor_user_id=actor_user_id,
                    resource_type=ActivityResourceType.DOCUMENT,
                    resource_id=document_id,
                    related_project_id=project_id,
                    resource_label=document.title or document.original_filename,
                    idempotency_key=uuid.uuid4(),
                ))
            new_ids = [doc_id for doc_id in new_ids if doc_id in inserted_ids]
        await session.commit()
        return new_ids, [doc_id for doc_id in ids if doc_id in existing]

    @staticmethod
    async def detach_document(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> bool:
        project = await session.scalar(select(Project.id).where(
            Project.id == project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        ).with_for_update())
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found in workspace")
        association = await session.get(
            DocumentProjectAssociation, (workspace_id, project_id, document_id), with_for_update=True
        )
        if association is None:
            return False
        document = await session.scalar(select(Document).where(
            Document.id == document_id,
            Document.workspace_id == workspace_id,
        ))
        if document is None:
            raise NotFoundError(f"Document '{document_id}' not found in workspace")
        await session.delete(association)
        await append_activity_event(session, ActivityEventInput(
            workspace_id=workspace_id,
            category=ActivityCategory.DOCUMENTS,
            event_type=ActivityEventType.DOCUMENT_DETACHED_FROM_PROJECT,
            occurred_at=datetime.now(timezone.utc),
            actor_type=ActivityActorType.USER,
            actor_user_id=actor_user_id,
            resource_type=ActivityResourceType.DOCUMENT,
            resource_id=document_id,
            related_project_id=project_id,
            resource_label=document.title or document.original_filename,
            idempotency_key=uuid.uuid4(),
        ))
        await session.commit()
        return True

    @staticmethod
    async def get_document_chunks(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        document_id: uuid.UUID,
        skip: int = 0,
        limit: int = 50,
    ) -> List[DocumentChunk]:
        """Retrieve chunks for an active document ordered by chunk_index."""
        # Ensure document exists and is authorized
        await DocumentService.get_document(session, workspace_id, document_id)

        stmt = (
            select(DocumentChunk)
            .where(
                DocumentChunk.document_id == document_id,
                DocumentChunk.workspace_id == workspace_id,
                DocumentChunk.deleted_at.is_(None),
            )
            .order_by(DocumentChunk.chunk_index.asc())
            .offset(skip)
            .limit(limit)
        )
        res = await session.execute(stmt)
        return list(res.scalars().all())

    @staticmethod
    async def delete_document(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> Optional[DocumentDeletionResult]:
        if not settings.DOCUMENT_PERMANENT_DELETE_ENABLED:
            exists_in_workspace = await session.scalar(select(exists().where(
                Document.id == document_id,
                Document.workspace_id == workspace_id,
                Document.deleted_at.is_(None),
            )))
            if not exists_in_workspace:
                raise NotFoundError(f"Document '{document_id}' not found in workspace")
            raise ConflictError(
                "Permanent document deletion is currently unavailable",
                error_code="PERMANENT_DELETION_DISABLED",
            )
        if not await DocumentService.get_permanent_deletion_policy(session):
            raise ConflictError(
                "Permanent document deletion is unavailable because its secure cleanup prerequisites are not active",
                error_code="PERMANENT_DELETION_UNAVAILABLE",
            )
        if session.bind is None or session.bind.dialect.name != "postgresql":
            raise ConflictError(
                "Permanent document deletion requires the activated PostgreSQL cleanup contract",
                error_code="PERMANENT_DELETION_UNAVAILABLE",
            )
        available = await session.scalar(text(
            "SELECT to_regprocedure('public.permanently_delete_document_with_cleanup(uuid,uuid)') IS NOT NULL"
        ))
        if not available:
            raise ConflictError(
                "Permanent document deletion is unavailable until the database migration is applied",
                error_code="PERMANENT_DELETION_UNAVAILABLE",
            )
        try:
            value = await session.scalar(text(
                "SELECT public.permanently_delete_document_with_cleanup(:workspace_id, :document_id)"
            ), {"workspace_id": workspace_id, "document_id": document_id})
            if isinstance(value, str):
                value = json.loads(value)
            if not isinstance(value, dict) or not value.get("cleanup_operation_id"):
                raise RuntimeError("Database returned no durable cleanup obligation")
            await session.commit()
            return DocumentDeletionResult(
                document_id=document_id,
                cleanup_operation_id=uuid.UUID(str(value["cleanup_operation_id"])),
                cleanup_status=str(value.get("status", "pending")),
                associated_project_ids=[uuid.UUID(str(item)) for item in value.get("associated_project_ids", [])],
            )
        except DBAPIError as exc:
            await session.rollback()
            original = getattr(exc, "orig", None)
            sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
            if sqlstate == "P0002":
                raise NotFoundError(f"Document '{document_id}' not found in workspace") from exc
            if sqlstate in {"23514", "40001"}:
                raise ConflictError("The document is processing, protected by retained research, or its project context changed. It was not deleted.") from exc
            if sqlstate == "42501":
                raise AuthorizationError("Document deletion is not authorized for this workspace") from exc
            raise
        except Exception:
            await session.rollback()
            raise

    @staticmethod
    async def get_permanent_deletion_policy(session: AsyncSession) -> bool:
        if not (
            settings.DOCUMENT_PERMANENT_DELETE_ENABLED
            and settings.WORKER_REQUIRE_JOB_CAPABILITY
            and not settings.WORKER_ALLOW_LEGACY_WORKSPACE_AUTH
            and bool(settings.WORKER_DATABASE_URL)
            and bool(settings.DISPATCHER_DATABASE_URL)
            and settings.DOCUMENT_CLEANUP_RECONCILIATION_ENABLED
            and settings.DOCUMENT_CLEANUP_OPERATOR_RECOVERY_ENABLED
            and bool(settings.DOCUMENT_STORAGE_DIR)
            and DocumentCleanupStorage.is_supported()
        ):
            return False
        if session.bind is None or session.bind.dialect.name != "postgresql":
            return False
        return bool(await session.scalar(text(
            "SELECT to_regprocedure('public.permanently_delete_document_with_cleanup(uuid,uuid)') IS NOT NULL "
            "AND to_regprocedure('public.read_document_cleanup_status(uuid,uuid)') IS NOT NULL"
        )))

    @staticmethod
    async def get_document_cleanup_status(
        session: AsyncSession, workspace_id: uuid.UUID, document_id: uuid.UUID
    ) -> Optional[dict[str, Any]]:
        if session.bind is None or session.bind.dialect.name != "postgresql":
            return None
        available = await session.scalar(text(
            "SELECT to_regprocedure('public.read_document_cleanup_status(uuid,uuid)') IS NOT NULL"
        ))
        if not available:
            return None
        value = await session.scalar(text(
            "SELECT public.read_document_cleanup_status(:workspace_id, :document_id)"
        ), {"workspace_id": workspace_id, "document_id": document_id})
        if isinstance(value, str):
            value = json.loads(value)
        return value if isinstance(value, dict) else None

