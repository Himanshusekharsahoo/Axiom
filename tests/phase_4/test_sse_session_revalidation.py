"""Focused behavior tests for authenticated SSE session revalidation."""

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from redis.exceptions import AuthenticationError as RedisAuthenticationError
from redis.exceptions import AuthorizationError as RedisAuthorizationError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.api.dependencies import AuthenticatedSessionContext
from app.modules.research import router as research_router
from app.services import event_stream
from app.services.event_stream import EventEnvelope, get_async_redis_client as create_async_redis_client


class _ContinuousRedis:
    def __init__(self):
        self.closed = False
        self.block_values = []
        self.sequence = 0

    async def xread(self, streams, count, block):
        await asyncio.sleep(0)
        self.block_values.append(block)
        self.sequence += 1
        return [("stream", [(f"{self.sequence}-0", {
            "data": json.dumps({"event_type": "research.stage.progress", "sequence": self.sequence}),
        })])]

    async def aclose(self):
        self.closed = True


@pytest.mark.asyncio
async def test_continuous_sse_traffic_is_stopped_by_independent_session_monitor(monkeypatch):
    monkeypatch.setattr(research_router.settings, "SSE_HEARTBEAT_INTERVAL_SECONDS", 1)
    redis_client = _ContinuousRedis()
    client_options = {}

    def create_redis(**kwargs):
        client_options.update(kwargs)
        return redis_client

    monkeypatch.setattr(research_router, "get_async_redis_client", create_redis)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    validations = 0

    async def validate(_context):
        nonlocal validations
        validations += 1
        return validations == 1

    monkeypatch.setattr(research_router, "validate_authenticated_session", validate)
    context = AuthenticatedSessionContext(
        user_id=uuid.uuid4(), session_id=uuid.uuid4(), token_version=1,
        access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=context,
    )

    received = []
    async for event in generator:
        received.append(event)
        if len(received) > 1000:
            pytest.fail("session monitor did not terminate a continuously active stream")

    assert received
    assert validations >= 2
    assert redis_client.closed is True
    assert redis_client.block_values and max(redis_client.block_values) <= 15_000
    assert client_options == {
        "socket_timeout_seconds": research_router.SSE_REDIS_SOCKET_TIMEOUT_SECONDS
    }


async def _empty_replay(*_args, **_kwargs):
    return []


@pytest.mark.asyncio
async def test_sse_validation_timeout_fails_closed_before_redis_subscription(monkeypatch):
    async def unavailable(_context):
        await asyncio.sleep(60)

    redis_created = False

    def create_redis(**_kwargs):
        nonlocal redis_created
        redis_created = True
        return _ContinuousRedis()

    monkeypatch.setattr(research_router, "validate_authenticated_session", unavailable)
    monkeypatch.setattr(research_router, "get_async_redis_client", create_redis)
    context = AuthenticatedSessionContext(
        user_id=uuid.uuid4(), session_id=uuid.uuid4(), token_version=1,
        access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=context,
    )
    assert [item async for item in generator] == []
    assert redis_created is False


