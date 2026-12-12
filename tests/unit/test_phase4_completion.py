"""Focused Phase 04 Regression Suite (Analytical Intelligence & Report Generation).

Covers WP1-WP18 source-level contracts without network, database, or live LLM calls:
- Structured analytical findings, epistemic categories, causal vs correlational qualification
- Multi-entity comparative analysis (2, 3, or N entities) with missing cells & comparability notes
- Contradiction & uncertainty preservation without recency/authority winner picking
- Deterministic stdlib calculations, unit checks, divide-by-zero & finite guards, no hidden weights
- Evidence-informed ReportOutline & meaningful KnowledgeSection integration
- Bounded section/summary context assembly & material truncation transparency
- Governed provider section composition with ID validation & deterministic fallback
- Grounded executive summary, abstract, objective-specific conclusions, conditional guidance
- Resource-budget mandatory vs optional enrichment protection & deferred evidence honesty
- Backward compatibility with worker _normalize_native_result, validator, and zero STORM imports
"""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path
from typing import List
from unittest.mock import MagicMock
import uuid

from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageStatus,
    ResearchDimensionRecord,
)
from app.engine.native.evidence.models import (
    ContradictionGroup,
    EvaluatedEvidenceCollection,
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.orchestrator.context_assembly import (
    assemble_analytical_reasoning_context,
    assemble_section_writing_context,
    assemble_summary_grounding_context,
)
from app.engine.native.orchestrator.models import NativeResearchResult
from app.engine.native.orchestrator.resource_budget import (
    GovernedLLMProvider,
    LLMResourceBudget,
)
from app.engine.native.perspective_discovery.models import EpistemicStance
from app.engine.native.planning.models import (
    IntentClaim,
    ResearchIntent,
    ResearchPlan,
    ResearchTask,
)
from app.engine.native.reporting.models import (
    ReportGenerationConfig,
    ResearchReport,
)
from app.engine.native.reporting.outline_planner import NativeReportOutlinePlanner
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.reporting.report_validator import NativeReportValidator
from app.engine.native.synthesis.analytical_reasoning import (
    NativeAnalyticalReasoner,
    assess_causal_strength,
    determine_analytical_strategy,
    extract_comparison_entities_and_criteria,
)
from app.engine.native.synthesis.computation import (
    NativeDeterministicCalculator,
    are_units_compatible,
    convert_value,
    run_conditional_calculations,
)
from app.engine.native.synthesis.knowledge_synthesizer import NativeKnowledgeSynthesizer
from app.engine.native.synthesis.models import (
    AtomicClaim,
    CalculationInput,
    ClaimType,
    ClaimValidationStatus,
    KnowledgeSection,
    SynthesizedKnowledge,
)
from app.worker.tasks import _normalize_native_result


def _web_passage(ev_id: str, text: str, *, title: str = "Bench Study", url: str = "https://example.org/b") -> EvidencePassage:
    return EvidencePassage(
        evidence_id=ev_id,
        text=text,
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url=url,
            title=title,
            domain="example.org",
        ),
        retrieval_score=0.88,
        retrieval_method="tavily_search",
        perspective_stance=EpistemicStance.EMPIRICAL,
        query="benchmark latency concurrency",
    )


def _local_passage(ev_id: str, text: str, *, title: str = "Spec Doc", page: int = 12) -> EvidencePassage:
    return EvidencePassage(
        evidence_id=ev_id,
        text=text,
        source=EvidenceSource(
            source_type=SourceType.LOCAL_DOCUMENT,
            document_id=uuid.uuid4(),
            chunk_id=uuid.uuid4(),
            title=title,
            domain="local_vault",
            provenance_metadata={
                "source_type": "local_document",
                "original_filename": "spec.pdf",
                "page_number": page,
            },
        ),
        retrieval_score=0.85,
        retrieval_method="lexical_bm25",
        perspective_stance=EpistemicStance.ANALYTICAL,
        query="local spec",
    )


# ---------------------------------------------------------------------------
# 1-5: Analytical Findings, Evidence-Only Grounding, Causal Qualification, Strategy
# ---------------------------------------------------------------------------


