"""Storm AI Asynchronous Database Engine and Session Management."""

import logging
import json
import uuid
from contextvars import ContextVar, Token
from datetime import datetime
from typing import AsyncGenerator, Optional
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.core.security import (
    generate_account_authorization_context,
    generate_workspace_capability,
)

logger = logging.getLogger("storm_ai.db")

_async_engine: Optional[AsyncEngine] = None
_async_session_factory: Optional[async_sessionmaker[AsyncSession]] = None
_dispatcher_engine: Optional[AsyncEngine] = None
_dispatcher_session_factory: Optional[async_sessionmaker[AsyncSession]] = None
_worker_capability_context: ContextVar[Optional[dict[str, str]]] = ContextVar(
    "worker_execution_capability", default=None
)


def bind_worker_execution_capability(
    capability: str,
    task_id: str,
    *,
    purpose: Optional[str] = None,
) -> Token:
    """Bind one opaque dispatcher-issued capability to this async task context."""
    if not capability or not task_id:
        raise PermissionError("A dispatch capability and Celery task identity are required")
    if purpose not in (None, "document_cleanup", "notification_delivery"):
        raise ValueError("Unsupported worker capability binding purpose")
    return _worker_capability_context.set(
        {"capability": capability, "task_id": task_id, **({"purpose": purpose} if purpose else {})}
    )


def reset_worker_execution_capability(token: Token) -> None:
    _worker_capability_context.reset(token)


def get_bound_worker_execution_capability() -> Optional[str]:
    """Return the current transaction-context worker capability (including any renewal)."""
    context = _worker_capability_context.get()
    return context.get("capability") if context else None


