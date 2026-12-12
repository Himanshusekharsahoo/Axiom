"""Focused regression tests for Research Phase 3 (P1) Remaining Work Closure.

Covers:
- Group A: Index / TOC / glossary navigation filtering vs substantive technical docs
- Group B: Sibling security dimension semantic isolation & reuse safeguards
- Group C: Contradiction-adjusted coverage and targeted backfill lifecycle consistency
"""

from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from app.engine.native.backfilling.backfiller import NativeGapBackfiller
from app.engine.native.backfilling.models import BackfillTerminationReason, BackfillingConfig
from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import (
    CoverageStatus,
    GapCategory,
    GapSeverity,
)
from app.engine.native.criterion_semantics import (
    has_security_architecture_concept,
    has_security_tenant_concept,
)
from app.engine.native.evidence.models import (
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.semantics import (
    is_index_or_toc_noise,
    is_non_propositional_or_walkthrough,
)
from app.engine.native.orchestrator.models import (
    NativeResearchRequest,
    ResearchExecutionContext,
)
from app.engine.native.orchestrator.orchestrator import NativeResearchOrchestrator
from app.engine.native.perspective_discovery.engine import NativePerspectiveDiscoveryEngine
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
from app.engine.native.reporting.citation_renderer import NativeCitationRenderer
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.reporting.section_generator import NativeSectionGenerator
from app.engine.native.synthesis.claim_extractor import _is_meaningful_claim_sentence
from app.engine.native.synthesis.models import (
    AtomicClaim,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)

SEC_TENANT_DIM = "Security, Access Control & Tenant Isolation"
SEC_ARCH_DIM = "Security Architecture, Privacy & Attack Surfaces"
CONCURRENCY_DIM = "Concurrency Control, Locking & Deadlocks"
ACID_DIM = "Transactions, ACID Guarantees & Isolation Levels"


def _doc_passage(
    ev_id: str,
    text: str,
    title: str,
    doc_id: Optional[uuid.UUID] = None,
    *,
    chunk_id: Optional[uuid.UUID] = None,
    stance: EpistemicStance = EpistemicStance.ANALYTICAL,
    score: float = 0.85,
) -> EvidencePassage:
    d_id = str(doc_id or uuid.uuid4())
    c_id = str(chunk_id or uuid.uuid4())
    return EvidencePassage(
        evidence_id=ev_id,
        text=text,
        source=EvidenceSource(
            source_id=f"src_{ev_id}",
            source_type=SourceType.LOCAL_DOCUMENT,
            title=title,
            domain="local_vault",
            provenance_metadata={
                "source_type": "local_document",
                "document_id": d_id,
                "chunk_id": c_id,
                "original_filename": f"{title.lower().replace(' ', '_')}.pdf",
                "page_number": 120,
            },
        ),
        retrieval_score=score,
        retrieval_method="lexical_bm25",
        perspective_stance=stance,
        query="Compare MySQL 8.4 and PostgreSQL 19.0",
        metadata={"originating_chunk_id": c_id},
    )


def _claim(
    cid: str,
    text: str,
    ev_id: str,
    *,
    status: ClaimValidationStatus = ClaimValidationStatus.PARTIALLY_SUPPORTED,
    stance: EpistemicStance = EpistemicStance.ANALYTICAL,
) -> AtomicClaim:
    sup = [ev_id] if status in (ClaimValidationStatus.SUPPORTED, ClaimValidationStatus.PARTIALLY_SUPPORTED) else []
    return AtomicClaim(
        claim_id=cid,
        claim_text=text,
        claim_type=ClaimType.DESCRIPTIVE,
        topic="Compare MySQL 8.4 and PostgreSQL 19.0",
        perspective_stance=stance,
        evidence_ids=[ev_id],
        supporting_evidence_ids=sup,
        confidence=0.75,
        validation_status=status,
    )


def _plan(dimensions: List[str], questions: Optional[List[str]] = None) -> ResearchPlan:
    return ResearchPlan(
        topic="Compare MySQL 8.4 and PostgreSQL 19.0 across transaction isolation, concurrency, and security.",
        normalized_goal="Compare MySQL 8.4 and PostgreSQL 19.0",
        domain=ResearchDomain.TECHNOLOGY,
        tasks=[
            ResearchTask(
                task_id="task_an",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective="Analyze database guarantees across dimensions",
                target_questions=questions or ["How do MySQL 8.4 and PostgreSQL 19.0 compare across requested dimensions?"],
                retrieval_target=RetrievalTarget.HYBRID,
            ),
        ],
        metadata={"domain_detected_dimensions": dimensions},
    )


# ---------------------------------------------------------------------------
# Group A — Index / TOC Evidence Contamination Filtering
# ---------------------------------------------------------------------------


def test_a_rejects_index_and_toc_navigation_entries_while_preserving_substantive_security_docs() -> None:
    mysql_index_multiline = (
        "GTIDs, 3616\n"
        "inspecting a group's write concurrency, 3622\n"
        "ip address permissions, 3663\n"
        "ipv6, 3647\n"
        "launching, 3603\n"
        "limitations, 3613\n"
        "member actions configuration, 3623\n"
        "message compression, 3669\n"
        "mixed ip"
    )
    mysql_index_flattened = " ".join(mysql_index_multiline.splitlines())
    section_toc_list = (
        'Section 7.1.16, \u201cResource Groups\u201d\n'
        'Section 15.7.2.4, \u201cSET RESOURCE GROUP Statement\u201d\n'
        "SET ROLE\n"
        'Section 15.1.17, \u201cCREATE PROCEDURE and CREATE FUNCTION Statements\u201d\n'
        'Section 15.7.7.22, \u201cSHOW GRANTS Statement\u201d\n'
        'Section 8.2.10, \u201cUsing Roles\u201d'
    )

    assert is_index_or_toc_noise(mysql_index_multiline) is True
    assert is_index_or_toc_noise(mysql_index_flattened) is True
    assert is_index_or_toc_noise(section_toc_list) is True
    assert is_non_propositional_or_walkthrough(mysql_index_flattened) is True
    assert _is_meaningful_claim_sentence(mysql_index_flattened) is False

    # Legitimate substantive documentation must NOT be filtered
    ip_allowlist = (
        "MySQL supports IP address permissions and host-based allowlisting using account specifications such as "
        "'app_user'@'10.0.%' and CIDR netmasks to enforce network access restrictions."
    )
    grant_revoke = (
        "PostgreSQL database roles use GRANT and REVOKE privileges to enforce Role-Based Access Control (RBAC) "
        "and least-privilege table access across application users."
    )
    auth_config = (
        "PostgreSQL client authentication is configured in pg_hba.conf with SCRAM-SHA-256 and TLS certificates, "
        "whereas MySQL enforces caching_sha2_password authentication."
    )
    ordinary_doc = (
        "In PostgreSQL 19.0, port 5432 accepts client connections configured in postgresql.conf; "
        "Section 20.1 documents how hostssl rules enforce TLS encryption."
    )

    for doc_txt in (ip_allowlist, grant_revoke, auth_config, ordinary_doc):
        assert is_index_or_toc_noise(doc_txt) is False
        assert is_non_propositional_or_walkthrough(doc_txt) is False

    # Verify index entry never qualifies in comparative synthesis or coverage assessment
    pg_doc, my_doc = uuid.uuid4(), uuid.uuid4()
    p_idx = _doc_passage("ev_toc_idx", mysql_index_flattened, "MySQL 8.4 Manual", my_doc)
    p_pg = _doc_passage("ev_pg_auth", auth_config, "PostgreSQL 19.0 Manual", pg_doc)
    claims = [
        _claim("c_toc_idx", mysql_index_flattened, "ev_toc_idx"),
        _claim("c_pg_auth", auth_config, "ev_pg_auth"),
    ]
    plan = _plan([SEC_TENANT_DIM])
    knowledge = SynthesizedKnowledge(research_objective=plan.topic, claims=claims, overall_confidence=0.6)

    gen = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())
    sec = gen._generate_comparative_synthesis_section(knowledge, {p_idx.evidence_id: p_idx, p_pg.evidence_id: p_pg}, plan)
    assert sec is not None
    sec_para = next(p for p in sec.paragraphs if SEC_TENANT_DIM in p.text)
    assert "c_toc_idx" not in sec_para.claim_ids
    assert "3663" not in sec_para.text
    assert "c_pg_auth" in sec_para.claim_ids

    assessor = NativeCoverageAssessor(is_offline=True)
    cov = assessor.assess(knowledge=knowledge, plan=plan, passages=[p_idx, p_pg])
    dim = next(d for d in cov.dimensions if d.name == SEC_TENANT_DIM)
    assert all(m.evidence_id != "ev_toc_idx" for m in dim.evidence_mappings)


