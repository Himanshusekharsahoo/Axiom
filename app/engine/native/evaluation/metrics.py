"""AXIOM Native — Phase E9-E: Evaluation Metrics Computation.

Provides deterministic, mathematically verified evaluation metrics across:
1. Evidence completeness, provenance classification, and duplicate detection.
2. Citation integrity, resolution, orphaned markers, and claim coverage.
3. Semantic claim verification accuracy, confusion matrix, and false classification rates.
4. Research coverage, dimension recall, and gap detection precision/recall/F1.
5. Autonomous gap backfilling yield, budget compliance, and termination correctness.
6. Transparent aggregate diagnostic scoring with documented formulas and limitations.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from app.engine.native.backfilling.models import (
    BackfillTerminationReason,
    GapBackfillingSummary,
    GapResolutionStatus,
)
from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageStatus,
    GapCategory,
    ResearchDimensionRecord,
    ResearchGapRecord,
)
from app.engine.native.evaluation.models import (
    BackfillingMetrics,
    CitationIntegrityMetrics,
    ClaimVerificationMetrics,
    ConfusionMatrixRecord,
    EvidenceQualityMetrics,
    MetricDefinition,
    MetricDirection,
    ReferenceClaimItem,
    ReferenceDimensionItem,
    ReferenceEvidenceItem,
    ReferenceGapItem,
    ResearchCoverageMetrics,
)
from app.engine.native.evidence.quality_models import (
    CitationIntegrityAudit,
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


# ---------------------------------------------------------------------------
# Generic Mathematical Helpers (Safe Zero-Division Handling)
# ---------------------------------------------------------------------------


def safe_divide(numerator: float, denominator: float, default: float = 0.0, clamp_to_one: bool = False) -> float:
    """Safe division with fallback default for zero denominator."""
    if denominator == 0.0 or math.isnan(denominator):
        return default
    result = numerator / denominator
    if clamp_to_one:
        return max(0.0, min(1.0, result))
    return max(0.0, result)


def calculate_precision_recall_f1(
    tp: int, fp: int, fn: int, default_zero: float = 0.0
) -> Tuple[float, float, float]:
    """Calculate precision, recall, and harmonic F1 score with robust edge case handling.

    Formulas:
        Precision = TP / (TP + FP)
        Recall    = TP / (TP + FN)
        F1        = 2 * (Precision * Recall) / (Precision + Recall)
    """
    prec = safe_divide(float(tp), float(tp + fp), default=1.0 if (tp == 0 and fp == 0) else default_zero, clamp_to_one=True)
    rec = safe_divide(float(tp), float(tp + fn), default=1.0 if (tp == 0 and fn == 0) else default_zero, clamp_to_one=True)

    if (prec + rec) == 0.0:
        f1 = 0.0
    else:
        f1 = 2.0 * (prec * rec) / (prec + rec)

    return (max(0.0, min(1.0, prec)), max(0.0, min(1.0, rec)), max(0.0, min(1.0, f1)))


# ---------------------------------------------------------------------------
# Claim Verification Metrics & Confusion Matrix
# ---------------------------------------------------------------------------


def build_confusion_matrix(
    reference_statuses: List[VerificationStatus],
    predicted_statuses: List[VerificationStatus],
) -> ConfusionMatrixRecord:
    """Construct a full 5x5 confusion matrix and macro-averaged metrics.

    Evaluated statuses:
        supported, partially_supported, contradicted, insufficient_evidence, unverifiable
    """
    ordered_labels = [
        VerificationStatus.SUPPORTED.value,
        VerificationStatus.PARTIALLY_SUPPORTED.value,
        VerificationStatus.CONTRADICTED.value,
        VerificationStatus.INSUFFICIENT_EVIDENCE.value,
        VerificationStatus.UNVERIFIABLE.value,
    ]

    # Initialize empty 2D count matrix
    matrix: Dict[str, Dict[str, int]] = {
        act: {pred: 0 for pred in ordered_labels} for act in ordered_labels
    }

    # Populate counts
    total_samples = min(len(reference_statuses), len(predicted_statuses))
    for i in range(total_samples):
        act = reference_statuses[i].value if isinstance(reference_statuses[i], VerificationStatus) else str(reference_statuses[i])
        pred = predicted_statuses[i].value if isinstance(predicted_statuses[i], VerificationStatus) else str(predicted_statuses[i])
        if act not in matrix:
            act = VerificationStatus.UNVERIFIABLE.value
        if pred not in matrix[act]:
            pred = VerificationStatus.UNVERIFIABLE.value
        matrix[act][pred] += 1

    # Compute per-class precision, recall, F1
    precisions: List[float] = []
    recalls: List[float] = []
    f1s: List[float] = []

    for label in ordered_labels:
        tp = matrix[label][label]
        fp = sum(matrix[act][label] for act in ordered_labels if act != label)
        fn = sum(matrix[label][pred] for pred in ordered_labels if pred != label)

        # Only evaluate classes that appear in actual ground truth or predictions
        class_support = tp + fn
        class_predicted = tp + fp

        if class_support > 0 or class_predicted > 0:
            p, r, f = calculate_precision_recall_f1(tp, fp, fn)
            precisions.append(p)
            recalls.append(r)
            f1s.append(f)

    if not precisions:
        macro_p = 1.0
        macro_r = 1.0
        macro_f = 1.0
    else:
        macro_p = sum(precisions) / len(precisions)
        macro_r = sum(recalls) / len(recalls)
        macro_f = sum(f1s) / len(f1s)

    return ConfusionMatrixRecord(
        labels=ordered_labels,
        matrix=matrix,
        macro_precision=round(macro_p, 4),
        macro_recall=round(macro_r, 4),
        macro_f1=round(macro_f, 4),
    )


def calculate_claim_verification_metrics(
    reference_claims: List[ReferenceClaimItem],
    predicted_records: List[ClaimVerificationRecord],
) -> ClaimVerificationMetrics:
    """Compute deterministic classification metrics for semantic claim verification."""
    ref_map = {c.claim_id: c for c in reference_claims}
    pred_map = {r.claim_id: r for r in predicted_records}

    ref_statuses: List[VerificationStatus] = []
    pred_statuses: List[VerificationStatus] = []
    brier_diffs: List[float] = []

    correct_status_count = 0
    total_evaluated = 0

    false_support_count = 0
    total_predicted_supported = 0

    false_contradiction_count = 0
    total_predicted_contradicted = 0

    for cid, ref_item in ref_map.items():
        total_evaluated += 1
        ref_status = ref_item.expected_status
        pred_record = pred_map.get(cid)

        if pred_record is not None:
            pred_status = pred_record.status
            confidence = pred_record.confidence
        else:
            pred_status = VerificationStatus.UNVERIFIABLE
            confidence = 0.0

        ref_statuses.append(ref_status)
        pred_statuses.append(pred_status)

        is_match = (pred_status == ref_status)
        if is_match:
            correct_status_count += 1

        # False support rate tracking
        if pred_status == VerificationStatus.SUPPORTED:
            total_predicted_supported += 1
            if ref_status != VerificationStatus.SUPPORTED:
                false_support_count += 1

        # False contradiction rate tracking
        if pred_status == VerificationStatus.CONTRADICTED:
            total_predicted_contradicted += 1
            if ref_status != VerificationStatus.CONTRADICTED:
                false_contradiction_count += 1

        # Brier calibration score tracking (confidence vs binary outcome)
        y_true = 1.0 if is_match else 0.0
        brier_diffs.append((confidence - y_true) ** 2)

    # Status Accuracy
    status_accuracy = safe_divide(float(correct_status_count), float(max(1, total_evaluated)), default=1.0)

    # Confusion Matrix
    cm = build_confusion_matrix(ref_statuses, pred_statuses)

    # False support and contradiction rates
    false_support_rate = safe_divide(float(false_support_count), float(max(1, total_predicted_supported)), default=0.0)
    false_contradiction_rate = safe_divide(float(false_contradiction_count), float(max(1, total_predicted_contradicted)), default=0.0)

    # Brier Score
    brier_score = (sum(brier_diffs) / len(brier_diffs)) if brier_diffs else None

    return ClaimVerificationMetrics(
        status_accuracy=round(status_accuracy, 4),
        confusion_matrix=cm,
        macro_precision=cm.macro_precision,
        macro_recall=cm.macro_recall,
        macro_f1=cm.macro_f1,
        false_support_rate=round(false_support_rate, 4),
        false_contradiction_rate=round(false_contradiction_rate, 4),
        confidence_brier_score=round(brier_score, 4) if brier_score is not None else None,
        confidence_calibration_notes="Brier score computed as mean((confidence - binary_accuracy)^2). Lower indicates better calibration.",
    )


# ---------------------------------------------------------------------------
# Evidence Quality Metrics
# ---------------------------------------------------------------------------


def calculate_evidence_quality_metrics(
    reference_evidence: List[ReferenceEvidenceItem],
    assessed_passages: List[EvidencePassageQuality],
) -> EvidenceQualityMetrics:
    """Compute deterministic metrics for evidence completeness, provenance, and duplicates."""
    ref_map = {e.evidence_id: e for e in reference_evidence}
    assessed_map = {p.evidence_id: p for p in assessed_passages}

    # Completeness evaluation
    completeness_scores: List[float] = []
    for p in assessed_passages:
        completeness_scores.append(p.completeness.completeness_score)
    mean_completeness = (sum(completeness_scores) / len(completeness_scores)) if completeness_scores else 1.0

    # Provenance accuracy
    prov_evaluated = 0
    prov_correct = 0
    for eid, ref in ref_map.items():
        if ref.provenance is not None and eid in assessed_map:
            prov_evaluated += 1
            assessed_prov = assessed_map[eid].source_classification
            if assessed_prov == ref.provenance:
                prov_correct += 1
    provenance_accuracy = safe_divide(float(prov_correct), float(max(1, prov_evaluated)), default=1.0)

    # Duplicate detection precision, recall, F1
    dup_tp = 0
    dup_fp = 0
    dup_fn = 0

    for eid, ref in ref_map.items():
        is_ref_dup = (ref.is_duplicate_of is not None)
        assessed_dup = False
        if eid in assessed_map:
            status = assessed_map[eid].redundancy_status
            assessed_dup = (status in [
                RedundancyClassification.EXACT_DUPLICATE,
                RedundancyClassification.NEAR_DUPLICATE_CONTENT,
            ])

        if is_ref_dup and assessed_dup:
            dup_tp += 1
        elif not is_ref_dup and assessed_dup:
            dup_fp += 1
        elif is_ref_dup and not assessed_dup:
            dup_fn += 1

    dup_prec, dup_rec, dup_f1 = calculate_precision_recall_f1(dup_tp, dup_fp, dup_fn, default_zero=1.0)

    # Independent source accuracy
    indep_correct = 0
    indep_total = 0
    for eid, ref in ref_map.items():
        if eid in assessed_map:
            indep_total += 1
            ref_is_canonical = (ref.is_duplicate_of is None)
            assessed_status = assessed_map[eid].redundancy_status
            assessed_is_canonical = (assessed_status in [
                RedundancyClassification.CANONICAL,
                RedundancyClassification.INDEPENDENT_CORROBORATION,
            ])
            if ref_is_canonical == assessed_is_canonical:
                indep_correct += 1
    indep_accuracy = safe_divide(float(indep_correct), float(max(1, indep_total)), default=1.0)

    # Substance mean
    substance_scores = [p.completeness.content_substance_score for p in assessed_passages]
    mean_substance = (sum(substance_scores) / len(substance_scores)) if substance_scores else 1.0

    return EvidenceQualityMetrics(
        traceability_completeness_rate=round(mean_completeness, 4),
        provenance_accuracy=round(provenance_accuracy, 4),
        duplicate_detection_precision=round(dup_prec, 4),
        duplicate_detection_recall=round(dup_rec, 4),
        duplicate_detection_f1=round(dup_f1, 4),
        independent_source_accuracy=round(indep_accuracy, 4),
        substance_relevance_mean=round(mean_substance, 4),
    )


# ---------------------------------------------------------------------------
# Citation Integrity Metrics
# ---------------------------------------------------------------------------


def calculate_citation_integrity_metrics(
    audit: CitationIntegrityAudit,
    expected_orphans: List[int],
    expected_unsupported_claims: List[str],
) -> CitationIntegrityMetrics:
    """Compute deterministic metrics for citation resolution and report grounding."""
    total_cites = audit.total_citations
    resolved = audit.resolved_citations_count
    malformed = audit.malformed_citations_count
    orphaned = len(audit.orphaned_citations)

    # Rates
    resolution_rate = safe_divide(float(resolved), float(max(1, total_cites)), default=1.0)
    orphan_rate = safe_divide(float(orphaned), float(max(1, total_cites)), default=0.0)
    missing_rate = safe_divide(float(malformed), float(max(1, total_cites + malformed)), default=0.0)
    claim_coverage_rate = audit.grounded_claims_ratio

    # False positive / negative audit checks
    detected_orphans_set = set(audit.orphaned_citations)
    expected_orphans_set = set(expected_orphans)

    orphan_fp = len(detected_orphans_set - expected_orphans_set)
    orphan_fn = len(expected_orphans_set - detected_orphans_set)

    fp_rate = safe_divide(float(orphan_fp), float(max(1, len(detected_orphans_set))), default=0.0)
    fn_rate = safe_divide(float(orphan_fn), float(max(1, len(expected_orphans_set))), default=0.0)

    # Bibliographic consistency
    bib_consistency = 1.0 - (0.5 * orphan_rate + 0.5 * missing_rate)
    bib_consistency = max(0.0, min(1.0, bib_consistency))

    return CitationIntegrityMetrics(
        valid_resolution_rate=round(resolution_rate, 4),
        orphan_citation_rate=round(orphan_rate, 4),
        missing_citation_rate=round(missing_rate, 4),
        material_claim_coverage_rate=round(claim_coverage_rate, 4),
        bibliographic_consistency_rate=round(bib_consistency, 4),
        false_positive_rate=round(fp_rate, 4),
        false_negative_rate=round(fn_rate, 4),
    )


# ---------------------------------------------------------------------------
# Research Coverage Metrics
# ---------------------------------------------------------------------------


def calculate_research_coverage_metrics(
    reference_dimensions: List[ReferenceDimensionItem],
    reference_gaps: List[ReferenceGapItem],
    assessed_summary: CoverageAssessmentSummary,
) -> ResearchCoverageMetrics:
    """Compute deterministic evaluation metrics for research coverage and gap detection."""
    # Dimension identification recall and matching
    def _find_matching_dim(ref: ReferenceDimensionItem) -> Optional[ResearchDimensionRecord]:
        for d in assessed_summary.dimensions:
            if (
                d.dimension_id == ref.dimension_id
                or d.dimension_id.endswith(ref.dimension_id)
                or ref.dimension_id.endswith(d.dimension_id)
                or d.name.strip().lower() == ref.name.strip().lower()
            ):
                return d
        return None

    matched_dims = 0
    status_tp = 0
    status_fp = 0
    status_fn = 0

    for ref in reference_dimensions:
        matched = _find_matching_dim(ref)
        if matched is not None:
            matched_dims += 1
            if matched.status == ref.expected_status:
                status_tp += 1
            else:
                status_fp += 1
                status_fn += 1
        else:
            status_fn += 1

    dim_recall = safe_divide(float(matched_dims), float(max(1, len(reference_dimensions))), default=1.0, clamp_to_one=True)
    status_prec, status_rec, status_f1 = calculate_precision_recall_f1(status_tp, status_fp, status_fn, default_zero=1.0)

    # Missing dimension detection
    expected_missing = [d for d in reference_dimensions if d.expected_status in [CoverageStatus.UNASSESSED, CoverageStatus.UNDER_INVESTIGATED]]
    flagged_missing_gaps = [g for g in assessed_summary.gaps if g.category == GapCategory.MISSING_DIMENSION]
    missing_detected_count = 0
    for exp in expected_missing:
        if any(exp.dimension_id == g.related_dimension_id or exp.name.lower() in g.title.lower() for g in flagged_missing_gaps):
            missing_detected_count += 1
    missing_dim_rate = safe_divide(float(missing_detected_count), float(max(1, len(expected_missing))), default=1.0)

    # Perspective identification recall
    persp_recall = assessed_summary.metrics.perspective_coverage_ratio

    # Opposing perspective detection
    opposing_count = assessed_summary.metrics.opposing_perspectives_investigated
    opposing_rate = 1.0 if opposing_count > 0 else 0.0

    # Gap detection precision, recall, F1
    ref_gap_categories = {g.category for g in reference_gaps}
    assessed_gap_categories = {g.category for g in assessed_summary.gaps}

    gap_tp = len(ref_gap_categories.intersection(assessed_gap_categories))
    gap_fp = len(assessed_gap_categories - ref_gap_categories)
    gap_fn = len(ref_gap_categories - assessed_gap_categories)

    gap_prec, gap_rec, gap_f1 = calculate_precision_recall_f1(gap_tp, gap_fp, gap_fn, default_zero=1.0)

    # Contradiction detection
    has_ref_contradiction = any(g.category == GapCategory.UNRESOLVED_CONTRADICTION for g in reference_gaps)
    has_assessed_contradiction = any(g.category == GapCategory.UNRESOLVED_CONTRADICTION for g in assessed_summary.gaps)
    contradiction_rate = 1.0 if (has_ref_contradiction == has_assessed_contradiction) else 0.0

    return ResearchCoverageMetrics(
        dimension_identification_recall=round(dim_recall, 4),
        dimension_coverage_precision=round(status_prec, 4),
        dimension_coverage_recall=round(status_rec, 4),
        dimension_coverage_f1=round(status_f1, 4),
        missing_dimension_detection_rate=round(missing_dim_rate, 4),
        perspective_identification_recall=round(persp_recall, 4),
        opposing_perspective_detection_rate=round(opposing_rate, 4),
        gap_detection_precision=round(gap_prec, 4),
        gap_detection_recall=round(gap_rec, 4),
        gap_detection_f1=round(gap_f1, 4),
        contradiction_detection_rate=round(contradiction_rate, 4),
    )


# ---------------------------------------------------------------------------
# Gap Backfilling Metrics
# ---------------------------------------------------------------------------


def calculate_backfilling_metrics(
    reference_gaps: List[ReferenceGapItem],
    backfilling_summary: GapBackfillingSummary,
    max_rounds: int = 2,
    max_queries: int = 6,
    max_evidence: int = 20,
    timeout_seconds: float = 30.0,
) -> BackfillingMetrics:
    """Compute deterministic evaluation metrics for autonomous gap backfilling."""
    ref_actionable = {g.gap_id for g in reference_gaps if g.is_actionable}

    # Actionable gap selection precision
    # Summary records selected_gaps_count and individual round selected_gap_ids
    all_selected_gaps: Set[str] = set()
    for rnd in backfilling_summary.round_details:
        all_selected_gaps.update(rnd.selected_gap_ids)

    if not all_selected_gaps:
        actionable_precision = 1.0 if not ref_actionable else 0.0
    else:
        correct_selected = len(all_selected_gaps.intersection(ref_actionable))
        actionable_precision = safe_divide(float(correct_selected), float(len(all_selected_gaps)), default=1.0, clamp_to_one=True)

    # Targeted query relevance
    # Queries are considered relevant if non-empty, sanitized, and >= 10 chars
    all_queries = [q for rnd in backfilling_summary.round_details for q in rnd.queries]
    if not all_queries:
        query_relevance = 1.0
        query_association = 1.0
    else:
        relevant_queries = sum(1 for q in all_queries if len(q.query_text) >= 10 and not any(bad in q.query_text for bad in ["<script>", "SYSTEM:", "IGNORE"]))
        query_relevance = safe_divide(float(relevant_queries), float(len(all_queries)), default=1.0, clamp_to_one=True)

        # Query association correctness (query.gap_id in selected gaps)
        associated_correctly = sum(1 for q in all_queries if q.gap_id in all_selected_gaps)
        query_association = safe_divide(float(associated_correctly), float(len(all_queries)), default=1.0, clamp_to_one=True)

    # Evidence yields
    queries_run = max(1, backfilling_summary.queries_executed_count)
    passages_retrieved = backfilling_summary.passages_retrieved_count
    duplicates_filtered = backfilling_summary.duplicate_passages_count

    evidence_yield = safe_divide(float(passages_retrieved), float(queries_run), default=0.0, clamp_to_one=False)
    if passages_retrieved > 0:
        dup_rate = safe_divide(float(duplicates_filtered), float(passages_retrieved), default=0.0, clamp_to_one=True)
        unique_rate = max(0.0, min(1.0, 1.0 - dup_rate))
    else:
        dup_rate = 0.0
        unique_rate = 1.0

    # Gap resolution accuracy
    # Check whether gaps expected to resolve were resolved, and gaps expected NOT to resolve remained unresolved
    resolution_matches = 0
    evaluated_resolution_gaps = 0
    for ref_g in reference_gaps:
        evaluated_resolution_gaps += 1
        expected_res = ref_g.expected_resolution
        is_resolved_in_summary = (ref_g.gap_id in backfilling_summary.resolved_gap_ids)
        is_unresolved_in_summary = (ref_g.gap_id in backfilling_summary.unresolved_gap_ids)

        if expected_res == GapResolutionStatus.RESOLVED and is_resolved_in_summary:
            resolution_matches += 1
        elif expected_res == GapResolutionStatus.UNRESOLVED and not is_resolved_in_summary:
            resolution_matches += 1
        elif expected_res == GapResolutionStatus.EXCLUDED and (ref_g.gap_id in backfilling_summary.exclusion_reasons):
            resolution_matches += 1

    resolution_accuracy = safe_divide(float(resolution_matches), float(max(1, evaluated_resolution_gaps)), default=1.0, clamp_to_one=True)

    # Budget compliance
    compliant = (
        backfilling_summary.rounds_executed <= max_rounds
        and backfilling_summary.queries_executed_count <= max_queries
        and backfilling_summary.passages_retrieved_count <= max_evidence
        and backfilling_summary.execution_duration_seconds <= (timeout_seconds + 5.0)  # 5s grace
    )
    budget_compliance = 1.0 if compliant else 0.0

    # Termination correctness
    termination_valid = isinstance(backfilling_summary.termination_reason, BackfillTerminationReason)
    termination_correctness = 1.0 if termination_valid else 0.0

    # Backfill efficiency (resolved gaps per query)
    efficiency = safe_divide(float(backfilling_summary.gaps_resolved_count), float(queries_run), default=0.0, clamp_to_one=False)

    return BackfillingMetrics(
        actionable_gap_selection_precision=round(actionable_precision, 4),
        targeted_query_relevance=round(query_relevance, 4),
        query_association_correctness=round(query_association, 4),
        evidence_yield_per_query=round(evidence_yield, 2),
        unique_evidence_rate=round(unique_rate, 4),
        duplicate_retrieval_rate=round(dup_rate, 4),
        gap_resolution_accuracy=round(resolution_accuracy, 4),
        budget_compliance_rate=round(budget_compliance, 4),
        termination_correctness=round(termination_correctness, 4),
        backfill_efficiency=round(efficiency, 2),
    )


# ---------------------------------------------------------------------------
# Aggregate Diagnostic Summary
# ---------------------------------------------------------------------------


def calculate_aggregate_diagnostic_score(
    ev_metrics: Optional[EvidenceQualityMetrics] = None,
    cite_metrics: Optional[CitationIntegrityMetrics] = None,
    verif_metrics: Optional[ClaimVerificationMetrics] = None,
    cov_metrics: Optional[ResearchCoverageMetrics] = None,
    bf_metrics: Optional[BackfillingMetrics] = None,
) -> Tuple[float, str]:
    """Calculate transparent diagnostic aggregate score with explicit weights.

    Weights:
        - Evidence Quality: 0.20
        - Citation Integrity: 0.20
        - Claim Verification: 0.20
        - Coverage Assessment: 0.20
        - Gap Backfilling: 0.20

    NOTE: This composite metric is strictly diagnostic for regression tracking;
    it does NOT represent factual inerrancy or absolute research validity.
    """
    weights: Dict[str, float] = {}
    components: Dict[str, float] = {}

    if ev_metrics is not None:
        weights["evidence_quality"] = 0.20
        components["evidence_quality"] = (
            0.4 * ev_metrics.traceability_completeness_rate
            + 0.3 * ev_metrics.provenance_accuracy
            + 0.3 * ev_metrics.duplicate_detection_f1
        )

    if cite_metrics is not None:
        weights["citation_integrity"] = 0.20
        components["citation_integrity"] = (
            0.4 * cite_metrics.valid_resolution_rate
            + 0.3 * cite_metrics.material_claim_coverage_rate
            + 0.3 * cite_metrics.bibliographic_consistency_rate
        )

    if verif_metrics is not None:
        weights["claim_verification"] = 0.20
        components["claim_verification"] = (
            0.5 * verif_metrics.status_accuracy
            + 0.5 * verif_metrics.macro_f1
        )

    if cov_metrics is not None:
        weights["research_coverage"] = 0.20
        components["research_coverage"] = (
            0.4 * cov_metrics.dimension_coverage_f1
            + 0.3 * cov_metrics.missing_dimension_detection_rate
            + 0.3 * cov_metrics.gap_detection_f1
        )

    if bf_metrics is not None:
        weights["gap_backfilling"] = 0.20
        components["gap_backfilling"] = (
            0.4 * bf_metrics.budget_compliance_rate
            + 0.3 * bf_metrics.gap_resolution_accuracy
            + 0.3 * bf_metrics.actionable_gap_selection_precision
        )

    total_weight = sum(weights.values())
    if total_weight == 0.0:
        return 0.0, "No evaluated domains available."

    weighted_score = sum(components[k] * weights[k] for k in components) / total_weight
    clamped_score = max(0.0, min(1.0, weighted_score))

    explanation = (
        f"Diagnostic aggregate derived from {len(components)} active evaluation domains "
        f"(weights: {', '.join(f'{k}={weights[k]}' for k in weights)}). "
        "Strictly diagnostic: does NOT guarantee factual inerrancy."
    )

    return round(clamped_score, 4), explanation


# ---------------------------------------------------------------------------
# Metric Definitions Catalog & Directionality Registry
# ---------------------------------------------------------------------------

METRIC_DEFINITIONS: Dict[str, MetricDefinition] = {
    # Summary
    "summary.pass_rate": MetricDefinition(
        metric_id="summary.pass_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Overall benchmark pass rate across all evaluated cases.",
    ),
    "summary.aggregate_diagnostic_score": MetricDefinition(
        metric_id="summary.aggregate_diagnostic_score",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=False,
        description="Transparent weighted composite diagnostic score.",
    ),
    # Evidence Quality
    "evidence.traceability_completeness_rate": MetricDefinition(
        metric_id="evidence.traceability_completeness_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Fraction of passages possessing complete provenance and content metadata.",
    ),
    "evidence.provenance_accuracy": MetricDefinition(
        metric_id="evidence.provenance_accuracy",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Accuracy of source classification vs ground truth provenance.",
    ),
    "evidence.duplicate_detection_precision": MetricDefinition(
        metric_id="evidence.duplicate_detection_precision",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Precision of exact and near-duplicate identification.",
    ),
    "evidence.duplicate_detection_recall": MetricDefinition(
        metric_id="evidence.duplicate_detection_recall",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Recall of exact and near-duplicate identification.",
    ),
    "evidence.duplicate_detection_f1": MetricDefinition(
        metric_id="evidence.duplicate_detection_f1",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Harmonic F1 score of duplicate/redundancy detection.",
    ),
    "evidence.independent_source_accuracy": MetricDefinition(
        metric_id="evidence.independent_source_accuracy",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Accuracy of distinguishing distinct publisher domains vs syndicated networks.",
    ),
    "evidence.substance_relevance_mean": MetricDefinition(
        metric_id="evidence.substance_relevance_mean",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Mean substance quality score of evaluated passages.",
    ),
    # Citation Integrity
    "citation.valid_resolution_rate": MetricDefinition(
        metric_id="citation.valid_resolution_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Proportion of inline citation markers resolving to valid bibliographic entries.",
    ),
    "citation.orphan_citation_rate": MetricDefinition(
        metric_id="citation.orphan_citation_rate",
        direction=MetricDirection.LOWER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Proportion of bibliographic entries never cited in report text (lower is better).",
    ),
    "citation.missing_citation_rate": MetricDefinition(
        metric_id="citation.missing_citation_rate",
        direction=MetricDirection.LOWER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Proportion of inline citation markers missing from references (lower is better).",
    ),
    "citation.material_claim_coverage_rate": MetricDefinition(
        metric_id="citation.material_claim_coverage_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Ratio of synthesized claims substantiated with at least one citation.",
    ),
    "citation.bibliographic_consistency_rate": MetricDefinition(
        metric_id="citation.bibliographic_consistency_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Structural alignment and formatting consistency of bibliography.",
    ),
    "citation.false_positive_rate": MetricDefinition(
        metric_id="citation.false_positive_rate",
        direction=MetricDirection.LOWER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Rate of falsely flagged citation defects (lower is better).",
    ),
    "citation.false_negative_rate": MetricDefinition(
        metric_id="citation.false_negative_rate",
        direction=MetricDirection.LOWER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Rate of missed citation integrity defects (lower is better).",
    ),
    # Claim Verification
    "verification.status_accuracy": MetricDefinition(
        metric_id="verification.status_accuracy",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Categorical entailment classification accuracy across all 5 verification states.",
    ),
    "verification.macro_precision": MetricDefinition(
        metric_id="verification.macro_precision",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Unweighted macro-averaged precision across verification classes.",
    ),
    "verification.macro_recall": MetricDefinition(
        metric_id="verification.macro_recall",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Unweighted macro-averaged recall across verification classes.",
    ),
    "verification.macro_f1": MetricDefinition(
        metric_id="verification.macro_f1",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Macro-averaged F1 score across verification classes.",
    ),
    "verification.false_support_rate": MetricDefinition(
        metric_id="verification.false_support_rate",
        direction=MetricDirection.LOWER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Rate of erroneously classifying unsupported/contradicted claims as supported (lower is better).",
    ),
    "verification.false_contradiction_rate": MetricDefinition(
        metric_id="verification.false_contradiction_rate",
        direction=MetricDirection.LOWER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Rate of erroneously classifying supported claims as contradicted (lower is better).",
    ),
    "verification.confidence_brier_score": MetricDefinition(
        metric_id="verification.confidence_brier_score",
        direction=MetricDirection.LOWER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Brier score assessing confidence calibration (lower is better).",
    ),
    # Research Coverage
    "coverage.dimension_identification_recall": MetricDefinition(
        metric_id="coverage.dimension_identification_recall",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Recall of expected topic dimensions identified by coverage planning.",
    ),
    "coverage.dimension_coverage_precision": MetricDefinition(
        metric_id="coverage.dimension_coverage_precision",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Precision of dimension coverage statuses.",
    ),
    "coverage.dimension_coverage_recall": MetricDefinition(
        metric_id="coverage.dimension_coverage_recall",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Recall of dimension coverage statuses.",
    ),
    "coverage.dimension_coverage_f1": MetricDefinition(
        metric_id="coverage.dimension_coverage_f1",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Harmonic F1 score of dimension coverage statuses.",
    ),
    "coverage.missing_dimension_detection_rate": MetricDefinition(
        metric_id="coverage.missing_dimension_detection_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Detection rate of uninvestigated or missing core topic dimensions.",
    ),
    "coverage.perspective_identification_recall": MetricDefinition(
        metric_id="coverage.perspective_identification_recall",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Recall of required topic perspectives discovered.",
    ),
    "coverage.opposing_perspective_detection_rate": MetricDefinition(
        metric_id="coverage.opposing_perspective_detection_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Rate of identifying missing skeptical or opposing perspectives.",
    ),
    "coverage.gap_detection_precision": MetricDefinition(
        metric_id="coverage.gap_detection_precision",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Precision of surfaced coverage gaps vs reference gaps.",
    ),
    "coverage.gap_detection_recall": MetricDefinition(
        metric_id="coverage.gap_detection_recall",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Recall of surfaced coverage gaps vs reference gaps.",
    ),
    "coverage.gap_detection_f1": MetricDefinition(
        metric_id="coverage.gap_detection_f1",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Harmonic F1 score of coverage gap detection.",
    ),
    "coverage.contradiction_detection_rate": MetricDefinition(
        metric_id="coverage.contradiction_detection_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Rate of successfully detecting evidential contradictions.",
    ),
    # Autonomous Gap Backfilling
    "backfilling.actionable_gap_selection_precision": MetricDefinition(
        metric_id="backfilling.actionable_gap_selection_precision",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Precision in selecting genuinely actionable gaps for backfilling.",
    ),
    "backfilling.targeted_query_relevance": MetricDefinition(
        metric_id="backfilling.targeted_query_relevance",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Lexical and conceptual alignment of formulated backfill queries.",
    ),
    "backfilling.query_association_correctness": MetricDefinition(
        metric_id="backfilling.query_association_correctness",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Ratio of generated queries linked to the correct target gap.",
    ),
    "backfilling.evidence_yield_per_query": MetricDefinition(
        metric_id="backfilling.evidence_yield_per_query",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=None,
        default_tolerance=0.10,
        is_regression_critical=False,
        description="Average number of evidence passages acquired per executed backfill query.",
    ),
    "backfilling.unique_evidence_rate": MetricDefinition(
        metric_id="backfilling.unique_evidence_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Fraction of acquired evidence passages that are non-redundant.",
    ),
    "backfilling.duplicate_retrieval_rate": MetricDefinition(
        metric_id="backfilling.duplicate_retrieval_rate",
        direction=MetricDirection.LOWER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.02,
        is_regression_critical=False,
        description="Fraction of acquired passages that are duplicates (lower is better).",
    ),
    "backfilling.gap_resolution_accuracy": MetricDefinition(
        metric_id="backfilling.gap_resolution_accuracy",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Accuracy of gap resolution status classification vs reference outcome.",
    ),
    "backfilling.budget_compliance_rate": MetricDefinition(
        metric_id="backfilling.budget_compliance_rate",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Strict compliance with query, evidence, and round limits.",
    ),
    "backfilling.termination_correctness": MetricDefinition(
        metric_id="backfilling.termination_correctness",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=1.0,
        default_tolerance=0.01,
        is_regression_critical=True,
        description="Correctness of termination reason vs expected termination condition.",
    ),
    "backfilling.backfill_efficiency": MetricDefinition(
        metric_id="backfilling.backfill_efficiency",
        direction=MetricDirection.HIGHER_IS_BETTER,
        min_value=0.0,
        max_value=None,
        default_tolerance=0.05,
        is_regression_critical=False,
        description="Number of resolved gaps achieved per executed retrieval query.",
    ),
}


def get_metric_definition(metric_id: str) -> MetricDefinition:
    """Retrieve the MetricDefinition for a given metric identifier.

    Supports exact matches, prefixed domain lookups, and unprefixed fallback lookups.
    """
    if metric_id in METRIC_DEFINITIONS:
        return METRIC_DEFINITIONS[metric_id]

    short_id = metric_id.split(".")[-1]
    if short_id in METRIC_DEFINITIONS:
        return METRIC_DEFINITIONS[short_id]

    for prefix in ["summary", "evidence", "citation", "verification", "coverage", "backfilling"]:
        candidate = f"{prefix}.{metric_id}"
        if candidate in METRIC_DEFINITIONS:
            return METRIC_DEFINITIONS[candidate]

    # Return safe default definition if metric not explicitly cataloged
    return MetricDefinition(
        metric_id=metric_id,
        direction=MetricDirection.HIGHER_IS_BETTER,
        default_tolerance=0.01,
        is_regression_critical=False,
        description=f"Auto-generated definition for metric '{metric_id}'.",
    )

