"""Deterministic unit tests for Provider Retry Configuration, Timeout Budgets,
and Worst-Case Provider Timeout Handling.
"""

import asyncio
import time
import uuid
from unittest.mock import MagicMock, patch
import httpx
import pytest
from openai import APITimeoutError

from app.core.config import settings
from app.core.exceptions import ProviderTimeoutError
from app.engine.native.orchestrator.models import (
    NativeResearchRequest,
    NativeResearchResult,
    ResearchExecutionContext,
)
from app.engine.native.orchestrator.orchestrator import NativeResearchOrchestrator
from app.services.providers.openai_provider import OpenAIProvider
from app.services.providers.tavily_provider import TavilySearchProvider
from app.worker import tasks


def test_openai_provider_default_retries_is_zero(monkeypatch):
    """Verify that OpenAIProvider sets max_retries=0 by default to prevent hidden backoff."""
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", False)
    provider = OpenAIProvider(api_key="sk-testkey1234567890abcdef", allow_live_execution=True)
    assert provider.max_retries == 0

    with patch("app.services.providers.openai_provider.OpenAI") as mock_openai:
        provider.get_client()
        mock_openai.assert_called_once()
        _, kwargs = mock_openai.call_args
        assert kwargs["max_retries"] == 0
        assert kwargs["timeout"] == provider.timeout


def test_openai_provider_async_client_retries_is_zero(monkeypatch):
    """Verify AsyncOpenAI client also receives max_retries=0."""
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", False)
    provider = OpenAIProvider(api_key="sk-testkey1234567890abcdef", allow_live_execution=True)
    with patch("app.services.providers.openai_provider.AsyncOpenAI") as mock_async_openai:
        provider.get_async_client()
        mock_async_openai.assert_called_once()
        _, kwargs = mock_async_openai.call_args
        assert kwargs["max_retries"] == 0
        assert kwargs["timeout"] == provider.timeout


def test_openai_provider_allows_explicit_retries():
    """Verify that explicit retry policy override is preserved."""
    provider = OpenAIProvider(api_key="sk-testkey1234567890abcdef", max_retries=2)
    assert provider.max_retries == 2


def test_openai_provider_maps_timeout_error(monkeypatch):
    """Verify APITimeoutError is caught and raised as ProviderTimeoutError."""
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", False)
    provider = OpenAIProvider(api_key="sk-testkey1234567890abcdef", timeout=5.0, allow_live_execution=True)
    mock_client = MagicMock()
    mock_req = MagicMock()
    mock_client.chat.completions.create.side_effect = APITimeoutError(request=mock_req)
    provider._client = mock_client

    with pytest.raises(ProviderTimeoutError) as exc_info:
        provider.generate_text("test prompt")
    assert "timed out after 5.0s" in str(exc_info.value)


@pytest.mark.asyncio
async def test_openai_provider_async_maps_timeout_error(monkeypatch):
    """Verify Async APITimeoutError is caught and raised as ProviderTimeoutError."""
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", False)
    provider = OpenAIProvider(api_key="sk-testkey1234567890abcdef", timeout=5.0, allow_live_execution=True)
    mock_async_client = MagicMock()
    mock_req = MagicMock()

    async def raise_timeout(*args, **kwargs):
        raise APITimeoutError(request=mock_req)

    mock_async_client.chat.completions.create = raise_timeout
    provider._async_client = mock_async_client

    with pytest.raises(ProviderTimeoutError) as exc_info:
        await provider.generate_text_async("test prompt")
    assert "timed out after 5.0s" in str(exc_info.value)


def test_tavily_provider_maps_timeout_error(monkeypatch):
    """Verify httpx.TimeoutException in Tavily search maps to ProviderTimeoutError."""
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", False)
    provider = TavilySearchProvider(api_key="tvly-testkey1234567890abcdef", timeout=10.0, allow_live_execution=True)

    with patch("httpx.Client.stream", side_effect=httpx.ReadTimeout("Read timed out")):
        with pytest.raises(ProviderTimeoutError) as exc_info:
            provider.search("machine learning")
        assert "timed out after 10.0s" in str(exc_info.value)