# ---------------------------------------------------------------------------
# Group B — Sibling Security Dimension Isolation & Reuse Rules
# ---------------------------------------------------------------------------


def test_b_isolates_sibling_security_dimensions_and_prevents_unjustified_reuse() -> None:
    pg_doc, my_doc = uuid.uuid4(), uuid.uuid4()
    ser_monitoring_txt = (
        "This monitoring does not introduce any blocking beyond that present in repeatable read, "
        "but there is some overhead to the monitoring, and detection of the conditions which could "
        "cause a serialization failure triggers rollback."
    )
    mysql_perm_only_txt = (
        "MySQL uses GRANT and REVOKE statements to enforce user permissions, database privileges, "
        "and least-privilege tenant access control."
    )
    audit_monitoring_txt = (
        "PostgreSQL pgaudit security monitoring and audit logging detect unauthorized privilege changes "
        "and intrusion attempts across connections encrypted with TLS certificates."
    )

    assert has_security_architecture_concept(ser_monitoring_txt) is False
    assert has_security_architecture_concept(mysql_perm_only_txt) is False
    assert has_security_architecture_concept(audit_monitoring_txt) is True
    assert has_security_tenant_concept(mysql_perm_only_txt) is True

    # 1. Serialization-failure monitoring rejected by Security Architecture but accepted by Concurrency
    p_ser = _doc_passage("ev_pg_ser", ser_monitoring_txt, "PostgreSQL 19.0 Manual", pg_doc)
    p_my_lock = _doc_passage(
        "ev_my_lock",
        "MySQL InnoDB uses row-level locking and detects deadlocks under concurrent writes.",
        "MySQL 8.4 Manual",
        my_doc,
    )
    p_my_perm = _doc_passage("ev_my_perm", mysql_perm_only_txt, "MySQL 8.4 Manual", my_doc)
    passages = {p.evidence_id: p for p in (p_ser, p_my_lock, p_my_perm)}

    claims = [
        _claim("c_pg_ser", ser_monitoring_txt, "ev_pg_ser"),
        _claim("c_my_lock", p_my_lock.text, "ev_my_lock"),
        _claim("c_my_perm", mysql_perm_only_txt, "ev_my_perm"),
    ]
    plan = _plan([CONCURRENCY_DIM, SEC_TENANT_DIM, SEC_ARCH_DIM])
    knowledge = SynthesizedKnowledge(research_objective=plan.topic, claims=claims, overall_confidence=0.7)

    gen = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())
    sec = gen._generate_comparative_synthesis_section(knowledge, passages, plan)
    assert sec is not None
    by_dim = {p.text.split(":", 1)[0]: p for p in sec.paragraphs}

    conc_p = by_dim[f"**{CONCURRENCY_DIM}**"]
    sec_tenant_p = by_dim[f"**{SEC_TENANT_DIM}**"]
    sec_arch_p = by_dim[f"**{SEC_ARCH_DIM}**"]

    assert "c_pg_ser" in conc_p.claim_ids
    assert "c_my_perm" in sec_tenant_p.claim_ids
    # Sibling Security Architecture MUST NOT reuse MySQL permissions-only claim OR select serialization monitoring!
    assert "c_my_perm" not in sec_arch_p.claim_ids
    assert "c_pg_ser" not in sec_arch_p.claim_ids
    assert sec_arch_p.paragraph_type == "limitation"

    # Coverage assessor also rejects serialization monitoring from Security Architecture
    assessor = NativeCoverageAssessor(is_offline=True)
    cov = assessor.assess(knowledge=knowledge, plan=plan, passages=list(passages.values()))
    arch_dim = next(d for d in cov.dimensions if d.name == SEC_ARCH_DIM)
    assert all(m.evidence_id != "ev_pg_ser" for m in arch_dim.evidence_mappings)

    # 2. Explicit security monitoring/auditing qualifies for Security Architecture,
    #    and genuinely multi-dimensional evidence CAN be reused when independently justified.
    multi_dim_txt = (
        "MySQL enforces TLS encryption with SSL certificates and AES cipher hardening for data-in-transit privacy, "
        "combined with RBAC roles and GRANT privileges for tenant access control."
    )
    p_pg_audit = _doc_passage("ev_pg_audit", audit_monitoring_txt, "PostgreSQL 19.0 Manual", pg_doc)
    p_my_multi = _doc_passage("ev_my_multi", multi_dim_txt, "MySQL 8.4 Manual", my_doc)
    multi_claims = [
        _claim("c_pg_audit", audit_monitoring_txt, "ev_pg_audit"),
        _claim("c_my_multi", multi_dim_txt, "ev_my_multi"),
    ]
    multi_plan = _plan([SEC_TENANT_DIM, SEC_ARCH_DIM])
    multi_knowledge = SynthesizedKnowledge(research_objective=multi_plan.topic, claims=multi_claims, overall_confidence=0.8)
    multi_sec = NativeSectionGenerator(citation_renderer=NativeCitationRenderer())._generate_comparative_synthesis_section(
        multi_knowledge,
        {p_pg_audit.evidence_id: p_pg_audit, p_my_multi.evidence_id: p_my_multi},
        multi_plan,
    )
    assert multi_sec is not None
    multi_by_dim = {p.text.split(":", 1)[0]: p for p in multi_sec.paragraphs}
    assert "c_my_multi" in multi_by_dim[f"**{SEC_TENANT_DIM}**"].claim_ids
    assert "c_pg_audit" in multi_by_dim[f"**{SEC_ARCH_DIM}**"].claim_ids
    # Because c_my_multi independently satisfies >=2 security-architecture concepts AND >=2 security-tenant concepts:
    assert "c_my_multi" in multi_by_dim[f"**{SEC_ARCH_DIM}**"].claim_ids


