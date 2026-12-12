"""AXIOM Native Research Planning Data Models.

Defines strongly typed, Pydantic v2 data models for research tasks, retrieval budgets,
execution plans, investigative questions, and planning validation error hierarchies.
"""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Optional, Set
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.engine.native.perspective_discovery.models import (
    DomainProfile,
    EpistemicStance,
    EvidenceType,
    PerspectiveItem,
    PerspectiveSet,
    ResearchDomain,
)


# ---------------------------------------------------------------------------
# Exceptions Hierarchy
# ---------------------------------------------------------------------------


class PlanningError(Exception):
    """Base exception for all research planning operations."""

    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class PlanningValidationError(PlanningError, ValueError):
    """Raised when research plan parameters fail validation."""

    pass


class PlanningDAGError(PlanningValidationError):
    """Raised when task dependency graph is cyclic, self-referential, or missing targets."""

    pass


class PlanningBudgetError(PlanningValidationError):
    """Raised when task counts, question counts, or queries exceed allocated budgets."""

    pass


class PlanningTimeoutError(PlanningError, TimeoutError):
    """Raised when planning execution exceeds configured timeout."""

    pass


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class ResearchSourceMode(str, Enum):
    """Authoritative evidence-source constraint for one research execution."""

    KNOWLEDGE_BASE = "knowledge_base"
    INTERNET = "internet"
    HYBRID = "hybrid"


class RetrievalTarget(str, Enum):
    """Target retrieval source for a research task."""

    LOCAL_VECTOR = "local_vector"
    WEB_SEARCH = "web_search"
    HYBRID = "hybrid"

    @classmethod
    def from_string(cls, val: Any) -> "RetrievalTarget":
        if isinstance(val, cls):
            return val
        cleaned = str(val).strip().lower().replace("-", "_")
        if cleaned in ("local", "local_vector", "vector", "docs"):
            return cls.LOCAL_VECTOR
        if cleaned in ("web", "web_search", "search", "internet"):
            return cls.WEB_SEARCH
        if cleaned in ("hybrid", "both", "all"):
            return cls.HYBRID
        raise PlanningValidationError(
            f"Invalid retrieval_target: '{val}'. Expected 'local_vector', 'web_search', or 'hybrid'."
        )


# ---------------------------------------------------------------------------
# Question Data Models
# ---------------------------------------------------------------------------


class InvestigativeQuestion(BaseModel):
    """Individual investigative question with perspective attribution and provenance."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    question_text: str = Field(
        ...,
        min_length=10,
        max_length=1000,
        description="Focused investigative question text.",
    )
    epistemic_stance: EpistemicStance = Field(
        ...,
        description="Epistemic stance from which the question originates.",
    )
    perspective_role: str = Field(
        ...,
        min_length=2,
        max_length=150,
        description="Originating investigator role or persona title.",
    )
    suggested_keywords: List[str] = Field(
        default_factory=list,
        description="Targeted retrieval keywords suggested for this question.",
    )
    is_synthetic: bool = Field(
        default=False,
        description="True if question was generated via deterministic synthetic fallback.",
    )
    evidence_type: EvidenceType = Field(
        default=EvidenceType.GENERATED_HYPOTHESIS,
        description="Distinguishes generated hypotheses from evidence-supported queries.",
    )
    provenance_notes: Optional[str] = Field(
        default=None,
        description="Audit provenance or fallback explanation.",
    )
    objective_ids: List[str] = Field(default_factory=list, max_length=20)

    @field_validator("question_text", "perspective_role", mode="before")
    @classmethod
    def strip_strings(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Field must be a non-empty string.")
        return v.strip()


class QuestionGenerationResult(BaseModel):
    """Container for generated investigative questions with deduplication metrics."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    questions: List[InvestigativeQuestion] = Field(
        default_factory=list,
        description="Generated and filtered investigative questions.",
    )
    total_generated: int = Field(
        default=0,
        ge=0,
        description="Total raw questions generated before deduplication.",
    )
    deduplicated_count: int = Field(
        default=0,
        ge=0,
        description="Number of redundant questions pruned during deduplication.",
    )
    generation_mode: str = Field(
        default="deterministic_fallback",
        description="Question source: 'llm', 'mixed_llm_fallback', or 'deterministic_fallback'.",
    )


