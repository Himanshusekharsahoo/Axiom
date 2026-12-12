"""Storm AI Platform Backend Core — Main FastAPI Application Entrypoint."""

import asyncio
import logging
from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from sqlalchemy import text

from app.api.router import api_v1_router
from app.core.config import settings
from app.core.exceptions import (
    AppError,
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    TokenReuseDetectedError,
    ValidationError,
)
from app.core.lifecycle import lifespan
from app.core.logging import setup_logging
from app.core.rate_limit import RedisRateLimitMiddleware
from app.core.storage_readiness import check_storage_readiness
from app.db.session import get_engine
from app.services.event_stream import get_async_redis_client

# Initialize structured logging
setup_logging(log_level=settings.LOG_LEVEL)
logger = logging.getLogger("storm_ai.app")

app = FastAPI(
    title=settings.APP_NAME,
    version="0.3.0",
    description="AXIOM Platform — AI Research & Intelligence Platform API",
    lifespan=lifespan,
    docs_url="/docs" if settings.APP_ENV != "production" else None,
    redoc_url="/redoc" if settings.APP_ENV != "production" else None,
)

if settings.is_production:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)

app.add_middleware(
    RedisRateLimitMiddleware,
    trusted_proxy_cidrs=settings.TRUSTED_PROXY_CIDRS,
)

# CORS middleware configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=(
        ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
        if settings.is_production
        else ["*"]
    ),
    allow_headers=(
        [
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "Last-Event-ID",
            "X-Axiom-Client",
            "X-Requested-With",
            "X-Request-ID",
            "X-Storm-Client",
        ]
        if settings.is_production
        else ["*"]
    ),
)


@app.middleware("http")
async def catch_unhandled_exceptions_middleware(request: Request, call_next):
    """Safety boundary catching any unhandled exception and returning a sanitized 500 JSON payload."""
    try:
        return await call_next(request)
    except Exception as exc:
        logger.exception(
            "Unhandled server exception processing %s %s: %s",
            request.method,
            request.url.path,
            exc,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error", "code": "INTERNAL_SERVER_ERROR"},
        )


from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from app.services.event_stream import EventHistoryExpiredError


_HTTP_STATUS_TO_CODE = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    410: "GONE",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMIT_EXCEEDED",
    500: "INTERNAL_SERVER_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
    504: "GATEWAY_TIMEOUT",
}


# Exception handlers
@app.exception_handler(AuthenticationError)
async def auth_error_handler(request: Request, exc: AuthenticationError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": exc.message, "code": exc.code},
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.exception_handler(TokenReuseDetectedError)
async def token_reuse_error_handler(request: Request, exc: TokenReuseDetectedError) -> JSONResponse:
    logger.critical("Security Alert: Token reuse attempt caught on %s", request.url.path)
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": exc.message, "code": "TOKEN_REUSE_DETECTED"},
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.exception_handler(AuthorizationError)
async def authz_error_handler(request: Request, exc: AuthorizationError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"detail": exc.message, "code": exc.code},
    )


@app.exception_handler(NotFoundError)
async def not_found_error_handler(request: Request, exc: NotFoundError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": exc.message, "code": exc.code},
    )


@app.exception_handler(ConflictError)
async def conflict_error_handler(request: Request, exc: ConflictError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": exc.message, "code": exc.code},
    )


@app.exception_handler(ValidationError)
async def validation_error_handler(request: Request, exc: ValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": exc.message, "code": exc.code},
    )


@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = jsonable_encoder(exc.errors())
    if request.url.path == "/api/v1/auth/change-password":
        # Pydantic v2 includes rejected input values; never echo submitted passwords.
        errors = [
            {key: value for key, value in error.items() if key not in {"input", "ctx"}}
            for error in errors
        ]
    detail = "Request validation failed"
    if errors:
        first = errors[0]
        loc_parts = [str(x) for x in first.get("loc", []) if str(x) != "body"]
        loc = " -> ".join(loc_parts)
        msg = first.get("msg", "Invalid value")
        detail = f"Validation error at '{loc}': {msg}" if loc else f"Validation error: {msg}"
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "detail": detail,
            "code": "VALIDATION_ERROR",
            "errors": errors,
        },
    )


