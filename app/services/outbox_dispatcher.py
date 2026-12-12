"""Storm AI Transactional Outbox Dispatcher Service.

Reliably claims and publishes pending OutboxEvents to the Celery broker
using database locking (SKIP LOCKED) to ensure concurrency safety under
multi-process / multi-pod deployment.
"""

import asyncio
import logging
import re
import socket
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.core.config import settings
from app.core.worker_capability import WorkerExecutionCapability
from app.db.models.outbox import OutboxEvent
from app.db.session import get_dispatcher_session_factory, set_dispatcher_context
from app.services.recovery import StaleJobRecoveryService
from app.worker.celery_app import celery_app
import redis.asyncio as aioredis

logger = logging.getLogger("storm_ai.outbox")
_WORKER_CAPABILITY_PATTERN = re.compile(r"[0-9a-f]{32,}\.[0-9a-f]{64}")
def _dispatcher_heartbeat_key() -> str:
    """Give each Compose dispatcher instance an independent, expiring heartbeat."""
    return f"axiom:health:outbox-dispatcher:{socket.gethostname()}"


async def _write_dispatcher_heartbeat() -> None:
    client = aioredis.Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
        max_connections=2,
    )
    try:
        await client.set(
            _dispatcher_heartbeat_key(),
            str(int(time.time())),
            ex=settings.DISPATCHER_HEARTBEAT_TTL_SECONDS,
        )
    finally:
        await client.aclose()


async def dispatcher_healthcheck() -> bool:
    """Return healthy only when Redis is available and a recent loop completed."""
    client = aioredis.Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
        max_connections=2,
    )
    try:
        await asyncio.wait_for(client.ping(), timeout=2)
        heartbeat_key = _dispatcher_heartbeat_key()
        heartbeat = await asyncio.wait_for(client.get(heartbeat_key), timeout=2)
        ttl = await asyncio.wait_for(client.ttl(heartbeat_key), timeout=2)
        return heartbeat is not None and isinstance(ttl, int) and 0 < ttl <= settings.DISPATCHER_HEARTBEAT_TTL_SECONDS
    except Exception:
        return False
    finally:
        await client.aclose()


def _safe_dispatch_error(error: object) -> str:
    """Keep opaque worker bearer tickets out of dispatcher logs and outbox errors."""
    return _WORKER_CAPABILITY_PATTERN.sub("[REDACTED_WORKER_CAPABILITY]", str(error))[:1000]


