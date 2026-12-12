"""AXIOM Native — Semantic Claim Verification and Evidence Entailment Data Models.

Defines strongly typed, Pydantic v2 data models for:
1. Verification status and fine-grained passage entailment relationships.
2. Individual passage entailment details with quote provenance and redundancy flags.
3. Claim-level verification records with multi-source reasoning, disagreements, and explainable justifications.
4. Composite claim verification summary and grounding metrics for research reports.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class VerificationStatus(str, Enum):
    """Categorical semantic verification outcome for an individual research claim.

    NOTE: These classifications reflect evidential assessment outcomes based on
    the supplied passage corpus; they are NOT formal guarantees of absolute empirical truth.
    """

    SUPPORTED = "supported"  # Evidence directly supports the material substance of the claim
    PARTIALLY_SUPPORTED = "partially_supported"  # Evidence supports only some material components of the claim
    CONTRADICTED = "contradicted"  # Evidence directly conflicts with or refutes the claim assertion
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"  # Evidence discusses the topic/context but does not substantiate the claim
    UNVERIFIABLE = "unverifiable"  # Available evidence cannot be meaningfully evaluated (missing, empty, or unresolvable)

    @classmethod
    def from_string(cls, val: Any) -> "VerificationStatus":
        if isinstance(val, cls):
            return val
        cleaned = str(val).strip().lower().replace("-", "_").replace(" ", "_")
        for member in cls:
            if member.value == cleaned:
                return member
        return cls.UNVERIFIABLE


class EntailmentRelation(str, Enum):
    """Fine-grained directional relationship between a specific passage and a claim."""

    ENTAILS = "entails"  # Passage semantically entails the assertion
    PARTIALLY_ENTAILS = "partially_entails"  # Passage entails a subset of multi-part assertions
    CONTRADICTS = "contradicts"  # Passage explicitly refutes or states the opposite
    NEUTRAL_OR_INSUFFICIENT = "neutral_or_insufficient"  # Passage is topical/neutral without substantiation
    UNVERIFIABLE = "unverifiable"  # Text unavailable, empty, or corrupt


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


class PassageEntailmentDetail(BaseModel):
    """Detailed entailment evaluation between an individual evidence passage and a claim."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    evidence_id: str = Field(
        ...,
        min_length=1,
        description="Unique identifier of the evaluated EvidencePassage.",
    )
    citation_number: Optional[int] = Field(
        default=None,
        description="Sequential 1-based citation index in report bibliography, if linked.",
    )
    source_url: Optional[str] = Field(
        default=None,
        description="Canonical URL of web source, if available.",
    )
    source_title: Optional[str] = Field(
        default=None,
        description="Title or filename of the source document.",
    )
    source_domain: Optional[str] = Field(
        default=None,
        description="Host domain or vault identifier.",
    )
    relation: EntailmentRelation = Field(
        default=EntailmentRelation.NEUTRAL_OR_INSUFFICIENT,
        description="Semantic entailment relationship from passage to claim.",
    )
    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Calibrated confidence in the entailment classification [0.0, 1.0].",
    )
    is_redundant_source: bool = Field(
        default=False,
        description="True if passage was identified as an exact or near duplicate of another source.",
    )
    duplicate_of_id: Optional[str] = Field(
        default=None,
        description="Identifier of canonical passage if this source is duplicate/syndicated.",
    )
    matched_segment: Optional[str] = Field(
        default=None,
        description="Verifiable excerpt from the passage text underpinning the assessment.",
    )
    explanation: str = Field(
        default="",
        description="Clear, explainable breakdown of how the passage relates to the claim.",
    )


