"""Targeted unit tests for AXIOM Research Phase 3.1 remediation.

Covers:
- P0: Evidence status classification preserving partially_supported evidence
- P1: Criterion-specific comparative synthesis claim pairing & anti-repetition
- P1: Skeptical perspective HYBRID planning, fair query quota allocation,
      strict stance-aware coverage attribution, and opposing-perspective backfilling
"""

from datetime import datetime, timezone
from typing import Any, List, Optional
import uuid

import pytest

from app.engine.native.backfilling.backfiller import NativeGapBackfiller
from app.engine.native.backfilling.models import BackfillingConfig
from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import (
    GapCategory,
    PerspectiveCoverageStatus,
)
from app.engine.native.evidence.models import (
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.retriever import NativeHybridRetriever
from app.engine.native.perspective_discovery.models import (
    EpistemicStance,
    ResearchDomain,
)
from app.engine.native.planning.models import (
    ResearchPlan,
    ResearchTask,
    RetrievalBudget,
    RetrievalTarget,
)
from app.engine.native.planning.planner import NativeResearchPlanner
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.report_builder import (
    NativeReportBuilder,
    _build_evidence_diagnostics,
)
from app.engine.native.reporting.section_generator import NativeSectionGenerator
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    KnowledgeSection,
    SynthesizedKnowledge,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_passage(
    ev_id: str,
    text: str,
    *,
    title: str = "PostgreSQL Reference",
    domain: str = "postgresql.org",
    chunk_id: Optional[str] = None,
    stance: Optional[EpistemicStance] = None,
    query: str = "PostgreSQL MySQL query",
) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=ev_id,
        text=text,
        source=EvidenceSource(
            source_id=f"src_{ev_id}",
            source_type=SourceType.LOCAL_DOCUMENT,
            title=title,
            domain=domain,
            provenance_metadata={"chunk_id": chunk_id} if chunk_id else {},
        ),
        retrieval_score=0.85,
        retrieval_method="lexical_bm25",
        perspective_stance=stance,
        query=query,
        metadata={"originating_chunk_id": chunk_id} if chunk_id else {},
    )


def _make_claim(
    cid: str,
    claim_text: str,
    *,
    topic: str = "Compare PostgreSQL and MySQL across ACID guarantees, concurrency, indexing, security, and scalability",
    status: ClaimValidationStatus = ClaimValidationStatus.PARTIALLY_SUPPORTED,
    ev_ids: Optional[List[str]] = None,
    section_heading: str = "",
    confidence: float = 0.72,
    stance: Optional[EpistemicStance] = EpistemicStance.ANALYTICAL,
) -> AtomicClaim:
    eids = list(ev_ids or ["ev_1"])
    return AtomicClaim(
        claim_id=cid,
        claim_text=claim_text,
        claim_type=ClaimType.DESCRIPTIVE,
        topic=topic,
        perspective_stance=stance,
        evidence_ids=eids,
        supporting_evidence_ids=eids if status in (ClaimValidationStatus.SUPPORTED, ClaimValidationStatus.PARTIALLY_SUPPORTED) else [],
        confidence=confidence,
        validation_status=status,
        metadata={"section_heading": section_heading} if section_heading else {},
    )


def _make_task(
    task_id: str,
    stance: EpistemicStance,
    queries: List[str],
    *,
    objective: str = "Analyze PostgreSQL and MySQL system trade-offs in detail.",
    retrieval_target: RetrievalTarget = RetrievalTarget.HYBRID,
) -> ResearchTask:
    return ResearchTask(
        task_id=task_id,
        perspective_stance=stance,
        objective=objective,
        target_questions=queries,
        suggested_keywords=queries,
        retrieval_target=retrieval_target,
    )


def _make_plan(
    *,
    topic: str = "Compare PostgreSQL and MySQL for a multi-tenant SaaS application",
    dimensions: Optional[List[str]] = None,
    tasks: Optional[List[ResearchTask]] = None,
    budget: Optional[RetrievalBudget] = None,
) -> ResearchPlan:
    default_tasks = tasks or [
        _make_task(
            "task_default_an",
            EpistemicStance.ANALYTICAL,
            ["Compare PostgreSQL and MySQL ACID isolation guarantees"],
        )
    ]
    return ResearchPlan(
        plan_id=uuid.uuid4(),
        topic=topic,
        normalized_goal=topic,
        domain=ResearchDomain.TECHNOLOGY,
        tasks=default_tasks,
        retrieval_budget=budget or RetrievalBudget(),
        metadata={"domain_detected_dimensions": dimensions or []},
    )


