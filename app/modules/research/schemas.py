"""Research Job Pydantic Schemas."""

import uuid
from datetime import datetime
from typing import Any, Dict, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.engine.native.planning.models import ResearchSourceMode


class ResearchJobCreate(BaseModel):
    """Schema for submitting a research execution job."""
    project_id: uuid.UUID
    source_mode: ResearchSourceMode = ResearchSourceMode.HYBRID
    topic: str = Field(..., min_length=1, max_length=100_000)
    engine_type: str = Field(default="native", pattern="^(native|storm|costorm)$")
    idempotency_key: Optional[str] = Field(default=None, max_length=255)
    parameters: Optional[Dict[str, Any]] = Field(default_factory=dict)
    enable_native_perspective_discovery: Optional[bool] = Field(
        default=None,
        description="Opt-in flag to enable AXIOM Native Perspective Discovery",
    )

    @field_validator("topic")
    @classmethod
    def validate_topic(cls, v: str) -> str:
        stripped = v.strip() if isinstance(v, str) else v
        if not stripped:
            raise ValueError("Research topic cannot be empty or whitespace only")
        return stripped

    @field_validator("idempotency_key")
    @classmethod
    def sanitize_idempotency_key(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and isinstance(v, str):
            stripped = v.strip()
            return stripped if stripped else None
        return v

    @field_validator("engine_type", mode="before")
    @classmethod
    def normalize_engine_type(cls, v: Any) -> Any:
        """Normalize legacy aliases and case variations to canonical engine identifiers."""
        if isinstance(v, str):
            cleaned = v.strip().lower().replace("-", "_")
            if cleaned in ("co_storm", "costorm", "collaborative_storm"):
                return "costorm"
            if cleaned in ("storm", "storm_wiki", "stormwiki"):
                return "storm"
            if cleaned in ("native", "axiom", "axiom_native"):
                return "native"
            return cleaned
        return v


class ResearchExecutionParametersResponse(BaseModel):
    """Accurately recoverable submission controls for Edit Research prefill."""

    max_search_results: Optional[int] = None
    max_perspective_count: Optional[int] = None
    source_mode: Optional[ResearchSourceMode] = None


class ResearchJobResponse(BaseModel):
    """Research Job response schema."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    workspace_id: uuid.UUID
    topic: str
    engine_type: str
    status: str
    idempotency_key: str
    created_at: datetime
    updated_at: datetime
    polished_article: Optional[str] = None
    draft_article: Optional[str] = None
    error_message: Optional[str] = None
    execution_time_seconds: Optional[int] = None
    evidence_status: Optional[str] = Field(
        default=None,
        description="Honest evidence status such as 'sufficient' or 'insufficient_evidence'.",
    )
    evidence_diagnostics: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Structured evidence availability diagnostics stored with the report outline.",
    )
    deprecation_warning: Optional[str] = Field(
        default=None,
        description="Non-breaking deprecation notice for legacy engine executions.",
    )
    resume_eligible: Optional[bool] = None
    resume_unavailable_reason: Optional[str] = None
    resume_checkpoint_stage: Optional[str] = None
    resume_checkpoint_created_at: Optional[datetime] = None
    execution_parameters: Optional[ResearchExecutionParametersResponse] = None


class ResearchResumeResponse(BaseModel):
    """Safe confirmation of a durably accepted same-job resume request."""

    job_id: uuid.UUID
    workspace_id: uuid.UUID
    status: str
    accepted: bool
    checkpoint_stage: str
    checkpoint_created_at: datetime
    idempotent_replay: bool


class ResearchListingRequest(BaseModel):
    """Validated, read-only management listing filters; search stays out of URLs."""

    model_config = ConfigDict(extra="forbid")

    search: Optional[str] = Field(default=None, max_length=200)
    project_id: Optional[uuid.UUID] = None
    status: Optional[Literal[
        "queued", "dispatching", "running", "cancel_requested",
        "completed", "failed", "cancelled",
    ]] = None
    engine_family: Optional[Literal["native", "storm", "costorm"]] = None
    sort: Literal["newest", "oldest"] = "newest"
    skip: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)

    @field_validator("search")
    @classmethod
    def normalize_search(cls, value: Optional[str]) -> Optional[str]:
        normalized = value.strip() if isinstance(value, str) else value
        return normalized or None

    @field_validator("engine_family", mode="before")
    @classmethod
    def normalize_engine_family(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        normalized = value.strip().lower().replace("-", "_")
        aliases = {
            "native": "native", "axiom": "native", "axiom_native": "native",
            "storm": "storm", "storm_wiki": "storm", "stormwiki": "storm",
            "costorm": "costorm", "co_storm": "costorm", "collaborative_storm": "costorm",
        }
        return aliases.get(normalized, normalized)


class ResearchListingSummary(BaseModel):
    inquiries: int
    completed: int
    active: int
    failed_or_cancelled: int


class ResearchListingItem(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    project_id: uuid.UUID
    project_name: Optional[str]
    project_available: bool
    topic_label: str
    status: str
    engine_type: str
    engine_family: str
    created_at: datetime
    updated_at: datetime
    completed_at: Optional[datetime]
    execution_time_seconds: Optional[int]
    report_available: bool
    has_polished_report: bool
    has_draft_report: bool


class ResearchListingResponse(BaseModel):
    items: list[ResearchListingItem]
    total: int
    skip: int
    limit: int
    has_more: bool
    summary: ResearchListingSummary


class OutboxEventResponse(BaseModel):
    """Transactional Outbox Event schema."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    aggregate_type: str
    aggregate_id: uuid.UUID
    event_type: str
    status: str
    retry_count: int
    created_at: datetime


class CitationResponse(BaseModel):
    """Fine-grained source citation and provenance record response schema."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    research_job_id: uuid.UUID
    workspace_id: uuid.UUID
    citation_index: int
    source_type: str = "web"
    title: str
    url: Optional[str] = None
    document_id: Optional[uuid.UUID] = None
    chunk_id: Optional[uuid.UUID] = None
    page: Optional[int] = None
    snippet: str
    verification_status: str
    match_similarity: Optional[float] = None
    created_at: datetime
    updated_at: datetime


class ResearchArtifactResponse(BaseModel):
    """Fine-grained research artifact response schema."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    research_job_id: uuid.UUID
    workspace_id: uuid.UUID
    artifact_type: str
    file_name: str
    s3_key: str
    content_type: str
    file_size_bytes: int
    created_at: datetime
