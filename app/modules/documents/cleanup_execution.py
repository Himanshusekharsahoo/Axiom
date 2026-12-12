"""Secure worker execution and explicit operator recovery for file cleanup."""

from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import settings
from app.db.session import (
    bind_worker_execution_capability,
    reset_worker_execution_capability,
    require_worker_execution_scope,
    set_workspace_context,
)
from app.modules.documents.cleanup_storage import (
    CleanupTarget,
    DocumentCleanupError,
    DocumentCleanupStorage,
)

logger = logging.getLogger("storm_ai.document_cleanup")
_LOCK_SEED = 731991


async def _authorize_connection(
    connection: AsyncConnection,
    workspace_id: uuid.UUID,
    operation_id: uuid.UUID,
) -> None:
    await set_workspace_context(connection, workspace_id)
    await require_worker_execution_scope(
        connection,
        purpose="document_cleanup",
        workspace_id=workspace_id,
        resource_id=operation_id,
    )


async def execute_document_cleanup(
    operation_id: uuid.UUID,
    workspace_id: uuid.UUID,
    execution_capability: str,
    task_id: str,
) -> str:
    """Claim, exclusively execute, then durably record one authorized cleanup."""
    if not settings.WORKER_REQUIRE_JOB_CAPABILITY:
        raise PermissionError("Document cleanup requires secure worker capability mode")
    if not execution_capability:
        raise PermissionError("Document cleanup is missing its dispatch capability")
    try:
        parsed_task_id = uuid.UUID(task_id)
    except (TypeError, ValueError) as exc:
        raise PermissionError("Document cleanup requires the Celery task identity") from exc

    from app.worker.tasks import get_worker_session_factory

    session_factory = get_worker_session_factory()
    engine = session_factory.kw.get("bind")
    if engine is None or engine.dialect.name != "postgresql":
        raise RuntimeError("Document cleanup requires the dedicated PostgreSQL worker connection")

    token = bind_worker_execution_capability(
        execution_capability, str(parsed_task_id), purpose="document_cleanup"
    )
    connection = None
    lock_acquired = False
    claimed = False
    try:
        # A direct pinned connection is held, without an open transaction, for
        # the filesystem operation. PostgreSQL's session advisory lock fences
        # duplicate deliveries and reconciliation for this exact operation.
        async with engine.connect() as connection:
            async with connection.begin():
                await set_workspace_context(connection, workspace_id)
                lock_key = await connection.scalar(
                    text("SELECT pg_catalog.hashtextextended(CAST(:operation_id AS text), :seed)"),
                    {"operation_id": str(operation_id), "seed": _LOCK_SEED},
                )
                lock_acquired = bool(await connection.scalar(
                    text("SELECT pg_catalog.pg_try_advisory_lock(:lock_key)"),
                    {"lock_key": lock_key},
                ))
                if not lock_acquired:
                    logger.info(
                        "Cleanup delivery deferred by active execution workspace_id=%s operation_id=%s",
                        workspace_id, operation_id,
                    )
                    return "active_execution"
                lock_key = int(lock_key)
                await require_worker_execution_scope(
                    connection,
                    purpose="document_cleanup",
                    workspace_id=workspace_id,
                    resource_id=operation_id,
                )
                claim_value = await connection.scalar(
                    text("SELECT public.claim_document_cleanup_operation(:operation_id)"),
                    {"operation_id": operation_id},
                )
                claimed = True
                if isinstance(claim_value, str):
                    import json
                    claim_value = json.loads(claim_value)
                target = CleanupTarget.from_claim(claim_value)
                if target.operation_id != operation_id or target.workspace_id != workspace_id:
                    raise DocumentCleanupError("identity_mismatch", "Claimed operation scope did not match the task")

            try:
                loop = asyncio.get_running_loop()

                async def verify_fence() -> None:
                    async with connection.begin():
                        await _authorize_connection(connection, workspace_id, operation_id)
                        still_owned = await connection.scalar(text(
                            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks "
                            "WHERE locktype='advisory' AND pid=pg_catalog.pg_backend_pid() "
                            "AND granted AND objsubid=1 "
                            "AND classid=(((CAST(:lock_key AS bigint) >> 32) & 4294967295)::oid) "
                            "AND objid=((CAST(:lock_key AS bigint) & 4294967295)::oid))"
                        ), {"lock_key": lock_key})
                        if not still_owned:
                            raise PermissionError("Cleanup database execution fence was lost")

                def heartbeat() -> None:
                    future = asyncio.run_coroutine_threadsafe(verify_fence(), loop)
                    try:
                        future.result(timeout=15)
                    except Exception as exc:
                        raise DocumentCleanupError(
                            "temporary_io", "Cleanup execution authorization could not be renewed"
                        ) from exc

                storage_task = asyncio.create_task(asyncio.to_thread(
                    DocumentCleanupStorage.remove_verified_target, target, heartbeat
                ))
                try:
                    outcome = await asyncio.shield(storage_task)
                except asyncio.CancelledError:
                    # Let the non-interruptible filesystem critical section
                    # either finish or safely restore its target before unlock.
                    try:
                        await asyncio.shield(storage_task)
                    finally:
                        raise
                async with connection.begin():
                    await _authorize_connection(connection, workspace_id, operation_id)
                    completed = await connection.scalar(
                        text("SELECT public.complete_document_cleanup_operation(:operation_id)"),
                        {"operation_id": operation_id},
                    )
                    if completed is not True:
                        raise PermissionError("Database did not confirm cleanup completion")
                logger.info(
                    "Document cleanup completed outcome=%s workspace_id=%s operation_id=%s document_id=%s",
                    outcome, workspace_id, operation_id, target.document_id,
                )
                return outcome
            except Exception as exc:
                if claimed:
                    failure_code = exc.failure_code if isinstance(exc, DocumentCleanupError) else "other"
                    try:
                        async with connection.begin():
                            await _authorize_connection(connection, workspace_id, operation_id)
                            await connection.scalar(
                                text("SELECT public.fail_document_cleanup_operation(:operation_id, :failure_code)"),
                                {"operation_id": operation_id, "failure_code": failure_code},
                            )
                    except Exception as persist_exc:
                        logger.error(
                            "Cleanup failure persistence unavailable workspace_id=%s operation_id=%s failure_type=%s",
                            workspace_id, operation_id, type(persist_exc).__name__,
                        )
                    logger.error(
                        "Document cleanup failed workspace_id=%s operation_id=%s failure_code=%s failure_type=%s",
                        workspace_id, operation_id, failure_code, type(exc).__name__,
                    )
                raise
            finally:
                if lock_acquired and connection is not None:
                    try:
                        await connection.execute(
                            text("SELECT pg_catalog.pg_advisory_unlock(:lock_key)"),
                            {"lock_key": lock_key},
                        )
                        await connection.commit()
                    except Exception as unlock_exc:
                        logger.error(
                            "Cleanup execution lock release failed workspace_id=%s operation_id=%s failure_type=%s",
                            workspace_id, operation_id, type(unlock_exc).__name__,
                        )
    finally:
        reset_worker_execution_capability(token)