# ---------------------------------------------------------------------------
# P0 — Evidence Status Classification
# ---------------------------------------------------------------------------


def test_p0_evidence_diagnostics_partial_claims_mock_mode() -> None:
    diag = _build_evidence_diagnostics(
        passages_count=48,
        claims_count=100,
        is_offline=True,
        supported_or_contested_claims_count=0,
        supported_claims_count=0,
        partially_supported_claims_count=97,
        contested_claims_count=0,
        unsubstantiated_claims_count=3,
        raw_diagnostics={
            "mock_mode_enabled": True,
            "local_retrieval_mode": "lexical_bm25",
            "project_document_count": 3,
            "project_indexed_document_count": 3,
        },
    )
    assert diag["evidence_status"] == "mock_mode_lexical"
    assert diag["is_zero_evidence"] is False
    assert diag["partial_corroboration_only"] is True
    assert diag["partially_supported_claims_count"] == 97
    assert diag["supported_claims_count"] == 0
    assert diag["reasons"] == []


def test_p0_evidence_diagnostics_partial_claims_non_mock_sufficient() -> None:
    diag = _build_evidence_diagnostics(
        passages_count=12,
        claims_count=10,
        is_offline=False,
        supported_or_contested_claims_count=0,
        supported_claims_count=0,
        partially_supported_claims_count=10,
        contested_claims_count=0,
        unsubstantiated_claims_count=0,
        raw_diagnostics={"mock_mode_enabled": False, "is_offline": False},
    )
    assert diag["evidence_status"] == "sufficient"
    assert diag["partial_corroboration_only"] is True


def test_p0_evidence_diagnostics_zero_usable_passages_stays_insufficient() -> None:
    diag = _build_evidence_diagnostics(
        passages_count=0,
        claims_count=5,
        is_offline=True,
        supported_or_contested_claims_count=0,
        supported_claims_count=0,
        partially_supported_claims_count=5,
        contested_claims_count=0,
        raw_diagnostics={"mock_mode_enabled": True},
    )
    assert diag["evidence_status"] == "insufficient_evidence"
    assert diag["is_zero_evidence"] is False


def test_p0_evidence_diagnostics_only_unsubstantiated_claims_insufficient() -> None:
    diag = _build_evidence_diagnostics(
        passages_count=6,
        claims_count=4,
        is_offline=True,
        supported_or_contested_claims_count=0,
        supported_claims_count=0,
        partially_supported_claims_count=0,
        contested_claims_count=0,
        unsubstantiated_claims_count=4,
        raw_diagnostics={"mock_mode_enabled": True},
    )
    assert diag["evidence_status"] == "insufficient_evidence"


def test_p0_evidence_diagnostics_supported_evidence_normal() -> None:
    diag = _build_evidence_diagnostics(
        passages_count=10,
        claims_count=5,
        is_offline=False,
        supported_or_contested_claims_count=5,
        supported_claims_count=5,
        partially_supported_claims_count=0,
        contested_claims_count=0,
        raw_diagnostics={"mock_mode_enabled": False},
    )
    assert diag["evidence_status"] == "sufficient"
    assert diag["partial_corroboration_only"] is False


def test_p0_build_report_preserves_partially_supported_without_status_inflation() -> None:
    passages = [
        _make_passage(f"ev_{i}", f"PostgreSQL provides MVCC snapshot isolation and transactional DDL #{i}.")
        for i in range(1, 5)
    ]
    claims = [
        _make_claim(
            f"cl_{i}",
            f"PostgreSQL supports repeatable read and serializable isolation #{i}.",
            status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
            ev_ids=[f"ev_{i}"],
        )
        for i in range(1, 5)
    ]
    knowledge = SynthesizedKnowledge(
        research_objective="PostgreSQL isolation behavior",
        sections=[
            KnowledgeSection(
                title="Transaction Isolation",
                summary="PostgreSQL implements MVCC snapshots and serializable isolation.",
                claims=claims,
                supporting_evidence_ids=[p.evidence_id for p in passages],
            )
        ],
        claims=claims,
        overall_confidence=0.65,
    )
    builder = NativeReportBuilder(is_offline=True)
    report = builder.build_report(
        knowledge=knowledge,
        passages=passages,
        evidence_diagnostics={
            "mock_mode_enabled": True,
            "local_retrieval_mode": "lexical_bm25",
            "project_document_count": 1,
            "project_indexed_document_count": 1,
        },
    )
    diag = report.metadata.audit_metadata["evidence_diagnostics"]
    assert diag["evidence_status"] == "mock_mode_lexical"
    assert diag["partially_supported_claims_count"] == 4
    assert diag["supported_claims_count"] == 0
    assert diag["partial_corroboration_only"] is True
    assert all(c.validation_status == ClaimValidationStatus.PARTIALLY_SUPPORTED for c in claims)


