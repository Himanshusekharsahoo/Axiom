"""
STORM AI — Unit and Integration Tests for Real External Providers (OpenAI & Tavily).

Verifies:
1. Provider configuration loading and secret isolation.
2. TavilySearchProvider initialization, sanitization, output normalization, and live retrieval.
3. OpenAIProvider initialization, sanitization, Storm LM configuration, and exception mapping.
4. Live OpenAI authentication validation and graceful upstream quota exhaustion handling.
5. Adapter factory selection logic (Deterministic test engine vs Real StormEngineAdapter).
6. Worker error sanitization protecting credentials and file paths.
"""

import os
from contextlib import nullcontext
import gzip
import httpx
import json
from unittest.mock import MagicMock, patch
import pytest
import openai
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.exceptions import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    SecurityError,
)
from app.services.providers.openai_provider import OpenAIProvider, sanitize_text as sanitize_openai_key
from app.services.providers.tavily_provider import TavilySearchProvider, sanitize_text as sanitize_tavily_key
from app.worker.tasks import get_engine_adapter, sanitize_error_message
from app.engine.contracts import EngineExecutionError


class TestProviderConfiguration:
    """Verify provider settings in app/core/config.py."""

    def test_settings_has_provider_fields(self):
        """Settings schema must declare OpenAI and Tavily parameters with safe defaults."""
        assert hasattr(settings, "OPENAI_API_KEY")
        assert hasattr(settings, "OPENAI_MODEL")
        assert hasattr(settings, "OPENAI_TEMPERATURE")
        assert hasattr(settings, "OPENAI_REQUEST_TIMEOUT")
        assert hasattr(settings, "TAVILY_API_KEY")
        assert hasattr(settings, "TAVILY_SEARCH_DEPTH")
        assert hasattr(settings, "TAVILY_MAX_RESULTS")
        assert hasattr(settings, "TAVILY_TIMEOUT")

    def test_settings_load_defaults(self):
        """Test default values for models, timeouts, and search parameters."""
        s = Settings(
            ENVIRONMENT="testing",
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            JWT_SECRET_KEY="x" * 32,
            TOKEN_PAIR_ENCRYPTION_KEY="y" * 32,
            OPENAI_API_KEY="sk-test-key-1234567890abcdef",
            TAVILY_API_KEY="tvly-test-key-1234567890abcdef",
        )
        assert s.OPENAI_MODEL == "gpt-4o-mini"
        assert s.OPENAI_TEMPERATURE == 0.7
        assert s.OPENAI_REQUEST_TIMEOUT == 60.0
        assert s.TAVILY_SEARCH_DEPTH == "basic"
        assert s.TAVILY_MAX_RESULTS == 5
        assert s.TAVILY_TIMEOUT == 30.0


