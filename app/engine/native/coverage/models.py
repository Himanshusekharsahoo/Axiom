"""AXIOM Native — Phase E9-C: Research Coverage, Perspective Diversity & Gap Detection Models.

Defines Pydantic v2 data models for research dimensions, evidence-to-dimension mappings,
perspective diversity accounting, research gap records, and explainable coverage metrics.
"""

from enum import Enum
import re
import time
from typing import Any, Dict, List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class CoverageStatus(str, Enum):
    """Investigation status of an identified research dimension."""

    INVESTIGATED = "investigated"
    PARTIALLY_INVESTIGATED = "partially_investigated"
    UNDER_INVESTIGATED = "under_investigated"
    UNRESOLVED = "unresolved"
    UNASSESSED = "unassessed"


class GapCategory(str, Enum):
    """Categorical classification of detected research gaps."""

    MISSING_DIMENSION = "missing_dimension"
    WEAK_EVIDENCE = "weak_evidence"
    MISSING_INDEPENDENT_CORROBORATION = "missing_independent_corroboration"
    UNRESOLVED_CONTRADICTION = "unresolved_contradiction"
    MISSING_OPPOSING_PERSPECTIVE = "missing_opposing_perspective"
    UNANSWERED_RESEARCH_QUESTION = "unanswered_research_question"
    MISSING_TEMPORAL_CONTEXT = "missing_temporal_context"
    MISSING_GEOGRAPHIC_SCOPE = "missing_geographic_scope"
    UNSUPPORTED_MATERIAL_CLAIM = "unsupported_material_claim"


class GapSeverity(str, Enum):
    """Actionable severity and prioritization level of a research gap."""

    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class PerspectiveCoverageStatus(str, Enum):
    """Investigation and evidential status of an investigative perspective."""

    IDENTIFIED = "identified"
    INVESTIGATED = "investigated"
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    UNEXPLORED = "unexplored"


# ---------------------------------------------------------------------------
# Evidence-to-Dimension Mapping
# ---------------------------------------------------------------------------


class EvidenceDimensionMapping(BaseModel):
    """Attribution mapping linking an individual evidence passage to a research dimension."""

    model_config = ConfigDict(extra="ignore")

    evidence_id: str = Field(
        ...,
        description="Unique identifier of the mapped evidence passage.",
    )
    citation_number: Optional[int] = Field(
        default=None,
        description="1-based citation index in the report references if cited.",
    )
    source_url: Optional[str] = Field(
        default=None,
        description="Canonical URL of the evidence source if web-based.",
    )
    source_title: str = Field(
        default="Untitled Source",
        description="Human-readable title of the evidence source.",
    )
    source_domain: str = Field(
        default="unknown",
        description="Publishing domain or vault origin for diversity tracking.",
    )
    source_authority: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Source authority rating from E9-A if available.",
    )
    quality_score: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Passage quality score from E9-A if available.",
    )
    is_redundant: bool = Field(
        default=False,
        description="True if passage is a duplicate or syndicated copy (E9-A redundancy).",
    )
    duplicate_of_id: Optional[str] = Field(
        default=None,
        description="Evidence ID of canonical original passage if redundant.",
    )
    relevance_score: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Lexical/semantic relevance of passage to dimension [0.0, 1.0].",
    )
    mapping_confidence: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description="Confidence that passage directly addresses dimension [0.0, 1.0].",
    )
    is_uncertain_mapping: bool = Field(
        default=False,
        description="Explicit flag: True if semantic overlap is borderline or ambiguous.",
    )
    matched_keywords: List[str] = Field(
        default_factory=list,
        description="Shared semantic keywords connecting passage to dimension.",
    )
    explanation: str = Field(
        default="",
        description="Human-readable justification for the mapping.",
    )


# ---------------------------------------------------------------------------
# Dimension Record
# ---------------------------------------------------------------------------