def test_p0_build_report_all_insufficient_claims_reports_insufficient_evidence() -> None:
    passages = [_make_passage("ev_1", "Brief tangential note mentioning storage engine defaults.")]
    claims = [
        _make_claim(
            "cl_insuff",
            "PostgreSQL telemetry latency remained unverified across benchmarks.",
            status=ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
            ev_ids=[],
        ),
        _make_claim(
            "cl_unass",
            "MySQL failover jitter was unassessed in the reference corpus.",
            status=ClaimValidationStatus.UNASSESSED,
            ev_ids=[],
        ),
    ]
    knowledge = SynthesizedKnowledge(
        research_objective="PostgreSQL vs MySQL telemetry",
        sections=[
            KnowledgeSection(
                title="Unverified Metrics",
                summary="Insufficient evidence was available for telemetry latency.",
                claims=claims,
            )
        ],
        claims=claims,
        overall_confidence=0.2,
    )
    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=passages,
        evidence_diagnostics={"mock_mode_enabled": True},
    )
    diag = report.metadata.audit_metadata["evidence_diagnostics"]
    assert diag["evidence_status"] == "insufficient_evidence"
    assert diag["unsubstantiated_claims_count"] == 2


# ---------------------------------------------------------------------------
# P1 — Comparative Synthesis Claim Pairing & Deduplication
# ---------------------------------------------------------------------------


