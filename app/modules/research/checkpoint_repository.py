"""Workspace-scoped read interface for durable Native execution records.

All methods require a caller session whose transaction-local workspace
capability has already been established. SQL predicates repeat the scope as a
defense-in-depth measure; PostgreSQL RLS remains authoritative.
"""

from __future__ import annotations

from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy import and_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.research import ResearchJob
from app.db.models.research_execution import (
    ResearchCheckpoint,
    ResearchExecutionAttempt,
    ResearchExecutionConfig,
)
from app.engine.native.orchestrator.checkpoint_contracts import (
    NATIVE_PIPELINE_COMPATIBILITY_VERSION,
    CheckpointStagePayload,
    EvidenceReadyPayload,
    KnowledgeReadyPayload,
    ReportReadyPayload,
    ResearchCheckpointEnvelope,
    ResearchExecutionConfigSnapshot,
    canonical_json_bytes,
    validate_restorable_checkpoint,
    validate_checkpoint_payload,
)


class CheckpointIntegrityError(ValueError):
    """A persisted snapshot or checkpoint fails its version/integrity contract."""


class ExecutionFenceLost(RuntimeError):
    """The database rejected a write because this worker no longer owns execution."""


class PersistenceAuthorizationError(PermissionError):
    """The database rejected the worker identity or workspace capability."""


class PersistenceConflict(RuntimeError):
    """A repeated persistence request conflicts with immutable stored state."""


def _require_caller_transaction(session: AsyncSession) -> None:
    """Writers never commit or create a transaction outside their caller's unit of work."""
    if not session.in_transaction():
        raise RuntimeError("Checkpoint persistence requires an active caller-owned transaction")


def _raise_persistence_error(exc: Exception) -> None:
    original = getattr(exc, "orig", exc)
    sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    if sqlstate == "40001":
        raise ExecutionFenceLost("Worker execution fence is no longer current") from exc
    if sqlstate == "42501":
        raise PersistenceAuthorizationError("Worker database authorization was rejected") from exc
    if sqlstate == "23505":
        raise PersistenceConflict("Persistence request conflicts with immutable execution history") from exc
    if sqlstate in {"22023", "23503", "23514"}:
        raise CheckpointIntegrityError("Persistence input or relationship is invalid") from exc
    raise exc


class ExecutionAttemptRecorder:
    """Concrete worker-only attempt operations; SQL functions own authorization and fencing."""

    async def begin(
        self,
        *,
        session: AsyncSession,
        workspace_id: UUID,
        research_job_id: UUID,
        fence_generation: int,
        origin: str,
        celery_task_id: Optional[str],
    ) -> ResearchExecutionAttempt:
        _require_caller_transaction(session)
        try:
            attempt_id = await session.scalar(
                text("""SELECT public.start_research_execution_attempt(
                    :workspace_id, :research_job_id, :fence_generation, :origin, :celery_task_id
                )"""),
                {
                    "workspace_id": workspace_id,
                    "research_job_id": research_job_id,
                    "fence_generation": fence_generation,
                    "origin": origin,
                    "celery_task_id": celery_task_id,
                },
            )
        except Exception as exc:
            _raise_persistence_error(exc)
        attempt = await CheckpointRepository.get_attempt(
            session,
            workspace_id=workspace_id,
            research_job_id=research_job_id,
            attempt_id=attempt_id,
        )
        if attempt is None:
            raise CheckpointIntegrityError("Attempt recorder returned no visible attempt")
        return attempt

    async def finish(
        self,
        *,
        session: AsyncSession,
        workspace_id: UUID,
        research_job_id: UUID,
        attempt_id: UUID,
        expected_fence_generation: int,
        terminal_state: str,
        failure_code: Optional[str] = None,
        sanitized_failure_message: Optional[str] = None,
    ) -> ResearchExecutionAttempt:
        _require_caller_transaction(session)
        try:
            await session.execute(
                text("""SELECT public.finish_research_execution_attempt(
                    :workspace_id, :research_job_id, :attempt_id, :fence_generation,
                    :terminal_state, :failure_code, :failure_message
                )"""),
                {
                    "workspace_id": workspace_id,
                    "research_job_id": research_job_id,
                    "attempt_id": attempt_id,
                    "fence_generation": expected_fence_generation,
                    "terminal_state": terminal_state,
                    "failure_code": failure_code,
                    "failure_message": sanitized_failure_message,
                },
            )
        except Exception as exc:
            _raise_persistence_error(exc)
        attempt = await CheckpointRepository.get_attempt(
            session,
            workspace_id=workspace_id,
            research_job_id=research_job_id,
            attempt_id=attempt_id,
        )
        if attempt is None:
            raise CheckpointIntegrityError("Attempt finalizer returned no visible attempt")
        return attempt


