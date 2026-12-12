"""Unit Tests for AXIOM Native Vector Retrieval Service.

Verifies all 14 Phase 2P-E1 requirements:
1. Successful retrieval with mapped fields.
2. Empty result set returns empty list.
3. Workspace isolation (queries filter by workspace_id).
4. Optional project filtering.
5. Invalid top_k raises validation error.
6. Blank or invalid query raises validation error.
7. Non-completed document exclusion (parsing_status == 'completed').
8. Missing/null embedding exclusion.
9. Provider/model mismatch detection and handling.
10. Deterministic ordering and tie-breaking.
11. Database exception handling (wraps in RetrievalError).
12. Embedding provider exception handling.
13. Result metadata and provenance correctness (safe metadata, no leaked secrets).
14. AST import check asserting zero imports of dspy, langchain, knowledge_storm.
"""

import ast
from collections import namedtuple
import pathlib
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import AppError
from app.db.models.documents import Document, DocumentChunk
from app.services.providers.embedding_provider import (
    BaseEmbeddingProvider,
    MockEmbeddingProvider,
)
from app.services.retrieval.vector_search import (
    EmbeddingCompatibilityError,
    NativeVectorSearchService,
    RetrievalError,
    RetrievalValidationError,
    RetrievedPassage,
    VectorSearchResult,
    _sanitize_metadata,
)

# Named tuple matching the columns selected by the retrieval SQL statement
MockRow = namedtuple(
    "MockRow",
    [
        "chunk_id",
        "document_id",
        "document_title",
        "document_filename",
        "chunk_index",
        "chunk_text",
        "token_count",
        "workspace_id",
        "project_id",
        "chunk_metadata",
        "distance",
    ],
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_provider() -> MockEmbeddingProvider:
    return MockEmbeddingProvider(model_name="text-embedding-3-small", dimension=1536)


@pytest.fixture
def retrieval_service(mock_provider: MockEmbeddingProvider) -> NativeVectorSearchService:
    return NativeVectorSearchService(embedding_provider=mock_provider)


@pytest.fixture
def sample_workspace_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def sample_project_id() -> uuid.UUID:
    return uuid.uuid4()


def create_mock_session(
    compat_rows: Optional[List[Any]] = None,
    query_rows: Optional[List[Any]] = None,
) -> AsyncMock:
    """Create a mock AsyncSession returning controlled results."""
    session = AsyncMock()

    # Default compatibility rows: matches mock provider
    if compat_rows is None:
        compat_rows = [("mock", "text-embedding-3-small")]
    if query_rows is None:
        query_rows = []

    compat_result = MagicMock()
    compat_result.all.return_value = compat_rows

    query_result = MagicMock()
    query_result.all.return_value = query_rows

    # First call: compatibility check; second call: vector query
    session.execute.side_effect = [compat_result, query_result]
    return session


# ---------------------------------------------------------------------------
# Test Cases
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_successful_retrieval(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
    sample_project_id: uuid.UUID,
):
    """Test Case 1: Successful retrieval returning mapped RetrievedPassage instances."""
    chunk_uuid = uuid.uuid4()
    doc_uuid = uuid.uuid4()

    mock_row = MockRow(
        chunk_id=chunk_uuid,
        document_id=doc_uuid,
        document_title="Quantum Computing Primer",
        document_filename="quantum_primer.pdf",
        chunk_index=0,
        chunk_text="Superposition allows qubits to exist in multiple states simultaneously.",
        token_count=10,
        workspace_id=sample_workspace_id,
        project_id=sample_project_id,
        chunk_metadata={"section": "Intro", "page": 1},
        distance=0.15,
    )

    session = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[mock_row],
    )

    result = await retrieval_service.search_async(
        session=session,
        workspace_id=sample_workspace_id,
        query="superposition and qubits",
        project_id=sample_project_id,
        top_k=5,
        enforce_workspace_context=False,
    )

    assert isinstance(result, VectorSearchResult)
    assert result.total_matched == 1
    assert result.query == "superposition and qubits"
    assert result.embedding_provider == "mock"
    assert result.embedding_model == "text-embedding-3-small"
    assert len(result.passages) == 1

    p = result.passages[0]
    assert isinstance(p, RetrievedPassage)
    assert p.chunk_id == chunk_uuid
    assert p.document_id == doc_uuid
    assert p.document_title == "Quantum Computing Primer"
    assert p.document_filename == "quantum_primer.pdf"
    assert p.chunk_index == 0
    assert p.text == "Superposition allows qubits to exist in multiple states simultaneously."
    assert p.distance == 0.15
    assert p.similarity_score == 0.85
    assert p.token_count == 10
    assert p.workspace_id == sample_workspace_id
    assert p.project_id == sample_project_id
    assert p.chunk_metadata == {"section": "Intro", "page": 1}