def test_p1_comparative_synthesis_pairs_criterion_specific_claims_and_avoids_duplication() -> None:
    passages = {
        "ev_pg_acid": _make_passage("ev_pg_acid", "PostgreSQL enforces strict ACID transactions via WAL and MVCC.", title="PG Docs"),
        "ev_my_acid": _make_passage("ev_my_acid", "MySQL InnoDB guarantees ACID compliance via redo logs and doublewrite buffer.", title="MySQL Docs", domain="mysql.com"),
        "ev_pg_lock": _make_passage("ev_pg_lock", "PostgreSQL uses predicate locks and row-level locking without reader-writer blocking.", title="PG Docs"),
        "ev_my_lock": _make_passage("ev_my_lock", "MySQL InnoDB uses row-level locking and configurable innodb_autoinc_lock_mode.", title="MySQL Docs", domain="mysql.com"),
        "ev_pg_rbac": _make_passage("ev_pg_rbac", "PostgreSQL enforces row-level security (RLS) policies and pg_hba client authentication.", title="PG Docs"),
        "ev_my_rbac": _make_passage("ev_my_rbac", "MySQL manages tenant privilege grants, roles, and RBAC authorization.", title="MySQL Docs", domain="mysql.com"),
        "ev_pg_sec": _make_passage("ev_pg_sec", "PostgreSQL supports GSSAPI encryption, TLS certificates, and pgcrypto.", title="PG Docs"),
        "ev_my_sec": _make_passage("ev_my_sec", "MySQL provides keyring_hashicorp vault integration and AES encryption for data-at-rest.", title="MySQL Docs", domain="mysql.com"),
        "ev_pg_gen": _make_passage("ev_pg_gen", "PostgreSQL writes WAL buffers using fsync system calls.", title="PG Docs"),
        "ev_my_gen": _make_passage("ev_my_gen", "MySQL Table 13.1 lists SQL chapter syntax statements.", title="MySQL Docs", domain="mysql.com"),
    }

    # Deliberately give every claim the SAME multi-criterion topic string to verify topic leakage is fixed
    claims = [
        _make_claim("c_pg_gen", "PostgreSQL flushes buffers via fsync configuration.", ev_ids=["ev_pg_gen"], confidence=0.95),
        _make_claim("c_my_gen", "MySQL Chapter 13 Table 13.1 documents general SQL statement keywords.", ev_ids=["ev_my_gen"], confidence=0.95),
        _make_claim("c_pg_acid", "PostgreSQL implements MVCC snapshot and serializable isolation with WAL.", ev_ids=["ev_pg_acid"], confidence=0.70),
        _make_claim("c_my_acid", "MySQL InnoDB provides repeatable read consistent reads and redo log durability.", ev_ids=["ev_my_acid"], confidence=0.70),
        _make_claim("c_pg_lock", "PostgreSQL uses predicate locks and minimizes blocking contention.", ev_ids=["ev_pg_lock"], confidence=0.68),
        _make_claim("c_my_lock", "MySQL InnoDB supports row-level locking and innodb_autoinc_lock_mode tuning.", ev_ids=["ev_my_lock"], confidence=0.68),
        _make_claim("c_pg_rbac", "PostgreSQL enforces row-level security policies and pg_hba authorization.", ev_ids=["ev_pg_rbac"], confidence=0.67),
        _make_claim("c_my_rbac", "MySQL controls tenant privilege grants and role-based access control.", ev_ids=["ev_my_rbac"], confidence=0.67),
        _make_claim("c_pg_sec", "PostgreSQL provides GSSAPI, TLS certificates, and pgcrypto encryption.", ev_ids=["ev_pg_sec"], confidence=0.66),
        _make_claim("c_my_sec", "MySQL uses keyring_hashicorp vault and AES data-at-rest encryption.", ev_ids=["ev_my_sec"], confidence=0.66),
    ]

    plan = _make_plan(
        topic="Compare PostgreSQL and MySQL for multi-tenant SaaS",
        dimensions=[
            "ACID Guarantees & Transaction Isolation",
            "Concurrency & Locking Strategies",
            "Indexing & Query Optimization",  # Deliberately no indexing claim!
            "Security & Access Control",
            "Security Architecture, Privacy & Attack Surface",
        ],
    )
    knowledge = SynthesizedKnowledge(
        research_objective=plan.topic,
        sections=[KnowledgeSection(title="Core Findings", summary="Comparative summary.", claims=claims)],
        claims=claims,
        overall_confidence=0.7,
    )

    gen = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())
    comp_section = gen._generate_comparative_synthesis_section(knowledge, passages, plan)
    assert comp_section is not None

    para_by_prefix = {}
    for para in comp_section.paragraphs:
        if "**ACID" in para.text:
            para_by_prefix["acid"] = para
        elif "**Concurrency" in para.text:
            para_by_prefix["concurrency"] = para
        elif "**Indexing" in para.text:
            para_by_prefix["indexing"] = para
        elif "**Security & Access Control" in para.text:
            para_by_prefix["rbac"] = para
        elif "**Security Architecture" in para.text:
            para_by_prefix["sec_arch"] = para

    assert "predicate lock" in para_by_prefix["concurrency"].text.lower()
    assert "row-level locking" in para_by_prefix["concurrency"].text.lower()
    assert "table 13.1" not in para_by_prefix["concurrency"].text.lower()

    assert "row-level security" in para_by_prefix["rbac"].text.lower()
    assert "privilege" in para_by_prefix["rbac"].text.lower()

    assert "gssapi" in para_by_prefix["sec_arch"].text.lower()
    assert "keyring_hashicorp" in para_by_prefix["sec_arch"].text.lower()

    # Generic Table 13.1 / fsync must NOT bleed into Indexing when Indexing lacks relevant claims
    assert "no criterion-specific verified evidence" in para_by_prefix["indexing"].text.lower()
    assert "table 13.1" not in para_by_prefix["indexing"].text.lower()

    # Check unique primary claim assignment across populated criteria
    all_primary_cids = []
    for key in ("acid", "concurrency", "rbac", "sec_arch"):
        all_primary_cids.extend(para_by_prefix[key].claim_ids)
    assert len(all_primary_cids) == len(set(all_primary_cids))


# ---------------------------------------------------------------------------
# P1 — Skeptical Perspective Planning, Retrieval, Attribution & Backfilling
# ---------------------------------------------------------------------------


def test_p1_planner_assigns_hybrid_retrieval_target_to_skeptical_perspective() -> None:
    planner = NativeResearchPlanner()
    plan = planner.plan_sync(
        topic="Compare PostgreSQL and MySQL for a multi-tenant SaaS application",
        max_perspectives=3,
    )
    skeptical_tasks = [t for t in plan.tasks if t.perspective_stance == EpistemicStance.SKEPTICAL]
    assert skeptical_tasks, "Expected a SKEPTICAL task in default 3-perspective plan"
    assert all(t.retrieval_target == RetrievalTarget.HYBRID for t in skeptical_tasks)


