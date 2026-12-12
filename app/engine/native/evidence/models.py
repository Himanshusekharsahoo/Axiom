"""AXIOM Native Evidence and Retrieval Data Models.

Defines strongly typed, Pydantic v2 data models for unified evidence passages,
source provenance, multi-dimensional evaluations, contradiction clusters, and collections.
"""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.exceptions import AppError
from app.engine.native.perspective_discovery.models import EpistemicStance


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class EvidenceError(AppError):
    """Base exception for native evidence and retrieval errors."""

    def __init__(
        self,
        detail: str = "Evidence processing error",
        error_code: str = "EVIDENCE_ERROR",
        status_code: int = 500,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=status_code,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class EvidenceValidationError(EvidenceError):
    """Raised when evidence contracts or parameters fail validation constraints."""

    def __init__(
        self,
        detail: str = "Evidence validation failed",
        error_code: str = "EVIDENCE_VALIDATION_ERROR",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=422,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


class RetrievalExecutionError(EvidenceError):
    """Raised when an underlying retrieval source fails catastrophically."""

    def __init__(
        self,
        detail: str = "Retrieval execution failed",
        error_code: str = "RETRIEVAL_EXECUTION_ERROR",
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            status_code=502,
            detail=detail,
            error_code=error_code,
            extra=extra,
        )


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SourceType(str, Enum):
    """Classification of the original retrieval source."""

    LOCAL_DOCUMENT = "local_document"
    WEB = "web"

    @classmethod
    def from_string(cls, val: Any) -> "SourceType":
        if isinstance(val, cls):
            return val
        cleaned = str(val).strip().lower().replace("-", "_")
        if cleaned in ("local", "local_document", "document", "doc", "vault"):
            return cls.LOCAL_DOCUMENT
        if cleaned in ("web", "web_search", "search", "internet", "url"):
            return cls.WEB
        raise EvidenceValidationError(
            f"Invalid source_type: '{val}'. Expected 'local_document' or 'web'."
        )


# ---------------------------------------------------------------------------
# Evidence Models
# ---------------------------------------------------------------------------


class EvidenceSource(BaseModel):
    """Fine-grained provenance and origin metadata for a retrieved passage."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    source_type: SourceType = Field(
        ...,
        description="Source category: 'local_document' or 'web'.",
    )
    document_id: Optional[uuid.UUID] = Field(
        default=None,
        description="UUID of local Document in workspace (if local_document).",
    )
    chunk_id: Optional[uuid.UUID] = Field(
        default=None,
        description="UUID of specific DocumentChunk (if local_document).",
    )
    workspace_id: Optional[uuid.UUID] = Field(
        default=None,
        description="Authorized workspace UUID for tenant isolation.",
    )
    project_id: Optional[uuid.UUID] = Field(
        default=None,
        description="Project UUID filter boundary.",
    )
    url: Optional[str] = Field(
        default=None,
        description="Canonical URL of web source (if web).",
    )
    title: str = Field(
        default="Untitled Source",
        min_length=1,
        max_length=500,
        description="Human-readable title or document filename.",
    )
    domain: Optional[str] = Field(
        default=None,
        description="Host domain extracted from URL or local repository identifier.",
    )
    retrieved_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when evidence was retrieved.",
    )
    publication_date: Optional[str] = Field(
        default=None,
        description="Published date string returned by source, if available.",
    )
    provenance_metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Sanitized provider and index metadata.",
    )

    @field_validator("source_type", mode="before")
    @classmethod
    def validate_source_type(cls, v: Any) -> SourceType:
        return SourceType.from_string(v)

    @field_validator("retrieved_at")
    @classmethod
    def ensure_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v

    @field_validator("domain", mode="before")
    @classmethod
    def extract_domain_if_missing(cls, v: Any, info: Any) -> Optional[str]:
        if v and str(v).strip():
            return str(v).strip().lower()
        return None


class EvidencePassage(BaseModel):
    """Normalized, safe retrieved passage ready for multi-perspective evaluation."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    evidence_id: str = Field(
        default_factory=lambda: f"ev_{uuid.uuid4().hex[:12]}",
        min_length=1,
        description="Unique identifier for the evidence passage within the collection.",
    )
    text: str = Field(
        ...,
        min_length=5,
        description="Raw text content of the retrieved passage.",
    )
    source: EvidenceSource = Field(
        ...,
        description="Provenance and origin descriptor.",
    )
    retrieval_score: float = Field(
        default=0.0,
        description="Raw retrieval proximity score (e.g. pgvector cosine similarity or search rank).",
    )
    retrieval_method: str = Field(
        default="unknown",
        description="Algorithm or provider used (e.g. 'vector_cosine', 'tavily_web').",
    )
    perspective_stance: Optional[EpistemicStance] = Field(
        default=None,
        description="Epistemic stance that originated the retrieval query, if applicable.",
    )
    query: str = Field(
        ...,
        min_length=1,
        description="Exact query string used to retrieve this passage.",
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Sanitized passage-level execution metadata.",
    )

    @field_validator("text", "query", mode="before")
    @classmethod
    def strip_text(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise EvidenceValidationError("Text and query must be non-empty strings.")
        return v.strip()


class EvidenceEvaluation(BaseModel):
    """Multi-dimensional evaluation of an evidence passage."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    relevance_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Query-to-passage relevance score [0.0, 1.0]. None indicates unevaluated.",
    )
    source_authority_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Source credibility and institutional authority heuristic [0.0, 1.0].",
    )
    evidence_strength_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Substantive depth and empirical rigor heuristic [0.0, 1.0].",
    )
    quality_flags: List[str] = Field(
        default_factory=list,
        description="Transparent audit indicators (e.g. 'has_quantitative_data', 'peer_reviewed').",
    )
    evaluation_method: str = Field(
        default="heuristic",
        description="Method used for evaluation: 'heuristic', 'statistical', or 'unevaluated'.",
    )
    evaluation_notes: str = Field(
        default="",
        description="Human-readable justification for assigned scores.",
    )
    uncertainty: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Estimated uncertainty in evaluation [0.0 = certain, 1.0 = highly uncertain].",
    )
    is_duplicate: bool = Field(
        default=False,
        description="True if passage was identified as a redundant duplicate of a canonical passage.",
    )
    is_contradictory: bool = Field(
        default=False,
        description="True only when a contradiction has been semantically verified.",
    )
    potential_conflict_candidate: bool = Field(
        default=False,
        description="True when a heuristic flags a possible conflict that remains unverified.",
    )
    conflict_assessment: Literal["unassessed", "potential_conflict_candidate"] = Field(
        default="unassessed",
        description="Heuristic evidence is a candidate only; this package does not verify semantic contradictions.",
    )
    contradiction_details: Optional[str] = Field(
        default=None,
        description="Specific explanation of conflicting assertions if contradictory.",
    )


class ContradictionGroup(BaseModel):
    """Passages flagged by a heuristic as a potential conflict candidate."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    group_id: str = Field(
        default_factory=lambda: f"contra_{uuid.uuid4().hex[:8]}",
        description="Unique identifier for the contradiction group.",
    )
    topic_or_claim: str = Field(
        ...,
        min_length=2,
        description="Subject, claim, or dimension where the conflict was detected.",
    )
    passage_ids: List[str] = Field(
        ...,
        min_length=2,
        description="Identifiers of the conflicting EvidencePassages.",
    )
    nature_of_conflict: str = Field(
        default="potential_conflict_candidate",
        description="Heuristic candidate label; semantic contradiction is not established.",
    )
    detection_method: str = Field(
        default="shared_topic_opposing_polarity_terms",
        description="Method used to identify this unverified candidate.",
    )
    explanation: str = Field(
        ...,
        min_length=5,
        description="Explainable breakdown of the disagreement across the conflicting passages.",
    )
    contradiction_score: float = Field(
        default=0.25,
        ge=0.0,
        le=1.0,
        description="Heuristic candidate score only; not a probability of semantic contradiction.",
    )
    uncertainty: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        description="High uncertainty because lexical polarity matching is not semantic verification.",
    )