class OutboxDispatcherService:
    """Handles polling, concurrency-safe claiming, and Celery dispatch of OutboxEvents."""

    @staticmethod
    def _coerce_native_flag(enable_native: object) -> Optional[bool]:
        """Normalize optional boolean/string flag values preserving absent default."""
        if isinstance(enable_native, bool):
            return enable_native
        if isinstance(enable_native, str):
            lowered = enable_native.lower()
            if lowered in ("true", "1", "yes"):
                return True
            if lowered in ("false", "0", "no"):
                return False
        return None

    @staticmethod
    def _send_celery_task(
        aggregate_type: str,
        event_type: str,
        aggregate_id: uuid.UUID,
        workspace_id: uuid.UUID,
        enable_native: object = None,
        task_id: Optional[str] = None,
        execution_capability: Optional[str] = None,
    ) -> None:
        """Dispatch the appropriate Celery task for an outbox event."""
        if aggregate_type == "document_cleanup_operations" or event_type == "document.cleanup":
            if aggregate_type != "document_cleanup_operations" or event_type != "document.cleanup":
                raise ValueError("Cleanup outbox event has an invalid route identity")
            celery_app.send_task(
                "app.worker.tasks.cleanup_document_source",
                kwargs={
                    "cleanup_operation_id": str(aggregate_id),
                    "workspace_id": str(workspace_id),
                    "execution_capability": execution_capability,
                },
                queue="research_jobs",
                **({"task_id": task_id} if task_id else {}),
                **({"kwargsrepr": "{'cleanup_operation_id': '[id]', 'workspace_id': '[id]', 'execution_capability': '[REDACTED]'}"} if execution_capability else {}),
            )
            return
        if aggregate_type == "notification_deliveries" or event_type == "notification.deliver":
            if aggregate_type != "notification_deliveries" or event_type != "notification.deliver":
                raise ValueError("Notification outbox event has an invalid route identity")
            if not execution_capability or not task_id:
                raise ValueError("Notification delivery requires a task-bound capability")
            celery_app.send_task(
                "app.worker.tasks.deliver_notification",
                kwargs={
                    "delivery_id": str(aggregate_id),
                    "workspace_id": str(workspace_id),
                    "execution_capability": execution_capability,
                },
                queue="research_jobs",
                task_id=task_id,
                kwargsrepr="{'delivery_id': '[id]', 'workspace_id': '[id]', 'execution_capability': '[REDACTED]'}",
            )
            return
        if aggregate_type == "documents" or event_type == "document.ingest":
            celery_app.send_task(
                "app.worker.tasks.ingest_document",
                kwargs={
                    "document_id": str(aggregate_id),
                    "workspace_id": str(workspace_id),
                    **({"execution_capability": execution_capability} if execution_capability else {}),
                },
                queue="research_jobs",
                **({"task_id": task_id} if task_id else {}),
                **({"kwargsrepr": "{'document_id': '[id]', 'workspace_id': '[id]', 'execution_capability': '[REDACTED]'}"} if execution_capability else {}),
            )
            return

        if aggregate_type != "research_jobs" or event_type != "job.dispatch":
            raise ValueError("Outbox event has no registered task route")

        task_kwargs = {
            "job_id": str(aggregate_id),
            "workspace_id": str(workspace_id),
        }
        parsed_flag = OutboxDispatcherService._coerce_native_flag(enable_native)
        if parsed_flag is not None:
            task_kwargs["enable_native_perspective_discovery"] = parsed_flag
        if execution_capability:
            task_kwargs["execution_capability"] = execution_capability

        celery_app.send_task(
            "app.worker.tasks.execute_research_job",
            kwargs=task_kwargs,
            queue="research_jobs",
            **({"task_id": task_id} if task_id else {}),
            **({"kwargsrepr": "{'job_id': '[id]', 'workspace_id': '[id]', 'execution_capability': '[REDACTED]'}"} if execution_capability else {}),
        )

    @staticmethod
    async def _issue_worker_capability(
        session: AsyncSession,
        event_id: uuid.UUID,
        aggregate_type: str,
        event_type: str,
        aggregate_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> tuple[str, str]:
        """Request a task-bound ticket from PostgreSQL for this claimed outbox event."""
        task_id = str(uuid.uuid4())
        is_cleanup = aggregate_type == "document_cleanup_operations" or event_type == "document.cleanup"
        is_notification = aggregate_type == "notification_deliveries" or event_type == "notification.deliver"
        if is_cleanup and (aggregate_type != "document_cleanup_operations" or event_type != "document.cleanup"):
            raise ValueError("Cleanup event aggregate and type do not match")
        if is_notification and (aggregate_type != "notification_deliveries" or event_type != "notification.deliver"):
            raise ValueError("Notification delivery event aggregate and type do not match")
        if is_cleanup and not settings.WORKER_REQUIRE_JOB_CAPABILITY:
            raise RuntimeError("Document cleanup dispatch requires secure Worker capability mode")
        if is_notification and not settings.WORKER_REQUIRE_JOB_CAPABILITY:
            raise RuntimeError("Notification delivery dispatch requires secure Worker capability mode")
        if not settings.WORKER_REQUIRE_JOB_CAPABILITY:
            return task_id, ""
        if session.bind is None or session.bind.dialect.name != "postgresql":
            raise RuntimeError("Job-scoped worker capability issuance requires PostgreSQL")
        issuer = (
            "public.issue_document_cleanup_capability(:event_id, :task_id)"
            if is_cleanup
            else "public.issue_notification_delivery_capability(:event_id, :task_id)"
            if is_notification
            else "public.issue_worker_execution_capability(:event_id, :task_id)"
        )
        ticket = await session.scalar(
            text(f"SELECT {issuer}"),
            {"event_id": event_id, "task_id": task_id},
        )
        if not isinstance(ticket, str) or not ticket:
            raise PermissionError("Database did not authorize the worker dispatch")
        capability = WorkerExecutionCapability.from_database_ticket(ticket)
        claims = capability.claims
        expected_purpose = (
            "document_cleanup" if is_cleanup else
            "notification_delivery" if is_notification else
            "document_ingest" if aggregate_type == "documents" or event_type == "document.ingest" else
            "research_job"
        )
        expected_resource = (
            claims.cleanup_operation_id if is_cleanup else
            claims.delivery_id if is_notification else
            claims.document_id if expected_purpose == "document_ingest" else
            claims.job_id
        )
        if (
            claims.event_id != event_id
            or claims.task_id != uuid.UUID(task_id)
            or claims.workspace_id != workspace_id
            or claims.purpose != expected_purpose
            or expected_resource != aggregate_id
        ):
            raise PermissionError("Database-issued worker dispatch scope did not match the claimed outbox event")
        return task_id, capability.token.get_secret_value()

    @staticmethod
    async def recover_stale_claims(session: AsyncSession) -> int:
        """Recover abandoned claims and replace only actually expired tickets."""
        await set_dispatcher_context(session)
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=settings.OUTBOX_STALE_CLAIM_SECONDS)
        now = datetime.now(timezone.utc)
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            recovered = await session.scalar(
                text(
                    "SELECT public.recover_expired_worker_dispatches("
                    ":now, :processing_cutoff, :batch_size, :max_redispatches)"
                ),
                {
                    "now": now,
                    "processing_cutoff": cutoff,
                    "batch_size": settings.OUTBOX_BATCH_SIZE,
                    "max_redispatches": 3,
                },
            )
            recovered = int(recovered or 0)
        else:
            # Without a database-issued expiry, published age cannot authorize
            # redispatch. Keep only the legacy abandoned-processing recovery.
            res = await session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.status == "processing", OutboxEvent.updated_at < cutoff)
                .values(status="pending")
            )
            recovered = int(res.rowcount or 0)
        await session.commit()
        count = recovered
        if count > 0:
            logger.warning("Recovered %d stale outbox event claims back to 'pending'", count)
        return count

    @staticmethod
    async def dispatch_pending_events(
        session: AsyncSession,
        batch_size: Optional[int] = None,
    ) -> int:
        """Claim a batch of pending events safely under concurrency and publish to Celery."""
        await set_dispatcher_context(session)
        limit = batch_size or settings.OUTBOX_BATCH_SIZE
        bind = session.bind
        dialect_name = bind.dialect.name if bind else "postgresql"

        # 1. Claim pending batch safely under concurrency.
        # On PostgreSQL, storm_dispatcher queries scalar routing columns only (never raw payload,
        # avoiding both ORM identity-map staleness across raw SECURITY DEFINER transitions and
        # payload column SELECT exposure) and updates status via Core UPDATE.
        if dialect_name == "postgresql":
            pg_query = (
                select(
                    OutboxEvent.id,
                    OutboxEvent.aggregate_id,
                    OutboxEvent.workspace_id,
                    OutboxEvent.aggregate_type,
                    OutboxEvent.event_type,
                    OutboxEvent.created_at,
                    OutboxEvent.retry_count,
                )
                .where(OutboxEvent.status == "pending")
                .order_by(OutboxEvent.created_at.asc())
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            pg_rows = (await session.execute(pg_query)).all()
            if not pg_rows:
                return 0

            claim_now = datetime.now(timezone.utc)
            claimed_ids = [row.id for row in pg_rows]
            await session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id.in_(claimed_ids), OutboxEvent.status == "pending")
                .values(status="processing", updated_at=claim_now)
            )
            await session.commit()

            published_count = 0
            now = datetime.now(timezone.utc)

            for row in pg_rows:
                try:
                    task_id, execution_capability = await OutboxDispatcherService._issue_worker_capability(
                        session, row.id, row.aggregate_type, row.event_type,
                        row.aggregate_id, row.workspace_id,
                    )
                    if row.aggregate_type == "documents" or row.event_type == "document.ingest":
                        enable_native = None
                    elif row.aggregate_type == "document_cleanup_operations" and row.event_type == "document.cleanup":
                        enable_native = None
                    elif row.aggregate_type == "notification_deliveries" and row.event_type == "notification.deliver":
                        enable_native = None
                    else:
                        flag_res = await session.execute(
                            text("SELECT public.get_outbox_native_discovery_flag(:event_id)"),
                            {"event_id": row.id},
                        )
                        enable_native = flag_res.scalar_one_or_none()

                    # The issuer's task identity and exact DB expiry must be
                    # committed before Celery can accept this capability.
                    await session.commit()

                    OutboxDispatcherService._send_celery_task(
                        row.aggregate_type,
                        row.event_type,
                        row.aggregate_id,
                        row.workspace_id,
                        enable_native=enable_native,
                        task_id=task_id,
                        execution_capability=execution_capability or None,
                    )

                    updated = await session.execute(
                        text("SELECT public.mark_outbox_published(:event_id, :published_at)"),
                        {"event_id": row.id, "published_at": now},
                    )
                    did_update = updated.scalar_one()
                    if did_update:
                        published_count += 1
                        logger.info(
                            "OutboxEvent %s (aggregate_id=%s) successfully published to Celery",
                            row.id,
                            row.aggregate_id,
                        )
                    else:
                        logger.warning("OutboxEvent %s was no longer processing after broker publish", row.id)
                except Exception as exc:
                    await session.rollback()
                    updated = await session.execute(
                        text("SELECT public.record_outbox_failure(:event_id, :error, :max_retries)"),
                        {
                            "event_id": row.id,
                            "error": _safe_dispatch_error(exc),
                            "max_retries": settings.OUTBOX_MAX_RETRIES,
                        },
                    )
                    new_status = updated.scalar_one_or_none()
                    if new_status == "failed":
                        logger.error(
                            "OutboxEvent %s permanently failed after %d retries: %s",
                            row.id,
                            row.retry_count + 1,
                            _safe_dispatch_error(exc),
                        )
                    elif new_status == "pending":
                        logger.warning(
                            "OutboxEvent %s publish failed (attempt %d/%d): %s",
                            row.id,
                            row.retry_count + 1,
                            settings.OUTBOX_MAX_RETRIES,
                            _safe_dispatch_error(exc),
                        )
                    else:
                        logger.warning("OutboxEvent %s was no longer processing after broker failure", row.id)

                await session.commit()

            return published_count

        query = (
            select(OutboxEvent)
            .options(
                load_only(
                    OutboxEvent.id,
                    OutboxEvent.aggregate_id,
                    OutboxEvent.workspace_id,
                    OutboxEvent.aggregate_type,
                    OutboxEvent.event_type,
                    OutboxEvent.payload,
                    OutboxEvent.created_at,
                    OutboxEvent.retry_count,
                )
            )
            .where(OutboxEvent.status == "pending")
            .order_by(OutboxEvent.created_at.asc())
            .limit(limit)
        )

        res = await session.execute(query)
        events: List[OutboxEvent] = list(res.scalars().all())

        if not events:
            return 0

        # 2. Mark claimed events as 'processing'
        for event in events:
            event.status = "processing"
        await session.commit()

        # 3. Publish each event to Celery
        published_count = 0
        now = datetime.now(timezone.utc)

        for event in events:
            try:
                task_id, execution_capability = await OutboxDispatcherService._issue_worker_capability(
                    session, event.id, event.aggregate_type, event.event_type,
                    event.aggregate_id, event.workspace_id,
                )
                if event.aggregate_type == "documents" or event.event_type == "document.ingest":
                    enable_native = None
                elif event.aggregate_type == "document_cleanup_operations" and event.event_type == "document.cleanup":
                    enable_native = None
                elif event.aggregate_type == "notification_deliveries" and event.event_type == "notification.deliver":
                    enable_native = None
                else:
                    payload = event.payload if isinstance(event.payload, dict) else {}
                    parameters = payload.get("parameters") if isinstance(payload.get("parameters"), dict) else {}
                    enable_native = parameters.get("enable_native_perspective_discovery")
                    if enable_native is None:
                        enable_native = payload.get("enable_native_perspective_discovery")

                await session.commit()

                OutboxDispatcherService._send_celery_task(
                    event.aggregate_type,
                    event.event_type,
                    event.aggregate_id,
                    event.workspace_id,
                    enable_native=enable_native,
                    task_id=task_id,
                    execution_capability=execution_capability or None,
                )
                event.status = "published"
                event.published_at = now
                event.last_error = None
                published_count += 1
                logger.info(
                    "OutboxEvent %s (aggregate_id=%s) successfully published to Celery",
                    event.id,
                    event.aggregate_id,
                )
            except Exception as exc:
                event.retry_count += 1
                event.last_error = _safe_dispatch_error(exc)
                event.status = "failed" if event.retry_count >= settings.OUTBOX_MAX_RETRIES else "pending"
                if event.status == "failed":
                    logger.error(
                        "OutboxEvent %s permanently failed after %d retries: %s",
                        event.id,
                        event.retry_count + 1,
                        _safe_dispatch_error(exc),
                    )
                else:
                    logger.warning(
                        "OutboxEvent %s publish failed (attempt %d/%d): %s",
                        event.id,
                        event.retry_count + 1,
                        settings.OUTBOX_MAX_RETRIES,
                        _safe_dispatch_error(exc),
                    )

            await session.commit()

        return published_count


