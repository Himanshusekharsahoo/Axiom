"""Phase 2P-A: Comprehensive Test Suite for Document Ingestion Foundation.

Covers:
1. Format-specific extraction (PDF, DOCX, TXT, Markdown).
2. Empty and malformed file handling.
3. Magic-byte and file type validation.
4. Path traversal protection and filename sanitization.
5. Deterministic chunking, token counts, and overlap.
6. Mock embedding provider, 1536-d vectors, L2-normalization, and finiteness validation.
7. Gated provider protection (rejecting unconfigured live providers).
8. Document upload API and atomic OutboxEvent creation.
9. Outbox dispatcher routing to Celery ingest_document task.
10. Celery worker async ingestion lifecycle (pending -> processing -> completed).
11. Chunk persistence and vector storage.
12. Worker idempotency on duplicate delivery.
13. Worker failure handling (transition to failed).
14. Authenticated API endpoints (upload, list, get details, status, chunks).
15. Cross-workspace isolation and unauthorized rejection.
"""

import io
import math
import os
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import docx
import numpy as np
import pytest
from httpx import AsyncClient
from pypdf import PdfWriter
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db.models as models
from app.core.config import settings
from app.core.exceptions import (
    AppException,
    ProviderConfigurationError,
    SecurityError,
    ValidationError,
)
from app.db.models.documents import Document, DocumentChunk
from app.db.models.outbox import OutboxEvent
from app.modules.documents.service import DocumentService
from app.services.chunking import DeterministicChunker, TextChunk
from app.services.document_extractors import (
    DOCXExtractor,
    DocumentExtractionError,
    ExtractedDocument,
    ExtractedSection,
    MarkdownExtractor,
    PDFExtractor,
    TextExtractor,
    extract_document_text,
    normalize_text,
)
from app.services.outbox_dispatcher import OutboxDispatcherService
from app.services.providers.embedding_provider import (
    MockEmbeddingProvider,
    get_embedding_provider,
    validate_vector_embedding,
)
from app.services.storage import (
    DocumentStorageService,
    PayloadTooLargeError,
    UnsupportedMediaTypeError,
    sanitize_filename,
    validate_file_content,
)
from app.worker.tasks import _ingest_document_async


# ============================================================================
# Helpers to generate sample files in memory / temp
# ============================================================================


@pytest.mark.asyncio
async def test_upload_refresh_failure_after_commit_preserves_document_file(monkeypatch, tmp_path):
    """A post-commit refresh error must not delete a file referenced by committed rows."""
    workspace_id, project_id = uuid.uuid4(), uuid.uuid4()
    project = SimpleNamespace(id=project_id, workspace_id=workspace_id)
    session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: project)),
        add=MagicMock(),
        flush=AsyncMock(),
        commit=AsyncMock(),
        refresh=AsyncMock(side_effect=RuntimeError("simulated refresh failure")),
    )
    saved_path = tmp_path / "persisted.txt"
    delete_file = MagicMock()
    monkeypatch.setattr(
        DocumentStorageService,
        "save_document_stream",
        MagicMock(return_value=("documents/test.txt", saved_path, "checksum", 4)),
    )
    monkeypatch.setattr(DocumentStorageService, "delete_document_file", delete_file)

    with pytest.raises(RuntimeError, match="simulated refresh failure"):
        await DocumentService.upload_document_atomic(
            session=session,
            workspace_id=workspace_id,
            project_id=project_id,
            user=SimpleNamespace(id=uuid.uuid4()),
            stream=io.BytesIO(b"test"),
            filename="test.txt",
        )

    session.commit.assert_awaited_once()
    delete_file.assert_not_called()

def create_sample_pdf_bytes(text: str = "This is a test PDF document for AXIOM document ingestion.") -> bytes:
    """Generate minimal valid PDF bytes with text using pypdf."""
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    # Write empty PDF or inject a text stream
    # Note: pypdf can create a blank page; for extractable text, write a basic PDF with a text stream object
    buf = io.BytesIO()
    # Construct raw valid PDF content with text stream
    pdf_content = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> /MediaBox [0 0 612 792] /Contents 5 0 R >> endobj\n"
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"5 0 obj << /Length " + str(len(text) + 40).encode() + b" >>\n"
        b"stream\n"
        b"BT\n/F1 12 Tf\n100 700 Td\n(" + text.encode("latin-1", "replace") + b") Tj\nET\n"
        b"endstream\nendobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n0000000261 00000 n \n0000000337 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n450\n%%EOF"
    )
    return pdf_content


