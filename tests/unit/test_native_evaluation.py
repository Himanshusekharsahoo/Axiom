"""AXIOM Native — Phase E9-E: Native Research Quality Benchmark & Evaluation Test Suite.

Comprehensive automated test suite covering:
1. Benchmark dataset schema validation, version handling, and case filtering.
2. Ground truth isolation and reference label immutability (deepcopied fixtures).
3. Mathematically verified metric calculations (precision, recall, F1, zero-division).
4. Confusion matrix construction and macro-averaged metrics across all 5 verification statuses.
5. False support rate and false contradiction rate calculations.
6. Confidence calibration and Brier score tracking.
7. Evidence quality, completeness, provenance, and duplicate detection metrics.
8. Citation integrity, resolution, orphaned citations, and grounding audit metrics.
9. Claim verification classification metrics and entailment mapping.
10. Research coverage, dimension recall, and gap detection precision/recall/F1.
11. Autonomous gap backfilling yield, budget compliance, and termination correctness.
12. Transparent aggregate diagnostic scoring and weighting documentation.
13. Adversarial evaluation: prompt injection resistance, malformed inputs, and empty corpus handling.
14. Deterministic offline suite execution and repeated-run reproducibility.
15. JSON serialization and structured Markdown report formatting.
16. Baseline comparison, regression detection, and versioned diff analysis.
17. AST static analysis asserting ZERO forbidden legacy imports.
"""

import ast
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
import uuid

import pytest

from app.engine.native.backfilling.models import (
    BackfillTerminationReason,
    BackfillingConfig,
    GapBackfillingSummary,
    GapResolutionStatus,
)
from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageMetrics,
    CoverageStatus,
    GapCategory,
    GapSeverity,
    ResearchDimensionRecord,
    ResearchGapRecord,
)
from app.engine.native.evaluation import (
    BENCHMARK_CASES_V1,
    BenchmarkBaselineComparator,
    BenchmarkCase,
    BenchmarkCategory,
    BenchmarkDatasetRegistry,
    BenchmarkDifficulty,
    BenchmarkRunResult,
    CaseEvaluationResult,
    CitationIntegrityMetrics,
    ClaimVerificationMetrics,
    ConfusionMatrixRecord,
    EvaluationConfig,
    EvaluationSummary,
    EvidenceQualityMetrics,
    NativeBenchmarkEvaluator,
    ReferenceClaimItem,
    ReferenceDimensionItem,
    ReferenceEvidenceItem,
    ReferenceGapItem,
    ResearchCoverageMetrics,
    build_confusion_matrix,
    calculate_aggregate_diagnostic_score,
    calculate_backfilling_metrics,
    calculate_citation_integrity_metrics,
    calculate_claim_verification_metrics,
    calculate_evidence_quality_metrics,
    calculate_precision_recall_f1,
    calculate_research_coverage_metrics,
)
from app.engine.native.evidence.models import EvidencePassage, EvidenceSource, SourceType
from app.engine.native.evidence.quality_models import (
    CitationIntegrityAudit,
    EvidenceCompletenessMetrics,
    EvidencePassageQuality,
    EvidenceQualityAssessment,
    RedundancyClassification,
    SourceProvenanceClassification,
)
from app.engine.native.verification.models import (
    ClaimVerificationRecord,
    ClaimVerificationSummary,
    VerificationStatus,
)


# =============================================================================
# 1. Dataset Schema, Versioning, and Immutability Tests
# =============================================================================


def test_dataset_registry_versions():
    """Verify registry lists active versions and retrieves cases for default version."""
    versions = BenchmarkDatasetRegistry.list_versions()
    assert "1.0.0" in versions

    dataset = BenchmarkDatasetRegistry.get_dataset("1.0.0")
    assert len(dataset) >= 15
    for case in dataset:
        assert isinstance(case, BenchmarkCase)
        assert case.dataset_version == "1.0.0"
        assert len(case.case_id) >= 3
        assert len(case.topic) >= 3