class CheckpointPublisher:
    """Concrete publisher that delegates atomic authorization/fencing to PostgreSQL."""

    async def publish(
        self,
        *,
        session: AsyncSession,
        workspace_id: UUID,
        project_id: UUID,
        research_job_id: UUID,
        expected_attempt_id: UUID,
        expected_fence_generation: int,
        execution_config_id: UUID,
        execution_config: ResearchExecutionConfigSnapshot,
        completed_stage: str,
        payload: CheckpointStagePayload | Dict[str, Any],
    ) -> tuple[UUID, ResearchCheckpointEnvelope]:
        _require_caller_transaction(session)
        if (
            execution_config.workspace_id != workspace_id
            or execution_config.project_id != project_id
            or execution_config.research_job_id != research_job_id
        ):
            raise CheckpointIntegrityError("Execution configuration identity does not match publication scope")
        if isinstance(payload, dict):
            payload_model = {
                "evidence_ready": EvidenceReadyPayload,
                "knowledge_ready": KnowledgeReadyPayload,
                "report_ready": ReportReadyPayload,
            }.get(completed_stage)
            if payload_model is None:
                raise CheckpointIntegrityError("Unsupported checkpoint stage")
            payload = payload_model.model_validate(payload)
        envelope = ResearchCheckpointEnvelope.create(
            workspace_id=workspace_id,
            project_id=project_id,
            research_job_id=research_job_id,
            producing_attempt_id=expected_attempt_id,
            engine_type="native",
            completed_stage=completed_stage,
            execution_config_sha256=execution_config.config_sha256,
            payload=payload,
        )
        validate_restorable_checkpoint(
            envelope,
            workspace_id=workspace_id,
            project_id=project_id,
            research_job_id=research_job_id,
            producing_attempt_id=expected_attempt_id,
            execution_config=execution_config,
        )
        canonical_payload = canonical_json_bytes(envelope.payload)
        try:
            checkpoint_id = await session.scalar(
                text("""SELECT public.publish_research_checkpoint(
                    :workspace_id, :project_id, :research_job_id, :attempt_id,
                    :fence_generation, :execution_config_id, :engine_type, :completed_stage,
                    :schema_version, :pipeline_version, :config_sha256, :canonical_payload
                )"""),
                {
                    "workspace_id": workspace_id,
                    "project_id": project_id,
                    "research_job_id": research_job_id,
                    "attempt_id": expected_attempt_id,
                    "fence_generation": expected_fence_generation,
                    "execution_config_id": execution_config_id,
                    "engine_type": envelope.engine_type,
                    "completed_stage": envelope.completed_stage,
                    "schema_version": envelope.schema_version,
                    "pipeline_version": envelope.pipeline_compatibility_version,
                    "config_sha256": envelope.execution_config_sha256,
                    "canonical_payload": canonical_payload,
                },
            )
        except Exception as exc:
            _raise_persistence_error(exc)
        return checkpoint_id, envelope