class TestTavilyProvider:
    """Unit and integration tests for TavilySearchProvider."""

    def test_initialization_without_key_raises_on_search(self, monkeypatch):
        """Provider initialized without an API key must raise ProviderConfigurationError when searching."""
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        monkeypatch.setattr(settings, "TAVILY_API_KEY", None)
        provider = TavilySearchProvider(api_key="")
        assert not provider.is_configured
        with pytest.raises(ProviderConfigurationError) as exc_info:
            provider.search("test query")
        assert "Tavily Search API key is not configured" in str(exc_info.value)

    def test_sanitize_tavily_key(self):
        """Tavily API keys must be completely scrubbed from strings."""
        raw = "Error communicating with api using tvly-abcdef1234567890abcdef"
        sanitized = sanitize_tavily_key(raw)
        assert "tvly-abcdef" not in sanitized
        assert "[REDACTED_TAVILY_KEY]" in sanitized

    def test_normalize_search_results(self):
        """Tavily raw search responses must normalize to canonical source schema."""
        provider = TavilySearchProvider(api_key="tvly-dummy-test-key-12345")
        raw_response = {
            "query": "artificial intelligence",
            "results": [
                {
                    "title": "AI Overview",
                    "url": "https://example.com/ai",
                    "content": "Detailed overview snippet of AI.",
                    "raw_content": "Provider-extracted AI source text with additional detail.",
                    "score": 0.95,
                    "published_date": "2026-01-01",
                },
                {
                    "title": "Machine Learning",
                    "url": "https://example.com/ml",
                    "content": "ML is a subset of AI.",
                    "score": 0.88,
                },
            ],
        }

        mock_resp = httpx.Response(
            200,
            json=raw_response,
            request=httpx.Request("POST", "https://api.tavily.com/search"),
        )

        with patch("httpx.Client.stream", return_value=nullcontext(mock_resp)):
            results = provider.search("artificial intelligence")
            assert len(results) == 2
            first = results[0]
            assert first["title"] == "AI Overview"
            assert first["url"] == "https://example.com/ai"
            assert "Detailed overview" in first["description"]
            assert first["snippets"] == ["Detailed overview snippet of AI."]
            assert first["raw_content"] == "Provider-extracted AI source text with additional detail."
            assert first["raw_content_available"] is True
            assert first["raw_content_truncated"] is False
            assert first["score"] == 0.95
            assert first["published_date"] == "2026-01-01"

    def test_normalize_raw_content_is_bounded_and_keeps_excerpt_separate(self):
        provider = TavilySearchProvider(api_key="tvly-dummy-test-key-12345")
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "results": [{
                "title": "Long source",
                "url": "https://example.com/long",
                "content": "A short search excerpt.",
                "raw_content": "x" * 45_000,
                "score": 0.7,
            }]
        }

        normalized = provider._parse_and_normalize_response(response, "long source")

        assert len(normalized[0]["raw_content"]) == 40_000
        assert normalized[0]["raw_content_truncated"] is True
        assert normalized[0]["snippets"] == ["A short search excerpt."]

    def test_oversized_response_is_rejected_before_json_parsing(self):
        provider = TavilySearchProvider(api_key="tvly-dummy-test-key-12345")
        response = MagicMock()
        response.status_code = 200
        response.headers = {}
        response.content = b"x" * 2_000_001
        response.json.side_effect = AssertionError("oversized response must not be parsed")

        with pytest.raises(ProviderError, match="processing limit"):
            provider._parse_and_normalize_response(response, "bounded response")

    def test_stream_reader_bounds_decompressed_response_bytes(self):
        provider = TavilySearchProvider(api_key="tvly-dummy-test-key-12345")
        response = httpx.Response(
            200,
            headers={"content-encoding": "gzip"},
            content=gzip.compress(b"x" * 2_000_001),
            request=httpx.Request("POST", "https://api.tavily.com/search"),
        )
        with pytest.raises(ProviderError, match="processing limit"):
            provider._read_bounded_response(response)

    @pytest.mark.asyncio
    async def test_async_stream_reader_bounds_decompressed_response_bytes(self):
        provider = TavilySearchProvider(api_key="tvly-dummy-test-key-12345")

        class CompressedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield gzip.compress(b"x" * 2_000_001)

            async def aclose(self):
                return None

        response = httpx.Response(
            200,
            headers={"content-encoding": "gzip"},
            stream=CompressedStream(),
            request=httpx.Request("POST", "https://api.tavily.com/search"),
        )
        with pytest.raises(ProviderError, match="processing limit"):
            await provider._read_bounded_response_async(response)

    def test_live_tavily_search_retrieval(self):
        """Integration test: verify real HTTP search retrieval against Tavily API if key is present."""
        if not settings.TAVILY_API_KEY:
            pytest.skip("TAVILY_API_KEY not configured; skipping live web retrieval test.")

        provider = TavilySearchProvider(api_key=settings.TAVILY_API_KEY)
        assert provider.is_configured

        results = provider.search("Quantum Computing algorithms", max_results=3)
        assert isinstance(results, list)
        assert len(results) >= 1

        first = results[0]
        assert "url" in first and first["url"].startswith("http")
        assert "title" in first and len(first["title"]) > 0
        assert "snippets" in first and len(first["snippets"]) > 0
        assert "score" in first


