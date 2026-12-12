"""Authoritative, transaction-scoped manual resume eligibility and dispatch."""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import case, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppException, ConflictError, NotFoundError
from app.db.models.outbox import OutboxEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.research_execution import (
    ResearchCheckpoint,
    ResearchExecutionAttempt,
    ResearchExecutionConfig,
    ResearchResumeRequest,
)
from app.db.models.workspaces import Workspace
from app.engine.native.orchestrator.checkpoint_contracts import (
    NATIVE_PIPELINE_COMPATIBILITY_VERSION,
    ResearchCheckpointEnvelope,
    ResearchExecutionConfigSnapshot,
    validate_restorable_checkpoint,
)
from app.modules.research.checkpoint_repository import (
    CheckpointIntegrityError,
    CheckpointRepository,
)
from app.modules.activity import (
    ActivityActorType, ActivityCategory, ActivityEventInput, ActivityEventType,
    ActivityResourceType, append_activity_event, research_display_label, stable_activity_key,
)

logger = logging.getLogger("storm_ai.research_resume")

RESUMABLE_FAILURE_CODES = frozenset(
    {
        "worker_interrupted",
        "execution_timeout",
        "provider_timeout",
        "provider_connection",
        "provider_rate_limit",
        "provider_quota",
        "provider_authentication",
        "transient_storage",
        "checkpoint_storage_transient",
    }
)
MAX_CHECKPOINT_CANDIDATES = 25


@dataclass(frozen=True)
class ResumeEligibility:
    eligible: bool
    reason: Optional[str] = None
    checkpoint: Optional[ResearchCheckpointEnvelope] = None
    checkpoint_created_at: Optional[datetime] = None


def _recovery_gate_reason() -> Optional[str]:
    if not settings.NATIVE_CHECKPOINT_INTEGRATION_ENABLED:
        return "recovery_disabled"
    if not settings.NATIVE_CHECKPOINT_RUNTIME_READY:
        return "recovery_not_ready"
    return None


async def _load_compatible_checkpoint(
    session: AsyncSession,
    *,
    job: ResearchJob,
    config_row: ResearchExecutionConfig,
    config: ResearchExecutionConfigSnapshot,
) -> tuple[Optional[ResearchCheckpointEnvelope], Optional[datetime]]:
    stage_priority = case(
        (ResearchCheckpoint.completed_stage == "report_ready", 3),
        (ResearchCheckpoint.completed_stage == "knowledge_ready", 2),
        (ResearchCheckpoint.completed_stage == "evidence_ready", 1),
        else_=0,
    )
    candidates = (
        await session.execute(
            select(
                ResearchCheckpoint.id,
                ResearchCheckpoint.created_at,
                ResearchExecutionAttempt.fence_generation,
            )
            .join(
                ResearchExecutionAttempt,
                (ResearchExecutionAttempt.workspace_id == ResearchCheckpoint.workspace_id)
                & (ResearchExecutionAttempt.research_job_id == ResearchCheckpoint.research_job_id)
                & (ResearchExecutionAttempt.id == ResearchCheckpoint.producing_attempt_id),
            )
            .where(
                ResearchCheckpoint.workspace_id == job.workspace_id,
                ResearchCheckpoint.research_job_id == job.id,
                ResearchCheckpoint.execution_config_id == config_row.id,
                ResearchCheckpoint.execution_config_sha256 == config.config_sha256,
                ResearchCheckpoint.engine_type == "native",
                ResearchCheckpoint.schema_version == 1,
                ResearchCheckpoint.pipeline_compatibility_version == NATIVE_PIPELINE_COMPATIBILITY_VERSION,
                ResearchCheckpoint.completed_stage.in_(
                    ("evidence_ready", "knowledge_ready", "report_ready")
                ),
                ResearchCheckpoint.payload_bytes.between(1, 8 * 1024 * 1024),
                ResearchExecutionAttempt.state.in_(("failed", "interrupted")),
                ResearchExecutionAttempt.fence_generation <= job.attempt_count,
            )
            .order_by(
                stage_priority.desc(),
                ResearchExecutionAttempt.fence_generation.desc(),
                ResearchCheckpoint.created_at.desc(),
                ResearchCheckpoint.id.desc(),
            )
            .limit(MAX_CHECKPOINT_CANDIDATES)
        )
    ).all()

    for checkpoint_id, created_at, generation in candidates:
        try:
            envelope = await CheckpointRepository.get_checkpoint(
                session,
                workspace_id=job.workspace_id,
                research_job_id=job.id,
                checkpoint_id=checkpoint_id,
                expected_config=config,
            )
            if envelope is None:
                continue
            producer = await CheckpointRepository.get_attempt(
                session,
                workspace_id=job.workspace_id,
                research_job_id=job.id,
                attempt_id=envelope.producing_attempt_id,
            )
            if (
                producer is None
                or producer.state not in {"failed", "interrupted"}
                or producer.fence_generation != generation
                or producer.fence_generation > job.attempt_count
            ):
                continue
            validate_restorable_checkpoint(
                envelope,
                workspace_id=job.workspace_id,
                project_id=job.project_id,
                research_job_id=job.id,
                producing_attempt_id=producer.id,
                execution_config=config,
            )
            return envelope, created_at
        except (CheckpointIntegrityError, ValueError):
            # Candidate-local incompatibility permits checking the next bounded
            # metadata candidate. Authorization/database failures propagate.
            logger.info(
                "Resume checkpoint candidate rejected job_id=%s checkpoint_id=%s generation=%s reason=invalid_candidate",
                job.id,
                checkpoint_id,
                generation,
            )
    return None, None