@pytest.mark.asyncio
async def test_sse_preserves_terminal_replay_and_does_not_touch_research_job(monkeypatch):
    redis_client = _ContinuousRedis()
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    async def validate(_context):
        return True
    monkeypatch.setattr(research_router, "validate_authenticated_session", validate)
    workspace_id, job_id = uuid.uuid4(), uuid.uuid4()
    event = EventEnvelope(
        event_type="job.completed", job_id=job_id, workspace_id=workspace_id,
        sequence=1, payload={"status": "completed"},
    )
    context = AuthenticatedSessionContext(
        user_id=uuid.uuid4(), session_id=uuid.uuid4(), token_version=1,
        access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    generator = research_router._sse_event_generator(
        workspace_id, job_id, pre_replayed=[("1-0", event)], auth_context=context,
    )
    output = [item async for item in generator]
    assert len(output) == 1 and "event: job.completed" in output[0]
    assert redis_client.sequence == 0
    assert redis_client.closed is False


@pytest.mark.asyncio
async def test_client_disconnect_closes_redis_and_cancels_session_monitor(monkeypatch):
    redis_client = _ContinuousRedis()
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    async def validate(_context):
        return True
    monkeypatch.setattr(research_router, "validate_authenticated_session", validate)
    context = AuthenticatedSessionContext(
        user_id=uuid.uuid4(), session_id=uuid.uuid4(), token_version=1,
        access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=context,
    )
    assert "research.stage.progress" in await generator.__anext__()
    await generator.aclose()
    assert redis_client.closed is True


@pytest.mark.asyncio
async def test_sse_client_overrides_url_socket_timeout_and_preserves_other_options(monkeypatch):
    monkeypatch.setattr(
        event_stream.settings,
        "REDIS_URL",
        "rediss://synthetic-user:synthetic-pass@localhost:6380/2?socket_timeout=5&socket_connect_timeout=7&max_connections=33",
    )
    default_client = create_async_redis_client()
    sse_client = create_async_redis_client(socket_timeout_seconds=20.0)
    try:
        default_options = default_client.connection_pool.connection_kwargs
        sse_options = sse_client.connection_pool.connection_kwargs
        assert default_options["socket_timeout"] == 5
        assert sse_options["socket_timeout"] == 20.0
        assert sse_options["socket_connect_timeout"] == 7
        assert sse_options["db"] == 2
        assert sse_client.connection_pool.max_connections == 33
        assert sse_options["connection_class"].__name__ == "SSLConnection"
    finally:
        await default_client.aclose()
        await sse_client.aclose()

    monkeypatch.setattr(event_stream.settings, "REDIS_URL", "redis://localhost:6379/0")
    default_client = create_async_redis_client()
    sse_client = create_async_redis_client(socket_timeout_seconds=20.0)
    try:
        default_connection = default_client.connection_pool.make_connection()
        sse_connection = sse_client.connection_pool.make_connection()
        default_connect_timeout = default_connection.socket_connect_timeout
        assert default_connection.socket_timeout == 5
        assert sse_connection.socket_timeout == 20.0
        assert default_connect_timeout == 5
        assert sse_connection.socket_connect_timeout == default_connect_timeout
    finally:
        await default_client.aclose()
        await sse_client.aclose()


@pytest.mark.asyncio
async def test_sse_timeout_hierarchy_exceeds_block_and_application_timeouts():
    assert research_router.SSE_REDIS_SOCKET_TIMEOUT_SECONDS > (
        research_router.SSE_MAX_BLOCK_SECONDS
        + research_router.SSE_READ_TIMEOUT_MARGIN_SECONDS
    )


class _SequenceRedis:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.closed = False
        self.read_calls = 0
        self.block_values = []

    async def xread(self, _streams, count, block):
        self.read_calls += 1
        self.block_values.append(block)
        outcome = next(self.outcomes)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def aclose(self):
        self.closed = True


def _authenticated_context():
    return AuthenticatedSessionContext(
        user_id=uuid.uuid4(), session_id=uuid.uuid4(), token_version=1,
        access_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
    )


async def _always_valid(_context):
    return True


@pytest.mark.asyncio
async def test_empty_sse_read_is_heartbeat_without_warning_and_resets_failures(monkeypatch, caplog):
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: _SequenceRedis([[]]))
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )
    assert await generator.__anext__() == ": heartbeat\n\n"
    await generator.aclose()
    assert "Error reading Redis event stream" not in caplog.text