# ---------------------------------------------------------------------------
# Group C — Contradiction-Adjusted Coverage & Backfilling Lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c_contradiction_adjusted_gap_triggers_bounded_backfill_and_preserves_unresolved_honesty() -> None:
    """When initial coverage appears clean before verification but claim verification detects a contradiction,
    orchestrator must expose that gap to backfilling, exclude seen chunks, respect budgets, and recompute coverage
    without artificial inflation when the contradiction remains unresolved.
    """
    pg_doc, my_doc = uuid.uuid4(), uuid.uuid4()
    chk_1, chk_2 = uuid.uuid4(), uuid.uuid4()

    # Two independent passages discussing PostgreSQL Repeatable Read with direct opposition:
    p_pg = _doc_passage(
        "ev_pg_1",
        "PostgreSQL ACID guarantees and transaction isolation levels prevent write skew under Serializable, whereas PostgreSQL Repeatable Read transactions are allowed to commit under conflicting write skew anomalies.",
        "PostgreSQL 19.0 Manual",
        pg_doc,
        chunk_id=chk_1,
        stance=EpistemicStance.ANALYTICAL,
    )
    p_my_conflict = _doc_passage(
        "ev_my_2",
        "PostgreSQL ACID guarantees and PostgreSQL Repeatable Read transactions are not allowed to commit under conflicting write skew anomalies.",
        "Database Security Audit Guide",
        my_doc,
        chunk_id=chk_2,
        stance=EpistemicStance.SKEPTICAL,
    )

    p_pg_conc = _doc_passage(
        "ev_pg_conc",
        "PostgreSQL concurrency control uses row-level locking, predicate locks, and deadlock detection without blocking readers.",
        "PostgreSQL 19.0 Manual",
        pg_doc,
        stance=EpistemicStance.ANALYTICAL,
    )
    p_my_conc = _doc_passage(
        "ev_my_conc",
        "MySQL InnoDB concurrency control uses row-level locking and detects deadlocks under concurrent writes.",
        "MySQL 8.4 Manual",
        my_doc,
        stance=EpistemicStance.SKEPTICAL,
    )
    p_pg_sec = _doc_passage(
        "ev_pg_sec",
        "PostgreSQL Row-Level Security (RLS) policies, RBAC roles, security architecture, TLS encryption, privacy controls, and attack surface reduction enforce tenant isolation and access control.",
        "PostgreSQL 19.0 Manual",
        pg_doc,
        stance=EpistemicStance.ANALYTICAL,
    )
    p_my_sec = _doc_passage(
        "ev_my_sec",
        "MySQL GRANT and REVOKE privileges, security architecture, SSL/AES encryption, privacy controls, and attack surface hardening enforce tenant isolation and access control.",
        "MySQL 8.4 Manual",
        my_doc,
        stance=EpistemicStance.SKEPTICAL,
    )
    all_passages = [p_pg, p_my_conflict, p_pg_conc, p_my_conc, p_pg_sec, p_my_sec]

    contradicted_claim = AtomicClaim(
        claim_id="c_contra",
        claim_text="PostgreSQL Repeatable Read transactions are allowed to commit under conflicting write skew anomalies.",
        claim_type=ClaimType.DESCRIPTIVE,
        topic=ACID_DIM,
        perspective_stance=EpistemicStance.ANALYTICAL,
        evidence_ids=[p_pg.evidence_id, p_my_conflict.evidence_id],
        supporting_evidence_ids=[p_pg.evidence_id],
        confidence=0.72,
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
        metadata={"originating_passage_id": p_pg.evidence_id},
    )

    q_acid = "How do PostgreSQL Serializable and Repeatable Read behave under write skew?"
    q_conc = "How do PostgreSQL and MySQL implement row-level locking concurrency control?"
    plan = ResearchPlan(
        topic="Compare PostgreSQL 19.0 and MySQL 8.4 across ACID transaction isolation, concurrency, and security",
        normalized_goal="Compare PostgreSQL and MySQL ACID isolation",
        domain=ResearchDomain.GENERAL_RESEARCH,
        tasks=[
            ResearchTask(
                task_id="t_an",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective=f"Evaluate {ACID_DIM}",
                target_questions=[q_acid],
                retrieval_target=RetrievalTarget.HYBRID,
            ),
            ResearchTask(
                task_id="t_sk",
                perspective_stance=EpistemicStance.SKEPTICAL,
                objective=f"Evaluate {CONCURRENCY_DIM}",
                target_questions=[q_conc],
                retrieval_target=RetrievalTarget.HYBRID,
            ),
        ],
        budget=RetrievalBudget(max_queries=4, max_local_passages=10),
        metadata={"domain_detected_dimensions": [ACID_DIM, CONCURRENCY_DIM, SEC_TENANT_DIM, SEC_ARCH_DIM]},
    )

    # Without claim_verification, assessor shows INVESTIGATED & 0 gaps; WITH claim_verification, contradiction appears!
    assessor = NativeCoverageAssessor(is_offline=True)
    cov_without_scv = assessor.assess(
        knowledge=SynthesizedKnowledge(research_objective=plan.topic, claims=[contradicted_claim], overall_confidence=0.7),
        passages=all_passages,
        plan=plan,
    )
    assert len(cov_without_scv.gaps) == 0
    assert cov_without_scv.dimensions[0].status == CoverageStatus.INVESTIGATED

    # Track calls to retriever during backfill (returns 0 new chunks so contradiction remains unresolved!)
    exclude_seen_calls: List[List[str]] = []
    mock_retriever = MagicMock()
    mock_retriever.retrieve_for_plan_async = AsyncMock(
        return_value=EvaluatedEvidenceCollection(
            objective=plan.topic,
            plan_id=plan.plan_id,
            passages=all_passages,
            source_counts={"local_document": len(all_passages), "web": 0, "unique_domains": 1},
            retrieval_stats={"local_retrieval_mode": "lexical_bm25", "rejected_low_relevance_count": 0},
        )
    )
    mock_retriever._execute_web_retrieval = AsyncMock(return_value=([], None))

    async def _fake_local_retrieval(**kwargs: Any):
        exclude_seen_calls.append(list(kwargs.get("exclude_chunk_ids") or []))
        return [], None

    mock_retriever._execute_local_retrieval = AsyncMock(side_effect=_fake_local_retrieval)

    fake_perspectives = NativePerspectiveDiscoveryEngine().discover_sync(
        topic=plan.topic, max_perspectives=2
    )
    # Align stances to ANALYTICAL and SKEPTICAL so perspective_coverage matches plan
    p_items = list(fake_perspectives.perspectives)
    if len(p_items) >= 2:
        p_items[0] = p_items[0].model_copy(update={"epistemic_stance": EpistemicStance.ANALYTICAL})
        p_items[1] = p_items[1].model_copy(update={"epistemic_stance": EpistemicStance.SKEPTICAL})
        fake_perspectives = fake_perspectives.model_copy(update={"perspectives": p_items[:2]})
    fake_discovery = MagicMock()
    fake_discovery.discover_async = AsyncMock(return_value=fake_perspectives)
    fake_planner = MagicMock()
    fake_planner.plan_async = AsyncMock(return_value=plan)
    fake_synthesizer = MagicMock()
    fake_synthesizer.synthesize = MagicMock(
        return_value=SynthesizedKnowledge(
            research_plan_id=plan.plan_id,
            research_objective=plan.topic,
            claims=[contradicted_claim],
            claim_validations={},
            overall_confidence=0.65,
        )
    )

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=fake_discovery,
        planner=fake_planner,
        retriever=mock_retriever,
        knowledge_synthesizer=fake_synthesizer,
        report_builder=NativeReportBuilder(is_offline=True),
    )

    req = NativeResearchRequest(
        job_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        topic=plan.topic,
        is_offline=True,
        max_perspectives=2,
        budget=RetrievalBudget(max_queries=4, max_local_passages=10),
    )
    mock_session = AsyncMock()
    mock_exec_res = MagicMock()
    mock_exec_res.scalar_one.return_value = 2
    mock_session.execute.return_value = mock_exec_res
    mock_sf = MagicMock()
    mock_cm = MagicMock()
    mock_cm.__aenter__ = AsyncMock(return_value=mock_session)
    mock_cm.__aexit__ = AsyncMock(return_value=False)
    mock_sf.return_value = mock_cm

    ctx = ResearchExecutionContext(
        workspace_id=req.workspace_id,
        project_id=req.project_id,
        job_id=req.job_id,
        session_factory=mock_sf,
        total_timeout_seconds=30.0,
    )
    with patch("app.engine.native.orchestrator.orchestrator.set_workspace_context", new=AsyncMock()):
        result = await orchestrator.execute_async(req, ctx)
    assert result.status == "completed"
    # Contradiction surfaced BEFORE backfilling -> backfilling ran (was NOT None)!
    assert result.gap_backfilling is not None
    assert result.gap_backfilling.execution_status == "completed"
    assert result.gap_backfilling.initial_gaps_count >= 1
    assert result.gap_backfilling.termination_reason in (
        BackfillTerminationReason.NO_NEW_EVIDENCE,
        BackfillTerminationReason.QUERY_BUDGET_EXHAUSTED,
    )
    # Both previously seen chunk IDs were excluded during backfill query!
    assert exclude_seen_calls
    for seen_list in exclude_seen_calls:
        assert str(chk_1) in seen_list and str(chk_2) in seen_list
    # No artificial score inflation: unresolved contradiction & penalty remain in final report coverage!
    cov_report = result.report.metadata.audit_metadata["coverage_assessment"]
    assert cov_report["dimensions"][0]["status"] == "unresolved"
    assert cov_report["metrics"]["composite_coverage_score"] < cov_without_scv.metrics.composite_coverage_score
    assert result.gap_backfilling.post_backfill_coverage_score == cov_report["metrics"]["composite_coverage_score"]


