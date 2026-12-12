"""Storm AI Tavily Web Search Provider Integration.

Provides production-grade Tavily search integration with configurable search depth,
result limits, connection timeouts, source normalization into the STORM Information schema,
and secret masking.
"""

import logging
import os
import re
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.core.exceptions import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)

logger = logging.getLogger("storm_ai.providers.tavily")

_TAVILY_KEY_PATTERN = re.compile(r"tvly-[a-zA-Z0-9_-]{15,}")
_MAX_RAW_CONTENT_CHARS_PER_RESULT = 40_000
_MAX_RAW_CONTENT_CHARS_PER_RESPONSE = 200_000
_MAX_NORMALIZED_RESULTS = 15
_MAX_DESCRIPTION_CHARS = 2_000
_MAX_RESPONSE_BODY_BYTES = 2_000_000


def sanitize_text(text: str) -> str:
    """Mask potential Tavily API keys to prevent accidental leakage in logs."""
    if not text:
        return ""
    return _TAVILY_KEY_PATTERN.sub("[REDACTED_TAVILY_KEY]", str(text))


class TavilySearchProvider:
    """Production Tavily Web Search Provider."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        search_depth: Optional[str] = None,
        max_results: Optional[int] = None,
        timeout: Optional[float] = None,
        allow_live_execution: Optional[bool] = None,
    ):
        raw_key = api_key or settings.TAVILY_API_KEY or os.getenv("TAVILY_API_KEY")
        self._api_key = raw_key.strip() if raw_key else None
        self.search_depth = search_depth or settings.TAVILY_SEARCH_DEPTH or "basic"
        self.max_results = max_results or settings.TAVILY_MAX_RESULTS or 5
        self.timeout = timeout if timeout is not None else settings.TAVILY_TIMEOUT
        self.allow_live_execution = (
            bool(settings.ALLOW_REAL_PROVIDER_EXECUTION)
            if allow_live_execution is None
            else bool(allow_live_execution)
        )

    def __repr__(self) -> str:
        masked = f"...{self._api_key[-4:]}" if self._api_key and len(self._api_key) > 4 else "NOT_SET"
        return f"<TavilySearchProvider key={masked!r} depth={self.search_depth!r} max_results={self.max_results}>"

    @property
    def is_configured(self) -> bool:
        """Check whether an API key has been supplied."""
        return bool(self._api_key)

    def _require_configured(self) -> None:
        if not self.is_configured:
            raise ProviderConfigurationError(
                "Tavily Search API key is not configured. Please set TAVILY_API_KEY in the environment."
            )
        if settings.STORM_MOCK_ENGINE or not self.allow_live_execution:
            raise ProviderConfigurationError("Real provider execution is not authorized for this process.")

    def validate_credentials(self) -> Dict[str, Any]:
        """Validate Tavily API key credentials with a lightweight 1-result query.

        Returns:
            Dict containing validation status and response latency.
        Raises:
            ProviderAuthenticationError, ProviderRateLimitError, ProviderTimeoutError, etc.
        """
        self._require_configured()
        try:
            results = self.search("test connectivity", max_results=1, search_depth="basic")
            logger.info("Tavily credentials validated successfully. Received %d result.", len(results))
            return {
                "valid": True,
                "configured_depth": self.search_depth,
                "max_results": self.max_results,
                "connectivity_verified": True,
            }
        except Exception as exc:
            self._handle_tavily_exception(exc)

    def search(
        self,
        query: str,
        max_results: Optional[int] = None,
        search_depth: Optional[str] = None,
        include_raw_content: bool = False,
    ) -> List[Dict[str, Any]]:
        """Search Tavily synchronously and return normalized source dictionaries.

        Normalizes to the standard schema:
            url: str
            title: str
            description: str
            snippets: List[str]
            score: Optional[float]
            published_date: Optional[str]
        """
        self._require_configured()
        query = query.strip()
        if not query:
            return []

        limit = max_results or self.max_results
        depth = search_depth or self.search_depth

        payload = {
            "api_key": self._api_key,
            "query": query,
            "max_results": limit,
            "search_depth": depth,
            "include_raw_content": include_raw_content,
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                with client.stream("POST", "https://api.tavily.com/search", json=payload) as streamed:
                    response = self._read_bounded_response(streamed)
                return self._parse_and_normalize_response(response, query)
        except Exception as exc:
            self._handle_tavily_exception(exc)

    async def search_async(
        self,
        query: str,
        max_results: Optional[int] = None,
        search_depth: Optional[str] = None,
        include_raw_content: bool = False,
    ) -> List[Dict[str, Any]]:
        """Search Tavily asynchronously and return normalized source dictionaries."""
        self._require_configured()
        query = query.strip()
        if not query:
            return []

        limit = max_results or self.max_results
        depth = search_depth or self.search_depth

        payload = {
            "api_key": self._api_key,
            "query": query,
            "max_results": limit,
            "search_depth": depth,
            "include_raw_content": include_raw_content,
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                async with client.stream("POST", "https://api.tavily.com/search", json=payload) as streamed:
                    response = await self._read_bounded_response_async(streamed)
                return self._parse_and_normalize_response(response, query)
        except Exception as exc:
            self._handle_tavily_exception(exc)

    @staticmethod
    def _read_bounded_response(response: httpx.Response) -> httpx.Response:
        """Read a response with a decompressed byte limit while the stream is open."""
        limit = _MAX_RESPONSE_BODY_BYTES if response.status_code == 200 else 8_192
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit and response.status_code == 200:
            raise ProviderError("Tavily search response exceeded the configured processing limit.")
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=64 * 1024):
            remaining = limit - len(body)
            if len(chunk) > remaining:
                if response.status_code == 200:
                    raise ProviderError("Tavily search response exceeded the configured processing limit.")
                body.extend(chunk[:remaining])
                break
            body.extend(chunk)
        return httpx.Response(
            status_code=response.status_code,
            headers={
                key: value for key, value in response.headers.items()
                if key.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
            },
            content=bytes(body),
            request=response.request,
        )

    @staticmethod
    async def _read_bounded_response_async(response: httpx.Response) -> httpx.Response:
        """Asynchronously read a decompressed response with a strict body limit."""
        limit = _MAX_RESPONSE_BODY_BYTES if response.status_code == 200 else 8_192
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit and response.status_code == 200:
            raise ProviderError("Tavily search response exceeded the configured processing limit.")
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
            remaining = limit - len(body)
            if len(chunk) > remaining:
                if response.status_code == 200:
                    raise ProviderError("Tavily search response exceeded the configured processing limit.")
                body.extend(chunk[:remaining])
                break
            body.extend(chunk)
        return httpx.Response(
            status_code=response.status_code,
            headers={
                key: value for key, value in response.headers.items()
                if key.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
            },
            content=bytes(body),
            request=response.request,
        )

    def _parse_and_normalize_response(self, response: httpx.Response, query: str) -> List[Dict[str, Any]]:
        """Parse HTTP response from Tavily API and normalize into canonical source format."""
        content_length = response.headers.get("content-length") if hasattr(response, "headers") else None
        if content_length and content_length.isdigit() and int(content_length) > _MAX_RESPONSE_BODY_BYTES:
            raise ProviderError("Tavily search response exceeded the configured processing limit.")

        if response.status_code == 401 or response.status_code == 403:
            raise ProviderAuthenticationError(
                f"Tavily authentication failed (HTTP {response.status_code}): Invalid or inactive API key."
            )
        elif response.status_code == 429:
            raise ProviderRateLimitError(
                f"Tavily rate limit or quota exceeded (HTTP 429): {response.text}."
            )
        elif response.status_code >= 500:
            raise ProviderError(
                f"Tavily server error (HTTP {response.status_code}): {response.text}."
            )
        elif response.status_code != 200:
            raise ProviderError(
                f"Tavily search request failed (HTTP {response.status_code}): {response.text}."
            )

        response_body = getattr(response, "content", None)
        if isinstance(response_body, bytes) and len(response_body) > _MAX_RESPONSE_BODY_BYTES:
            raise ProviderError("Tavily search response exceeded the configured processing limit.")

        data = response.json()
        raw_results = data.get("results", []) if isinstance(data, dict) else []
        if not isinstance(raw_results, list):
            raw_results = []
        normalized: List[Dict[str, Any]] = []
        retained_raw_chars = 0

        for item in raw_results[:_MAX_NORMALIZED_RESULTS]:
            if not isinstance(item, dict):
                continue

            raw_url = item.get("url")
            if not raw_url or not isinstance(raw_url, str):
                continue

            # Validate URL structure
            parsed = urlparse(raw_url.strip())
            if not parsed.scheme or not parsed.netloc:
                continue

            url = raw_url.strip()
            title = (item.get("title") or "Untitled Document").strip()
            original_content = item.get("content") or ""
            original_content = original_content.strip() if isinstance(original_content, str) else ""
            content = original_content[:_MAX_DESCRIPTION_CHARS]
            provider_raw = item.get("raw_content")
            provider_raw = provider_raw.strip() if isinstance(provider_raw, str) else ""
            raw_limit = min(
                _MAX_RAW_CONTENT_CHARS_PER_RESULT,
                max(0, _MAX_RAW_CONTENT_CHARS_PER_RESPONSE - retained_raw_chars),
            )
            raw_content = provider_raw[:raw_limit]
            raw_content_truncated = len(provider_raw) > len(raw_content)
            retained_raw_chars += len(raw_content)

            snippets: List[str] = []
            if content:
                snippets.append(content)

            normalized.append(
                {
                    "url": url,
                    "title": title,
                    "description": content,
                    "snippets": snippets,
                    "raw_content": raw_content or None,
                    "raw_content_available": bool(provider_raw),
                    "raw_content_truncated": raw_content_truncated,
                    "description_truncated": len(original_content) > len(content),
                    "score": item.get("score"),
                    "published_date": self._normalize_publication_date(item.get("published_date")),
                    "query": query,
                }
            )

        logger.info("Tavily search completed; normalized_sources=%d", len(normalized))
        return normalized

    @staticmethod
    def _normalize_publication_date(value: Any) -> Optional[str]:
        """Keep valid provider-supplied dates; never infer a publication date."""
        if not isinstance(value, str) or not value.strip():
            return None
        raw = value.strip()
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
            except ValueError:
                return None

    def _handle_tavily_exception(self, exc: Exception) -> None:
        """Map raw exceptions to sanitized domain exceptions."""
        if isinstance(exc, (ProviderAuthenticationError, ProviderRateLimitError, ProviderError)):
            raise exc

        raw_msg = sanitize_text(str(exc))
        if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
            logger.error("Tavily search timed out after %0.1fs: %s", self.timeout, raw_msg)
            raise ProviderTimeoutError(f"Tavily search request timed out after {self.timeout}s: {raw_msg}") from exc

        if isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
            logger.error("Tavily network connection failure: %s", raw_msg)
            raise ProviderConnectionError(f"Could not connect to Tavily search service: {raw_msg}") from exc

        logger.error("Unexpected Tavily search error: %s", raw_msg)
        raise ProviderError(f"Tavily search execution error: {raw_msg}") from exc
