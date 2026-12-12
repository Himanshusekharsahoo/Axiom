"""Storm AI Stale Job & Worker Crash Recovery Service.

Identifies and recovers jobs stuck in 'running', 'dispatching', or abandoned
'cancel_requested' states due to ungraceful worker termination, container
restarts, or OOM kills:
- Eligible stale jobs below the execution attempt limit are atomically reset
  to 'queued' and paired with a transactional outbox event for redispatch.
- Jobs at or above the execution attempt limit become permanently 'failed'.
- Abandoned 'cancel_requested' jobs are finalized to 'cancelled' without retry.

Checkpoint-aware automatic recovery (E2) extends this service to:
- Reconcile abandoned durable execution attempts through the protected
  public.reconcile_stale_execution_attempt function. Mandatory reconciliation
  failures abort the recovery transaction; the job is never requeued while an
  abandoned attempt remains unresolved.
- Select the highest compatible durable checkpoint for checkpoint-aware
  continuation through public.select_recovery_checkpoint.
- Create trusted restoration outbox events binding checkpoint identity,
  producing attempt identity, and pre-claim generation.
- Reconcile expired queued worker capabilities through bounded redispatch.

Checkpoint-aware automatic recovery remains disabled unless
NATIVE_CHECKPOINT_INTEGRATION_ENABLED and NATIVE_CHECKPOINT_RUNTIME_READY are
both true (they default to false).

Duplicate dispatch prevention relies on authoritative job-row locking (FOR
UPDATE) inside the recovery transaction plus a database partial unique index
on active outbox dispatch events (migration 0020).
"""
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.db.models.outbox import OutboxEvent
from app.db.models.research import ResearchJob
from app.db.session import set_dispatcher_context
from app.modules.activity import (
    ActivityActorType,
    ActivityCategory,
    ActivityEventInput,
    ActivityEventType,
    ActivityResourceType,
    append_activity_event,
    research_display_label,
    stable_activity_key,
)
from app.services.event_stream import EventStreamService, EventType, get_async_redis_client
logger = logging.getLogger("storm_ai.recovery")

# ---------------------------------------------------------------------------
# Reconciliation outcome types (E2-R01)
# ---------------------------------------------------------------------------

class _ReconciliationResult:
    """Outcome of mandatory stale-attempt reconciliation.

    Distinguishes legitimate absence of a historical attempt from a successful
    reconciliation and from an actual failure that must abort recovery.
    """

    __slots__ = ("kind", "attempt_id")

    def __init__(self, kind: str, attempt_id: Optional[uuid.UUID] = None) -> None:
        self.kind = kind  # "reconciled" | "no_attempt" | "failed"
        self.attempt_id = attempt_id

    @classmethod
    def reconciled(cls, attempt_id: uuid.UUID) -> "_ReconciliationResult":
        return cls("reconciled", attempt_id)

    @classmethod
    def no_attempt(cls) -> "_ReconciliationResult":
        return cls("no_attempt")

    @classmethod
    def failed(cls) -> "_ReconciliationResult":
        return cls("failed")