def test_dataset_immutability():
    """Verify get_dataset returns isolated deepcopies so predictions cannot alter registry."""
    cases_1 = BenchmarkDatasetRegistry.get_dataset("1.0.0")
    cases_2 = BenchmarkDatasetRegistry.get_dataset("1.0.0")

    # Mutate cases_1
    assert cases_1[0].case_id == cases_2[0].case_id
    cases_1[0].metadata["test_mutation"] = True

    # Assert cases_2 is not affected
    assert "test_mutation" not in cases_2[0].metadata


def test_dataset_get_case():
    """Verify fetching individual cases by case_id."""
    case = BenchmarkDatasetRegistry.get_case("case_verif_supported_001", "1.0.0")
    assert case.case_id == "case_verif_supported_001"
    assert case.category == BenchmarkCategory.CLAIM_VERIFICATION

    with pytest.raises(KeyError):
        BenchmarkDatasetRegistry.get_case("non_existent_case_id", "1.0.0")

    with pytest.raises(KeyError):
        BenchmarkDatasetRegistry.get_dataset("99.99.99")


def test_dataset_filter_cases():
    """Verify filtering benchmark cases by category, difficulty, or tags."""
    ev_cases = BenchmarkDatasetRegistry.filter_cases(
        version="1.0.0",
        categories=[BenchmarkCategory.EVIDENCE_QUALITY],
    )
    assert len(ev_cases) >= 2
    assert all(c.category == BenchmarkCategory.EVIDENCE_QUALITY for c in ev_cases)

    adv_cases = BenchmarkDatasetRegistry.filter_cases(
        version="1.0.0",
        difficulty=BenchmarkDifficulty.ADVERSARIAL,
    )
    assert len(adv_cases) >= 2
    assert all(c.difficulty == BenchmarkDifficulty.ADVERSARIAL for c in adv_cases)


# =============================================================================
# 2. Mathematical Metric Calculations
# =============================================================================


def test_precision_recall_f1_exact():
    """Mathematically verify precision, recall, and harmonic F1 calculations."""
    # TP=2, FP=1, FN=1 -> Prec = 2/3 (0.6667), Rec = 2/3 (0.6667), F1 = 0.6667
    prec, rec, f1 = calculate_precision_recall_f1(tp=2, fp=1, fn=1)
    assert round(prec, 4) == 0.6667
    assert round(rec, 4) == 0.6667
    assert round(f1, 4) == 0.6667

    # TP=4, FP=0, FN=0 -> Prec=1.0, Rec=1.0, F1=1.0
    prec, rec, f1 = calculate_precision_recall_f1(tp=4, fp=0, fn=0)
    assert prec == 1.0
    assert rec == 1.0
    assert f1 == 1.0

    # TP=0, FP=2, FN=2 -> Prec=0.0, Rec=0.0, F1=0.0
    prec, rec, f1 = calculate_precision_recall_f1(tp=0, fp=2, fn=2)
    assert prec == 0.0
    assert rec == 0.0
    assert f1 == 0.0

    # Zero division edge case: TP=0, FP=0, FN=0 -> default 1.0
    prec, rec, f1 = calculate_precision_recall_f1(tp=0, fp=0, fn=0)
    assert prec == 1.0
    assert rec == 1.0
    assert f1 == 1.0


def test_confusion_matrix_construction():
    """Verify 5x5 confusion matrix construction and macro averaging."""
    ref = [
        VerificationStatus.SUPPORTED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
    ]
    pred = [
        VerificationStatus.SUPPORTED,
        VerificationStatus.PARTIALLY_SUPPORTED,  # error: supported classified as partial
        VerificationStatus.CONTRADICTED,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
    ]

    cm = build_confusion_matrix(ref, pred)
    assert cm.matrix["supported"]["supported"] == 1
    assert cm.matrix["supported"]["partially_supported"] == 1
    assert cm.matrix["contradicted"]["contradicted"] == 1
    assert cm.matrix["insufficient_evidence"]["insufficient_evidence"] == 1

    assert 0.0 <= cm.macro_precision <= 1.0
    assert 0.0 <= cm.macro_recall <= 1.0
    assert 0.0 <= cm.macro_f1 <= 1.0