class ResearchDimensionRecord(BaseModel):
    """Detailed coverage assessment record for an individual research dimension."""

    model_config = ConfigDict(extra="ignore")

    dimension_id: str = Field(
        ...,
        description="Unique identifier for the research dimension.",
    )
    name: str = Field(
        ...,
        description="Title or descriptive label of the dimension.",
    )
    description: str = Field(
        ...,
        description="Detailed mandate and investigative scope of the dimension.",
    )
    category: str = Field(
        default="domain_core",
        description="Dimension category (e.g. domain_core, methodology, policy, economic, ethical).",
    )
    status: CoverageStatus = Field(
        ...,
        description="Investigation completeness status of this dimension.",
    )
    coverage_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Degree of evidential coverage for this dimension [0.0, 1.0].",
    )
    evidence_mappings: List[EvidenceDimensionMapping] = Field(
        default_factory=list,
        description="List of evidence passages mapped to this dimension.",
    )
    total_evidence_count: int = Field(
        default=0,
        ge=0,
        description="Total evidence passages mapped including duplicates.",
    )
    independent_sources_count: int = Field(
        default=0,
        ge=0,
        description="Distinct non-duplicate publishing domains corroborating dimension.",
    )
    has_conflicting_evidence: bool = Field(
        default=False,
        description="True if mapped evidence passages contain active contradictions.",
    )
    associated_claim_ids: List[str] = Field(
        default_factory=list,
        description="IDs of atomic claims addressing this dimension.",
    )
    associated_questions: List[str] = Field(
        default_factory=list,
        description="Investigative questions from research plan mapped to this dimension.",
    )
    resolved_questions: List[str] = Field(
        default_factory=list,
        description="Subset of associated_questions with grounded resolution in this dimension.",
    )
    unresolved_questions: List[str] = Field(
        default_factory=list,
        description="Subset of associated_questions lacking sufficient grounded resolution.",
    )
    notes: str = Field(
        default="",
        description="Analytical notes or uncertainty disclaimers.",
    )
    sufficiency_outcome: str = Field(
        default="unassessed",
        description="Objective sufficiency outcome: adequately_supported, partially_supported, insufficient_evidence, materially_contradicted, source_constrained, resource_constrained, unresolved, or unassessed.",
    )
    comparison_entities_covered: List[str] = Field(
        default_factory=list,
        description="Comparison entities with mapped evidence in this dimension.",
    )
    comparison_entities_missing: List[str] = Field(
        default_factory=list,
        description="Requested comparison entities lacking mapped evidence in this dimension.",
    )
    numerical_evidence_present: bool = Field(
        default=False,
        description="Whether quantitative or numerical evidence is present for this dimension.",
    )
    methodological_detail_present: bool = Field(
        default=False,
        description="Whether methodological or protocol detail is present for this dimension.",
    )
    unresolved_requirements: List[str] = Field(
        default_factory=list,
        description="Specific user or analytical requirements remaining unfulfilled for this dimension.",
    )


# ---------------------------------------------------------------------------
# Perspective Coverage Detail
# ---------------------------------------------------------------------------


class PerspectiveCoverageDetail(BaseModel):
    """Coverage and investigative record for an individual epistemic perspective."""

    model_config = ConfigDict(extra="ignore")

    perspective_role: str = Field(
        ...,
        description="Investigator persona or role title (e.g. 'Clinical Safety Auditor').",
    )
    epistemic_stance: str = Field(
        ...,
        description="Epistemic stance adopted (e.g. 'skeptical', 'analytical', 'practitioner').",
    )
    status: PerspectiveCoverageStatus = Field(
        ...,
        description="Status of this perspective's exploration and evidence backing.",
    )
    evidence_count: int = Field(
        default=0,
        ge=0,
        description="Number of evidence passages retrieved under this perspective.",
    )
    independent_sources_count: int = Field(
        default=0,
        ge=0,
        description="Number of distinct independent domains supporting this perspective.",
    )
    key_findings: List[str] = Field(
        default_factory=list,
        description="Key synthesized findings or observations discovered from this perspective.",
    )
    is_opposing_or_critical: bool = Field(
        default=False,
        description="True if perspective provides adversarial, skeptical, or risk-focused scrutiny.",
    )
    has_counter_evidence: bool = Field(
        default=False,
        description="True if evidence retrieved under this stance opposes dominant claims.",
    )
    notes: str = Field(
        default="",
        description="Explanatory notes regarding perspective inclusion or limitations.",
    )


# ---------------------------------------------------------------------------
# Research Gap Record
# ---------------------------------------------------------------------------


class ResearchGapRecord(BaseModel):
    """An actionable, explainable gap detected in research coverage."""

    model_config = ConfigDict(extra="ignore")

    gap_id: str = Field(
        ...,
        description="Unique identifier for the research gap.",
    )
    category: GapCategory = Field(
        ...,
        description="Category of the research gap.",
    )
    severity: GapSeverity = Field(
        ...,
        description="Actionable severity and prioritization level.",
    )
    title: str = Field(
        ...,
        description="Concise descriptive title of the gap.",
    )
    description: str = Field(
        ...,
        description="Detailed explanation of what information or dimension is missing.",
    )
    related_dimension_id: Optional[str] = Field(
        default=None,
        description="Identifier of related research dimension if applicable.",
    )
    related_dimension_name: Optional[str] = Field(
        default=None,
        description="Name of related research dimension if applicable.",
    )
    why_it_matters: str = Field(
        ...,
        description="Explainable rationale on why this gap impacts research validity.",
    )
    suggested_direction: str = Field(
        ...,
        description="Actionable direction or queries for future investigation.",
    )
    associated_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Evidence IDs associated with the gap (e.g. weak or contradictory items).",
    )
    associated_claim_ids: List[str] = Field(
        default_factory=list,
        description="Claim IDs affected by or related to this gap.",
    )
    perspective_stance: Optional[str] = Field(
        default=None,
        description="Originating or target epistemic stance associated with this gap.",
    )
    confidence: float = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        description="Evaluator confidence in gap identification [0.0, 1.0].",
    )
    uncertainty_notes: Optional[str] = Field(
        default=None,
        description="Caveats or notes regarding incomplete corpus context.",
    )


