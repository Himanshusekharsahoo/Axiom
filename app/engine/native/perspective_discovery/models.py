"""AXIOM Native Perspective Discovery Data Models.

Provides strongly typed, Pydantic v2 data models for domain classification,
candidate perspectives, epistemic stance classification, audit provenance,
and perspective sets.
"""

from enum import Enum
import time
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


class EpistemicStance(str, Enum):
    """Epistemic stance adopted by an investigative perspective."""

    ANALYTICAL = "analytical"
    SKEPTICAL = "skeptical"
    STRATEGIC = "strategic"
    PRACTITIONER = "practitioner"
    EMPIRICAL = "empirical"
    THEORETICAL = "theoretical"


class ResearchDomain(str, Enum):
    """Categorized research domain for heuristic context framing."""

    HEALTHCARE_AND_MEDICINE = "healthcare_and_medicine"
    FINANCE_AND_ECONOMICS = "finance_and_economics"
    EDUCATION_AND_LEARNING = "education_and_learning"
    TECHNOLOGY = "technology"
    SCIENCE_AND_RESEARCH = "science_and_research"
    BUSINESS_AND_MANAGEMENT = "business_and_management"
    POLICY_AND_GOVERNANCE = "policy_and_governance"
    ENVIRONMENT_AND_SUSTAINABILITY = "environment_and_sustainability"
    SOCIETY_AND_HUMANITIES = "society_and_humanities"
    GENERAL_RESEARCH = "general_research"

    # Backward compatibility aliases
    SCIENCE_AND_MEDICINE = "healthcare_and_medicine"
    LAW_AND_PUBLIC_POLICY = "policy_and_governance"
    TECHNOLOGY_AND_SOFTWARE = "technology"
    GENERAL_AND_INTERDISCIPLINARY = "general_research"

    @classmethod
    def _missing_(cls, value: object):
        val_str = str(value).strip().lower()
        alias_map = {
            "science_and_medicine": cls.HEALTHCARE_AND_MEDICINE,
            "science and medicine": cls.HEALTHCARE_AND_MEDICINE,
            "healthcare": cls.HEALTHCARE_AND_MEDICINE,
            "medicine": cls.HEALTHCARE_AND_MEDICINE,
            "law_and_public_policy": cls.POLICY_AND_GOVERNANCE,
            "law and public policy": cls.POLICY_AND_GOVERNANCE,
            "policy": cls.POLICY_AND_GOVERNANCE,
            "technology_and_software": cls.TECHNOLOGY,
            "software": cls.TECHNOLOGY,
            "science_and_research": cls.SCIENCE_AND_RESEARCH,
            "science": cls.SCIENCE_AND_RESEARCH,
            "business": cls.BUSINESS_AND_MANAGEMENT,
            "education": cls.EDUCATION_AND_LEARNING,
            "environment": cls.ENVIRONMENT_AND_SUSTAINABILITY,
            "general_and_interdisciplinary": cls.GENERAL_RESEARCH,
            "general": cls.GENERAL_RESEARCH,
        }
        return alias_map.get(val_str)


class EvidenceType(str, Enum):
    """Epistemological status distinguishing generated hypotheses from verified evidence."""

    GENERATED_HYPOTHESIS = "generated_hypothesis"
    EVIDENCE_SUPPORTED = "evidence_supported"
    DOMAIN_HEURISTIC = "domain_heuristic"
    SYNTHETIC_FALLBACK = "synthetic_fallback"


class PerspectiveDiscoveryError(Exception):
    """Base exception for all perspective discovery operations."""


    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class PerspectiveDiscoveryValidationError(PerspectiveDiscoveryError, ValueError):
    """Raised when perspective input data fails validation."""


class PerspectiveDiscoveryTimeoutError(PerspectiveDiscoveryError, TimeoutError):
    """Raised when perspective discovery exceeds configured timeout limits."""


class PerspectiveDiscoveryProviderError(PerspectiveDiscoveryError):
    """Raised when upstream LLM or embedding provider fails or returns unparseable output."""


class PerspectiveDiscoveryCancelledError(PerspectiveDiscoveryError):
    """Raised when perspective discovery execution is cancelled via token."""