@pytest.mark.asyncio
async def test_c_backfill_recomputes_coverage_without_duplicating_chunks_or_exceeding_budget() -> None:
    """When backfill finds new non-duplicate chunks within budget, coverage is recomputed and budgets respected."""
    doc1, doc2 = uuid.uuid4(), uuid.uuid4()
    chk_seen = uuid.uuid4()
    chk_new_1, chk_new_2 = uuid.uuid4(), uuid.uuid4()

    p_seen = _doc_passage(
        "ev_seen",
        "PostgreSQL enforces transaction isolation levels using MVCC snapshots.",
        "PostgreSQL 19.0 Manual",
        doc1,
        chunk_id=chk_seen,
    )
    p_new_dup = _doc_passage(
        "ev_dup",
        "PostgreSQL enforces transaction isolation levels using MVCC snapshots.",
        "PostgreSQL 19.0 Manual",
        doc1,
        chunk_id=chk_seen,  # duplicate chunk ID must be rejected
    )
    p_new_1 = _doc_passage(
        "ev_new_1",
        "PostgreSQL Row-Level Security (RLS) policies isolate tenant rows across application users.",
        "PostgreSQL 19.0 Manual",
        doc1,
        chunk_id=chk_new_1,
    )
    p_new_2 = _doc_passage(
        "ev_new_2",
        "MySQL GRANT and REVOKE privileges restrict tenant schema access control.",
        "MySQL 8.4 Manual",
        doc2,
        chunk_id=chk_new_2,
    )

    plan = _plan([ACID_DIM, SEC_TENANT_DIM], questions=[])
    assessor = NativeCoverageAssessor(is_offline=True)
    initial_cov = assessor.assess(knowledge=None, plan=plan, passages=[p_seen])
    assert any(d.name == SEC_TENANT_DIM and d.status == CoverageStatus.UNASSESSED for d in initial_cov.dimensions)
    assert initial_cov.gaps

    mock_retriever = MagicMock()
    mock_retriever._execute_web_retrieval = AsyncMock(return_value=([], None))
    mock_retriever._execute_local_retrieval = AsyncMock(return_value=([p_new_dup, p_new_1, p_new_2], None))

    backfiller = NativeGapBackfiller(
        retriever=mock_retriever,
        coverage_assessor=assessor,
        config=BackfillingConfig(max_rounds=1, max_total_queries=2, max_additional_evidence=5),
        is_offline=True,
    )
    augmented, final_cov, summary = await backfiller.backfill_async(
        topic=plan.topic,
        initial_coverage=initial_cov,
        initial_passages=[p_seen],
        plan=plan,
        knowledge=None,
        session=AsyncMock(),
        workspace_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
    )
    assert summary.queries_executed_count <= 2
    assert summary.duplicate_passages_count >= 1
    assert len(augmented) == 3  # 1 seen + 2 new unique passages (duplicate excluded)
    assert summary.post_backfill_coverage_score > summary.pre_backfill_coverage_score
    sec_dim = next(d for d in final_cov.dimensions if d.name == SEC_TENANT_DIM)
    assert sec_dim.status == CoverageStatus.INVESTIGATED