# ---------------------------------------------------------------------------
# Explainable Coverage Metrics
# ---------------------------------------------------------------------------


class CoverageMetrics(BaseModel):
    """Quantitative, explainable metrics assessing research completeness and diversity."""

    model_config = ConfigDict(extra="ignore")

    total_identified_dimensions: int = Field(
        default=0,
        ge=0,
        description="Total relevant research dimensions identified for the topic.",
    )
    investigated_dimensions: int = Field(
        default=0,
        ge=0,
        description="Dimensions with robust, independent evidence backing.",
    )
    partially_investigated_dimensions: int = Field(
        default=0,
        ge=0,
        description="Dimensions explored but lacking corroboration or depth.",
    )
    under_investigated_dimensions: int = Field(
        default=0,
        ge=0,
        description="Dimensions with weak, low-authority, or tangential evidence.",
    )
    unresolved_dimensions: int = Field(
        default=0,
        ge=0,
        description="Dimensions containing unresolved source contradictions.",
    )
    unassessed_dimensions: int = Field(
        default=0,
        ge=0,
        description="Dimensions identified but completely uninvestigated (0 evidence).",
    )
    perspective_coverage_ratio: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Fraction of identified perspectives with evidential backing [0.0, 1.0].",
    )
    opposing_perspectives_investigated: int = Field(
        default=0,
        ge=0,
        description="Count of adversarial or skeptical perspectives investigated.",
    )
    total_gaps_detected: int = Field(
        default=0,
        ge=0,
        description="Total actionable research gaps detected.",
    )
    critical_gaps_count: int = Field(
        default=0,
        ge=0,
        description="Number of critical priority gaps detected.",
    )
    high_gaps_count: int = Field(
        default=0,
        ge=0,
        description="Number of high priority gaps detected.",
    )
    medium_gaps_count: int = Field(
        default=0,
        ge=0,
        description="Number of medium priority gaps detected.",
    )
    low_gaps_count: int = Field(
        default=0,
        ge=0,
        description="Number of low priority gaps detected.",
    )
    question_resolution_rate: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Ratio of planned investigative questions resolved by evidence [0.0, 1.0].",
    )
    composite_coverage_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Explainable composite coverage score [0.0, 1.0].",
    )
    calculation_notes: str = Field(
        default="",
        description="Documented methodology explaining composite score derivation.",
    )


# ---------------------------------------------------------------------------
# Coverage Assessment Summary
# ---------------------------------------------------------------------------


class CoverageAssessmentSummary(BaseModel):
    """Complete, serializable research coverage assessment summary."""

    model_config = ConfigDict(extra="ignore")

    assessment_id: str = Field(
        default_factory=lambda: f"cov_{uuid.uuid4().hex[:12]}",
        description="Unique identifier of this coverage assessment.",
    )
    topic: str = Field(
        ...,
        description="Original research topic or query.",
    )
    domain: str = Field(
        default="general_research",
        description="Classified research domain.",
    )
    dimensions: List[ResearchDimensionRecord] = Field(
        default_factory=list,
        description="Detailed assessment of each identified research dimension.",
    )
    perspectives: List[PerspectiveCoverageDetail] = Field(
        default_factory=list,
        description="Assessment of perspective diversity and stance exploration.",
    )
    gaps: List[ResearchGapRecord] = Field(
        default_factory=list,
        description="Actionable research gaps detected across dimensions and perspectives.",
    )
    metrics: CoverageMetrics = Field(
        default_factory=CoverageMetrics,
        description="Aggregated explainable coverage metrics.",
    )
    assessment_mode: str = Field(
        default="deterministic_native",
        description="Evaluation execution mode ('deterministic_native' or 'provider_assisted').",
    )
    evaluated_at: str = Field(
        default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        description="UTC timestamp of evaluation.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Operational warnings or diagnostic notices.",
    )
    limitations: List[str] = Field(
        default_factory=list,
        description="Methodological limitations and scope disclaimers.",
    )
    objective_sufficiency: Dict[str, Any] = Field(
        default_factory=dict,
        description="Objective-level sufficiency evaluation across material research requirements.",
    )
    verification_integrated: bool = Field(
        default=False,
        description="True when Phase 05 report-level verification outcomes informed objective sufficiency.",
    )