class ClaimVerificationRecord(BaseModel):
    """Comprehensive semantic verification outcome for an individual research claim."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    claim_id: str = Field(
        ...,
        min_length=1,
        description="Stable unique identifier of the evaluated claim.",
    )
    claim_text: str = Field(
        ...,
        min_length=1,
        description="Original claim assertion text, preserved verbatim without alteration.",
    )
    citation_numbers: List[int] = Field(
        default_factory=list,
        description="Citation markers linked to this claim in the report text.",
    )
    evidence_ids: List[str] = Field(
        default_factory=list,
        description="Evidence passage IDs associated with this claim.",
    )
    status: VerificationStatus = Field(
        default=VerificationStatus.UNVERIFIABLE,
        description="Overall verified entailment status.",
    )
    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Calibrated confidence score of the assessment [0.0, 1.0].",
    )
    supported_aspects: List[str] = Field(
        default_factory=list,
        description="Sub-clauses or factual assertions directly substantiated by evidence.",
    )
    unsupported_aspects: List[str] = Field(
        default_factory=list,
        description="Sub-clauses or assertions lacking evidential support in the corpus.",
    )
    contradicted_aspects: List[str] = Field(
        default_factory=list,
        description="Sub-clauses or assertions directly opposed by contradictory evidence.",
    )
    supporting_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Passage IDs that substantiate or partially substantiate the claim.",
    )
    contradicting_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Passage IDs that conflict with or refute the claim.",
    )
    independent_supporting_sources_count: int = Field(
        default=0,
        ge=0,
        description="Count of distinct, non-duplicate domains or vault documents corroborating the claim.",
    )
    has_source_disagreement: bool = Field(
        default=False,
        description="True if both supporting and contradicting evidence passages exist in the corpus.",
    )
    explanation: str = Field(
        default="",
        description="Transparent, human-readable justification grounded strictly in supplied evidence.",
    )
    limitations: List[str] = Field(
        default_factory=list,
        description="Explicit caveats, uncertainty notes, or scoping boundaries.",
    )
    passage_entailments: List[PassageEntailmentDetail] = Field(
        default_factory=list,
        description="Passage-by-passage entailment records.",
    )


StatementCategory = Literal[
    "factual",
    "numerical",
    "comparative",
    "causal",
    "analytical_interpretation",
    "calculated_result",
    "conditional_conclusion",
    "hypothesis",
    "recommendation",
    "uncertainty_or_deficit",
]

StatementVerificationOutcome = Literal[
    "supported",
    "partially_supported",
    "contradicted",
    "insufficient_evidence",
    "citation_mismatch",
    "scope_mismatch",
    "numerical_mismatch",
    "unverifiable",
    "not_applicable",
]

VerificationMethodLabel = Literal[
    "deterministic_structural",
    "deterministic_numerical",
    "deterministic_lexical",
    "provider_assisted_semantic",
    "mixed",
    "partial",
    "unavailable",
]

CorrectionCategory = Literal[
    "none",
    "correct_value",
    "restore_unit",
    "restore_qualification",
    "narrow_generalization",
    "downgrade_causal",
    "reassociate_citation",
    "mark_contradiction",
    "mark_insufficient",
    "remove_unsupported",
    "replace_grounded",
]


class ReportStatementTarget(BaseModel):
    """Inventory entry for one material statement extracted from an actual ResearchReport."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    statement_id: str = Field(..., min_length=1, max_length=120)
    section_id: str = Field(..., min_length=1, max_length=120)
    section_type: str = Field(default="body", max_length=80)
    location: str = Field(default="", max_length=200)
    statement_text: str = Field(..., min_length=1)
    statement_category: StatementCategory = Field(default="factual")
    materiality: Literal["high", "medium", "low"] = Field(default="high")
    claim_ids: List[str] = Field(default_factory=list)
    analytical_finding_ids: List[str] = Field(default_factory=list)
    calculation_ids: List[str] = Field(default_factory=list)
    evidence_ids: List[str] = Field(default_factory=list)
    citation_numbers: List[int] = Field(default_factory=list)
    paragraph_index: Optional[int] = Field(default=None)


class ReportStatementVerificationRecord(BaseModel):
    """Structured verification result for a material ResearchReport statement."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    statement_id: str = Field(..., min_length=1, max_length=120)
    section_id: str = Field(..., min_length=1, max_length=120)
    section_type: str = Field(default="body", max_length=80)
    location: str = Field(default="", max_length=200)
    statement_text: str = Field(..., min_length=1)
    statement_category: StatementCategory = Field(default="factual")
    materiality: Literal["high", "medium", "low"] = Field(default="high")
    outcome: StatementVerificationOutcome = Field(default="unverifiable")
    verification_method: VerificationMethodLabel = Field(default="deterministic_lexical")
    supporting_evidence_ids: List[str] = Field(default_factory=list)
    opposing_evidence_ids: List[str] = Field(default_factory=list)
    citation_numbers: List[int] = Field(default_factory=list)
    discrepancy_details: List[str] = Field(default_factory=list)
    reason: str = Field(default="", max_length=600)
    recommended_action: CorrectionCategory = Field(default="none")
    context_truncated: bool = Field(default=False)
    resource_limited: bool = Field(default=False)
    verified_quotations: List[str] = Field(default_factory=list)


class CalculationVerificationRecord(BaseModel):
    """Verification outcome for one CalculationRecord against source inputs and deterministic recomputation."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    calculation_id: str = Field(..., min_length=1, max_length=120)
    operation: str = Field(default="", max_length=80)
    verified: bool = Field(default=False)
    recomputed_value: Optional[float] = Field(default=None)
    reported_value: Optional[float] = Field(default=None)
    inputs_verified: bool = Field(default=False)
    units_compatible: bool = Field(default=False)
    conditions_compatible: bool = Field(default=True)
    discrepancies: List[str] = Field(default_factory=list)
    status: StatementVerificationOutcome = Field(default="unverifiable")


