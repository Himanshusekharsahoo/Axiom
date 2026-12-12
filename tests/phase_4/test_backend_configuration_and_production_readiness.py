"""Backend configuration and production readiness regression tests.

Verifies:
1. mask_url redacts credentials safely across connection URLs.
2. SensitiveDataFilter actively redacts secrets, tokens, passwords, and URLs from logs.
3. Database URL auto-normalizes driver prefix (postgres:// -> postgresql+asyncpg://).
4. Production settings validator catches unsafe development defaults and insecure configurations.
5. Production settings validator succeeds with fully compliant production secrets.
6. Engine diagnostics reports pool configuration and pre_ping status.
7. Liveness (/health, /health/live) and readiness (/ready, /health/ready) endpoints and aliases.
8. Readiness probe timeout resilience protects against hung connections.
9. Readiness probe reports granular component statuses (database, redis).
10. Application lifespan handles resource startup and disposal cleanly.
"""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from app.core.config import Settings, mask_url, settings
from app.core.lifecycle import lifespan
from app.core.logging import SensitiveDataFilter
from app.core.rate_limit import RedisRateLimitMiddleware
from app.core import rate_limit as rate_limit_module
from app.db.session import get_engine, get_engine_diagnostics
from app.main import app


def test_mask_url_redacts_credentials_safely():
    """Verify mask_url safely strips passwords from PostgreSQL, Redis, and broker URLs."""
    assert mask_url(None) is None
    assert mask_url("") == ""
    assert mask_url("sqlite+aiosqlite:///test.db") == "sqlite+aiosqlite:///test.db"

    # PostgreSQL with user and password
    pg_url = "postgresql+asyncpg://myuser:supersecret123@postgres.internal.net:5432/storm_ai"
    masked_pg = mask_url(pg_url)
    assert "supersecret123" not in masked_pg
    assert "myuser:***@postgres.internal.net:5432" in masked_pg

    # Redis with password only
    redis_url = "redis://:redispassword999@redis.cache.internal:6379/0"
    masked_redis = mask_url(redis_url)
    assert "redispassword999" not in masked_redis
    assert ":***@redis.cache.internal:6379" in masked_redis

    # Plain text URL without credentials remains unchanged
    plain_url = "redis://redis.cache.internal:6379/0"
    assert mask_url(plain_url) == plain_url


def test_sensitive_data_filter_redacts_tokens_and_passwords():
    """Verify SensitiveDataFilter sanitizes tokens, passwords, and connection strings."""
    filter_obj = SensitiveDataFilter()

    # Test msg redaction
    record1 = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="test.py",
        lineno=10,
        msg="Connecting to database postgresql+asyncpg://user:secretpass123@localhost:5432/db with password=mypassword",
        args=(),
        exc_info=None,
    )
    filter_obj.filter(record1)
    assert "secretpass123" not in record1.msg
    assert "mypassword" not in record1.msg
    assert "password=[REDACTED]" in record1.msg
    assert "user:***@localhost:5432" in record1.msg

    # Test args redaction (tuple)
    record2 = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="test.py",
        lineno=20,
        msg="User authenticated token: %s",
        args=("token=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secretpayload",),
        exc_info=None,
    )
    filter_obj.filter(record2)
    assert "secretpayload" not in record2.args[0]
    assert "token=[REDACTED]" in record2.args[0]

    # Test args redaction (dict)
    record3 = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="test.py",
        lineno=30,
        msg="Auth payload: %(creds)s",
        args=({"creds": "api_key=sk-live-1234567890abcdef"},),
        exc_info=None,
    )
    filter_obj.filter(record3)
    creds_val = record3.args["creds"] if isinstance(record3.args, dict) else record3.args[0]["creds"]
    assert "sk-live-1234567890abcdef" not in creds_val
    assert "api_key=[REDACTED]" in creds_val


def test_database_url_normalization():
    """Verify assemble_db_connection normalizes postgres:// and postgresql:// without asyncpg."""
    # Test normalization of postgres://
    s1 = Settings(
        DATABASE_URL="postgres://user:pass@host:5432/db",
        ENVIRONMENT="development",
    )
    assert s1.DATABASE_URL == "postgresql+asyncpg://user:pass@host:5432/db"

    # Test normalization of postgresql://
    s2 = Settings(
        DATABASE_URL="postgresql://user:pass@host:5432/db",
        ENVIRONMENT="development",
    )
    assert s2.DATABASE_URL == "postgresql+asyncpg://user:pass@host:5432/db"

    # Test already normalized
    s3 = Settings(
        DATABASE_URL="postgresql+asyncpg://user:pass@host:5432/db",
        ENVIRONMENT="development",
    )
    assert s3.DATABASE_URL == "postgresql+asyncpg://user:pass@host:5432/db"