def create_sample_docx_bytes(paragraphs: list, tables: list = None) -> bytes:
    """Generate valid DOCX bytes using python-docx."""
    doc = docx.Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    if tables:
        for t_data in tables:
            rows = len(t_data)
            cols = len(t_data[0]) if rows > 0 else 0
            tbl = doc.add_table(rows=rows, cols=cols)
            for r_idx, row in enumerate(t_data):
                for c_idx, cell_val in enumerate(row):
                    tbl.cell(r_idx, c_idx).text = str(cell_val)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ============================================================================
# 1. Text Extraction Tests
# ============================================================================

def test_text_normalization():
    """Verify normalize_text strips null bytes, standardizes newlines, and trims."""
    raw = "  Hello \x00 world!\r\nLine 2.\r  "
    norm = normalize_text(raw)
    assert "\x00" not in norm
    assert "\r" not in norm
    assert norm == "Hello  world!\nLine 2."


def test_pdf_extraction(tmp_path: Path):
    """Verify PDFExtractor extracts text and captures page metadata."""
    pdf_bytes = create_sample_pdf_bytes("AXIOM Semantic Search Engine Foundations")
    pdf_file = tmp_path / "test.pdf"
    pdf_file.write_bytes(pdf_bytes)

    extracted = PDFExtractor.extract(pdf_file)
    assert extracted.format_type == "pdf"
    assert len(extracted.sections) >= 1
    assert "AXIOM Semantic Search" in extracted.sections[0].text
    assert extracted.sections[0].metadata["page_number"] == 1


def test_pdf_empty_raises_error(tmp_path: Path):
    """Verify PDF with no text raises DocumentExtractionError."""
    # Write blank PDF with no text stream
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    pdf_file = tmp_path / "blank.pdf"
    writer.write(str(pdf_file))

    with pytest.raises(DocumentExtractionError, match="contains no extractable text"):
        PDFExtractor.extract(pdf_file)


def test_docx_extraction(tmp_path: Path):
    """Verify DOCXExtractor extracts paragraphs and tables with metadata."""
    docx_bytes = create_sample_docx_bytes(
        paragraphs=["Section 1: Executive Overview", "Paragraph content with data."],
        tables=[[["Metric", "Value"], ["Precision", "0.98"]]],
    )
    docx_file = tmp_path / "test.docx"
    docx_file.write_bytes(docx_bytes)

    extracted = DOCXExtractor.extract(docx_file)
    assert extracted.format_type == "docx"
    assert len(extracted.sections) == 3  # 2 paragraphs + 1 table
    assert extracted.sections[0].text == "Section 1: Executive Overview"
    assert extracted.sections[0].metadata["section_type"] == "paragraph"
    assert "Metric | Value" in extracted.sections[2].text
    assert extracted.sections[2].metadata["section_type"] == "table"


def test_docx_empty_raises_error(tmp_path: Path):
    """Verify DOCX with no paragraphs raises DocumentExtractionError."""
    docx_bytes = create_sample_docx_bytes(paragraphs=[])
    docx_file = tmp_path / "empty.docx"
    docx_file.write_bytes(docx_bytes)

    with pytest.raises(DocumentExtractionError, match="contains no extractable text"):
        DOCXExtractor.extract(docx_file)


def test_txt_extraction(tmp_path: Path):
    """Verify TextExtractor supports UTF-8 text."""
    txt_file = tmp_path / "test.txt"
    txt_file.write_text("Plain text content for indexing.\nSecond line.", encoding="utf-8")

    extracted = TextExtractor.extract(txt_file)
    assert extracted.format_type == "txt"
    assert len(extracted.sections) == 1
    assert "Plain text content" in extracted.sections[0].text


def test_txt_empty_raises_error(tmp_path: Path):
    """Verify empty text file raises DocumentExtractionError."""
    txt_file = tmp_path / "empty.txt"
    txt_file.write_text("   \n\t  ", encoding="utf-8")

    with pytest.raises(DocumentExtractionError, match="Plain text document is empty"):
        TextExtractor.extract(txt_file)