@pytest.mark.asyncio
async def test_empty_result_set(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 2: Empty result set returns empty list without error."""
    # When workspace has no chunks at all
    session = create_mock_session(compat_rows=[], query_rows=[])

    result = await retrieval_service.search_async(
        session=session,
        workspace_id=sample_workspace_id,
        query="no chunks exist",
        enforce_workspace_context=False,
    )

    assert isinstance(result, VectorSearchResult)
    assert result.total_matched == 0
    assert result.passages == []
    assert result.query == "no chunks exist"


@pytest.mark.asyncio
async def test_workspace_isolation(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 3: Workspace isolation strictly applied in SQL query and RLS context."""
    session = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[],
    )

    with patch("app.services.retrieval.vector_search.set_workspace_context", new_callable=AsyncMock) as mock_set_rls:
        await retrieval_service.search_async(
            session=session,
            workspace_id=sample_workspace_id,
            query="test workspace isolation",
            enforce_workspace_context=True,
        )

        # RLS context was invoked with the exact workspace_id
        mock_set_rls.assert_awaited_once_with(session, sample_workspace_id)

    # Inspect the vector retrieval SQL statement passed to session.execute
    assert session.execute.call_count == 2
    executed_stmt = session.execute.call_args_list[1][0][0]
    compiled_sql = str(executed_stmt.compile(dialect=postgresql.dialect()))

    # Verify both document_chunks and documents are filtered by workspace_id
    assert "document_chunks.workspace_id =" in compiled_sql
    assert "documents.workspace_id =" in compiled_sql


@pytest.mark.asyncio
async def test_optional_project_filtering(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
    sample_project_id: uuid.UUID,
):
    """Test Case 4: Project filtering applied when provided and omitted when None."""
    # 1. With project_id
    session_with_proj = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[],
    )
    await retrieval_service.search_async(
        session=session_with_proj,
        workspace_id=sample_workspace_id,
        query="test project filter",
        project_id=sample_project_id,
        enforce_workspace_context=False,
    )
    stmt_with_proj = session_with_proj.execute.call_args_list[1][0][0]
    sql_with_proj = str(stmt_with_proj.compile(dialect=postgresql.dialect()))
    assert "documents.project_id =" in sql_with_proj

    # 2. Without project_id
    session_without_proj = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[],
    )
    await retrieval_service.search_async(
        session=session_without_proj,
        workspace_id=sample_workspace_id,
        query="test no project filter",
        project_id=None,
        enforce_workspace_context=False,
    )
    stmt_without_proj = session_without_proj.execute.call_args_list[1][0][0]
    sql_without_proj = str(stmt_without_proj.compile(dialect=postgresql.dialect()))
    assert "documents.project_id =" not in sql_without_proj


