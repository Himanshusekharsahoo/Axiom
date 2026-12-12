"""Research API Router with Authenticated Server-Sent Events (SSE) Progress Streaming."""

import asyncio
import logging
import time
import uuid
from pathlib import Path
from time import monotonic as monotonic_time
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    AuthenticatedSessionContext,
    get_current_active_user,
    get_db_session,
    require_researcher_or_admin,
    require_workspace_member,
    set_workspace_context,
    validate_authenticated_session,
)
from app.core.config import settings
from app.core.exceptions import AuthorizationError, BadRequestError, NotFoundError, SecurityError
from app.db.models.artifacts import ResearchArtifact
from app.db.models.research_execution import ResearchExecutionAttempt
from app.db.models.identity import User
from app.db.models.research import ResearchJob
from app.db.models.workspaces import Workspace, WorkspaceMember
from app.db.session import set_account_context
from app.modules.research.schemas import (
    CitationResponse,
    ResearchArtifactResponse,
    ResearchJobCreate,
    ResearchJobResponse,
    ResearchListingRequest,
    ResearchListingResponse,
    ResearchResumeResponse,
)
from app.modules.research.service import ResearchService
from app.modules.research.resume_service import evaluate_resume_eligibility, resume_research_job
from app.services.storage import sanitize_filename
from app.services.event_stream import (
    EventEnvelope,
    EventHistoryExpiredError,
    EventStreamService,
    get_async_redis_client,
    get_stream_key,
)
from redis.exceptions import AuthenticationError as RedisAuthenticationError
from redis.exceptions import AuthorizationError as RedisAuthorizationError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

logger = logging.getLogger("storm_ai.research_router")

SSE_REDIS_SOCKET_TIMEOUT_SECONDS = 20.0
SSE_MAX_BLOCK_SECONDS = 15.0
SSE_MIN_BLOCK_SECONDS = 1.0
SSE_READ_TIMEOUT_MARGIN_SECONDS = 1.0
SSE_MAX_CONSECUTIVE_READ_FAILURES = 3
SSE_READ_RETRY_DELAY_SECONDS = 1.0
SSE_RECOVERY_BUDGET_SECONDS = 30.0

router = APIRouter(prefix="/workspaces/{workspace_id}/research", tags=["Research Engine"])
direct_jobs_router = APIRouter(prefix="/research/jobs", tags=["Research Engine (Direct)"])


def _serialize_job_response(job: ResearchJob, *, include_deprecation: bool = False) -> ResearchJobResponse:
    """Build ResearchJobResponse preserving backward-compatible evidence diagnostics."""
    res_obj = ResearchJobResponse.model_validate(job)
    outline = getattr(job, "outline", None)
    if isinstance(outline, dict):
        diag = outline.get("evidence_diagnostics")
        if isinstance(diag, dict):
            res_obj.evidence_diagnostics = diag
            ev_status = diag.get("evidence_status")
            if isinstance(ev_status, str):
                res_obj.evidence_status = ev_status
    if include_deprecation and job.engine_type in ("storm", "costorm", "co_storm"):
        res_obj.deprecation_warning = (
            f"Research engine '{job.engine_type}' is legacy and has been retired. "
            "AXIOM Native is the active production engine."
        )
    return res_obj