async def evaluate_resume_eligibility(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    job: ResearchJob,
    can_execute: bool,
) -> ResumeEligibility:
    """Evaluate detail-level eligibility; callers must already authorize workspace access."""
    if not can_execute:
        return ResumeEligibility(False, "research_permission_required")
    gate_reason = _recovery_gate_reason()
    if gate_reason:
        return ResumeEligibility(False, gate_reason)
    if job.workspace_id != workspace_id:
        return ResumeEligibility(False, "job_not_found")
    if job.engine_type != "native":
        return ResumeEligibility(False, "unsupported_engine")
    if job.status != "failed":
        return ResumeEligibility(False, "job_not_eligible")

    project = await session.scalar(
        select(Project.id).where(
            Project.id == job.project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        )
    )
    if project is None:
        return ResumeEligibility(False, "required_resource_unavailable")
    workspace = await session.scalar(
        select(Workspace.id).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
    )
    if workspace is None:
        return ResumeEligibility(False, "required_resource_unavailable")

    active = await session.scalar(
        select(ResearchExecutionAttempt.id).where(
            ResearchExecutionAttempt.workspace_id == workspace_id,
            ResearchExecutionAttempt.research_job_id == job.id,
            ResearchExecutionAttempt.state == "running",
        ).limit(1)
    )
    if active is not None:
        return ResumeEligibility(False, "active_attempt_reconciliation_required")

    active_dispatch = await session.scalar(
        select(OutboxEvent.id)
        .where(
            OutboxEvent.workspace_id == workspace_id,
            OutboxEvent.aggregate_type == "research_jobs",
            OutboxEvent.aggregate_id == job.id,
            OutboxEvent.event_type == "job.dispatch",
            OutboxEvent.status.in_(("pending", "processing")),
        )
        .limit(1)
    )
    if active_dispatch is not None:
        return ResumeEligibility(False, "dispatch_reconciliation_required")

    if job.attempt_count >= settings.JOB_MAX_EXECUTION_ATTEMPTS + 1:
        return ResumeEligibility(False, "resume_limit_reached")

    latest_attempt = await session.scalar(
        select(ResearchExecutionAttempt).where(
            ResearchExecutionAttempt.workspace_id == workspace_id,
            ResearchExecutionAttempt.research_job_id == job.id,
            ResearchExecutionAttempt.fence_generation == job.attempt_count,
        )
    )
    if (
        latest_attempt is None
        or latest_attempt.state not in {"failed", "interrupted"}
        or latest_attempt.failure_code not in RESUMABLE_FAILURE_CODES
    ):
        return ResumeEligibility(False, "failure_not_recoverable")

    try:
        stored_config = await CheckpointRepository.get_execution_config_record(
            session, workspace_id=workspace_id, research_job_id=job.id
        )
    except CheckpointIntegrityError:
        return ResumeEligibility(False, "execution_configuration_incompatible")
    if stored_config is None:
        return ResumeEligibility(False, "execution_configuration_missing")
    config_row, config = stored_config
    if (
        config.engine_type != "native"
        or config.topic != job.topic
        or config.project_id != job.project_id
        or config.workspace_id != workspace_id
        or config.research_job_id != job.id
        or config.request.is_offline != bool(settings.STORM_MOCK_ENGINE)
        or config.provider_profile.model_dump()
        != {
            "mock_mode": bool(settings.STORM_MOCK_ENGINE),
            "openai_model": str(settings.OPENAI_MODEL),
            "tavily_search_depth": str(settings.TAVILY_SEARCH_DEPTH),
            "tavily_max_results": int(settings.TAVILY_MAX_RESULTS),
            "embedding_provider": getattr(settings, "EMBEDDING_PROVIDER", None),
            "embedding_model": getattr(settings, "EMBEDDING_MODEL", None),
        }
    ):
        return ResumeEligibility(False, "execution_configuration_incompatible")

    checkpoint, created_at = await _load_compatible_checkpoint(
        session, job=job, config_row=config_row, config=config
    )
    if checkpoint is None:
        return ResumeEligibility(False, "no_compatible_checkpoint")
    return ResumeEligibility(True, checkpoint=checkpoint, checkpoint_created_at=created_at)