def test_markdown_extraction(tmp_path: Path):
    """Verify MarkdownExtractor splits by headings and captures section titles."""
    md_content = "# Title\nFirst section content.\n\n## Subheading\nSecond section content."
    md_file = tmp_path / "test.md"
    md_file.write_text(md_content, encoding="utf-8")

    extracted = MarkdownExtractor.extract(md_file)
    assert extracted.format_type == "md"
    assert len(extracted.sections) == 2
    assert extracted.sections[0].metadata["heading"] == "Title"
    assert extracted.sections[1].metadata["heading"] == "Subheading"


def test_unsupported_file_type(tmp_path: Path):
    """Verify unsupported extension raises DocumentExtractionError."""
    fake_file = tmp_path / "test.xyz"
    fake_file.write_text("Random content")
    with pytest.raises(DocumentExtractionError, match="Unsupported file type"):
        extract_document_text(fake_file, ".xyz")


# ============================================================================
# 2. Storage and Security Validation Tests
# ============================================================================

def test_sanitize_filename():
    """Verify path traversal sequences, null bytes, and dangerous characters are sanitized."""
    assert sanitize_filename("../../../etc/passwd") == "passwd"
    assert sanitize_filename("..\\..\\windows\\system32\\cmd.exe") == "cmd.exe"
    assert sanitize_filename("safe_report.pdf") == "safe_report.pdf"
    assert sanitize_filename("file\x00with\x00nulls.txt") == "filewithnulls.txt"
    assert sanitize_filename("") == "unnamed_document"


def test_validate_file_content_pdf_magic():
    """Verify PDF magic byte check."""
    validate_file_content(b"%PDF-1.7 header", ".pdf")
    with pytest.raises(UnsupportedMediaTypeError, match="not a valid PDF"):
        validate_file_content(b"NOT_A_PDF", ".pdf")


def test_validate_file_content_docx_magic():
    """Verify DOCX zip magic byte check."""
    validate_file_content(b"PK\x03\x04\x14\x00", ".docx")
    with pytest.raises(UnsupportedMediaTypeError, match="not a valid ZIP/Office"):
        validate_file_content(b"NOT_A_DOCX", ".docx")


def test_validate_file_content_binary_in_txt():
    """Verify binary content in txt file is rejected."""
    with pytest.raises(UnsupportedMediaTypeError, match="contains binary null bytes"):
        validate_file_content(b"Text with \x00 binary byte", ".txt")


def test_storage_service_save_and_sha256(tmp_path: Path, monkeypatch):
    """Verify DocumentStorageService computes SHA-256 and saves atomically."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    content = b"Knowledge document test text content."

    s3_key, file_path, sha256_hash, total_bytes = DocumentStorageService.save_document_stream(
        stream=io.BytesIO(content),
        workspace_id=ws_id,
        project_id=proj_id,
        document_id=doc_id,
        original_filename="sample.txt",
    )

    import hashlib
    expected_hash = hashlib.sha256(content).hexdigest()
    assert sha256_hash == expected_hash
    assert total_bytes == len(content)
    assert file_path.exists()
    assert s3_key == f"documents/{ws_id}/{proj_id}/{doc_id}.txt"


def test_storage_service_rejects_empty_file(tmp_path: Path, monkeypatch):
    """Verify 0-byte file upload is rejected with ValidationError."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    with pytest.raises(ValidationError, match="0 bytes"):
        DocumentStorageService.save_document_stream(
            stream=io.BytesIO(b""),
            workspace_id=uuid.uuid4(),
            project_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            original_filename="empty.txt",
        )


def test_storage_service_enforces_size_limit(tmp_path: Path, monkeypatch):
    """Verify file exceeding size limit raises PayloadTooLargeError."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    large_content = b"A" * 5000
    with pytest.raises(PayloadTooLargeError, match="exceeds maximum allowed limit"):
        DocumentStorageService.save_document_stream(
            stream=io.BytesIO(large_content),
            workspace_id=uuid.uuid4(),
            project_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            original_filename="large.txt",
            max_bytes=1000,
        )


def test_storage_service_unsupported_extension(tmp_path: Path, monkeypatch):
    """Verify unsupported file extension raises UnsupportedMediaTypeError."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    with pytest.raises(UnsupportedMediaTypeError, match="not supported"):
        DocumentStorageService.save_document_stream(
            stream=io.BytesIO(b"binary"),
            workspace_id=uuid.uuid4(),
            project_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            original_filename="script.exe",
        )


# ============================================================================
# 3. Deterministic Chunking Tests
# ============================================================================

