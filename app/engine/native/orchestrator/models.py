"""AXIOM Native Research Orchestration Models and Runtime Contracts.

Defines strongly typed, serializable request, result, and event contracts,
along with runtime-only execution context and orchestrator exception hierarchies.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import threading
import time
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Sequence
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.engine.native.evidence.models import EvaluatedEvidenceCollection
from app.engine.native.evidence.quality_models import EvidenceQualityAssessment
from app.engine.native.perspective_discovery.models import PerspectiveSet
from app.engine.native.planning.models import ResearchPlan, ResearchSourceMode, RetrievalBudget
from app.engine.native.reporting.models import ResearchReport
from app.engine.native.synthesis.models import SynthesizedKnowledge
from app.engine.native.verification.models import ClaimVerificationSummary
from app.engine.native.coverage.models import CoverageAssessmentSummary
from app.engine.native.backfilling.models import GapBackfillingSummary
from app.engine.native.orchestrator.checkpoint_contracts import (
    ResearchCheckpointEnvelope,
    ResearchExecutionConfigSnapshot,
)


from app.engine.native.orchestrator.exceptions import (
    CheckpointAuthorizationError,
    CheckpointCompatibilityError,
    CheckpointOwnershipLostError,
    CheckpointPersistenceError,
    EngineNotFoundError,
    EngineRegistrationError,
    OrchestratorCancellationError,
    OrchestratorError,
    OrchestratorTimeoutError,
)


# ---------------------------------------------------------------------------
# Serializable Request Contract
# ---------------------------------------------------------------------------


class NativeResearchRequest(BaseModel):
    """Validated, serializable input parameters initiating a native research run."""

    model_config = ConfigDict(extra="ignore")

    topic: str = Field(
        ...,
        min_length=1,
        max_length=100_000,
        description="The core research query or topic to investigate.",
    )
    workspace_id: UUID = Field(
        ...,
        description="Mandatory tenant workspace UUID for isolation and RLS.",
    )
    project_id: Optional[UUID] = Field(
        default=None,
        description="Optional project scope UUID within the workspace.",
    )
    job_id: UUID = Field(
        ...,
        description="Unique execution job UUID.",
    )
    max_perspectives: int = Field(
        default=4,
        ge=1,
        le=10,
        description="Maximum number of epistemic perspectives to discover in Stage E2.",
    )
    budget: RetrievalBudget = Field(
        default_factory=RetrievalBudget,
        description="Retrieval query and passage budget configuration.",
    )
    is_offline: bool = Field(
        default=False,
        description="Strict offline mode with zero network calls and deterministic behavior.",
    )
    source_mode: ResearchSourceMode = Field(default=ResearchSourceMode.HYBRID)

    @field_validator("topic")
    @classmethod
    def validate_topic(cls, v: str) -> str:
        """Ensure topic is non-empty and stripped of leading/trailing whitespace."""
        clean = v.strip()
        if not clean:
            raise ValueError("Research topic cannot be empty or pure whitespace.")
        return clean


# ---------------------------------------------------------------------------
# Serializable Event Contract
# ---------------------------------------------------------------------------


class NativeResearchEvent(BaseModel):
    """Normalized lifecycle and progress event emitted by the Native Orchestrator.

    Compatible with the platform callback bridge (attributes: event_type, stage,
    message, timestamp, payload) without writing to Redis or managing SSE envelopes.
    """

    model_config = ConfigDict(extra="ignore")

    event_type: str = Field(
        ...,
        description="Semantic event type (e.g. stage_started, stage_completed, source_discovered).",
    )
    stage: str = Field(
        ...,
        description="Research lifecycle stage name (e.g. perspective_discovery, hybrid_retrieval).",
    )
    message: str = Field(
        ...,
        description="Human-readable progress summary.",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of event generation.",
    )
    payload: Dict[str, Any] = Field(
        default_factory=dict,
        description="Sanitized, JSON-compatible metadata (zero secrets, credentials, or tracebacks).",
    )


# ---------------------------------------------------------------------------
# Runtime-Only Execution Context
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ResearchExecutionContext:
    """Runtime-only execution context holding active resources, boundaries, and cancellation flags.

    Never serializable: must not be stored in database columns, API responses,
    report metadata, or Redis stream envelopes.
    """

    workspace_id: UUID
    project_id: Optional[UUID] = None
    job_id: Optional[UUID] = None
    session_factory: Optional[async_sessionmaker[AsyncSession]] = None
    cancellation_event: threading.Event = field(default_factory=threading.Event)
    on_event: Optional[Callable[[NativeResearchEvent], None]] = None
    checkpoint_callback: Optional[
        Callable[[ResearchCheckpointEnvelope], Awaitable[None] | None]
    ] = None
    restoration_checkpoint: Optional[ResearchCheckpointEnvelope] = None
    execution_config: Optional[ResearchExecutionConfigSnapshot] = None
    execution_attempt_id: Optional[UUID] = None
    restoration_producing_attempt_id: Optional[UUID] = None
    allowed_document_ids: Optional[Sequence[UUID]] = None
    deadline_monotonic: float = field(default=0.0)
    total_timeout_seconds: float = 300.0
    drain_grace_period_seconds: float = 5.0
    active_thread_future: Optional[asyncio.Future[Any]] = None
    drain_state: Literal["idle", "draining", "drain_timed_out", "terminated"] = "idle"
    resource_budget: Optional[Any] = None

    def is_cancelled(self) -> bool:
        """Check if cooperative cancellation has been requested."""
        return self.cancellation_event.is_set()

    def remaining_budget(self) -> float:
        """Calculate remaining execution budget in seconds against the monotonic deadline."""
        if self.deadline_monotonic <= 0.0:
            return max(0.0, self.total_timeout_seconds)
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def check_deadline(self, stage_name: str) -> None:
        """Verify that cancellation has not been signaled and deadline has not expired."""
        if self.is_cancelled():
            raise OrchestratorCancellationError(
                f"Execution cancelled prior to stage '{stage_name}'."
            )
        if self.deadline_monotonic > 0.0 and self.remaining_budget() <= 0.0:
            raise OrchestratorTimeoutError(
                f"Execution deadline ({self.total_timeout_seconds}s) exceeded prior to stage '{stage_name}'."
            )


# ---------------------------------------------------------------------------
# Serializable Result Contract
# ---------------------------------------------------------------------------


class NativeResearchResult(BaseModel):
    """Complete, structured output of an AXIOM Native research workflow execution."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["completed", "cancelled", "failed"] = Field(
        ...,
        description="Terminal execution status of the research run.",
    )
    job_id: UUID = Field(
        ...,
        description="Associated research job UUID.",
    )
    workspace_id: UUID = Field(
        ...,
        description="Tenant workspace UUID.",
    )
    report: Optional[ResearchReport] = Field(
        default=None,
        description="Complete E6 ResearchReport, preserving all ReportCitation objects intact.",
    )
    draft_article: Optional[str] = Field(
        default=None,
        description="Initial unpolished draft article markdown.",
    )
    perspectives: Optional[PerspectiveSet] = Field(
        default=None,
        description="E2 PerspectiveSet discovered for the research topic.",
    )
    plan: Optional[ResearchPlan] = Field(
        default=None,
        description="E3 ResearchPlan containing prioritized tasks and epistemic stances.",
    )
    evidence: Optional[EvaluatedEvidenceCollection] = Field(
        default=None,
        description="E4 EvaluatedEvidenceCollection containing retrieved local and web passages.",
    )
    knowledge: Optional[SynthesizedKnowledge] = Field(
        default=None,
        description="E5 SynthesizedKnowledge with atomic validated claims and evidence links.",
    )
    evidence_assessment: Optional[EvidenceQualityAssessment] = Field(
        default=None,
        description="E9-A evidence quality assessment and citation integrity audit.",
    )
    claim_verification: Optional[ClaimVerificationSummary] = Field(
        default=None,
        description="E9-B semantic claim verification and evidence entailment summary.",
    )
    coverage_assessment: Optional[CoverageAssessmentSummary] = Field(
        default=None,
        description="E9-C research coverage assessment and gap detection summary.",
    )
    gap_backfilling: Optional[GapBackfillingSummary] = Field(
        default=None,
        description="E9-D autonomous research gap backfilling summary.",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="Non-fatal warnings and diagnostic notices accumulated across stages.",
    )
    error_code: Optional[str] = Field(
        default=None,
        description="Sanitized machine-readable error code if status is failed or cancelled.",
    )
