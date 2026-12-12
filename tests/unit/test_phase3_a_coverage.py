"""Unit tests for Research Phase 3 — Workstream P3-A: Coverage & Research-Question Mapping Alignment."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.engine.native.backfilling.backfiller import NativeGapBackfiller
from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageMetrics,
    CoverageStatus,
    EvidenceDimensionMapping,
    GapCategory,
    GapSeverity,
    ResearchDimensionRecord,
    ResearchGapRecord,
)
from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.orchestrator.models import NativeResearchRequest
from app.engine.native.orchestrator.orchestrator import NativeResearchOrchestrator
from app.engine.native.perspective_discovery.models import EpistemicStance, ResearchDomain
from app.engine.native.planning.models import ResearchPlan, ResearchTask, RetrievalBudget
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.section_generator import NativeSectionGenerator
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)


def _make_passage(
    eid: str,
    text: str,
    title: str,
    doc_id: str,
    domain: str = "local_vault",
    query: str = "postgres mysql mvcc indexing",
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=eid,
        text=text,
        source=EvidenceSource(
            source_type=SourceType.LOCAL_DOCUMENT,
            title=title,
            domain=domain,
            document_id=doc_id,
        ),
        retrieval_score=0.72,
        retrieval_method="lexical_bm25",
        query=query,
    )


def test_e9c_section_generator_displays_total_evidence_count() -> None:
    """Verify generate_coverage_gaps_section reads ResearchDimensionRecord.total_evidence_count."""
    dim = ResearchDimensionRecord(
        dimension_id="dim_req_01",
        name="ACID Compliance & MVCC",
        description="Evaluates MVCC snapshots and locking.",
        status=CoverageStatus.PARTIALLY_INVESTIGATED,
        coverage_score=0.55,
        total_evidence_count=7,
        independent_sources_count=1,
        evidence_mappings=[
            EvidenceDimensionMapping(evidence_id=f"ev_{i}") for i in range(7)
        ],
    )
    cov = CoverageAssessmentSummary(
        topic="Database Comparison",
        dimensions=[dim],
        gaps=[
            ResearchGapRecord(
                gap_id="gap_001",
                category=GapCategory.MISSING_INDEPENDENT_CORROBORATION,
                severity=GapSeverity.MEDIUM,
                title="Single-Source Dependency on ACID Compliance & MVCC",
                description="Relies on 1 independent source.",
                why_it_matters="Needs multi-source verification.",
                suggested_direction="Retrieve additional manual pages.",
            )
        ],
        metrics=CoverageMetrics(
            total_identified_dimensions=1,
            partially_investigated_dimensions=1,
            total_gaps_detected=1,
            composite_coverage_score=0.6,
        ),
    )

    sec_gen = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())
    section = sec_gen.generate_coverage_gaps_section(cov)
    assert section is not None
    rendered = "\n".join(p.text for p in section.paragraphs)
    assert "7 passage(s), 1 independent source(s)" in rendered
    assert "0 passage(s)" not in rendered


def test_target_questions_mapped_to_explicit_dim_req_and_grounded() -> None:
    """Target questions from full-topic tasks map to dim_req_* criteria and avoid blind auto-resolution."""
    plan = ResearchPlan(
        topic="Compare PostgreSQL 19.0 and MySQL 8.4 across ACID/MVCC and Indexing",
        normalized_goal="Compare PostgreSQL 19.0 and MySQL 8.4 across ACID/MVCC and Indexing",
        domain=ResearchDomain.TECHNOLOGY,
        domain_confidence=0.95,
        tasks=[
            ResearchTask(
                task_id="task_analytical",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Compare PostgreSQL 19.0 and MySQL 8.4 across ACID/MVCC and Indexing.",
                target_questions=[
                    "How do PostgreSQL and MySQL handle MVCC snapshot isolation and locks?",
                    "What are formal TLA+ proofs verifying MVCC transaction commit latency?",
                    "How does B-tree vs GIN indexing behave on JSONB columns?",
                ],
                suggested_keywords=["mvcc", "snapshot", "indexing", "btree"],
            )
        ],
        budget=RetrievalBudget(max_tasks=5),
        metadata={
            "domain_detected_dimensions": [
                "ACID Compliance, MVCC & Transaction Isolation",
                "Indexing Architecture & Query Optimization",
            ]
        },
    )

    passages = [
        _make_passage(
            "ev_pg_1",
            "PostgreSQL implements Multiversion Concurrency Control (MVCC) snapshot isolation so readers do not block writers and locks protect uncommitted updates.",
            title="PostgreSQL 19.0 Manual",
            doc_id="11111111-1111-1111-1111-111111111111",
        ),
        _make_passage(
            "ev_my_1",
            "MySQL InnoDB implements MVCC snapshot isolation with read views and row-level locks during concurrent transactions.",
            title="MySQL 8.4 Manual",
            doc_id="22222222-2222-2222-2222-222222222222",
        ),
        _make_passage(
            "ev_pg_2",
            "PostgreSQL supports B-tree and GIN indexes for structured and JSONB document columns during query optimization.",
            title="PostgreSQL 19.0 Manual",
            doc_id="11111111-1111-1111-1111-111111111111",
        ),
        _make_passage(
            "ev_my_2",
            "MySQL InnoDB organizes primary keys as clustered B-tree indexes with adaptive hash and secondary indexing optimizations.",
            title="MySQL 8.4 Manual",
            doc_id="22222222-2222-2222-2222-222222222222",
        ),
    ]

    assessor = NativeCoverageAssessor(is_offline=True)
    summary = assessor.assess(plan=plan, passages=passages)

    acid_dim = next(d for d in summary.dimensions if "acid" in d.name.lower())
    idx_dim = next(d for d in summary.dimensions if "indexing" in d.name.lower())

    assert acid_dim.status == CoverageStatus.INVESTIGATED
    assert idx_dim.status == CoverageStatus.INVESTIGATED

    # Questions were mapped onto dim_req_* despite task repeating full topic
    all_mapped = acid_dim.associated_questions + idx_dim.associated_questions
    assert len(all_mapped) == 3

    # Grounded MVCC + B-tree questions resolved, ungrounded TLA+ question mapped to ACID did NOT auto-resolve!
    assert "What are formal TLA+ proofs verifying MVCC transaction commit latency?" in acid_dim.associated_questions
    assert "What are formal TLA+ proofs verifying MVCC transaction commit latency?" in acid_dim.unresolved_questions
    all_resolved = acid_dim.resolved_questions + idx_dim.resolved_questions
    assert "How do PostgreSQL and MySQL handle MVCC snapshot isolation and locks?" in all_resolved
    assert "How does B-tree vs GIN indexing behave on JSONB columns?" in all_resolved
    assert "What are formal TLA+ proofs verifying MVCC transaction commit latency?" not in all_resolved

    # Exactly 2/3 questions resolved -> rate == 0.667, and only 1 unanswered gap for the TLA+ question
    assert summary.metrics.question_resolution_rate == pytest.approx(0.667, abs=0.01)
    q_gaps = [g for g in summary.gaps if g.category == GapCategory.UNANSWERED_RESEARCH_QUESTION]
    assert len(q_gaps) == 1
    assert "tla+" in q_gaps[0].description.lower()
    assert q_gaps[0].related_dimension_id == acid_dim.dimension_id


def test_backfiller_and_assessor_e9a_quality_consistency() -> None:
    """Verify passing E9-A quality assessment aligns pre-backfill and post-backfill coverage evaluation."""
    plan = ResearchPlan(
        topic="Evaluate database security controls",
        normalized_goal="Evaluate database security controls",
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="t1",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Analyze database security architecture",
                target_questions=["How are security privileges enforced?"],
                suggested_keywords=["security", "privilege", "authentication"],
            )
        ],
        metadata={"domain_detected_dimensions": ["Security Architecture & Privileges"]},
    )

    # Very weak passage without URL/title richness so E9-A scores < 0.35
    weak_p = EvidencePassage(
        evidence_id="ev_weak_sec",
        text="Security Architecture & Privileges overview",
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url="",
            title="Untitled Source",
            domain="unknown-blog.invalid",
        ),
        query="security privileges",
    )

    eqa = NativeEvidenceQualityAssessor().assess(passages=[weak_p])
    cov_with_eqa = NativeCoverageAssessor(is_offline=True).assess(
        plan=plan,
        passages=[weak_p],
        quality_assessment=eqa,
    )
    sec_dim = next(d for d in cov_with_eqa.dimensions if "security" in d.name.lower())
    assert sec_dim.status == CoverageStatus.UNDER_INVESTIGATED
    assert any(g.category == GapCategory.WEAK_EVIDENCE for g in cov_with_eqa.gaps)

    # Confirm NativeGapBackfiller reassessment passes quality_assessment when available
    from unittest.mock import AsyncMock
    fresh_p = _make_passage(
        "ev_fresh_sec",
        "PostgreSQL row-level security and role privileges enforce access control across tenants.",
        title="PostgreSQL 19.0 Manual",
        doc_id="11111111-1111-1111-1111-111111111111",
        query="security privileges",
    )
    mock_retriever = MagicMock()
    mock_retriever._execute_web_retrieval = AsyncMock(return_value=([fresh_p], None))
    mock_retriever._execute_local_retrieval = AsyncMock(return_value=([], None))
    mock_cov = MagicMock()
    mock_cov.assess.return_value = cov_with_eqa
    backfiller = NativeGapBackfiller(retriever=mock_retriever, coverage_assessor=mock_cov)
    import asyncio
    asyncio.run(
        backfiller.backfill_async(
            topic=plan.topic,
            initial_coverage=cov_with_eqa,
            initial_passages=[weak_p],
            plan=plan,
        )
    )
    assert mock_cov.assess.called
    for call in mock_cov.assess.call_args_list:
        assert call.kwargs.get("quality_assessment") is not None
