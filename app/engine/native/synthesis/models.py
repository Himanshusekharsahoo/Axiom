"""AXIOM Native Knowledge Synthesis and Claim Validation Data Models.

Defines strongly typed, Pydantic v2 data models for atomic claims, claim-evidence links,
validation outcomes, structured knowledge sections, synthesized research knowledge,
and synthesis error hierarchies.
"""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Literal, Optional, Sequence, Set, Union
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.exceptions import AppError
from app.engine.native.evidence.models import ContradictionGroup, EvidencePassage, EvidenceSource
from app.engine.native.perspective_discovery.models import EpistemicStance


# ---------------------------------------------------------------------------
# Exceptions Hierarchy
# ---------------------------------------------------------------------------


class SynthesisError(AppError):
    """Base exception for native knowledge synthesis and claim validation operations."""

    def __init__(
        self,
        detail: str = "Synthesis processing error",
        error_code: str = "SYNTHESIS_ERROR",
        status_code: int = 500,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=status_code,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class SynthesisValidationError(SynthesisError, ValueError):
    """Raised when synthesis contracts, parameters, or evidence references fail validation."""

    def __init__(
        self,
        detail: str = "Synthesis validation failed",
        error_code: str = "SYNTHESIS_VALIDATION_ERROR",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=422,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class SynthesisExecutionError(SynthesisError):
    """Raised when underlying extraction, linking, or validation fails catastrophically."""

    def __init__(
        self,
        detail: str = "Synthesis execution failed",
        error_code: str = "SYNTHESIS_EXECUTION_ERROR",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=502,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class SynthesisTimeoutError(SynthesisError, TimeoutError):
    """Raised when synthesis execution exceeds the configured timeout budget."""

    def __init__(
        self,
        detail: str = "Synthesis operation timed out",
        error_code: str = "SYNTHESIS_TIMEOUT",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=504,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class SynthesisCancelledError(SynthesisError):
    """Raised when synthesis execution is aborted via cancellation token."""

    def __init__(
        self,
        detail: str = "Synthesis operation was cancelled",
        error_code: str = "SYNTHESIS_CANCELLED",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=499,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class ClaimType(str, Enum):
    """Classification of an atomic assertion's epistemological nature."""

    EMPIRICAL = "empirical"
    STATISTICAL = "statistical"
    DESCRIPTIVE = "descriptive"
    CAUSAL = "causal"
    COMPARATIVE = "comparative"
    INTERPRETIVE = "interpretive"
    HYPOTHESIS = "hypothesis"
    OPINION = "opinion"

    @classmethod
    def from_string(cls, val: Any) -> "ClaimType":
        if isinstance(val, cls):
            return val
        cleaned = str(val).strip().lower().replace("-", "_").replace(" ", "_")
        for member in cls:
            if member.value == cleaned:
                return member
        raise SynthesisValidationError(
            f"Invalid claim_type: '{val}'. Expected one of: {[m.value for m in cls]}."
        )


class ClaimRelationship(str, Enum):
    """Relationship between an atomic claim and an evidence passage."""

    SUPPORTS = "supports"
    OPPOSES = "opposes"
    CONTEXTUAL = "contextual"
    MENTIONS = "mentions"
    INSUFFICIENT = "insufficient"

    @classmethod
    def from_string(cls, val: Any) -> "ClaimRelationship":
        if isinstance(val, cls):
            return val
        cleaned = str(val).strip().lower().replace("-", "_").replace(" ", "_")
        for member in cls:
            if member.value == cleaned:
                return member
        raise SynthesisValidationError(
            f"Invalid claim relationship: '{val}'. Expected one of: {[m.value for m in cls]}."
        )


class ClaimValidationStatus(str, Enum):
    """Validation outcome for an individual atomic claim."""

    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    CONTESTED = "contested"
    UNSUPPORTED = "unsupported"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    UNASSESSED = "unassessed"

    @classmethod
    def from_string(cls, val: Any) -> "ClaimValidationStatus":
        if isinstance(val, cls):
            return val
        cleaned = str(val).strip().lower().replace("-", "_").replace(" ", "_")
        for member in cls:
            if member.value == cleaned:
                return member
        raise SynthesisValidationError(
            f"Invalid validation status: '{val}'. Expected one of: {[m.value for m in cls]}."
        )


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


class AtomicClaim(BaseModel):
    """Represents one independently assessable factual or analytical assertion."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    claim_id: str = Field(
        default_factory=lambda: f"claim_{uuid.uuid4().hex[:12]}",
        min_length=1,
        description="Unique identifier for the atomic claim.",
    )
    claim_text: str = Field(
        ...,
        min_length=5,
        max_length=2000,
        description="Clear, independently assessable factual or analytical assertion.",
    )
    claim_type: ClaimType = Field(
        default=ClaimType.DESCRIPTIVE,
        description="Classification of assertion nature (empirical, statistical, etc.).",
    )
    topic: str = Field(
        ...,
        min_length=2,
        max_length=500,
        description="Core subject or thematic area of the claim.",
    )
    perspective_stance: Optional[EpistemicStance] = Field(
        default=None,
        description="Epistemic stance associated with this claim.",
    )
    evidence_ids: List[str] = Field(
        default_factory=list,
        description="Identifiers of all evidence passages linked to or originating this claim.",
    )
    supporting_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Evidence passage IDs that directly or partially support the claim.",
    )
    opposing_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Evidence passage IDs that challenge or contradict the claim.",
    )
    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Assessed confidence in claim validity [0.0, 1.0].",
    )
    validation_status: ClaimValidationStatus = Field(
        default=ClaimValidationStatus.UNASSESSED,
        description="Current validation state of the claim.",
    )
    uncertainty: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Assessed epistemic uncertainty [0.0 = minimal, 1.0 = high].",
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Audit provenance, extraction source metadata, and evaluation notes.",
    )

    @field_validator("claim_text", "topic", mode="before")
    @classmethod
    def strip_text(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise SynthesisValidationError("claim_text and topic must be non-empty strings.")
        return v.strip()

    @field_validator("claim_type", mode="before")
    @classmethod
    def validate_claim_type(cls, v: Any) -> ClaimType:
        return ClaimType.from_string(v)

    @field_validator("validation_status", mode="before")
    @classmethod
    def validate_validation_status(cls, v: Any) -> ClaimValidationStatus:
        return ClaimValidationStatus.from_string(v)


class ClaimEvidenceLink(BaseModel):
    """Represents the relationship between an atomic claim and a retrieved evidence passage."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    claim_id: str = Field(..., min_length=1, description="Target claim identifier.")
    evidence_id: str = Field(..., min_length=1, description="Referenced evidence passage identifier.")
    relationship: ClaimRelationship = Field(
        ...,
        description="Nature of the claim-evidence relationship.",
    )
    relevance: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Degree of relevance to the claim [0.0, 1.0].",
    )
    explanation: str = Field(
        ...,
        min_length=3,
        description="Explainable basis or justification for the relationship assignment.",
    )
    evaluation_method: str = Field(
        default="heuristic",
        description="Method used to establish link: 'heuristic', 'rule_based', or 'llm'.",
    )

    @field_validator("claim_id", "evidence_id", mode="before")
    @classmethod
    def strip_ids(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise SynthesisValidationError("claim_id and evidence_id must be non-empty strings.")
        return v.strip()

    @field_validator("relationship", mode="before")
    @classmethod
    def validate_rel(cls, v: Any) -> ClaimRelationship:
        return ClaimRelationship.from_string(v)

    @field_validator("explanation", mode="before")
    @classmethod
    def strip_explanation(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise SynthesisValidationError("Link explanation must be a non-empty string.")
        return v.strip()


class ClaimValidationResult(BaseModel):
    """Represents an individual claim's comprehensive validation outcome."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    claim_id: str = Field(..., min_length=1, description="Validated claim identifier.")
    validation_status: ClaimValidationStatus = Field(
        ...,
        description="Assigned validation status.",
    )
    supporting_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Evidence passage IDs confirming support.",
    )
    opposing_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Evidence passage IDs establishing opposition or conflict.",
    )
    evidence_coverage: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Degree to which the claim assertions are covered by evidence [0.0, 1.0].",
    )
    confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Calibrated validation confidence [0.0, 1.0].",
    )
    uncertainty: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Estimated epistemic uncertainty [0.0, 1.0].",
    )
    limitations: List[str] = Field(
        default_factory=list,
        description="Transparent caveats, missing data, or methodological constraints.",
    )
    explanation: str = Field(
        default="",
        description="Detailed audit justification for the validation outcome.",
    )
    validation_method: str = Field(
        default="heuristic",
        description="Method used: 'heuristic', 'rule_based', or 'llm'.",
    )

    @field_validator("claim_id", mode="before")
    @classmethod
    def strip_id(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise SynthesisValidationError("claim_id must be a non-empty string.")
        return v.strip()

    @field_validator("validation_status", mode="before")
    @classmethod
    def validate_status(cls, v: Any) -> ClaimValidationStatus:
        return ClaimValidationStatus.from_string(v)


FindingEpistemicCategory = Literal[
    "directly_supported_fact",
    "analytical_interpretation",
    "comparative_finding",
    "conditional_conclusion",
    "calculated_result",
    "plausible_hypothesis",
    "unresolved_disagreement",
    "insufficiently_supported",
]

CausalStrength = Literal[
    "none",
    "correlational",
    "mixed",
    "mechanistic_causal",
    "hypothesized",
]

AnalyticalRelationshipType = Literal[
    "supports",
    "compares",
    "contrasts",
    "contradicts",
    "qualifies",
    "computes_from",
    "depends_on",
    "answers_objective",
]


class CalculationInput(BaseModel):
    """Single traceable numeric input used by a deterministic calculation."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str = Field(..., min_length=1, max_length=120)
    value: float
    unit: str = Field(default="", max_length=64)
    entity: Optional[str] = Field(default=None, max_length=120)
    evidence_id: Optional[str] = Field(default=None, max_length=120)
    claim_id: Optional[str] = Field(default=None, max_length=120)
    condition: Optional[str] = Field(default=None, max_length=240)
    source_snippet: Optional[str] = Field(default=None, max_length=320)


class CalculationRecord(BaseModel):
    """Reproducible, evidence-linked deterministic calculation record."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    calculation_id: str = Field(
        default_factory=lambda: f"calc_{uuid.uuid4().hex[:10]}",
        min_length=1,
    )
    operation: str = Field(..., min_length=1, max_length=80)
    objective: str = Field(default="", max_length=300)
    metric_name: str = Field(default="", max_length=160)
    inputs: List[CalculationInput] = Field(default_factory=list)
    formula: str = Field(..., min_length=1, max_length=300)
    assumptions: List[str] = Field(default_factory=list)
    output_value: Optional[float] = Field(default=None)
    output_values: Dict[str, float] = Field(default_factory=dict)
    output_unit: str = Field(default="", max_length=64)
    rounding: str = Field(default="round(4)", max_length=40)
    evidence_ids: List[str] = Field(default_factory=list)
    claim_ids: List[str] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    is_conditional: bool = Field(default=False)


class ComparisonMatrixRow(BaseModel):
    """Comparable multi-entity matrix row preserving units, conditions, and missing cells."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    criterion: str = Field(..., min_length=1, max_length=200)
    unit: Optional[str] = Field(default=None, max_length=64)
    cells: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    comparability_notes: List[str] = Field(default_factory=list)
    comparable: bool = Field(default=True)


class AnalyticalFinding(BaseModel):
    """Structured higher-order analytical finding grounded in claims, evidence, and calculations."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    finding_id: str = Field(
        default_factory=lambda: f"af_{uuid.uuid4().hex[:10]}",
        min_length=1,
    )
    title: str = Field(..., min_length=2, max_length=300)
    summary: str = Field(..., min_length=5, max_length=2500)
    epistemic_category: FindingEpistemicCategory = Field(
        default="analytical_interpretation",
    )
    causal_strength: CausalStrength = Field(default="none")
    objective_ids: List[str] = Field(default_factory=list)
    supporting_claim_ids: List[str] = Field(default_factory=list)
    opposing_claim_ids: List[str] = Field(default_factory=list)
    supporting_evidence_ids: List[str] = Field(default_factory=list)
    opposing_evidence_ids: List[str] = Field(default_factory=list)
    calculation_ids: List[str] = Field(default_factory=list)
    conditions: List[str] = Field(default_factory=list)
    scope_differences: List[str] = Field(default_factory=list)
    comparison_entities: List[str] = Field(default_factory=list)
    comparison_matrix: List[ComparisonMatrixRow] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    uncertainty: Optional[str] = Field(default=None, max_length=600)
    limitations: List[str] = Field(default_factory=list)
    strategy_profile: str = Field(default="general_exploratory", max_length=80)
    is_provider_assisted: bool = Field(default=False)

    @field_validator("title", "summary", mode="before")
    @classmethod
    def strip_finding_text(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise SynthesisValidationError("AnalyticalFinding title and summary must be non-empty strings.")
        return v.strip()


class AnalyticalRelationship(BaseModel):
    """Explicit relationship connecting findings, claims, calculations, or objectives."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    relationship_id: str = Field(
        default_factory=lambda: f"arel_{uuid.uuid4().hex[:10]}",
        min_length=1,
    )
    source_finding_id: str = Field(..., min_length=1, max_length=120)
    target_id: str = Field(..., min_length=1, max_length=120)
    relationship_type: AnalyticalRelationshipType = Field(default="supports")
    rationale: str = Field(default="", max_length=500)
    evidence_ids: List[str] = Field(default_factory=list)


class KnowledgeSection(BaseModel):
    """Represents one structured research knowledge section."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    section_id: str = Field(
        default_factory=lambda: f"sec_{uuid.uuid4().hex[:8]}",
        min_length=1,
        description="Unique identifier for the knowledge section.",
    )
    title: str = Field(..., min_length=2, max_length=300, description="Section heading.")
    summary: str = Field(..., min_length=5, description="Synthesis summary of findings in this section.")
    section_purpose: str = Field(
        default="",
        max_length=500,
        description="Analytical purpose and scope of this knowledge section.",
    )
    objective_ids: List[str] = Field(
        default_factory=list,
        description="Research objective IDs addressed by this section.",
    )
    analytical_finding_ids: List[str] = Field(
        default_factory=list,
        description="IDs of higher-order analytical findings associated with this section.",
    )
    calculation_ids: List[str] = Field(
        default_factory=list,
        description="IDs of deterministic calculations supporting this section.",
    )
    claims: List[AtomicClaim] = Field(
        default_factory=list,
        description="Atomic claims organized within this section.",
    )
    supporting_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Aggregated supporting evidence passage IDs for this section.",
    )
    opposing_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Aggregated opposing evidence passage IDs for this section.",
    )
    perspective_stance: Optional[EpistemicStance] = Field(
        default=None,
        description="Epistemic stance characterizing this section, if stance-specific.",
    )
    uncertainties: List[str] = Field(
        default_factory=list,
        description="Documented uncertainties specific to this section.",
    )
    open_questions: List[str] = Field(
        default_factory=list,
        description="Unresolved questions pertaining to this section.",
    )

    @field_validator("title", "summary", mode="before")
    @classmethod
    def strip_text(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise SynthesisValidationError("title and summary must be non-empty strings.")
        return v.strip()


class SynthesizedKnowledge(BaseModel):
    """Final structured, traceable research output suitable for downstream report generation."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    knowledge_id: str = Field(
        default_factory=lambda: f"know_{uuid.uuid4().hex[:12]}",
        min_length=1,
        description="Globally unique identifier for this synthesized knowledge graph/document.",
    )
    research_plan_id: Optional[uuid.UUID] = Field(
        default=None,
        description="Reference to parent ResearchPlan UUID if available.",
    )
    research_objective: str = Field(
        ...,
        min_length=2,
        description="Core research question or objective that drove synthesis.",
    )
    sections: List[KnowledgeSection] = Field(
        default_factory=list,
        description="Thematically and perspectively organized knowledge sections.",
    )
    analytical_findings: List[AnalyticalFinding] = Field(
        default_factory=list,
        description="Structured analytical findings synthesized above atomic claims.",
    )
    analytical_relationships: List[AnalyticalRelationship] = Field(
        default_factory=list,
        description="Typed relationships across analytical findings, claims, calculations, and objectives.",
    )
    calculations: List[CalculationRecord] = Field(
        default_factory=list,
        description="Reproducible deterministic calculation records with full input/unit provenance.",
    )
    claims: List[AtomicClaim] = Field(
        default_factory=list,
        description="Comprehensive list of all extracted and validated atomic claims.",
    )
    claim_validations: Dict[str, ClaimValidationResult] = Field(
        default_factory=dict,
        description="Map from claim_id to its validation result.",
    )
    evidence_links: List[ClaimEvidenceLink] = Field(
        default_factory=list,
        description="Full claim-to-evidence graph links.",
    )
    contradictions: List[ContradictionGroup] = Field(
        default_factory=list,
        description="Contradiction groups detected or consumed from retrieval/evidence.",
    )
    unresolved_questions: List[str] = Field(
        default_factory=list,
        description="Identified research gaps and unanswered investigative questions.",
    )
    overall_confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Aggregate synthesis confidence [0.0, 1.0].",
    )
    limitations: List[str] = Field(
        default_factory=list,
        description="Transparent system, source, and methodology limitations.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Operational or audit warnings generated during synthesis.",
    )
    synthesis_metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Execution metadata, counts, provider status, and budget audit.",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of synthesis completion.",
    )

    @field_validator("research_objective", mode="before")
    @classmethod
    def strip_objective(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise SynthesisValidationError("research_objective must be a non-empty string.")
        return v.strip()

    @field_validator("created_at")
    @classmethod
    def ensure_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v

    def get_claim(self, claim_id: str) -> Optional[AtomicClaim]:
        """Retrieve a claim by its ID."""
        for c in self.claims:
            if c.claim_id == claim_id:
                return c
        return None

    def get_links_for_claim(self, claim_id: str) -> List[ClaimEvidenceLink]:
        """Retrieve all evidence links for a specific claim ID."""
        return [link for link in self.evidence_links if link.claim_id == claim_id]

    def total_claims_count(self) -> int:
        """Return total number of claims."""
        return len(self.claims)


# ---------------------------------------------------------------------------
# Reference Validation Utilities
# ---------------------------------------------------------------------------


def validate_claim_evidence_references(
    claims: Sequence[AtomicClaim],
    known_evidence_ids: Set[str],
) -> None:
    """Validate that all evidence IDs referenced in claims exist in the known evidence pool.

    Args:
        claims: Sequence of AtomicClaim instances to check.
        known_evidence_ids: Set of valid, known EvidencePassage evidence_id strings.

    Raises:
        SynthesisValidationError: If any claim cites an unknown evidence ID.
    """
    for claim in claims:
        all_referenced = set(claim.evidence_ids).union(claim.supporting_evidence_ids).union(claim.opposing_evidence_ids)
        for ev_id in all_referenced:
            if ev_id not in known_evidence_ids:
                raise SynthesisValidationError(
                    f"Claim '{claim.claim_id}' references nonexistent evidence ID '{ev_id}'.",
                    extra={"claim_id": claim.claim_id, "unknown_evidence_id": ev_id},
                )


def validate_evidence_links(
    links: Sequence[ClaimEvidenceLink],
    known_evidence_ids: Set[str],
    known_claim_ids: Optional[Set[str]] = None,
) -> None:
    """Validate that all evidence links reference known evidence IDs and claim IDs.

    Args:
        links: Sequence of ClaimEvidenceLink instances.
        known_evidence_ids: Set of valid evidence_id strings.
        known_claim_ids: Optional set of valid claim_id strings.

    Raises:
        SynthesisValidationError: If any link references an unknown ID.
    """
    for link in links:
        if link.evidence_id not in known_evidence_ids:
            raise SynthesisValidationError(
                f"Evidence link references nonexistent evidence ID '{link.evidence_id}'.",
                extra={"evidence_id": link.evidence_id},
            )
        if known_claim_ids is not None and link.claim_id not in known_claim_ids:
            raise SynthesisValidationError(
                f"Evidence link references nonexistent claim ID '{link.claim_id}'.",
                extra={"claim_id": link.claim_id},
            )