@router.post(
    "",
    response_model=ResearchJobResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a research job (atomically creating transactional outbox event)",
)
async def submit_research_job(
    workspace_id: uuid.UUID,
    data: ResearchJobCreate,
    response: Response,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> ResearchJobResponse:
    """Submit a research job with atomic transactional outbox event creation."""
    if data.engine_type in ("storm", "costorm", "co_storm"):
        raise BadRequestError(
            detail=(
                f"Research engine '{data.engine_type}' has been retired and is no longer available "
                "for execution. Please submit jobs using 'native' (AXIOM Native Intelligence)."
            ),
        )

    auth_context = getattr(request.state, "auth_session", None)
    if auth_context is None:
        raise AuthorizationError("Authenticated account context is unavailable")
    await set_account_context(
        session,
        user_id=auth_context.user_id,
        session_id=auth_context.session_id,
        token_version=auth_context.token_version,
        access_expires_at=auth_context.access_expires_at,
    )

    job = await ResearchService.create_research_job_atomic(session, workspace_id, current_user, data)
    return _serialize_job_response(job)


@router.post(
    "/listing",
    response_model=ResearchListingResponse,
    status_code=status.HTTP_200_OK,
    summary="Search and filter the workspace research listing",
)
async def list_research_management(
    workspace_id: uuid.UUID,
    filters: ResearchListingRequest,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> ResearchListingResponse:
    """Return a lightweight scoped listing; search text is sent in the body, not the URL."""
    result = await ResearchService.list_research_management(session, workspace_id, filters)
    return ResearchListingResponse.model_validate(result)


@router.get(
    "/{job_id}",
    response_model=ResearchJobResponse,
    status_code=status.HTTP_200_OK,
    summary="Get research job status and details",
)
async def get_research_job(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    response: Response,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> ResearchJobResponse:
    """Retrieve details and status for a specific research job."""
    job = await ResearchService.get_research_job(session, workspace_id, job_id)
    res_obj = _serialize_job_response(job, include_deprecation=True)
    member = context[1]
    can_execute = member.role in {"workspace_admin", "researcher"}
    eligibility = await evaluate_resume_eligibility(
        session,
        workspace_id=workspace_id,
        job=job,
        can_execute=can_execute,
    )
    res_obj.resume_eligible = eligibility.eligible
    res_obj.resume_unavailable_reason = eligibility.reason
    res_obj.resume_checkpoint_stage = (
        eligibility.checkpoint.completed_stage if eligibility.checkpoint is not None else None
    )
    res_obj.resume_checkpoint_created_at = eligibility.checkpoint_created_at
    if can_execute and job.engine_type == "native" and job.status in {"completed", "failed", "cancelled"}:
        res_obj.execution_parameters = await ResearchService.get_recoverable_execution_parameters(
            session,
            workspace_id=workspace_id,
            job=job,
            can_manage=True,
        )
    if res_obj.deprecation_warning:
        response.headers["X-Axiom-Engine-Deprecation"] = res_obj.deprecation_warning
    return res_obj


@router.post(
    "/{job_id}/resume",
    response_model=ResearchResumeResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Resume the same Native research job from its best compatible checkpoint",
)
async def resume_research_job_endpoint(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    request: Request,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_active_user),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> ResearchResumeResponse:
    """Accept a durable same-job resume request; worker execution remains asynchronous."""
    if not idempotency_key:
        from app.core.exceptions import AppException

        raise AppException(400, "A valid Idempotency-Key header is required", error_code="INVALID_IDEMPOTENCY_KEY")
    auth_context = getattr(request.state, "auth_session", None)
    if auth_context is None:
        raise AuthorizationError("Authenticated account context is unavailable")
    await set_account_context(
        session,
        user_id=auth_context.user_id,
        session_id=auth_context.session_id,
        token_version=auth_context.token_version,
        access_expires_at=auth_context.access_expires_at,
    )
    job, checkpoint_stage, checkpoint_created_at, replay = await resume_research_job(
        session,
        workspace_id=workspace_id,
        job_id=job_id,
        user_id=current_user.id,
        idempotency_key=idempotency_key,
    )
    return ResearchResumeResponse(
        job_id=job.id,
        workspace_id=job.workspace_id,
        status=job.status,
        accepted=True,
        checkpoint_stage=checkpoint_stage,
        checkpoint_created_at=checkpoint_created_at,
        idempotent_replay=replay,
    )


@router.get(
    "",
    response_model=List[ResearchJobResponse],
    status_code=status.HTTP_200_OK,
    summary="List research jobs in workspace",
)
async def list_research_jobs(
    workspace_id: uuid.UUID,
    project_id: Optional[uuid.UUID] = Query(default=None, description="Filter by project ID"),
    skip: int = Query(default=0, ge=0, description="Offset for pagination"),
    limit: int = Query(default=50, ge=1, le=100, description="Limit for pagination"),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> List[ResearchJobResponse]:
    """List research jobs in the workspace with pagination."""
    skip_val = getattr(skip, "default", 0) if not isinstance(skip, int) else skip
    limit_val = getattr(limit, "default", 50) if not isinstance(limit, int) else limit
    jobs = await ResearchService.list_research_jobs(
        session, workspace_id, project_id, skip=skip_val, limit=limit_val
    )
    # Support mock responses that return unpaginated lists
    if len(jobs) > limit_val:
        paginated = jobs[skip_val : skip_val + limit_val]
    else:
        paginated = jobs
    return [_serialize_job_response(j, include_deprecation=True) for j in paginated]


@router.post(
    "/{job_id}/cancel",
    response_model=ResearchJobResponse,
    status_code=status.HTTP_200_OK,
    summary="Request research job cancellation",
)
async def cancel_research_job(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_researcher_or_admin),
    session: AsyncSession = Depends(get_db_session),
) -> ResearchJobResponse:
    """Request cooperative cancellation of a queued or active research job."""
    job = await ResearchService.cancel_research_job(
        session, workspace_id, job_id, actor_user_id=context[1].user_id
    )
    return ResearchJobResponse.model_validate(job)


async def _prepare_replayed_events(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    last_event_id: Optional[str] = None,
) -> List[Tuple[str, EventEnvelope]]:
    """Validate replay cursor and fetch historical events before starting StreamingResponse."""
    redis_client = get_async_redis_client()
    try:
        return await EventStreamService.get_replayed_events(
            redis_client, workspace_id, job_id, last_event_id
        )
    finally:
        await redis_client.aclose()


async def _sse_event_generator(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    last_event_id: Optional[str] = None,
    pre_replayed: Optional[List[Tuple[str, EventEnvelope]]] = None,
    terminal_job: bool = False,
    session: Optional[AsyncSession] = None,
    auth_context: Optional[AuthenticatedSessionContext] = None,
) -> AsyncGenerator[str, None]:
    """SSE generator streaming live research events from Redis Streams with heartbeat and replay."""
    stream_key = get_stream_key(workspace_id, job_id)
    current_cursor = "$"
    revalidation_interval = min(
        SSE_MAX_BLOCK_SECONDS,
        max(SSE_MIN_BLOCK_SECONDS, float(settings.SSE_HEARTBEAT_INTERVAL_SECONDS)),
    )
    auth_invalidated = asyncio.Event()
    validation_timeout = 5.0
    if auth_context is None:
        return

    try:
        initially_valid = await asyncio.wait_for(
            validate_authenticated_session(auth_context), timeout=validation_timeout
        )
    except Exception:
        initially_valid = False
    if not initially_valid:
        return

    async def monitor_session() -> None:
        deadline = time.monotonic() + revalidation_interval
        while True:
            await asyncio.sleep(max(0.0, deadline - time.monotonic()))
            try:
                valid = await asyncio.wait_for(
                    validate_authenticated_session(auth_context), timeout=validation_timeout
                )
            except Exception:
                valid = False
            if not valid:
                auth_invalidated.set()
                return
            deadline += revalidation_interval
            if deadline < time.monotonic():
                deadline = time.monotonic()

    monitor_task = asyncio.create_task(monitor_session(), name="sse-auth-session-monitor")
    redis_client = None
    replay_client = None
    try:
        # Replay and live delivery share the same independent session monitor.
        if pre_replayed is None:
            replayed = await _prepare_replayed_events(workspace_id, job_id, last_event_id)
        else:
            replayed = pre_replayed
        page = replayed
        while page:
            for sid, envelope in page:
                if auth_invalidated.is_set():
                    return
                yield f"id: {sid}\nevent: {envelope.event_type}\ndata: {envelope.model_dump_json()}\n\n"
                current_cursor = sid
                if envelope.event_type in ("job.completed", "job.failed", "job.cancelled"):
                    return
            if len(page) < 1000:
                break
            if replay_client is None:
                replay_client = get_async_redis_client()
            page = await EventStreamService.get_replayed_events(
                replay_client, workspace_id, job_id, current_cursor
            )
        # The database job state is authoritative when its terminal event has been
        # trimmed or was never published. Replay retained history, then close.
        if terminal_job:
            return

        if not replayed and last_event_id and last_event_id not in ("0", "0-0"):
            current_cursor = last_event_id

        # 2. Continuous real-time streaming via bounded XREAD BLOCK.
        if auth_invalidated.is_set():
            return
        redis_client = get_async_redis_client(
            socket_timeout_seconds=SSE_REDIS_SOCKET_TIMEOUT_SECONDS
        )
        consecutive_read_failures = 0
        recovery_deadline: Optional[float] = None

        while True:
            read_started_at = monotonic_time()
            read_block_seconds = revalidation_interval
            read_timeout_seconds = read_block_seconds + SSE_READ_TIMEOUT_MARGIN_SECONDS
            recovery_limited_read = False
            if recovery_deadline is not None:
                remaining_budget = recovery_deadline - monotonic_time()
                if remaining_budget <= SSE_MIN_BLOCK_SECONDS + SSE_READ_TIMEOUT_MARGIN_SECONDS:
                    logger.error(
                        "SSE Redis recovery budget exhausted for job %s after %d consecutive failures",
                        job_id,
                        consecutive_read_failures,
                    )
                    break
                read_block_seconds = min(
                    revalidation_interval,
                    remaining_budget - SSE_READ_TIMEOUT_MARGIN_SECONDS,
                )
                read_timeout_seconds = read_block_seconds + SSE_READ_TIMEOUT_MARGIN_SECONDS
                recovery_limited_read = read_block_seconds < revalidation_interval
            block_ms = max(1, int(read_block_seconds * 1000))
            try:
                if auth_invalidated.is_set():
                    return
                # Block for new events
                resp = await asyncio.wait_for(
                    redis_client.xread({stream_key: current_cursor}, count=10, block=block_ms),
                    timeout=read_timeout_seconds,
                )
                consecutive_read_failures = 0
                recovery_deadline = None

                if resp:
                    for _, entries in resp:
                        for sid, fields in entries:
                            if auth_invalidated.is_set():
                                return
                            current_cursor = sid
                            raw_data = fields.get("data")
                            if raw_data:
                                event_type = "research.stage.progress"
                                try:
                                    import json
                                    parsed = json.loads(raw_data)
                                    event_type = parsed.get("event_type", event_type)
                                except Exception:
                                    pass

                                yield f"id: {sid}\nevent: {event_type}\ndata: {raw_data}\n\n"

                                if event_type in ("job.completed", "job.failed", "job.cancelled"):
                                    return
                else:
                    # Timeout elapsed without event: emit periodic heartbeat comment
                    yield ": heartbeat\n\n"
                    # Bounded authoritative terminal-state recheck (once per heartbeat
                    # cycle). Ensures the stream closes when the job reaches terminal
                    # state even if the terminal SSE event was trimmed, never published,
                    # or missed while the connection was live.
                    if session is not None:
                        try:
                            result = await session.execute(
                                select(ResearchJob.status).where(ResearchJob.id == job_id)
                            )
                            if result.scalar_one_or_none() in (
                                "completed",
                                "failed",
                                "cancelled",
                            ):
                                return
                        except Exception:
                            pass

            except asyncio.CancelledError:
                logger.info("SSE client disconnected from job %s", job_id)
                raise
            except (RedisAuthenticationError, RedisAuthorizationError):
                logger.error(
                    "SSE Redis authentication or authorization failed for job %s; closing stream",
                    job_id,
                )
                break
            except (RedisTimeoutError, RedisConnectionError) as redis_error:
                if recovery_deadline is None:
                    recovery_deadline = read_started_at + SSE_RECOVERY_BUDGET_SECONDS
                consecutive_read_failures += 1
                remaining_budget = recovery_deadline - monotonic_time()
                failure_kind = (
                    "socket timeout"
                    if isinstance(redis_error, RedisTimeoutError)
                    else "connection failure"
                )
                if consecutive_read_failures >= SSE_MAX_CONSECUTIVE_READ_FAILURES:
                    logger.error(
                        "SSE Redis %s recovery exhausted for job %s after %d consecutive failures",
                        failure_kind,
                        job_id,
                        consecutive_read_failures,
                    )
                    break
                minimum_retry_budget = (
                    SSE_READ_RETRY_DELAY_SECONDS
                    + SSE_MIN_BLOCK_SECONDS
                    + SSE_READ_TIMEOUT_MARGIN_SECONDS
                )
                if remaining_budget <= minimum_retry_budget:
                    logger.error(
                        "SSE Redis %s recovery budget exhausted for job %s after %d consecutive failures",
                        failure_kind,
                        job_id,
                        consecutive_read_failures,
                    )
                    break
                logger.warning(
                    "SSE Redis %s for job %s; retry %d of %d",
                    failure_kind,
                    job_id,
                    consecutive_read_failures,
                    SSE_MAX_CONSECUTIVE_READ_FAILURES,
                )
                await asyncio.sleep(SSE_READ_RETRY_DELAY_SECONDS)
            except asyncio.TimeoutError:
                if recovery_limited_read:
                    logger.error(
                        "SSE application read timeout exhausted the Redis recovery budget for job %s after %d consecutive failures",
                        job_id,
                        consecutive_read_failures,
                    )
                else:
                    logger.warning(
                        "SSE application read timeout for job %s; closing stream for reconnect",
                        job_id,
                    )
                break
            except Exception as stream_err:
                logger.error(
                    "Unexpected SSE stream failure for job %s (%s); closing stream",
                    job_id,
                    type(stream_err).__name__,
                )
                break

    finally:
        monitor_task.cancel()
        await asyncio.gather(monitor_task, return_exceptions=True)
        try:
            if replay_client is not None:
                await replay_client.aclose()
        finally:
            if redis_client is not None:
                await redis_client.aclose()


async def _build_sse_response(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    last_event_id: Optional[str] = None,
    terminal_job: bool = False,
    session: Optional[AsyncSession] = None,
    auth_context: Optional[AuthenticatedSessionContext] = None,
) -> StreamingResponse:
    """Validate replay history prior to StreamingResponse so expired cursors return HTTP 410."""
    replayed = await _prepare_replayed_events(workspace_id, job_id, last_event_id)
    return StreamingResponse(
        _sse_event_generator(
            workspace_id, job_id, last_event_id,
            pre_replayed=replayed, terminal_job=terminal_job, session=session,
            auth_context=auth_context,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/{job_id}/events",
    response_class=StreamingResponse,
    status_code=status.HTTP_200_OK,
    summary="Subscribe to live Server-Sent Events (SSE) research progress stream",
)
async def stream_job_events(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    request: Request,
    last_event_id: Optional[str] = Header(default=None, alias="Last-Event-ID"),
    cursor: Optional[str] = Query(default=None, alias="cursor", description="Fallback for Last-Event-ID query parameter"),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    """Stream live Server-Sent Events (SSE) research progress from Redis Streams."""
    # Verify job exists within the workspace
    job = await ResearchService.get_research_job(session, workspace_id, job_id)

    # Use Last-Event-ID header or fallback query param
    effective_last_id = last_event_id or cursor

    return await _build_sse_response(
        workspace_id,
        job.id,
        effective_last_id,
        terminal_job=job.status in {"completed", "failed", "cancelled"},
        session=session,
        auth_context=getattr(request.state, "auth_session", None),
    )


@router.get(
    "/{job_id}/artifacts",
    response_model=List[ResearchArtifactResponse],
    status_code=status.HTTP_200_OK,
    summary="List compiled research artifacts for a job",
)
async def list_job_artifacts(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> List[ResearchArtifactResponse]:
    """List all research artifacts for a job within an authorized workspace."""
    # Verify the job and select only artifacts from its completed authoritative
    # attempt. Historical jobs without attempt records retain NULL-attempt paths.
    job = await ResearchService.get_research_job(session, workspace_id, job_id)
    has_attempt_history = await session.scalar(
        select(ResearchExecutionAttempt.id)
        .where(
            ResearchExecutionAttempt.workspace_id == workspace_id,
            ResearchExecutionAttempt.research_job_id == job_id,
        )
        .limit(1)
    )
    completed_attempt_id = None
    if job.status == "completed":
        completed_attempt_id = await session.scalar(
            select(ResearchExecutionAttempt.id).where(
                ResearchExecutionAttempt.workspace_id == workspace_id,
                ResearchExecutionAttempt.research_job_id == job_id,
                ResearchExecutionAttempt.fence_generation == job.attempt_count,
                ResearchExecutionAttempt.state == "completed",
            ).limit(1)
        )

    artifact_scope = [
            ResearchArtifact.workspace_id == workspace_id,
            ResearchArtifact.research_job_id == job_id,
    ]
    if completed_attempt_id is not None:
        artifact_scope.append(ResearchArtifact.attempt_id == completed_attempt_id)
    elif has_attempt_history is not None:
        # Attempt-aware jobs without a successful current generation have no
        # completed report artifact to expose.
        return []
    else:
        artifact_scope.append(ResearchArtifact.attempt_id.is_(None))

    stmt = select(ResearchArtifact).where(*artifact_scope)
    res = await session.execute(stmt)
    artifacts = list(res.scalars().all())
    return [ResearchArtifactResponse.model_validate(art) for art in artifacts]


@router.get(
    "/{job_id}/artifacts/{artifact_id}/download",
    status_code=status.HTTP_200_OK,
    summary="Download a compiled research artifact document",
)
async def download_job_artifact(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    artifact_id: uuid.UUID,
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Download research artifact content after validating workspace membership and durable storage."""
    job = await ResearchService.get_research_job(session, workspace_id, job_id)
    has_attempt_history = await session.scalar(
        select(ResearchExecutionAttempt.id)
        .where(
            ResearchExecutionAttempt.workspace_id == workspace_id,
            ResearchExecutionAttempt.research_job_id == job_id,
        )
        .limit(1)
    )
    completed_attempt_id = None
    if job.status == "completed":
        completed_attempt_id = await session.scalar(
            select(ResearchExecutionAttempt.id).where(
                ResearchExecutionAttempt.workspace_id == workspace_id,
                ResearchExecutionAttempt.research_job_id == job_id,
                ResearchExecutionAttempt.fence_generation == job.attempt_count,
                ResearchExecutionAttempt.state == "completed",
            ).limit(1)
        )

    stmt = (
        select(ResearchArtifact)
        .where(
            ResearchArtifact.id == artifact_id,
            ResearchArtifact.workspace_id == workspace_id,
            ResearchArtifact.research_job_id == job_id,
        )
    )
    res = await session.execute(stmt)
    artifact = res.scalar_one_or_none()
    if artifact is None:
        raise NotFoundError("Research artifact not found")
    if artifact.attempt_id is not None:
        if completed_attempt_id is None or artifact.attempt_id != completed_attempt_id:
            raise NotFoundError("Research artifact not found")
    elif has_attempt_history is not None:
        raise NotFoundError("Research artifact not found")

    # Read from durable artifact storage (E2-R05: attempt-scoped path)
    durable_base = Path(settings.ARTIFACT_STORAGE_DIR).resolve()
    if artifact.attempt_id is not None:
        target_file = (
            durable_base / str(workspace_id) / str(job_id) / str(artifact.attempt_id) / artifact.file_name
        ).resolve()
    else:
        target_file = (durable_base / str(workspace_id) / str(job_id) / artifact.file_name).resolve()

    # Path traversal validation
    try:
        target_file.relative_to(durable_base)
    except ValueError:
        raise SecurityError("Access denied: Invalid artifact file path")

    if target_file.exists() and target_file.is_file():
        content = target_file.read_bytes()
    elif artifact.artifact_type == "markdown":
        # Fallback to database-persisted polished article only for markdown artifacts
        if job and job.polished_article:
            content = job.polished_article.encode("utf-8")
        else:
            raise NotFoundError("Artifact file content not found in durable storage")
    else:
        raise NotFoundError("Artifact file content not found in durable storage")

    safe_filename = sanitize_filename(artifact.file_name)
    return Response(
        content=content,
        media_type=artifact.content_type or "text/markdown",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_filename}"',
        },
    )


@router.get(
    "/{job_id}/citations",
    response_model=List[CitationResponse],
    status_code=status.HTTP_200_OK,
    summary="List citations for a research job",
)
async def list_job_citations(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    skip: int = Query(default=0, ge=0, description="Offset for pagination"),
    limit: int = Query(default=100, ge=1, le=200, description="Limit for pagination"),
    context: Tuple[Workspace, WorkspaceMember] = Depends(require_workspace_member),
    session: AsyncSession = Depends(get_db_session),
) -> List[CitationResponse]:
    """Retrieve fine-grained citations and source provenance records for a research job."""
    citations = await ResearchService.list_job_citations(
        session, workspace_id, job_id, skip=skip, limit=limit
    )
    return [CitationResponse.model_validate(c) for c in citations]


@direct_jobs_router.get(
    "/{job_id}/events",
    response_class=StreamingResponse,
    status_code=status.HTTP_200_OK,
    summary="Direct SSE route: Subscribe to live research progress stream by job ID",
)
async def direct_stream_job_events(
    job_id: uuid.UUID,
    request: Request,
    workspace_id: Optional[uuid.UUID] = Query(default=None, description="Target Workspace UUID"),
    current_user: User = Depends(get_current_active_user),
    last_event_id: Optional[str] = Header(default=None, alias="Last-Event-ID"),
    cursor: Optional[str] = Query(default=None, alias="cursor"),
    session: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
    """Direct route for browser EventSource finding job workspace, verifying membership, and streaming SSE."""
    bind = session.bind
    dialect_name = bind.dialect.name if bind else "postgresql"
    job = None

    if workspace_id is not None:
        # Authenticate workspace membership before minting a database capability.
        if dialect_name == "postgresql":
            membership = await session.execute(
                text("SELECT role, is_active FROM public.verify_workspace_membership(:uid, :wid)"),
                {"uid": current_user.id, "wid": workspace_id},
            )
            member = membership.first()
            is_active = member.is_active if member is not None else False
        else:
            membership = await session.execute(
                select(WorkspaceMember).where(
                    WorkspaceMember.workspace_id == workspace_id,
                    WorkspaceMember.user_id == current_user.id,
                )
            )
            member = membership.scalar_one_or_none()
            is_active = member.is_active if member is not None else False

        if member is None:
            raise AuthorizationError("Access denied: You are not a member of this workspace")
        if not is_active:
            raise AuthorizationError("Access denied: Workspace membership is inactive or revoked")

        await set_workspace_context(session, workspace_id)
        result = await session.execute(
            select(ResearchJob).where(
                ResearchJob.id == job_id,
                ResearchJob.workspace_id == workspace_id,
            )
        )
        job = result.scalar_one_or_none()
    elif dialect_name == "postgresql":
        # RLS prevents resolving a job's workspace by ID without context. Search only
        # active memberships belonging to the authenticated user.
        memberships = await session.execute(
            text("SELECT id FROM public.list_user_workspaces(:uid)"),
            {"uid": current_user.id},
        )
        for row in memberships:
            candidate_workspace_id = row.id
            await set_workspace_context(session, candidate_workspace_id)
            result = await session.execute(
                select(ResearchJob).where(
                    ResearchJob.id == job_id,
                    ResearchJob.workspace_id == candidate_workspace_id,
                )
            )
            job = result.scalar_one_or_none()
            if job is not None:
                break
    else:
        result = await session.execute(select(ResearchJob).where(ResearchJob.id == job_id))
        job = result.scalar_one_or_none()
        if job is not None:
            membership = await session.execute(
                select(WorkspaceMember).where(
                    WorkspaceMember.workspace_id == job.workspace_id,
                    WorkspaceMember.user_id == current_user.id,
                )
            )
            member = membership.scalar_one_or_none()
            if member is None:
                raise AuthorizationError("Access denied: You are not a member of this workspace")
            if not member.is_active:
                raise AuthorizationError("Access denied: Workspace membership is inactive or revoked")
            await set_workspace_context(session, job.workspace_id)

    if job is None:
        raise NotFoundError(f"Research job '{job_id}' not found")

    effective_last_id = last_event_id or cursor

    return await _build_sse_response(
        job.workspace_id,
        job.id,
        effective_last_id,
        terminal_job=job.status in {"completed", "failed", "cancelled"},
        session=session,
        auth_context=getattr(request.state, "auth_session", None),
    )
