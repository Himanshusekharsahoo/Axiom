"""Storm AI Research Event Streaming & Redis Streams Service.

Manages event schema envelopes, monotonic sequencing, Redis Streams publication,
retention policies, and replay cursors.
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from pydantic import BaseModel, ConfigDict, Field
import redis
import redis.asyncio as aioredis

from app.core.config import settings
from app.core.exceptions import AppException

logger = logging.getLogger("storm_ai.events")


class EventHistoryExpiredError(AppException):
    """Raised when an SSE client requests a Last-Event-ID that has already expired or been trimmed."""

    def __init__(self, detail: str = "Requested event history cursor has expired from stream retention"):
        super().__init__(
            status_code=410,
            detail=detail,
            error_code="EVENT_HISTORY_EXPIRED",
        )


class EventType(str, Enum):
    """Supported research event types generated from verified engine lifecycle events."""
    JOB_QUEUED = "job.queued"
    JOB_STARTED = "job.started"
    STAGE_STARTED = "research.stage.started"
    STAGE_PROGRESS = "research.stage.progress"
    STAGE_COMPLETED = "research.stage.completed"
    SOURCE_DISCOVERED = "research.source.discovered"
    ARTICLE_GENERATED = "research.article.generated"
    JOB_COMPLETED = "job.completed"
    JOB_FAILED = "job.failed"
    JOB_CANCELLED = "job.cancelled"


class EventEnvelope(BaseModel):
    """Canonical event structure published to Redis Streams and streamed via SSE."""
    model_config = ConfigDict(from_attributes=True)

    event_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    event_type: str
    schema_version: str = "1.0"
    job_id: uuid.UUID
    workspace_id: uuid.UUID
    sequence: int
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    payload: Dict[str, Any] = Field(default_factory=dict)


def get_stream_key(workspace_id: Union[str, uuid.UUID], job_id: Union[str, uuid.UUID]) -> str:
    """Return canonical Redis Stream key for a job."""
    return f"storm:events:{workspace_id}:{job_id}"


def get_sequence_key(workspace_id: Union[str, uuid.UUID], job_id: Union[str, uuid.UUID]) -> str:
    """Return canonical Redis sequence counter key for a job."""
    return f"storm:seq:{workspace_id}:{job_id}"


def get_cancellation_key(job_id: Union[str, uuid.UUID]) -> str:
    """Return canonical Redis cancellation flag key for a job."""
    return f"storm:cancel:{job_id}"


def get_sync_redis_client() -> redis.Redis:
    """Obtain a synchronous Redis client for Celery worker processes."""
    return redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)


def get_async_redis_client(*, socket_timeout_seconds: Optional[float] = None) -> aioredis.Redis:
    """Obtain an asynchronous Redis client, optionally overriding its socket read timeout."""
    redis_url = settings.REDIS_URL
    client_options: Dict[str, Any] = {"decode_responses": True}
    if socket_timeout_seconds is not None:
        if redis_url is None:
            raise RuntimeError("REDIS_URL is required for the SSE Redis client")
        # redis-py lets URL query options override kwargs, so replace this option locally.
        parsed_url = urlsplit(redis_url)
        query = [
            (key, value)
            for key, value in parse_qsl(parsed_url.query, keep_blank_values=True)
            if key != "socket_timeout"
        ]
        query.append(("socket_timeout", str(socket_timeout_seconds)))
        redis_url = urlunsplit(parsed_url._replace(query=urlencode(query)))
        client_options["socket_timeout"] = socket_timeout_seconds
    return aioredis.Redis.from_url(redis_url, **client_options)


class EventStreamService:
    """Service for managing Redis Stream publication, sequence generation, and replay."""

    @staticmethod
    def publish_event_sync(
        r: redis.Redis,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        event_type: Union[EventType, str],
        payload: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """Publish a research lifecycle event synchronously to Redis Streams."""
        try:
            stream_key = get_stream_key(workspace_id, job_id)
            seq_key = get_sequence_key(workspace_id, job_id)

            # Monotonic sequence counter
            seq = r.incr(seq_key)

            envelope = EventEnvelope(
                event_type=str(event_type.value if isinstance(event_type, EventType) else event_type),
                job_id=job_id,
                workspace_id=workspace_id,
                sequence=seq,
                payload=payload or {},
            )

            # Publish to stream with approximate trimming (MAXLEN ~ 1000)
            stream_id = r.xadd(
                stream_key,
                {"data": envelope.model_dump_json()},
                maxlen=settings.EVENT_STREAM_MAX_LEN,
                approximate=True,
            )

            # Set 24h retention on stream and sequence keys
            r.expire(stream_key, settings.EVENT_STREAM_RETENTION_SECONDS)
            r.expire(seq_key, settings.EVENT_STREAM_RETENTION_SECONDS)

            logger.debug(
                "Published event %s [%s] seq=%d for job=%s",
                envelope.event_type,
                stream_id,
                seq,
                job_id,
            )
            return stream_id
        except Exception as exc:
            # Redis publication must not crash the research engine execution
            logger.warning("Failed to publish progress event to Redis: %s", exc)
            return None

    @staticmethod
    async def publish_event_async(
        r: aioredis.Redis,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        event_type: Union[EventType, str],
        payload: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """Publish a research lifecycle event asynchronously to Redis Streams."""
        try:
            stream_key = get_stream_key(workspace_id, job_id)
            seq_key = get_sequence_key(workspace_id, job_id)

            seq = await r.incr(seq_key)

            envelope = EventEnvelope(
                event_type=str(event_type.value if isinstance(event_type, EventType) else event_type),
                job_id=job_id,
                workspace_id=workspace_id,
                sequence=seq,
                payload=payload or {},
            )

            stream_id = await r.xadd(
                stream_key,
                {"data": envelope.model_dump_json()},
                maxlen=settings.EVENT_STREAM_MAX_LEN,
                approximate=True,
            )

            await r.expire(stream_key, settings.EVENT_STREAM_RETENTION_SECONDS)
            await r.expire(seq_key, settings.EVENT_STREAM_RETENTION_SECONDS)
            return stream_id
        except Exception as exc:
            logger.warning("Async event publish failed: %s", exc)
            return None

    @staticmethod
    async def get_replayed_events(
        r: aioredis.Redis,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        last_event_id: Optional[str] = None,
    ) -> List[Tuple[str, EventEnvelope]]:
        """Fetch backlogged stream events. Raises EventHistoryExpiredError if cursor has expired."""
        stream_key = get_stream_key(workspace_id, job_id)
        exists = await r.exists(stream_key)
        if not exists:
            return []

        # If last_event_id is provided, check if it was trimmed
        if last_event_id and last_event_id not in ("0", "0-0"):
            # Check the oldest entry currently in the stream
            oldest_items = await r.xrange(stream_key, min="-", max="+", count=1)
            if oldest_items:
                oldest_id = oldest_items[0][0]
                # If requested ID is strictly smaller than oldest_id, it was trimmed!
                # Redis Stream IDs are "<millisecondsTime>-<sequenceNumber>"
                def parse_id(sid: str) -> Tuple[int, int]:
                    parts = sid.split("-")
                    return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0

                try:
                    if parse_id(last_event_id) < parse_id(oldest_id):
                        logger.warning(
                            "Replay cursor expired for job %s: requested %s < oldest %s",
                            job_id,
                            last_event_id,
                            oldest_id,
                        )
                        raise EventHistoryExpiredError()
                except (ValueError, IndexError):
                    pass

            # Fetch items after last_event_id (exclusive range syntax in xrange: '(' prefix)
            items = await r.xrange(stream_key, min=f"({last_event_id}", max="+", count=1000)
        else:
            items = await r.xrange(stream_key, min="-", max="+", count=1000)

        results = []
        for sid, fields in items:
            raw_data = fields.get("data")
            if raw_data:
                try:
                    envelope = EventEnvelope.model_validate_json(raw_data)
                    results.append((sid, envelope))
                except Exception as e:
                    logger.warning("Corrupt event envelope skipped [%s]: %s", sid, e)
        return results

    @staticmethod
    def is_cancelled_sync(r: redis.Redis, job_id: uuid.UUID) -> bool:
        """Check if job cancellation has been requested."""
        try:
            return bool(r.exists(get_cancellation_key(job_id)))
        except Exception:
            return False

    @staticmethod
    async def is_cancelled_async(r: aioredis.Redis, job_id: uuid.UUID) -> bool:
        """Check asynchronously if job cancellation has been requested."""
        try:
            return bool(await r.exists(get_cancellation_key(job_id)))
        except Exception:
            return False

    @staticmethod
    async def set_cancelled_async(r: aioredis.Redis, job_id: uuid.UUID) -> None:
        """Set cancellation flag in Redis with 1h TTL."""
        await r.set(get_cancellation_key(job_id), "1", ex=3600)