@pytest.mark.asyncio
async def test_p1_retriever_allocates_fair_quota_across_stances_including_skeptical() -> None:
    from types import SimpleNamespace

    class _FakeLexical:
        def __init__(self) -> None:
            self.queries_seen: List[str] = []

        async def search_async(
            self,
            query: str,
            workspace_id: Any,
            session: Any,
            project_id: Any = None,
            top_k: int = 10,
            exclude_chunk_ids: Any = None,
            **kwargs: Any,
        ) -> Any:
            self.queries_seen.append(query)
            hit = SimpleNamespace(
                chunk_id=uuid.uuid4(),
                document_id=uuid.uuid4(),
                workspace_id=workspace_id,
                project_id=project_id,
                document_filename="pg_manual.pdf",
                document_title="PostgreSQL Manual",
                chunk_index=len(self.queries_seen),
                token_count=42,
                chunk_metadata={},
                text=f"Passage retrieved for query: {query}",
                similarity_score=0.88,
                distance=0.12,
            )
            return SimpleNamespace(passages=[hit], rejected_below_threshold=0)

    lexical = _FakeLexical()
    retriever = NativeHybridRetriever(lexical_service=lexical, is_offline=True, is_mock_mode=True)

    tasks = [
        _make_task(
            "task_an",
            EpistemicStance.ANALYTICAL,
            ["PostgreSQL ACID architecture", "PostgreSQL MVCC throughput", "PostgreSQL WAL tuning"],
            objective="Database Architect analytical evaluation of PostgreSQL and MySQL.",
        ),
        _make_task(
            "task_pr",
            EpistemicStance.PRACTITIONER,
            ["MySQL InnoDB deployment", "MySQL replication lag", "MySQL failover automation"],
            objective="SaaS DevOps practitioner evaluation of MySQL operations.",
        ),
        _make_task(
            "task_sk",
            EpistemicStance.SKEPTICAL,
            ["PostgreSQL serialization failure risk", "MySQL lock contention limitation"],
            objective="Skeptical risk and limitations audit of PostgreSQL and MySQL.",
        ),
    ]
    # Tight budget of 3 total queries across 3 tasks -> must execute 1 query per stance, NOT starve Skeptical!
    plan = _make_plan(
        tasks=tasks,
        budget=RetrievalBudget(max_queries=3, max_local_passages=20),
    )

    collection = await retriever.retrieve_for_plan_async(
        plan=plan,
        session=object(),  # type: ignore[arg-type]
        workspace_id=uuid.uuid4(),
    )
    stances_present = {p.perspective_stance for p in collection.passages}
    assert EpistemicStance.ANALYTICAL in stances_present
    assert EpistemicStance.PRACTITIONER in stances_present
    assert EpistemicStance.SKEPTICAL in stances_present


@pytest.mark.asyncio
async def test_p1_retriever_offline_web_search_task_falls_back_locally_when_session_bound() -> None:
    from types import SimpleNamespace

    class _FakeLexical:
        async def search_async(self, query: str, workspace_id: Any, **kwargs: Any) -> Any:
            hit = SimpleNamespace(
                chunk_id=uuid.uuid4(),
                document_id=uuid.uuid4(),
                workspace_id=workspace_id,
                project_id=None,
                document_filename="pg_risks.pdf",
                document_title="PostgreSQL Failure Modes",
                chunk_index=1,
                token_count=30,
                chunk_metadata={},
                text=f"PostgreSQL deadlock failure risks under load ({query}).",
                similarity_score=0.85,
                distance=0.15,
            )
            return SimpleNamespace(passages=[hit], rejected_below_threshold=0)

    retriever = NativeHybridRetriever(lexical_service=_FakeLexical(), is_offline=True, is_mock_mode=True)
    task = _make_task(
        "task_sk_web",
        EpistemicStance.SKEPTICAL,
        ["PostgreSQL deadlock failure risks"],
        objective="Risk Auditor skeptical check for deadlocks and contention failures.",
        retrieval_target=RetrievalTarget.WEB_SEARCH,
    )
    passages, warnings, q_count = await retriever.retrieve_for_task_async(
        task=task,
        budget=RetrievalBudget(),
        session=object(),  # type: ignore[arg-type]
        workspace_id=uuid.uuid4(),
    )
    assert len(passages) == 1
    assert passages[0].perspective_stance == EpistemicStance.SKEPTICAL
    assert passages[0].retrieval_method == "lexical_bm25"
    assert q_count == 1
    assert all("local vector search error" not in w.lower() for w in warnings)


