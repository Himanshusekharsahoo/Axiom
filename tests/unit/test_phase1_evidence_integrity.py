"""Phase 1 (P0) Evidence Integrity, Lexical Retrieval, Relevance Gate, Attribution & Provenance Tests."""

from __future__ import annotations

import json
import uuid
from collections import namedtuple
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from app.engine.native.evidence.models import (
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.retriever import NativeHybridRetriever
from app.engine.native.orchestrator.models import NativeResearchResult
from app.engine.native.perspective_discovery.models import EpistemicStance, ResearchDomain
from app.engine.native.planning.models import (
    ResearchPlan,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)
from app.services.providers.embedding_provider import MockEmbeddingProvider
from app.services.retrieval.attribution import (
    extract_page_number,
    resolve_document_attribution,
)
from app.services.retrieval.lexical_search import (
    DEFAULT_MIN_LEXICAL_SCORE,
    NativeLexicalSearchService,
)
from app.services.retrieval.vector_search import (
    NativeVectorSearchService,
    RetrievedPassage,
    VectorSearchResult,
)
from app.worker.tasks import _normalize_native_result


MockLexRow = namedtuple(
    "MockLexRow",
    [
        "chunk_id",
        "document_id",
        "document_title",
        "document_filename",
        "document_file_type",
        "chunk_index",
        "chunk_text",
        "token_count",
        "workspace_id",
        "project_id",
        "chunk_metadata",
    ],
)


def _sample_corpus_rows(ws_id: uuid.UUID, proj_id: uuid.UUID):
    pg_doc_id = uuid.uuid4()
    mysql_p1_id = uuid.uuid4()
    mysql_p2_id = uuid.uuid4()  # Deliberately reproduces conflicting stored title without DB mutation
    return [
        MockLexRow(
            chunk_id=uuid.uuid4(),
            document_id=pg_doc_id,
            document_title="postgresql-19-A4",
            document_filename="postgresql-19-A4.pdf",
            document_file_type="pdf",
            chunk_index=10,
            chunk_text=(
                "PostgreSQL indexing supports B-tree, Hash, GiST, SP-GiST, GIN, and BRIN index types. "
                "GIN indexes accelerate JSONB containment and full-text query optimization in PostgreSQL."
            ),
            token_count=34,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={"page_number": 412, "token_start": 0, "token_end": 34},
        ),
        MockLexRow(
            chunk_id=uuid.uuid4(),
            document_id=mysql_p1_id,
            document_title="refman-8.4-en.a4_compressed_compressed2-0001-3000",
            document_filename="refman-8.4-en.a4_compressed_compressed2-0001-3000.pdf",
            document_file_type="pdf",
            chunk_index=5231,
            chunk_text=(
                "MySQL InnoDB storage engine implements ACID transactions with commit, rollback, "
                "redo logs, and repeatable-read transaction isolation by default."
            ),
            token_count=26,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={"page_number": 2105, "token_start": 0, "token_end": 26},
        ),
        MockLexRow(
            chunk_id=uuid.uuid4(),
            document_id=mysql_p2_id,
            document_title="postgresql-19-A4",  # Misleading stored title, MySQL filename
            document_filename="refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf",
            document_file_type="pdf",
            chunk_index=484,
            chunk_text=(
                "MySQL InnoDB buffer pool, adaptive hash index, and InnoDB transaction lock waits "
                "can be inspected via INFORMATION_SCHEMA and performance_schema metrics."
            ),
            token_count=25,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={"page_number": 3275, "token_start": 0, "token_end": 25},
        ),
    ]


def _make_lex_session(rows):
    session = AsyncMock()
    res = MagicMock()
    res.all.return_value = rows
    session.execute.return_value = res
    return session


# ---------------------------------------------------------------------------
# P0-A & P0-B: Mock Mode Lexical Retrieval & Minimum Relevance Gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mock_lexical_retrieval_ranks_relevant_postgres_and_mysql_passages():
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    rows = _sample_corpus_rows(ws_id, proj_id)
    session = _make_lex_session(rows)
    svc = NativeLexicalSearchService()

    pg_res = await svc.search_async(
        session=session,
        workspace_id=ws_id,
        project_id=proj_id,
        query="PostgreSQL indexing B-tree GIN query optimization",
        top_k=5,
        enforce_workspace_context=False,
    )
    assert pg_res.retrieval_method == "lexical_bm25"
    assert pg_res.total_matched >= 1
    assert pg_res.passages[0].document_filename == "postgresql-19-A4.pdf"
    assert pg_res.passages[0].similarity_score >= DEFAULT_MIN_LEXICAL_SCORE

    mysql_res = await svc.search_async(
        session=session,
        workspace_id=ws_id,
        project_id=proj_id,
        query="MySQL InnoDB ACID transactions commit rollback isolation",
        top_k=5,
        enforce_workspace_context=False,
    )
    assert mysql_res.total_matched >= 1
    assert mysql_res.passages[0].document_filename.startswith("refman-8.4-en")
    assert mysql_res.passages[0].similarity_score >= DEFAULT_MIN_LEXICAL_SCORE


@pytest.mark.asyncio
async def test_mock_lexical_retrieval_rejects_unrelated_queries_and_tracks_gate():
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    rows = _sample_corpus_rows(ws_id, proj_id)
    session = _make_lex_session(rows)
    svc = NativeLexicalSearchService()

    res_none = await svc.search_async(
        session=session,
        workspace_id=ws_id,
        project_id=proj_id,
        query="bananaspaceship xyzzy999",
        top_k=5,
        enforce_workspace_context=False,
    )
    assert res_none.total_matched == 0
    assert res_none.passages == []

    # Single tangential term hit below multi-term gate / score floor is rejected
    res_weak = await svc.search_async(
        session=session,
        workspace_id=ws_id,
        project_id=proj_id,
        query="quantum physics dark matter default cosmology",
        top_k=5,
        enforce_workspace_context=False,
    )
    assert res_weak.total_matched == 0
    assert res_weak.passages == []
    assert res_weak.rejected_below_threshold >= 1


@pytest.mark.asyncio
async def test_mock_lexical_retrieval_enforces_project_scope_in_sql():
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    session = _make_lex_session([])
    svc = NativeLexicalSearchService(use_session_cache=False)

    await svc.search_async(
        session=session,
        workspace_id=ws_id,
        project_id=proj_id,
        query="PostgreSQL indexing",
        enforce_workspace_context=False,
    )
    stmt = session.execute.call_args[0][0]
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "document_chunks.workspace_id =" in sql
    assert "documents.workspace_id =" in sql
    assert "documents.project_id =" in sql
    assert "documents.parsing_status =" in sql


@pytest.mark.asyncio
async def test_hybrid_retriever_separates_mock_lexical_from_mock_vectors_and_gates_semantic():
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    rows = _sample_corpus_rows(ws_id, proj_id)
    session = _make_lex_session(rows)

    # MockEmbeddingProvider triggers lexical_bm25 automatically, never vector_cosine
    mock_vec_svc = NativeVectorSearchService(embedding_provider=MockEmbeddingProvider())
    retriever = NativeHybridRetriever(
        vector_service=mock_vec_svc,
        lexical_service=NativeLexicalSearchService(),
        is_offline=True,
    )
    plan = ResearchPlan(
        topic="Compare PostgreSQL indexing and MySQL transactions",
        normalized_goal="Compare PostgreSQL indexing and MySQL transactions",
        domain=ResearchDomain.TECHNOLOGY,
        budget=RetrievalBudget(max_tasks=2, max_questions_per_task=1, max_local_passages=5),
        tasks=[
            ResearchTask(
                task_id="t1",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Analyze PostgreSQL indexing",
                target_questions=["PostgreSQL indexing B-tree GIN"],
                retrieval_target=RetrievalTarget.LOCAL_VECTOR,
            )
        ],
    )
    # Bypass set_workspace_context on mock session
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.services.retrieval.lexical_search.set_workspace_context", AsyncMock())
        collection = await retriever.retrieve_for_plan_async(
            plan=plan,
            session=session,
            workspace_id=ws_id,
            project_id=proj_id,
        )

    assert len(collection.passages) >= 1
    assert all(p.retrieval_method == "lexical_bm25" for p in collection.passages)
    assert collection.retrieval_stats["local_retrieval_mode"] == "lexical_bm25"
    assert collection.retrieval_stats["mock_mode_active"] is True

    # Semantic path enforces min_semantic_similarity so random 0.08 vectors never pass
    prod_vec_mock = AsyncMock(spec=NativeVectorSearchService)
    prod_vec_mock.provider = MagicMock(provider_name="openai", model_name="text-embedding-3-small", dimension=1536)
    prod_vec_mock.search_async.return_value = VectorSearchResult(
        passages=[
            RetrievedPassage(
                chunk_id=uuid.uuid4(),
                document_id=uuid.uuid4(),
                document_title="Random Noise",
                document_filename="noise.pdf",
                chunk_index=0,
                text="Irrelevant random passage.",
                distance=0.92,
                similarity_score=0.08,
                token_count=4,
                workspace_id=ws_id,
                project_id=proj_id,
                chunk_metadata={},
            )
        ],
        total_matched=1,
        query="test",
        embedding_provider="openai",
        embedding_model="text-embedding-3-small",
    )
    sem_retriever = NativeHybridRetriever(
        vector_service=prod_vec_mock,
        is_mock_mode=False,
        min_semantic_similarity=0.25,
    )
    sem_collection = await sem_retriever.retrieve_for_plan_async(
        plan=plan,
        session=AsyncMock(),
        workspace_id=ws_id,
        project_id=proj_id,
    )
    assert sem_collection.passages == []
    assert sem_collection.retrieval_stats["rejected_low_relevance_count"] == 1


# ---------------------------------------------------------------------------
# P0-B & P0-C: Sufficiency Diagnostics & Conditional Mock Mode Disclosure
# ---------------------------------------------------------------------------


def test_sufficiency_not_granted_without_substantiated_claims_or_passages():
    builder = NativeReportBuilder(is_offline=False)
    empty_knowledge = SynthesizedKnowledge(
        research_objective="Unsupported comparison",
        claims=[],
    )
    orphan_passage = EvidencePassage(
        evidence_id="ev_1",
        text="Minimal passage with no substantiated claims extracted.",
        source=EvidenceSource(source_type=SourceType.LOCAL_DOCUMENT, title="Doc"),
        retrieval_score=0.5,
        retrieval_method="vector_cosine",
        query="test",
    )
    report = builder.build_report(
        knowledge=empty_knowledge,
        passages=[orphan_passage],
        evidence_diagnostics={
            "mock_mode_enabled": False,
            "is_offline": False,
            "rejected_low_relevance_count": 4,
        },
    )
    diag = report.metadata.audit_metadata["evidence_diagnostics"]
    assert diag["evidence_status"] == "insufficient_evidence"


def test_mock_mode_disclosure_conditional_on_mock_mode_flag():
    source = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=uuid.uuid4(),
        chunk_id=uuid.uuid4(),
        title="PostgreSQL 19.0 Documentation",
        domain="local_vault",
    )
    passage = EvidencePassage(
        evidence_id="ev_pg_lex_1",
        text="PostgreSQL GIN indexes speed up containment queries.",
        source=source,
        retrieval_score=0.78,
        retrieval_method="lexical_bm25",
        query="PostgreSQL GIN index",
    )
    claim = AtomicClaim(
        claim_id="c1",
        claim_text="PostgreSQL GIN indexes accelerate containment queries.",
        topic="Indexing",
        evidence_ids=["ev_pg_lex_1"],
        supporting_evidence_ids=["ev_pg_lex_1"],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    knowledge = SynthesizedKnowledge(research_objective="PostgreSQL Indexing", claims=[claim])
    builder = NativeReportBuilder(is_offline=True)

    # Mock mode -> notice present cleanly
    mock_report = builder.build_report(
        knowledge=knowledge,
        passages=[passage],
        evidence_diagnostics={
            "mock_mode_enabled": True,
            "is_offline": True,
            "local_retrieval_mode": "lexical_bm25",
        },
    )
    mock_diag = mock_report.metadata.audit_metadata["evidence_diagnostics"]
    assert mock_diag["evidence_status"] == "mock_mode_lexical"
    assert mock_diag["is_zero_evidence"] is False
    assert "Mock Mode" in (mock_diag.get("mock_mode_notice") or "")
    assert "lexical matching" in (mock_diag.get("mock_mode_notice") or "")
    assert "bypassed" in (mock_diag.get("mock_mode_notice") or "")
    assert "> **Mock Mode Notice**:" in mock_report.to_markdown()
    assert any("Mock Mode" in lim for lim in mock_report.metadata.limitations)

    # Production mode -> zero Mock Mode notice
    prod_report = builder.build_report(
        knowledge=knowledge,
        passages=[passage],
        evidence_diagnostics={
            "mock_mode_enabled": False,
            "is_offline": False,
            "local_retrieval_mode": "vector_cosine",
        },
    )
    prod_diag = prod_report.metadata.audit_metadata["evidence_diagnostics"]
    assert prod_diag["evidence_status"] == "sufficient"
    assert prod_diag.get("mock_mode_notice") is None
    assert "Mock Mode Notice" not in prod_report.to_markdown()
    assert not any("Mock Mode" in lim for lim in prod_report.metadata.limitations)


# ---------------------------------------------------------------------------
# P0-D & P0-E: Attribution Resolution & Local Citation Provenance
# ---------------------------------------------------------------------------


def test_document_attribution_resolves_conflicting_titles_without_hardcoding():
    # Conflicting slug title + MySQL filename + PDF title -> resolves to MySQL PDF title
    resolved_with_pdf = resolve_document_attribution(
        stored_title="postgresql-19-A4",
        original_filename="refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf",
        pdf_title="MySQL 8.4 Reference Manual - Including MySQL NDB Cluster 8.4",
    )
    assert "MySQL 8.4" in resolved_with_pdf
    assert "postgresql" not in resolved_with_pdf.lower()

    # Without PDF file on disk -> resolves cleanly to authoritative filename stem
    resolved_no_pdf = resolve_document_attribution(
        stored_title="postgresql-19-A4",
        original_filename="refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf",
        pdf_title=None,
    )
    assert resolved_no_pdf == "refman-8.4-en.a4_compressed_compressed2-3001-6056"

    # Valid stored titles remain unchanged
    assert (
        resolve_document_attribution(
            stored_title="postgresql-19-A4",
            original_filename="postgresql-19-A4.pdf",
            pdf_title="PostgreSQL 19.0 Documentation",
        )
        == "postgresql-19-A4"
    )
    assert (
        resolve_document_attribution(
            stored_title="Quantum Computing Primer",
            original_filename="quantum_primer.pdf",
        )
        == "Quantum Computing Primer"
    )
    assert (
        resolve_document_attribution(
            stored_title="Custom Architecture Notes",
            original_filename="upload_99.pdf",
        )
        == "Custom Architecture Notes"
    )

    # Missing metadata uses generic placeholder without fabricating product names
    assert resolve_document_attribution(None, None, None) == "Untitled Document"


def test_citation_provenance_preserves_document_filename_and_optional_page():
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    chunk_with_page = uuid.uuid4()
    chunk_no_page = uuid.uuid4()

    assert extract_page_number({"page_number": 3026}) == 3026
    assert extract_page_number({"token_start": 0}) is None

    source_with_page = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=doc_id,
        chunk_id=chunk_with_page,
        workspace_id=ws_id,
        project_id=proj_id,
        title="MySQL 8.4 Reference Manual - Including MySQL NDB Cluster 8.4",
        domain="local_vault",
        provenance_metadata={
            "original_filename": "refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf",
            "chunk_index": 5012,
            "page_number": 3026,
        },
    )
    source_without_page = EvidenceSource(
        source_type=SourceType.LOCAL_DOCUMENT,
        document_id=doc_id,
        chunk_id=chunk_no_page,
        workspace_id=ws_id,
        project_id=proj_id,
        title="Notes Document",
        domain="local_vault",
        provenance_metadata={
            "original_filename": "notes.txt",
            "chunk_index": 2,
        },
    )
    p1 = EvidencePassage(
        evidence_id="ev_mysql_p1",
        text="InnoDB buffer pool manages cached table and index data.",
        source=source_with_page,
        retrieval_score=0.82,
        retrieval_method="lexical_bm25",
        query="InnoDB buffer pool",
    )
    p2 = EvidencePassage(
        evidence_id="ev_notes_p2",
        text="Replication lag should be monitored across read replicas.",
        source=source_without_page,
        retrieval_score=0.71,
        retrieval_method="lexical_bm25",
        query="Replication lag",
    )
    claims = [
        AtomicClaim(
            claim_id="c1",
            claim_text="InnoDB buffer pool caches table and index data.",
            topic="Caching",
            evidence_ids=["ev_mysql_p1"],
            supporting_evidence_ids=["ev_mysql_p1"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        ),
        AtomicClaim(
            claim_id="c2",
            claim_text="Replication lag should be monitored.",
            topic="Replication",
            evidence_ids=["ev_notes_p2"],
            supporting_evidence_ids=["ev_notes_p2"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        ),
    ]
    knowledge = SynthesizedKnowledge(research_objective="MySQL Architecture", claims=claims)
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(knowledge=knowledge, passages=[p1, p2])

    c1 = next(c for c in report.citations if c.evidence_id == "ev_mysql_p1")
    c2 = next(c for c in report.citations if c.evidence_id == "ev_notes_p2")

    assert c1.document_id == str(doc_id)
    assert c1.chunk_id == str(chunk_with_page)
    assert c1.original_filename == "refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf"
    assert c1.chunk_index == 5012
    assert c1.page_number == 3026
    assert "Page 3026" in c1.format_reference()
    assert "refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf" in c1.format_reference()

    # Must not invent page_number when unavailable
    assert c2.page_number is None
    assert "Page" not in c2.format_reference()
    assert "notes.txt" in c2.format_reference()

    # Worker normalization preserves local provenance in report_json and leaves HTTP references web-only
    from app.engine.native.evidence.models import EvaluatedEvidenceCollection

    native_res = NativeResearchResult(
        job_id=uuid.uuid4(),
        workspace_id=ws_id,
        status="completed",
        report=report,
        evidence=EvaluatedEvidenceCollection(objective="MySQL Architecture", passages=[p1, p2]),
    )
    _md, _outline, references, report_json, _draft = _normalize_native_result(native_res)
    assert len(references) == len(report.citations) == 2
    ref1 = next(r for r in references if r["document_id"] == str(doc_id))
    assert ref1["source_type"] == "local_document"
    assert ref1["url"] is None
    assert ref1["chunk_id"] == str(chunk_with_page)
    assert ref1["page"] == 3026
    assert ref1["citation_index"] == c1.citation_number
    parsed = json.loads(report_json.decode("utf-8"))
    assert parsed["evidence_sources"]["ev_mysql_p1"]["page_number"] == 3026
    assert (
        parsed["evidence_sources"]["ev_mysql_p1"]["original_filename"]
        == "refman-8.4-en.a4_compressed_compressed2-3001-6056.pdf"
    )
