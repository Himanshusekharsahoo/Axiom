"""AXIOM Native Evidence Quality and Citation Integrity Data Models.

Defines strongly typed, Pydantic v2 data models for:
1. Evidence completeness metrics and missing-data tracking.
2. Transparent source credibility and provenance classification.
3. Source redundancy and independent corroboration structures.
4. Citation-to-claim traceability, orphaned citations, and grounding audits.
5. Perspective evidence coverage distributions.
6. Unified, deterministic composite evidence quality assessments.
"""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Literal, Optional, Sequence, Set
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SourceProvenanceClassification(str, Enum):
    """Classification of evidence origin based on objective provenance signals.

    NOTE: This classification categorizes publishing channel types based on
    verifiable domain and vault attributes; it does NOT assert factual inerrancy.
    """

    PRIMARY = "primary"  # Peer-reviewed journal, academic repository, gov/institutional scientific data
    SECONDARY = "secondary"  # Established news, professional periodicals, encyclopedic references
    LOCAL_VAULT = "local_vault"  # Tenant-isolated workspace document repository
    INDETERMINATE = "indeterminate"  # General web or unclassified source without verified institutional provenance


class RedundancyClassification(str, Enum):
    """Categorization of source independence, near-duplication, or exact repetition."""

    CANONICAL = "canonical"  # Unique source passage representing the primary reference
    EXACT_DUPLICATE = "exact_duplicate"  # Identical URL or exact cryptographic content hash
    NEAR_DUPLICATE_CONTENT = "near_duplicate_content"  # High lexical overlap (Jaccard >= 0.85) from potentially same wire/syndication
    INDEPENDENT_CORROBORATION = "independent_corroboration"  # Distinct origin/domain confirming or reinforcing findings


# ---------------------------------------------------------------------------
# Dimension Models
# ---------------------------------------------------------------------------


class EvidenceCompletenessMetrics(BaseModel):
    """Evaluates presence and sufficiency of essential traceability attributes."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    has_url_or_doc_id: bool = Field(
        ...,
        description="True if passage has a resolvable web URL or workspace document UUID.",
    )
    has_title: bool = Field(
        ...,
        description="True if passage has a meaningful non-default title.",
    )
    content_length: int = Field(
        ...,
        ge=0,
        description="Total character count of the passage text.",
    )
    content_substance_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Graduated score based on extract substance (0.0 for <50 chars, 0.5 for 50-150 chars, 1.0 for >=150 chars).",
    )
    has_retrieval_query: bool = Field(
        ...,
        description="True if originating retrieval query was recorded.",
    )
    has_publication_date: bool = Field(
        ...,
        description="True if source publication date was successfully extracted.",
    )
    completeness_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Normalized weighted completeness score [0.0, 1.0].",
    )
    missing_fields: List[str] = Field(
        default_factory=list,
        description="List of traceability fields absent from the source passage.",
    )


class EvidencePassageQuality(BaseModel):
    """Multi-dimensional quality and traceability assessment for a single evidence passage."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    evidence_id: str = Field(
        ...,
        min_length=1,
        description="Unique identifier of the evaluated EvidencePassage.",
    )
    source_identifier: str = Field(
        default="unknown_source",
        description="Canonical URL or document/chunk identifier.",
    )
    source_origin: Literal["local_document", "web", "unknown"] = Field(
        default="unknown",
        description="General origin medium.",
    )
    completeness: EvidenceCompletenessMetrics = Field(
        ...,
        description="Traceability and metadata completeness metrics.",
    )
    source_classification: SourceProvenanceClassification = Field(
        default=SourceProvenanceClassification.INDETERMINATE,
        description="Objective provenance classification.",
    )
    traceability_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Source credibility and domain traceability score [0.0, 1.0].",
    )
    redundancy_status: RedundancyClassification = Field(
        default=RedundancyClassification.CANONICAL,
        description="Redundancy vs independent corroboration role.",
    )
    duplicate_of_id: Optional[str] = Field(
        default=None,
        description="Evidence ID of the canonical passage if this is a duplicate.",
    )
    cluster_size: int = Field(
        default=1,
        ge=1,
        description="Number of duplicate or near-duplicate passages grouped under this source.",
    )
    passage_quality_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Composite passage quality score [0.0, 1.0].",
    )
    quality_tier: Literal["high", "adequate", "marginal", "insufficient"] = Field(
        default="adequate",
        description="Categorical tier: high (>=0.75), adequate (>=0.50), marginal (>=0.30), insufficient (<0.30).",
    )
    quality_notes: List[str] = Field(
        default_factory=list,
        description="Transparent, human-readable justification notes.",
    )