def get_engine() -> AsyncEngine:
    """Return or initialize the singleton AsyncEngine."""
    global _async_engine, _async_session_factory
    if _async_engine is None:
        db_url = settings.DATABASE_URL
        connect_args = {}
        engine_kwargs = {
            "echo": settings.DB_ECHO,
            "future": True,
        }
        if db_url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
        else:
            engine_kwargs.update({
                "pool_size": settings.DB_POOL_SIZE,
                "max_overflow": settings.DB_MAX_OVERFLOW,
                "pool_timeout": settings.DB_POOL_TIMEOUT,
                "pool_pre_ping": True,
                "pool_recycle": 1800,
            })

        _async_engine = create_async_engine(
            db_url,
            connect_args=connect_args,
            **engine_kwargs,
        )
        _async_session_factory = async_sessionmaker(
            bind=_async_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _async_engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the configured async session factory."""
    global _async_session_factory
    if _async_session_factory is None:
        get_engine()
    return _async_session_factory


def get_dispatcher_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return sessions authenticated as the dedicated dispatcher database role."""
    global _dispatcher_engine, _dispatcher_session_factory
    if _dispatcher_session_factory is None:
        if not settings.DISPATCHER_DATABASE_URL:
            raise RuntimeError("DISPATCHER_DATABASE_URL must be configured for the dispatcher process")
        engine_kwargs = {
            "echo": settings.DB_ECHO,
            "future": True,
        }
        if not settings.DISPATCHER_DATABASE_URL.startswith("sqlite"):
            engine_kwargs.update({
                "pool_size": 5,
                "max_overflow": 10,
                "pool_timeout": settings.DB_POOL_TIMEOUT,
                "pool_pre_ping": True,
                "pool_recycle": 1800,
            })
        _dispatcher_engine = create_async_engine(
            settings.DISPATCHER_DATABASE_URL,
            **engine_kwargs,
        )
        _dispatcher_session_factory = async_sessionmaker(
            bind=_dispatcher_engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
        )
    return _dispatcher_session_factory


def get_engine_diagnostics() -> dict:
    """Return non-sensitive runtime diagnostics for the active database engine."""
    engine = get_engine()
    pool = engine.pool
    return {
        "dialect": engine.dialect.name,
        "pool_type": type(pool).__name__,
        "pool_size": getattr(pool, "size", lambda: None)() if hasattr(pool, "size") else None,
        "checkedin": getattr(pool, "checkedin", lambda: None)() if hasattr(pool, "checkedin") else None,
        "checkedout": getattr(pool, "checkedout", lambda: None)() if hasattr(pool, "checkedout") else None,
        "overflow": getattr(pool, "overflow", lambda: None)() if hasattr(pool, "overflow") else None,
        "pre_ping": getattr(pool, "_pre_ping", None),
    }


async def init_db_engine() -> None:
    """Initialize the engine and test connectivity."""
    engine = get_engine()
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def close_db_engine() -> None:
    """Dispose of the database engine pool."""
    global _async_engine, _async_session_factory, _dispatcher_engine, _dispatcher_session_factory
    if _async_engine is not None:
        await _async_engine.dispose()
        _async_engine = None
        _async_session_factory = None
    if _dispatcher_engine is not None:
        await _dispatcher_engine.dispose()
        _dispatcher_engine = None
        _dispatcher_session_factory = None


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency for obtaining a database session."""
    session_factory = get_session_factory()
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def set_workspace_context(session: AsyncSession, workspace_id: uuid.UUID) -> None:
    """Set transaction-local PostgreSQL tenant capability for Row-Level Security.
    
    Using SET LOCAL via set_config(..., true) ensures that the configuration parameters
    are scoped exclusively to the active transaction and automatically clear on COMMIT or ROLLBACK,
    preventing any context leakage across pooled connections.
    """
    bind = getattr(session, "bind", None) or getattr(session, "engine", None)
    dialect_name = bind.dialect.name if bind else "postgresql"
    context = _worker_capability_context.get()
    if (settings.WORKER_REQUIRE_JOB_CAPABILITY or context is not None) and dialect_name != "postgresql":
        raise PermissionError("Job-scoped worker authorization requires PostgreSQL")
    if dialect_name == "postgresql":
        if settings.WORKER_REQUIRE_JOB_CAPABILITY or context is not None:
            if context is None:
                raise PermissionError("Secure worker execution requires a dispatch-bound capability")
            establish_function = (
                "public.establish_document_cleanup_context"
                if context.get("purpose") == "document_cleanup"
                else "public.establish_notification_delivery_context"
                if context.get("purpose") == "notification_delivery"
                else "public.establish_worker_execution_context"
            )
            renewed = await session.scalar(
                text(f"SELECT {establish_function}(:capability, :task_id)"),
                {"capability": context["capability"], "task_id": context["task_id"]},
            )
            if not renewed:
                raise PermissionError("Worker execution capability was rejected")
            context["capability"] = renewed
            authorized_workspace = await session.scalar(
                text("SELECT public.current_authorized_workspace_id()")
            )
            if authorized_workspace != workspace_id:
                raise PermissionError("Worker capability workspace does not match the requested scope")
            return
        token, expiry_str, nonce, key_id = generate_workspace_capability(
            workspace_id=workspace_id,
            secret_hex=settings.DATABASE_RLS_HMAC_SECRET,
            key_id=settings.DATABASE_RLS_KEY_ID,
            ttl_seconds=settings.DATABASE_RLS_TOKEN_TTL_SECONDS,
        )
        await session.execute(
            text("""
                SELECT pg_catalog.set_config('app.current_workspace_id', :ws_id, true),
                       pg_catalog.set_config('app.workspace_capability_token', :token, true),
                       pg_catalog.set_config('app.workspace_token_expiry', :expiry, true),
                       pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                       pg_catalog.set_config('app.workspace_key_id', :key_id, true)
            """),
            {
                "ws_id": str(workspace_id).lower(),
                "token": token,
                "expiry": expiry_str,
                "nonce": nonce,
                "key_id": key_id,
            },
        )
    else:
        # SQLite or non-Postgres in unit test mode
        logger.debug("Non-Postgres dialect (%s); skipping SET LOCAL", dialect_name)


async def require_worker_execution_scope(
    session: AsyncSession,
    *,
    purpose: str,
    workspace_id: uuid.UUID,
    resource_id: uuid.UUID,
) -> None:
    """Compare Celery task identifiers with the scope PostgreSQL validated."""
    if not settings.WORKER_REQUIRE_JOB_CAPABILITY and _worker_capability_context.get() is None:
        return
    scope_function = (
        "public.document_cleanup_execution_scope()"
        if purpose == "document_cleanup"
        else "public.notification_delivery_execution_scope()"
        if purpose == "notification_delivery"
        else "public.worker_execution_scope()"
    )
    scope = await session.scalar(text(f"SELECT {scope_function}"))
    if isinstance(scope, str):
        scope = json.loads(scope)
    if not isinstance(scope, dict):
        raise PermissionError("PostgreSQL returned no active worker execution scope")
    resource_key = {
        "research_job": "job_id",
        "document_ingest": "document_id",
        "document_cleanup": "cleanup_operation_id",
        "notification_delivery": "delivery_id",
    }.get(purpose)
    if resource_key is None:
        raise ValueError("Unsupported worker execution purpose")
    if (
        scope.get("purpose") != purpose
        or str(scope.get("workspace_id", "")).lower() != str(workspace_id).lower()
        or str(scope.get(resource_key, "")).lower() != str(resource_id).lower()
    ):
        raise PermissionError("Celery task identifiers do not match the authorized execution scope")


async def set_account_context(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    token_version: int,
    access_expires_at: Optional[datetime] = None,
) -> None:
    """Set signed, transaction-local PostgreSQL account context for own-account RLS."""
    if _worker_capability_context.get() is not None or settings.WORKER_REQUIRE_JOB_CAPABILITY:
        raise PermissionError("Account authorization context cannot be set in worker capability mode")
    bind = getattr(session, "bind", None) or getattr(session, "engine", None)
    dialect_name = bind.dialect.name if bind else "postgresql"
    if dialect_name == "postgresql":
        if not settings.DATABASE_RLS_HMAC_SECRET:
            raise PermissionError("Database RLS signing secret is not configured")
        ctx = generate_account_authorization_context(
            user_id=user_id,
            session_id=session_id,
            token_version=token_version,
            secret_hex=settings.DATABASE_RLS_HMAC_SECRET,
            key_id=settings.DATABASE_RLS_KEY_ID,
            ttl_seconds=settings.DATABASE_RLS_TOKEN_TTL_SECONDS,
            max_expiry=access_expires_at,
        )
        await session.execute(
            text("""
                SELECT pg_catalog.set_config('app.current_user_id', :uid, true),
                       pg_catalog.set_config('app.current_session_id', :sid, true),
                       pg_catalog.set_config('app.current_token_version', :tv, true),
                       pg_catalog.set_config('app.account_context_token', :token, true),
                       pg_catalog.set_config('app.account_context_expiry', :expiry, true),
                       pg_catalog.set_config('app.account_context_nonce', :nonce, true),
                       pg_catalog.set_config('app.account_context_key_id', :key_id, true)
            """),
            {
                "uid": ctx["user_id"],
                "sid": ctx["session_id"],
                "tv": ctx["token_version"],
                "token": ctx["token"],
                "expiry": ctx["expiry"],
                "nonce": ctx["nonce"],
                "key_id": ctx["key_id"],
            },
        )
    else:
        logger.debug("Non-Postgres dialect (%s); skipping account SET LOCAL", dialect_name)


async def set_dispatcher_context(session: AsyncSession) -> None:
    """Reject dispatcher operations unless connected with the dedicated database role."""
    bind = getattr(session, "bind", None) or getattr(session, "engine", None)
    if bind is not None and bind.dialect.name == "postgresql":
        result = await session.execute(text("SELECT current_user"))
        if result.scalar_one() != settings.DISPATCHER_DB_USER:
            raise PermissionError("Dispatcher database role required")
