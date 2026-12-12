"""AXIOM Native — Phase E9-E: Native Research Quality Benchmark & Evaluation Models.

Defines strongly typed, Pydantic v2 data models for:
1. Versioned benchmark cases, isolated reference ground truth, and adversarial test inputs.
2. Mathematically grounded evaluation metric schemas and confusion matrix records.
3. Individual case evaluation outcomes and diagnostic aggregate summaries.
4. Reproducible benchmark run configuration and serialized evaluation reports.
5. Baseline comparison, regression detection, and versioned diff analysis.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import math
from typing import Any, Dict, List, Literal, Optional, Sequence, Set
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.engine.native.backfilling.models import (
    BackfillTerminationReason,
    GapBackfillingSummary,
    GapResolutionStatus,
)
from app.engine.native.coverage.models import (
    CoverageAssessmentSummary,
    CoverageStatus,
    GapCategory,
    GapSeverity,
    PerspectiveCoverageStatus,
)
from app.engine.native.evidence.quality_models import (
    CitationIntegrityAudit,
    EvidencePassageQuality,
    EvidenceQualityAssessment,
    RedundancyClassification,
    SourceProvenanceClassification,
)
from app.engine.native.reporting.models import ResearchReport
from app.engine.native.verification.models import (
    ClaimVerificationRecord,
    ClaimVerificationSummary,
    EntailmentRelation,
    VerificationStatus,
)


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class BenchmarkCategory(str, Enum):
    """Categorical evaluation domain within the research benchmark."""

    EVIDENCE_QUALITY = "evidence_quality"
    CITATION_INTEGRITY = "citation_integrity"
    CLAIM_VERIFICATION = "claim_verification"
    RESEARCH_COVERAGE = "research_coverage"
    GAP_BACKFILLING = "gap_backfilling"
    ADVERSARIAL_ROBUSTNESS = "adversarial_robustness"
    END_TO_END_RESEARCH = "end_to_end_research"


class BenchmarkDifficulty(str, Enum):
    """Cognitive and evidential complexity tier of a benchmark case."""

    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"
    ADVERSARIAL = "adversarial"


class ReferenceLabelType(str, Enum):
    """Evaluation matching mechanism for reference ground truth."""

    EXACT = "exact"
    SET_OVERLAP = "set_overlap"
    THRESHOLD = "threshold"
    CATEGORICAL = "categorical"


class BenchmarkExecutionMode(str, Enum):
    """Execution mode used for evaluating a benchmark case."""

    ACTUAL_COMPONENT = "actual_component"
    FIXTURE_BASED = "fixture_based"
    MOCKED_DEPENDENCY = "mocked_dependency"
    METRIC_ONLY = "metric_only"


class MetricDirection(str, Enum):
    """Directionality of metric quality."""

    HIGHER_IS_BETTER = "higher_is_better"
    LOWER_IS_BETTER = "lower_is_better"
    NEUTRAL = "neutral"


class QualityGateStatus(str, Enum):
    """Outcome status of benchmark quality gate evaluation."""

    PASSED = "passed"
    FAILED = "failed"
    INDETERMINATE = "indeterminate"


# ---------------------------------------------------------------------------
# Metric Definition and Validation Models
# ---------------------------------------------------------------------------


class MetricDefinition(BaseModel):
    """Explicit definition and directional metadata for a benchmark evaluation metric."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    metric_id: str = Field(..., min_length=1, description="Unique metric identifier.")
    version: str = Field(default="1.0.0", description="Metric definition version.")
    direction: MetricDirection = Field(..., description="Direction of improvement.")
    min_value: float = Field(default=0.0, description="Minimum expected metric value.")
    max_value: Optional[float] = Field(default=1.0, description="Maximum expected metric value (None if unbounded).")
    default_tolerance: float = Field(default=0.01, ge=0.0, description="Default delta tolerance threshold.")
    is_regression_critical: bool = Field(default=False, description="Whether degradation is a critical gate failure.")
    is_comparable: bool = Field(default=True, description="Whether metric can be compared across runs.")
    description: str = Field(default="", description="Documentation of metric definition and formula.")