def test_deterministic_chunking_consistency():
    """Verify identical text produces identical chunks with exact token counts."""
    chunker = DeterministicChunker(max_chunk_size=100, chunk_overlap=20)
    text = "The quick brown fox jumps over the lazy dog. " * 30

    doc1 = ExtractedDocument(sections=[ExtractedSection(text=text)], total_characters=len(text), format_type="txt")
    doc2 = ExtractedDocument(sections=[ExtractedSection(text=text)], total_characters=len(text), format_type="txt")

    chunks1 = chunker.chunk_document(doc1)
    chunks2 = chunker.chunk_document(doc2)

    assert len(chunks1) == len(chunks2)
    assert len(chunks1) > 1

    for c1, c2 in zip(chunks1, chunks2):
        assert c1.chunk_index == c2.chunk_index
        assert c1.chunk_text == c2.chunk_text
        assert c1.token_count == c2.token_count
        assert c1.token_count <= 100


def test_chunking_overlap_and_ordering():
    """Verify chunk indices are strictly monotonic and overlap is bounded."""
    chunker = DeterministicChunker(max_chunk_size=50, chunk_overlap=10)
    text = "Machine learning models require robust vector embeddings for semantic search. " * 20
    doc = ExtractedDocument(sections=[ExtractedSection(text=text)], total_characters=len(text), format_type="txt")

    chunks = chunker.chunk_document(doc)
    for idx, c in enumerate(chunks):
        assert c.chunk_index == idx
        assert c.token_count > 0
        assert len(c.chunk_text.strip()) > 0


def test_chunking_invalid_overlap():
    """Verify overlap >= max_chunk_size raises ValueError."""
    with pytest.raises(ValueError, match="strictly less than"):
        DeterministicChunker(max_chunk_size=50, chunk_overlap=50)


# ============================================================================
# 4. Embedding Provider Tests
# ============================================================================

def test_mock_embedding_provider_dimension_and_norm():
    """Verify MockEmbeddingProvider outputs 1536-dimensional L2-normalized vectors."""
    provider = MockEmbeddingProvider(dimension=1536)
    vec = provider.embed_text("Quantum error correction and topological qubits.")

    assert len(vec) == 1536
    # Compute L2 norm
    l2_norm = math.sqrt(sum(x * x for x in vec))
    assert abs(l2_norm - 1.0) < 1e-5
    # Verify no NaN or Inf
    assert all(math.isfinite(x) for x in vec)


def test_mock_embedding_provider_reproducibility():
    """Verify identical text produces identical vectors; distinct text produces distinct vectors."""
    provider = MockEmbeddingProvider()
    t1 = "Deterministic neural synthesis"
    t2 = "Autonomous research agent"

    v1_a = provider.embed_text(t1)
    v1_b = provider.embed_text(t1)
    v2 = provider.embed_text(t2)

    assert v1_a == v1_b
    assert v1_a != v2

    # Verify cosine distance between distinct texts is positive
    dot_product = sum(a * b for a, b in zip(v1_a, v2))
    assert dot_product < 0.99


def test_validate_vector_embedding():
    """Verify validation passes for valid vectors and fails on dimension/numerical errors."""
    valid = [0.1] * 1536
    validate_vector_embedding(valid, 1536)

    # Wrong dimension
    with pytest.raises(ValidationError, match="dimension mismatch"):
        validate_vector_embedding([0.1] * 512, 1536)

    # NaN value
    with pytest.raises(ValidationError, match="non-finite"):
        nan_vec = [0.1] * 1536
        nan_vec[10] = float("nan")
        validate_vector_embedding(nan_vec, 1536)

    # Inf value
    with pytest.raises(ValidationError, match="non-finite"):
        inf_vec = [0.1] * 1536
        inf_vec[5] = float("inf")
        validate_vector_embedding(inf_vec, 1536)


def test_embedding_factory_gated_openai():
    """Verify requesting OpenAI provider without authorization raises ProviderConfigurationError."""
    with pytest.raises(ProviderConfigurationError, match="not authorized in this phase"):
        get_embedding_provider("openai")


def test_embedding_factory_returns_mock():
    """Verify default factory returns MockEmbeddingProvider."""
    provider = get_embedding_provider("mock")
    assert isinstance(provider, MockEmbeddingProvider)
    assert provider.dimension == 1536
    assert provider.provider_name == "mock"


# ============================================================================
# 5. API and Outbox Integration Tests
# ============================================================================

