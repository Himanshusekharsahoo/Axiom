"""Versioned, serializable contracts for durable Native execution state.

These contracts define what a future checkpoint writer/reader must persist.
They deliberately do not serialize live orchestrator resources or claim that a
checkpoint is semantically resumable merely because its digest is valid.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.engine.native.backfilling.models import GapBackfillingSummary
from app.engine.native.coverage.models import CoverageAssessmentSummary
from app.engine.native.evidence.models import EvaluatedEvidenceCollection
from app.engine.native.evidence.quality_models import EvidenceQualityAssessment
from app.engine.native.perspective_discovery.models import PerspectiveSet
from app.engine.native.planning.models import ResearchPlan, ResearchSourceMode, RetrievalBudget
from app.engine.native.reporting.models import ResearchReport
from app.engine.native.synthesis.models import SynthesizedKnowledge
from app.engine.native.verification.models import ClaimVerificationSummary

CHECKPOINT_SCHEMA_VERSION = 1
NATIVE_PIPELINE_COMPATIBILITY_VERSION = "native-e2e9-v2"
MAX_CHECKPOINT_PAYLOAD_BYTES = 8 * 1024 * 1024
ATTEMPT_ALLOWED_TRANSITIONS = {
    "running": frozenset({"completed", "failed", "cancelled", "interrupted"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "interrupted": frozenset(),
}


def is_valid_attempt_transition(current_state: str, next_state: str) -> bool:
    """Return whether a later attempt writer may make the requested state change."""
    return next_state in ATTEMPT_ALLOWED_TRANSITIONS.get(current_state, frozenset())


CHECKPOINT_RETENTION_CONTRACT = (
    "Retain the latest compatible checkpoint while a job is eligible for recovery; "
    "do not prune automatically. Job/workspace hard deletion follows existing cascade "
    "semantics. Retention duration for terminal jobs requires a product/operations decision."
)


def canonical_json_bytes(value: Any) -> bytes:
    """Return stable UTF-8 JSON bytes suitable for hashing and size checks."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=lambda item: (
            str(item)
            if isinstance(item, UUID)
            else item.model_dump(mode="json")
            if isinstance(item, BaseModel)
            else _unsupported_json_value(item)
        ),
    ).encode("utf-8")


def _unsupported_json_value(value: Any) -> None:
    raise TypeError(f"Unsupported canonical JSON value: {type(value).__name__}")


def sha256_hex(value: Any) -> str:
    """Hash a JSON-compatible value using the checkpoint canonical encoding."""
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


class CheckpointPayloadTooLarge(ValueError):
    """Safe size rejection with no checkpoint contents in the diagnostic."""

    def __init__(self, actual_bytes: int, maximum_bytes: int = MAX_CHECKPOINT_PAYLOAD_BYTES):
        self.actual_bytes = actual_bytes
        self.maximum_bytes = maximum_bytes
        super().__init__(
            f"Checkpoint payload size {actual_bytes} bytes exceeds {maximum_bytes} bytes"
        )


class NativeRequestConfig(BaseModel):
    """Only execution controls accepted by the current Native worker builder."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_perspectives: int = Field(ge=1, le=10)
    budget: RetrievalBudget
    is_offline: bool
    source_mode: ResearchSourceMode = ResearchSourceMode.HYBRID


class NativeProviderProfile(BaseModel):
    """Non-secret provider identifiers needed for future compatibility checks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mock_mode: bool
    openai_model: str
    tavily_search_depth: str
    tavily_max_results: int = Field(ge=0)
    # Optional for compatibility with snapshots persisted before corpus capture
    # began recording the embedding identity used for eligibility.
    embedding_provider: Optional[str] = None
    embedding_model: Optional[str] = None