def test_p1_coverage_assessor_does_not_crosscredit_skeptical_from_other_stances() -> None:
    tasks = [
        _make_task(
            "task_an",
            EpistemicStance.ANALYTICAL,
            ["PostgreSQL MySQL ACID isolation"],
            objective="Architecture Analyst analytical study of ACID isolation.",
        ),
        _make_task(
            "task_pr",
            EpistemicStance.PRACTITIONER,
            ["PostgreSQL MySQL deployment tuning"],
            objective="SaaS Operator practitioner study of deployment and tuning.",
        ),
        _make_task(
            "task_sk",
            EpistemicStance.SKEPTICAL,
            ["PostgreSQL MySQL failure limitation caveat"],
            objective="Skeptical Risk Reviewer critical audit of failure limitations.",
        ),
    ]
    plan = _make_plan(tasks=tasks)

    # Passages tagged ONLY Analytical & Practitioner, mentioning PostgreSQL and MySQL broadly
    passages = [
        _make_passage(
            "ev_an_1",
            "PostgreSQL and MySQL both support transactional SQL schemas with failure recovery.",
            stance=EpistemicStance.ANALYTICAL,
        ),
        _make_passage(
            "ev_pr_1",
            "PostgreSQL and MySQL practitioners configure replication and storage buffers.",
            stance=EpistemicStance.PRACTITIONER,
        ),
    ]

    cov = NativeCoverageAssessor(is_offline=True).assess(plan=plan, passages=passages)
    by_stance = {p.epistemic_stance: p for p in cov.perspectives}

    assert by_stance["analytical"].status == PerspectiveCoverageStatus.SUPPORTED
    assert by_stance["analytical"].evidence_count == 1
    assert by_stance["practitioner"].status == PerspectiveCoverageStatus.SUPPORTED
    assert by_stance["practitioner"].evidence_count == 1

    # Critical assertion: Skeptical must stay UNEXPLORED with 0 evidence — never cross-credited!
    assert by_stance["skeptical"].status == PerspectiveCoverageStatus.UNEXPLORED
    assert by_stance["skeptical"].evidence_count == 0
    assert cov.metrics.opposing_perspectives_investigated == 0
    assert any(g.category == GapCategory.MISSING_OPPOSING_PERSPECTIVE for g in cov.gaps)


def test_p1_coverage_assessor_credits_skeptical_only_when_skeptical_evidence_exists() -> None:
    tasks = [
        _make_task(
            "task_an",
            EpistemicStance.ANALYTICAL,
            ["PostgreSQL architecture"],
            objective="Architecture Analyst investigation of PostgreSQL MVCC architecture.",
        ),
        _make_task(
            "task_sk",
            EpistemicStance.SKEPTICAL,
            ["PostgreSQL serialization failure risk limitation"],
            objective="Skeptical Risk Reviewer investigation of serialization risks.",
        ),
    ]
    plan = _make_plan(tasks=tasks)
    passages = [
        _make_passage("ev_an", "PostgreSQL MVCC reduces read lock contention.", stance=EpistemicStance.ANALYTICAL),
        _make_passage(
            "ev_sk",
            "However, PostgreSQL serializable isolation risks frequent serialization failures under write skew.",
            stance=EpistemicStance.SKEPTICAL,
        ),
    ]
    cov = NativeCoverageAssessor(is_offline=True).assess(plan=plan, passages=passages)
    by_stance = {p.epistemic_stance: p for p in cov.perspectives}
    assert by_stance["skeptical"].status == PerspectiveCoverageStatus.SUPPORTED
    assert by_stance["skeptical"].evidence_count == 1
    assert cov.metrics.opposing_perspectives_investigated == 1


