"""Storm AI Document Ingestion and Retrieval API Router."""

import logging
import uuid
from typing import List, Optional, Tuple
from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    get_current_active_user,
    get_db_session,
    require_researcher_or_admin,
    require_workspace_member,
)
from app.core.exceptions import NotFoundError
from app.db.models.identity import User
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.modules.documents.schemas import (
    DocumentChunkResponse,
    DocumentCleanupStatusResponse,
    DocumentDeletionPolicyResponse,
    DocumentDeleteResponse,
    DocumentListResponse,
    DocumentResponse,
    DocumentStatusResponse,
)
from app.modules.documents.service import DocumentService

logger = logging.getLogger("storm_ai.documents_router")

router = APIRouter(prefix="/workspaces/{workspace_id}/documents", tags=["Documents & Knowledge"])


@router.post(
    "",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a document to workspace (researcher or admin required)",
)
async def upload_document(
    workspace_id: uuid.UUID,
    project_id: uuid.UUID = Form(..., description="Target project UUID within the workspace"),
    title: Optional[str] = Form(None, description="Optional custom title for the document"),
    file: UploadFile = File(..., description="Binary document file (.pdf, .docx, .txt, .md)"),
    current_user: User = Depends(get_current_active_user),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentResponse:
    """Upload and validate a document, persist raw file, create database record, and enqueue ingestion via Outbox."""
    doc = await DocumentService.upload_document_atomic(
        session=session,
        workspace_id=workspace_id,
        project_id=project_id,
        user=current_user,
        stream=file.file,
        filename=file.filename or "uploaded_document",
        title=title,
    )
    return DocumentResponse.model_validate(doc)


@router.get(
    "",
    response_model=DocumentListResponse,
    status_code=status.HTTP_200_OK,
    summary="List documents in workspace",
)
async def list_documents(
    workspace_id: uuid.UUID,
    project_id: Optional[uuid.UUID] = Query(None, description="Filter by project UUID"),
    skip: int = Query(0, ge=0, description="Pagination offset"),
    limit: int = Query(50, ge=1, le=100, description="Items per page"),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentListResponse:
    """Retrieve paginated list of knowledge documents belonging to the workspace."""
    docs, total = await DocumentService.list_documents(
        session=session,
        workspace_id=workspace_id,
        project_id=project_id,
        skip=skip,
        limit=limit,
    )
    items = [DocumentResponse.model_validate(d) for d in docs]
    association_map = await DocumentService.association_metadata(
        session, workspace_id, [doc.id for doc in docs], project_id
    )
    for item in items:
        for key, value in association_map.get(item.id, {}).items():
            setattr(item, key, value)
    return DocumentListResponse(items=items, total=total, skip=skip, limit=limit)


@router.get("/deletion-policy", response_model=DocumentDeletionPolicyResponse)
async def get_document_deletion_policy(
    workspace_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentDeletionPolicyResponse:
    return DocumentDeletionPolicyResponse(
        permanent_delete_enabled=await DocumentService.get_permanent_deletion_policy(session)
    )


@router.get("/{document_id}/cleanup-status", response_model=DocumentCleanupStatusResponse)
async def get_document_cleanup_status(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentCleanupStatusResponse:
    result = await DocumentService.get_document_cleanup_status(session, workspace_id, document_id)
    if result is None:
        raise NotFoundError("No cleanup status is available for this document")
    return DocumentCleanupStatusResponse.model_validate(result)


@router.get(
    "/{document_id}",
    response_model=DocumentResponse,
    status_code=status.HTTP_200_OK,
    summary="Get document details and processing status",
)
async def get_document(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentResponse:
    """Retrieve document metadata and parsing status scoped to workspace."""
    doc, chunk_count = await DocumentService.get_document_with_chunk_count(session, workspace_id, document_id)
    resp = DocumentResponse.model_validate(doc)
    resp.chunk_count = chunk_count
    association_map = await DocumentService.association_metadata(session, workspace_id, [doc.id])
    for key, value in association_map.get(doc.id, {}).items():
        setattr(resp, key, value)
    all_project_ids, all_project_count = await DocumentService.deletion_association_metadata(
        session, workspace_id, doc.id
    )
    resp.deletion_project_ids = all_project_ids
    resp.deletion_association_count = all_project_count
    return resp


@router.get(
    "/{document_id}/status",
    response_model=DocumentStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Get document parsing status",
)
async def get_document_status(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentStatusResponse:
    """Lightweight endpoint for polling document processing status and chunk count."""
    doc, chunk_count = await DocumentService.get_document_with_chunk_count(session, workspace_id, document_id)
    return DocumentStatusResponse(
        id=doc.id,
        workspace_id=doc.workspace_id,
        project_id=doc.project_id,
        parsing_status=doc.parsing_status,
        chunk_count=chunk_count,
        updated_at=doc.updated_at,
    )


@router.get(
    "/{document_id}/chunks",
    response_model=List[DocumentChunkResponse],
    status_code=status.HTTP_200_OK,
    summary="Get parsed document chunks",
)
async def get_document_chunks(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    skip: int = Query(0, ge=0, description="Pagination offset"),
    limit: int = Query(50, ge=1, le=100, description="Items per page"),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> List[DocumentChunkResponse]:
    """Retrieve ordered text chunks and metadata for an ingested document."""
    chunks = await DocumentService.get_document_chunks(
        session=session,
        workspace_id=workspace_id,
        document_id=document_id,
        skip=skip,
        limit=limit,
    )
    result = []
    for c in chunks:
        resp = DocumentChunkResponse.model_validate(c)
        resp.has_embedding = c.embedding is not None
        result.append(resp)
    return result


@router.delete(
    "/{document_id}",
    response_model=DocumentDeleteResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_200_OK,
    summary="Delete a document and its derived chunks/storage file (researcher or admin required)",
)
async def delete_document(
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> DocumentDeleteResponse:
    """Delete a non-processing document, its derived chunks, pending outbox events, and source file."""
    result = await DocumentService.delete_document(session, workspace_id, document_id)
    return DocumentDeleteResponse(
        message=(
            "Document deleted; source-file cleanup is pending."
            if result and result.cleanup_operation_id
            else "Document deleted successfully"
        ),
        id=document_id,
        cleanup_operation_id=result.cleanup_operation_id if result else None,
        cleanup_status=result.cleanup_status if result else None,
        associated_project_ids=result.associated_project_ids if result else None,
    )