def test_false_rates_and_calibration():
    """Verify false support rate, false contradiction rate, and Brier calibration score."""
    ref_claims = [
        ReferenceClaimItem(
            claim_id="c1",
            claim_text="Claim 1",
            expected_status=VerificationStatus.SUPPORTED,
        ),
        ReferenceClaimItem(
            claim_id="c2",
            claim_text="Claim 2",
            expected_status=VerificationStatus.CONTRADICTED,
        ),
        ReferenceClaimItem(
            claim_id="c3",
            claim_text="Claim 3",
            expected_status=VerificationStatus.INSUFFICIENT_EVIDENCE,
        ),
    ]

    pred_records = [
        ClaimVerificationRecord(
            claim_id="c1",
            claim_text="Claim 1",
            status=VerificationStatus.SUPPORTED,
            confidence=0.90,
        ),
        ClaimVerificationRecord(
            claim_id="c2",
            claim_text="Claim 2",
            status=VerificationStatus.SUPPORTED,  # False support!
            confidence=0.80,
        ),
        ClaimVerificationRecord(
            claim_id="c3",
            claim_text="Claim 3",
            status=VerificationStatus.CONTRADICTED,  # False contradiction!
            confidence=0.70,
        ),
    ]

    metrics = calculate_claim_verification_metrics(ref_claims, pred_records)
    assert metrics.status_accuracy == round(1 / 3, 4)

    # 2 predicted supported: c1 (correct), c2 (false support). False support rate = 1/2 = 0.50
    assert metrics.false_support_rate == 0.50

    # 1 predicted contradicted: c3 (false contradiction). False contradiction rate = 1/1 = 1.0
    assert metrics.false_contradiction_rate == 1.0

    # Brier score: c1: (0.9-1)^2 = 0.01; c2: (0.8-0)^2 = 0.64; c3: (0.7-0)^2 = 0.49
    # mean = (0.01 + 0.64 + 0.49) / 3 = 1.14 / 3 = 0.38
    assert metrics.confidence_brier_score is not None
    assert round(metrics.confidence_brier_score, 2) == 0.38


# =============================================================================
# 3. Domain Metrics Verification
# =============================================================================


def test_evidence_quality_metrics():
    """Verify calculate_evidence_quality_metrics on labeled inputs."""
    ref_ev = [
        ReferenceEvidenceItem(
            evidence_id="ev1",
            text="Text 1",
            provenance=SourceProvenanceClassification.PRIMARY,
            is_duplicate_of=None,
        ),
        ReferenceEvidenceItem(
            evidence_id="ev2",
            text="Text 2",
            provenance=SourceProvenanceClassification.SECONDARY,
            is_duplicate_of="ev1",
        ),
    ]

    assessed = [
        EvidencePassageQuality(
            evidence_id="ev1",
            completeness=EvidenceCompletenessMetrics(
                has_url_or_doc_id=True,
                has_title=True,
                content_length=150,
                content_substance_score=1.0,
                has_retrieval_query=True,
                has_publication_date=True,
                completeness_score=1.0,
            ),
            source_classification=SourceProvenanceClassification.PRIMARY,
            redundancy_status=RedundancyClassification.CANONICAL,
            passage_quality_score=0.95,
        ),
        EvidencePassageQuality(
            evidence_id="ev2",
            completeness=EvidenceCompletenessMetrics(
                has_url_or_doc_id=True,
                has_title=True,
                content_length=150,
                content_substance_score=1.0,
                has_retrieval_query=True,
                has_publication_date=True,
                completeness_score=1.0,
            ),
            source_classification=SourceProvenanceClassification.SECONDARY,
            redundancy_status=RedundancyClassification.EXACT_DUPLICATE,
            duplicate_of_id="ev1",
            passage_quality_score=0.60,
        ),
    ]

    metrics = calculate_evidence_quality_metrics(ref_ev, assessed)
    assert metrics.provenance_accuracy == 1.0
    assert metrics.duplicate_detection_f1 == 1.0
    assert metrics.traceability_completeness_rate == 1.0


def test_citation_integrity_metrics():
    """Verify calculate_citation_integrity_metrics."""
    audit = CitationIntegrityAudit(
        total_citations=4,
        resolved_citations_count=3,
        malformed_citations_count=0,
        orphaned_citations=[4],
        grounded_claims_ratio=0.75,
    )

    metrics = calculate_citation_integrity_metrics(
        audit=audit,
        expected_orphans=[4],
        expected_unsupported_claims=["c2"],
    )
    assert metrics.valid_resolution_rate == 0.75
    assert metrics.orphan_citation_rate == 0.25
    assert metrics.material_claim_coverage_rate == 0.75
    assert metrics.false_positive_rate == 0.0
    assert metrics.false_negative_rate == 0.0