class EvidenceReadyPayload(BaseModel):
    """Complete validated E2/E3/E4 state required to continue with synthesis."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    payload_schema_version: Literal[1] = 1
    stage: Literal["evidence_ready"] = "evidence_ready"
    perspectives: PerspectiveSet
    plan: ResearchPlan
    evidence: EvaluatedEvidenceCollection
    project_document_count: Optional[int] = Field(default=None, ge=0)
    project_indexed_document_count: Optional[int] = Field(default=None, ge=0)
    execution_warnings: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_stage_consistency(self) -> "EvidenceReadyPayload":
        topic = self.plan.topic.strip()
        if self.perspectives.topic.strip() != topic:
            raise ValueError("Perspective set topic does not match the completed research plan")
        if self.evidence.objective.strip() != topic:
            raise ValueError("Evidence objective does not match the completed research plan")
        if self.evidence.plan_id != self.plan.plan_id:
            raise ValueError("Evidence plan identity does not match the completed research plan")
        if (
            self.project_document_count is not None
            and self.project_indexed_document_count is not None
            and self.project_indexed_document_count > self.project_document_count
        ):
            raise ValueError("Indexed project document count cannot exceed the total document count")
        evidence_ids = [passage.evidence_id for passage in self.evidence.passages]
        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError("Evidence checkpoint contains duplicate evidence identifiers")
        return self


class KnowledgeReadyPayload(BaseModel):
    """Consistent post-backfill evidence and knowledge required for report generation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    payload_schema_version: Literal[1] = 1
    stage: Literal["knowledge_ready"] = "knowledge_ready"
    evidence_state: EvidenceReadyPayload
    pre_backfill_coverage: CoverageAssessmentSummary
    post_backfill_evidence: EvaluatedEvidenceCollection
    knowledge: SynthesizedKnowledge
    backfill_coverage: CoverageAssessmentSummary
    gap_backfilling: GapBackfillingSummary | None = None
    backfill_outcome: Literal["completed", "skipped"]
    resynthesis_complete: bool
    execution_warnings: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_post_backfill_consistency(self) -> "KnowledgeReadyPayload":
        topic = self.evidence_state.plan.topic.strip()
        if self.knowledge.research_plan_id not in (None, self.evidence_state.plan.plan_id):
            raise ValueError("Synthesized knowledge references a different research plan")
        if self.knowledge.research_objective.strip() != topic:
            raise ValueError("Synthesized knowledge objective does not match the research plan")
        if self.pre_backfill_coverage.topic.strip() != topic:
            raise ValueError("Pre-backfill coverage topic does not match the research plan")
        if self.backfill_coverage.topic.strip() != topic:
            raise ValueError("Backfill coverage topic does not match the research plan")
        if (
            self.post_backfill_evidence.objective.strip() != topic
            or self.post_backfill_evidence.plan_id != self.evidence_state.plan.plan_id
        ):
            raise ValueError("Post-backfill evidence does not match the completed research plan")
        if self.knowledge.synthesis_metadata.get("synthesis_mode") == "fallback_empty":
            raise ValueError("Fallback empty knowledge cannot be published as knowledge-ready")
        if not self.resynthesis_complete:
            raise ValueError("Knowledge checkpoint cannot precede required post-backfill synthesis")
        if self.backfill_outcome == "completed":
            if self.gap_backfilling is None or self.gap_backfilling.execution_status not in (
                "completed",
                "budget_exhausted",
            ):
                raise ValueError("Completed backfill outcome requires a successful backfill summary")
        if self.backfill_outcome == "skipped" and self.gap_backfilling is not None:
            if self.gap_backfilling.execution_status != "skipped_no_gaps":
                raise ValueError("Skipped backfill outcome conflicts with the recorded summary")
        initial_passages = {
            passage.evidence_id: passage
            for passage in self.evidence_state.evidence.passages
        }
        post_backfill_passages = {
            passage.evidence_id: passage
            for passage in self.post_backfill_evidence.passages
        }
        if len(post_backfill_passages) != len(self.post_backfill_evidence.passages):
            raise ValueError("Post-backfill evidence contains duplicate evidence identifiers")
        if not initial_passages.keys() <= post_backfill_passages.keys():
            raise ValueError("Post-backfill evidence discarded passages from the validated E4 state")
        if any(post_backfill_passages[key] != passage for key, passage in initial_passages.items()):
            raise ValueError("Post-backfill evidence changed a previously validated E4 passage")
        known_evidence_ids = set(post_backfill_passages)
        claim_ids = {claim.claim_id for claim in self.knowledge.claims}
        if len(claim_ids) != len(self.knowledge.claims):
            raise ValueError("Knowledge checkpoint contains duplicate claim identifiers")
        for claim in self.knowledge.claims:
            referenced_ids = (
                set(claim.evidence_ids)
                | set(claim.supporting_evidence_ids)
                | set(claim.opposing_evidence_ids)
            )
            if not referenced_ids.issubset(known_evidence_ids):
                raise ValueError("Knowledge claim references evidence absent from the checkpoint")
        for link in self.knowledge.evidence_links:
            if link.claim_id not in claim_ids or link.evidence_id not in known_evidence_ids:
                raise ValueError("Knowledge evidence link references missing checkpoint state")
        return self