class EvaluatedEvidenceCollection(BaseModel):
    """Complete, structured, and serialized collection of retrieved and evaluated evidence."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    objective: str = Field(
        ...,
        min_length=2,
        description="Original research objective or inquiry query.",
    )
    plan_id: Optional[uuid.UUID] = Field(
        default=None,
        description="UUID of the parent ResearchPlan if executed from a plan.",
    )
    passages: List[EvidencePassage] = Field(
        default_factory=list,
        description="Canonical set of retrieved evidence passages.",
    )
    evaluations: Dict[str, EvidenceEvaluation] = Field(
        default_factory=dict,
        description="Map from evidence_id to its EvidenceEvaluation.",
    )
    duplicate_clusters: Dict[str, List[EvidenceSource]] = Field(
        default_factory=dict,
        description="Map from canonical evidence_id to list of merged duplicate EvidenceSources.",
    )
    contradictions: List[ContradictionGroup] = Field(
        default_factory=list,
        description="List of detected contradiction clusters across passages.",
    )
    retrieval_stats: Dict[str, Any] = Field(
        default_factory=dict,
        description="Operational metrics (total_local, total_web, queries_executed, budget_consumed).",
    )
    source_counts: Dict[str, int] = Field(
        default_factory=dict,
        description="Counts of unique domains, documents, and source types.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Explicit warnings or partial failure notices.",
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Execution metadata and audit provenance.",
    )

    def get_evaluation(self, evidence_id: str) -> Optional[EvidenceEvaluation]:
        """Retrieve evaluation for a specific passage ID."""
        return self.evaluations.get(evidence_id)

    def total_evidence_count(self) -> int:
        """Return count of canonical passages."""
        return len(self.passages)
