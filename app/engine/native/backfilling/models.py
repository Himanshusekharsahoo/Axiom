"""AXIOM Native — Phase E9-D: Autonomous Research Gap Backfilling Data Models.

Defines strongly typed Pydantic v2 data models for gap-driven research expansion,
targeted query formulation, budget constraints, backfilling iterations, and
audit provenance summaries.
"""

from enum import Enum
import time
from typing import Any, Dict, List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class GapResolutionStatus(str, Enum):
    """Resolution status of a research gap after targeted backfilling."""

    RESOLVED = "resolved"
    PARTIALLY_RESOLVED = "partially_resolved"
    UNRESOLVED = "unresolved"
    EXCLUDED = "excluded"


class BackfillTerminationReason(str, Enum):
    """Deterministic termination condition for gap backfilling."""

    MAX_ROUNDS_REACHED = "max_rounds_reached"
    QUERY_BUDGET_EXHAUSTED = "query_budget_exhausted"
    EVIDENCE_BUDGET_EXHAUSTED = "evidence_budget_exhausted"
    TIME_BUDGET_EXHAUSTED = "time_budget_exhausted"
    NO_ELIGIBLE_GAPS = "no_eligible_gaps"
    NO_ACTIONABLE_GAPS = "no_actionable_gaps"
    NO_NEW_EVIDENCE = "no_new_evidence"
    NO_MEANINGFUL_PROGRESS = "no_meaningful_progress"
    RETRIEVAL_UNAVAILABLE = "retrieval_unavailable"
    SOURCE_SCOPE_EXHAUSTED = "source_scope_exhausted"
    ALL_GAPS_RESOLVED = "all_gaps_resolved"
    SUFFICIENT_EVIDENCE = "sufficient_evidence"
    REMAINING_GAPS_IMMATERIAL = "remaining_gaps_immaterial"
    LLM_BUDGET_EXHAUSTED = "llm_budget_exhausted"
    TOKEN_BUDGET_EXHAUSTED = "token_budget_exhausted"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    EXECUTION_CANCELLED = "execution_cancelled"
    COMPLETED = "completed"


# ---------------------------------------------------------------------------
# Configuration & Budgets
# ---------------------------------------------------------------------------