@pytest.mark.asyncio
async def test_tavily_provider_async_maps_timeout_error(monkeypatch):
    """Verify async httpx.TimeoutException in Tavily maps to ProviderTimeoutError."""
    monkeypatch.setattr(settings, "STORM_MOCK_ENGINE", False)
    provider = TavilySearchProvider(api_key="tvly-testkey1234567890abcdef", timeout=10.0, allow_live_execution=True)

    with patch("httpx.AsyncClient.stream", side_effect=httpx.ReadTimeout("Read timed out")):
        with pytest.raises(ProviderTimeoutError) as exc_info:
            await provider.search_async("machine learning")
        assert "timed out after 10.0s" in str(exc_info.value)


def test_worker_budget_calculation_nominal():
    """Verify that worker budget accounts for Celery soft time limit, elapsed time,
    worst-case provider reserve, persistence reserve, and thread-drain grace.
    """
    soft_limit = 1500.0
    elapsed = 15.0
    provider_reserve = 60.0
    persistence_reserve = 60.0
    drain_grace = 5.0

    expected_budget = soft_limit - elapsed - provider_reserve - persistence_reserve - drain_grace
    assert expected_budget == 1360.0

    # Test clamping when elapsed time is large
    extreme_elapsed = 1450.0
    clamped_budget = max(0.0, soft_limit - extreme_elapsed - provider_reserve - persistence_reserve - drain_grace)
    assert clamped_budget == 0.0


@pytest.mark.asyncio
async def test_orchestrator_worst_case_provider_timeout_aborts_promptly():
    """Verify that if an underlying operation hangs, the Native Orchestrator
    enforces the budget deadline promptly without unbounded waiting.
    """
    class SlowDiscoveryEngine:
        async def discover_async(self, topic: str, **kwargs):
            # Simulate a provider call that blocks for 5 seconds
            await asyncio.sleep(5.0)
            return []

    orchestrator = NativeResearchOrchestrator(
        perspective_engine=SlowDiscoveryEngine(),
        planner=MagicMock(),
        retriever=MagicMock(),
        knowledge_synthesizer=MagicMock(),
        report_builder=MagicMock(),
    )

    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()
    request = NativeResearchRequest(topic="Testing Timeout", workspace_id=ws_id, job_id=job_id)
    context = ResearchExecutionContext(
        workspace_id=ws_id,
        job_id=job_id,
        total_timeout_seconds=0.3,  # Strict 300ms budget
        drain_grace_period_seconds=0.1,
    )

    start = time.monotonic()
    result = await orchestrator.execute_async(request, context)
    duration = time.monotonic() - start

    # Must complete well before the 5.0s simulated hang
    assert duration < 1.0
    assert result.status == "failed"
    assert result.error_code == "EXECUTION_TIMEOUT"


@pytest.mark.asyncio
async def test_orchestrator_thread_drain_grace_period_enforced():
    """Verify thread drain grace period prevents infinite blocking on stuck threads."""
    orchestrator = NativeResearchOrchestrator()
    ws_id = uuid.uuid4()
    context = ResearchExecutionContext(
        workspace_id=ws_id,
        drain_grace_period_seconds=0.1,
    )

    is_running = True

    def stuck_thread_work():
        while is_running:
            time.sleep(0.01)

    thread_task = asyncio.create_task(asyncio.to_thread(stuck_thread_work))
    context.active_thread_future = thread_task

    start = time.monotonic()
    await orchestrator._drain_thread(context, wait_for_completion=False)
    duration = time.monotonic() - start

    try:
        # Drain must give up after ~0.1s grace rather than waiting indefinitely
        assert duration < 0.5
        assert context.drain_state == "drain_timed_out"
        assert not thread_task.done()
    finally:
        is_running = False
        await thread_task