def test_production_configuration_validation_catches_unsafe_defaults(monkeypatch):
    """Verify Settings rejects unsafe defaults when ENVIRONMENT=production."""
    # The shared application fixture exports an SQLite URL; this test checks
    # production behavior when no database URL was configured at all.
    monkeypatch.delenv("DATABASE_URL", raising=False)

    # 1. Default development credentials in production
    with pytest.raises((ValueError, ValidationError)) as excinfo:
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            POSTGRES_PASSWORD="storm_dev_password_only",
            JWT_SECRET_KEY="dev_insecure_jwt_secret_must_change_in_production_32chars!",
            TOKEN_PAIR_ENCRYPTION_KEY="dev_secret_key_for_successor_tokens_must_be_32_bytes!",
            DEBUG=True,
            STORM_MOCK_ENGINE=False,
        )
    err = str(excinfo.value)
    assert "JWT_SECRET_KEY must be configured" in err
    assert "TOKEN_PAIR_ENCRYPTION_KEY must be configured" in err
    assert "DATABASE_RLS_HMAC_SECRET must be configured" in err
    assert "DEBUG mode must be disabled in production" in err
    assert "DATABASE_URL must be explicitly configured" in err

    # 2. Mock engine explicitly forbidden in production
    with pytest.raises((ValueError, ValidationError)) as excinfo_mock:
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            STORM_MOCK_ENGINE=True,
        )
    assert "STORM_MOCK_ENGINE cannot be enabled in production environment" in str(excinfo_mock.value)


def test_production_configuration_validation_succeeds_with_secure_settings():
    """Verify Settings initializes successfully when valid production configuration is provided."""
    prod_settings = Settings(
        ENVIRONMENT="production",
        DEBUG=False,
        STORM_MOCK_ENGINE=False,
        WORKER_REQUIRE_JOB_CAPABILITY=False,
        POSTGRES_PASSWORD="a_very_strong_unique_production_db_password_123!",
        JWT_SECRET_KEY="super_secure_production_jwt_secret_with_more_than_32_characters!",
        TOKEN_PAIR_ENCRYPTION_KEY="32_byte_production_secret_key__32",
        DATABASE_RLS_HMAC_SECRET="b7e3c1a94d2f608ba1c5e7d93f8042bc6a1de5f79c3082ab4e6f1d93c5a7082e",
        DATABASE_URL="postgresql+asyncpg://storm_app:strong_app_password@postgres:5432/storm_ai",
        REDIS_URL="redis://:N13SyntheticRedisCredential2026@redis:6379/0",
        API_RATE_LIMIT_ENABLED=True,
        BACKEND_CORS_ORIGINS=["https://app.axiom.ai"],
        CORS_ORIGINS=["https://app.axiom.ai"],
        ALLOWED_HOSTS=["app.axiom.ai", "api.axiom.ai"],
    )
    assert prod_settings.is_production is True
    assert prod_settings.DEBUG is False
    assert prod_settings.JWT_SECRET_KEY.startswith("super_secure")


def test_production_configuration_rejects_wildcard_hosts_and_origins():
    with pytest.raises((ValueError, ValidationError), match="ALLOWED_HOSTS"):
        Settings(ENVIRONMENT="production", ALLOWED_HOSTS=["*.axiom.example"])

    with pytest.raises((ValueError, ValidationError), match="CORS_ORIGINS"):
        Settings(
            ENVIRONMENT="production",
            CORS_ORIGINS=["https://*.axiom.example"],
            BACKEND_CORS_ORIGINS=["https://app.axiom.example"],
        )


def test_production_configuration_rejects_template_secrets_and_database_passwords():
    with pytest.raises((ValueError, ValidationError), match="JWT_SECRET_KEY"):
        Settings(ENVIRONMENT="production", JWT_SECRET_KEY="REPLACE_WITH_RANDOM_SECRET_AT_LEAST_32_CHARACTERS")

    with pytest.raises((ValueError, ValidationError), match="DATABASE_URL"):
        Settings(
            ENVIRONMENT="production",
            DATABASE_URL="postgresql+asyncpg://storm_app:REPLACE_WITH_SECRET@postgres:5432/storm_ai",
        )

    with pytest.raises((ValueError, ValidationError), match="REDIS_URL"):
        Settings(
            ENVIRONMENT="production",
            REDIS_URL="redis://:REPLACE_WITH_SECRET@redis:6379/0",
        )