class BackfillingConfig(BaseModel):
    """Strictly bounded resource and execution constraints for autonomous backfilling."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    enabled: bool = Field(
        default=True,
        description="Master switch to enable/disable autonomous gap backfilling.",
    )
    max_rounds: int = Field(
        default=2,
        ge=1,
        le=5,
        description="Maximum backfilling iteration rounds per research job.",
    )
    max_gaps_per_round: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Maximum research gaps selected for investigation per round.",
    )
    max_queries_per_gap: int = Field(
        default=2,
        ge=1,
        le=4,
        description="Maximum targeted retrieval queries formulated per selected gap.",
    )
    max_total_queries: int = Field(
        default=6,
        ge=1,
        le=15,
        description="Hard maximum cumulative queries across all backfilling rounds.",
    )
    max_additional_evidence: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Maximum additional evidence passages permitted across all rounds.",
    )
    timeout_seconds: float = Field(
        default=30.0,
        ge=5.0,
        le=120.0,
        description="Maximum cumulative execution time in seconds dedicated to backfilling.",
    )
    max_retries_per_query: int = Field(
        default=1,
        ge=0,
        le=3,
        description="Maximum retry attempts on provider transient failures.",
    )


# ---------------------------------------------------------------------------
# Targeted Query Representation
# ---------------------------------------------------------------------------


class TargetedQueryRecord(BaseModel):
    """Structured follow-up research query associated with a specific gap and dimension."""

    model_config = ConfigDict(extra="ignore")

    query_id: str = Field(
        default_factory=lambda: f"bf_q_{uuid.uuid4().hex[:8]}",
        description="Unique identifier for the generated backfill query.",
    )
    gap_id: str = Field(
        ...,
        description="Identifier of the research gap that triggered this query.",
    )
    gap_category: str = Field(
        ...,
        description="Category of the originating gap (e.g. missing_dimension, weak_evidence).",
    )
    dimension_id: Optional[str] = Field(
        default=None,
        description="Identifier of the related research dimension if applicable.",
    )
    dimension_name: Optional[str] = Field(
        default=None,
        description="Name of the related research dimension if applicable.",
    )
    perspective_stance: Optional[str] = Field(
        default=None,
        description="Target epistemic stance (e.g. 'skeptical' for missing opposing perspective).",
    )
    objective: str = Field(
        ...,
        description="Specific investigative objective of this query.",
    )
    query_text: str = Field(
        ...,
        min_length=5,
        max_length=300,
        description="Exact query string dispatched to retrieval providers.",
    )
    generation_method: str = Field(
        default="deterministic_heuristic",
        description="Method used: 'deterministic_heuristic' or 'provider_assisted'.",
    )
    execution_status: str = Field(
        default="pending",
        description="Execution status: pending, executed, reused, failed, skipped_budget, or skipped_source_scope.",
    )
    passages_retrieved: int = Field(
        default=0,
        ge=0,
        description="Number of evidence passages returned by this query.",
    )
    new_independent_sources: int = Field(
        default=0,
        ge=0,
        description="Number of distinct non-duplicate publishing domains added.",
    )
    error_message: Optional[str] = Field(
        default=None,
        description="Error details if query execution failed.",
    )


# ---------------------------------------------------------------------------
# Round Detail
# ---------------------------------------------------------------------------


class BackfillingRoundRecord(BaseModel):
    """Audit record capturing an individual iteration round of gap backfilling."""

    model_config = ConfigDict(extra="ignore")

    round_index: int = Field(
        ...,
        ge=1,
        description="1-based iteration round sequence index.",
    )
    selected_gap_ids: List[str] = Field(
        default_factory=list,
        description="IDs of research gaps selected for investigation in this round.",
    )
    queries: List[TargetedQueryRecord] = Field(
        default_factory=list,
        description="Targeted queries formulated and executed in this round.",
    )
    passages_acquired_count: int = Field(
        default=0,
        ge=0,
        description="Number of raw evidence passages acquired in this round.",
    )
    independent_sources_count: int = Field(
        default=0,
        ge=0,
        description="Number of distinct non-duplicate domains added in this round.",
    )
    duplicate_passages_count: int = Field(
        default=0,
        ge=0,
        description="Number of redundant passages detected and filtered.",
    )
    gaps_resolved_in_round: List[str] = Field(
        default_factory=list,
        description="Gap IDs resolved or closed by evidence acquired in this round.",
    )
    duration_seconds: float = Field(
        default=0.0,
        ge=0.0,
        description="Execution duration of this round in seconds.",
    )


# ---------------------------------------------------------------------------
# Backfilling Summary
# ---------------------------------------------------------------------------


class GapBackfillingSummary(BaseModel):
    """Complete, serializable audit summary of autonomous research gap backfilling."""

    model_config = ConfigDict(extra="ignore")

    summary_id: str = Field(
        default_factory=lambda: f"bf_sum_{uuid.uuid4().hex[:10]}",
        description="Unique identifier of this backfilling audit summary.",
    )
    execution_status: str = Field(
        ...,
        description="Overall execution status: 'completed', 'skipped_no_gaps', 'budget_exhausted', 'failed'.",
    )
    rounds_executed: int = Field(
        default=0,
        ge=0,
        description="Total backfilling iteration rounds executed.",
    )
    initial_gaps_count: int = Field(
        default=0,
        ge=0,
        description="Total actionable research gaps detected prior to backfilling.",
    )
    selected_gaps_count: int = Field(
        default=0,
        ge=0,
        description="Number of high-priority gaps selected for investigation.",
    )
    excluded_gaps_count: int = Field(
        default=0,
        ge=0,
        description="Number of gaps excluded from investigation.",
    )
    exclusion_reasons: Dict[str, str] = Field(
        default_factory=dict,
        description="Mapping of gap_id to rationale for exclusion (e.g. non_actionable, low_severity).",
    )
    queries_generated_count: int = Field(
        default=0,
        ge=0,
        description="Total follow-up queries generated.",
    )
    queries_executed_count: int = Field(
        default=0,
        ge=0,
        description="Total follow-up queries successfully executed.",
    )
    passages_retrieved_count: int = Field(
        default=0,
        ge=0,
        description="Total raw evidence passages retrieved across all backfilling rounds.",
    )
    independent_sources_added_count: int = Field(
        default=0,
        ge=0,
        description="Total new independent publishing domains integrated into evidence corpus.",
    )
    duplicate_passages_count: int = Field(
        default=0,
        ge=0,
        description="Total duplicate or syndicated passages filtered out.",
    )
    gaps_resolved_count: int = Field(
        default=0,
        ge=0,
        description="Total research gaps fully resolved by acquired evidence.",
    )
    gaps_partially_resolved_count: int = Field(
        default=0,
        ge=0,
        description="Total research gaps partially substantiated by acquired evidence.",
    )
    gaps_unresolved_count: int = Field(
        default=0,
        ge=0,
        description="Total research gaps that remain unresolved.",
    )
    resolved_gap_ids: List[str] = Field(
        default_factory=list,
        description="IDs of all gaps successfully resolved.",
    )
    partially_resolved_gap_ids: List[str] = Field(
        default_factory=list,
        description="IDs of all gaps partially resolved.",
    )
    unresolved_gap_ids: List[str] = Field(
        default_factory=list,
        description="IDs of all gaps that remain unresolved.",
    )
    newly_discovered_gaps_count: int = Field(
        default=0,
        ge=0,
        description="Gaps newly surfaced by additional evidence during reassessment.",
    )
    pre_backfill_coverage_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="E9-C composite coverage score before backfilling.",
    )
    post_backfill_coverage_score: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="E9-C composite coverage score after backfilling reassessment.",
    )
    termination_reason: BackfillTerminationReason = Field(
        default=BackfillTerminationReason.COMPLETED,
        description="Deterministic reason execution halted.",
    )
    provider_operations_dispatched: int = Field(default=0, ge=0)
    provider_operations_remaining: Optional[int] = Field(default=None, ge=0)
    execution_duration_seconds: float = Field(
        default=0.0,
        ge=0.0,
        description="Total processing time in seconds spent on backfilling.",
    )
    round_details: List[BackfillingRoundRecord] = Field(
        default_factory=list,
        description="Detailed record of each backfilling round.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Diagnostic warnings accumulated during backfilling.",
    )
    stop_metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="Structured adaptive stopping rationale, sufficiency status, and secondary conditions.",
    )