def test_01_analytical_reasoner_synthesizes_typed_findings_and_relationships() -> None:
    p1 = _web_passage("ev_1", "Under OLTP load, Engine A maintains 12 ms p99 latency with NVMe storage.", url="https://example.org/1")
    p2 = _web_passage("ev_2", "In the same benchmark cluster, Engine A delivers 14000 tps throughput.", url="https://example.org/2")
    claims = [
        AtomicClaim(
            claim_id="cl_1",
            claim_text="Engine A achieves 12 ms p99 latency under OLTP load.",
            topic="Latency",
            claim_type=ClaimType.EMPIRICAL,
            evidence_ids=["ev_1"],
            supporting_evidence_ids=["ev_1"],
            validation_status=ClaimValidationStatus.SUPPORTED,
            confidence=0.85,
        ),
        AtomicClaim(
            claim_id="cl_2",
            claim_text="Engine A achieves 14000 tps throughput under NVMe configuration.",
            topic="Latency",
            claim_type=ClaimType.STATISTICAL,
            evidence_ids=["ev_2"],
            supporting_evidence_ids=["ev_2"],
            validation_status=ClaimValidationStatus.SUPPORTED,
            confidence=0.82,
        ),
    ]
    base = SynthesizedKnowledge(
        research_objective="Evaluate Engine A performance under OLTP load",
        claims=claims,
        overall_confidence=0.8,
    )
    enriched = NativeAnalyticalReasoner(is_offline=True).analyze(knowledge=base, passages=[p1, p2])

    assert enriched.analytical_findings
    assert any(f.epistemic_category in ("analytical_interpretation", "conditional_conclusion", "directly_supported_fact") for f in enriched.analytical_findings)
    assert enriched.analytical_relationships
    assert all(set(f.supporting_evidence_ids).issubset({"ev_1", "ev_2"}) for f in enriched.analytical_findings)