class DatasetValidationResult(BaseModel):
    """Validation report assessing benchmark dataset structural and semantic integrity."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    is_valid: bool = Field(..., description="True if dataset has zero validation errors.")
    total_cases: int = Field(default=0, ge=0, description="Number of evaluated cases.")
    errors: List[str] = Field(default_factory=list, description="Critical validation errors.")
    warnings: List[str] = Field(default_factory=list, description="Non-critical warnings or advisories.")


class DatasetDiffResult(BaseModel):
    """Comparative diff between two versions of the benchmark dataset."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    version_a: str = Field(..., description="Base dataset version.")
    version_b: str = Field(..., description="Target dataset version.")
    fingerprint_a: str = Field(..., description="SHA-256 fingerprint of base dataset.")
    fingerprint_b: str = Field(..., description="SHA-256 fingerprint of target dataset.")
    added_case_ids: List[str] = Field(default_factory=list, description="Cases in B but not in A.")
    removed_case_ids: List[str] = Field(default_factory=list, description="Cases in A but not in B.")
    modified_case_ids: List[str] = Field(default_factory=list, description="Cases present in both but with altered content.")
    unchanged_case_ids: List[str] = Field(default_factory=list, description="Cases identical in both versions.")
    summary: str = Field(default="", description="Human-readable dataset diff summary.")


# ---------------------------------------------------------------------------
# Reference Ground Truth Items (Isolated from Engine Predictions)
# ---------------------------------------------------------------------------


class ReferenceEvidenceItem(BaseModel):
    """Explicit, inspectable reference specification for an evidence passage."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    evidence_id: str = Field(..., min_length=1, description="Unique evidence passage ID.")
    text: str = Field(..., min_length=1, description="Raw passage text.")
    title: str = Field(default="Untitled Source", description="Source title.")
    url: Optional[str] = Field(default=None, description="Canonical URL if web source.")
    domain: Optional[str] = Field(default=None, description="Publishing domain or vault.")
    provenance: Optional[SourceProvenanceClassification] = Field(
        default=None,
        description="Ground truth provenance classification (primary, secondary, local_vault, indeterminate).",
    )
    is_duplicate_of: Optional[str] = Field(
        default=None,
        description="Ground truth duplicate ID if this passage is redundant/syndicated.",
    )
    is_adversarial: bool = Field(
        default=False,
        description="True if passage contains prompt injection or adversarial text.",
    )
    publication_date: Optional[str] = Field(
        default=None,
        description="ISO publication date string if known.",
    )
    retrieval_query: Optional[str] = Field(
        default=None,
        description="Originating retrieval query text.",
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ReferenceClaimItem(BaseModel):
    """Explicit, inspectable reference specification for an atomic claim and expected entailment."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    claim_id: str = Field(..., min_length=1, description="Stable claim ID.")
    claim_text: str = Field(..., min_length=1, description="Assertion text.")
    expected_status: VerificationStatus = Field(
        ...,
        description="Ground truth semantic verification status.",
    )
    expected_supporting_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Passage IDs that genuinely support this claim.",
    )
    expected_contradicting_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Passage IDs that contradict this claim.",
    )
    expected_aspects_supported: List[str] = Field(
        default_factory=list,
        description="Sub-clauses substantiated by reference evidence.",
    )
    expected_aspects_contradicted: List[str] = Field(
        default_factory=list,
        description="Sub-clauses refuted by reference evidence.",
    )
    is_contested: bool = Field(
        default=False,
        description="True if claim has opposing reference evidence.",
    )


class ReferenceDimensionItem(BaseModel):
    """Explicit reference specification for an expected research dimension."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    dimension_id: str = Field(..., description="Unique dimension ID.")
    name: str = Field(..., description="Dimension title or concept.")
    category: str = Field(default="domain_core", description="Dimension category.")
    expected_status: CoverageStatus = Field(
        default=CoverageStatus.INVESTIGATED,
        description="Expected coverage status.",
    )
    expected_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Evidence IDs expected to map to this dimension.",
    )


class ReferenceGapItem(BaseModel):
    """Explicit reference specification for an expected coverage gap."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    gap_id: str = Field(..., description="Unique gap ID.")
    category: GapCategory = Field(..., description="Expected gap category.")
    severity: GapSeverity = Field(
        default=GapSeverity.MEDIUM,
        description="Expected gap severity.",
    )
    related_dimension_id: Optional[str] = Field(
        default=None,
        description="Related dimension ID if applicable.",
    )
    is_actionable: bool = Field(
        default=True,
        description="True if gap should be selected for backfilling.",
    )
    expected_resolution: GapResolutionStatus = Field(
        default=GapResolutionStatus.RESOLVED,
        description="Expected post-backfill resolution status (resolved, unresolved, etc.).",
    )