def test_production_worker_uses_dedicated_capability_database_role_without_api_secrets():
    """Secure workers need their own DB capability and do not need API signing keys."""
    worker_settings = Settings(
        ENVIRONMENT="production",
        APP_ENV="production",
        AXIOM_PROCESS_ROLE="worker",
        WORKER_REQUIRE_JOB_CAPABILITY=True,
        WORKER_DATABASE_URL="postgresql+asyncpg://storm_worker:strong_worker_password@postgres:5432/storm_ai",
        REDIS_URL="redis://:N13SyntheticRedisCredential2026@redis:6379/0",
        CELERY_BROKER_URL="redis://:N13SyntheticRedisCredential2026@redis:6379/1",
    )
    assert worker_settings.AXIOM_PROCESS_ROLE == "worker"
    assert worker_settings.DATABASE_RLS_HMAC_SECRET is None
    assert worker_settings.ALLOW_REAL_PROVIDER_EXECUTION is False

    with pytest.raises((ValueError, ValidationError), match="OPENAI_API_KEY is required"):
        Settings(
            ENVIRONMENT="production",
            AXIOM_PROCESS_ROLE="worker",
            WORKER_REQUIRE_JOB_CAPABILITY=True,
            WORKER_DATABASE_URL="postgresql+asyncpg://storm_worker:strong_worker_password@postgres:5432/storm_ai",
            REDIS_URL="redis://:N13SyntheticRedisCredential2026@redis:6379/0",
            CELERY_BROKER_URL="redis://:N13SyntheticRedisCredential2026@redis:6379/1",
            ALLOW_REAL_PROVIDER_EXECUTION=True,
        )


def test_rate_limit_rules_cover_costly_routes_and_exempt_health_checks():
    assert RedisRateLimitMiddleware._limit_for("/health", "GET") is None
    assert RedisRateLimitMiddleware._limit_for("/api/v1/auth/login", "POST")[0] == "auth"
    assert RedisRateLimitMiddleware._limit_for("/api/v1/workspaces/w/research", "POST")[0] == "research"
    assert RedisRateLimitMiddleware._limit_for("/api/v1/workspaces/w/documents", "POST")[0] == "upload"
    assert RedisRateLimitMiddleware._limit_for("/api/v1/workspaces/w/research/j/events", "GET")[0] == "sse"


def test_rate_limit_ignores_forwarded_ip_from_untrusted_peer_and_uses_trusted_chain():
    scope = {
        "client": ("10.0.0.8", 1234),
        "headers": [(b"x-forwarded-for", b"203.0.113.9")],
    }
    untrusted = RedisRateLimitMiddleware(None)
    assert untrusted._client_identity(scope) == "10.0.0.8"

    trusted = RedisRateLimitMiddleware(None, ["10.0.0.0/24"])
    assert trusted._client_identity(scope) == "203.0.113.9"


@pytest.mark.asyncio
async def test_rate_limit_store_failure_returns_retryable_503(monkeypatch):
    class UnavailableRedis:
        async def eval(self, *_args):
            raise ConnectionError("redis unavailable")

    monkeypatch.setattr(rate_limit_module, "_redis_client", UnavailableRedis())
    monkeypatch.setattr(settings, "API_RATE_LIMIT_ENABLED", True)
    messages = []

    async def downstream(_scope, _receive, _send):
        pytest.fail("protected request must not continue without rate-limit storage")

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    middleware = RedisRateLimitMiddleware(downstream)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "client": ("192.0.2.20", 1234),
        "headers": [],
        "scheme": "http",
        "server": ("testserver", 80),
        "query_string": b"",
    }
    await middleware(scope, receive, send)
    start = next(message for message in messages if message["type"] == "http.response.start")
    assert start["status"] == 503
    assert (b"retry-after", b"5") in start["headers"]


def test_engine_diagnostics_and_pool_settings():
    """Verify get_engine_diagnostics returns runtime pool attributes without exposing secrets."""
    diag = get_engine_diagnostics()
    assert "dialect" in diag
    assert "pool_type" in diag
    assert "pre_ping" in diag
    # Ensure no passwords or credentials in diagnostic dictionary
    for k, v in diag.items():
        assert "password" not in str(v).lower()
        assert "secret" not in str(v).lower()


@pytest.mark.asyncio
async def test_liveness_and_readiness_aliases(client: AsyncClient):
    """Verify both standard and aliased health endpoints respond correctly."""
    # Liveness probe and alias
    r1 = await client.get("/health")
    assert r1.status_code == 200
    assert r1.json()["status"] == "ok"

    r2 = await client.get("/health/live")
    assert r2.status_code == 200
    assert r2.json()["status"] == "ok"
    assert r2.json()["version"] == settings.VERSION

    # Readiness probe and alias
    r3 = await client.get("/ready")
    assert r3.status_code == 200
    data3 = r3.json()
    assert data3["status"] == "ready"
    assert "components" in data3
    assert data3["components"]["database"] == "connected"

    r4 = await client.get("/health/ready")
    assert r4.status_code == 200
    assert r4.json()["status"] == "ready"


