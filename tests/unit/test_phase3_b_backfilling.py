"""Unit tests for Research Phase 3 — Workstream P3-B: High-Signal Targeted Gap Backfilling."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.engine.native.backfilling.backfiller import NativeGapBackfiller
from app.engine.native.backfilling.models import BackfillTerminationReason, BackfillingConfig
from app.engine.native.backfilling.query_generator import TargetedQueryGenerator
from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageMetrics,
    GapCategory,
    GapSeverity,
    ResearchGapRecord,
)
from app.engine.native.evidence.models import EvidencePassage, EvidenceSource, SourceType
from app.engine.native.evidence.retriever import NativeHybridRetriever
from app.engine.native.perspective_discovery.models import EpistemicStance, ResearchDomain
from app.engine.native.planning.models import ResearchPlan, ResearchTask
from app.services.retrieval.lexical_search import NativeLexicalSearchService


def test_query_generator_concise_facet_targeted_non_medical() -> None:
    """Long multi-facet database topics must produce facet-specific queries without biomedical noise."""
    long_topic = (
        "Compare PostgreSQL 19.0 and MySQL 8.4 for multi-tenant SaaS workloads across "
        "ACID MVCC isolation, indexing, replication, observability, and security"
    )
    gen = TargetedQueryGenerator(is_offline=True)

    gap_weak = ResearchGapRecord(
        gap_id="gap_001",
        category=GapCategory.WEAK_EVIDENCE,
        severity=GapSeverity.MEDIUM,
        title="Weak Evidence Depth for Security Architecture & Privileges",
        description="Dimension 'Security Architecture & Privileges' relies on weak passages.",
        related_dimension_name="Security Architecture & Privileges",
        perspective_stance="skeptical",
        why_it_matters="Security gaps cause vulnerability.",
        suggested_direction="Retrieve official security and RBAC privilege documentation.",
    )
    queries = gen.generate_queries_for_gap(gap_weak, topic=long_topic, max_queries=2)
    assert len(queries) == 2
    assert queries[0].perspective_stance == "skeptical"
    joined = " ".join(q.query_text.lower() for q in queries)
    assert "security architecture" in joined
    assert "clinical trial" not in joined
    assert "systematic review" not in joined
    # Must NOT start every query with the same 80-char prompt preamble
    assert not any(q.query_text.lower().startswith("compare postgresql 19.0 and mysql 8.4 for multi-tenant saas") for q in queries)


@pytest.mark.asyncio
async def test_lexical_search_excludes_known_chunks_and_handles_exhausted_pool() -> None:
    """Lexical retrieval excludes seen chunk_ids so next-best unseen chunks advance, and handles empty remainder gracefully."""
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    cid1, cid2, cid3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    rows = [
        SimpleNamespace(
            chunk_id=cid1,
            document_id=doc_id,
            document_title="PostgreSQL 19.0 Manual",
            document_filename="postgres.pdf",
            document_file_type="pdf",
            chunk_index=1,
            chunk_text="PostgreSQL row-level security policies enforce tenant isolation and role privileges.",
            token_count=12,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={"page_number": 42},
        ),
        SimpleNamespace(
            chunk_id=cid2,
            document_id=doc_id,
            document_title="PostgreSQL 19.0 Manual",
            document_filename="postgres.pdf",
            document_file_type="pdf",
            chunk_index=2,
            chunk_text="PostgreSQL role privileges and SSL client authentication protect tenant security boundaries.",
            token_count=12,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={"page_number": 43},
        ),
        SimpleNamespace(
            chunk_id=cid3,
            document_id=doc_id,
            document_title="PostgreSQL 19.0 Manual",
            document_filename="postgres.pdf",
            document_file_type="pdf",
            chunk_index=3,
            chunk_text="Security privileges apply at database, schema, table, and row policy layers.",
            token_count=12,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={"page_number": 44},
        ),
    ]

    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = rows
    mock_session.execute.return_value = mock_result

    service = NativeLexicalSearchService(use_session_cache=False)

    with patch("app.services.retrieval.lexical_search.set_workspace_context", new=AsyncMock()), \
         patch("app.services.retrieval.lexical_search.read_pdf_title_cached", return_value="PostgreSQL 19.0 Manual"):
        res_all = await service.search_async(
            session=mock_session,
            workspace_id=ws_id,
            project_id=proj_id,
            query="PostgreSQL security privileges tenant",
            top_k=2,
        )
        assert len(res_all.passages) == 2

        seen = [p.chunk_id for p in res_all.passages]
        res_unseen = await service.search_async(
            session=mock_session,
            workspace_id=ws_id,
            project_id=proj_id,
            query="PostgreSQL security privileges tenant",
            top_k=2,
            exclude_chunk_ids=seen,
        )
        assert len(res_unseen.passages) == 1
        assert res_unseen.passages[0].chunk_id not in set(seen)

        # Exhausted pool: excluding all 3 chunks returns empty list cleanly without exception
        res_empty = await service.search_async(
            session=mock_session,
            workspace_id=ws_id,
            project_id=proj_id,
            query="PostgreSQL security privileges tenant",
            top_k=2,
            exclude_chunk_ids=[cid1, cid2, cid3],
        )
        assert res_empty.passages == []


@pytest.mark.asyncio
async def test_backfiller_preserves_stance_and_reduces_duplicates() -> None:
    """Backfiller preserves analytical/practitioner/skeptical gap stances and keeps duplicate ratio < 35%."""
    ws_id = uuid.uuid4()
    proj_id = uuid.uuid4()
    doc_id_pg = uuid.uuid4()
    doc_id_my = uuid.uuid4()
    seen_cid = uuid.uuid4()
    fresh_cid_1 = uuid.uuid4()
    fresh_cid_2 = uuid.uuid4()
    fresh_cid_3 = uuid.uuid4()

    initial_p = EvidencePassage(
        evidence_id="ev_init_1",
        text="Initial PostgreSQL overview passage.",
        source=EvidenceSource(
            source_type=SourceType.LOCAL_DOCUMENT,
            document_id=doc_id_pg,
            chunk_id=seen_cid,
            workspace_id=ws_id,
            project_id=proj_id,
            title="PostgreSQL 19.0 Manual",
            domain="local_vault",
        ),
        query="postgres overview",
    )

    cov_plan = ResearchPlan(
        topic="Compare PostgreSQL 19.0 and MySQL 8.4 security architecture",
        normalized_goal="Compare PostgreSQL 19.0 and MySQL 8.4 security architecture",
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="task_pract",
                perspective_stance=EpistemicStance.PRACTITIONER,
                objective="Analyze replication failover recovery in production",
                target_questions=["How do PostgreSQL and MySQL recover from replication lag?"],
            ),
            ResearchTask(
                task_id="task_skept",
                perspective_stance=EpistemicStance.SKEPTICAL,
                objective="Analyze security privilege escalation risks",
                target_questions=["What privilege escalation edge cases exist under RLS?"],
            ),
        ],
        metadata={
            "domain_detected_dimensions": [
                "Replication Failover & Recovery",
                "Security Vulnerabilities & Privileges",
            ]
        },
    )
    assessor = NativeCoverageAssessor(is_offline=True)
    initial_cov = assessor.assess(plan=cov_plan, passages=[initial_p])
    # Confirm coverage gaps preserve originating stance
    q_gaps = [g for g in initial_cov.gaps if g.category == GapCategory.UNANSWERED_RESEARCH_QUESTION]
    stances_found = {g.perspective_stance for g in q_gaps}
    assert "practitioner" in stances_found
    assert "skeptical" in stances_found

    # Configure lexical search mock returning fresh chunks when seen_cid is excluded
    rows = [
        SimpleNamespace(
            chunk_id=seen_cid,
            document_id=doc_id_pg,
            document_title="PostgreSQL 19.0 Manual",
            document_filename="pg.pdf",
            document_file_type="pdf",
            chunk_index=1,
            chunk_text="Initial PostgreSQL overview passage.",
            token_count=5,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={},
        ),
        SimpleNamespace(
            chunk_id=fresh_cid_1,
            document_id=doc_id_pg,
            document_title="PostgreSQL 19.0 Manual",
            document_filename="pg.pdf",
            document_file_type="pdf",
            chunk_index=2,
            chunk_text="PostgreSQL 19.0 replication failover recovery in production uses WAL replay and lag monitoring.",
            token_count=14,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={},
        ),
        SimpleNamespace(
            chunk_id=fresh_cid_2,
            document_id=doc_id_my,
            document_title="MySQL 8.4 Manual",
            document_filename="mysql.pdf",
            document_file_type="pdf",
            chunk_index=3,
            chunk_text="MySQL 8.4 security privilege escalation risks are mitigated by strict GRANT role auditing.",
            token_count=14,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={},
        ),
        SimpleNamespace(
            chunk_id=fresh_cid_3,
            document_id=doc_id_my,
            document_title="MySQL 8.4 Manual",
            document_filename="mysql.pdf",
            document_file_type="pdf",
            chunk_index=4,
            chunk_text="PostgreSQL 19.0 and MySQL 8.4 security vulnerabilities failure modes privilege escalation and RLS edge cases.",
            token_count=16,
            workspace_id=ws_id,
            project_id=proj_id,
            chunk_metadata={},
        ),
    ]

    mock_session = AsyncMock()
    mock_res = MagicMock()
    mock_res.all.return_value = rows
    mock_session.execute.return_value = mock_res

    lex_service = NativeLexicalSearchService(use_session_cache=False)
    retriever = NativeHybridRetriever(lexical_service=lex_service, is_offline=True, is_mock_mode=True)
    backfiller = NativeGapBackfiller(
        retriever=retriever,
        coverage_assessor=assessor,
        config=BackfillingConfig(max_rounds=1, max_gaps_per_round=4, max_queries_per_gap=1, max_total_queries=6),
        is_offline=True,
    )

    with patch("app.services.retrieval.lexical_search.set_workspace_context", new=AsyncMock()), \
         patch("app.services.retrieval.lexical_search.read_pdf_title_cached", side_effect=lambda *args: "Manual"):
        augmented, final_cov, summary = await backfiller.backfill_async(
            topic=cov_plan.topic,
            initial_coverage=initial_cov,
            initial_passages=[initial_p],
            plan=cov_plan,
            session=mock_session,
            workspace_id=ws_id,
            project_id=proj_id,
        )

    assert len(augmented) > 1
    total_retrieved = summary.passages_retrieved_count + summary.duplicate_passages_count
    assert total_retrieved > 0
    dup_ratio = summary.duplicate_passages_count / float(total_retrieved)
    assert dup_ratio < 0.35

    # Newly added passages retain their non-empirical stances (e.g., practitioner / skeptical)
    added = [p for p in augmented if p.evidence_id != "ev_init_1"]
    assert any(p.perspective_stance in (EpistemicStance.PRACTITIONER, EpistemicStance.SKEPTICAL) for p in added)