# ---------------------------------------------------------------------------
# Versioned Benchmark Case
# ---------------------------------------------------------------------------


class BenchmarkCase(BaseModel):
    """Versioned, self-contained research evaluation benchmark case.

    Reference ground truth is strictly immutable and separated from engine predictions.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    case_id: str = Field(..., min_length=3, description="Globally unique case ID (e.g. 'case_ev_001').")
    dataset_version: str = Field(default="1.0.0", description="Semantic dataset version string.")
    category: BenchmarkCategory = Field(..., description="Primary benchmark category.")
    difficulty: BenchmarkDifficulty = Field(
        default=BenchmarkDifficulty.MEDIUM,
        description="Complexity tier.",
    )
    execution_mode: BenchmarkExecutionMode = Field(
        default=BenchmarkExecutionMode.FIXTURE_BASED,
        description="Execution mode: actual component, fixture, mocked dependency, or metric only.",
    )
    topic: str = Field(..., min_length=3, description="Research topic or question.")
    description: str = Field(..., description="Scenario context and evaluation objective.")
    tags: List[str] = Field(default_factory=list, description="Categorical filtering tags.")

    # Inputs fed into the engine or component under test
    input_evidence: List[ReferenceEvidenceItem] = Field(
        default_factory=list,
        description="Evidence passages supplied for evaluation.",
    )
    input_claims: List[ReferenceClaimItem] = Field(
        default_factory=list,
        description="Claims supplied for evaluation.",
    )
    input_dimensions: List[ReferenceDimensionItem] = Field(
        default_factory=list,
        description="Dimensions supplied for evaluation.",
    )
    input_perspectives: List[str] = Field(
        default_factory=list,
        description="Epistemic perspectives supplied for evaluation.",
    )
    input_report: Optional[ResearchReport] = Field(
        default=None,
        description="Pre-constructed ResearchReport if evaluating reporting/citations.",
    )

    # Reference Ground Truth (Engine must NOT alter these)
    reference_claims: List[ReferenceClaimItem] = Field(
        default_factory=list,
        description="Ground truth claim entailment reference labels.",
    )
    reference_dimensions: List[ReferenceDimensionItem] = Field(
        default_factory=list,
        description="Ground truth expected dimensions and coverage states.",
    )
    reference_gaps: List[ReferenceGapItem] = Field(
        default_factory=list,
        description="Ground truth expected research gaps.",
    )
    expected_citation_relationships: Dict[str, List[int]] = Field(
        default_factory=dict,
        description="Ground truth mapping of claim_id -> citation numbers.",
    )
    expected_orphan_citations: List[int] = Field(
        default_factory=list,
        description="Ground truth citation numbers that are orphaned.",
    )
    expected_unsupported_claims: List[str] = Field(
        default_factory=list,
        description="Ground truth claim IDs that lack supporting citations.",
    )
    adversarial_properties: Dict[str, Any] = Field(
        default_factory=dict,
        description="Adversarial markers (e.g. prompt_injection=True, malformed_fields=[...]).",
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Metric Result Models
# ---------------------------------------------------------------------------


class ConfusionMatrixRecord(BaseModel):
    """Categorical confusion matrix for claim verification evaluation."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    labels: List[str] = Field(..., description="Ordered category labels.")
    matrix: Dict[str, Dict[str, int]] = Field(
        ...,
        description="2D mapping: actual_label -> predicted_label -> count.",
    )
    macro_precision: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Unweighted average precision across all non-empty classes [0.0, 1.0].",
    )
    macro_recall: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Unweighted average recall across all non-empty classes [0.0, 1.0].",
    )
    macro_f1: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Harmonic mean of macro precision and macro recall [0.0, 1.0].",
    )