@pytest.mark.asyncio
async def test_readiness_probe_timeout_resilience(client: AsyncClient):
    """Verify /ready probe enforces timeout and returns 503 rather than hanging on stalled DB."""
    class HangingAsyncConnection:
        async def __aenter__(self):
            await asyncio.sleep(5.0)
            return self

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    class HangingEngine:
        def connect(self):
            return HangingAsyncConnection()

    with patch("app.main.get_engine", return_value=HangingEngine()):
        # Probe should abort within 3.0s timeout and return 503
        response = await client.get("/ready")
        assert response.status_code == 503
        data = response.json()
        assert data["status"] == "not_ready"
        assert "connectivity check failed" in data["error"].lower()
        assert data["components"]["database"] == "disconnected"


@pytest.mark.asyncio
async def test_readiness_probe_redis_component_tracking(client: AsyncClient):
    """Verify /ready tracks both database and redis component states."""
    response = await client.get("/ready")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert "components" in data
    assert "database" in data["components"]
    assert "redis" in data["components"]


@pytest.mark.asyncio
async def test_lifespan_startup_and_clean_shutdown():
    """Verify FastAPI lifespan starts up and shuts down cleanly."""
    async with lifespan(app):
        # Database engine initialized
        engine = get_engine()
        assert engine is not None


def test_production_admission_limits_cannot_exceed_worker_capacity():
    with pytest.raises((ValueError, ValidationError), match="RESEARCH_MAX_EXECUTING_GLOBAL"):
        Settings(
            ENVIRONMENT="production",
            DEBUG=False,
            STORM_MOCK_ENGINE=False,
            POSTGRES_PASSWORD="a_very_strong_unique_production_db_password_123!",
            JWT_SECRET_KEY="super_secure_production_jwt_secret_with_more_than_32_characters!",
            TOKEN_PAIR_ENCRYPTION_KEY="32_byte_production_secret_key__32",
            DATABASE_RLS_HMAC_SECRET="abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
            DATABASE_URL="postgresql+asyncpg://storm_app:strong_app_password@postgres:5432/storm_ai",
            REDIS_URL="redis://redis:6379/0",
            API_RATE_LIMIT_ENABLED=True,
            BACKEND_CORS_ORIGINS=["https://app.axiom.ai"],
            CORS_ORIGINS=["https://app.axiom.ai"],
            ALLOWED_HOSTS=["app.axiom.ai"],
            RESEARCH_MAX_EXECUTING_GLOBAL=3,
            WORKER_CONCURRENCY=2,
        )


def test_storage_readiness_requires_role_paths_and_capacity(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from app.core import storage_readiness

    documents = tmp_path / "documents"
    artifacts = tmp_path / "artifacts"
    jobs = tmp_path / "jobs"
    for path in (documents, artifacts, jobs):
        path.mkdir()
    monkeypatch.setattr(settings, "AXIOM_PROCESS_ROLE", "worker")
    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_DIR", str(documents))
    monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(artifacts))
    monkeypatch.setattr(settings, "RESEARCH_WORKING_DIR", str(jobs))
    monkeypatch.setattr(settings, "STORAGE_MIN_FREE_BYTES", 1)
    assert storage_readiness.check_storage_readiness() == {
        "documents": "ready",
        "artifacts": "ready",
        "jobs": "ready",
        "temporary": "ready",
    }

    monkeypatch.setattr(storage_readiness.shutil, "disk_usage", lambda _path: SimpleNamespace(free=0))
    assert storage_readiness.check_storage_readiness()["artifacts"] == "insufficient_capacity"
    monkeypatch.setattr(storage_readiness.shutil, "disk_usage", lambda _path: SimpleNamespace(free=1024))
    monkeypatch.setattr(settings, "ARTIFACT_STORAGE_DIR", str(tmp_path / "missing-artifacts"))
    assert storage_readiness.check_storage_readiness()["artifacts"] == "unavailable"


@pytest.mark.asyncio
async def test_dispatcher_health_requires_recent_heartbeat_and_redis(monkeypatch):
    from app.services import outbox_dispatcher

    class HealthyRedis:
        async def ping(self):
            return True

        async def get(self, _key):
            return "1790000000"

        async def ttl(self, _key):
            return 20

        async def aclose(self):
            return None

    client = HealthyRedis()
    monkeypatch.setattr(outbox_dispatcher.aioredis.Redis, "from_url", lambda *args, **kwargs: client)
    monkeypatch.setattr(settings, "DISPATCHER_HEARTBEAT_TTL_SECONDS", 45)
    assert await outbox_dispatcher.dispatcher_healthcheck() is True

    async def no_heartbeat(_key):
        return None

    monkeypatch.setattr(client, "get", no_heartbeat)
    assert await outbox_dispatcher.dispatcher_healthcheck() is False

    async def unavailable():
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr(client, "ping", unavailable)
    assert await outbox_dispatcher.dispatcher_healthcheck() is False