class CheckpointRepository:
    """Read and validate execution snapshots/checkpoints within one workspace."""

    @staticmethod
    async def get_execution_config(
        session: AsyncSession, *, workspace_id: UUID, research_job_id: UUID
    ) -> Optional[ResearchExecutionConfigSnapshot]:
        stored = await CheckpointRepository.get_execution_config_record(
            session, workspace_id=workspace_id, research_job_id=research_job_id
        )
        return stored[1] if stored is not None else None

    @staticmethod
    async def get_execution_config_record(
        session: AsyncSession, *, workspace_id: UUID, research_job_id: UUID
    ) -> Optional[tuple[ResearchExecutionConfig, ResearchExecutionConfigSnapshot]]:
        """Load the immutable row and its validated snapshot in the caller's scope."""
        result = await session.execute(
            select(ResearchExecutionConfig, ResearchJob.project_id)
            .join(
                ResearchJob,
                and_(
                    ResearchJob.workspace_id == ResearchExecutionConfig.workspace_id,
                    ResearchJob.id == ResearchExecutionConfig.research_job_id,
                ),
            )
            .where(
                ResearchExecutionConfig.workspace_id == workspace_id,
                ResearchExecutionConfig.research_job_id == research_job_id,
            )
        )
        record = result.one_or_none()
        if record is None:
            return None
        row, job_project_id = record
        try:
            snapshot = ResearchExecutionConfigSnapshot.model_validate(row.config_json)
        except Exception as exc:
            raise CheckpointIntegrityError("Stored execution configuration is invalid") from exc
        if (
            snapshot.workspace_id != workspace_id
            or snapshot.research_job_id != research_job_id
            or snapshot.project_id != job_project_id
            or snapshot.schema_version != row.schema_version
            or snapshot.engine_type != row.engine_type
            or snapshot.config_sha256 != row.config_sha256
        ):
            raise CheckpointIntegrityError("Stored execution configuration identity or digest mismatch")
        return row, snapshot

    @staticmethod
    async def get_checkpoint(
        session: AsyncSession,
        *,
        workspace_id: UUID,
        research_job_id: UUID,
        checkpoint_id: UUID,
        expected_config: ResearchExecutionConfigSnapshot,
    ) -> Optional[ResearchCheckpointEnvelope]:
        result = await session.execute(
            select(ResearchCheckpoint).where(
                ResearchCheckpoint.workspace_id == workspace_id,
                ResearchCheckpoint.research_job_id == research_job_id,
                ResearchCheckpoint.id == checkpoint_id,
            )
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return CheckpointRepository._validate_checkpoint_row(
            row,
            workspace_id=workspace_id,
            research_job_id=research_job_id,
            expected_config=expected_config,
        )

    @staticmethod
    def _validate_checkpoint_row(
        row: ResearchCheckpoint,
        *,
        workspace_id: UUID,
        research_job_id: UUID,
        expected_config: ResearchExecutionConfigSnapshot,
    ) -> ResearchCheckpointEnvelope:
        if (
            expected_config.workspace_id != workspace_id
            or expected_config.research_job_id != research_job_id
            or row.execution_config_sha256 != expected_config.config_sha256
        ):
            raise CheckpointIntegrityError("Checkpoint belongs to a different execution configuration")
        try:
            envelope = ResearchCheckpointEnvelope.model_validate({
                "schema_version": row.schema_version,
                "pipeline_compatibility_version": row.pipeline_compatibility_version,
                "workspace_id": workspace_id,
                "project_id": expected_config.project_id,
                "research_job_id": research_job_id,
                "producing_attempt_id": row.producing_attempt_id,
                "engine_type": row.engine_type,
                "completed_stage": row.completed_stage,
                "execution_config_sha256": row.execution_config_sha256,
                "payload_sha256": row.payload_sha256,
                "payload_bytes": row.payload_bytes,
                "payload": row.payload_json,
            })
        except Exception as exc:
            raise CheckpointIntegrityError("Stored checkpoint failed integrity validation") from exc
        if envelope.pipeline_compatibility_version != NATIVE_PIPELINE_COMPATIBILITY_VERSION:
            raise CheckpointIntegrityError("Checkpoint pipeline version is not supported")
        try:
            validate_checkpoint_payload(envelope)
        except Exception as exc:
            raise CheckpointIntegrityError("Stored checkpoint stage payload is incomplete or invalid") from exc
        return envelope

    @staticmethod
    async def get_attempt(
        session: AsyncSession,
        *,
        workspace_id: UUID,
        research_job_id: UUID,
        attempt_id: UUID,
    ) -> Optional[ResearchExecutionAttempt]:
        result = await session.execute(
            select(ResearchExecutionAttempt).where(
                ResearchExecutionAttempt.workspace_id == workspace_id,
                ResearchExecutionAttempt.research_job_id == research_job_id,
                ResearchExecutionAttempt.id == attempt_id,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_attempt_by_fence_generation(
        session: AsyncSession,
        *,
        workspace_id: UUID,
        research_job_id: UUID,
        fence_generation: int,
    ) -> Optional[ResearchExecutionAttempt]:
        result = await session.execute(
            select(ResearchExecutionAttempt).where(
                ResearchExecutionAttempt.workspace_id == workspace_id,
                ResearchExecutionAttempt.research_job_id == research_job_id,
                ResearchExecutionAttempt.fence_generation == fence_generation,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_active_attempt(
        session: AsyncSession,
        *,
        workspace_id: UUID,
        research_job_id: UUID,
        fence_generation: int,
    ) -> Optional[ResearchExecutionAttempt]:
        result = await session.execute(
            select(ResearchExecutionAttempt)
            .join(
                ResearchJob,
                and_(
                    ResearchJob.workspace_id == ResearchExecutionAttempt.workspace_id,
                    ResearchJob.id == ResearchExecutionAttempt.research_job_id,
                    ResearchJob.attempt_count == ResearchExecutionAttempt.fence_generation,
                ),
            )
            .where(
                ResearchExecutionAttempt.workspace_id == workspace_id,
                ResearchExecutionAttempt.research_job_id == research_job_id,
                ResearchExecutionAttempt.fence_generation == fence_generation,
                ResearchExecutionAttempt.state == "running",
                ResearchJob.status == "running",
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def associate_source(
        session: AsyncSession,
        *,
        workspace_id: UUID,
        research_job_id: UUID,
        consuming_attempt_id: UUID,
        fence_generation: int,
        checkpoint_id: UUID,
        expected_config: ResearchExecutionConfigSnapshot,
    ) -> UUID:
        _require_caller_transaction(session)
        checkpoint = await CheckpointRepository.get_checkpoint(
            session,
            workspace_id=workspace_id,
            research_job_id=research_job_id,
            checkpoint_id=checkpoint_id,
            expected_config=expected_config,
        )
        if checkpoint is None:
            raise CheckpointIntegrityError("Checkpoint source does not exist in the authorized job scope")
        validate_restorable_checkpoint(
            checkpoint,
            workspace_id=workspace_id,
            project_id=expected_config.project_id,
            research_job_id=research_job_id,
            producing_attempt_id=checkpoint.producing_attempt_id,
            execution_config=expected_config,
        )
        try:
            source_id = await session.scalar(
                text("""SELECT public.associate_research_attempt_checkpoint(
                    :workspace_id, :research_job_id, :consuming_attempt_id,
                    :fence_generation, :checkpoint_id, :config_sha256
                )"""),
                {
                    "workspace_id": workspace_id,
                    "research_job_id": research_job_id,
                    "consuming_attempt_id": consuming_attempt_id,
                    "fence_generation": fence_generation,
                    "checkpoint_id": checkpoint_id,
                    "config_sha256": expected_config.config_sha256,
                },
            )
        except Exception as exc:
            _raise_persistence_error(exc)
        return source_id

    @staticmethod
    async def list_candidate_checkpoints(
        session: AsyncSession,
        *,
        workspace_id: UUID,
        research_job_id: UUID,
        expected_config: ResearchExecutionConfigSnapshot,
        limit: int = 20,
    ) -> list[ResearchCheckpointEnvelope]:
        """Return integrity- and stage-contract-valid candidates for compatibility checks."""
        if not 1 <= limit <= 50:
            raise ValueError("Checkpoint candidate limit must be between 1 and 50")
        if (
            expected_config.workspace_id != workspace_id
            or expected_config.research_job_id != research_job_id
        ):
            raise CheckpointIntegrityError("Execution configuration identity mismatch")
        result = await session.execute(
            select(ResearchCheckpoint)
            .where(
                ResearchCheckpoint.workspace_id == workspace_id,
                ResearchCheckpoint.research_job_id == research_job_id,
                ResearchCheckpoint.execution_config_sha256 == expected_config.config_sha256,
            )
            .order_by(ResearchCheckpoint.created_at.desc(), ResearchCheckpoint.id.desc())
            .limit(limit)
        )
        rows = result.scalars().all()
        return [
            CheckpointRepository._validate_checkpoint_row(
                row,
                workspace_id=workspace_id,
                research_job_id=research_job_id,
                expected_config=expected_config,
            )
            for row in rows
        ]