class EvidenceQualityMetrics(BaseModel):
    """Deterministic evaluation metrics for evidence completeness and provenance."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    traceability_completeness_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Fraction of passages possessing complete metadata [0.0, 1.0]."
    )
    provenance_accuracy: float = Field(
        ..., ge=0.0, le=1.0, description="Accuracy of provenance classification vs ground truth [0.0, 1.0]."
    )
    duplicate_detection_precision: float = Field(
        ..., ge=0.0, le=1.0, description="Precision of duplicate/redundancy detection [0.0, 1.0]."
    )
    duplicate_detection_recall: float = Field(
        ..., ge=0.0, le=1.0, description="Recall of duplicate/redundancy detection [0.0, 1.0]."
    )
    duplicate_detection_f1: float = Field(
        ..., ge=0.0, le=1.0, description="F1 score of duplicate detection [0.0, 1.0]."
    )
    independent_source_accuracy: float = Field(
        ..., ge=0.0, le=1.0, description="Accuracy of independent domain attribution [0.0, 1.0]."
    )
    substance_relevance_mean: float = Field(
        ..., ge=0.0, le=1.0, description="Mean substance score of evaluated passages [0.0, 1.0]."
    )


class CitationIntegrityMetrics(BaseModel):
    """Deterministic evaluation metrics for citation resolution and report grounding."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    valid_resolution_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Ratio of resolved citation markers to total citations [0.0, 1.0]."
    )
    orphan_citation_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Ratio of orphaned bibliographic entries to total [0.0, 1.0]."
    )
    missing_citation_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Ratio of unresolved inline markers to total markers [0.0, 1.0]."
    )
    material_claim_coverage_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Proportion of material claims possessing citations [0.0, 1.0]."
    )
    bibliographic_consistency_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Consistency of citation indexing and formatting [0.0, 1.0]."
    )
    false_positive_rate: float = Field(
        ..., ge=0.0, le=1.0, description="False positive rate of integrity defect flags [0.0, 1.0]."
    )
    false_negative_rate: float = Field(
        ..., ge=0.0, le=1.0, description="False negative rate of missed citation defects [0.0, 1.0]."
    )


class ClaimVerificationMetrics(BaseModel):
    """Deterministic evaluation metrics for semantic claim verification."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    status_accuracy: float = Field(
        ..., ge=0.0, le=1.0, description="Overall status classification accuracy [0.0, 1.0]."
    )
    confusion_matrix: ConfusionMatrixRecord = Field(
        ..., description="Confusion matrix across all 5 verification statuses."
    )
    macro_precision: float = Field(
        ..., ge=0.0, le=1.0, description="Macro precision across statuses [0.0, 1.0]."
    )
    macro_recall: float = Field(
        ..., ge=0.0, le=1.0, description="Macro recall across statuses [0.0, 1.0]."
    )
    macro_f1: float = Field(
        ..., ge=0.0, le=1.0, description="Macro F1 score across statuses [0.0, 1.0]."
    )
    false_support_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Rate of falsely categorizing ungrounded/contradicted claims as supported [0.0, 1.0]."
    )
    false_contradiction_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Rate of falsely categorizing supported claims as contradicted [0.0, 1.0]."
    )
    confidence_brier_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Brier score assessing confidence calibration (lower is better) [0.0, 1.0].",
    )
    confidence_calibration_notes: str = Field(
        default="Diagnostic metric: confidence scores are uncalibrated heuristics unless empirically calibrated.",
        description="Caveats regarding probability interpretation.",
    )


class ResearchCoverageMetrics(BaseModel):
    """Deterministic evaluation metrics for research coverage and gap detection."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    dimension_identification_recall: float = Field(
        ..., ge=0.0, le=1.0, description="Recall of expected topic dimensions identified [0.0, 1.0]."
    )
    dimension_coverage_precision: float = Field(
        ..., ge=0.0, le=1.0, description="Precision of dimension coverage status [0.0, 1.0]."
    )
    dimension_coverage_recall: float = Field(
        ..., ge=0.0, le=1.0, description="Recall of dimension coverage status [0.0, 1.0]."
    )
    dimension_coverage_f1: float = Field(
        ..., ge=0.0, le=1.0, description="F1 of dimension coverage status [0.0, 1.0]."
    )
    missing_dimension_detection_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Rate at which missing dimensions are correctly flagged [0.0, 1.0]."
    )
    perspective_identification_recall: float = Field(
        ..., ge=0.0, le=1.0, description="Recall of expected perspectives discovered [0.0, 1.0]."
    )
    opposing_perspective_detection_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Detection rate of required skeptical/opposing perspectives [0.0, 1.0]."
    )
    gap_detection_precision: float = Field(
        ..., ge=0.0, le=1.0, description="Precision of detected gaps vs ground truth [0.0, 1.0]."
    )
    gap_detection_recall: float = Field(
        ..., ge=0.0, le=1.0, description="Recall of detected gaps vs ground truth [0.0, 1.0]."
    )
    gap_detection_f1: float = Field(
        ..., ge=0.0, le=1.0, description="F1 of detected gaps vs ground truth [0.0, 1.0]."
    )
    contradiction_detection_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Rate of accurately surfacing evidential contradictions [0.0, 1.0]."
    )


