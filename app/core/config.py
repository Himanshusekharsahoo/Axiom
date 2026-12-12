"""Storm AI Configuration Module.

Centralized configuration using Pydantic Settings v2.
Reads from environment variables and optional .env file.
"""

import re
import os
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlsplit, urlunsplit
from pydantic import AnyHttpUrl, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


def mask_url(url: Optional[str]) -> Optional[str]:
    """Mask credentials in database, redis, or broker URLs for safe logging/diagnostics."""
    if not url or not isinstance(url, str):
        return url
    try:
        parts = urlsplit(url)
        if parts.password:
            user = parts.username or ""
            netloc = f"{user}:***@{parts.hostname or ''}"
            if parts.port:
                netloc += f":{parts.port}"
            return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        elif parts.netloc and "@" in parts.netloc:
            pre, host = parts.netloc.split("@", 1)
            return urlunsplit((parts.scheme, f":***@{host}", parts.path, parts.query, parts.fragment))
        return url
    except Exception:
        return re.sub(r"://([^:@\s]+):([^@\s]+)@", r"://\1:***@", url)


def _url_matches(url: Optional[str], schemes: set[str]) -> bool:
    if not url:
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme in schemes and bool(parts.hostname)
    except ValueError:
        return False


def _has_production_url_password(url: Optional[str]) -> bool:
    if not url:
        return False
    try:
        password = urlsplit(url).password
    except ValueError:
        return False
    if not password:
        return False
    normalized = password.strip().lower()
    return not any(marker in normalized for marker in ("replace_with", "placeholder", "changeme", "dev_", "test_"))


def _is_placeholder_secret(value: Optional[str]) -> bool:
    normalized = (value or "").strip().lower()
    return not normalized or any(marker in normalized for marker in ("replace_with", "placeholder", "changeme"))