@pytest.mark.asyncio
async def test_invalid_top_k(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 5: Invalid top_k values raise RetrievalValidationError."""
    session = AsyncMock()

    invalid_top_ks = [0, -1, 101, "5", True, False, 3.14, None]
    for bad_k in invalid_top_ks:
        with pytest.raises(RetrievalValidationError) as exc_info:
            await retrieval_service.search_async(
                session=session,
                workspace_id=sample_workspace_id,
                query="valid query",
                top_k=bad_k,  # type: ignore
                enforce_workspace_context=False,
            )
        assert "top_k must be an integer between 1 and 100" in str(exc_info.value)


@pytest.mark.asyncio
async def test_blank_or_invalid_query(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 6: Blank, whitespace, or non-string query raises RetrievalValidationError."""
    session = AsyncMock()

    invalid_queries = ["", "   ", "\t\n", None, 123, ["query"]]
    for bad_q in invalid_queries:
        with pytest.raises(RetrievalValidationError) as exc_info:
            await retrieval_service.search_async(
                session=session,
                workspace_id=sample_workspace_id,
                query=bad_q,  # type: ignore
                enforce_workspace_context=False,
            )
        assert "Query string must be a non-empty, non-whitespace string" in str(exc_info.value)


@pytest.mark.asyncio
async def test_non_completed_document_exclusion(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 7: Excludes non-completed documents (parsing_status == 'completed' required)."""
    session = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[],
    )

    await retrieval_service.search_async(
        session=session,
        workspace_id=sample_workspace_id,
        query="status check",
        enforce_workspace_context=False,
    )

    # Check both compatibility statement and query statement
    compat_stmt = session.execute.call_args_list[0][0][0]
    query_stmt = session.execute.call_args_list[1][0][0]

    compat_sql = str(compat_stmt.compile(dialect=postgresql.dialect()))
    query_sql = str(query_stmt.compile(dialect=postgresql.dialect()))

    assert "documents.parsing_status =" in compat_sql
    assert "documents.parsing_status =" in query_sql


@pytest.mark.asyncio
async def test_missing_embeddings_exclusion(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 8: Chunks with NULL embeddings are excluded from search."""
    session = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[],
    )

    await retrieval_service.search_async(
        session=session,
        workspace_id=sample_workspace_id,
        query="null embedding check",
        enforce_workspace_context=False,
    )

    query_stmt = session.execute.call_args_list[1][0][0]
    query_sql = str(query_stmt.compile(dialect=postgresql.dialect()))

    assert "document_chunks.embedding IS NOT NULL" in query_sql


@pytest.mark.asyncio
async def test_provider_model_mismatch(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 9: Incompatible stored provider/model raises EmbeddingCompatibilityError."""
    # 1. Provider mismatch (e.g. stored chunks are openai, query is mock)
    session_prov_mismatch = create_mock_session(
        compat_rows=[("openai", "text-embedding-3-small")],
        query_rows=[],
    )
    with pytest.raises(EmbeddingCompatibilityError) as exc_info:
        await retrieval_service.search_async(
            session=session_prov_mismatch,
            workspace_id=sample_workspace_id,
            query="test compatibility",
            enforce_workspace_context=False,
        )
    assert "Incompatible embedding space" in str(exc_info.value)
    assert "provider='openai'" in str(exc_info.value)

    # 2. Model mismatch (e.g. stored chunks are different model)
    session_model_mismatch = create_mock_session(
        compat_rows=[("mock", "text-embedding-ada-002")],
        query_rows=[],
    )
    with pytest.raises(EmbeddingCompatibilityError) as exc_info2:
        await retrieval_service.search_async(
            session=session_model_mismatch,
            workspace_id=sample_workspace_id,
            query="test compatibility model",
            enforce_workspace_context=False,
        )
    assert "Incompatible embedding space" in str(exc_info2.value)
    assert "model='text-embedding-ada-002'" in str(exc_info2.value)


@pytest.mark.asyncio
async def test_deterministic_ordering_tie_breaker(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 10: Deterministic ordering compiles <=> distance ASC, chunk_index ASC, id ASC."""
    session = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[],
    )

    await retrieval_service.search_async(
        session=session,
        workspace_id=sample_workspace_id,
        query="test ordering",
        enforce_workspace_context=False,
    )

    query_stmt = session.execute.call_args_list[1][0][0]
    query_sql = str(query_stmt.compile(dialect=postgresql.dialect()))

    # Verify distance computation via pgvector <=> and ORDER BY tie-breaking
    assert "<=>" in query_sql
    assert "ORDER BY distance ASC, document_chunks.chunk_index ASC, document_chunks.id ASC" in query_sql

    # Additionally verify tie-breaking logic when rows have identical distance
    id_1 = uuid.UUID("00000000-0000-0000-0000-000000000001")
    id_2 = uuid.UUID("00000000-0000-0000-0000-000000000002")
    row_a = MockRow(
        chunk_id=id_1,
        document_id=uuid.uuid4(),
        document_title="Doc A",
        document_filename="a.txt",
        chunk_index=1,
        chunk_text="Chunk 1",
        token_count=5,
        workspace_id=sample_workspace_id,
        project_id=uuid.uuid4(),
        chunk_metadata={},
        distance=0.5,
    )
    row_b = MockRow(
        chunk_id=id_2,
        document_id=uuid.uuid4(),
        document_title="Doc B",
        document_filename="b.txt",
        chunk_index=2,
        chunk_text="Chunk 2",
        token_count=5,
        workspace_id=sample_workspace_id,
        project_id=uuid.uuid4(),
        chunk_metadata={},
        distance=0.5,
    )
    session2 = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[row_a, row_b],
    )
    result = await retrieval_service.search_async(
        session=session2,
        workspace_id=sample_workspace_id,
        query="tie breaker test",
        enforce_workspace_context=False,
    )
    assert result.passages[0].chunk_id == id_1
    assert result.passages[1].chunk_id == id_2