class ObjectiveFulfillmentRecord(BaseModel):
    """Assessment of whether the verified final report fulfills an original ResearchIntent requirement."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    objective_id: str = Field(..., min_length=1, max_length=120)
    requirement_text: str = Field(..., min_length=1, max_length=500)
    category: str = Field(default="objective", max_length=80)
    fulfilled: Literal["fulfilled", "partially_fulfilled", "unfulfilled", "contradicted"] = Field(
        default="unfulfilled"
    )
    missing_aspects: List[str] = Field(default_factory=list)
    reason: str = Field(default="", max_length=400)


class ClaimVerificationSummary(BaseModel):
    """Complete summary of semantic claim and report-statement verification across a research report."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    verification_id: str = Field(
        default_factory=lambda: f"scv_{uuid.uuid4().hex[:12]}",
        min_length=1,
        description="Globally unique identifier for this verification execution run.",
    )
    verification_timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when semantic verification was performed.",
    )
    total_claims_assessed: int = Field(
        default=0,
        ge=0,
        description="Total number of atomic claims evaluated.",
    )
    total_statements_assessed: int = Field(
        default=0,
        ge=0,
        description="Total number of material report statements evaluated across executive summary, body, tables, and conclusions.",
    )
    status_distribution: Dict[str, int] = Field(
        default_factory=lambda: {
            "supported": 0,
            "partially_supported": 0,
            "contradicted": 0,
            "insufficient_evidence": 0,
            "unverifiable": 0,
        },
        description="Count of claims categorized under each verification status.",
    )
    statement_status_distribution: Dict[str, int] = Field(
        default_factory=dict,
        description="Count of material report statements under each verification outcome.",
    )
    overall_grounding_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Weighted grounding ratio (supported + 0.5 * partially_supported) / total [0.0, 1.0].",
    )
    semantic_citation_support_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Proportion of verified material statements with semantically supporting cited evidence [0.0, 1.0].",
    )
    contradiction_rate: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Proportion of claims exhibiting direct evidential contradiction [0.0, 1.0].",
    )
    multi_source_corroboration_rate: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Proportion of supported claims reinforced by >=2 independent sources [0.0, 1.0].",
    )
    verification_mode: Literal[
        "deterministic_offline",
        "provider_assisted",
        "fallback_deterministic",
        "mixed",
        "unavailable",
    ] = Field(
        default="deterministic_offline",
        description="Actual execution mode utilized for entailment reasoning.",
    )
    verification_methods_executed: List[str] = Field(
        default_factory=list,
        description="Distinct verification methods actually executed during verification.",
    )
    verification_sufficiency_outcome: str = Field(
        default="unassessed",
        max_length=80,
        description="Conceptual sufficiency classification reflecting verified report state and resource limits.",
    )
    report_content_hash: str = Field(
        default="",
        max_length=64,
        description="SHA-256 content hash of the exact report version this verification summary describes.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Non-fatal diagnostic notices, fallback alerts, or unresolvable citation warnings.",
    )
    claim_records: List[ClaimVerificationRecord] = Field(
        default_factory=list,
        description="Individual claim verification records.",
    )
    statement_records: List[ReportStatementVerificationRecord] = Field(
        default_factory=list,
        description="Material report statement verification records across sections, tables, summaries, and conclusions.",
    )
    calculation_verifications: List[CalculationVerificationRecord] = Field(
        default_factory=list,
        description="Reproducibility and input-provenance checks for deterministic calculations.",
    )
    cross_section_inconsistencies: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Material contradictions or inconsistencies across report sections.",
    )
    objective_fulfillment: List[ObjectiveFulfillmentRecord] = Field(
        default_factory=list,
        description="Original research-objective fulfillment evaluations grounded in verified report statements.",
    )
    revision_summary: Dict[str, Any] = Field(
        default_factory=dict,
        description="Bounded targeted report correction rounds, changed statement IDs, and stopping reason.",
    )

    @field_validator("verification_timestamp")
    @classmethod
    def ensure_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v