class IntentClaim(BaseModel):
    """A planning statement with explicit versus inferred provenance."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    text: str = Field(..., min_length=1, max_length=1000)
    origin: str = Field(default="inferred", pattern="^(explicit|inferred)$")
    source_excerpt: Optional[str] = Field(default=None, max_length=1000)


class ResearchIntent(BaseModel):
    """Validated, internal interpretation of the user's unchanged research request."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    original_request: str = Field(..., min_length=1, max_length=100_000)
    primary_objective: IntentClaim
    secondary_objectives: List[IntentClaim] = Field(default_factory=list, max_length=19)
    research_questions: List[IntentClaim] = Field(default_factory=list, max_length=30)
    entities: List[IntentClaim] = Field(default_factory=list, max_length=20)
    comparison_entities: List[IntentClaim] = Field(default_factory=list, max_length=10)
    comparison_criteria: List[IntentClaim] = Field(default_factory=list, max_length=20)
    constraints: List[IntentClaim] = Field(default_factory=list, max_length=20)
    exclusions: List[IntentClaim] = Field(default_factory=list, max_length=20)
    temporal_scope: Optional[IntentClaim] = None
    geographical_scope: Optional[IntentClaim] = None
    expected_deliverable: IntentClaim
    assumptions: List[IntentClaim] = Field(default_factory=list, max_length=20)
    ambiguities: List[IntentClaim] = Field(default_factory=list, max_length=20)
    analytical_requirements: List[IntentClaim] = Field(default_factory=list, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def preserve_explicit_provenance(cls, values: Any) -> Any:
        """Only retain explicit labels when their source excerpt occurs verbatim."""
        if not isinstance(values, dict):
            return values
        values = dict(values)
        original_request = values.get("original_request")
        if not isinstance(original_request, str):
            return values

        def validate_claim(claim: Any) -> Any:
            if isinstance(claim, IntentClaim):
                if claim.origin == "explicit" and (
                    not claim.source_excerpt or claim.source_excerpt not in original_request
                ):
                    return claim.model_copy(update={"origin": "inferred", "source_excerpt": None})
                return claim
            if isinstance(claim, dict) and claim.get("origin", "inferred") == "explicit":
                excerpt = claim.get("source_excerpt")
                if not isinstance(excerpt, str) or not excerpt or excerpt not in original_request:
                    return {**claim, "origin": "inferred", "source_excerpt": None}
            return claim

        for name in (
            "primary_objective", "secondary_objectives", "research_questions", "entities",
            "comparison_entities", "comparison_criteria", "constraints", "exclusions",
            "temporal_scope", "geographical_scope", "expected_deliverable", "assumptions",
            "ambiguities", "analytical_requirements",
        ):
            value = values.get(name)
            if isinstance(value, list):
                values[name] = [validate_claim(claim) for claim in value]
            elif value is not None:
                values[name] = validate_claim(value)
        return values


# ---------------------------------------------------------------------------
# Task & Plan Data Models
# ---------------------------------------------------------------------------


class ResearchTask(BaseModel):
    """An individual, focused research task within an execution plan."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    task_id: str = Field(
        ...,
        min_length=2,
        max_length=64,
        description="Unique slug identifier for the task within a plan (e.g. 'task_01_analytical').",
    )
    perspective_stance: EpistemicStance = Field(
        ...,
        description="Epistemic stance adopted for this task.",
    )
    objective: str = Field(
        ...,
        min_length=10,
        max_length=1000,
        description="Specific investigative objective of the task.",
    )
    target_questions: List[str] = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Specific research questions to be resolved by this task.",
    )
    suggested_keywords: List[str] = Field(
        default_factory=list,
        description="Retrieval keywords associated with this task.",
    )
    retrieval_target: RetrievalTarget = Field(
        default=RetrievalTarget.HYBRID,
        description="Target retrieval source: local_vector, web_search, or hybrid.",
    )
    depends_on: List[str] = Field(
        default_factory=list,
        description="List of task_ids that must complete before this task executes.",
    )
    priority: int = Field(
        default=1,
        ge=1,
        le=5,
        description="Task priority from 1 (highest) to 5 (lowest).",
    )
    estimated_duration_seconds: int = Field(
        default=30,
        ge=1,
        le=3600,
        description="Estimated execution time in seconds.",
    )
    objective_ids: List[str] = Field(default_factory=list, max_length=20)
    expected_evidence: List[str] = Field(default_factory=list, max_length=20)
    completion_expectation: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("task_id", mode="before")
    @classmethod
    def validate_task_id(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("task_id must be a non-empty string.")
        cleaned = v.strip()
        if not re.match(r"^[a-zA-Z0-9_\-]+$", cleaned):
            raise ValueError(f"task_id '{cleaned}' must contain only alphanumeric characters, underscores, or hyphens.")
        return cleaned

    @field_validator("objective", mode="before")
    @classmethod
    def validate_objective(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Task objective must be a non-empty string.")
        return v.strip()

    @field_validator("target_questions", mode="before")
    @classmethod
    def validate_questions(cls, v: Any) -> List[str]:
        if not isinstance(v, list) or not v:
            raise ValueError("target_questions must be a non-empty list of strings.")
        cleaned = [str(q).strip() for q in v if str(q).strip()]
        if not cleaned:
            raise ValueError("target_questions must contain at least one non-empty question.")
        return cleaned

    @field_validator("retrieval_target", mode="before")
    @classmethod
    def validate_target(cls, v: Any) -> RetrievalTarget:
        return RetrievalTarget.from_string(v)


class RetrievalBudget(BaseModel):
    """Resource and retrieval budget constraints for a research plan."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    max_local_passages: int = Field(
        default=20,
        ge=1,
        le=200,
        description="Maximum local pgvector document chunks to retrieve.",
    )
    max_web_results: int = Field(
        default=15,
        ge=0,
        le=100,
        description="Maximum external web search results to retrieve.",
    )
    max_queries: int = Field(
        default=25,
        ge=1,
        le=100,
        description="Maximum retrieval queries to execute across all tasks.",
    )
    timeout_seconds: float = Field(
        default=60.0,
        ge=5.0,
        le=600.0,
        description="Overall execution timeout budget in seconds.",
    )
    max_tasks: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum number of research tasks allowed in a plan.",
    )
    max_questions_per_task: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of investigative questions allowed per task.",
    )