@pytest.mark.asyncio
async def test_p1_backfiller_resolves_missing_skeptical_perspective_via_targeted_retrieval() -> None:
    tasks = [
        _make_task(
            "task_an",
            EpistemicStance.ANALYTICAL,
            ["PostgreSQL MySQL ACID isolation"],
            objective="Architecture Analyst analytical study of ACID transactions.",
        ),
        _make_task(
            "task_sk",
            EpistemicStance.SKEPTICAL,
            ["PostgreSQL MySQL deadlock risk limitation"],
            objective="Skeptical Risk Reviewer critical audit of deadlocks and risks.",
        ),
    ]
    plan = _make_plan(tasks=tasks, dimensions=["ACID Guarantees", "Concurrency & Locking"])
    initial_passages = [
        _make_passage(
            "ev_init_1",
            "PostgreSQL and MySQL provide ACID transactions.",
            chunk_id="chunk_init_1",
            stance=EpistemicStance.ANALYTICAL,
        )
    ]

    assessor = NativeCoverageAssessor(is_offline=True)
    initial_cov = assessor.assess(plan=plan, passages=initial_passages)
    assert any(g.category == GapCategory.MISSING_OPPOSING_PERSPECTIVE for g in initial_cov.gaps)

    captured_calls: List[dict] = []

    class _FakeRetriever(NativeHybridRetriever):
        async def _execute_local_retrieval(
            self,
            session: Any,
            workspace_id: Any,
            project_id: Any,
            query: str,
            top_k: int,
            stance: EpistemicStance,
            task_id: str,
            exclude_chunk_ids: Any = None,
            allowed_document_ids: Any = None,
            objective_ids: Any = None,
            task_objective: Any = None,
        ):
            captured_calls.append({
                "query": query,
                "stance": stance,
                "exclude_chunk_ids": exclude_chunk_ids,
                "allowed_document_ids": allowed_document_ids,
            })
            return [
                _make_passage(
                    f"ev_bf_{len(captured_calls)}",
                    f"Limitation: MySQL InnoDB gap locking and PostgreSQL vacuum wraparound risks ({query}).",
                    chunk_id=f"chunk_bf_{len(captured_calls)}",
                    stance=stance,
                    query=query,
                )
            ], None

    backfiller = NativeGapBackfiller(
        retriever=_FakeRetriever(is_offline=True),
        coverage_assessor=assessor,
        config=BackfillingConfig(max_rounds=1, max_gaps_per_round=5, max_queries_per_gap=1),
        is_offline=True,
    )
    updated_passages, final_cov, summary = await backfiller.backfill_async(
        topic=plan.topic,
        initial_coverage=initial_cov,
        initial_passages=initial_passages,
        plan=plan,
        session=object(),  # type: ignore[arg-type]
        workspace_id=uuid.uuid4(),
    )

    assert len(captured_calls) >= 1
    assert any(c["stance"] == EpistemicStance.SKEPTICAL for c in captured_calls)
    assert any(c["exclude_chunk_ids"] and "chunk_init_1" in c["exclude_chunk_ids"] for c in captured_calls)
    assert summary.passages_retrieved_count >= 1
    assert any(p.perspective_stance == EpistemicStance.SKEPTICAL for p in updated_passages)
    by_stance = {p.epistemic_stance: p for p in final_cov.perspectives}
    assert by_stance["skeptical"].status == PerspectiveCoverageStatus.SUPPORTED
    assert by_stance["skeptical"].evidence_count >= 1


def test_p1_coverage_assessor_untagged_legacy_pool_ignores_broad_topic_overlap() -> None:
    tasks = [
        _make_task(
            "task_an",
            EpistemicStance.ANALYTICAL,
            ["PostgreSQL MVCC concurrency internals"],
            objective="Analyze MVCC concurrency internals for PostgreSQL and MySQL.",
        ),
        _make_task(
            "task_sk",
            EpistemicStance.SKEPTICAL,
            ["PostgreSQL deadlock serialization failure risk"],
            objective="Challenge claims by auditing deadlock serialization failure risks.",
        ),
    ]
    plan = _make_plan(tasks=tasks)
    passages = [
        _make_passage(
            "ev_untagged_1",
            "PostgreSQL and MySQL execute MVCC concurrency internals across relational tables.",
            stance=None,
        )
    ]
    cov = NativeCoverageAssessor(is_offline=True).assess(plan=plan, passages=passages)
    by_stance = {p.epistemic_stance: p for p in cov.perspectives}
    assert by_stance["analytical"].status == PerspectiveCoverageStatus.SUPPORTED
    assert by_stance["skeptical"].status == PerspectiveCoverageStatus.UNEXPLORED
    assert by_stance["skeptical"].evidence_count == 0

