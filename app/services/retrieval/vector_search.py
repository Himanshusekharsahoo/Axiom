"""AXIOM Native Vector Retrieval Service.

Implements provider-independent, PostgreSQL pgvector-backed semantic retrieval for the
AXIOM Native Intelligence layer. Operates independently of Stanford STORM and DSPy.
"""

from dataclasses import dataclass
import logging
from typing import Any, Dict, List, Optional, Sequence, Union
import uuid

from sqlalchemy import and_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.db.models.documents import Document, DocumentChunk
from app.db.session import set_workspace_context
from app.services.providers.embedding_provider import (
    BaseEmbeddingProvider,
    get_embedding_provider,
    validate_vector_embedding,
)
from app.services.retrieval.attribution import (
    read_pdf_title_cached,
    resolve_document_attribution,
)

logger = logging.getLogger("axiom.services.retrieval")


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class RetrievalError(AppError):
    """Base exception for AXIOM native retrieval failures."""

    def __init__(
        self,
        detail: str = "Retrieval error",
        error_code: str = "RETRIEVAL_ERROR",
        status_code: int = 500,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=status_code,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class RetrievalValidationError(RetrievalError):
    """Raised when retrieval parameters fail validation constraints."""

    def __init__(
        self,
        detail: str = "Retrieval validation failed",
        error_code: str = "RETRIEVAL_VALIDATION_ERROR",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=422,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class EmbeddingCompatibilityError(RetrievalError):
    """Raised when the query embedding space is incompatible with stored vectors."""

    def __init__(
        self,
        detail: str = "Embedding compatibility mismatch",
        error_code: str = "EMBEDDING_COMPATIBILITY_ERROR",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=400,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


# ---------------------------------------------------------------------------
# Data Contracts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetrievedPassage:
    """Safe, typed passage result from AXIOM native vector search.

    Attributes:
        chunk_id: UUID of the matched DocumentChunk.
        document_id: UUID of the parent Document.
        document_title: Display title of the parent Document.
        document_filename: Original filename of the parent Document.
        chunk_index: 0-indexed position of chunk within the document.
        text: Text content of the chunk.
        distance: Cosine distance computed via pgvector `<=>` operator (0.0 = identical, 2.0 = opposite).
        similarity_score: Derived cosine similarity: `1.0 - distance` (clamped to [-1.0, 1.0]).
        token_count: Token count of the chunk text.
        workspace_id: UUID of the workspace (tenant boundary).
        project_id: UUID of the project.
        chunk_metadata: Sanitized JSON metadata associated with the chunk.
    """

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    document_filename: str
    chunk_index: int
    text: str
    distance: float
    similarity_score: float
    token_count: int
    workspace_id: uuid.UUID
    project_id: uuid.UUID
    chunk_metadata: Dict[str, Any]


@dataclass(frozen=True)
class VectorSearchResult:
    """Container for vector retrieval execution results."""

    passages: List[RetrievedPassage]
    total_matched: int
    query: str
    embedding_provider: str
    embedding_model: str


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------


def _sanitize_metadata(meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Sanitize chunk metadata to prevent internal path or secret leakage."""
    if not isinstance(meta, dict):
        return {}
    sensitive_keys = {
        "s3_key",
        "storage_path",
        "secret",
        "token",
        "password",
        "file_path",
        "absolute_path",
        "credentials",
    }
    return {k: v for k, v in meta.items() if str(k).lower() not in sensitive_keys}


# ---------------------------------------------------------------------------
# Native Retrieval Service
# ---------------------------------------------------------------------------


class NativeVectorSearchService:
    """AXIOM-owned native vector retrieval service using PostgreSQL + pgvector.

    Operates independently of Stanford STORM and DSPy. Reuses the platform's
    BaseEmbeddingProvider abstraction and enforces strict multi-tenant workspace isolation.
    """

    def __init__(self, embedding_provider: Optional[BaseEmbeddingProvider] = None):
        """Initialize the vector retrieval service.

        Args:
            embedding_provider: Optional BaseEmbeddingProvider instance.
                               Defaults to platform configured provider.
        """
        self._provider = embedding_provider or get_embedding_provider()

    @property
    def provider(self) -> BaseEmbeddingProvider:
        """Return the underlying embedding provider instance."""
        return self._provider

    async def search_async(
        self,
        session: AsyncSession,
        workspace_id: Union[uuid.UUID, str],
        query: str,
        project_id: Optional[Union[uuid.UUID, str]] = None,
        top_k: int = 5,
        min_similarity: Optional[float] = None,
        max_distance: Optional[float] = None,
        enforce_workspace_context: bool = True,
        strict_compatibility: bool = True,
        exclude_chunk_ids: Optional[Sequence[Union[uuid.UUID, str]]] = None,
        allowed_document_ids: Optional[Sequence[uuid.UUID]] = None,
    ) -> VectorSearchResult:
        """Execute an asynchronous semantic vector retrieval query against pgvector.

        Args:
            session: SQLAlchemy AsyncSession with authorized database transaction.
            workspace_id: Explicitly authorized UUID of the target workspace.
            query: Non-empty search query string.
            project_id: Optional project UUID filter.
            top_k: Maximum number of passage results to return (1-100).
            min_similarity: Optional minimum cosine similarity threshold [-1.0, 1.0].
            max_distance: Optional maximum cosine distance threshold [0.0, 2.0].
            enforce_workspace_context: If True, sets transaction-local RLS workspace capability.
            strict_compatibility: If True, validates embedding provider and model match stored chunks.

        Returns:
            VectorSearchResult containing sorted passages and query metadata.

        Raises:
            RetrievalValidationError: If inputs fail type or range validation constraints.
            EmbeddingCompatibilityError: If stored chunk embeddings space does not match query provider.
            RetrievalError: If database or embedding generation fails.
        """
        # 1. Validate inputs
        ws_uuid = self._validate_uuid(workspace_id, "workspace_id")
        proj_uuid = self._validate_uuid(project_id, "project_id") if project_id is not None else None

        if not isinstance(query, str) or not query.strip():
            raise RetrievalValidationError("Query string must be a non-empty, non-whitespace string.")

        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1 or top_k > 100:
            raise RetrievalValidationError(f"top_k must be an integer between 1 and 100 (got {top_k}).")

        if min_similarity is not None:
            if not isinstance(min_similarity, (int, float)) or min_similarity < -1.0 or min_similarity > 1.0:
                raise RetrievalValidationError(
                    f"min_similarity must be a float between -1.0 and 1.0 (got {min_similarity})."
                )

        if max_distance is not None:
            if not isinstance(max_distance, (int, float)) or max_distance < 0.0 or max_distance > 2.0:
                raise RetrievalValidationError(
                    f"max_distance must be a float between 0.0 and 2.0 (got {max_distance})."
                )

        # 2. Enforce transaction-local RLS capability
        if enforce_workspace_context:
            try:
                await set_workspace_context(session, ws_uuid)
            except Exception as exc:
                logger.error("Failed to set workspace context for workspace %s: %s", ws_uuid, exc)
                raise RetrievalError(f"Failed to set workspace security context: {exc}") from exc

        # 3. Check embedding compatibility against stored chunks in workspace
        try:
            compat_stmt = (
                select(DocumentChunk.embedding_provider, DocumentChunk.embedding_model)
                .join(
                    Document,
                    and_(
                        DocumentChunk.document_id == Document.id,
                        DocumentChunk.workspace_id == Document.workspace_id,
                    ),
                )
                .where(
                    DocumentChunk.workspace_id == ws_uuid,
                    DocumentChunk.deleted_at.is_(None),
                    Document.workspace_id == ws_uuid,
                    Document.deleted_at.is_(None),
                    Document.parsing_status == "completed",
                    DocumentChunk.embedding.isnot(None),
                )
            )
            if allowed_document_ids is not None:
                compat_stmt = compat_stmt.where(Document.id.in_(allowed_document_ids))
            elif proj_uuid is not None:
                compat_stmt = compat_stmt.where(Document.project_id == proj_uuid)
            compat_stmt = compat_stmt.distinct()

            compat_res = await session.execute(compat_stmt)
            stored_specs = compat_res.all()
        except SQLAlchemyError as exc:
            logger.error("Database error while checking embedding compatibility: %s", exc, exc_info=True)
            raise RetrievalError(f"Database error during compatibility inspection: {exc}") from exc

        # If no completed chunks with embeddings exist in the workspace, return empty result safely
        if not stored_specs:
            return VectorSearchResult(
                passages=[],
                total_matched=0,
                query=query.strip(),
                embedding_provider=self._provider.provider_name,
                embedding_model=self._provider.model_name,
            )

        # Validate compatibility
        if strict_compatibility:
            for chunk_provider, chunk_model in stored_specs:
                if chunk_provider != self._provider.provider_name or chunk_model != self._provider.model_name:
                    raise EmbeddingCompatibilityError(
                        f"Incompatible embedding space: stored chunks in workspace use provider='{chunk_provider}', "
                        f"model='{chunk_model}', while query retrieval uses provider='{self._provider.provider_name}', "
                        f"model='{self._provider.model_name}'. Cross-model vector comparisons are invalid."
                    )

        # 4. Generate query embedding
        try:
            query_embedding = self._provider.embed_text(query.strip())
            validate_vector_embedding(query_embedding, self._provider.dimension)
        except Exception as exc:
            if isinstance(exc, (RetrievalError, AppError)):
                raise
            logger.error("Embedding generation failed for query: %s", exc, exc_info=True)
            raise RetrievalError(f"Embedding generation failed: {exc}") from exc

        # 5. Build and execute pgvector cosine distance query
        try:
            distance_expr = DocumentChunk.embedding.cosine_distance(query_embedding).label("distance")

            stmt = (
                select(
                    DocumentChunk.id.label("chunk_id"),
                    DocumentChunk.document_id,
                    Document.title.label("document_title"),
                    Document.original_filename.label("document_filename"),
                    DocumentChunk.chunk_index,
                    DocumentChunk.chunk_text,
                    DocumentChunk.token_count,
                    DocumentChunk.workspace_id,
                    Document.project_id,
                    DocumentChunk.chunk_metadata,
                    distance_expr,
                )
                .join(
                    Document,
                    and_(
                        DocumentChunk.document_id == Document.id,
                        DocumentChunk.workspace_id == Document.workspace_id,
                    ),
                )
                .where(
                    DocumentChunk.workspace_id == ws_uuid,
                    DocumentChunk.deleted_at.is_(None),
                    Document.workspace_id == ws_uuid,
                    Document.deleted_at.is_(None),
                    Document.parsing_status == "completed",
                    DocumentChunk.embedding.isnot(None),
                    DocumentChunk.embedding_provider == self._provider.provider_name,
                    DocumentChunk.embedding_model == self._provider.model_name,
                )
            )

            if allowed_document_ids is not None:
                stmt = stmt.where(Document.id.in_(allowed_document_ids))
            elif proj_uuid is not None:
                stmt = stmt.where(Document.project_id == proj_uuid)
            if exclude_chunk_ids:
                excluded_uuids: List[uuid.UUID] = []
                for raw_cid in exclude_chunk_ids:
                    if isinstance(raw_cid, uuid.UUID):
                        excluded_uuids.append(raw_cid)
                    elif raw_cid is not None:
                        try:
                            excluded_uuids.append(uuid.UUID(str(raw_cid).strip()))
                        except (ValueError, AttributeError):
                            continue
                if excluded_uuids:
                    stmt = stmt.where(DocumentChunk.id.notin_(excluded_uuids))

            # Deterministic ordering: primary sort by cosine distance (ascending),
            # secondary sort by document chunk_index (ascending),
            # tie-breaker on DocumentChunk.id (ascending UUID).
            stmt = stmt.order_by(
                distance_expr.asc(),
                DocumentChunk.chunk_index.asc(),
                DocumentChunk.id.asc(),
            ).limit(top_k)

            res = await session.execute(stmt)
            rows = res.all()
        except SQLAlchemyError as exc:
            logger.error("Database error executing vector retrieval: %s", exc, exc_info=True)
            raise RetrievalError(f"Database error during vector retrieval: {exc}") from exc

        # 6. Map rows to typed, sanitized passages
        passages: List[RetrievedPassage] = []
        pdf_title_cache: Dict[uuid.UUID, Optional[str]] = {}
        for row in rows:
            dist = float(row.distance)
            # Cosine similarity s = 1 - d; clamp to [-1.0, 1.0]
            sim = round(max(-1.0, min(1.0, 1.0 - dist)), 6)

            if min_similarity is not None and sim < min_similarity:
                continue
            if max_distance is not None and dist > max_distance:
                continue

            if row.document_id not in pdf_title_cache:
                pdf_title_cache[row.document_id] = read_pdf_title_cached(
                    str(row.workspace_id),
                    str(row.project_id),
                    str(row.document_id),
                )
            resolved_title = resolve_document_attribution(
                stored_title=row.document_title,
                original_filename=row.document_filename,
                pdf_title=pdf_title_cache[row.document_id],
            )

            passages.append(
                RetrievedPassage(
                    chunk_id=row.chunk_id,
                    document_id=row.document_id,
                    document_title=resolved_title,
                    document_filename=row.document_filename,
                    chunk_index=row.chunk_index,
                    text=row.chunk_text,
                    distance=dist,
                    similarity_score=sim,
                    token_count=row.token_count,
                    workspace_id=row.workspace_id,
                    project_id=row.project_id,
                    chunk_metadata=_sanitize_metadata(row.chunk_metadata),
                )
            )

        return VectorSearchResult(
            passages=passages,
            total_matched=len(passages),
            query=query.strip(),
            embedding_provider=self._provider.provider_name,
            embedding_model=self._provider.model_name,
        )

    @staticmethod
    def _validate_uuid(val: Any, field_name: str) -> uuid.UUID:
        """Validate and convert UUID input."""
        if isinstance(val, uuid.UUID):
            return val
        if isinstance(val, str):
            try:
                return uuid.UUID(val)
            except (ValueError, AttributeError):
                pass
        raise RetrievalValidationError(f"Invalid {field_name}: expected valid UUID (got {val!r}).")