def _is_https_origin(origin: str) -> bool:
    try:
        parts = urlsplit(origin)
        return (
            parts.scheme == "https"
            and bool(parts.hostname)
            and "*" not in parts.netloc
            and parts.username is None
            and parts.password is None
            and not parts.path
            and not parts.query
            and not parts.fragment
        )
    except ValueError:
        return False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(Path(__file__).resolve().parent.parent.parent / ".env"), ".env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        """Do not load the shared application .env in capability-only processes."""
        secure_worker_mode = os.getenv("WORKER_REQUIRE_JOB_CAPABILITY", "").strip().lower()
        if secure_worker_mode in {"1", "true", "yes"}:
            return init_settings, env_settings, file_secret_settings
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    # General
    PROJECT_NAME: str = "AXIOM Platform"
    APP_NAME: str = "AXIOM Platform"
    VERSION: str = "0.3.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = Field(default="development", description="development, testing, production")
    APP_ENV: str = "development"
    AXIOM_PROCESS_ROLE: str = Field(default="api", description="api, worker, dispatcher, or migration")
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"

    # CORS
    BACKEND_CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8000",
    ]
    CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8000",
    ]
    ALLOWED_HOSTS: List[str] = ["*"]

    # Database
    POSTGRES_SERVER: str = Field(default="localhost", alias="POSTGRES_HOST")
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "storm_app"
    POSTGRES_PASSWORD: str = "storm_dev_password_only"
    POSTGRES_DB: str = "storm_ai"
    DATABASE_URL: Optional[str] = None
    MIGRATION_DATABASE_URL: Optional[str] = None

    # Application DB role (non-superuser for RLS enforcement)
    APP_DB_USER: str = "storm_app"
    APP_DB_PASSWORD: str = "storm_dev_password_only"
    DISPATCHER_DB_USER: str = "storm_dispatcher"
    DISPATCHER_DB_PASSWORD: Optional[str] = None
    DISPATCHER_DATABASE_URL: Optional[str] = None

    # Application DB role (non-superuser for RLS enforcement)
    WORKER_DB_USER: str = "storm_worker"
    WORKER_DB_PASSWORD: Optional[str] = None
    WORKER_DATABASE_URL: Optional[str] = None
    WORKER_REQUIRE_JOB_CAPABILITY: bool = False
    WORKER_ALLOW_LEGACY_WORKSPACE_AUTH: bool = False
    NATIVE_CHECKPOINT_INTEGRATION_ENABLED: bool = False
    NATIVE_CHECKPOINT_RUNTIME_READY: bool = False

    # Connection pool settings
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_ECHO: bool = False

    # Production ingress protection. The limiter is disabled for local development
    # unless explicitly enabled; production validation requires it to be enabled.
    API_RATE_LIMIT_ENABLED: bool = False
    API_RATE_LIMIT_PER_MINUTE: int = 120
    API_AUTH_RATE_LIMIT_PER_MINUTE: int = 10
    API_RESEARCH_RATE_LIMIT_PER_MINUTE: int = 5
    API_UPLOAD_RATE_LIMIT_PER_MINUTE: int = 10
    API_SSE_RATE_LIMIT_PER_MINUTE: int = 30
    API_RATE_LIMIT_REDIS_TIMEOUT_SECONDS: float = 1.0
    API_RATE_LIMIT_REDIS_POOL_MAX_CONNECTIONS: int = 20
    TRUSTED_PROXY_CIDRS: List[str] = []

    # Durable PostgreSQL admission limits. PostgreSQL remains authoritative.
    RESEARCH_MAX_EXECUTING_PER_USER: int = 1
    RESEARCH_MAX_QUEUED_PER_USER: int = 3
    RESEARCH_MAX_QUEUED_GLOBAL: int = 20
    RESEARCH_MAX_EXECUTING_GLOBAL: int = 2
    RESEARCH_EXECUTION_ADMISSION_RETRY_SECONDS: int = 15
    WORKER_CONCURRENCY: int = 2

    DISPATCHER_HEARTBEAT_INTERVAL_SECONDS: int = 10
    DISPATCHER_HEARTBEAT_TTL_SECONDS: int = 45
    STORAGE_MIN_FREE_BYTES: int = 1_073_741_824
    STORAGE_READINESS_TIMEOUT_SECONDS: float = 2.0

    @property
    def is_production(self) -> bool:
        env = (self.ENVIRONMENT or "").strip().lower()
        app_env = (self.APP_ENV or "").strip().lower()
        return env in ("production", "prod") or app_env in ("production", "prod")

    @field_validator("DATABASE_URL", mode="before")
    def assemble_db_connection(cls, v: Optional[str], info) -> str:
        if isinstance(v, str) and v.strip():
            url = v.strip()
            if url.startswith("postgres://"):
                url = "postgresql+asyncpg://" + url[len("postgres://"):]
            elif url.startswith("postgresql://") and "+asyncpg" not in url:
                url = "postgresql+asyncpg://" + url[len("postgresql://"):]
            return url
        data = info.data
        user = data.get("POSTGRES_USER", "storm_app")
        pwd = data.get("POSTGRES_PASSWORD", "storm_dev_password_only")
        server = data.get("POSTGRES_SERVER", "localhost")
        port = data.get("POSTGRES_PORT", 5432)
        db = data.get("POSTGRES_DB", "storm_ai")
        return f"postgresql+asyncpg://{user}:{pwd}@{server}:{port}/{db}"

    @field_validator("DISPATCHER_DATABASE_URL", mode="before")
    def assemble_dispatcher_db_connection(cls, v: Optional[str], info) -> str:
        if isinstance(v, str) and v.strip():
            url = v.strip()
            if url.startswith("postgres://"):
                url = "postgresql+asyncpg://" + url[len("postgres://"):]
            elif url.startswith("postgresql://") and "+asyncpg" not in url:
                url = "postgresql+asyncpg://" + url[len("postgresql://"):]
            return url
        data = info.data
        password = data.get("DISPATCHER_DB_PASSWORD")
        if not password:
            return None
        return (
            f"postgresql+asyncpg://{data.get('DISPATCHER_DB_USER', 'storm_dispatcher')}:{password}"
            f"@{data.get('POSTGRES_SERVER', 'localhost')}:{data.get('POSTGRES_PORT', 5432)}/{data.get('POSTGRES_DB', 'storm_ai')}"
        )

    @field_validator("WORKER_DATABASE_URL", mode="before")
    def assemble_worker_db_connection(cls, v: Optional[str], info) -> str:
        if isinstance(v, str) and v.strip():
            url = v.strip()
            if url.startswith("postgres://"):
                url = "postgresql+asyncpg://" + url[len("postgres://"):]
            elif url.startswith("postgresql://") and "+asyncpg" not in url:
                url = "postgresql+asyncpg://" + url[len("postgresql://"):]
            return url
        data = info.data
        password = data.get("WORKER_DB_PASSWORD")
        if not password:
            return None
        return URL.create(
            "postgresql+asyncpg",
            username=data.get("WORKER_DB_USER", "storm_worker"),
            password=password,
            host=data.get("POSTGRES_SERVER", "localhost"),
            port=data.get("POSTGRES_PORT", 5432),
            database=data.get("POSTGRES_DB", "storm_ai"),
        ).render_as_string(hide_password=False)

    # Redis
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_PASSWORD: Optional[str] = None
    REDIS_DB: int = 0
    REDIS_URL: Optional[str] = None

    @field_validator("REDIS_URL", mode="before")
    def assemble_redis_connection(cls, v: Optional[str], info) -> str:
        if isinstance(v, str) and v.strip():
            return v
        data = info.data
        host = data.get("REDIS_HOST", "localhost")
        port = data.get("REDIS_PORT", 6379)
        pwd = data.get("REDIS_PASSWORD")
        db = data.get("REDIS_DB", 0)
        auth = f":{pwd}@" if pwd else ""
        return f"redis://{auth}{host}:{port}/{db}"

    # Security & JWT
    JWT_SECRET_KEY: str = Field(
        default="storm_ai_development_insecure_jwt_secret_must_change_in_production_32chars!",
        description="HMAC secret key or private key for JWT signing",
    )
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    REFRESH_TOKEN_GRACE_PERIOD_SECONDS: int = 15

    # Encryption key for securing refresh token successor pairs in database
    TOKEN_PAIR_ENCRYPTION_KEY: str = Field(
        default="dev_secret_key_for_successor_tokens_must_be_32_bytes!",
        description="Key used to encrypt successor token pairs during rotation grace window",
    )

    # Google OAuth 2.0 / OpenID Connect (Individual V1 Authentication)
    GOOGLE_OAUTH_CLIENT_ID: Optional[str] = Field(
        default=None,
        description="Google OAuth 2.0 Client ID (server-side configuration)",
    )
    GOOGLE_OAUTH_CLIENT_SECRET: Optional[str] = Field(
        default=None,
        description="Google OAuth 2.0 Client Secret (server-side only; never expose to frontend)",
    )
    GOOGLE_OAUTH_REDIRECT_URI: Optional[str] = Field(
        default=None,
        description="Primary allowlisted Google OAuth redirect URI",
    )
    GOOGLE_OAUTH_ALLOWED_REDIRECT_URIS: List[str] = Field(
        default=[
            "http://localhost:3000/auth/callback/google",
            "http://127.0.0.1:3000/auth/callback/google",
        ],
        description="Explicit allowlist of Google OAuth callback redirect URIs",
    )
    GOOGLE_OAUTH_STATE_TTL_SECONDS: int = 600
    GOOGLE_OAUTH_LINK_TTL_SECONDS: int = 600
    GOOGLE_OAUTH_REQUEST_TIMEOUT: float = 10.0

    # DEF-01: PostgreSQL Row-Level Security HMAC capability secret
    DATABASE_RLS_HMAC_SECRET: Optional[str] = Field(
        default="0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
        description="256-bit hexadecimal secret for PostgreSQL RLS HMAC capability tokens",
    )
    DATABASE_RLS_KEY_ID: str = "v1"
    DATABASE_RLS_TOKEN_TTL_SECONDS: int = 300
    DATABASE_RLS_BOOTSTRAP_TTL_SECONDS: int = 60

    # Storage (S3 / MinIO)
    S3_ENDPOINT_URL: Optional[str] = "http://localhost:9000"
    S3_ACCESS_KEY: str = "minioadmin"
    S3_SECRET_KEY: str = "minioadmin_dev_only"
    S3_REGION: str = "us-east-1"
    S3_BUCKET_DOCUMENTS: str = "storm-ai-documents"
    S3_BUCKET_ARTIFACTS: str = "storm-ai-artifacts"
    S3_BUCKET_QUARANTINE: str = "storm-ai-quarantine"

    # Celery & Background Execution
    CELERY_BROKER_URL: Optional[str] = None
    CELERY_TASK_TIME_LIMIT: int = 1800
    CELERY_TASK_SOFT_TIME_LIMIT: int = 1500
    CELERY_PREFETCH_MULTIPLIER: int = 1
    CELERY_ACKS_LATE: bool = True

    @field_validator("CELERY_BROKER_URL", mode="before")
    def assemble_celery_broker(cls, v: Optional[str], info) -> str:
        if isinstance(v, str) and v.strip():
            return v
        data = info.data
        redis_url = data.get("REDIS_URL")
        if redis_url:
            return redis_url
        host = data.get("REDIS_HOST", "localhost")
        port = data.get("REDIS_PORT", 6379)
        pwd = data.get("REDIS_PASSWORD")
        auth = f":{pwd}@" if pwd else ""
        return f"redis://{auth}{host}:{port}/1"

    # Redis Streams & SSE Progress Streaming
    EVENT_STREAM_MAX_LEN: int = 1000
    EVENT_STREAM_RETENTION_SECONDS: int = 86400  # 24 hours
    SSE_HEARTBEAT_INTERVAL_SECONDS: int = 15

    # Research Execution & Worker Isolation
    RESEARCH_WORKING_DIR: str = "./runtime/jobs"
    ARTIFACT_STORAGE_DIR: str = "./runtime/artifacts"
    DOCUMENT_STORAGE_DIR: str = "./runtime/documents"
    DOCUMENT_MAX_FILE_SIZE_BYTES: int = 20 * 1024 * 1024  # 20 MB
    DOCUMENT_ALLOWED_EXTENSIONS: List[str] = [".pdf", ".docx", ".txt", ".md"]
    DOCUMENT_CHUNK_SIZE: int = 500
    DOCUMENT_CHUNK_OVERLAP: int = 50
    EMBEDDING_PROVIDER: str = "mock"
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_DIMENSION: int = 1536
    WORKER_HEARTBEAT_INTERVAL_SECONDS: int = 15
    OUTBOX_POLL_INTERVAL_SECONDS: float = 1.0
    OUTBOX_BATCH_SIZE: int = 10
    OUTBOX_MAX_RETRIES: int = 5
    OUTBOX_STALE_CLAIM_SECONDS: int = 300  # 5 minutes
    DOCUMENT_CLEANUP_RECONCILIATION_ENABLED: bool = False
    DOCUMENT_CLEANUP_RECONCILIATION_MIN_AGE_SECONDS: int = 300
    DOCUMENT_CLEANUP_RECONCILIATION_BATCH_SIZE: int = 10
    DOCUMENT_PERMANENT_DELETE_ENABLED: bool = False
    DOCUMENT_CLEANUP_OPERATOR_RECOVERY_ENABLED: bool = False
    JOB_STALE_RUNNING_SECONDS: int = 1800  # 30 minutes
    JOB_MAX_EXECUTION_ATTEMPTS: int = 3

    # External AI & Search Providers
    OPENAI_API_KEY: Optional[str] = Field(
        default=None,
        description="OpenAI API Key for language model synthesis and reasoning.",
    )
    OPENAI_MODEL: str = Field(
        default="gpt-4o-mini",
        description="Default OpenAI model identifier for research generation.",
    )
    OPENAI_TEMPERATURE: float = Field(
        default=0.7,
        description="Sampling temperature for OpenAI model completions.",
    )
    OPENAI_REQUEST_TIMEOUT: float = Field(
        default=60.0,
        description="Request timeout in seconds for OpenAI API calls.",
    )
    TAVILY_API_KEY: Optional[str] = Field(
        default=None,
        description="Tavily Search API Key for real-time web retrieval.",
    )
    TAVILY_SEARCH_DEPTH: str = Field(
        default="basic",
        description="Tavily search depth: 'basic' or 'advanced'.",
    )
    TAVILY_MAX_RESULTS: int = Field(
        default=5,
        description="Maximum number of search results to retrieve per query from Tavily.",
    )
    TAVILY_TIMEOUT: float = Field(
        default=30.0,
        description="Request timeout in seconds for Tavily search calls.",
    )
    ALLOW_REAL_PROVIDER_EXECUTION: bool = Field(
        default=False,
        description="Explicit operational opt-in required before production workers make paid provider calls.",
    )

    # Deterministic Test Provider Seam (Test/Development Only)
    STORM_MOCK_ENGINE: bool = Field(
        default=False,
        description="Enable offline deterministic test research engine. Strictly forbidden in production.",
    )

    @field_validator("STORM_MOCK_ENGINE")
    def validate_mock_engine_not_in_production(cls, v: bool, info) -> bool:
        if v:
            env = str(info.data.get("ENVIRONMENT", "development")).strip().lower()
            if env in ("production", "prod"):
                raise ValueError(
                    "Security violation: STORM_MOCK_ENGINE cannot be enabled in production environment"
                )
        return v



    @model_validator(mode="after")
    def validate_production_readiness(self) -> "Settings":
        # The worker must verify DB-issued execution tickets, never retain the
        # API's workspace-capability signing secret in secure worker mode.
        if self.WORKER_REQUIRE_JOB_CAPABILITY:
            self.DATABASE_RLS_HMAC_SECRET = None
        admission_bounds = (
            ("RESEARCH_MAX_EXECUTING_PER_USER", self.RESEARCH_MAX_EXECUTING_PER_USER, 1000),
            ("RESEARCH_MAX_QUEUED_PER_USER", self.RESEARCH_MAX_QUEUED_PER_USER, 10000),
            ("RESEARCH_MAX_QUEUED_GLOBAL", self.RESEARCH_MAX_QUEUED_GLOBAL, 100000),
            ("RESEARCH_MAX_EXECUTING_GLOBAL", self.RESEARCH_MAX_EXECUTING_GLOBAL, 10000),
        )
        for name, value, maximum in admission_bounds:
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name} must be an integer between 1 and {maximum}.")
        if type(self.WORKER_CONCURRENCY) is not int or self.WORKER_CONCURRENCY < 1:
            raise ValueError("WORKER_CONCURRENCY must be a positive integer.")
        if self.RESEARCH_MAX_EXECUTING_GLOBAL > self.WORKER_CONCURRENCY:
            raise ValueError("RESEARCH_MAX_EXECUTING_GLOBAL cannot exceed WORKER_CONCURRENCY.")
        if type(self.RESEARCH_EXECUTION_ADMISSION_RETRY_SECONDS) is not int or not 1 <= self.RESEARCH_EXECUTION_ADMISSION_RETRY_SECONDS <= 16:
            raise ValueError("RESEARCH_EXECUTION_ADMISSION_RETRY_SECONDS must be between 1 and 16 so retries remain inside worker-ticket expiry.")
        if type(self.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS) is not int or self.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS < 1:
            raise ValueError("DISPATCHER_HEARTBEAT_INTERVAL_SECONDS must be a positive integer.")
        if type(self.DISPATCHER_HEARTBEAT_TTL_SECONDS) is not int or self.DISPATCHER_HEARTBEAT_TTL_SECONDS <= self.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS:
            raise ValueError("DISPATCHER_HEARTBEAT_TTL_SECONDS must exceed its positive interval.")
        if type(self.STORAGE_MIN_FREE_BYTES) is not int or self.STORAGE_MIN_FREE_BYTES < 1:
            raise ValueError("STORAGE_MIN_FREE_BYTES must be a positive integer.")
        if self.STORAGE_READINESS_TIMEOUT_SECONDS <= 0:
            raise ValueError("STORAGE_READINESS_TIMEOUT_SECONDS must be positive.")
        if self.is_production:
            violations: List[str] = []
            protected_limits = (
                self.RESEARCH_MAX_EXECUTING_PER_USER,
                self.RESEARCH_MAX_QUEUED_PER_USER,
                self.RESEARCH_MAX_QUEUED_GLOBAL,
                self.RESEARCH_MAX_EXECUTING_GLOBAL,
                self.WORKER_CONCURRENCY,
                self.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS,
                self.DISPATCHER_HEARTBEAT_TTL_SECONDS,
                self.STORAGE_MIN_FREE_BYTES,
            )
            if any(type(value) is not int or value < 1 for value in protected_limits):
                violations.append("Research admission, worker, heartbeat, and storage limits must be positive integers.")
            if self.RESEARCH_MAX_EXECUTING_GLOBAL > self.WORKER_CONCURRENCY:
                violations.append("RESEARCH_MAX_EXECUTING_GLOBAL cannot exceed WORKER_CONCURRENCY.")
            if self.DISPATCHER_HEARTBEAT_TTL_SECONDS <= self.DISPATCHER_HEARTBEAT_INTERVAL_SECONDS:
                violations.append("DISPATCHER_HEARTBEAT_TTL_SECONDS must exceed its heartbeat interval.")
            if self.STORAGE_READINESS_TIMEOUT_SECONDS <= 0:
                violations.append("STORAGE_READINESS_TIMEOUT_SECONDS must be positive.")
            process_role = self.AXIOM_PROCESS_ROLE.strip().lower()
            if process_role not in {"api", "worker", "dispatcher", "migration"}:
                violations.append("AXIOM_PROCESS_ROLE must be api, worker, dispatcher, or migration in production.")
            if process_role != "migration" and "REDIS_URL" not in self.model_fields_set:
                violations.append("REDIS_URL must be explicitly configured in production.")
            if process_role != "migration" and not _url_matches(self.REDIS_URL, {"redis", "rediss"}):
                violations.append("REDIS_URL must be a valid Redis connection URL in production.")
            elif process_role != "migration" and not _has_production_url_password(self.REDIS_URL):
                violations.append("REDIS_URL must use a non-placeholder production password.")
            if process_role in {"worker", "dispatcher"} and "CELERY_BROKER_URL" not in self.model_fields_set:
                violations.append("CELERY_BROKER_URL must be explicitly configured for production workers and dispatchers.")
            if process_role in {"worker", "dispatcher"} and not _url_matches(self.CELERY_BROKER_URL, {"redis", "rediss"}):
                violations.append("CELERY_BROKER_URL must be a valid Redis broker URL.")
            elif process_role in {"worker", "dispatcher"} and not _has_production_url_password(self.CELERY_BROKER_URL):
                violations.append("CELERY_BROKER_URL must use a non-placeholder production password.")
            if process_role == "api" and "CELERY_BROKER_URL" not in self.model_fields_set:
                # The API writes durable outbox events; the dispatcher owns broker publication.
                pass
            if process_role == "worker":
                if not self.WORKER_REQUIRE_JOB_CAPABILITY:
                    violations.append("WORKER_REQUIRE_JOB_CAPABILITY must be enabled for production workers.")
                if not self.WORKER_DATABASE_URL:
                    violations.append("WORKER_DATABASE_URL must be configured for production workers.")
                elif (urlsplit(self.WORKER_DATABASE_URL).username or "") != self.WORKER_DB_USER:
                    violations.append("WORKER_DATABASE_URL must use the dedicated WORKER_DB_USER role.")
                elif not _has_production_url_password(self.WORKER_DATABASE_URL):
                    violations.append("WORKER_DATABASE_URL must use a non-placeholder production worker credential.")
                if not _url_matches(self.WORKER_DATABASE_URL, {"postgresql+asyncpg"}):
                    violations.append("WORKER_DATABASE_URL must be a valid PostgreSQL async connection URL.")
            if process_role == "dispatcher":
                if not self.WORKER_REQUIRE_JOB_CAPABILITY:
                    violations.append("WORKER_REQUIRE_JOB_CAPABILITY must be enabled for production dispatchers.")
                if not self.DISPATCHER_DATABASE_URL:
                    violations.append("DISPATCHER_DATABASE_URL must be configured for production dispatchers.")
                elif (urlsplit(self.DISPATCHER_DATABASE_URL).username or "") != self.DISPATCHER_DB_USER:
                    violations.append("DISPATCHER_DATABASE_URL must use the dedicated DISPATCHER_DB_USER role.")
                elif not _has_production_url_password(self.DISPATCHER_DATABASE_URL):
                    violations.append("DISPATCHER_DATABASE_URL must use a non-placeholder production dispatcher credential.")
                if not _url_matches(self.DISPATCHER_DATABASE_URL, {"postgresql+asyncpg"}):
                    violations.append("DISPATCHER_DATABASE_URL must be a valid PostgreSQL async connection URL.")
            if process_role == "migration":
                if not self.MIGRATION_DATABASE_URL:
                    violations.append("MIGRATION_DATABASE_URL must be configured for the explicit migration process.")
                elif (urlsplit(self.MIGRATION_DATABASE_URL).path or "").strip("/") != "storm_ai":
                    violations.append("MIGRATION_DATABASE_URL must target the storm_ai database.")
                if not _url_matches(self.MIGRATION_DATABASE_URL, {"postgresql+asyncpg"}):
                    violations.append("MIGRATION_DATABASE_URL must be a valid PostgreSQL async connection URL.")
                elif not _has_production_url_password(self.MIGRATION_DATABASE_URL):
                    violations.append("MIGRATION_DATABASE_URL must use a non-placeholder migration credential.")
            if process_role == "api" and "DATABASE_URL" not in self.model_fields_set:
                violations.append("DATABASE_URL must be explicitly configured for the production API.")
            if process_role == "api" and not _url_matches(self.DATABASE_URL, {"postgresql+asyncpg"}):
                violations.append("DATABASE_URL must be a valid PostgreSQL async connection URL.")
            if process_role == "api" and (urlsplit(self.DATABASE_URL).username or "") != self.APP_DB_USER:
                violations.append("DATABASE_URL must use the dedicated APP_DB_USER role for the API process.")
            if process_role == "api" and not _has_production_url_password(self.DATABASE_URL):
                violations.append("DATABASE_URL must use a non-placeholder production application credential.")
            if process_role == "api" and not self.API_RATE_LIMIT_ENABLED:
                violations.append("API_RATE_LIMIT_ENABLED must be enabled in production.")
            if min(
                self.API_RATE_LIMIT_PER_MINUTE,
                self.API_AUTH_RATE_LIMIT_PER_MINUTE,
                self.API_RESEARCH_RATE_LIMIT_PER_MINUTE,
                self.API_UPLOAD_RATE_LIMIT_PER_MINUTE,
                self.API_SSE_RATE_LIMIT_PER_MINUTE,
            ) < 1:
                violations.append("Production API rate limits must be positive integers.")
            if process_role == "api" and self.API_RATE_LIMIT_REDIS_TIMEOUT_SECONDS <= 0:
                violations.append("API_RATE_LIMIT_REDIS_TIMEOUT_SECONDS must be positive.")
            if process_role == "api" and self.API_RATE_LIMIT_REDIS_POOL_MAX_CONNECTIONS < 1:
                violations.append("API_RATE_LIMIT_REDIS_POOL_MAX_CONNECTIONS must be positive.")
            if process_role == "api" and (not self.CORS_ORIGINS or any(not _is_https_origin(origin) for origin in self.CORS_ORIGINS)):
                violations.append("CORS_ORIGINS must contain only explicit HTTPS origins in production.")
            if process_role == "api" and (not self.BACKEND_CORS_ORIGINS or any(not _is_https_origin(origin) for origin in self.BACKEND_CORS_ORIGINS)):
                violations.append("BACKEND_CORS_ORIGINS must contain only explicit HTTPS origins in production.")
            if process_role == "api" and (
                not self.ALLOWED_HOSTS or any("*" in host for host in self.ALLOWED_HOSTS)
            ):
                violations.append("ALLOWED_HOSTS must contain explicit production hostnames.")
            for cidr in self.TRUSTED_PROXY_CIDRS:
                try:
                    import ipaddress
                    network = ipaddress.ip_network(cidr, strict=False)
                    if network.prefixlen == 0:
                        raise ValueError("untrusted all-address proxy network")
                except ValueError:
                    violations.append("TRUSTED_PROXY_CIDRS contains an invalid network.")
                    break
            if self.WORKER_ALLOW_LEGACY_WORKSPACE_AUTH:
                violations.append("WORKER_ALLOW_LEGACY_WORKSPACE_AUTH must be disabled in production.")
            insecure_jwt_patterns = ("insecure", "storm_ai_development", "dev_", "test_")
            if process_role == "api" and (
                not self.JWT_SECRET_KEY
                or _is_placeholder_secret(self.JWT_SECRET_KEY)
                or any(p in self.JWT_SECRET_KEY.lower() for p in insecure_jwt_patterns)
            ):
                violations.append("JWT_SECRET_KEY must be configured with a secure, non-default secret in production.")
            elif process_role == "api" and len(self.JWT_SECRET_KEY) < 32:
                violations.append(f"JWT_SECRET_KEY length must be at least 32 characters in production (got {len(self.JWT_SECRET_KEY)}).")

            insecure_enc_patterns = ("dev_secret", "test_symmetric", "insecure")
            if process_role == "api" and (
                not self.TOKEN_PAIR_ENCRYPTION_KEY
                or _is_placeholder_secret(self.TOKEN_PAIR_ENCRYPTION_KEY)
                or any(p in self.TOKEN_PAIR_ENCRYPTION_KEY.lower() for p in insecure_enc_patterns)
            ):
                violations.append("TOKEN_PAIR_ENCRYPTION_KEY must be configured with a secure, non-default 32-byte key in production.")
            elif process_role == "api" and len(self.TOKEN_PAIR_ENCRYPTION_KEY.encode("utf-8")) < 32:
                violations.append("TOKEN_PAIR_ENCRYPTION_KEY must be at least 32 bytes in production.")

            insecure_rls = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
            if process_role == "api" and (not self.DATABASE_RLS_HMAC_SECRET or self.DATABASE_RLS_HMAC_SECRET == insecure_rls):
                violations.append("DATABASE_RLS_HMAC_SECRET must be configured with a secure, non-default 256-bit hexadecimal secret in production.")
            elif process_role == "api" and (len(self.DATABASE_RLS_HMAC_SECRET or "") != 64 or not re.fullmatch(r"[0-9a-fA-F]{64}", self.DATABASE_RLS_HMAC_SECRET or "")):
                violations.append(f"DATABASE_RLS_HMAC_SECRET must be a 64-character hexadecimal string in production (got {len(self.DATABASE_RLS_HMAC_SECRET)}).")

            if self.DEBUG:
                violations.append("DEBUG mode must be disabled in production.")

            if self.STORM_MOCK_ENGINE:
                violations.append("STORM_MOCK_ENGINE must be disabled in production.")
            if process_role == "worker" and self.ALLOW_REAL_PROVIDER_EXECUTION and not self.OPENAI_API_KEY:
                violations.append("OPENAI_API_KEY is required when ALLOW_REAL_PROVIDER_EXECUTION is enabled.")

            if process_role == "api" and ("*" in self.BACKEND_CORS_ORIGINS or "*" in self.CORS_ORIGINS):
                violations.append("Wildcard '*' in CORS origins is unsafe and forbidden in production.")

            # S3 settings are not used by the current filesystem-backed storage
            # implementation; do not require credentials for this disabled option.

            if process_role == "dispatcher" and self.DISPATCHER_DB_PASSWORD == "storm_dispatcher_dev_password_only":
                violations.append("DISPATCHER_DB_PASSWORD must not use development default values in production.")

            if process_role == "api" and bool(self.GOOGLE_OAUTH_CLIENT_ID) != bool(self.GOOGLE_OAUTH_CLIENT_SECRET):
                violations.append(
                    "GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET must both be configured "
                    "when Google OAuth is enabled."
                )

            if violations:
                raise ValueError(
                    "Production configuration validation failed:\n - " + "\n - ".join(violations)
                )
        return self


settings = Settings()