@pytest.mark.asyncio
async def test_upload_document_api_success(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
    tmp_path: Path,
    monkeypatch,
):
    """Test successful document upload, atomic outbox event creation, and response schema."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    user = await create_user_helper(email="doc_upload@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    file_content = b"AXIOM Research Paper: Deep Learning Foundations.\nSection 1 text."
    files = {"file": ("paper.txt", file_content, "text/plain")}
    data = {"project_id": str(proj.id), "title": "Deep Learning Paper"}

    response = await client.post(
        f"/api/v1/workspaces/{ws.id}/documents",
        headers=headers,
        data=data,
        files=files,
    )
    assert response.status_code == 201
    res_data = response.json()

    doc_id = res_data["id"]
    assert res_data["title"] == "Deep Learning Paper"
    assert res_data["original_filename"] == "paper.txt"
    assert res_data["file_type"] == "txt"
    assert res_data["parsing_status"] == "pending"
    assert res_data["file_size_bytes"] == len(file_content)
    assert res_data["sha256_checksum"] is not None

    # Verify atomic outbox event in DB
    outbox_res = await db_session.execute(
        select(OutboxEvent).where(OutboxEvent.aggregate_id == uuid.UUID(doc_id))
    )
    outbox_event = outbox_res.scalar_one_or_none()
    assert outbox_event is not None
    assert outbox_event.aggregate_type == "documents"
    assert outbox_event.event_type == "document.ingest"
    assert outbox_event.status == "pending"


@pytest.mark.asyncio
async def test_upload_document_unauthenticated(client: AsyncClient):
    """Verify unauthenticated document upload is rejected with 401."""
    ws_id = uuid.uuid4()
    files = {"file": ("test.txt", b"Hello", "text/plain")}
    data = {"project_id": str(uuid.uuid4())}

    res = await client.post(f"/api/v1/workspaces/{ws_id}/documents", data=data, files=files)
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_upload_document_cross_workspace_forbidden(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify non-member cannot upload document to another workspace (403)."""
    user_a = await create_user_helper(email="owner@example.com")
    user_b = await create_user_helper(email="stranger@example.com")
    ws_a, proj_a = await create_workspace_and_project_helper(user_a)

    headers_b = await auth_headers_helper(user_b)
    files = {"file": ("test.txt", b"Content", "text/plain")}
    data = {"project_id": str(proj_a.id)}

    res = await client.post(f"/api/v1/workspaces/{ws_a.id}/documents", headers=headers_b, data=data, files=files)
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_upload_document_project_workspace_mismatch(
    client: AsyncClient,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify uploading with project_id not belonging to workspace returns 404."""
    user = await create_user_helper(email="ws_mismatch@example.com")
    ws_1, proj_1 = await create_workspace_and_project_helper(user)
    ws_2, proj_2 = await create_workspace_and_project_helper(user)

    headers = await auth_headers_helper(user)
    files = {"file": ("test.txt", b"Content", "text/plain")}
    # Send proj_2 ID to ws_1
    data = {"project_id": str(proj_2.id)}

    res = await client.post(f"/api/v1/workspaces/{ws_1.id}/documents", headers=headers, data=data, files=files)
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_list_and_get_documents_api(
    client: AsyncClient,
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    auth_headers_helper,
):
    """Verify listing workspace documents, pagination, and fetching details."""
    user = await create_user_helper(email="doc_list@example.com")
    ws, proj = await create_workspace_and_project_helper(user)
    headers = await auth_headers_helper(user)

    # Insert 2 test documents directly
    d1 = Document(
        workspace_id=ws.id,
        project_id=proj.id,
        title="Doc 1",
        original_filename="doc1.txt",
        file_type="txt",
        s3_key=f"documents/{ws.id}/{proj.id}/doc1.txt",
        parsing_status="completed",
    )
    d2 = Document(
        workspace_id=ws.id,
        project_id=proj.id,
        title="Doc 2",
        original_filename="doc2.txt",
        file_type="txt",
        s3_key=f"documents/{ws.id}/{proj.id}/doc2.txt",
        parsing_status="pending",
    )
    db_session.add_all([d1, d2])
    await db_session.commit()

    # List documents
    res = await client.get(f"/api/v1/workspaces/{ws.id}/documents", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2

    # Get single document
    get_res = await client.get(f"/api/v1/workspaces/{ws.id}/documents/{d1.id}", headers=headers)
    assert get_res.status_code == 200
    assert get_res.json()["title"] == "Doc 1"

    # Status endpoint
    status_res = await client.get(f"/api/v1/workspaces/{ws.id}/documents/{d1.id}/status", headers=headers)
    assert status_res.status_code == 200
    assert status_res.json()["parsing_status"] == "completed"


# ============================================================================
# 6. Outbox Dispatcher and Celery Task Integration
# ============================================================================

@pytest.mark.asyncio
async def test_outbox_dispatcher_routes_document_ingest(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
):
    """Verify outbox dispatcher routes aggregate_type='documents' to ingest_document task."""
    user = await create_user_helper(email="outbox_doc@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    doc_id = uuid.uuid4()
    event = OutboxEvent(
        workspace_id=ws.id,
        aggregate_type="documents",
        aggregate_id=doc_id,
        event_type="document.ingest",
        payload={"document_id": str(doc_id), "workspace_id": str(ws.id)},
        status="pending",
    )
    db_session.add(event)
    await db_session.commit()

    with patch("app.services.outbox_dispatcher.celery_app.send_task") as mock_send_task:
        count = await OutboxDispatcherService.dispatch_pending_events(db_session)
        assert count == 1
        mock_send_task.assert_called_once_with(
            "app.worker.tasks.ingest_document",
            kwargs={"document_id": str(doc_id), "workspace_id": str(ws.id)},
            queue="research_jobs",
        )

    await db_session.refresh(event)
    assert event.status == "published"


@pytest.mark.asyncio
async def test_worker_ingest_document_lifecycle_and_vector_persistence(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    tmp_path: Path,
    monkeypatch,
):
    """Verify Celery async worker extracts, chunks, embeds, and persists DocumentChunks into database."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    user = await create_user_helper(email="worker_doc@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    # 1. Save a text file via storage service
    doc_id = uuid.uuid4()
    text_content = (
        "AXIOM Neural Architecture Foundations.\n"
        "Section 1: Vector indexing with pgvector.\n"
        "Section 2: Hybrid cosine similarity search.\n"
    )
    s3_key, file_path, sha256_hash, total_bytes = DocumentStorageService.save_document_stream(
        stream=io.BytesIO(text_content.encode("utf-8")),
        workspace_id=ws.id,
        project_id=proj.id,
        document_id=doc_id,
        original_filename="architecture.txt",
    )

    # 2. Insert document record in pending state
    doc = Document(
        id=doc_id,
        workspace_id=ws.id,
        project_id=proj.id,
        title="Architecture Doc",
        original_filename="architecture.txt",
        file_type="txt",
        s3_key=s3_key,
        sha256_checksum=sha256_hash,
        file_size_bytes=total_bytes,
        parsing_status="pending",
    )
    db_session.add(doc)
    await db_session.commit()

    # 3. Execute worker ingestion async
    await _ingest_document_async(doc_id, ws.id)

    # 4. Verify document status transitioned to completed
    await db_session.refresh(doc)
    assert doc.parsing_status == "completed"

    # 5. Verify persisted DocumentChunk records
    chunk_res = await db_session.execute(
        select(DocumentChunk)
        .where(DocumentChunk.document_id == doc_id, DocumentChunk.workspace_id == ws.id)
        .order_by(DocumentChunk.chunk_index.asc())
    )
    chunks = list(chunk_res.scalars().all())
    assert len(chunks) >= 1

    for c in chunks:
        assert c.workspace_id == ws.id
        assert c.embedding_dimension == 1536
        assert c.embedding_provider == "mock"
        assert c.is_normalized is True
        assert c.embedding is not None
        assert len(c.embedding) == 1536
        assert c.token_count > 0
        assert c.chunk_metadata["document_id"] == str(doc_id)


@pytest.mark.asyncio
async def test_worker_ingest_idempotency(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    tmp_path: Path,
    monkeypatch,
):
    """Verify duplicate ingestion execution on an already completed document is safely skipped."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    user = await create_user_helper(email="worker_idemp@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    doc_id = uuid.uuid4()
    s3_key, file_path, sha256_hash, total_bytes = DocumentStorageService.save_document_stream(
        stream=io.BytesIO(b"Idempotent document test."),
        workspace_id=ws.id,
        project_id=proj.id,
        document_id=doc_id,
        original_filename="idemp.txt",
    )

    doc = Document(
        id=doc_id,
        workspace_id=ws.id,
        project_id=proj.id,
        title="Idemp Doc",
        original_filename="idemp.txt",
        file_type="txt",
        s3_key=s3_key,
        parsing_status="completed",  # Already completed
    )
    db_session.add(doc)
    await db_session.commit()

    # Ingest should skip without error
    await _ingest_document_async(doc_id, ws.id)
    await db_session.refresh(doc)
    assert doc.parsing_status == "completed"


@pytest.mark.asyncio
async def test_worker_ingest_failure_transition(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    tmp_path: Path,
    monkeypatch,
):
    """Verify worker transitions document status to 'failed' if file is missing or corrupted."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    user = await create_user_helper(email="worker_fail@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    doc_id = uuid.uuid4()
    # Create doc pointing to a nonexistent file
    doc = Document(
        id=doc_id,
        workspace_id=ws.id,
        project_id=proj.id,
        title="Missing Doc",
        original_filename="missing.txt",
        file_type="txt",
        s3_key=f"documents/{ws.id}/{proj.id}/{doc_id}.txt",
        parsing_status="pending",
    )
    db_session.add(doc)
    await db_session.commit()

    # Execution should fail and update status to 'failed'
    with pytest.raises(Exception):
        await _ingest_document_async(doc_id, ws.id)

    await db_session.refresh(doc)
    assert doc.parsing_status == "failed"


@pytest.mark.asyncio
async def test_worker_ingest_concurrent_duplicate_claim_prevented(
    tmp_path: Path,
    monkeypatch,
):
    """Two concurrent deliveries for the same pending document allow only one worker to extract and embed."""
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.db.base import Base
    from app.db.models.identity import User
    from app.db.models.projects import Project
    from app.db.models.workspaces import Workspace, WorkspaceMember
    from app.worker import tasks

    db_path = tmp_path / "concurrent_doc_claim.db"
    isolated_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    IsolatedSessionLocal = async_sessionmaker(
        bind=isolated_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    try:
        async with isolated_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path / "docs"))
        monkeypatch.setattr(tasks, "get_worker_session_factory", lambda: IsolatedSessionLocal)

        user_id = uuid.uuid4()
        ws_id = uuid.uuid4()
        proj_id = uuid.uuid4()
        doc_id = uuid.uuid4()

        s3_key, _, sha256_hash, total_bytes = DocumentStorageService.save_document_stream(
            stream=io.BytesIO(
                b"Concurrent document ingestion claim test content.\nSecond line for deterministic chunking."
            ),
            workspace_id=ws_id,
            project_id=proj_id,
            document_id=doc_id,
            original_filename="concurrent_doc.txt",
        )

        async with IsolatedSessionLocal() as setup_session:
            setup_session.add(
                User(
                    id=user_id,
                    email="conc_doc@example.com",
                    hashed_password="hashed_password",
                    full_name="Conc Doc User",
                    is_active=True,
                    is_verified=True,
                )
            )
            setup_session.add(Workspace(id=ws_id, name="Conc Doc WS", slug=f"conc-doc-{uuid.uuid4().hex[:6]}"))
            await setup_session.flush()
            setup_session.add(
                WorkspaceMember(workspace_id=ws_id, user_id=user_id, role="workspace_admin", is_active=True)
            )
            setup_session.add(Project(id=proj_id, workspace_id=ws_id, name="Conc Doc Proj"))
            setup_session.add(
                Document(
                    id=doc_id,
                    workspace_id=ws_id,
                    project_id=proj_id,
                    title="Concurrent Doc",
                    original_filename="concurrent_doc.txt",
                    file_type="txt",
                    s3_key=s3_key,
                    sha256_checksum=sha256_hash,
                    file_size_bytes=total_bytes,
                    parsing_status="pending",
                )
            )
            await setup_session.commit()

        extract_calls = 0
        embed_calls = 0
        orig_extract = tasks.extract_document_text
        orig_get_provider = tasks.get_embedding_provider

        def tracked_extract(*args, **kwargs):
            nonlocal extract_calls
            extract_calls += 1
            return orig_extract(*args, **kwargs)

        def tracked_get_provider():
            nonlocal embed_calls
            embed_calls += 1
            return orig_get_provider()

        monkeypatch.setattr(tasks, "extract_document_text", tracked_extract)
        monkeypatch.setattr(tasks, "get_embedding_provider", tracked_get_provider)

        await asyncio.gather(
            _ingest_document_async(doc_id, ws_id),
            _ingest_document_async(doc_id, ws_id),
        )

        assert extract_calls == 1
        assert embed_calls == 1

        async with IsolatedSessionLocal() as verify_session:
            final_doc = (
                await verify_session.execute(
                    select(Document).where(Document.id == doc_id, Document.workspace_id == ws_id)
                )
            ).scalar_one()
            assert final_doc.parsing_status == "completed"

            chunks = list(
                (
                    await verify_session.execute(
                        select(DocumentChunk)
                        .where(DocumentChunk.document_id == doc_id, DocumentChunk.workspace_id == ws_id)
                        .order_by(DocumentChunk.chunk_index.asc())
                    )
                )
                .scalars()
                .all()
            )
            assert len(chunks) >= 1
            assert all(c.embedding is not None and len(c.embedding) == 1536 for c in chunks)
    finally:
        await isolated_engine.dispose()