@pytest.mark.asyncio
async def test_three_consecutive_recoverable_failures_terminate_stream(monkeypatch):
    redis_client = _SequenceRedis([
        RedisTimeoutError(), RedisConnectionError(), RedisTimeoutError(),
    ])
    monkeypatch.setattr(research_router, "SSE_READ_RETRY_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )
    output = [item async for item in generator]
    assert output == []
    assert redis_client.read_calls == research_router.SSE_MAX_CONSECUTIVE_READ_FAILURES
    assert redis_client.closed is True


class _MonotonicClock:
    def __init__(self):
        self.value = 0.0

    def now(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


@pytest.mark.asyncio
async def test_recovery_deadline_counts_first_failure_and_caps_retry_read(monkeypatch):
    clock = _MonotonicClock()

    class _TimedRedis(_SequenceRedis):
        def __init__(self):
            super().__init__([RedisConnectionError(), RedisConnectionError()])

        async def xread(self, streams, count, block):
            self.read_calls += 1
            self.block_values.append(block)
            duration = 15.5 if self.read_calls == 1 else 13.4
            clock.advance(duration)
            raise next(self.outcomes)

    redis_client = _TimedRedis()
    recorded_timeouts = []
    retry_delays = []
    original_wait_for = asyncio.wait_for
    original_sleep = asyncio.sleep

    async def record_wait_for(awaitable, timeout=None):
        recorded_timeouts.append(timeout)
        return await original_wait_for(awaitable, timeout)

    async def controlled_sleep(delay):
        if delay == research_router.SSE_READ_RETRY_DELAY_SECONDS:
            retry_delays.append(delay)
            clock.advance(delay)
            await original_sleep(0)
            return
        await original_sleep(delay)

    monkeypatch.setattr(research_router, "monotonic_time", clock.now)
    monkeypatch.setattr(research_router.asyncio, "wait_for", record_wait_for)
    monkeypatch.setattr(research_router.asyncio, "sleep", controlled_sleep)
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )

    assert [item async for item in generator] == []
    assert redis_client.read_calls == 2
    assert redis_client.block_values == [15_000, 12_500]
    assert recorded_timeouts == [5.0, 16.0, 13.5]
    assert retry_delays == [research_router.SSE_READ_RETRY_DELAY_SECONDS]
    assert clock.now() == pytest.approx(29.9)
    assert redis_client.closed is True


@pytest.mark.asyncio
async def test_successful_empty_read_resets_failure_count_and_recovery_deadline(monkeypatch):
    clock = _MonotonicClock()

    class _TimedSequenceRedis(_SequenceRedis):
        def __init__(self):
            event = [("stream", [("9-0", {
                "data": json.dumps({"event_type": "job.completed"}),
            })])]
            super().__init__([
                RedisConnectionError(), RedisConnectionError(), [],
                RedisConnectionError(), RedisConnectionError(), event,
            ])

        async def xread(self, streams, count, block):
            self.read_calls += 1
            self.block_values.append(block)
            outcome = next(self.outcomes)
            if self.read_calls == 1:
                clock.advance(19.0)
            elif self.read_calls == 4:
                clock.advance(12.0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

    redis_client = _TimedSequenceRedis()
    original_sleep = asyncio.sleep

    async def controlled_sleep(delay):
        if delay == research_router.SSE_READ_RETRY_DELAY_SECONDS:
            clock.advance(delay)
            await original_sleep(0)
            return
        await original_sleep(delay)

    monkeypatch.setattr(research_router, "monotonic_time", clock.now)
    monkeypatch.setattr(research_router.asyncio, "sleep", controlled_sleep)
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )

    output = [item async for item in generator]
    assert output[0] == ": heartbeat\n\n"
    assert "event: job.completed" in output[1]
    assert redis_client.read_calls == 6
    assert clock.now() > research_router.SSE_RECOVERY_BUDGET_SECONDS
    assert redis_client.closed is True


@pytest.mark.asyncio
async def test_successful_event_read_starts_a_fresh_recovery_episode(monkeypatch):
    clock = _MonotonicClock()
    progress_event = [("stream", [("8-0", {
        "data": json.dumps({"event_type": "research.stage.progress"}),
    })])]
    terminal_event = [("stream", [("9-0", {
        "data": json.dumps({"event_type": "job.completed"}),
    })])]
    redis_client = _SequenceRedis([
        RedisConnectionError(), RedisConnectionError(), progress_event,
        RedisConnectionError(), terminal_event,
    ])
    original_sleep = asyncio.sleep

    async def controlled_sleep(delay):
        if delay == research_router.SSE_READ_RETRY_DELAY_SECONDS:
            clock.advance(delay)
            await original_sleep(0)
            return
        await original_sleep(delay)

    monkeypatch.setattr(research_router, "monotonic_time", clock.now)
    monkeypatch.setattr(research_router.asyncio, "sleep", controlled_sleep)
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )

    assert "event: research.stage.progress" in await generator.__anext__()
    clock.advance(research_router.SSE_RECOVERY_BUDGET_SECONDS + 1)
    assert "event: job.completed" in await generator.__anext__()
    assert redis_client.read_calls == 5
    assert redis_client.closed is True