class CitationIntegrityAudit(BaseModel):
    """Comprehensive citation-to-claim audit for research reports and synthesis."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    total_citations: int = Field(
        default=0,
        ge=0,
        description="Total bibliographic references in the report.",
    )
    resolved_citations_count: int = Field(
        default=0,
        ge=0,
        description="Citation markers in body text successfully resolved to registered references.",
    )
    malformed_citations_count: int = Field(
        default=0,
        ge=0,
        description="Count of malformed citation markers or out-of-bounds references.",
    )
    orphaned_citations: List[int] = Field(
        default_factory=list,
        description="Citation numbers present in bibliography but never cited in any paragraph.",
    )
    missing_in_bibliography: List[int] = Field(
        default_factory=list,
        description="Citation numbers appearing in inline markers but missing from references section.",
    )
    unreferenced_evidence_ids: List[str] = Field(
        default_factory=list,
        description="Retrieved evidence passage IDs that were not cited in the final report.",
    )
    unsupported_claim_ids: List[str] = Field(
        default_factory=list,
        description="Synthesized atomic claim IDs lacking supporting citation references in the report.",
    )
    contested_claims_missing_opposition: List[str] = Field(
        default_factory=list,
        description="Contested claims cited without including opposing evidence citations.",
    )
    grounded_claims_ratio: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Proportion of synthesized claims substantiated by cited evidence [0.0, 1.0].",
    )
    citation_traceability_score: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Normalized citation integrity and resolution score [0.0, 1.0].",
    )
    integrity_notes: List[str] = Field(
        default_factory=list,
        description="Audit observations and citation health diagnostic notices.",
    )
    applicability_status: Literal["assessed", "not_applicable_empty"] = Field(
        default="assessed",
        description="Distinguishes assessed citation integrity from empty/not-applicable collections.",
    )


class PerspectiveEvidenceCoverage(BaseModel):
    """Evidence distribution and quality across an investigated perspective stance."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    stance_name: str = Field(
        ...,
        description="Name or label of the epistemic perspective stance.",
    )
    passages_count: int = Field(
        default=0,
        ge=0,
        description="Number of evidence passages retrieved under this perspective.",
    )
    average_quality_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Average passage quality score for evidence in this perspective.",
    )
    coverage_tier: Literal["comprehensive", "adequate", "sparse", "absent"] = Field(
        default="sparse",
        description="Coverage tier: comprehensive (>=4 passages, avg >=0.6), adequate (>=2), sparse (1), absent (0).",
    )


# ---------------------------------------------------------------------------
# Composite Assessment Model
# ---------------------------------------------------------------------------


class EvidenceQualityAssessment(BaseModel):
    """Complete, deterministic evidence quality and citation integrity assessment report."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    assessment_id: str = Field(
        default_factory=lambda: f"eqa_{uuid.uuid4().hex[:12]}",
        min_length=1,
        description="Globally unique identifier for this quality assessment.",
    )
    assessment_timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when the assessment was executed.",
    )
    overall_evidence_quality_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Aggregated evidence quality score across all evaluated passages [0.0, 1.0].",
    )
    citation_integrity_score: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Aggregated citation resolution, claim grounding, and reference consistency score [0.0, 1.0].",
    )
    composite_reliability_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Harmonic composite score combining evidence quality and citation integrity [0.0, 1.0].",
    )
    corroboration_index: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Proportion of evidence claims corroborated by 2+ independent sources [0.0, 1.0].",
    )
    total_passages_evaluated: int = Field(
        default=0,
        ge=0,
        description="Total number of evidence passages evaluated.",
    )
    quality_distribution: Dict[str, int] = Field(
        default_factory=lambda: {"high": 0, "adequate": 0, "marginal": 0, "insufficient": 0},
        description="Breakdown of passages across quality tiers.",
    )
    source_classification_counts: Dict[str, int] = Field(
        default_factory=lambda: {"primary": 0, "secondary": 0, "local_vault": 0, "indeterminate": 0},
        description="Count of sources by provenance classification.",
    )
    redundancy_summary: Dict[str, int] = Field(
        default_factory=lambda: {"canonical_unique": 0, "exact_duplicates": 0, "near_duplicates": 0, "corroborating_sources": 0},
        description="Summary of redundancy and independent corroboration relationships.",
    )
    perspective_coverage: Dict[str, PerspectiveEvidenceCoverage] = Field(
        default_factory=dict,
        description="Evidence volume and quality coverage mapped by perspective stance.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Non-fatal diagnostic warnings or missing-metadata alerts.",
    )
    passage_assessments: Dict[str, EvidencePassageQuality] = Field(
        default_factory=dict,
        description="Individual passage assessments keyed by evidence_id.",
    )
    citation_audit: Optional[CitationIntegrityAudit] = Field(
        default=None,
        description="Detailed citation integrity and claim-to-source traceability audit.",
    )
    applicability_status: Literal["assessed", "not_applicable_empty"] = Field(
        default="assessed",
        description="Distinguishes assessed evidence quality from empty/not-applicable collections.",
    )
    semantic_verification_integrated: bool = Field(
        default=False,
        description="True when semantic claim/statement verification outcomes were incorporated.",
    )
    semantic_citation_support_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Distinct semantic citation support ratio [0.0, 1.0] (separate from structural traceability).",
    )
    quality_dimensions: Dict[str, Any] = Field(
        default_factory=dict,
        description="Disaggregated Phase 05 quality dimensions with explicit denominators and applicability.",
    )
    research_quality_outcome: str = Field(
        default="unassessed",
        max_length=80,
        description="Conceptual quality outcome distinguishing completion from evidential sufficiency.",
    )

    @field_validator("assessment_timestamp")
    @classmethod
    def ensure_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v