class ResearchPlan(BaseModel):
    """Validated, versioned AXIOM Native Research Execution Plan."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    plan_id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        description="Globally unique identifier for this research plan.",
    )
    version: str = Field(
        default="1.0",
        min_length=1,
        max_length=16,
        description="Plan schema specification version.",
    )
    topic: str = Field(
        ...,
        min_length=2,
        max_length=100_000,
        description="Original research topic string.",
    )
    normalized_goal: str = Field(
        ...,
        min_length=2,
        max_length=100_000,
        description="Normalized and sanitized research objective.",
    )
    domain: ResearchDomain = Field(
        ...,
        description="Classified research domain.",
    )
    domain_confidence: float = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        description="Confidence score of domain classification.",
    )
    tasks: List[ResearchTask] = Field(
        ...,
        min_length=1,
        description="List of ordered, budgeted research tasks forming an execution DAG.",
    )
    budget: RetrievalBudget = Field(
        default_factory=RetrievalBudget,
        description="Resource and retrieval budget constraints.",
    )
    estimated_duration_seconds: int = Field(
        default=0,
        ge=0,
        description="Estimated critical-path duration of the plan in seconds.",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC-aware timestamp when the plan was constructed.",
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Audit provenance, detected dimensions, and execution notes.",
    )
    intent: Optional[ResearchIntent] = Field(
        default=None,
        description="Optional internal intent snapshot; absent in historical checkpoint payloads.",
    )

    @field_validator("topic", "normalized_goal", mode="before")
    @classmethod
    def strip_topic(cls, v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Topic and normalized_goal must be non-empty strings.")
        return v.strip()

    @field_validator("created_at")
    @classmethod
    def ensure_utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v

    @model_validator(mode="after")
    def validate_plan_dag_and_budget(self) -> "ResearchPlan":
        """Validate DAG acyclicity, task ID uniqueness, dependency references, and budget constraints."""
        from app.engine.native.planning.validators import validate_research_plan

        validate_research_plan(self)
        if self.intent is not None:
            objective_ids = {f"objective_{idx:02d}" for idx in range(1, len(self.intent.secondary_objectives) + 2)}
            unknown = {objective_id for task in self.tasks for objective_id in task.objective_ids} - objective_ids
            if unknown:
                raise ValueError(f"Research tasks reference unknown objective identifiers: {sorted(unknown)}")
        return self