class TestOpenAIProvider:
    """Unit and integration tests for OpenAIProvider."""

    def test_initialization_without_key_raises_on_generation(self, monkeypatch):
        """Provider initialized without an API key must raise ProviderConfigurationError when generating text."""
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setattr(settings, "OPENAI_API_KEY", None)
        provider = OpenAIProvider(api_key="")
        assert not provider.is_configured
        with pytest.raises(ProviderConfigurationError) as exc_info:
            provider.generate_text("Hello world")
        assert "OpenAI API key is not configured" in str(exc_info.value)

    def test_sanitize_openai_key(self):
        """OpenAI API keys must be completely scrubbed from strings."""
        raw = "Auth failed with key sk-proj-1234567890abcdef12345678"
        sanitized = sanitize_openai_key(raw)
        assert "sk-proj-12345" not in sanitized
        assert "[REDACTED_OPENAI_KEY]" in sanitized

    def test_openai_exception_mapping(self):
        """OpenAI SDK exceptions must map to domain ProviderError subclasses."""
        provider = OpenAIProvider(api_key="sk-test-key-12345")

        # 1. RateLimitError with insufficient_quota
        mock_resp = MagicMock()
        mock_resp.status_code = 429
        mock_resp.headers = {}
        rate_limit_err = openai.RateLimitError(
            message="You have no credits remaining. Add credits to continue.",
            response=mock_resp,
            body={"error": {"code": "credit_balance_exhausted", "type": "insufficient_quota"}},
        )
        with pytest.raises(ProviderQuotaError) as exc_info:
            provider._handle_openai_exception(rate_limit_err)
        assert "quota exceeded" in str(exc_info.value)
        assert "sk-" not in str(exc_info.value)

        # 2. AuthenticationError
        mock_resp.status_code = 401
        auth_err = openai.AuthenticationError(
            message="Incorrect API key provided: sk-secret-key-12345",
            response=mock_resp,
            body={"error": {"code": "invalid_api_key"}},
        )
        with pytest.raises(ProviderAuthenticationError) as exc_info:
            provider._handle_openai_exception(auth_err)
        assert "sk-secret-key" not in str(exc_info.value)

        # 3. APITimeoutError
        timeout_err = openai.APITimeoutError(request=MagicMock())
        with pytest.raises(ProviderTimeoutError):
            provider._handle_openai_exception(timeout_err)

        # 4. APIConnectionError
        conn_err = openai.APIConnectionError(request=MagicMock())
        with pytest.raises(ProviderConnectionError):
            provider._handle_openai_exception(conn_err)

    def test_live_openai_authentication_and_quota_exhaustion_detection(self):
        """Integration test: verify real OpenAI API call captures upstream quota exhaustion correctly."""
        if not settings.OPENAI_API_KEY:
            pytest.skip("OPENAI_API_KEY not configured; skipping live OpenAI test.")

        provider = OpenAIProvider(api_key=settings.OPENAI_API_KEY, model=settings.OPENAI_MODEL)
        assert provider.is_configured

        # Credentials authenticate with models.list()
        auth_ok = provider.validate_credentials()
        assert auth_ok.get("valid") is True

        # Attempting generation triggers ProviderQuotaError (or succeeds if account has active credits)
        try:
            res = provider.generate_text("Say 'ping'")
            assert isinstance(res, str)
        except ProviderQuotaError as qe:
            # Verified upstream quota exhaustion
            err_msg = str(qe)
            assert "credit balance exhausted" in err_msg or "quota exceeded" in err_msg
            assert "sk-" not in err_msg


class TestEngineSelectionFactory:
    """Verify legacy get_engine_adapter factory raises EngineExecutionError on invocation."""

    def test_legacy_factory_retired(self):
        """Calling get_engine_adapter raises EngineExecutionError."""
        with pytest.raises(EngineExecutionError) as exc_info:
            get_engine_adapter()
        assert "retired" in str(exc_info.value)


class TestErrorMessageSanitization:
    """Verify sanitize_error_message removes sensitive keys, file paths, and translates errors."""

    def test_sanitizes_openai_keys(self):
        raw = "OpenAI failed on sk-abcdef1234567890abcdef12345 during execution"
        sanitized = sanitize_error_message(raw)
        assert "sk-abcdef" not in sanitized
        assert "[REDACTED_API_KEY]" in sanitized

    def test_sanitizes_tavily_keys(self):
        raw = "Tavily failed with tvly-testkey1234567890abc on search"
        sanitized = sanitize_error_message(raw)
        assert "tvly-testkey" not in sanitized
        assert "[REDACTED_TAVILY_KEY]" in sanitized

    def test_sanitizes_system_paths(self):
        raw = "File error at C:\\Users\\HP\\Desktop\\Project-F.R\\storm-ai-dev\\app\\worker\\tasks.py:42"
        sanitized = sanitize_error_message(raw)
        assert "C:\\Users" not in sanitized
        assert "[SYSTEM_PATH]" in sanitized

    def test_translates_quota_exhaustion(self):
        raw = "Error code: 429 - {'error': {'message': 'insufficient_quota', 'code': 'credit_balance_exhausted'}}"
        sanitized = sanitize_error_message(raw)
        assert "OpenAI API quota exceeded" in sanitized
        assert "Add credits to your OpenAI organization account" in sanitized