@pytest.mark.asyncio
async def test_c_skips_backfill_when_no_meaningful_gap_exists() -> None:
    """When contradiction-adjusted pre-backfill coverage has zero gaps, backfill is NOT invoked."""
    pg_doc, my_doc = uuid.uuid4(), uuid.uuid4()
    p_pg = _doc_passage("ev_pg", "PostgreSQL ACID transactions guarantee isolation levels and durability via WAL writes.", "PostgreSQL 19.0 Manual", pg_doc)
    p_my = _doc_passage("ev_my", "MySQL InnoDB ACID transactions guarantee isolation levels and durability via redo logs.", "MySQL 8.4 Manual", my_doc)
    p_pg_conc = _doc_passage("ev_pg_c", "PostgreSQL concurrency control uses row-level locking and avoids deadlocks.", "PostgreSQL 19.0 Manual", pg_doc)
    p_my_conc = _doc_passage("ev_my_c", "MySQL InnoDB concurrency control uses row-level locking and detects deadlocks.", "MySQL 8.4 Manual", my_doc)
    p_pg_sec = _doc_passage("ev_pg_s", "PostgreSQL Row-Level Security (RLS) policies, security architecture, TLS encryption, privacy, attack surface protection, and RBAC roles enforce tenant isolation.", "PostgreSQL 19.0 Manual", pg_doc)
    p_my_sec = _doc_passage("ev_my_s", "MySQL GRANT/REVOKE privileges, security architecture, SSL/AES encryption, privacy, attack surface hardening, and RBAC enforce tenant isolation and access control.", "MySQL 8.4 Manual", my_doc)
    all_passages = [p_pg, p_my, p_pg_conc, p_my_conc, p_pg_sec, p_my_sec]

    claim_pg = _claim("c_pg", p_pg.text, p_pg.evidence_id, status=ClaimValidationStatus.PARTIALLY_SUPPORTED)
    plan = ResearchPlan(
        topic="Compare MySQL 8.4 and PostgreSQL 19.0",
        normalized_goal="Compare MySQL and PostgreSQL",
        domain=ResearchDomain.GENERAL_RESEARCH,
        tasks=[
            ResearchTask(
                task_id="t_an",
                perspective_stance=EpistemicStance.ANALYTICAL,
                objective=f"Evaluate {ACID_DIM}",
                target_questions=["How do PostgreSQL and MySQL guarantee ACID transaction durability?"],
                retrieval_target=RetrievalTarget.HYBRID,
            )
        ],
        metadata={"domain_detected_dimensions": [ACID_DIM, CONCURRENCY_DIM, SEC_TENANT_DIM, SEC_ARCH_DIM]},
    )

    mock_retriever = MagicMock()
    mock_retriever.retrieve_for_plan_async = AsyncMock(
        return_value=EvaluatedEvidenceCollection(
            objective=plan.topic,
            plan_id=plan.plan_id,
            passages=all_passages,
            source_counts={"local_document": len(all_passages), "web": 0, "unique_domains": 1},
            retrieval_stats={"local_retrieval_mode": "lexical_bm25"},
        )
    )
    mock_backfiller = MagicMock()
    mock_backfiller.backfill_async = AsyncMock()

    fake_perspectives = NativePerspectiveDiscoveryEngine().discover_sync(
        topic=plan.topic, max_perspectives=1
    )
    p0 = fake_perspectives.perspectives[0].model_copy(update={"epistemic_stance": EpistemicStance.ANALYTICAL})
    fake_perspectives = fake_perspectives.model_copy(update={"perspectives": [p0]})
    fake_discovery = MagicMock()
    fake_discovery.discover_async = AsyncMock(return_value=fake_perspectives)
    fake_planner = MagicMock()
    fake_planner.plan_async = AsyncMock(return_value=plan)
    fake_synthesizer = MagicMock()
    fake_synthesizer.synthesize = MagicMock(return_value=SynthesizedKnowledge(research_plan_id=plan.plan_id, research_objective=plan.topic, claims=[claim_pg], overall_confidence=0.8))

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=fake_discovery,
        planner=fake_planner,
        retriever=mock_retriever,
        knowledge_synthesizer=fake_synthesizer,
        gap_backfiller=mock_backfiller,
        report_builder=NativeReportBuilder(is_offline=True),
    )
    req = NativeResearchRequest(
        job_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        topic=plan.topic,
        is_offline=True,
        max_perspectives=1,
    )
    ctx = ResearchExecutionContext(
        workspace_id=req.workspace_id,
        project_id=req.project_id,
        job_id=req.job_id,
        total_timeout_seconds=30.0,
    )
    result = await orchestrator.execute_async(req, ctx)
    assert result.status == "completed"
    mock_backfiller.backfill_async.assert_not_called()
    assert result.gap_backfilling is None
