"""Redis-backed, bounded fixed-window protection for expensive API routes."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import time
from typing import Iterable

import redis.asyncio as aioredis
from starlette.responses import JSONResponse

from app.core.config import settings

logger = logging.getLogger("storm_ai.rate_limit")

_INCREMENT_WINDOW = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return count
"""
_redis_client: aioredis.Redis | None = None


def _get_redis_client() -> aioredis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = aioredis.Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=settings.API_RATE_LIMIT_REDIS_TIMEOUT_SECONDS,
            socket_timeout=settings.API_RATE_LIMIT_REDIS_TIMEOUT_SECONDS,
            max_connections=settings.API_RATE_LIMIT_REDIS_POOL_MAX_CONNECTIONS,
        )
    return _redis_client


async def close_rate_limit_redis_client() -> None:
    """Close the bounded Redis pool during FastAPI shutdown."""
    global _redis_client
    if _redis_client is not None:
        client, _redis_client = _redis_client, None
        await client.aclose()


class RedisRateLimitMiddleware:
    """Apply configurable Redis limits without trusting arbitrary forwarded headers."""

    def __init__(self, app, trusted_proxy_cidrs: Iterable[str] = ()) -> None:
        self.app = app
        self.trusted_networks = tuple(ipaddress.ip_network(item, strict=False) for item in trusted_proxy_cidrs)

    def _client_identity(self, scope) -> str:
        peer = (scope.get("client") or ("unknown", 0))[0]
        try:
            peer_ip = ipaddress.ip_address(peer)
        except ValueError:
            return peer
        if not any(peer_ip in network for network in self.trusted_networks):
            return peer_ip.compressed

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1").split(",")
        chain = []
        try:
            chain = [ipaddress.ip_address(value.strip()) for value in forwarded if value.strip()]
        except ValueError:
            return peer_ip.compressed
        if not chain:
            return peer_ip.compressed
        for address in reversed([*chain, peer_ip]):
            if not any(address in network for network in self.trusted_networks):
                return address.compressed
        return chain[0].compressed

    @staticmethod
    def _limit_for(path: str, method: str) -> tuple[str, int] | None:
        normalized = path.lower()
        if normalized in {"/health", "/health/live", "/ready", "/health/ready"}:
            return None
        if "/auth/" in normalized and any(
            segment in normalized for segment in ("/login", "/register", "/refresh", "/google/authorize", "/google/callback")
        ):
            return "auth", settings.API_AUTH_RATE_LIMIT_PER_MINUTE
        if method == "POST" and "/documents" in normalized and normalized.endswith("/documents"):
            return "upload", settings.API_UPLOAD_RATE_LIMIT_PER_MINUTE
        if method == "GET" and "/events" in normalized:
            return "sse", settings.API_SSE_RATE_LIMIT_PER_MINUTE
        if method == "POST" and "/research" in normalized:
            return "research", settings.API_RESEARCH_RATE_LIMIT_PER_MINUTE
        if any(part in normalized for part in ("/artifacts", "/citations", "/report")):
            return "expensive-read", settings.API_RATE_LIMIT_PER_MINUTE
        return None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not settings.API_RATE_LIMIT_ENABLED:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        rule = self._limit_for(path, scope.get("method", "GET").upper())
        if rule is None:
            await self.app(scope, receive, send)
            return

        category, limit = rule
        now = int(time.time())
        window = now // 60
        identity = hashlib.sha256(self._client_identity(scope).encode("utf-8")).hexdigest()
        key = f"axiom:rate:v1:{category}:{identity}:{window}"
        client = _get_redis_client()
        try:
            count = int(await client.eval(_INCREMENT_WINDOW, 1, key, 120))
        except Exception:
            logger.exception("Rate-limit store unavailable for category=%s", category)
            response = JSONResponse(
                status_code=503,
                content={"detail": "Request protection is temporarily unavailable", "code": "RATE_LIMIT_UNAVAILABLE"},
                headers={"Retry-After": "5", "Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return

        if count > limit:
            retry_after = max(1, 60 - (now % 60))
            response = JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please retry later.", "code": "RATE_LIMIT_EXCEEDED"},
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                    "Cache-Control": "no-store",
                },
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
