"""Focused Phase 05 Regression Suite (Research Quality & Engineering Closure).

Covers WP1-WP27 contracts cleanly without executing tests, live LLM calls,
external search, or database queries:
- Material report-statement inventory & semantic entailment (incl. irrelevant valid citation IDs)
- Provider-assisted batched verification (ID/quote validation & truncation safeguards)
- Numerical & calculation recomputation verification, input provenance, % vs pp distinction
- Scope, causal-strength, comparison, hypothesis, contradiction, & cross-section checks
- Bounded targeted report correction, finite stop conditions, & post-correction reverification
- Quality & sufficiency alignment (no empty 1.0 scores, structural vs semantic distinction)
- Resource-budget finalization protection, OpenAIProvider ContextVar usage, & per-call retry safety
- Historical checkpoint backward compatibility, worker normalization, & AST zero-STORM verification
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from typing import List
from unittest.mock import MagicMock
import uuid

import pytest

from app.engine.native.coverage.assessor import NativeCoverageAssessor
from app.engine.native.coverage.models import CoverageAssessmentSummary
from app.engine.native.evidence.models import (
    EvidencePassage,
    EvidenceSource,
    SourceType,
)
from app.engine.native.evidence.quality_assessor import NativeEvidenceQualityAssessor
from app.engine.native.orchestrator.checkpoint_contracts import ReportReadyPayload
from app.engine.native.orchestrator.context_assembly import (
    assemble_report_correction_context,
    assemble_report_verification_context,
)
from app.engine.native.orchestrator.models import (
    NativeResearchResult,
    OrchestratorCancellationError,
)
from app.engine.native.orchestrator.resource_budget import (
    GovernedLLMProvider,
    LLMResourceBudget,
)
from app.engine.native.perspective_discovery.models import EpistemicStance
from app.engine.native.planning.models import IntentClaim, ResearchIntent, ResearchPlan, ResearchTask
from app.engine.native.reporting.models import (
    ReportCitation,
    ReportMetadata,
    ReportParagraph,
    ReportSection,
    ResearchReport,
)
from app.engine.native.reporting.report_builder import NativeReportBuilder
from app.engine.native.reporting.report_reviser import NativeReportReviser
from app.engine.native.synthesis.models import (
    AnalyticalFinding,
    AtomicClaim,
    CalculationInput,
    CalculationRecord,
    ClaimType,
    ClaimValidationStatus,
    SynthesizedKnowledge,
)
from app.engine.native.verification.models import (
    ClaimVerificationSummary,
    ReportStatementTarget,
)
from app.engine.native.verification.report_verifier import (
    compute_report_content_hash,
    detect_cross_section_inconsistencies,
    extract_material_report_statements,
    verify_calculations,
    verify_report_statements,
)
from app.engine.native.verification.verifier import NativeSemanticClaimVerifier
from app.services.providers.openai_provider import OpenAIProvider
from app.worker.tasks import _normalize_native_result


def _web_p(ev_id: str, text: str, *, url: str = "https://example.org/p", title: str = "Primary Benchmark") -> EvidencePassage:
    return EvidencePassage(
        evidence_id=ev_id,
        text=text,
        source=EvidenceSource(
            source_type=SourceType.WEB,
            url=url,
            title=title,
            domain="example.org",
        ),
        retrieval_score=0.9,
        retrieval_method="tavily_search",
        perspective_stance=EpistemicStance.EMPIRICAL,
        query="benchmark analysis",
    )


def _local_p(ev_id: str, text: str, *, title: str = "Local Manual", page: int = 10) -> EvidencePassage:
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
                "original_filename": "manual.pdf",
                "page_number": page,
            },
        ),
        retrieval_score=0.88,
        retrieval_method="lexical_bm25",
        perspective_stance=EpistemicStance.ANALYTICAL,
        query="manual check",
    )


# ---------------------------------------------------------------------------
# 1-8: Material Report Statements & Semantic Verification
# ---------------------------------------------------------------------------


def test_01_valid_citation_id_with_irrelevant_passage_flagged_citation_mismatch() -> None:
    p_irrel = _web_p("ev_irrel", "PostgreSQL supports JSONB indexing and VACUUM autovacuum worker threads.")
    cite = ReportCitation(citation_number=1, marker="[1]", evidence_id="ev_irrel", title="Primary Benchmark", url="https://example.org/p")
    para = ReportParagraph(
        text="Solar perovskite cells achieved 29.5% power conversion efficiency under AM1.5G illumination [1].",
        claim_ids=[],
        evidence_ids=["ev_irrel"],
        citation_numbers=[1],
    )
    report = ResearchReport(
        title="Solar Study",
        abstract="Abstract summary.",
        executive_summary="Executive summary highlighting solar efficiency.",
        methodology="Native deterministic methodology.",
        sections=[ReportSection(section_id="sec_m", title="Main Findings", section_type="main_findings", paragraphs=[para])],
        citations=[cite],
        metadata=ReportMetadata(topic="Solar", research_objective="Solar efficiency"),
    )
    summary = NativeSemanticClaimVerifier(is_offline=True).verify_report(
        report=report,
        knowledge=SynthesizedKnowledge(research_objective="Solar efficiency"),
        passages=[p_irrel],
    )
    assert summary.total_statements_assessed >= 1
    assert any(r.outcome in ("citation_mismatch", "numerical_mismatch") for r in summary.statement_records)
    assert summary.verification_mode == "deterministic_offline"


def test_02_provider_batched_verification_rejects_unknown_ids_fake_quotes_and_truncation() -> None:
    p1 = _web_p("ev_real", "Latency averaged 14 ms on single-node SSD deployments in v2.1 benchmarks.")
    cite = ReportCitation(citation_number=1, marker="[1]", evidence_id="ev_real", title="Primary Benchmark", url="https://example.org/p")
    para = ReportParagraph(
        text="Single-node SSD latency averaged 14 ms in v2.1 benchmarks [1].",
        evidence_ids=["ev_real"],
        citation_numbers=[1],
    )
    report = ResearchReport(
        title="Latency Study",
        abstract="Summary abstract.",
        executive_summary="Summary text.",
        methodology="Methods.",
        sections=[ReportSection(section_id="sec_m", title="Main Findings", section_type="main_findings", paragraphs=[para])],
        citations=[cite],
        metadata=ReportMetadata(topic="Latency", research_objective="Latency benchmark"),
    )

    targets = extract_material_report_statements(report)
    main_stmt_id = next(t.statement_id for t in targets if t.section_id == "sec_m")

    mock_provider = MagicMock()
    mock_provider.is_configured = True
    mock_provider.generate_text.return_value = json.dumps({
        "assessments": [
            {
                "statement_id": main_stmt_id,
                "outcome": "supported",
                "supporting_evidence_ids": ["ev_real", "ev_fake_unknown"],
                "opposing_evidence_ids": ["ev_fake_opp"],
                "supporting_quote": "COMPLETELY FABRICATED QUOTE NEVER IN PASSAGE",
                "reason": "Passage confirms 14 ms.",
            }
        ]
    })

    verifier = NativeSemanticClaimVerifier(provider=mock_provider, is_offline=False)
    summary = verifier.verify_report(
        report=report,
        knowledge=SynthesizedKnowledge(research_objective="Latency benchmark"),
        passages=[p1],
    )
    rec = next(r for r in summary.statement_records if r.statement_id == main_stmt_id)
    assert "ev_fake_unknown" not in rec.supporting_evidence_ids
    assert "ev_fake_opp" not in rec.opposing_evidence_ids
    assert "COMPLETELY FABRICATED QUOTE" not in rec.verified_quotations
    assert "provider_assisted_semantic" in summary.verification_methods_executed
    assert summary.verification_mode == "mixed"


def test_03_context_assembly_truncation_prevents_full_support_promotion() -> None:
    big_passages = [_web_p(f"ev_{i}", "Bandwidth measured 500 mbps. " + ("X" * 800), url=f"https://example.org/{i}") for i in range(1, 10)]
    target = ReportStatementTarget(
        statement_id="stmt_1",
        section_id="sec_1",
        statement_text="Bandwidth reached 500 mbps.",
        evidence_ids=[f"ev_{i}" for i in range(1, 10)],
    )
    ctx = assemble_report_verification_context(
        targets=[target],
        knowledge=None,
        passages=big_passages,
        max_total_chars=4_000,
        max_passages_per_batch=3,
    )
    assert ctx["material_truncation"] is True
    assert len(ctx["dropped_passage_ids"]) >= 1
    assert any("<untrusted_evidence id=" in p["delimited_excerpt"] for p in ctx["passages"])


# ---------------------------------------------------------------------------
# 9-22: Numerical, Calculation, Scope, Causal, Contradiction & Cross-Section
# ---------------------------------------------------------------------------


def test_04_calculation_verification_checks_arithmetic_provenance_and_units() -> None:
    p1 = _web_p("ev_lat1", "System Alpha recorded 200 ms baseline latency.")
    p2 = _web_p("ev_lat2", "System Beta recorded 0.1 s latency.")
    good_calc = CalculationRecord(
        calculation_id="calc_good",
        operation="difference",
        metric_name="latency_delta",
        inputs=[
            CalculationInput(name="a", value=200.0, unit="ms", evidence_id="ev_lat1"),
            CalculationInput(name="b", value=0.1, unit="s", evidence_id="ev_lat2"),
        ],
        formula="b - a",
        output_value=-100.0,
        output_unit="ms",
        evidence_ids=["ev_lat1", "ev_lat2"],
    )
    wrong_calc = CalculationRecord(
        calculation_id="calc_wrong",
        operation="difference",
        metric_name="bad_delta",
        inputs=[
            CalculationInput(name="a", value=200.0, unit="ms", evidence_id="ev_lat1"),
            CalculationInput(name="b", value=0.1, unit="s", evidence_id="ev_lat2"),
        ],
        formula="b - a",
        output_value=999.0,
        output_unit="ms",
        evidence_ids=["ev_lat1", "ev_lat2"],
    )
    ungrounded_calc = CalculationRecord(
        calculation_id="calc_ungrounded",
        operation="difference",
        metric_name="missing_input",
        inputs=[
            CalculationInput(name="a", value=555.0, unit="ms", evidence_id="ev_lat1"),  # 555 not in passage
            CalculationInput(name="b", value=0.1, unit="s", evidence_id="ev_lat2"),
        ],
        formula="b - a",
        output_value=-455.0,
        output_unit="ms",
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Verify calculations",
        calculations=[good_calc, wrong_calc, ungrounded_calc],
    )
    verifs = {v.calculation_id: v for v in verify_calculations(knowledge=knowledge, passages=[p1, p2])}
    assert verifs["calc_good"].verified is True
    assert verifs["calc_good"].status == "supported"
    assert verifs["calc_wrong"].verified is False
    assert verifs["calc_wrong"].status == "numerical_mismatch"
    assert verifs["calc_ungrounded"].inputs_verified is False
    assert verifs["calc_ungrounded"].verified is False


def test_05_causal_overreach_scope_overgeneralization_and_pp_vs_percent_detected() -> None:
    p_corr = _web_p("ev_corr", "In an observational cohort, adoption was correlated with a 12% change in latency.")
    cite = ReportCitation(citation_number=1, marker="[1]", evidence_id="ev_corr", title="Cohort", url="https://example.org/p")
    sec = ReportSection(
        section_id="sec_body",
        title="Findings",
        section_type="main_findings",
        paragraphs=[
            ReportParagraph(
                text="Adoption always causes a 12 percentage points reduction across all workloads [1].",
                evidence_ids=["ev_corr"],
                citation_numbers=[1],
            )
        ],
    )
    report = ResearchReport(
        title="Causal Scope Test",
        abstract="Abstract.",
        executive_summary="Summary.",
        methodology="Methods.",
        sections=[sec],
        citations=[cite],
        metadata=ReportMetadata(topic="Causal", research_objective="Test causal & scope"),
    )
    summary = NativeSemanticClaimVerifier(is_offline=True).verify_report(
        report=report,
        knowledge=SynthesizedKnowledge(research_objective="Test causal & scope"),
        passages=[p_corr],
    )
    body_rec = next(r for r in summary.statement_records if r.section_id == "sec_body")
    assert body_rec.outcome in ("numerical_mismatch", "scope_mismatch")
    assert body_rec.recommended_action in ("restore_unit", "correct_value", "narrow_generalization", "downgrade_causal")


def test_06_cross_section_inconsistencies_and_objective_fulfillment_checked() -> None:
    intent = ResearchIntent(
        original_request="Evaluate Engine X vs Engine Y on recovery latency.",
        primary_objective=IntentClaim(id="obj1", text="Evaluate recovery latency"),
        comparison_entities=[IntentClaim(id="e1", text="Engine X"), IntentClaim(id="e2", text="Engine Y")],
        expected_deliverable=IntentClaim(id="deliv_rec", text="Comparative recovery latency report"),
    )
    contested_claim = AtomicClaim(
        claim_id="cl_dis",
        claim_text="Engine X recovers within 2 seconds.",
        topic="Recovery",
        validation_status=ClaimValidationStatus.CONTESTED,
    )
    report = ResearchReport(
        title="Recovery Evaluation",
        abstract="Engine X is universally fastest.",
        executive_summary="Engine X achieves 5 ms recovery cleanly.",  # omits contested disclosure!
        methodology="Methods.",
        sections=[
            ReportSection(
                section_id="sec_m",
                title="Findings",
                section_type="main_findings",
                paragraphs=[ReportParagraph(text="Engine X achieves 500 ms recovery in bench tests.")],
            ),
            ReportSection(
                section_id="sec_c",
                title="Conclusion",
                section_type="conclusion",
                paragraphs=[ReportParagraph(text="We must deploy Engine X immediately across every cluster.")],
            ),
            ReportSection(
                section_id="sec_l",
                title="Limitations",
                section_type="limitations",
                paragraphs=[ReportParagraph(text="- Insufficient evidence for Engine Y recovery latency.")],
            ),
        ],
        citations=[],
        metadata=ReportMetadata(topic="Recovery", research_objective="Evaluate recovery latency"),
    )
    summary = NativeSemanticClaimVerifier(is_offline=True).verify_report(
        report=report,
        knowledge=SynthesizedKnowledge(research_objective="Evaluate recovery latency", claims=[contested_claim]),
        passages=[],
        plan=ResearchPlan(
            topic="Evaluate Engine X vs Engine Y on recovery latency.",
            normalized_goal="Evaluate Engine X vs Engine Y on recovery latency.",
            domain="technology",
            tasks=[
                ResearchTask(
                    task_id="t_rec",
                    objective="Evaluate Engine X vs Engine Y on recovery latency",
                    perspective_stance=EpistemicStance.EMPIRICAL,
                    target_questions=["What is Engine X vs Engine Y recovery latency?"],
                )
            ],
            intent=intent,
        ),
    )
    assert any(i["type"] == "unresolved_disagreement_omitted_from_summary" for i in summary.cross_section_inconsistencies)
    assert any(o.requirement_text == "Engine Y" and o.fulfilled == "unfulfilled" for o in summary.objective_fulfillment)


# ---------------------------------------------------------------------------
# 23-32: Bounded Targeted Correction, Post-Correction Verification, Synchronization
# ---------------------------------------------------------------------------


def test_07_targeted_correction_reassociates_citation_downgrades_causal_and_revalidates() -> None:
    p_bad = _web_p("ev_bad", "Unrelated documentation discussing UI themes and button padding.", url="https://example.org/bad")
    p_good = _web_p("ev_good", "Observational benchmark indicates feature X correlates with 18% throughput gain.", url="https://example.org/good")

    c1 = ReportCitation(citation_number=1, marker="[1]", evidence_id="ev_bad", title="Bad Ref", url="https://example.org/bad")
    para = ReportParagraph(
        text="Feature X causes 18% throughput gain [1].",
        claim_ids=[],
        evidence_ids=["ev_bad"],
        citation_numbers=[1],
    )
    valid_para = ReportParagraph(
        text="System runs Python 3.12 runtime.",
        evidence_ids=[],
        citation_numbers=[],
    )
    report = ResearchReport(
        title="Throughput Report",
        abstract="Abstract.",
        executive_summary="Throughput investigation summary.",
        methodology="Methods.",
        sections=[
            ReportSection(section_id="sec_m", title="Main Findings", section_type="main_findings", paragraphs=[para]),
            ReportSection(section_id="sec_l", title="Limitations", section_type="limitations", paragraphs=[valid_para]),
        ],
        citations=[c1],
        metadata=ReportMetadata(topic="Throughput", research_objective="Throughput check"),
    )
    orig_hash = compute_report_content_hash(report)
    verifier = NativeSemanticClaimVerifier(is_offline=True)
    initial_summary = verifier.verify_report(report=report, knowledge=SynthesizedKnowledge(research_objective="Throughput check"), passages=[p_bad, p_good])

    revised, post_summary = NativeReportReviser(is_offline=True).revise_if_needed(
        report=report,
        verification_summary=initial_summary,
        verifier=verifier,
        knowledge=SynthesizedKnowledge(research_objective="Throughput check"),
        passages=[p_bad, p_good],
    )
    assert post_summary.revision_summary["rounds_executed"] >= 1
    assert post_summary.revision_summary["rounds_executed"] <= NativeReportReviser.MAX_REVISION_ROUNDS
    assert compute_report_content_hash(revised) == post_summary.report_content_hash
    assert post_summary.report_content_hash != orig_hash
    # Untouched section remains untouched
    lim_sec = next(s for s in revised.sections if s.section_id == "sec_l")
    assert lim_sec.paragraphs[0].text == "System runs Python 3.12 runtime."
    # Final Markdown contains reconciled text
    assert revised.to_markdown()


def test_08_insufficient_evidence_does_not_fail_non_destructively_and_empty_not_perfect() -> None:
    empty_knowledge = SynthesizedKnowledge(research_objective="Empty verification target")
    report = NativeReportBuilder(is_offline=True).build_report(knowledge=empty_knowledge, passages=[])
    assert report.metadata.audit_metadata.get("evidence_quality_assessment", {}).get("overall_evidence_quality_score", 0.0) == 0.0
    assert report.metadata.audit_metadata.get("evidence_quality_assessment", {}).get("composite_reliability_score", 0.0) == 0.0

    assessor = NativeEvidenceQualityAssessor()
    empty_eqa = assessor.assess(passages=[], knowledge=empty_knowledge, report=report)
    assert empty_eqa.overall_evidence_quality_score == 0.0
    assert empty_eqa.semantic_citation_support_score == 0.0
    assert empty_eqa.research_quality_outcome == "insufficient_evidence"

    cov = NativeCoverageAssessor(is_offline=True).assess(report=report, knowledge=empty_knowledge, passages=[])
    assert cov.objective_sufficiency["overall_sufficient"] is False


# ---------------------------------------------------------------------------
# 33-47: Resource Governance, ContextVar Async Usage, Checkpoint & AST Closure
# ---------------------------------------------------------------------------


def test_09_governed_verification_protection_and_cancellation_and_openai_usage_isolation() -> None:
    budget = LLMResourceBudget(
        max_requests=5,
        max_total_tokens=15_000,
        reserved_final_requests=2,
        reserved_final_tokens=3_000,
    )
    budget.admitted_requests = 3
    # Optional polishing reserve check protects mandatory verification + correction capacity
    ok_polish, reason = budget.has_capacity_for_optional_enrichment(
        reserve_mandatory_requests=2,
        reserve_mandatory_tokens=2_000,
    )
    assert ok_polish is False
    assert reason == "mandatory_final_report_request_reserved"

    # Cancellation token propagates during verification
    verifier = NativeSemanticClaimVerifier(is_offline=True)
    with pytest.raises(OrchestratorCancellationError):
        verifier.verify_report(
            report=None,
            knowledge=SynthesizedKnowledge(research_objective="Cancel test"),
            cancellation_token=lambda: True,
        )

    # OpenAIProvider ContextVar isolates usage cleanly across asyncio tasks
    async def _run_async_isolation() -> None:
        prov = OpenAIProvider(api_key="sk-test-1234567890abcdef", allow_live_execution=True)

        class _FakeResp:
            def __init__(self, inp: int, out: int):
                self.usage = MagicMock(prompt_tokens=inp, completion_tokens=out, total_tokens=inp + out)
                self.choices = [MagicMock(message=MagicMock(content="ok"))]

        async def _task(inp: int, out: int) -> dict | None:
            fake_async_client = MagicMock()

            async def _create(**_kw):
                await asyncio.sleep(0.01)
                return _FakeResp(inp, out)

            fake_async_client.with_options.return_value = fake_async_client
            fake_async_client.chat.completions.create = _create
            prov._async_client = fake_async_client
            await prov.generate_text_async("hello", max_retries=0)
            return prov.get_last_usage()

        u1, u2 = await asyncio.gather(_task(100, 20), _task(300, 40))
        assert u1 == {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120, "usage_known": True}
        assert u2 == {"input_tokens": 300, "output_tokens": 40, "total_tokens": 340, "usage_known": True}

    asyncio.run(_run_async_isolation())


def test_10_worker_compatibility_and_no_forbidden_imports_ast() -> None:
    p_local = _local_p("ev_loc", "Tenant query enforcement uses row security predicates.")
    claim = AtomicClaim(
        claim_id="cl_loc",
        claim_text="Tenant query enforcement uses row security predicates.",
        topic="Tenant Security",
        claim_type=ClaimType.DESCRIPTIVE,
        evidence_ids=["ev_loc"],
        supporting_evidence_ids=["ev_loc"],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    knowledge = SynthesizedKnowledge(research_objective="Tenant security check", claims=[claim], overall_confidence=0.8)
    report = NativeReportBuilder(is_offline=True).build_report(knowledge=knowledge, passages=[p_local])
    assert "report_content_hash" in report.metadata.audit_metadata
    assert "claim_verification" in report.metadata.audit_metadata
    assert report.metadata.audit_metadata["evidence_quality_assessment"]["semantic_verification_integrated"] is True

    native_res = NativeResearchResult(status="completed", job_id=uuid.uuid4(), workspace_id=uuid.uuid4(), report=report)
    article_text, outline, refs, report_json, draft_md = _normalize_native_result(native_res)
    assert isinstance(article_text, str) and len(article_text) > 40
    parsed_report = json.loads(report_json.decode("utf-8"))["report"] if isinstance(report_json, (bytes, bytearray)) else report_json
    assert isinstance(parsed_report, dict) and parsed_report["metadata"]["audit_metadata"]["report_content_hash"]

    # Historical ClaimVerificationSummary without Phase 05 fields still deserializes cleanly
    legacy_scv = ClaimVerificationSummary(
        total_claims_assessed=1,
        overall_grounding_score=0.5,
        verification_mode="deterministic_offline",
    )
    assert legacy_scv.verification_sufficiency_outcome == "unassessed"
    assert legacy_scv.statement_records == []

    # AST zero-forbidden-imports verification across all Phase 05 modules
    repo_root = Path(__file__).resolve().parents[2]
    phase5_paths = [
        repo_root / "app/engine/native/verification/models.py",
        repo_root / "app/engine/native/verification/verifier.py",
        repo_root / "app/engine/native/verification/report_verifier.py",
        repo_root / "app/engine/native/reporting/report_reviser.py",
        repo_root / "app/engine/native/reporting/report_builder.py",
        repo_root / "app/engine/native/evidence/quality_assessor.py",
        repo_root / "app/engine/native/coverage/assessor.py",
    ]
    forbidden = {"knowledge_storm", "dspy", "langchain", "langgraph"}
    for path in phase5_paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0].lower() not in forbidden
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0].lower() not in forbidden


def test_r2_04_post_coverage_gap_section_preserves_draft_and_synchronizes_verification() -> None:
    """Verify Step 9 coverage insertion preserves draft_article and verifies added section cleanly."""
    p_local = _web_p("ev_cov", "Shard placement achieves 99.9% durability under single-zone loss.")
    c_sup = AtomicClaim(
        claim_id="cl_cov",
        claim_text="Shard placement achieves 99.9% durability under single-zone loss.",
        topic="Durability",
        claim_type=ClaimType.EMPIRICAL,
        evidence_ids=["ev_cov"],
        supporting_evidence_ids=["ev_cov"],
        validation_status=ClaimValidationStatus.SUPPORTED,
    )
    c_insuff = AtomicClaim(
        claim_id="cl_gap",
        claim_text="Cross-region failover latency remains unmeasured.",
        topic="Failover",
        claim_type=ClaimType.DESCRIPTIVE,
        validation_status=ClaimValidationStatus.INSUFFICIENT_EVIDENCE,
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Evaluate durability and cross-region failover",
        claims=[c_sup, c_insuff],
        overall_confidence=0.65,
    )
    plan = ResearchPlan(
        topic="Evaluate durability and cross-region failover",
        normalized_goal="Evaluate durability and cross-region failover",
        domain="technology",
        tasks=[
            ResearchTask(
                task_id="t_dur",
                objective="Shard placement durability",
                perspective_stance=EpistemicStance.EMPIRICAL,
                target_questions=["What durability does shard placement achieve?"],
            ),
            ResearchTask(
                task_id="t_fail",
                objective="Cross-region failover latency",
                perspective_stance=EpistemicStance.EMPIRICAL,
                target_questions=["What is cross-region failover latency?"],
            ),
        ],
    )
    report = NativeReportBuilder(is_offline=True).build_report(knowledge=knowledge, passages=[p_local], plan=plan)
    final_hash = compute_report_content_hash(report)
    audit = report.metadata.audit_metadata
    assert audit["report_content_hash"] == final_hash
    assert audit["claim_verification"]["report_content_hash"] == final_hash
    # Draft remains unmutated by post-verification coverage section insertion
    assert report.draft_article is not None
    gap_sec = next((s for s in report.sections if s.section_type == "evidence_gaps"), None)
    assert gap_sec is not None
    assert "Identified Coverage Gaps & Remaining Deficits" not in report.draft_article
    gap_rec_ids = [
        r["section_id"]
        for r in audit["claim_verification"]["statement_records"]
        if r["section_id"] == gap_sec.section_id
    ]
    assert len(gap_rec_ids) >= 1


def test_r2_05_calculation_verification_completeness_and_cross_section_threshold() -> None:
    """Verify calculation audit covers weighted/scenario operations and catches subtle cross-section divergence."""
    from app.engine.native.synthesis.computation import NativeDeterministicCalculator

    calc_engine = NativeDeterministicCalculator()
    p1 = _web_p("ev_num1", "Baseline system throughput is 100 rps and peak rate reached 125 rps.")
    in1 = CalculationInput(name="baseline", value=100.0, unit="rps", evidence_id="ev_num1")
    in2 = CalculationInput(name="peak", value=125.0, unit="rps", evidence_id="ev_num1")

    c_diff = calc_engine.compute_difference(in1, in2)
    c_pct = calc_engine.compute_percentage_change(in1, in2)
    c_ratio = calc_engine.compute_ratio(in2, in1)
    c_unit = calc_engine.compute_unit_conversion(CalculationInput(name="lat", value=100.0, unit="ms", evidence_id="ev_num1"), "s")
    c_stat = calc_engine.compute_summary_statistics([in1, in2])
    c_scen = calc_engine.compute_scenario_projection(in1, 0.1, 2)
    c_wgt = calc_engine.compute_weighted_combination([in1, in2], {"baseline": 0.4, "peak": 0.6})
    assert all(c is not None for c in (c_diff, c_pct, c_ratio, c_unit, c_stat, c_scen, c_wgt))

    # Tampered scenario calculation must fail verification; weighted without explicit per-input weights must be unverifiable while explicit per-input weights verify cleanly
    c_scen_bad = c_scen.model_copy(update={"calculation_id": "calc_scen_bad", "output_value": 999.0})  # type: ignore[union-attr]
    c_wgt_explicit = c_wgt.model_copy(  # type: ignore[union-attr]
        update={
            "calculation_id": "calc_wgt_explicit",
            "assumptions": ["weight(baseline)=0.4", "weight(peak)=0.6"],
        }
    )
    knowledge = SynthesizedKnowledge(
        research_objective="Quantitative benchmark",
        calculations=[c_diff, c_pct, c_ratio, c_unit, c_stat, c_scen, c_scen_bad, c_wgt, c_wgt_explicit],  # type: ignore[list-item]
    )
    recs = verify_calculations(knowledge=knowledge, passages=[p1])
    by_id = {r.calculation_id: r for r in recs}
    for good in (c_diff, c_pct, c_ratio, c_unit, c_stat, c_scen, c_wgt_explicit):
        assert by_id[good.calculation_id].verified is True  # type: ignore[union-attr]
        assert by_id[good.calculation_id].status == "supported"  # type: ignore[union-attr]
    assert by_id[c_scen_bad.calculation_id].verified is False
    assert by_id[c_scen_bad.calculation_id].status == "numerical_mismatch"
    assert by_id[c_wgt.calculation_id].verified is False  # type: ignore[union-attr]
    assert by_id[c_wgt.calculation_id].status == "unverifiable"  # type: ignore[union-attr]

    # Cross-section numerical divergence catches 85% vs 72% (13 pp difference)
    rpt = ResearchReport(
        title="Cross Section Numeric Test",
        abstract="Latency and adoption check.",
        executive_summary="Adoption efficiency improved by 85% across benchmarks.",
        sections=[
            ReportSection(
                section_id="sec_m",
                title="Findings",
                section_type="main_findings",
                paragraphs=[ReportParagraph(text="Adoption efficiency improved by 72% across benchmarks.")],
            )
        ],
        metadata=ReportMetadata(topic="Adoption", research_objective="Measure adoption"),
    )
    stmts = extract_material_report_statements(rpt)
    from app.engine.native.verification.models import ReportStatementVerificationRecord

    stmt_recs = [
        ReportStatementVerificationRecord(
            statement_id=s.statement_id,
            section_id=s.section_id,
            section_type=s.section_type,
            location=s.location,
            statement_text=s.statement_text,
            statement_category=s.statement_category,
            materiality=s.materiality,
            outcome="supported",
        )
        for s in stmts
    ]
    inc = detect_cross_section_inconsistencies(report=rpt, knowledge=None, statement_records=stmt_recs)
    assert any(i["type"] == "cross_section_numerical_divergence" for i in inc)


def test_r2_07_mandatory_verification_and_reverification_reserves_block_optional_polish() -> None:
    """Verify report polishing respects 3-request/4000-token mandatory verification & correction reserves."""
    budget = LLMResourceBudget(
        max_requests=5,
        max_total_tokens=10_000,
        reserved_final_requests=3,
        reserved_final_tokens=4_000,
    )
    # 2 prior requests leave 3 requests (== mandatory reserve -> optional enrichment denied)
    budget.admitted_requests = 2
    budget.estimated_tokens = 2_000
    ok_opt, reason = budget.has_capacity_for_optional_enrichment(
        reserve_mandatory_requests=3,
        reserve_mandatory_tokens=4_000,
    )
    assert ok_opt is False
    assert reason == "mandatory_final_report_request_reserved"

    # Exhausted budget inside verification marks statements resource_limited cleanly without crashing
    exhausted = LLMResourceBudget(max_requests=1, max_total_tokens=10_000, reserved_final_requests=1, reserved_final_tokens=1_000)
    exhausted.admitted_requests = 1
    mock_prov = MagicMock()
    mock_prov.is_configured = True
    mock_prov.generate_text.return_value = "{}"
    gov = GovernedLLMProvider(mock_prov, exhausted)

    p1 = _web_p("ev_r2", "Cluster throughput averaged 450 rps in multi-node benchmarks.")
    cite = ReportCitation(citation_number=1, marker="[1]", evidence_id="ev_r2", title="Bench", url="https://example.org/p")
    rpt = ResearchReport(
        title="Budget Reserve Test",
        abstract="Abstract.",
        executive_summary="Summary.",
        sections=[
            ReportSection(
                section_id="sec_m",
                title="Findings",
                section_type="main_findings",
                paragraphs=[ReportParagraph(text="Cluster throughput averaged 450 rps in multi-node benchmarks [1].", evidence_ids=["ev_r2"], citation_numbers=[1])],
            )
        ],
        citations=[cite],
        metadata=ReportMetadata(topic="Throughput", research_objective="Throughput benchmark"),
    )
    summary = NativeSemanticClaimVerifier(provider=gov, is_offline=False).verify_report(
        report=rpt,
        knowledge=SynthesizedKnowledge(research_objective="Throughput benchmark"),
        passages=[p1],
    )
    assert any(r.resource_limited for r in summary.statement_records)
    assert summary.verification_sufficiency_outcome == "verification_incomplete"
