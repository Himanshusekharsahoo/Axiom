"""Storm AI Document Pydantic Schemas."""

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field


class DocumentResponse(BaseModel):
    """Document metadata and processing status response schema."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    workspace_id: uuid.UUID
    title: str
    original_filename: str
    file_type: str
    sha256_checksum: Optional[str] = None
    file_size_bytes: Optional[int] = None
    parsing_status: str
    chunk_count: Optional[int] = None
    created_at: datetime
    updated_at: datetime
    associated_project_ids: List[uuid.UUID] = Field(default_factory=list)
    association_count: int = 0
    is_attached: Optional[bool] = None
    deletion_association_count: Optional[int] = None
    deletion_project_ids: Optional[List[uuid.UUID]] = None


class DocumentChunkResponse(BaseModel):
    """Document chunk metadata response schema."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    workspace_id: uuid.UUID
    chunk_index: int
    chunk_text: str
    token_count: int
    embedding_provider: str
    embedding_model: str
    embedding_dimension: int
    is_normalized: bool
    has_embedding: bool = False
    chunk_metadata: Optional[Dict[str, Any]] = None
    created_at: datetime


class DocumentStatusResponse(BaseModel):
    """Document ingestion processing status schema."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    project_id: uuid.UUID
    parsing_status: str
    chunk_count: int = 0
    updated_at: datetime


class DocumentListResponse(BaseModel):
    """Paginated list of workspace documents."""

    items: List[DocumentResponse]
    total: int
    skip: int
    limit: int


class DocumentDeleteResponse(BaseModel):
    """Schema for document deletion response."""

    message: str = "Document deleted successfully"
    id: uuid.UUID
    cleanup_operation_id: Optional[uuid.UUID] = None
    cleanup_status: Optional[str] = None
    associated_project_ids: Optional[List[uuid.UUID]] = None


class DocumentDeletionPolicyResponse(BaseModel):
    permanent_delete_enabled: bool


class DocumentCleanupStatusResponse(BaseModel):
    document_id: uuid.UUID
    operation_id: uuid.UUID
    status: str
    attempt_count: int
    max_attempts: int
    failure_code: Optional[str] = None
    completed_at: Optional[datetime] = None


class AttachDocumentsRequest(BaseModel):
    document_ids: List[uuid.UUID] = Field(min_length=1, max_length=100)


class AttachDocumentsResponse(BaseModel):
    attached_document_ids: List[uuid.UUID]
    already_attached_document_ids: List[uuid.UUID]


class DocumentAssociationResponse(BaseModel):
    message: str
    document_id: uuid.UUID
    project_id: uuid.UUID
    detached: bool