def _require_resume_eligibility(result: ResumeEligibility) -> ResearchCheckpointEnvelope:
    if result.eligible and result.checkpoint is not None:
        return result.checkpoint
    reason = result.reason or "job_not_eligible"
    if reason in {"recovery_disabled", "recovery_not_ready"}:
        raise AppException(503, "Research recovery is unavailable", error_code=reason.upper())
    if reason == "job_not_found":
        raise NotFoundError("Research job not found", error_code="RESEARCH_JOB_NOT_FOUND")
    raise ConflictError("Research job is not currently resumable", error_code=reason.upper())


async def resume_research_job(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    user_id: uuid.UUID,
    idempotency_key: str,
) -> tuple[ResearchJob, str, datetime, bool]:
    """Atomically requeue the same job, persist restoration dispatch, and store replay receipt."""
    key = idempotency_key.strip()
    if not key or len(key) > 255:
        raise AppException(400, "A valid Idempotency-Key header is required", error_code="INVALID_IDEMPOTENCY_KEY")
    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    fingerprint = hashlib.sha256(
        f"manual_resume:v1:{workspace_id}:{job_id}:{user_id}".encode("ascii")
    ).hexdigest()
    if not session.in_transaction():
        raise RuntimeError("Resume acceptance requires the authorized request transaction")

    try:
        job = await session.scalar(
            select(ResearchJob)
            .where(ResearchJob.workspace_id == workspace_id, ResearchJob.id == job_id)
            .with_for_update()
        )
        if job is None:
            raise NotFoundError("Research job not found", error_code="RESEARCH_JOB_NOT_FOUND")

        previous = await session.scalar(
            select(ResearchResumeRequest).where(
                ResearchResumeRequest.workspace_id == workspace_id,
                ResearchResumeRequest.research_job_id == job_id,
                ResearchResumeRequest.user_id == user_id,
                ResearchResumeRequest.idempotency_key_sha256 == key_hash,
            )
        )
        if previous is not None:
            if previous.request_fingerprint != fingerprint:
                raise ConflictError("Idempotency key was already used for a different request", error_code="IDEMPOTENCY_KEY_CONFLICT")
            await session.commit()
            return job, previous.checkpoint_stage, previous.checkpoint_created_at, True

        eligibility = await evaluate_resume_eligibility(
            session, workspace_id=workspace_id, job=job, can_execute=True
        )
        checkpoint = _require_resume_eligibility(eligibility)
        if eligibility.checkpoint_created_at is None:
            raise ConflictError("Selected checkpoint metadata is unavailable", error_code="NO_COMPATIBLE_CHECKPOINT")

        # Recheck mutable resources under row locks before creating dispatch intent.
        active_workspace = await session.scalar(
            select(Workspace.id).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None)).with_for_update()
        )
        active_project = await session.scalar(
            select(Project.id).where(
                Project.id == job.project_id,
                Project.workspace_id == workspace_id,
                Project.deleted_at.is_(None),
            ).with_for_update()
        )
        if active_workspace is None or active_project is None:
            raise ConflictError("Workspace or project is no longer available", error_code="REQUIRED_RESOURCE_UNAVAILABLE")

        previous_payload = await session.scalar(
            select(OutboxEvent.payload)
            .where(
                OutboxEvent.workspace_id == workspace_id,
                OutboxEvent.aggregate_type == "research_jobs",
                OutboxEvent.aggregate_id == job.id,
                OutboxEvent.event_type == "job.dispatch",
            )
            .order_by(OutboxEvent.created_at.desc(), OutboxEvent.id.desc())
            .limit(1)
        )
        prior = previous_payload if isinstance(previous_payload, dict) else {}
        parameters = prior.get("parameters") if isinstance(prior.get("parameters"), dict) else {}
        checkpoint_row_id = await session.scalar(
            select(ResearchCheckpoint.id).where(
                ResearchCheckpoint.workspace_id == workspace_id,
                ResearchCheckpoint.research_job_id == job.id,
                ResearchCheckpoint.producing_attempt_id == checkpoint.producing_attempt_id,
                ResearchCheckpoint.completed_stage == checkpoint.completed_stage,
                ResearchCheckpoint.execution_config_sha256 == checkpoint.execution_config_sha256,
                ResearchCheckpoint.payload_sha256 == checkpoint.payload_sha256,
            )
        )
        if checkpoint_row_id is None:
            raise ConflictError("Selected checkpoint is no longer available", error_code="NO_COMPATIBLE_CHECKPOINT")
        payload = {
            "job_id": str(job.id),
            "workspace_id": str(workspace_id),
            "project_id": str(job.project_id),
            "topic": job.topic,
            "engine_type": "native",
            "parameters": parameters,
            "execution_origin": "manual_resume",
            "checkpoint_restore": {
                "checkpoint_id": str(checkpoint_row_id),
                "producing_attempt_id": str(checkpoint.producing_attempt_id),
            },
        }

        if session.bind is not None and session.bind.dialect.name == "postgresql":
            admitted = await session.scalar(
                text("SELECT public.admit_research_submission(:user_id, :per_user, :global_limit)"),
                {
                    "user_id": user_id,
                    "per_user": settings.RESEARCH_MAX_QUEUED_PER_USER,
                    "global_limit": settings.RESEARCH_MAX_QUEUED_GLOBAL,
                },
            )
            if admitted is not True:
                raise ConflictError(
                    "Research queue capacity is currently full. Try again after queued work progresses.",
                    error_code="RESEARCH_CAPACITY_REACHED",
                )

        event = OutboxEvent(
            workspace_id=workspace_id,
            aggregate_type="research_jobs",
            aggregate_id=job.id,
            event_type="job.dispatch",
            payload=payload,
            status="pending",
            retry_count=0,
        )
        # The database AFTER INSERT binding trigger accepts only preclaim job
        # states. Keep this transition in the same transaction as the event.
        recovered_at = datetime.now(timezone.utc)
        job.status = "queued"
        await session.flush()
        session.add(event)
        await session.flush()
        job.current_dispatch_event_id = event.id
        job.error_message = None
        job.completed_at = None
        job.heartbeat_at = None
        job.celery_task_id = None
        job.execution_time_seconds = None
        await session.flush()

        session.add(
            ResearchResumeRequest(
                workspace_id=workspace_id,
                research_job_id=job.id,
                user_id=user_id,
                idempotency_key_sha256=key_hash,
                request_fingerprint=fingerprint,
                checkpoint_id=checkpoint_row_id,
                checkpoint_stage=checkpoint.completed_stage,
                checkpoint_created_at=eligibility.checkpoint_created_at,
                outbox_event_id=event.id,
            )
        )
        await session.flush()
        await append_activity_event(session, ActivityEventInput(
            workspace_id=workspace_id,
            category=ActivityCategory.RESEARCH,
            event_type=ActivityEventType.RESEARCH_RECOVERED,
            occurred_at=recovered_at,
            actor_type=ActivityActorType.USER,
            actor_user_id=user_id,
            resource_type=ActivityResourceType.RESEARCH_JOB,
            resource_id=job.id,
            related_project_id=job.project_id,
            resource_label=research_display_label(job.topic),
            idempotency_key=stable_activity_key("research.recovered", workspace_id, job.id, key_hash),
        ))
        await session.commit()
        logger.info(
            "Manual resume accepted job_id=%s workspace_id=%s checkpoint_stage=%s outcome=queued",
            job.id,
            workspace_id,
            checkpoint.completed_stage,
        )
        return job, checkpoint.completed_stage, eligibility.checkpoint_created_at, False
    except IntegrityError as exc:
        await session.rollback()
        logger.warning("Manual resume transaction conflicted job_id=%s workspace_id=%s", job_id, workspace_id)
        raise ConflictError("Research resume request conflicts with an existing transition", error_code="RESUME_TRANSACTION_CONFLICT") from exc
    except DBAPIError as exc:
        await session.rollback()
        logger.error(
            "Manual resume transaction failed job_id=%s workspace_id=%s reason=database_operation_failed",
            job_id,
            workspace_id,
        )
        raise AppException(503, "Research resume could not be accepted", error_code="RESUME_TRANSACTION_FAILED") from exc
    except BaseException:
        await session.rollback()
        raise