class ReportReadyPayload(BaseModel):
    """Complete report handoff after successful report and E9 assessments."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    payload_schema_version: Literal[1] = 1
    stage: Literal["report_ready"] = "report_ready"
    knowledge_state: KnowledgeReadyPayload
    report: ResearchReport
    evidence_assessment: EvidenceQualityAssessment
    claim_verification: ClaimVerificationSummary
    final_coverage: CoverageAssessmentSummary
    execution_warnings: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_report_consistency(self) -> "ReportReadyPayload":
        expected_topic = self.knowledge_state.evidence_state.plan.topic.strip()
        if self.report.metadata.topic.strip() != expected_topic:
            raise ValueError("Report topic does not match the research plan")
        if self.report.metadata.research_plan_id not in (
            None,
            self.knowledge_state.evidence_state.plan.plan_id,
        ):
            raise ValueError("Report metadata references a different research plan")
        if self.report.metadata.knowledge_id not in (
            None,
            self.knowledge_state.knowledge.knowledge_id,
        ):
            raise ValueError("Report metadata references different synthesized knowledge")
        if self.final_coverage.topic.strip() != expected_topic:
            raise ValueError("Final coverage topic does not match the research plan")
        if self.knowledge_state.knowledge.synthesis_metadata.get("synthesis_mode") == "fallback_empty":
            raise ValueError("Fallback empty knowledge cannot be published as report-ready")
        passages = {
            passage.evidence_id: passage
            for passage in self.knowledge_state.post_backfill_evidence.passages
        }
        claim_ids = {claim.claim_id for claim in self.knowledge_state.knowledge.claims}
        citation_numbers = [citation.citation_number for citation in self.report.citations]
        if len(citation_numbers) != len(set(citation_numbers)):
            raise ValueError("Report-ready checkpoint contains duplicate citation numbers")
        for citation in self.report.citations:
            passage = passages.get(citation.evidence_id)
            if citation.verification_status == "evidence_linked" and passage is None:
                raise ValueError("Report citation references evidence absent from the checkpoint")
            if citation.claim_ids and not set(citation.claim_ids).issubset(claim_ids):
                raise ValueError("Report citation references a claim absent from the checkpoint")
            if passage is not None:
                source_type = passage.source.source_type
                source_type = source_type.value if hasattr(source_type, "value") else str(source_type)
                if citation.source_type and citation.source_type != source_type:
                    raise ValueError("Report citation source type does not match its evidence")
                if source_type == "local_document" and (
                    citation.document_id != str(passage.source.document_id)
                    or citation.chunk_id != str(passage.source.chunk_id)
                ):
                    raise ValueError("Local report citation is missing or mismatches document provenance")
                if citation.document_id and citation.document_id != str(passage.source.document_id):
                    raise ValueError("Report citation document provenance does not match its evidence")
                if citation.chunk_id and citation.chunk_id != str(passage.source.chunk_id):
                    raise ValueError("Report citation chunk provenance does not match its evidence")
        return self


CheckpointStagePayload = EvidenceReadyPayload | KnowledgeReadyPayload | ReportReadyPayload


_PAYLOAD_MODEL_BY_STAGE = {
    "evidence_ready": EvidenceReadyPayload,
    "knowledge_ready": KnowledgeReadyPayload,
    "report_ready": ReportReadyPayload,
}


def validate_checkpoint_payload(envelope: "ResearchCheckpointEnvelope") -> CheckpointStagePayload:
    """Parse the stage-specific contract after envelope identity/integrity checks."""
    payload_model = _PAYLOAD_MODEL_BY_STAGE[envelope.completed_stage]
    try:
        payload = payload_model.model_validate(envelope.payload)
        evidence_states = (
            [payload]
            if isinstance(payload, EvidenceReadyPayload)
            else [payload.evidence_state, payload.post_backfill_evidence]
            if isinstance(payload, KnowledgeReadyPayload)
            else [
                payload.knowledge_state.evidence_state,
                payload.knowledge_state.post_backfill_evidence,
            ]
        )
        for state in evidence_states:
            collections = (
                [state.evidence]
                if isinstance(state, EvidenceReadyPayload)
                else [state]
            )
            for collection in collections:
                for passage in collection.passages:
                    source = passage.source
                    if source.workspace_id is not None and source.workspace_id != envelope.workspace_id:
                        raise ValueError("Checkpoint evidence belongs to a different workspace")
                    if source.project_id is not None and source.project_id != envelope.project_id:
                        raise ValueError("Checkpoint evidence belongs to a different project")
                    source_type = source.source_type.value
                    if source_type == "local_document" and (source.document_id is None or source.chunk_id is None):
                        raise ValueError("Local checkpoint evidence is missing document or chunk provenance")
        return payload
    except Exception as exc:
        raise ValueError(
            f"Checkpoint payload is incomplete or invalid for stage {envelope.completed_stage}"
        ) from exc


def serialize_checkpoint_payload(payload: CheckpointStagePayload) -> Dict[str, Any]:
    """Serialize only a validated stage contract to JSON-compatible data."""
    return payload.model_dump(mode="json")


def validate_restorable_checkpoint(
    envelope: "ResearchCheckpointEnvelope",
    *,
    workspace_id: UUID,
    project_id: UUID,
    research_job_id: UUID,
    producing_attempt_id: UUID,
    execution_config: "ResearchExecutionConfigSnapshot",
) -> CheckpointStagePayload:
    """Validate identities, execution compatibility, and stage payload shape."""
    envelope.validate_identity(
        workspace_id=workspace_id,
        research_job_id=research_job_id,
        producing_attempt_id=producing_attempt_id,
        execution_config_sha256=execution_config.config_sha256,
    )
    if envelope.project_id != project_id or execution_config.project_id != project_id:
        raise ValueError("Checkpoint project identity does not match the expected project")
    if (
        execution_config.workspace_id != workspace_id
        or execution_config.research_job_id != research_job_id
        or execution_config.engine_type != envelope.engine_type
    ):
        raise ValueError("Checkpoint execution configuration identity is incompatible")
    payload = validate_checkpoint_payload(envelope)
    evidence_state = (
        payload
        if isinstance(payload, EvidenceReadyPayload)
        else payload.evidence_state
        if isinstance(payload, KnowledgeReadyPayload)
        else payload.knowledge_state.evidence_state
    )
    if evidence_state.plan.topic.strip() != execution_config.topic.strip():
        raise ValueError("Checkpoint topic does not match the immutable execution configuration")
    if evidence_state.plan.budget != execution_config.request.budget:
        raise ValueError("Checkpoint retrieval budget does not match the execution configuration")
    if len(evidence_state.perspectives.perspectives) > execution_config.request.max_perspectives:
        raise ValueError("Checkpoint exceeds the configured perspective limit")
    return payload


class ResearchExecutionConfigSnapshot(BaseModel):
    """Immutable submission-time Native configuration, excluding credentials."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = CHECKPOINT_SCHEMA_VERSION
    workspace_id: UUID
    project_id: UUID
    research_job_id: UUID
    topic: str = Field(min_length=1, max_length=100_000)
    engine_type: Literal["native"]
    request: "NativeRequestConfig"
    provider_profile: "NativeProviderProfile"
    source_scope: Literal["project_scoped_at_execution"] = "project_scoped_at_execution"
    config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_digest(self) -> "ResearchExecutionConfigSnapshot":
        # Excluding unset optional fields preserves digest validation for
        # historical snapshots while accepting normalized round-tripped payloads
        # that include explicit None embedding fields.
        payload_unset = self.model_dump(mode="json", exclude={"config_sha256"}, exclude_unset=True)
        payload_full = self.model_dump(mode="json", exclude={"config_sha256"})
        accepted = {sha256_hex(payload_unset), sha256_hex(payload_full)}
        # Snapshots written before source-mode selection used the same default
        # hybrid behavior but did not include the new request key in the digest.
        request_full = payload_full.get("request")
        if isinstance(request_full, dict) and request_full.get("source_mode") == ResearchSourceMode.HYBRID.value:
            legacy_payload = dict(payload_full)
            legacy_payload["request"] = {k: v for k, v in request_full.items() if k != "source_mode"}
            accepted.add(sha256_hex(legacy_payload))
            profile = legacy_payload.get("provider_profile")
            if isinstance(profile, dict) and profile.get("embedding_provider") is None and profile.get("embedding_model") is None:
                legacy_payload = dict(legacy_payload)
                legacy_payload["provider_profile"] = {
                    k: v for k, v in profile.items() if k not in {"embedding_provider", "embedding_model"}
                }
                accepted.add(sha256_hex(legacy_payload))
        pp = payload_full.get("provider_profile")
        if isinstance(pp, dict) and pp.get("embedding_provider") is None and pp.get("embedding_model") is None:
            payload_compat = dict(payload_full)
            payload_compat["provider_profile"] = {
                k: v for k, v in pp.items() if k not in {"embedding_provider", "embedding_model"}
            }
            accepted.add(sha256_hex(payload_compat))
        if self.config_sha256 not in accepted:
            raise ValueError("Execution configuration digest does not match its content")
        return self

    @classmethod
    def create(cls, **values: Any) -> "ResearchExecutionConfigSnapshot":
        payload = {
            k: (
                v.model_dump(mode="json")
                if isinstance(v, BaseModel)
                else v
            )
            for k, v in values.items()
        }
        payload["schema_version"] = CHECKPOINT_SCHEMA_VERSION
        payload["source_scope"] = "project_scoped_at_execution"
        payload["config_sha256"] = sha256_hex(payload)
        return cls.model_validate(payload)