@pytest.mark.asyncio
async def test_transient_redis_failure_recovers_event_delivery(monkeypatch):
    redis_client = _SequenceRedis([
        RedisConnectionError(),
        [("stream", [("2-0", {"data": json.dumps({"event_type": "research.stage.progress"})})])],
    ])
    monkeypatch.setattr(research_router, "SSE_READ_RETRY_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )
    assert "id: 2-0" in await generator.__anext__()
    await generator.aclose()
    assert redis_client.closed is True


@pytest.mark.asyncio
async def test_unexpected_sse_read_error_terminates_without_terminal_event(monkeypatch, caplog):
    redis_client = _SequenceRedis([ValueError("synthetic programming failure")])
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )
    assert [item async for item in generator] == []
    assert redis_client.closed is True
    assert "ValueError" in caplog.text
    assert "synthetic programming failure" not in caplog.text


@pytest.mark.parametrize(
    "error_type",
    [RedisAuthenticationError, RedisAuthorizationError],
)
@pytest.mark.asyncio
async def test_redis_authentication_failures_terminate_without_retry(monkeypatch, error_type):
    redis_client = _SequenceRedis([error_type()])
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )
    assert [item async for item in generator] == []
    assert redis_client.read_calls == 1
    assert redis_client.closed is True


@pytest.mark.asyncio
async def test_application_read_timeout_closes_stream_without_redis_retry(monkeypatch, caplog):
    class _WaitingRedis:
        def __init__(self):
            self.closed = False
            self.reads = 0

        async def xread(self, _streams, count, block):
            self.reads += 1
            await asyncio.Event().wait()

        async def aclose(self):
            self.closed = True

    redis_client = _WaitingRedis()
    monkeypatch.setattr(research_router.settings, "SSE_HEARTBEAT_INTERVAL_SECONDS", 1)
    monkeypatch.setattr(research_router, "SSE_READ_TIMEOUT_MARGIN_SECONDS", 0.0)
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )
    assert [item async for item in generator] == []
    assert redis_client.reads == 1
    assert redis_client.closed is True
    assert "application read timeout" in caplog.text


@pytest.mark.asyncio
async def test_sse_cancellation_propagates_and_closes_redis(monkeypatch):
    started = asyncio.Event()

    class _BlockingRedis(_SequenceRedis):
        async def xread(self, _streams, count, block):
            started.set()
            await asyncio.Event().wait()

    redis_client = _BlockingRedis([])
    monkeypatch.setattr(research_router, "get_async_redis_client", lambda **_kwargs: redis_client)
    monkeypatch.setattr(research_router, "_prepare_replayed_events", _empty_replay)
    monkeypatch.setattr(research_router, "validate_authenticated_session", _always_valid)
    generator = research_router._sse_event_generator(
        uuid.uuid4(), uuid.uuid4(), pre_replayed=[], auth_context=_authenticated_context(),
    )
    pending = asyncio.create_task(generator.__anext__())
    await started.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert redis_client.closed is True