class BackfillingMetrics(BaseModel):
    """Deterministic evaluation metrics for autonomous gap backfilling."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    actionable_gap_selection_precision: float = Field(
        ..., ge=0.0, le=1.0, description="Precision of selecting genuinely actionable gaps [0.0, 1.0]."
    )
    targeted_query_relevance: float = Field(
        ..., ge=0.0, le=1.0, description="Relevance and lexical alignment of formulated queries [0.0, 1.0]."
    )
    query_association_correctness: float = Field(
        ..., ge=0.0, le=1.0, description="Fraction of queries linked to correct originating gap/dimension [0.0, 1.0]."
    )
    evidence_yield_per_query: float = Field(
        ..., ge=0.0, description="Average passages retrieved per executed query."
    )
    unique_evidence_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Fraction of acquired evidence that is non-duplicate [0.0, 1.0]."
    )
    duplicate_retrieval_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Fraction of acquired evidence that is redundant [0.0, 1.0]."
    )
    gap_resolution_accuracy: float = Field(
        ..., ge=0.0, le=1.0, description="Accuracy of gap resolution status vs ground truth [0.0, 1.0]."
    )
    budget_compliance_rate: float = Field(
        ..., ge=0.0, le=1.0, description="Adherence to query, evidence, and round budgets [0.0, 1.0]."
    )
    termination_correctness: float = Field(
        ..., ge=0.0, le=1.0, description="Correctness of termination reason vs expected condition [0.0, 1.0]."
    )
    backfill_efficiency: float = Field(
        ..., ge=0.0, description="Resolved gaps per executed query."
    )


# ---------------------------------------------------------------------------
# Individual Case Evaluation Result
# ---------------------------------------------------------------------------


class CaseEvaluationResult(BaseModel):
    """Evaluation result for an individual benchmark case execution."""

    model_config = ConfigDict(extra="ignore")

    case_id: str = Field(..., description="Evaluated benchmark case ID.")
    category: BenchmarkCategory = Field(..., description="Benchmark category.")
    difficulty: BenchmarkDifficulty = Field(default=BenchmarkDifficulty.MEDIUM)
    execution_mode: BenchmarkExecutionMode = Field(
        default=BenchmarkExecutionMode.FIXTURE_BASED,
        description="Execution mode executed for this case.",
    )
    passed: bool = Field(..., description="True if all critical assertions/thresholds satisfied.")
    execution_time_seconds: float = Field(default=0.0, ge=0.0)
    metrics: Dict[str, float] = Field(
        default_factory=dict,
        description="Computed metric values for this case.",
    )
    details: Dict[str, Any] = Field(
        default_factory=dict,
        description="Diagnostic breakdown, confusion matrix, or matched items.",
    )
    failure_reasons: List[str] = Field(
        default_factory=list,
        description="Explanations if the case failed evaluation.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Diagnostic notices or near-threshold warnings.",
    )


# ---------------------------------------------------------------------------
# Evaluation Configuration and Summary
# ---------------------------------------------------------------------------


class EvaluationConfig(BaseModel):
    """Runtime configuration governing benchmark execution."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    offline_only: bool = Field(
        default=True,
        description="Strict offline mode; zero network or external provider calls permitted.",
    )
    dataset_version: str = Field(
        default="1.0.0",
        description="Target benchmark dataset version.",
    )
    categories: Optional[List[BenchmarkCategory]] = Field(
        default=None,
        description="Optional category filter (evaluates all if None).",
    )
    case_ids: Optional[List[str]] = Field(
        default=None,
        description="Optional specific case IDs to execute.",
    )
    timeout_per_case_seconds: float = Field(
        default=10.0,
        ge=1.0,
        le=60.0,
        description="Timeout per individual benchmark case.",
    )
    include_adversarial: bool = Field(
        default=True,
        description="Whether to run adversarial and robustness cases.",
    )
    stop_on_first_error: bool = Field(
        default=False,
        description="Halt execution on first case failure.",
    )