async def run_outbox_dispatcher_loop(
    stop_event: Optional[asyncio.Event] = None,
    poll_interval: Optional[float] = None,
) -> None:
    """Continuous polling loop for outbox dispatcher daemon."""
    interval = poll_interval or settings.OUTBOX_POLL_INTERVAL_SECONDS
    session_factory = get_dispatcher_session_factory()
    logger.info("Outbox dispatcher daemon started. Poll interval: %0.2fs", interval)
    last_notification_reconciliation = 0.0
    last_heartbeat = 0.0

    while stop_event is None or not stop_event.is_set():
        try:
            async with session_factory() as session:
                now_monotonic = asyncio.get_running_loop().time()
                if now_monotonic - last_notification_reconciliation >= 30:
                    last_notification_reconciliation = now_monotonic
                    try:
                        await set_dispatcher_context(session)
                        reconciled = await session.scalar(
                            text("SELECT public.reconcile_notification_delivery_dispatches(:limit, :minimum_age)"),
                            {
                                "limit": min(100, max(1, settings.OUTBOX_BATCH_SIZE)),
                                "minimum_age": min(86400, max(30, settings.OUTBOX_STALE_CLAIM_SECONDS)),
                            },
                        )
                        await session.commit()
                        if reconciled:
                            logger.info("Reconciled %d notification delivery dispatches", int(reconciled))
                    except Exception as notification_recovery_error:
                        await session.rollback()
                        logger.error(
                            "Notification delivery reconciliation unavailable (error_type=%s)",
                            type(notification_recovery_error).__name__,
                        )
                if settings.DOCUMENT_CLEANUP_RECONCILIATION_ENABLED:
                    try:
                        await set_dispatcher_context(session)
                        reconciled = await session.scalar(
                            text("SELECT public.reconcile_document_cleanup_dispatches(:limit, :minimum_age)"),
                            {
                                "limit": settings.DOCUMENT_CLEANUP_RECONCILIATION_BATCH_SIZE,
                                "minimum_age": settings.DOCUMENT_CLEANUP_RECONCILIATION_MIN_AGE_SECONDS,
                            },
                        )
                        await session.commit()
                        if reconciled:
                            logger.info("Requeued %d eligible document cleanup dispatches", int(reconciled))
                    except Exception as cleanup_recovery_error:
                        await session.rollback()
                        logger.error(
                            "Document cleanup reconciliation unavailable; cleanup remains fail-closed (error_type=%s)",
                            type(cleanup_recovery_error).__name__,
                        )
                # Recovery has its own transaction so a failed recovery cannot
                # leave this iteration's dispatch session unusable.
                async with session_factory() as recovery_session:
                    try:
                        await OutboxDispatcherService.recover_stale_claims(recovery_session)
                    except asyncio.CancelledError:
                        try:
                            await recovery_session.rollback()
                        except Exception as rollback_error:
                            logger.error(
                                "Expired dispatch recovery rollback failed during cancellation (error_type=%s)",
                                type(rollback_error).__name__,
                            )
                        raise
                    except Exception as recovery_error:
                        await recovery_session.rollback()
                        original_error = getattr(recovery_error, "orig", None)
                        sqlstate = getattr(original_error, "sqlstate", None) or getattr(recovery_error, "sqlstate", None)
                        logger.error(
                            "Expired dispatch recovery failed; continuing dispatcher iteration "
                            "(error_type=%s sqlstate=%s)",
                            type(recovery_error).__name__,
                            sqlstate,
                        )
                # 2. Recover jobs using the same narrowly privileged database role.
                await StaleJobRecoveryService.recover_stale_jobs(session)
                # 3. Dispatch pending
                dispatched = await OutboxDispatcherService.dispatch_pending_events(session)
            now_monotonic = asyncio.get_running_loop().time()
            if now_monotonic - last_heartbeat >= settings.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS:
                await asyncio.wait_for(
                    _write_dispatcher_heartbeat(),
                    timeout=max(2, settings.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS),
                )
                last_heartbeat = now_monotonic
            if dispatched == 0:
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            logger.info("Outbox dispatcher daemon cancelled.")
            break
        except Exception as exc:
            logger.error("Error in outbox dispatcher daemon loop: %s", _safe_dispatch_error(exc))
            await asyncio.sleep(interval)


if __name__ == "__main__":
    from app.core.logging import setup_logging
    setup_logging(log_level=settings.LOG_LEVEL)
    if "--healthcheck" in sys.argv:
        healthy = asyncio.run(dispatcher_healthcheck())
        raise SystemExit(0 if healthy else 1)
    asyncio.run(run_outbox_dispatcher_loop())
