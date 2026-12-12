"""Storm AI Custom Exceptions Module.

Defines domain-specific and HTTP-mapped exceptions with error codes.
"""

from typing import Any, Dict, Optional
from fastapi import HTTPException, status


class AppException(HTTPException):
    """Base application exception."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        error_code: str = "INTERNAL_ERROR",
        headers: Optional[Dict[str, str]] = None,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.error_code = error_code
        self.extra = extra or {}

    @property
    def message(self) -> str:
        return self.detail

    @property
    def code(self) -> str:
        return self.error_code


class ResearchExecutionCapacityDeferred(RuntimeError):
    """A queued job could not claim scarce execution capacity yet."""


AppError = AppException


class BadRequestError(AppException):
    def __init__(self, detail: str = "Bad request", error_code: str = "BAD_REQUEST"):
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
            error_code=error_code,
        )


class AuthenticationError(AppException):
    def __init__(self, detail: str = "Invalid credentials", error_code: str = "AUTHENTICATION_FAILED"):
        super().__init__(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=detail,
            error_code=error_code,
            headers={"WWW-Authenticate": "Bearer"},
        )


class TokenExpiredError(AuthenticationError):
    def __init__(self, detail: str = "Token has expired"):
        super().__init__(detail=detail, error_code="TOKEN_EXPIRED")


class TokenRevokedError(AuthenticationError):
    def __init__(self, detail: str = "Token has been revoked"):
        super().__init__(detail=detail, error_code="TOKEN_REVOKED")


class TokenReuseDetectedError(AuthenticationError):
    def __init__(self, detail: str = "Token reuse detected. All active sessions in family terminated"):
        super().__init__(detail=detail, error_code="TOKEN_REUSE_DETECTED")


class AuthorizationError(AppException):
    def __init__(self, detail: str = "Access forbidden", error_code: str = "FORBIDDEN"):
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail,
            error_code=error_code,
        )


class NotFoundError(AppException):
    def __init__(self, detail: str = "Resource not found", error_code: str = "NOT_FOUND"):
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=detail,
            error_code=error_code,
        )


class ConflictError(AppException):
    def __init__(self, detail: str = "Resource conflict", error_code: str = "CONFLICT"):
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            detail=detail,
            error_code=error_code,
        )


class ValidationError(AppException):
    def __init__(self, detail: str = "Validation failed", error_code: str = "VALIDATION_ERROR"):
        super().__init__(
            status_code=422,
            detail=detail,
            error_code=error_code,
        )


class RateLimitError(AppException):
    def __init__(self, detail: str = "Rate limit exceeded", error_code: str = "RATE_LIMIT_EXCEEDED"):
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            error_code=error_code,
        )


class SecurityError(AppException):
    def __init__(self, detail: str = "Security boundary violation", error_code: str = "SECURITY_VIOLATION"):
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail,
            error_code=error_code,
        )


class ConfigurationError(AppException):
    def __init__(self, detail: str = "Configuration error", error_code: str = "CONFIGURATION_ERROR"):
        super().__init__(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=detail,
            error_code=error_code,
        )


class ProviderError(AppException):
    """Base exception for external AI and search provider failures."""

    def __init__(
        self,
        detail: str = "External provider error",
        error_code: str = "PROVIDER_ERROR",
        status_code: int = status.HTTP_502_BAD_GATEWAY,
    ):
        super().__init__(status_code=status_code, detail=detail, error_code=error_code)


class ProviderConfigurationError(ProviderError):
    def __init__(self, detail: str = "Provider credentials or configuration missing"):
        super().__init__(
            detail=detail,
            error_code="PROVIDER_NOT_CONFIGURED",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


class ProviderAuthenticationError(ProviderError):
    def __init__(self, detail: str = "Provider authentication failed: Invalid credentials"):
        super().__init__(detail=detail, error_code="PROVIDER_AUTH_FAILED", status_code=status.HTTP_502_BAD_GATEWAY)


class ProviderQuotaError(ProviderError):
    def __init__(self, detail: str = "Provider quota or credit balance exhausted"):
        super().__init__(detail=detail, error_code="PROVIDER_QUOTA_EXHAUSTED", status_code=status.HTTP_502_BAD_GATEWAY)


class ProviderRateLimitError(ProviderError):
    def __init__(self, detail: str = "Provider rate limit exceeded. Please retry later"):
        super().__init__(detail=detail, error_code="PROVIDER_RATE_LIMITED", status_code=status.HTTP_429_TOO_MANY_REQUESTS)


class ProviderTimeoutError(ProviderError):
    def __init__(self, detail: str = "Provider request timed out"):
        super().__init__(detail=detail, error_code="PROVIDER_TIMEOUT", status_code=status.HTTP_504_GATEWAY_TIMEOUT)


class ProviderConnectionError(ProviderError):
    def __init__(self, detail: str = "Could not establish connection to external provider"):
        super().__init__(detail=detail, error_code="PROVIDER_CONNECTION_FAILED", status_code=status.HTTP_502_BAD_GATEWAY)