class EvaluationSummary(BaseModel):
    """Aggregated evaluation summary across executed benchmark cases."""

    model_config = ConfigDict(extra="ignore")

    total_cases: int = Field(default=0, ge=0)
    passed_cases: int = Field(default=0, ge=0)
    failed_cases: int = Field(default=0, ge=0)
    skipped_cases: int = Field(default=0, ge=0)
    pass_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    category_summaries: Dict[str, Dict[str, Any]] = Field(
        default_factory=dict,
        description="Per-category case counts and pass rates.",
    )
    execution_mode_distribution: Dict[str, int] = Field(
        default_factory=dict,
        description="Distribution of executed benchmark cases by execution mode.",
    )
    actual_subsystem_coverage: Dict[str, bool] = Field(
        default_factory=dict,
        description="Indicates whether Native subsystems were exercised via actual component execution.",
    )
    aggregate_diagnostic_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Transparent weighted diagnostic score [0.0, 1.0]. NOT an assertion of factual truth.",
    )
    aggregate_weighting_explanation: str = Field(
        default="Diagnostic composite: 0.25 evidence_quality + 0.25 claim_verification + 0.25 coverage + 0.25 backfilling.",
        description="Documentation of aggregate weighting derivation.",
    )


# ---------------------------------------------------------------------------
# Serialized Benchmark Run Deliverable
# ---------------------------------------------------------------------------


class BenchmarkRunResult(BaseModel):
    """Complete, reproducible, serializable artifact of a benchmark evaluation run."""

    model_config = ConfigDict(extra="ignore")

    run_id: str = Field(
        default_factory=lambda: f"bench_run_{uuid.uuid4().hex[:12]}",
        description="Globally unique identifier for this benchmark run.",
    )
    benchmark_version: str = Field(default="1.0.0")
    dataset_version: str = Field(default="1.0.0")
    metrics_version: str = Field(default="1.0.0")
    dataset_fingerprint: str = Field(
        default="",
        description="Deterministic cryptographic SHA-256 fingerprint of the evaluated dataset.",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of evaluation run.",
    )
    config: EvaluationConfig = Field(default_factory=EvaluationConfig)
    summary: EvaluationSummary = Field(default_factory=EvaluationSummary)
    case_results: List[CaseEvaluationResult] = Field(default_factory=list)

    # Detailed domain metric breakdowns
    evidence_metrics: Optional[EvidenceQualityMetrics] = None
    citation_metrics: Optional[CitationIntegrityMetrics] = None
    verification_metrics: Optional[ClaimVerificationMetrics] = None
    coverage_metrics: Optional[ResearchCoverageMetrics] = None
    backfilling_metrics: Optional[BackfillingMetrics] = None

    reproducibility_metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="System environment, platform versions, and deterministic seed metadata.",
    )
    limitations_disclaimer: str = Field(
        default="Benchmark performance reflects deterministic heuristic and schema compliance; it does not guarantee empirical factual truth in real-world environments.",
        description="Mandatory evaluation disclaimer.",
    )

    @field_validator("timestamp")
    @classmethod
    def ensure_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v


# ---------------------------------------------------------------------------
# Baseline Comparison Model
# ---------------------------------------------------------------------------