@app.exception_handler(EventHistoryExpiredError)
async def event_history_expired_handler(request: Request, exc: EventHistoryExpiredError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_410_GONE,
        content={"detail": exc.message, "code": exc.code},
    )


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.message, "code": exc.code},
        headers=exc.headers,
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _HTTP_STATUS_TO_CODE.get(exc.status_code, f"HTTP_{exc.status_code}")
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": code},
        headers=exc.headers,
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception(
        "Unhandled internal server exception during %s %s: %s",
        request.method,
        request.url.path,
        exc,
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error", "code": "INTERNAL_SERVER_ERROR"},
    )


# Health and readiness endpoints
@app.get(
    "/health",
    status_code=status.HTTP_200_OK,
    tags=["System Health"],
    summary="Liveness probe",
)
@app.get(
    "/health/live",
    status_code=status.HTTP_200_OK,
    tags=["System Health"],
    summary="Liveness probe alias",
    include_in_schema=False,
)
async def health_check() -> dict:
    """Basic liveness check verifying the HTTP application is alive."""
    return {
        "status": "ok",
        "app": settings.APP_NAME,
        "env": settings.APP_ENV,
        "version": settings.VERSION,
    }


@app.get(
    "/ready",
    status_code=status.HTTP_200_OK,
    tags=["System Health"],
    summary="Readiness probe",
)
@app.get(
    "/health/ready",
    status_code=status.HTTP_200_OK,
    tags=["System Health"],
    summary="Readiness probe alias",
    include_in_schema=False,
)
async def readiness_check() -> JSONResponse:
    """Readiness probe verifying connectivity to PostgreSQL backend and Redis broker."""
    components = {}
    is_ready = True
    error_msg = None

    # 1. Database connectivity check with bounded timeout
    try:
        engine = get_engine()

        async def _check_db():
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        await asyncio.wait_for(_check_db(), timeout=3.0)
        components["database"] = "connected"
    except Exception as exc:
        logger.error("Readiness check: database unreachable: %s", exc)
        components["database"] = "disconnected"
        is_ready = False
        error_msg = "Database connectivity check failed"

    # 2. Redis connectivity check with bounded timeout
    try:
        async def _check_redis():
            r = get_async_redis_client()
            try:
                await r.ping()
            finally:
                await r.aclose()

        await asyncio.wait_for(_check_redis(), timeout=2.0)
        components["redis"] = "connected"
    except Exception as exc:
        logger.warning("Readiness check: redis ping failed: %s", exc)
        components["redis"] = "disconnected"
        if settings.is_production:
            is_ready = False
            if not error_msg:
                error_msg = "Redis connectivity check failed"

    if is_ready:
        if settings.is_production:
            try:
                storage = await asyncio.wait_for(
                    asyncio.to_thread(check_storage_readiness),
                    timeout=settings.STORAGE_READINESS_TIMEOUT_SECONDS,
                )
                components["storage"] = storage
                if any(value not in {"ready", "not_required"} for value in storage.values()):
                    is_ready = False
                    error_msg = "Persistent storage readiness check failed"
            except Exception:
                logger.warning("Readiness check: persistent storage unavailable")
                components["storage"] = {"status": "unavailable"}
                is_ready = False
                error_msg = "Persistent storage readiness check failed"

    if is_ready:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "ready",
                "database": "connected",
                "components": components,
            },
        )
    else:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "not_ready",
                "database": components.get("database", "disconnected"),
                "error": error_msg or "Readiness check failed",
                "components": components,
            },
        )


# Mount API v1
app.include_router(api_v1_router)