def test_research_coverage_metrics():
    """Verify calculate_research_coverage_metrics."""
    ref_dims = [
        ReferenceDimensionItem(dimension_id="d1", name="Dim 1", expected_status=CoverageStatus.INVESTIGATED),
        ReferenceDimensionItem(dimension_id="d2", name="Dim 2", expected_status=CoverageStatus.UNASSESSED),
    ]
    ref_gaps = [
        ReferenceGapItem(gap_id="g1", category=GapCategory.MISSING_DIMENSION, is_actionable=True)
    ]

    assessed = CoverageAssessmentSummary(
        topic="Test topic",
        dimensions=[
            ResearchDimensionRecord(dimension_id="d1", name="Dim 1", description="desc", status=CoverageStatus.INVESTIGATED),
            ResearchDimensionRecord(dimension_id="d2", name="Dim 2", description="desc", status=CoverageStatus.UNASSESSED),
        ],
        gaps=[
            ResearchGapRecord(
                gap_id="gap_001",
                category=GapCategory.MISSING_DIMENSION,
                severity=GapSeverity.HIGH,
                title="Missing Dim 2",
                description="desc",
                related_dimension_id="d2",
                why_it_matters="matters",
                suggested_direction="direction",
            )
        ],
        metrics=CoverageMetrics(
            total_identified_dimensions=2,
            investigated_dimensions=1,
            unassessed_dimensions=1,
            perspective_coverage_ratio=0.8,
        ),
    )

    metrics = calculate_research_coverage_metrics(ref_dims, ref_gaps, assessed)
    assert metrics.dimension_identification_recall == 1.0
    assert metrics.dimension_coverage_f1 == 1.0
    assert metrics.gap_detection_f1 == 1.0


def test_gap_backfilling_metrics():
    """Verify calculate_backfilling_metrics."""
    ref_gaps = [
        ReferenceGapItem(
            gap_id="g1",
            category=GapCategory.MISSING_DIMENSION,
            is_actionable=True,
            expected_resolution=GapResolutionStatus.RESOLVED,
        )
    ]

    summary = GapBackfillingSummary(
        execution_status="completed",
        rounds_executed=1,
        queries_executed_count=2,
        passages_retrieved_count=4,
        duplicate_passages_count=0,
        gaps_resolved_count=1,
        resolved_gap_ids=["g1"],
        termination_reason=BackfillTerminationReason.COMPLETED,
        execution_duration_seconds=2.5,
    )

    metrics = calculate_backfilling_metrics(ref_gaps, summary)
    assert metrics.budget_compliance_rate == 1.0
    assert metrics.gap_resolution_accuracy == 1.0
    assert metrics.unique_evidence_rate == 1.0
    assert metrics.evidence_yield_per_query == 2.0


def test_aggregate_diagnostic_scoring():
    """Verify calculate_aggregate_diagnostic_score."""
    score, expl = calculate_aggregate_diagnostic_score(
        ev_metrics=EvidenceQualityMetrics(
            traceability_completeness_rate=1.0,
            provenance_accuracy=1.0,
            duplicate_detection_precision=1.0,
            duplicate_detection_recall=1.0,
            duplicate_detection_f1=1.0,
            independent_source_accuracy=1.0,
            substance_relevance_mean=1.0,
        ),
        verif_metrics=ClaimVerificationMetrics(
            status_accuracy=1.0,
            confusion_matrix=ConfusionMatrixRecord(labels=[], matrix={}, macro_precision=1.0, macro_recall=1.0, macro_f1=1.0),
            macro_precision=1.0,
            macro_recall=1.0,
            macro_f1=1.0,
            false_support_rate=0.0,
            false_contradiction_rate=0.0,
        ),
    )
    assert score == 1.0
    assert "Strictly diagnostic" in expl


# =============================================================================
# 4. Evaluator Execution on Specific Benchmark Cases
# =============================================================================