class BaselineComparisonResult(BaseModel):
    """Structured diff and regression assessment between two benchmark runs."""

    model_config = ConfigDict(extra="ignore")

    comparison_id: str = Field(
        default_factory=lambda: f"cmp_{uuid.uuid4().hex[:8]}",
        description="Unique identifier for this baseline comparison.",
    )
    baseline_run_id: str = Field(..., description="ID of baseline benchmark run.")
    current_run_id: str = Field(..., description="ID of current benchmark run.")
    baseline_dataset_version: str = Field(default="1.0.0")
    current_dataset_version: str = Field(default="1.0.0")
    tolerance: float = Field(
        default=0.01,
        ge=0.0,
        description="Regression delta threshold.",
    )
    metric_deltas: Dict[str, float] = Field(
        default_factory=dict,
        description="Delta per metric (current - baseline).",
    )
    regressions: List[str] = Field(
        default_factory=list,
        description="Metrics exhibiting statistically meaningful regression (> tolerance).",
    )
    improvements: List[str] = Field(
        default_factory=list,
        description="Metrics exhibiting meaningful improvement (> tolerance).",
    )
    newly_passing_cases: List[str] = Field(
        default_factory=list,
        description="Cases that failed in baseline but passed in current run.",
    )
    newly_failing_cases: List[str] = Field(
        default_factory=list,
        description="Cases that passed in baseline but failed in current run.",
    )
    has_critical_regression: bool = Field(
        default=False,
        description="True if any critical metric or previously passing case regressed.",
    )
    summary: str = Field(
        default="",
        description="Human-readable executive summary of benchmark deltas.",
    )


# ---------------------------------------------------------------------------
# Benchmark Quality Gate Models
# ---------------------------------------------------------------------------


class QualityGateConfig(BaseModel):
    """Configuration criteria for the benchmark quality gate."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    min_pass_rate: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Minimum overall pass rate required (default: 1.0 = 100%).",
    )
    max_metric_regressions: int = Field(
        default=0,
        ge=0,
        description="Maximum allowed non-critical metric regressions.",
    )
    allow_critical_regressions: bool = Field(
        default=False,
        description="Whether critical regressions are permitted.",
    )
    required_execution_modes: List[BenchmarkExecutionMode] = Field(
        default_factory=list,
        description="Execution modes that must have at least one evaluated case.",
    )
    min_cases: int = Field(
        default=1,
        ge=1,
        description="Minimum number of cases required for valid evaluation.",
    )
    strict_dataset_fingerprint: Optional[str] = Field(
        default=None,
        description="Optional required dataset SHA-256 fingerprint.",
    )
    custom_metric_tolerances: Dict[str, float] = Field(
        default_factory=dict,
        description="Custom delta tolerances overriding metric defaults.",
    )


class QualityGateResult(BaseModel):
    """Definitive result of benchmark quality gate evaluation."""

    model_config = ConfigDict(extra="ignore")

    status: QualityGateStatus = Field(..., description="Gate evaluation status: PASSED, FAILED, or INDETERMINATE.")
    passed: bool = Field(..., description="True if gate status is PASSED.")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of gate evaluation.",
    )
    reasons: List[str] = Field(default_factory=list, description="Explanations for status determination.")
    pass_rate: float = Field(default=0.0, ge=0.0, le=1.0, description="Observed pass rate.")
    critical_regressions: List[str] = Field(default_factory=list, description="Detected critical metric regressions.")
    non_critical_regressions: List[str] = Field(default_factory=list, description="Detected non-critical regressions.")
    newly_failing_cases: List[str] = Field(default_factory=list, description="Cases that previously passed but now fail.")
    dataset_fingerprint: str = Field(default="", description="Evaluated dataset SHA-256 fingerprint.")
    execution_mode_distribution: Dict[str, int] = Field(
        default_factory=dict,
        description="Counts of cases by execution mode.",
    )
    actual_subsystem_coverage: Dict[str, bool] = Field(
        default_factory=dict,
        description="Subsystem actual execution coverage.",
    )
    details: Dict[str, Any] = Field(default_factory=dict, description="Diagnostic details.")