class StaleJobRecoveryService:
    """Service detecting and recovering orphaned or crashed research jobs."""

    @staticmethod
    async def _record_sqlite_recovery_activity(
        session: AsyncSession,
        *,
        job_id: uuid.UUID,
        workspace_id: uuid.UUID,
        topic: str,
        status: str,
        attempt_count: int,
        occurred_at: datetime,
    ) -> None:
        """Record non-PostgreSQL stale transitions in their caller-owned transaction.

        PostgreSQL records these events inside recover_stale_research_jobs(),
        whose SECURITY DEFINER transaction owns the authoritative transition.
        """
        event_type = {
            "queued": ActivityEventType.RESEARCH_RECOVERED,
            "failed": ActivityEventType.RESEARCH_FAILED,
            "cancelled": ActivityEventType.RESEARCH_CANCELLED,
        }[status]
        metadata = {"failure_code": "timeout"} if status == "failed" else {}
        await append_activity_event(
            session,
            ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.RESEARCH,
                event_type=event_type,
                occurred_at=occurred_at,
                actor_type=ActivityActorType.SYSTEM,
                resource_type=ActivityResourceType.RESEARCH_JOB,
                resource_id=job_id,
                resource_label=research_display_label(topic),
                metadata=metadata,
                idempotency_key=stable_activity_key(
                    "research.stale_recovery", workspace_id, job_id,
                    event_type.value, attempt_count,
                    occurred_at.astimezone(timezone.utc).isoformat(),
                ),
            ),
        )

    @staticmethod
    def _max_stored_attempt_count(max_execution_attempts: int) -> int:
        """Translate actual execution limit into stored ResearchJob.attempt_count ceiling.
        ResearchJob.attempt_count initializes at 1 in 'queued' and increments by 1
        on each worker claim (1st execution -> 2, 2nd -> 3, 3rd -> 4).
        """
        return max_execution_attempts + 1
    @staticmethod
    def _is_checkpoint_aware_enabled() -> bool:
        """Return True only when both checkpoint-aware recovery gates are explicitly enabled."""
        return bool(
            getattr(settings, "NATIVE_CHECKPOINT_INTEGRATION_ENABLED", False)
            and getattr(settings, "NATIVE_CHECKPOINT_RUNTIME_READY", False)
        )
    @staticmethod
    async def _build_retry_outbox_payload(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        project_id: uuid.UUID,
        topic: str,
        engine_type: str,
        checkpoint_id: Optional[uuid.UUID] = None,
        producing_attempt_id: Optional[uuid.UUID] = None,
        restoration_origin: str = "automatic_retry",
    ) -> Dict[str, Any]:
        """Reuse the original dispatch payload when available so execution parameters persist across retries.
        When checkpoint_id and producing_attempt_id are provided, the payload includes
        a trusted restoration intent binding the checkpoint and producing attempt to
        the dispatch event.
        """
        prior_stmt = (
            select(OutboxEvent.payload)
            .where(
                OutboxEvent.workspace_id == workspace_id,
                OutboxEvent.aggregate_type == "research_jobs",
                OutboxEvent.aggregate_id == job_id,
                OutboxEvent.event_type == "job.dispatch",
            )
            .order_by(OutboxEvent.created_at.desc(), OutboxEvent.id.desc())
            .limit(1)
        )
        prior_payload = (await session.execute(prior_stmt)).scalar_one_or_none()
        base: Dict[str, Any] = {}
        if isinstance(prior_payload, dict):
            base = dict(prior_payload)
        base.update(
            {
                "job_id": str(job_id),
                "workspace_id": str(workspace_id),
                "project_id": str(project_id),
                "topic": topic,
                "engine_type": engine_type,
                "parameters": base.get("parameters", {}),
            }
        )
        if checkpoint_id is not None or producing_attempt_id is not None:
            base["checkpoint_restore"] = {
                "checkpoint_id": str(checkpoint_id),
                "producing_attempt_id": str(producing_attempt_id),
            }
            base["execution_origin"] = restoration_origin
        return base
    @staticmethod
    async def _reconcile_stale_attempt(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        research_job_id: uuid.UUID,
        fence_generation: int,
    ) -> _ReconciliationResult:
        """Reconcile an abandoned durable execution attempt through the protected DB function.

        E2-R01: Mandatory reconciliation. This method must NOT swallow database
        errors. PostgreSQL statement failures propagate so the caller can roll
        back the entire recovery transaction. The protected function itself
        locks the attempt row with FOR UPDATE and only transitions 'running'
        attempts to 'interrupted' with failure_code 'worker_interrupted'.

        Returns:
            _ReconciliationResult.reconciled(attempt_id) — attempt was running
            and is now interrupted.
            _ReconciliationResult.no_attempt() — no historical attempt exists
            for this job/generation (legitimate; recovery may proceed).
            _ReconciliationResult.failed() — unreachable; exceptions propagate.
        """
        result = await session.execute(
            text(
                "SELECT public.reconcile_stale_execution_attempt("
                ":workspace_id, :research_job_id, :fence_generation)"
            ),
            {
                "workspace_id": workspace_id,
                "research_job_id": research_job_id,
                "fence_generation": fence_generation,
            },
        )
        attempt_id = result.scalar_one_or_none()
        if isinstance(attempt_id, uuid.UUID):
            return _ReconciliationResult.reconciled(attempt_id)
        return _ReconciliationResult.no_attempt()

    @staticmethod
    async def _select_recovery_checkpoint(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        research_job_id: uuid.UUID,
        execution_config_id: uuid.UUID,
        config_sha256: str,
        current_attempt_count: int,
    ) -> Optional[Tuple[uuid.UUID, uuid.UUID, str, datetime]]:
        """Select the highest compatible durable checkpoint for checkpoint-aware recovery."""
        try:
            result = await session.execute(
                text(
                    "SELECT checkpoint_id, producing_attempt_id, completed_stage, "
                    "checkpoint_created_at FROM public.select_recovery_checkpoint("
                    ":workspace_id, :research_job_id, :execution_config_id, "
                    ":config_sha256, :current_attempt_count)"
                ),
                {
                    "workspace_id": workspace_id,
                    "research_job_id": research_job_id,
                    "execution_config_id": execution_config_id,
                    "config_sha256": config_sha256,
                    "current_attempt_count": current_attempt_count,
                },
            )
            row = result.fetchone()
            if row is None:
                return None
            return (
                row.checkpoint_id,
                row.producing_attempt_id,
                row.completed_stage,
                row.checkpoint_created_at,
            )
        except Exception as exc:
            logger.warning(
                "Recovery checkpoint selection skipped for job %s: %s",
                research_job_id,
                exc,
            )
            return None

    @staticmethod
    async def _load_execution_config_for_job(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        research_job_id: uuid.UUID,
    ) -> Optional[Tuple[uuid.UUID, str]]:
        """Load the immutable execution configuration id and sha256 for a job."""
        from app.modules.research.checkpoint_repository import CheckpointRepository

        stored = await CheckpointRepository.get_execution_config_record(
            session, workspace_id=workspace_id, research_job_id=research_job_id
        )
        if stored is None:
            return None
        config_row, _snapshot = stored
        return config_row.id, config_row.config_sha256

    @staticmethod
    async def _already_has_active_dispatch_outbox(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> Optional[uuid.UUID]:
        """Return an existing pending/processing job.dispatch outbox event id, if any."""
        result = await session.execute(
            select(OutboxEvent.id).where(
                OutboxEvent.workspace_id == workspace_id,
                OutboxEvent.aggregate_type == "research_jobs",
                OutboxEvent.aggregate_id == job_id,
                OutboxEvent.event_type == "job.dispatch",
                OutboxEvent.status.in_(["pending", "processing"]),
            )
            .limit(1)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def _create_recovery_dispatch_outbox(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        project_id: uuid.UUID,
        topic: str,
        engine_type: str,
        now: datetime,
        checkpoint_id: Optional[uuid.UUID] = None,
        producing_attempt_id: Optional[uuid.UUID] = None,
        restoration_origin: str = "automatic_retry",
    ) -> Optional[uuid.UUID]:
        """Create a pending job.dispatch outbox event for recovery redispatch.

        E2-R02: Duplicate dispatch prevention uses authoritative job-row locking
        (FOR UPDATE) plus the database partial unique index on active dispatch
        events (migration 0020). The job row is locked before checking for an
        existing active dispatch, serializing all concurrent recovery operations
        on the same job.

        E2-R04: When a new dispatch is created for a job, any existing active
        dispatch for the same job is marked as superseded via
        superseded_by_event_id, and the job's current_dispatch_event_id is
        updated to the new event. This ensures only the latest dispatch can be
        claimed by a worker.

        Returns the outbox event id, or None if the job is locked by another
        transaction.
        """
        # Lock the research job row to serialize all recovery operations on this job.
        job_lock_stmt = (
            select(ResearchJob.id)
            .where(ResearchJob.id == job_id, ResearchJob.workspace_id == workspace_id)
            .with_for_update(nowait=True)
        )
        job_lock_result = await session.execute(job_lock_stmt)
        if job_lock_result.scalar_one_or_none() is None:
            return None

        # Check for an existing active dispatch for this job.
        existing = await StaleJobRecoveryService._already_has_active_dispatch_outbox(
            session, workspace_id, job_id
        )
        payload = await StaleJobRecoveryService._build_retry_outbox_payload(
            session,
            workspace_id,
            job_id,
            project_id,
            topic,
            engine_type,
            checkpoint_id=checkpoint_id,
            producing_attempt_id=producing_attempt_id,
            restoration_origin=restoration_origin,
        )
        if existing is not None:
            if session.bind is None or session.bind.dialect.name != "postgresql":
                await session.execute(
                    update(ResearchJob)
                    .where(
                        ResearchJob.id == job_id,
                        ResearchJob.workspace_id == workspace_id,
                    )
                    .values(current_dispatch_event_id=existing)
                )
                return existing
            prepared = await session.scalar(
                text(
                    "SELECT public.prepare_recovery_dispatch("
                    ":workspace_id, :job_id, :event_id, CAST(:payload AS jsonb))"
                ),
                {
                    "workspace_id": workspace_id,
                    "job_id": job_id,
                    "event_id": existing,
                    "payload": json.dumps(payload, separators=(",", ":")),
                },
            )
            return prepared

        outbox_event = OutboxEvent(
            workspace_id=workspace_id,
            event_type="job.dispatch",
            aggregate_type="research_jobs",
            aggregate_id=job_id,
            payload=payload,
            status="pending",
            retry_count=0,
        )
        session.add(outbox_event)
        await session.flush()
        if session.bind is None or session.bind.dialect.name != "postgresql":
            await session.execute(
                update(ResearchJob)
                .where(
                    ResearchJob.id == job_id,
                    ResearchJob.workspace_id == workspace_id,
                )
                .values(current_dispatch_event_id=outbox_event.id)
            )
        return outbox_event.id

    @staticmethod
    async def _publish_recovery_event(
        redis_client,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        status: str,
        attempt_count: int,
        checkpoint_id: Optional[uuid.UUID] = None,
        restoration_origin: str = "automatic_retry",
        error_message: Optional[str] = None,
    ) -> None:
        """Publish a Redis SSE event accurately reflecting the committed recovery outcome."""
        if status == "queued":
            event_type = EventType.JOB_QUEUED
            event_map: Dict[str, Any] = {
                "recovered": True,
                "requeued": True,
                "attempt_count": attempt_count,
                "recovery_origin": restoration_origin,
            }
            if checkpoint_id is not None:
                event_map["checkpoint_id"] = str(checkpoint_id)
                event_map["checkpoint_restoration"] = True
        elif status == "failed":
            event_type = EventType.JOB_FAILED
            event_map = {
                "recovered": True,
                "requeued": False,
                "attempt_count": attempt_count,
                "recovery_origin": "retry_exhausted",
            }
            if error_message:
                event_map["error"] = error_message
        else:
            event_type = EventType.JOB_CANCELLED
            event_map = {
                "recovered": True,
                "requeued": False,
                "attempt_count": attempt_count,
                "recovery_origin": "abandoned_cancellation",
                "reason": "Job cancelled by user request",
            }

        try:
            await EventStreamService.publish_event_async(
                redis_client,
                workspace_id,
                job_id,
                event_type,
                event_map,
            )
        except Exception as pub_err:
            logger.warning(
                "Failed to publish recovery event to Redis for stalled job %s: %s",
                job_id,
                pub_err,
            )

    @staticmethod
    async def recover_stale_jobs(
        session: AsyncSession,
        stale_threshold_seconds: Optional[int] = None,
        max_execution_attempts: Optional[int] = None,
    ) -> int:
        """Recover stale research jobs atomically, requeueing eligible jobs and failing exhausted ones."""
        await set_dispatcher_context(session)
        threshold = (
            stale_threshold_seconds
            if stale_threshold_seconds is not None
            else settings.JOB_STALE_RUNNING_SECONDS
        )
        max_attempts = (
            max_execution_attempts
            if max_execution_attempts is not None
            else settings.JOB_MAX_EXECUTION_ATTEMPTS
        )
        if max_attempts < 1 or max_attempts > 20:
            raise ValueError(f"max_execution_attempts must be between 1 and 20 (got {max_attempts})")
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=threshold)
        max_stored_attempts = StaleJobRecoveryService._max_stored_attempt_count(max_attempts)
        err_msg = (
            f"Worker process terminated unexpectedly; job timed out after {threshold}s "
            f"(max {max_attempts} execution attempts exhausted)"
        )
        is_postgres = session.bind is not None and session.bind.dialect.name == "postgresql"
        checkpoint_aware = StaleJobRecoveryService._is_checkpoint_aware_enabled()
        recovered_jobs: List[Tuple[uuid.UUID, uuid.UUID, str, int, Optional[uuid.UUID]]] = []
        if is_postgres:
            res = await session.execute(
                text(
                    "SELECT research_job_id, workspace_id, resulting_status, resulting_attempt_count "
                    "FROM public.recover_stale_research_jobs(:cutoff, :completed_at, :error, :max_attempts)"
                ),
                {
                    "cutoff": cutoff,
                    "completed_at": now,
                    "error": err_msg,
                    "max_attempts": max_attempts,
                },
            )
            recovered_jobs = [
                (
                    row.research_job_id,
                    row.workspace_id,
                    row.resulting_status,
                    row.resulting_attempt_count,
                    None,
                )
                for row in res.all()
            ]
        else:
            latest_pulse = func.coalesce(ResearchJob.heartbeat_at, ResearchJob.updated_at)
            candidate_stmt = (
                select(
                    ResearchJob.id,
                    ResearchJob.workspace_id,
                    ResearchJob.project_id,
                    ResearchJob.topic,
                    ResearchJob.engine_type,
                    ResearchJob.status,
                    ResearchJob.attempt_count,
                )
                .where(
                    or_(
                        and_(
                            ResearchJob.status.in_(["running", "dispatching"]),
                            latest_pulse < cutoff,
                        ),
                        and_(
                            ResearchJob.status == "cancel_requested",
                            latest_pulse < cutoff,
                            ResearchJob.updated_at < cutoff,
                        ),
                    )
                )
                .order_by(ResearchJob.updated_at.asc(), ResearchJob.id.asc())
            )
            candidates = (await session.execute(candidate_stmt)).all()
            if not candidates:
                return 0
            for (
                job_id,
                workspace_id,
                project_id,
                topic,
                engine_type,
                candidate_status,
                attempt_count,
            ) in candidates:
                if candidate_status == "cancel_requested":
                    cancel_res = await session.execute(
                        update(ResearchJob)
                        .where(
                            ResearchJob.id == job_id,
                            ResearchJob.status == "cancel_requested",
                            latest_pulse < cutoff,
                            ResearchJob.updated_at < cutoff,
                        )
                        .values(
                            status="cancelled",
                            completed_at=now,
                            error_message="Job cancelled by user request",
                            heartbeat_at=None,
                            updated_at=now,
                        )
                    )
                    if cancel_res.rowcount > 0:
                        await StaleJobRecoveryService._record_sqlite_recovery_activity(
                            session,
                            job_id=job_id,
                            workspace_id=workspace_id,
                            topic=topic,
                            status="cancelled",
                            attempt_count=attempt_count,
                            occurred_at=now,
                        )
                        recovered_jobs.append((job_id, workspace_id, "cancelled", attempt_count, None))
                elif attempt_count < max_stored_attempts:
                    requeue_res = await session.execute(
                        update(ResearchJob)
                        .where(
                            ResearchJob.id == job_id,
                            ResearchJob.status.in_(["running", "dispatching"]),
                            latest_pulse < cutoff,
                            ResearchJob.attempt_count == attempt_count,
                        )
                        .values(
                            status="queued",
                            heartbeat_at=None,
                            celery_task_id=None,
                            error_message=None,
                            updated_at=now,
                        )
                    )
                    if requeue_res.rowcount == 0:
                        continue
                    await StaleJobRecoveryService._record_sqlite_recovery_activity(
                        session,
                        job_id=job_id,
                        workspace_id=workspace_id,
                        topic=topic,
                        status="queued",
                        attempt_count=attempt_count,
                        occurred_at=now,
                    )
                    recovered_jobs.append((job_id, workspace_id, "queued", attempt_count, None))
                else:
                    fail_res = await session.execute(
                        update(ResearchJob)
                        .where(
                            ResearchJob.id == job_id,
                            ResearchJob.status.in_(["running", "dispatching"]),
                            latest_pulse < cutoff,
                            ResearchJob.attempt_count == attempt_count,
                        )
                        .values(
                            status="failed",
                            completed_at=now,
                            error_message=err_msg,
                            heartbeat_at=None,
                            updated_at=now,
                        )
                    )
                    if fail_res.rowcount > 0:
                        await StaleJobRecoveryService._record_sqlite_recovery_activity(
                            session,
                            job_id=job_id,
                            workspace_id=workspace_id,
                            topic=topic,
                            status="failed",
                            attempt_count=attempt_count,
                            occurred_at=now,
                        )
                        recovered_jobs.append((job_id, workspace_id, "failed", attempt_count, None))

        # E2-R01: Mandatory stale-attempt reconciliation (PostgreSQL path only).
        # The protected function public.reconcile_stale_execution_attempt locks the
        # attempt row with FOR UPDATE and transitions 'running' attempts to
        # 'interrupted' with failure_code 'worker_interrupted'. Any database
        # error propagates so the whole recovery transaction rolls back — a job
        # is never requeued while an abandoned attempt remains unreconciled.
        reconciled_attempt_ids: Dict[uuid.UUID, uuid.UUID] = {}
        if is_postgres:
            for idx, (job_id, workspace_id, resulting_status, attempt_count, _cp) in enumerate(
                recovered_jobs
            ):
                if resulting_status != "queued":
                    continue
                reconciliation = await StaleJobRecoveryService._reconcile_stale_attempt(
                    session, workspace_id, job_id, attempt_count
                )
                if reconciliation.kind == "reconciled" and reconciliation.attempt_id is not None:
                    reconciled_attempt_ids[job_id] = reconciliation.attempt_id
                    logger.info(
                        "Reconciled abandoned attempt %s for job %s (generation=%s)",
                        reconciliation.attempt_id,
                        job_id,
                        attempt_count,
                    )
                # kind == "no_attempt" → no historical attempt; recovery proceeds normally

        if not recovered_jobs:
            return 0

        # Checkpoint-aware recovery: bind restoration intent to recovered dispatches
        if checkpoint_aware:
            for idx, (job_id, workspace_id, resulting_status, attempt_count, _cp) in enumerate(
                recovered_jobs
            ):
                if resulting_status != "queued" or attempt_count >= max_stored_attempts:
                    continue
                config_result = await StaleJobRecoveryService._load_execution_config_for_job(
                    session, workspace_id, job_id
                )
                if config_result is None:
                    continue
                execution_config_id, config_sha256 = config_result
                checkpoint_selection = await StaleJobRecoveryService._select_recovery_checkpoint(
                    session,
                    workspace_id,
                    job_id,
                    execution_config_id,
                    config_sha256,
                    attempt_count,
                )
                if checkpoint_selection is None:
                    continue
                checkpoint_id, producing_attempt_id, completed_stage, _created_at = (
                    checkpoint_selection
                )
                # Re-fetch job details for outbox payload
                job_row = await session.execute(
                    select(
                        ResearchJob.project_id,
                        ResearchJob.topic,
                        ResearchJob.engine_type,
                    ).where(
                        ResearchJob.id == job_id,
                        ResearchJob.workspace_id == workspace_id,
                    )
                )
                job_detail = job_row.first()
                if job_detail is None:
                    continue
                project_id, topic_val, engine_type_val = job_detail
                await StaleJobRecoveryService._create_recovery_dispatch_outbox(
                    session,
                    workspace_id,
                    job_id,
                    project_id,
                    topic_val,
                    engine_type_val,
                    now,
                    checkpoint_id=checkpoint_id,
                    producing_attempt_id=producing_attempt_id,
                    restoration_origin="automatic_retry",
                )
                recovered_jobs[idx] = (
                    job_id,
                    workspace_id,
                    resulting_status,
                    attempt_count,
                    checkpoint_id,
                )
                logger.info(
                    "Job %s recovered with checkpoint-aware restoration: stage=%s "
                    "checkpoint_id=%s producing_attempt_id=%s",
                    job_id,
                    completed_stage,
                    checkpoint_id,
                    producing_attempt_id,
                )

        # PostgreSQL creates the retry dispatch inside recover_stale_research_jobs().
        # The SQLite fallback owns the equivalent outbox write in this transaction.
        if not is_postgres:
            for job_id, workspace_id, resulting_status, attempt_count, checkpoint_id in recovered_jobs:
                if resulting_status != "queued":
                    continue
                job_row = await session.execute(
                    select(
                        ResearchJob.project_id,
                        ResearchJob.topic,
                        ResearchJob.engine_type,
                    ).where(
                        ResearchJob.id == job_id,
                        ResearchJob.workspace_id == workspace_id,
                        ResearchJob.status == "queued",
                    )
                )
                job_detail = job_row.first()
                if job_detail is None:
                    continue
                project_id, topic, engine_type = job_detail
                await StaleJobRecoveryService._create_recovery_dispatch_outbox(
                    session,
                    workspace_id,
                    job_id,
                    project_id,
                    topic,
                    engine_type,
                    now,
                    checkpoint_id=checkpoint_id,
                )

        await session.commit()
        redis_client = get_async_redis_client()
        try:
            for job_id, workspace_id, resulting_status, attempt_count, checkpoint_id in (
                recovered_jobs
            ):
                restoration_origin = (
                    "automatic_retry"
                    if resulting_status == "queued"
                    else (
                        "retry_exhausted"
                        if resulting_status == "failed"
                        else "abandoned_cancellation"
                    )
                )
                try:
                    await StaleJobRecoveryService._publish_recovery_event(
                        redis_client,
                        workspace_id,
                        job_id,
                        resulting_status,
                        attempt_count,
                        checkpoint_id=checkpoint_id,
                        restoration_origin=restoration_origin,
                        error_message=err_msg if resulting_status == "failed" else None,
                    )
                except Exception as pub_err:
                    logger.warning(
                        "Failed to publish recovery event to Redis for stalled job %s: %s",
                        job_id,
                        pub_err,
                    )
                logger.warning(
                    "Recovered stalled job %s (workspace=%s, status=%s, attempt_count=%s, checkpoint_id=%s)",
                    job_id,
                    workspace_id,
                    resulting_status,
                    attempt_count,
                    checkpoint_id,
                )
        finally:
            await redis_client.aclose()
        return len(recovered_jobs)
