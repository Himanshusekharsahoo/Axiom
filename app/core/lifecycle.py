"""Storm AI Application Lifecycle Management."""

import logging
import uuid
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from fastapi import FastAPI
from sqlalchemy import text

from app.core.config import mask_url, settings
from app.core.logging import setup_logging
from app.core.security import (
    generate_workspace_capability,
    validate_account_context_signing_config,
)
from app.db.session import init_db_engine, close_db_engine, get_engine, get_session_factory, get_engine_diagnostics

logger = logging.getLogger("storm_ai.lifecycle")


class StartupValidationError(RuntimeError):
    """Raised when mandatory PostgreSQL identity or RLS capability validation fails."""


async def _validate_postgres_startup_security() -> None:
    """Validate runtime DB identity, DEF-01 workspace parity, and account-context readiness."""
    if settings.WORKER_REQUIRE_JOB_CAPABILITY:
        return

    try:
        validate_account_context_signing_config(
            secret_hex=settings.DATABASE_RLS_HMAC_SECRET,
            key_id=settings.DATABASE_RLS_KEY_ID,
            ttl_seconds=settings.DATABASE_RLS_TOKEN_TTL_SECONDS,
        )
    except ValueError as exc:
        raise StartupValidationError(
            f"FATAL: Invalid account-context signing configuration (DATABASE_RLS_HMAC_SECRET / DATABASE_RLS_KEY_ID): {exc}"
        ) from exc

    test_ws = uuid.uuid4()
    token, expiry_str, nonce, key_id = generate_workspace_capability(
        test_ws,
        settings.DATABASE_RLS_HMAC_SECRET,
        settings.DATABASE_RLS_KEY_ID,
    )
    factory = get_session_factory()
    async with factory() as session:
        session_role = await session.scalar(text("SELECT session_user"))
        if session_role != "storm_app":
            raise StartupValidationError(
                f"FATAL: PostgreSQL application session_user must be 'storm_app' for signed account-context RLS (got '{session_role}')."
            )

        func_exists = await session.scalar(
            text("SELECT EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'current_authorized_workspace_id')")
        )
        if func_exists:
            await session.execute(
                text("""
                    SELECT pg_catalog.set_config('app.current_workspace_id', :ws, true),
                           pg_catalog.set_config('app.workspace_capability_token', :token, true),
                           pg_catalog.set_config('app.workspace_token_expiry', :exp, true),
                           pg_catalog.set_config('app.workspace_token_nonce', :nonce, true),
                           pg_catalog.set_config('app.workspace_key_id', :kid, true)
                """),
                {
                    "ws": str(test_ws),
                    "token": token,
                    "exp": expiry_str,
                    "nonce": nonce,
                    "kid": key_id,
                },
            )
            verified = await session.scalar(text("SELECT public.current_authorized_workspace_id()"))
            if verified != test_ws:
                raise StartupValidationError(
                    "FATAL: DATABASE_RLS_HMAC_SECRET does not match PostgreSQL tenant_hmac_secrets store!"
                )
            logger.info("DEF-01: PostgreSQL RLS HMAC capability parity successfully validated.")

        notifications_deployed = bool(
            await session.scalar(text("SELECT pg_catalog.to_regclass('public.user_notifications') IS NOT NULL"))
        )
        if notifications_deployed:
            user_verifier_row = (
                await session.execute(
                    text("""
                        SELECT p.prosecdef,
                               pg_catalog.has_function_privilege(session_user, p.oid, 'EXECUTE') AS can_execute
                          FROM pg_catalog.pg_proc p
                          JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                         WHERE n.nspname = 'public'
                           AND p.proname = 'current_authorized_user_id'
                           AND p.pronargs = 0
                    """)
                )
            ).first()
            if (
                user_verifier_row is None
                or not bool(user_verifier_row[0])
                or not bool(user_verifier_row[1])
            ):
                raise StartupValidationError(
                    "FATAL: public.current_authorized_user_id() is missing, not SECURITY DEFINER, or not executable by storm_app."
                )

            core_verifier_row = (
                await session.execute(
                    text("""
                        SELECT p.prosecdef
                          FROM pg_catalog.pg_proc p
                          JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                         WHERE n.nspname = 'private_security'
                           AND p.proname = 'verified_account_context'
                           AND p.pronargs = 0
                    """)
                )
            ).first()
            if core_verifier_row is None or not bool(core_verifier_row[0]):
                raise StartupValidationError(
                    "FATAL: private_security.verified_account_context() is missing or not SECURITY DEFINER."
                )

            logger.info(
                "Account-context startup validation passed (session_user='storm_app', key_id='%s', "
                "domain-separated signing config valid, verifiers available). Note: key retired_at status "
                "and end-to-end verified_account_context() execution remain scoped to authenticated sessions.",
                settings.DATABASE_RLS_KEY_ID,
            )
        else:
            logger.warning(
                "Notification schema not deployed; skipping account-context PostgreSQL verifier checks."
            )
        await session.rollback()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """FastAPI lifespan context manager for startup and shutdown."""
    setup_logging(log_level=settings.LOG_LEVEL, debug=settings.DEBUG)
    logger.info("Initializing %s [%s]...", settings.APP_NAME, settings.ENVIRONMENT)
    logger.info("Database URL: %s", mask_url(settings.DATABASE_URL))
    logger.info("Redis URL: %s", mask_url(settings.REDIS_URL))

    # Initialize database connection pool
    try:
        await init_db_engine()
        diag = get_engine_diagnostics()
        logger.info(
            "Database engine initialized successfully. Dialect: %s, Pool: %s (size=%s, overflow=%s, pre_ping=%s)",
            diag.get("dialect"),
            diag.get("pool_type"),
            settings.DB_POOL_SIZE if diag.get("dialect") != "sqlite" else "N/A",
            settings.DB_MAX_OVERFLOW if diag.get("dialect") != "sqlite" else "N/A",
            diag.get("pre_ping"),
        )

        engine = get_engine()
        if engine.dialect.name == "postgresql":
            await _validate_postgres_startup_security()
    except Exception as e:
        if isinstance(e, StartupValidationError) or "DATABASE_RLS_HMAC_SECRET" in str(e):
            raise
        if settings.is_production:
            logger.critical("FATAL: Database connectivity check failed during production startup: %s", e)
            raise RuntimeError(f"Database connectivity check failed during production startup: {e}") from e
        logger.warning("Could not connect to database on startup (may be testing or offline): %s", e)

    yield

    logger.info("Shutting down %s...", settings.APP_NAME)
    try:
        await close_db_engine()
        logger.info("Database connections cleanly closed.")
    finally:
        from app.core.rate_limit import close_rate_limit_redis_client

        try:
            await close_rate_limit_redis_client()
            logger.info("Rate-limit Redis connections cleanly closed.")
        except Exception:
            logger.warning("Rate-limit Redis pool did not close cleanly", exc_info=True)