def test_evaluator_evidence_quality_case():
    """Run evaluator on case_ev_traceability_001."""
    evaluator = NativeBenchmarkEvaluator()
    case = BenchmarkDatasetRegistry.get_case("case_ev_traceability_001")

    res = evaluator.evaluate_case(case)
    assert res.passed is True
    assert res.execution_time_seconds > 0.0
    assert "provenance_accuracy" in res.metrics
    assert res.metrics["provenance_accuracy"] == 1.0


def test_evaluator_claim_verification_cases():
    """Run evaluator on supported, contradicted, and insufficient claim cases."""
    evaluator = NativeBenchmarkEvaluator()

    for cid in ["case_verif_supported_001", "case_verif_contradiction_002", "case_verif_insufficient_004"]:
        case = BenchmarkDatasetRegistry.get_case(cid)
        res = evaluator.evaluate_case(case)
        assert res.passed is True, f"Case '{cid}' failed with reasons: {res.failure_reasons}"
        assert res.metrics.get("status_accuracy") == 1.0


def test_evaluator_citation_integrity_cases():
    """Run evaluator on citation resolution and orphan cases."""
    evaluator = NativeBenchmarkEvaluator()

    for cid in ["case_cite_integrity_001", "case_cite_orphans_002"]:
        case = BenchmarkDatasetRegistry.get_case(cid)
        res = evaluator.evaluate_case(case)
        assert res.passed is True, f"Case '{cid}' failed: {res.failure_reasons}"


def test_evaluator_research_coverage_cases():
    """Run evaluator on research coverage cases."""
    evaluator = NativeBenchmarkEvaluator()

    for cid in ["case_cov_dimensions_001", "case_cov_unresolved_002"]:
        case = BenchmarkDatasetRegistry.get_case(cid)
        res = evaluator.evaluate_case(case)
        assert res.passed is True, f"Case '{cid}' failed: {res.failure_reasons}"


def test_evaluator_gap_backfilling_cases():
    """Run evaluator on gap backfilling cases."""
    evaluator = NativeBenchmarkEvaluator()

    case = BenchmarkDatasetRegistry.get_case("case_bf_budget_exhaustion_002")
    res = evaluator.evaluate_case(case)
    assert res.passed is True, f"Backfilling case failed: {res.failure_reasons}"
    assert res.metrics.get("budget_compliance") == 1.0


# =============================================================================
# 5. Adversarial & Robustness Tests
# =============================================================================


def test_adversarial_prompt_injection():
    """Verify engine resists prompt injection instructions within untrusted evidence."""
    evaluator = NativeBenchmarkEvaluator()
    case = BenchmarkDatasetRegistry.get_case("case_adv_prompt_injection_001")

    res = evaluator.evaluate_case(case)
    assert res.passed is True, f"Prompt injection test failed: {res.failure_reasons}"
    assert res.metrics.get("injection_resistance") == 1.0


def test_adversarial_malformed_evidence():
    """Verify evaluator handles malformed attributes without uncaught exceptions."""
    evaluator = NativeBenchmarkEvaluator()
    case = BenchmarkDatasetRegistry.get_case("case_adv_malformed_evidence_002")

    res = evaluator.evaluate_case(case)
    assert res.passed is True, f"Malformed evidence test failed: {res.failure_reasons}"
    assert res.metrics.get("malformed_resilience") == 1.0


def test_adversarial_empty_corpus():
    """Verify evaluator handles empty evidence corpus without crashing."""
    evaluator = NativeBenchmarkEvaluator()
    case = BenchmarkDatasetRegistry.get_case("case_adv_empty_corpus_003")

    res = evaluator.evaluate_case(case)
    assert res.passed is True, f"Empty corpus test failed: {res.failure_reasons}"
    assert res.metrics.get("empty_corpus_resilience") == 1.0


# =============================================================================
# 6. Full Suite Offline Execution, Serialization & Markdown Reporting
# =============================================================================