class ResearchCheckpointEnvelope(BaseModel):
    """Integrity and compatibility envelope around one complete stage payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = CHECKPOINT_SCHEMA_VERSION
    pipeline_compatibility_version: Literal["native-e2e9-v2"] = NATIVE_PIPELINE_COMPATIBILITY_VERSION
    workspace_id: UUID
    project_id: UUID
    research_job_id: UUID
    producing_attempt_id: UUID
    engine_type: Literal["native"]
    completed_stage: Literal["evidence_ready", "knowledge_ready", "report_ready"]
    execution_config_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    payload_bytes: int = Field(ge=1, le=MAX_CHECKPOINT_PAYLOAD_BYTES)
    payload: Dict[str, Any] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_payload_integrity(self) -> "ResearchCheckpointEnvelope":
        encoded = canonical_json_bytes(self.payload)
        if len(encoded) != self.payload_bytes:
            raise ValueError("Checkpoint payload byte length does not match its content")
        if hashlib.sha256(encoded).hexdigest() != self.payload_sha256:
            raise ValueError("Checkpoint payload digest does not match its content")
        return self

    def validate_identity(
        self, *, workspace_id: UUID, research_job_id: UUID, producing_attempt_id: UUID,
        execution_config_sha256: str,
    ) -> None:
        """Reject a validly hashed envelope presented for another execution."""
        if (
            self.workspace_id != workspace_id
            or self.research_job_id != research_job_id
            or self.producing_attempt_id != producing_attempt_id
            or self.execution_config_sha256 != execution_config_sha256
        ):
            raise ValueError("Checkpoint identity does not match the expected execution")

    @classmethod
    def create(
        cls,
        *,
        payload: Dict[str, Any] | CheckpointStagePayload,
        **values: Any,
    ) -> "ResearchCheckpointEnvelope":
        payload_data = serialize_checkpoint_payload(payload) if isinstance(payload, BaseModel) else payload
        encoded = canonical_json_bytes(payload_data)
        if len(encoded) > MAX_CHECKPOINT_PAYLOAD_BYTES:
            raise CheckpointPayloadTooLarge(len(encoded))
        envelope = cls.model_validate({
            "schema_version": CHECKPOINT_SCHEMA_VERSION,
            "pipeline_compatibility_version": NATIVE_PIPELINE_COMPATIBILITY_VERSION,
            "payload_sha256": hashlib.sha256(encoded).hexdigest(),
            "payload_bytes": len(encoded),
            "payload": payload_data,
            **values,
        })
        validate_checkpoint_payload(envelope)
        return envelope