def test_02_analytical_reasoner_rejects_fabricated_llm_ids_and_markers() -> None:
    p1 = _web_passage("ev_real", "Baseline memory usage is 512 MB.")
    c1 = AtomicClaim(
        claim_id="cl_real",
        claim_text="Baseline memory usage is 512 MB.",
        topic="Memory",
        claim_type=ClaimType.EMPIRICAL,
        evidence_ids=["ev_real"],
        supporting_evidence_ids=["ev_real"],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    base = SynthesizedKnowledge(research_objective="Measure baseline memory", claims=[c1], overall_confidence=0.8)

    mock_provider = MagicMock()
    mock_provider.is_configured = True
    mock_provider.generate_text.return_value = json.dumps({
        "findings": [
            {
                "finding_id": "nonexistent_finding_id",
                "refined_summary": "Memory dropped 90% [99] due to magic.",
                "cited_claim_ids": ["fake_claim"],
                "cited_evidence_ids": ["fake_ev"],
            }
        ]
    })

    reasoner = NativeAnalyticalReasoner(provider=mock_provider, is_offline=False)
    enriched = reasoner.analyze(knowledge=base, passages=[p1])
    for f in enriched.analytical_findings:
        assert "fake_claim" not in f.supporting_claim_ids
        assert "fake_ev" not in f.supporting_evidence_ids
        assert "[99]" not in f.summary


def test_03_causal_vs_correlational_and_conditional_distinction() -> None:
    corr_claim = AtomicClaim(
        claim_id="cl_corr",
        claim_text="Higher index size is correlated in observational logs with slower query throughput.",
        topic="Query Latency",
        claim_type=ClaimType.CAUSAL,
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    strength, note = assess_causal_strength(corr_claim)
    assert strength == "correlational"
    assert note is not None and "correlation" in note.lower()

    hyp_claim = AtomicClaim(
        claim_id="cl_hyp",
        claim_text="Prefetching may reduce tail stalls under burst load.",
        topic="Prefetching",
        claim_type=ClaimType.HYPOTHESIS,
        validation_status=ClaimValidationStatus.PARTIALLY_SUPPORTED,
    )
    h_strength, _ = assess_causal_strength(hyp_claim)
    assert h_strength == "hypothesized"


def test_04_strategy_adaptation_follows_research_intent() -> None:
    comp_intent = ResearchIntent(
        original_request="Compare Redis, Memcached, and Dragonfly on tail latency and recommend one.",
        primary_objective=IntentClaim(id="obj_1", text="Compare Redis, Memcached, and Dragonfly"),
        comparison_entities=[
            IntentClaim(id="e1", text="Redis"),
            IntentClaim(id="e2", text="Memcached"),
            IntentClaim(id="e3", text="Dragonfly"),
        ],
        comparison_criteria=[IntentClaim(id="c1", text="tail latency")],
        analytical_requirements=[IntentClaim(id="a1", text="recommend an option conditional on workload")],
        expected_deliverable=IntentClaim(id="deliv_1", text="Comparative recommendation and latency analysis"),
    )
    strat = determine_analytical_strategy(objective=comp_intent.original_request, intent=comp_intent)
    assert strat["profile_name"] == "comparative_evaluation"
    assert strat["allow_comparative_matrix"] is True
    assert strat["recommendation_requested"] is True


# ---------------------------------------------------------------------------
# 5-9: Multi-Entity Comparison (2 and 3+), Missing Cells, Winner Restraint, Contradictions
# ---------------------------------------------------------------------------


def test_05_multi_entity_comparison_three_entities_preserves_missing_cells() -> None:
    intent = ResearchIntent(
        original_request="Compare PostgreSQL, MySQL, and CockroachDB for write latency and horizontal sharding.",
        primary_objective=IntentClaim(id="obj_cmp", text="Compare three databases"),
        comparison_entities=[
            IntentClaim(id="e_pg", text="PostgreSQL"),
            IntentClaim(id="e_my", text="MySQL"),
            IntentClaim(id="e_cr", text="CockroachDB"),
        ],
        comparison_criteria=[
            IntentClaim(id="cr_lat", text="write latency"),
            IntentClaim(id="cr_shard", text="horizontal sharding"),
        ],
        expected_deliverable=IntentClaim(id="deliv_cmp", text="Three-entity comparative database evaluation"),
    )
    plan = ResearchPlan(
        topic=intent.original_request,
        normalized_goal=intent.original_request,
        domain="technology",
        tasks=[
            ResearchTask(
                task_id="t_cmp",
                objective="Compare PostgreSQL, MySQL, and CockroachDB for write latency and horizontal sharding",
                perspective_stance=EpistemicStance.EMPIRICAL,
                target_questions=["How do PostgreSQL, MySQL, and CockroachDB compare on write latency and sharding?"],
            )
        ],
        intent=intent,
    )
    p_pg = _local_passage("ev_pg", "PostgreSQL records 18 ms p95 write latency on single-node NVMe.")
    p_cr = _web_passage("ev_cr", "CockroachDB provides automatic Raft range horizontal sharding across multi-region clusters.")
    claims = [
        AtomicClaim(
            claim_id="cl_pg",
            claim_text="PostgreSQL records 18 ms p95 write latency under OLTP benchmark.",
            topic="write latency",
            claim_type=ClaimType.COMPARATIVE,
            evidence_ids=["ev_pg"],
            supporting_evidence_ids=["ev_pg"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        ),
        AtomicClaim(
            claim_id="cl_cr",
            claim_text="CockroachDB provides built-in horizontal sharding across Raft ranges.",
            topic="horizontal sharding",
            claim_type=ClaimType.COMPARATIVE,
            evidence_ids=["ev_cr"],
            supporting_evidence_ids=["ev_cr"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        ),
    ]
    knowledge = SynthesizedKnowledge(
        research_objective=intent.original_request,
        claims=claims,
        overall_confidence=0.68,
    )
    analyzed = NativeAnalyticalReasoner(is_offline=True).analyze(
        knowledge=knowledge,
        passages=[p_pg, p_cr],
        plan=plan,
    )
    entities, _ = extract_comparison_entities_and_criteria(objective=intent.original_request, plan=plan, claims=claims)
    assert entities == ["PostgreSQL", "MySQL", "CockroachDB"]

    comp_finding = next(f for f in analyzed.analytical_findings if f.epistemic_category == "comparative_finding")
    assert len(comp_finding.comparison_entities) == 3
    # MySQL cell must be explicitly missing_evidence, not fabricated
    lat_row = next(r for r in comp_finding.comparison_matrix if r.criterion == "write latency")
    assert lat_row.cells["MySQL"]["status"] == "missing_evidence"
    assert lat_row.cells["PostgreSQL"]["status"] == "supported"

    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=analyzed,
        passages=[p_pg, p_cr],
        plan=plan,
    )
    comp_sec = next(s for s in report.sections if s.section_type == "comparative_synthesis")
    assert "PostgreSQL" in comp_sec.title
    assert "MySQL" in comp_sec.title
    assert "CockroachDB" in comp_sec.title
    assert any("| Criterion |" in p.text for p in comp_sec.paragraphs)


def test_06_contradiction_analysis_preserves_positions_and_scope_differences() -> None:
    p_a = _web_passage(
        "ev_2022",
        "Under 2022 single-node v1.2 benchmark, cache eviction latency decreased 15%.",
        url="https://example.org/2022",
    )
    p_b = _web_passage(
        "ev_2025",
        "Under 2025 distributed high-concurrency workload v2.0, cache eviction latency increased under contention.",
        url="https://example.org/2025",
    )
    c_contested = AtomicClaim(
        claim_id="cl_cache",
        claim_text="Cache eviction reduces p99 latency under peak write load.",
        topic="Cache Eviction",
        claim_type=ClaimType.EMPIRICAL,
        evidence_ids=["ev_2022", "ev_2025"],
        supporting_evidence_ids=["ev_2022"],
        opposing_evidence_ids=["ev_2025"],
        validation_status=ClaimValidationStatus.CONTESTED,
        confidence=0.45,
        uncertainty=0.55,
    )
    cg = ContradictionGroup(
        topic_or_claim="Cache Eviction",
        explanation="Conflicting latency outcomes between single-node v1.2 and distributed v2.0 benchmarks.",
        passage_ids=["ev_2022", "ev_2025"],
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Evaluate cache eviction latency",
        claims=[c_contested],
        contradictions=[cg],
        overall_confidence=0.4,
    )
    analyzed = NativeAnalyticalReasoner(is_offline=True).analyze(knowledge=knowledge, passages=[p_a, p_b])
    contra_finding = next(f for f in analyzed.analytical_findings if f.epistemic_category == "unresolved_disagreement")
    assert "ev_2022" in contra_finding.supporting_evidence_ids
    assert "ev_2025" in contra_finding.opposing_evidence_ids
    assert contra_finding.scope_differences  # Detects time period / software version / workload differences

    report = NativeReportBuilder(is_offline=True).build_report(knowledge=analyzed, passages=[p_a, p_b])
    contested_sec = next(s for s in report.sections if s.section_type == "contested_findings")
    assert any("Observable scope/condition differences" in p.text for p in contested_sec.paragraphs)
    assert "ev_2022" in contested_sec.evidence_ids and "ev_2025" in contested_sec.evidence_ids


# ---------------------------------------------------------------------------
# 10-11: Deterministic Computation & Safety Checks
# ---------------------------------------------------------------------------


def test_07_deterministic_calculations_happy_path_and_safety_guards() -> None:
    calc = NativeDeterministicCalculator(precision=2)
    a = CalculationInput(name="baseline_ms", value=200.0, unit="ms", entity="SystemA", evidence_id="ev_1", claim_id="cl_1")
    b = CalculationInput(name="target_sec", value=0.1, unit="s", entity="SystemB", evidence_id="ev_2", claim_id="cl_2")

    diff = calc.compute_difference(a, b, objective="Compare latency", metric_name="latency_delta")
    assert diff is not None
    assert diff.output_value == -100.0
    assert diff.output_unit == "ms"
    assert set(diff.evidence_ids) == {"ev_1", "ev_2"}

    pct = calc.compute_percentage_change(a, b, metric_name="latency_change")
    assert pct is not None
    assert pct.output_value == -50.0
    assert pct.output_unit == "%"

    # Divide by zero safely rejected
    zero_in = CalculationInput(name="zero", value=0.0, unit="ms")
    assert calc.compute_percentage_change(zero_in, a) is None
    assert calc.compute_ratio(a, zero_in) is None

    # Non-finite input safely rejected
    nan_in = CalculationInput(name="bad", value=math.nan, unit="ms")
    assert calc.compute_difference(a, nan_in) is None

    # Heterogeneous unit dimensions refused without guessing
    mb_in = CalculationInput(name="mem", value=512.0, unit="MB")
    assert are_units_compatible("ms", "MB") is False
    assert convert_value(100.0, "ms", "MB") is None
    assert calc.compute_difference(a, mb_in) is None

    # Conditional scenario projection marked explicitly conditional
    scen = calc.compute_scenario_projection(a, rate_per_step_fraction=0.1, steps=2, metric_name="2yr_proj")
    assert scen is not None
    assert scen.is_conditional is True
    assert math.isclose(scen.output_value or 0.0, 242.0, rel_tol=1e-4)

    # Automatic runner never invents weights when none explicitly supplied
    claims = [
        AtomicClaim(
            claim_id="cl_x",
            claim_text="SystemA runs at 20 ms latency.",
            topic="Latency",
            claim_type=ClaimType.STATISTICAL,
            evidence_ids=["ev_1"],
            supporting_evidence_ids=["ev_1"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        ),
        AtomicClaim(
            claim_id="cl_y",
            claim_text="SystemB runs at 10 ms latency.",
            topic="Latency",
            claim_type=ClaimType.STATISTICAL,
            evidence_ids=["ev_2"],
            supporting_evidence_ids=["ev_2"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        ),
    ]
    records, _notes = run_conditional_calculations(
        objective="Compare latency of SystemA and SystemB",
        claims=claims,
        entities=["SystemA", "SystemB"],
        explicit_weights=None,
    )
    assert any(r.operation == "difference" for r in records)
    assert not any(r.operation == "weighted_combination" for r in records)


# ---------------------------------------------------------------------------
# 12-17: Report Outline, KnowledgeSection Consumption, Context Assembly, Section Composition
# ---------------------------------------------------------------------------


def test_08_outline_planner_consumes_knowledge_sections_and_enforces_contracts() -> None:
    c1 = AtomicClaim(
        claim_id="cl_1",
        claim_text="Encryption uses AES-256-GCM across all tenant partitions.",
        topic="Encryption",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_1"],
        supporting_evidence_ids=["ev_1"],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    c_gap = AtomicClaim(
        claim_id="cl_gap",
        claim_text="HSM key rotation SLA was not verified.",
        topic="Key Rotation",
        claim_type=ClaimType.DESCRIPTIVE,
        validation_status=ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
    )
    ks = KnowledgeSection(
        title="Tenant Cryptographic Isolation",
        summary="Summarizes AES-256-GCM encryption boundaries and key management caveats.",
        section_purpose="Evaluate encryption controls across tenant partitions.",
        claims=[c1],
        supporting_evidence_ids=["ev_1"],
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Assess tenant security controls",
        sections=[ks],
        claims=[c1, c_gap],
        overall_confidence=0.65,
        limitations=["Local audit subset only."],
    )
    cov = CoverageAssessmentSummary(
        topic="Assess tenant security controls",
        objective_sufficiency={"d1": "sufficient", "d2": "insufficient"},
        dimensions=[
            ResearchDimensionRecord(
                dimension_id="d1",
                name="Encryption",
                description="Tenant data-at-rest AES-256-GCM encryption boundaries",
                status=CoverageStatus.INVESTIGATED,
                sufficiency_outcome="sufficient",
                coverage_score=0.9,
            ),
            ResearchDimensionRecord(
                dimension_id="d2",
                name="Key Rotation",
                description="KMS key rotation SLA and custody guarantees",
                status=CoverageStatus.UNDER_INVESTIGATED,
                sufficiency_outcome="insufficient",
                coverage_score=0.1,
            ),
        ],
    )
    outline = NativeReportOutlinePlanner(is_offline=True).build_outline(
        knowledge=knowledge,
        coverage_assessment=cov,
    )
    sec_types = [s.section_type for s in outline.sections]
    assert "main_findings" in sec_types
    assert "analytical_synthesis" in sec_types
    assert "unsupported_areas" in sec_types
    assert "limitations" in sec_types
    assert "conclusion" in sec_types
    assert sec_types.index("main_findings") < sec_types.index("unsupported_areas")
    assert sec_types.index("unsupported_areas") < sec_types.index("limitations")
    assert sec_types.index("limitations") < sec_types.index("conclusion")

    p1 = _local_passage("ev_1", "Tenant partitions enforce AES-256-GCM encryption at rest.")
    report = NativeReportBuilder(is_offline=True).build_report(
        knowledge=knowledge,
        passages=[p1],
        coverage_assessment=cov,
    )
    assert any(s.section_type == "analytical_synthesis" for s in report.sections)
    conc = next(s for s in report.sections if s.section_type == "conclusion")
    assert "Objective sufficiency status" in conc.paragraphs[0].text


def test_09_bounded_context_assembly_and_provider_section_composition() -> None:
    passages = {
        f"ev_{i}": _web_passage(f"ev_{i}", "X" * 900, url=f"https://example.org/{i}")
        for i in range(1, 25)
    }
    claims = [
        AtomicClaim(
            claim_id="cl_ctx",
            claim_text="Distributed consensus scales linearly to 5 nodes.",
            topic="Consensus",
            claim_type=ClaimType.EMPIRICAL,
            evidence_ids=["ev_1"],
            supporting_evidence_ids=["ev_1"],
            validation_status=ClaimValidationStatus.SUPPORTED,
        )
    ]
    knowledge = SynthesizedKnowledge(research_objective="Evaluate consensus", claims=claims, overall_confidence=0.8)
    ctx = assemble_section_writing_context(
        section_spec={
            "section_id": "sec_ks_1",
            "title": "Consensus Scaling",
            "claim_ids": ["cl_ctx"],
            "evidence_ids": [f"ev_{i}" for i in range(1, 25)],
        },
        knowledge=knowledge,
        passage_map=passages,
        terminology_glossary={"consensus": "Raft Consensus"},
        max_total_chars=4_000,
    )
    assert ctx["material_truncation"] is True
    assert ctx["dropped_relevant_passages"] > 0
    assert ctx["terminology_glossary"]["consensus"] == "Raft Consensus"

    summary_ctx = assemble_summary_grounding_context(objective="Evaluate consensus", knowledge=knowledge)
    assert summary_ctx["total_claims"] == 1

    # Mock governed provider composition rejecting fabricated citation numbers or unknown IDs
    analyzed = NativeAnalyticalReasoner(is_offline=True).analyze(
        knowledge=knowledge.model_copy(update={
            "sections": [
                KnowledgeSection(
                    title="Consensus Throughput Patterns",
                    summary="Summarizes cluster scaling across 5 nodes.",
                    claims=claims,
                    supporting_evidence_ids=["ev_1"],
                )
            ]
        }),
        passages=[passages["ev_1"]],
    )

    mock_provider = MagicMock()
    mock_provider.is_configured = True

    def _side_effect(**kwargs):
        prompt = kwargs.get("prompt", "")
        if "SECTIONS_CONTEXT:\n" in prompt:
            ctx_raw = prompt.split("SECTIONS_CONTEXT:\n", 1)[1]
            parsed_ctx = json.loads(ctx_raw)
            first_sid = parsed_ctx[0]["section_id"]
            return json.dumps({
                "sections": [
                    {
                        "section_id": first_sid,
                        "paragraphs": [
                            {
                                "text": "Cluster throughput demonstrates linear scaling up to 5 Raft consensus nodes based on empirical runs.",
                                "cited_claim_ids": ["cl_ctx"],
                                "cited_evidence_ids": ["ev_1"],
                            },
                            {
                                "text": "Fabricated ungrounded assertion with pre-baked bracket [99].",
                                "cited_claim_ids": ["fake_id"],
                                "cited_evidence_ids": ["ev_fake"],
                            },
                        ],
                    }
                ]
            })
        return json.dumps({
            "polished_executive_summary": "Grounded summary confirming 5-node consensus scaling.",
            "polished_abstract": "Grounded abstract covering validated empirical evidence.",
        })

    mock_provider.generate_text.side_effect = _side_effect
    builder = NativeReportBuilder(provider=mock_provider, is_offline=False)
    report = builder.build_report(knowledge=analyzed, passages=[passages["ev_1"]])
    assert report.metadata.generation_mode == "provider_assisted"
    assert report.metadata.audit_metadata["execution_provenance"]["section_composition_provider_assisted"] is True
    assert "[99]" not in report.to_markdown()
    assert NativeReportValidator().validate_report(report, analyzed, {"ev_1"}).is_valid is True


# ---------------------------------------------------------------------------
# 18-25: Resource Budget Protection, Pending Evidence Honesty, Worker & AST Compatibility
# ---------------------------------------------------------------------------


def test_10_resource_budget_protects_mandatory_finalization_over_optional_enrichment() -> None:
    budget = LLMResourceBudget(
        max_requests=6,
        max_total_tokens=20_000,
        reserved_final_requests=3,
        reserved_final_tokens=6_000,
    )
    # Consume 4 requests leaving only 2 (< reserve 3 -> only mandatory_finalization allowed, optional blocked)
    budget.admitted_requests = 4
    ok_opt, reason = budget.has_capacity_for_optional_enrichment(
        reserve_mandatory_requests=2,
        reserve_mandatory_tokens=1_500,
    )
    assert ok_opt is False
    assert reason == "mandatory_final_report_request_reserved"

    # Mandatory finalization call is still admitted cleanly
    ok_mand, res, err = budget.admit_and_reserve(
        operation_name="mandatory_section_synthesis",
        prompt_chars=400,
        max_output_tokens=500,
        stage_tier="mandatory_finalization",
    )
    assert ok_mand is True and res is not None and err is None


def test_11_pending_deferred_evidence_honesty_and_worker_contract_and_no_storm_imports() -> None:
    c1 = AtomicClaim(
        claim_id="cl_sub",
        claim_text="Primary pipeline enforces tenant isolation.",
        topic="Isolation",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_local"],
        supporting_evidence_ids=["ev_local"],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    p1 = _local_passage("ev_local", "Primary pipeline enforces tenant isolation via row-level predicates.")
    knowledge = SynthesizedKnowledge(
        research_objective="Verify tenant isolation",
        claims=[c1],
        overall_confidence=0.72,
        limitations=["2 acquired passage(s) remained deferred due to execution limits."],
        synthesis_metadata={
            "evidence_processing": {
                "processed_ids": ["ev_local"],
                "pending_ids": ["ev_pending_1"],
                "deferred_ids": ["ev_pending_2"],
                "incomplete_processing": True,
            }
        },
    )
    report = NativeReportBuilder(is_offline=True).build_report(knowledge=knowledge, passages=[p1])
    assert "pending/deferred" in report.executive_summary.lower()
    conc = next(s for s in report.sections if s.section_type == "conclusion")
    assert "deferred" in conc.paragraphs[0].text.lower()

    # Worker serialization compatibility (_normalize_native_result)
    native_res = NativeResearchResult(
        status="completed",
        job_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        report=report,
    )
    article_text, outline, refs, report_json, draft_md = _normalize_native_result(native_res)
    assert isinstance(article_text, str) and len(article_text) > 50
    assert isinstance(outline, dict) and isinstance(outline.get("sections"), list) and len(outline["sections"]) >= 1
    assert isinstance(refs, list) and len(refs) == len(report.citations)
    assert refs[0]["url"] is None  # Nullable URL preserved for local_document citations
    parsed_report = json.loads(report_json.decode("utf-8"))["report"] if isinstance(report_json, (bytes, bytearray)) else report_json
    assert isinstance(parsed_report, dict) and parsed_report["metadata"]["audit_metadata"]["execution_provenance"]
    assert isinstance(draft_md, str) and "[Draft]" in draft_md

    # AST zero-forbidden-imports verification for all Phase 04 modules
    repo_root = Path(__file__).resolve().parents[2]
    new_or_updated = [
        repo_root / "app/engine/native/synthesis/computation.py",
        repo_root / "app/engine/native/synthesis/analytical_reasoning.py",
        repo_root / "app/engine/native/reporting/outline_planner.py",
        repo_root / "app/engine/native/reporting/section_generator.py",
        repo_root / "app/engine/native/reporting/report_builder.py",
        repo_root / "app/engine/native/reporting/report_validator.py",
        repo_root / "app/engine/native/reporting/models.py",
    ]
    forbidden = {"knowledge_storm", "dspy", "langchain", "langgraph"}
    for path in new_or_updated:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0].lower() not in forbidden, f"Forbidden import in {path}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0].lower() not in forbidden, f"Forbidden import in {path}"