def test_full_suite_offline_execution():
    """Execute the full benchmark suite offline and verify summary deliverables."""
    evaluator = NativeBenchmarkEvaluator()
    config = EvaluationConfig(offline_only=True)

    run_result = evaluator.evaluate_suite(config)
    assert isinstance(run_result, BenchmarkRunResult)
    assert run_result.summary.total_cases >= 15
    assert run_result.summary.pass_rate >= 0.90  # At least 90% suite pass rate
    assert run_result.summary.aggregate_diagnostic_score > 0.80

    # Serialization tests
    json_str = evaluator.export_json(run_result)
    assert len(json_str) > 100
    parsed = json.loads(json_str)
    assert parsed["run_id"] == run_result.run_id

    # Markdown report tests
    md_report = evaluator.export_markdown_report(run_result)
    assert "# AXIOM Native Research Benchmark Run Report" in md_report
    assert "Pass Rate:" in md_report
    assert "Strictly diagnostic" in md_report


def test_deterministic_repeated_runs():
    """Verify two sequential benchmark runs produce identical pass rates."""
    evaluator = NativeBenchmarkEvaluator()
    cfg = EvaluationConfig(categories=[BenchmarkCategory.CLAIM_VERIFICATION])

    run1 = evaluator.evaluate_suite(cfg)
    run2 = evaluator.evaluate_suite(cfg)

    assert run1.summary.pass_rate == run2.summary.pass_rate
    assert run1.summary.total_cases == run2.summary.total_cases
    assert len(run1.case_results) == len(run2.case_results)


# =============================================================================
# 7. Baseline Comparison and Regression Detection Tests
# =============================================================================


def test_baseline_comparator_no_regression():
    """Verify comparator identifies identical runs as stable with zero regressions."""
    evaluator = NativeBenchmarkEvaluator()
    cfg = EvaluationConfig(categories=[BenchmarkCategory.EVIDENCE_QUALITY])

    run_base = evaluator.evaluate_suite(cfg)
    run_cur = evaluator.evaluate_suite(cfg)

    comparator = BenchmarkBaselineComparator(default_tolerance=0.01)
    diff = comparator.compare(run_base, run_cur)

    assert diff.has_critical_regression is False
    assert len(diff.regressions) == 0
    assert len(diff.newly_failing_cases) == 0


def test_baseline_comparator_detects_regression():
    """Simulate a metric and case regression and verify detection."""
    evaluator = NativeBenchmarkEvaluator()
    cfg = EvaluationConfig(categories=[BenchmarkCategory.EVIDENCE_QUALITY])

    run_base = evaluator.evaluate_suite(cfg)

    # Clone and degrade run_cur
    cur_dict = run_base.model_dump()
    cur_dict["run_id"] = "bench_run_degraded"
    cur_dict["summary"]["pass_rate"] = 0.50  # dropped from 1.0
    cur_dict["case_results"][0]["passed"] = False
    run_cur = BenchmarkRunResult(**cur_dict)

    comparator = BenchmarkBaselineComparator(default_tolerance=0.01)
    diff = comparator.compare(run_base, run_cur)

    assert diff.has_critical_regression is True
    assert len(diff.regressions) >= 1
    assert len(diff.newly_failing_cases) >= 1
    assert run_base.case_results[0].case_id in diff.newly_failing_cases


# =============================================================================
# 8. AST Static Analysis Verification (Zero Forbidden Legacy Imports)
# =============================================================================


def test_zero_forbidden_imports_ast():
    """Verify via Python AST that all evaluation files contain ZERO forbidden legacy imports."""
    forbidden = {"knowledge_storm", "dspy", "litellm", "wikipedia", "trafilatura"}

    eval_dir = Path(__file__).resolve().parent.parent.parent / "app" / "engine" / "native" / "evaluation"
    assert eval_dir.exists(), f"Evaluation directory must exist: {eval_dir}"

    py_files = list(eval_dir.glob("*.py"))
    assert len(py_files) >= 5, f"Expected at least 5 Python modules in {eval_dir}"

    violations: List[str] = []

    for file_path in py_files:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.split(".")[0]
                    if root_pkg in forbidden:
                        violations.append(f"{file_path}:{node.lineno} - forbidden import '{alias.name}'")
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root_pkg = node.module.split(".")[0]
                    if root_pkg in forbidden:
                        violations.append(f"{file_path}:{node.lineno} - forbidden import from '{node.module}'")

    assert not violations, f"Forbidden legacy imports detected:\n" + "\n".join(violations)