@pytest.mark.asyncio
async def test_database_exception_handling(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
):
    """Test Case 11: Database exceptions are caught and wrapped cleanly in RetrievalError."""
    session = AsyncMock()
    session.execute.side_effect = SQLAlchemyError("PostgreSQL connection terminated abnormally")

    with pytest.raises(RetrievalError) as exc_info:
        await retrieval_service.search_async(
            session=session,
            workspace_id=sample_workspace_id,
            query="test db failure",
            enforce_workspace_context=False,
        )

    assert "Database error" in str(exc_info.value)
    assert isinstance(exc_info.value, AppError)


@pytest.mark.asyncio
async def test_embedding_provider_exception_handling(
    sample_workspace_id: uuid.UUID,
):
    """Test Case 12: Embedding provider exceptions are caught and wrapped cleanly in RetrievalError."""
    failing_provider = MagicMock(spec=BaseEmbeddingProvider)
    failing_provider.provider_name = "mock"
    failing_provider.model_name = "text-embedding-3-small"
    failing_provider.dimension = 1536
    failing_provider.embed_text.side_effect = RuntimeError("Embedding provider failed to initialize")

    service = NativeVectorSearchService(embedding_provider=failing_provider)
    session = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[],
    )

    with pytest.raises(RetrievalError) as exc_info:
        await service.search_async(
            session=session,
            workspace_id=sample_workspace_id,
            query="test provider failure",
            enforce_workspace_context=False,
        )

    assert "Embedding generation failed" in str(exc_info.value)
    assert isinstance(exc_info.value, AppError)


@pytest.mark.asyncio
async def test_result_metadata_and_provenance_correctness(
    retrieval_service: NativeVectorSearchService,
    sample_workspace_id: uuid.UUID,
    sample_project_id: uuid.UUID,
):
    """Test Case 13: Results sanitize sensitive metadata and expose safe provenance."""
    mock_row = MockRow(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_title="Confidential Research Plan",
        document_filename="plan.pdf",
        chunk_index=3,
        chunk_text="Experimental section details.",
        token_count=12,
        workspace_id=sample_workspace_id,
        project_id=sample_project_id,
        chunk_metadata={
            "s3_key": "s3://axiom-private/vault/documents/plan.pdf",
            "storage_path": "/var/run/axiom/vault/secret.bin",
            "secret": "top-secret-token",
            "password": "db_password",
            "credentials": {"aws_key": "12345"},
            "file_path": "C:\\Secret\\path.pdf",
            "public_tag": "research_topic_v1",
            "page": 4,
        },
        distance=0.20,
    )

    session = create_mock_session(
        compat_rows=[("mock", "text-embedding-3-small")],
        query_rows=[mock_row],
    )

    result = await retrieval_service.search_async(
        session=session,
        workspace_id=sample_workspace_id,
        query="provenance check",
        enforce_workspace_context=False,
    )

    p = result.passages[0]
    # Verify sensitive keys were completely purged
    assert "s3_key" not in p.chunk_metadata
    assert "storage_path" not in p.chunk_metadata
    assert "secret" not in p.chunk_metadata
    assert "password" not in p.chunk_metadata
    assert "credentials" not in p.chunk_metadata
    assert "file_path" not in p.chunk_metadata

    # Verify safe fields retained
    assert p.chunk_metadata["public_tag"] == "research_topic_v1"
    assert p.chunk_metadata["page"] == 4
    assert not hasattr(p, "s3_key")


def test_zero_forbidden_imports():
    """Test Case 14: Assert zero imports of dspy, langchain, knowledge_storm in retrieval package."""
    retrieval_dir = pathlib.Path("app/services/retrieval")
    assert retrieval_dir.is_dir()

    forbidden_modules = ["dspy", "langchain", "knowledge_storm"]

    for py_file in retrieval_dir.glob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for forbidden in forbidden_modules:
                        assert not alias.name.startswith(forbidden), (
                            f"Prohibited import '{alias.name}' detected in {py_file}"
                        )
            elif isinstance(node, ast.ImportFrom):
                module_name = node.module or ""
                for forbidden in forbidden_modules:
                    assert not module_name.startswith(forbidden), (
                        f"Prohibited import from '{module_name}' detected in {py_file}"
                    )