@pytest.mark.asyncio
async def test_worker_ingest_skips_already_processing_document(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    tmp_path: Path,
    monkeypatch,
):
    """A document already in 'processing' status is safely skipped without extraction or embedding."""
    from app.worker import tasks

    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    user = await create_user_helper(email="worker_doc_processing@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    doc_id = uuid.uuid4()
    s3_key, _, sha256_hash, total_bytes = DocumentStorageService.save_document_stream(
        stream=io.BytesIO(b"Already processing document."),
        workspace_id=ws.id,
        project_id=proj.id,
        document_id=doc_id,
        original_filename="processing.txt",
    )

    doc = Document(
        id=doc_id,
        workspace_id=ws.id,
        project_id=proj.id,
        title="Processing Doc",
        original_filename="processing.txt",
        file_type="txt",
        s3_key=s3_key,
        sha256_checksum=sha256_hash,
        file_size_bytes=total_bytes,
        parsing_status="processing",
    )
    db_session.add(doc)
    await db_session.commit()

    def unexpected_extract(*args, **kwargs):
        raise AssertionError("Extraction must not run for a document already in 'processing'")

    def unexpected_provider():
        raise AssertionError("Embedding provider must not be invoked for a document already in 'processing'")

    monkeypatch.setattr(tasks, "extract_document_text", unexpected_extract)
    monkeypatch.setattr(tasks, "get_embedding_provider", unexpected_provider)

    await _ingest_document_async(doc_id, ws.id)

    await db_session.refresh(doc)
    assert doc.parsing_status == "processing"

    chunks = list(
        (
            await db_session.execute(
                select(DocumentChunk).where(DocumentChunk.document_id == doc_id, DocumentChunk.workspace_id == ws.id)
            )
        )
        .scalars()
        .all()
    )
    assert chunks == []


@pytest.mark.asyncio
async def test_worker_ingest_retries_failed_document_successfully(
    db_session: AsyncSession,
    create_user_helper,
    create_workspace_and_project_helper,
    tmp_path: Path,
    monkeypatch,
):
    """A document in 'failed' status can be reclaimed and ingested on Celery retry."""
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(tmp_path))

    user = await create_user_helper(email="worker_doc_retry@example.com")
    ws, proj = await create_workspace_and_project_helper(user)

    doc_id = uuid.uuid4()
    s3_key, _, sha256_hash, total_bytes = DocumentStorageService.save_document_stream(
        stream=io.BytesIO(b"Retry ingestion after transient failure.\nRecovered document content."),
        workspace_id=ws.id,
        project_id=proj.id,
        document_id=doc_id,
        original_filename="retry_doc.txt",
    )

    doc = Document(
        id=doc_id,
        workspace_id=ws.id,
        project_id=proj.id,
        title="Retry Doc",
        original_filename="retry_doc.txt",
        file_type="txt",
        s3_key=s3_key,
        sha256_checksum=sha256_hash,
        file_size_bytes=total_bytes,
        parsing_status="failed",
    )
    db_session.add(doc)
    await db_session.commit()

    await _ingest_document_async(doc_id, ws.id)

    await db_session.refresh(doc)
    assert doc.parsing_status == "completed"

    chunks = list(
        (
            await db_session.execute(
                select(DocumentChunk).where(DocumentChunk.document_id == doc_id, DocumentChunk.workspace_id == ws.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(chunks) >= 1
    assert all(c.embedding is not None and len(c.embedding) == 1536 for c in chunks)