class PerspectiveProvenanceItem(BaseModel):
    """Audit provenance capturing origin, generator metadata, and hypothesis classification."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    source: str = Field(
        ...,
        min_length=1,
        description="Source identifier (e.g. 'llm_generation', 'synthetic_fallback', 'domain_heuristic').",
    )
    generator_id: str = Field(
        default="axiom_native_perspective_v1",
        min_length=1,
        description="System or component identifier generating the perspective.",
    )
    model_id: Optional[str] = Field(
        default=None,
        description="Underlying LLM model identifier if LLM-generated.",
    )
    is_synthetic: bool = Field(
        default=False,
        description="Explicit flag: True if perspective was generated via deterministic synthetic fallback.",
    )
    evidence_type: EvidenceType = Field(
        default=EvidenceType.GENERATED_HYPOTHESIS,
        description="Distinguishes generated hypotheses from evidence-supported research directions.",
    )
    timestamp: float = Field(
        default_factory=time.time,
        description="Unix timestamp when this provenance entry was recorded.",
    )
    notes: Optional[str] = Field(
        default=None,
        description="Human-readable provenance or disclaimer notes.",
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Arbitrary execution metadata (token counts, prompt version, etc.).",
    )


class DomainProfile(BaseModel):
    """Domain profile inferred via deterministic heuristic classification."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    domain: ResearchDomain = Field(
        ...,
        description="Classified research domain.",
    )
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Heuristic classification confidence [0.0, 1.0].",
    )
    detected_keywords: List[str] = Field(
        default_factory=list,
        description="Normalized keywords detected during classification.",
    )
    detected_dimensions: List[str] = Field(
        default_factory=list,
        description="Explicit topic-level dimensions or sub-aspects detected in research query.",
    )
    research_dimensions: List[str] = Field(
        default_factory=list,
        description="Domain-specific research dimensions.",
    )
    classification_method: str = Field(
        default="deterministic_keyword_heuristic",
        description="Algorithm used for domain identification.",
    )
    heuristic_notes: str = Field(
        default="Deterministic heuristic classification. Not equivalent to verified domain expertise.",
        description="Disclaimer confirming heuristic nature of domain classification.",
    )


class PerspectiveItem(BaseModel):
    """Individual candidate perspective representing an investigative angle."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    role_name: str = Field(
        ...,
        min_length=2,
        max_length=120,
        description="Perspective title or investigator role name.",
    )
    role_description: str = Field(
        ...,
        min_length=10,
        max_length=1000,
        description="Detailed mandate and investigative scope of the perspective.",
    )
    epistemic_stance: EpistemicStance = Field(
        ...,
        description="Epistemic stance adopted by this perspective.",
    )
    core_investigative_questions: List[str] = Field(
        ...,
        min_length=1,
        max_length=10,
        description="Primary inquiry questions formulated from this angle.",
    )
    suggested_search_keywords: List[str] = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Targeted retrieval keywords suggested for this perspective.",
    )
    provenance: PerspectiveProvenanceItem = Field(
        ...,
        description="Full provenance record for this perspective.",
    )
    confidence_score: float = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        description="Heuristic or model-estimated generation confidence. Not verified factual confidence.",
    )
    is_hypothesis: bool = Field(
        default=True,
        description="True if perspective represents an exploratory hypothesis rather than empirical evidence.",
    )

    @field_validator("role_name", "role_description", mode="before")
    @classmethod
    def strip_text(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("Role fields must be string values.")
        stripped = value.strip()
        if not stripped:
            raise ValueError("Role fields cannot be empty or whitespace only.")
        return stripped

    @field_validator("core_investigative_questions", "suggested_search_keywords", mode="before")
    @classmethod
    def clean_string_list(cls, values: Any) -> List[str]:
        if not isinstance(values, list):
            raise ValueError("Must be a list of non-empty strings.")
        cleaned = [str(v).strip() for v in values if str(v).strip()]
        if not cleaned:
            raise ValueError("List must contain at least one non-empty string.")
        return cleaned

    def to_persona_string(self) -> str:
        """Render legacy string representation compatible with Stanford STORM personas."""
        return f"{self.role_name}: {self.role_description}"


class PerspectiveSet(BaseModel):
    """Complete, evaluated set of selected diverse perspectives for a research topic."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    topic: str = Field(
        ...,
        min_length=1,
        max_length=100_000,
        description="Subject or research topic.",
    )
    domain_profile: DomainProfile = Field(
        ...,
        description="Heuristic domain profile determined for the topic.",
    )
    perspectives: List[PerspectiveItem] = Field(
        default_factory=list,
        description="Selected diverse candidate perspectives.",
    )
    total_candidates_considered: int = Field(
        default=0,
        ge=0,
        description="Total candidates evaluated before filtering and MMR selection.",
    )
    selection_strategy: str = Field(
        default="mmr",
        description="Selection algorithm used (e.g. 'mmr').",
    )
    redundancy_threshold_used: float = Field(
        default=0.85,
        ge=0.0,
        le=1.0,
        description="Redundancy threshold applied during diversity filtering.",
    )
    similarity_method_used: str = Field(
        default="lexical",
        description="Similarity scoring method ('embedding_cosine' or 'lexical_jaccard').",
    )
    diversity_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Mean pairwise dissimilarity score [0.0, 1.0].",
    )
    created_at: float = Field(
        default_factory=time.time,
        description="Unix timestamp when this perspective set was assembled.",
    )

    @field_validator("topic", mode="before")
    @classmethod
    def validate_topic(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("Topic must be a string.")
        stripped = value.strip()
        if not stripped:
            raise ValueError("Topic cannot be empty or whitespace only.")
        return stripped
