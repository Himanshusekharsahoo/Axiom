"""Google OAuth 2.0 / OpenID Connect Verification & State Management."""

import asyncio
import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from app.core.config import settings
from app.core.exceptions import (
    AuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderTimeoutError,
    ValidationError,
)
from app.core.security import decrypt_scoped_payload, encrypt_scoped_payload
from app.services.event_stream import get_async_redis_client

logger = logging.getLogger("storm_ai.auth.google")

GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GOOGLE_JWKS_URI = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_VALID_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
GOOGLE_ALLOWED_ALGORITHMS = ["RS256", "ES256"]

_OAUTH_STATE_PURPOSE = "google-oauth-state-v1"
_OAUTH_LINK_PURPOSE = "google-oauth-link-v1"

# Process-local replay cache fallback when Redis is unavailable (e.g. unit tests or offline dev)
_local_consumed_jtis: Dict[str, float] = {}
_local_jti_lock = asyncio.Lock()


@dataclass(frozen=True)
class GoogleUserClaims:
    """Verified identity claims extracted from a Google OIDC ID token."""

    sub: str
    email: str
    email_verified: bool
    full_name: Optional[str] = None


@dataclass(frozen=True)
class GoogleAuthInitResult:
    """Result of initiating a Google OAuth 2.0 authorization request."""

    authorization_url: str
    state: str
    state_token: str
    expires_in: int


def sanitize_return_to(target: Optional[str]) -> str:
    """Validate that return_to is a safe internal path to prevent open redirects."""
    if not target or not isinstance(target, str):
        return "/workspaces"
    cleaned = target.strip()
    if (
        not cleaned.startswith("/")
        or cleaned.startswith("//")
        or cleaned.startswith("/\\")
        or re.match(r"^[a-zA-Z][a-zA-Z\d+\-.]*:", cleaned)
    ):
        return "/workspaces"
    return cleaned


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


async def _consume_jti(scope: str, jti: str, ttl_seconds: int) -> bool:
    """Consume a single-use token identifier atomically. Returns False if already used."""
    redis_key = f"axiom:oauth:{scope}:{jti}"
    try:
        redis_client = get_async_redis_client()
        try:
            acquired = await asyncio.wait_for(
                redis_client.set(redis_key, "1", ex=max(ttl_seconds, 1), nx=True),
                timeout=1.5,
            )
            return bool(acquired)
        finally:
            await redis_client.aclose()
    except Exception:
        # Redis may be offline in unit test or local dev setups; enforce replay protection locally.
        now = time.monotonic()
        async with _local_jti_lock:
            expired = [k for k, exp_ts in _local_consumed_jtis.items() if exp_ts <= now]
            for k in expired:
                _local_consumed_jtis.pop(k, None)
            if redis_key in _local_consumed_jtis:
                return False
            _local_consumed_jtis[redis_key] = now + max(ttl_seconds, 1)
            return True


class GoogleOAuthClient:
    """Handles Google OAuth 2.0 Authorization Code + OIDC ID token verification."""

    def __init__(self) -> None:
        self._jwks_keys: List[Dict[str, Any]] = []
        self._jwks_expires_at: float = 0.0
        self._jwks_lock = asyncio.Lock()

    @staticmethod
    def is_configured() -> bool:
        return bool(
            settings.GOOGLE_OAUTH_CLIENT_ID
            and settings.GOOGLE_OAUTH_CLIENT_ID.strip()
            and settings.GOOGLE_OAUTH_CLIENT_SECRET
            and settings.GOOGLE_OAUTH_CLIENT_SECRET.strip()
            and "replace-with-" not in settings.GOOGLE_OAUTH_CLIENT_ID
            and "replace-with-" not in settings.GOOGLE_OAUTH_CLIENT_SECRET
        )

    def require_configured(self) -> None:
        if not self.is_configured():
            raise ProviderConfigurationError(
                "Google Sign-In is not configured on this server."
            )

    @staticmethod
    def get_allowed_redirect_uris() -> List[str]:
        allowed = [
            uri.strip().rstrip("/")
            for uri in settings.GOOGLE_OAUTH_ALLOWED_REDIRECT_URIS
            if uri and uri.strip()
        ]
        if settings.GOOGLE_OAUTH_REDIRECT_URI and settings.GOOGLE_OAUTH_REDIRECT_URI.strip():
            primary = settings.GOOGLE_OAUTH_REDIRECT_URI.strip().rstrip("/")
            if primary not in allowed:
                allowed.insert(0, primary)
        return allowed

    def resolve_redirect_uri(self, requested_redirect_uri: Optional[str]) -> str:
        allowed = self.get_allowed_redirect_uris()
        if not allowed:
            raise ProviderConfigurationError("No Google OAuth redirect URI is allowlisted.")

        if not requested_redirect_uri:
            return settings.GOOGLE_OAUTH_REDIRECT_URI or allowed[0]

        normalized = requested_redirect_uri.strip().rstrip("/")
        parsed = urlsplit(normalized)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValidationError("Invalid OAuth redirect URI", error_code="INVALID_REDIRECT_URI")

        if settings.is_production and parsed.scheme != "https":
            raise ValidationError(
                "HTTPS is required for OAuth redirect URIs in production",
                error_code="INVALID_REDIRECT_URI",
            )

        if normalized not in allowed:
            raise ValidationError(
                "Redirect URI is not in the configured allowlist",
                error_code="INVALID_REDIRECT_URI",
            )
        return normalized

    def create_authorization_request(
        self,
        *,
        mode: str = "signin",
        redirect_uri: Optional[str] = None,
        return_to: Optional[str] = None,
    ) -> GoogleAuthInitResult:
        """Create a Google OAuth 2.0 authorization URL with state, nonce, and PKCE."""
        self.require_configured()
        resolved_redirect = self.resolve_redirect_uri(redirect_uri)
        safe_return_to = sanitize_return_to(return_to)
        ttl = max(60, int(settings.GOOGLE_OAUTH_STATE_TTL_SECONDS))

        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(48)
        code_challenge = _pkce_challenge(code_verifier)
        now_epoch = int(time.time())

        state_token = encrypt_scoped_payload(
            _OAUTH_STATE_PURPOSE,
            {
                "jti": uuid.uuid4().hex,
                "state": state,
                "nonce": nonce,
                "code_verifier": code_verifier,
                "redirect_uri": resolved_redirect,
                "mode": "signup" if mode == "signup" else "signin",
                "return_to": safe_return_to,
                "iat": now_epoch,
                "exp": now_epoch + ttl,
            },
        )

        params = {
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": resolved_redirect,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "access_type": "online",
            "prompt": "select_account",
        }
        return GoogleAuthInitResult(
            authorization_url=f"{GOOGLE_AUTH_ENDPOINT}?{urlencode(params)}",
            state=state,
            state_token=state_token,
            expires_in=ttl,
        )

    async def verify_and_consume_state(self, state_token: str, state: str) -> Dict[str, Any]:
        """Validate encrypted state_token, expiration, CSRF state match, and single-use jti."""
        if not state_token or not state:
            raise AuthenticationError(
                "Missing OAuth state or transaction token",
                error_code="INVALID_OAUTH_STATE",
            )

        try:
            payload = decrypt_scoped_payload(_OAUTH_STATE_PURPOSE, state_token)
        except AuthenticationError:
            raise AuthenticationError(
                "Invalid or expired OAuth state",
                error_code="INVALID_OAUTH_STATE",
            )

        expected_state = payload.get("state")
        exp = payload.get("exp")
        jti = payload.get("jti")
        if (
            not isinstance(expected_state, str)
            or not isinstance(exp, int)
            or not isinstance(jti, str)
        ):
            raise AuthenticationError("Malformed OAuth state", error_code="INVALID_OAUTH_STATE")

        now_epoch = int(time.time())
        if exp < now_epoch:
            raise AuthenticationError(
                "OAuth authentication session has expired. Please try again.",
                error_code="OAUTH_STATE_EXPIRED",
            )

        if not hmac.compare_digest(state, expected_state):
            raise AuthenticationError(
                "OAuth state mismatch detected",
                error_code="INVALID_OAUTH_STATE",
            )

        remaining_ttl = max(exp - now_epoch, 1)
        if not await _consume_jti("state", jti, remaining_ttl):
            raise AuthenticationError(
                "OAuth state has already been consumed",
                error_code="OAUTH_STATE_REPLAYED",
            )

        return payload

    async def exchange_code_for_tokens(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> Dict[str, Any]:
        """Exchange Google authorization code for OAuth tokens using client_secret + PKCE."""
        self.require_configured()
        if not code or not code.strip():
            raise AuthenticationError(
                "Missing Google authorization code",
                error_code="OAUTH_CODE_MISSING",
            )

        form_data = {
            "code": code.strip(),
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        }

        try:
            async with httpx.AsyncClient(timeout=settings.GOOGLE_OAUTH_REQUEST_TIMEOUT) as client:
                response = await client.post(
                    GOOGLE_TOKEN_ENDPOINT,
                    data=form_data,
                    headers={"Accept": "application/json"},
                )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Google authentication service timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderConnectionError("Unable to reach Google authentication service") from exc

        if response.status_code != 200:
            logger.warning(
                "Google token exchange rejected with HTTP status %s",
                response.status_code,
            )
            raise AuthenticationError(
                "Google authorization failed or expired. Please try again.",
                error_code="OAUTH_TOKEN_EXCHANGE_FAILED",
            )

        try:
            token_payload = response.json()
        except ValueError as exc:
            raise AuthenticationError(
                "Invalid response received from Google token endpoint",
                error_code="OAUTH_TOKEN_EXCHANGE_FAILED",
            ) from exc

        if not isinstance(token_payload, dict) or not token_payload.get("id_token"):
            raise AuthenticationError(
                "Google response did not include an OpenID Connect ID token",
                error_code="OAUTH_ID_TOKEN_MISSING",
            )

        return token_payload

    async def _get_jwks_keys(self, *, force_refresh: bool = False) -> List[Dict[str, Any]]:
        now = time.monotonic()
        if not force_refresh and self._jwks_keys and now < self._jwks_expires_at:
            return self._jwks_keys

        async with self._jwks_lock:
            now = time.monotonic()
            if not force_refresh and self._jwks_keys and now < self._jwks_expires_at:
                return self._jwks_keys

            try:
                async with httpx.AsyncClient(timeout=settings.GOOGLE_OAUTH_REQUEST_TIMEOUT) as client:
                    response = await client.get(
                        GOOGLE_JWKS_URI,
                        headers={"Accept": "application/json"},
                    )
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError("Google JWKS verification service timed out") from exc
            except httpx.HTTPError as exc:
                raise ProviderConnectionError("Unable to fetch Google public verification keys") from exc

            if response.status_code != 200:
                raise ProviderConnectionError("Google public verification keys unavailable")

            data = response.json()
            keys = data.get("keys") if isinstance(data, dict) else None
            if not isinstance(keys, list) or not keys:
                raise AuthenticationError(
                    "Invalid JWKS key set returned by Google",
                    error_code="INVALID_ID_TOKEN",
                )

            max_age = 300
            cache_control = response.headers.get("cache-control", "")
            match = re.search(r"max-age=(\d+)", cache_control)
            if match:
                max_age = max(30, min(int(match.group(1)), 3600))

            self._jwks_keys = keys
            self._jwks_expires_at = time.monotonic() + max_age
            return self._jwks_keys

    async def _find_signing_key(self, token: str) -> jwt.PyJWK:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Invalid Google ID token header", error_code="INVALID_ID_TOKEN") from exc

        kid = header.get("kid")
        alg = header.get("alg")
        if alg not in GOOGLE_ALLOWED_ALGORITHMS:
            raise AuthenticationError(
                "Unsupported Google ID token signing algorithm",
                error_code="INVALID_ID_TOKEN",
            )

        keys = await self._get_jwks_keys(force_refresh=False)
        for jwk_dict in keys:
            if not kid or jwk_dict.get("kid") == kid:
                try:
                    return jwt.PyJWK.from_dict(jwk_dict)
                except jwt.PyJWTError:
                    continue

        # Key rotation fallback: refresh JWKS once if kid was not found in cache
        keys = await self._get_jwks_keys(force_refresh=True)
        for jwk_dict in keys:
            if not kid or jwk_dict.get("kid") == kid:
                try:
                    return jwt.PyJWK.from_dict(jwk_dict)
                except jwt.PyJWTError:
                    continue

        raise AuthenticationError(
            "Unable to verify Google ID token signature key",
            error_code="INVALID_ID_TOKEN",
        )

    async def verify_id_token(self, id_token: str, expected_nonce: str) -> GoogleUserClaims:
        """Verify Google OIDC ID token signature, issuer, audience, expiry, nonce, and verified email."""
        self.require_configured()
        if not id_token or not expected_nonce:
            raise AuthenticationError("Missing Google ID token or nonce", error_code="INVALID_ID_TOKEN")

        signing_key = await self._find_signing_key(id_token)
        try:
            claims = jwt.decode(
                id_token,
                signing_key.key,
                algorithms=GOOGLE_ALLOWED_ALGORITHMS,
                audience=settings.GOOGLE_OAUTH_CLIENT_ID,
                issuer=GOOGLE_VALID_ISSUERS,
                leeway=30,
                options={
                    "require": ["exp", "iat", "iss", "aud", "sub", "nonce"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError(
                "Google ID token has expired",
                error_code="INVALID_ID_TOKEN",
            ) from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationError(
                f"Invalid Google ID token: {str(exc)}",
                error_code="INVALID_ID_TOKEN",
            ) from exc

        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, expected_nonce):
            raise AuthenticationError(
                "Invalid Google ID token nonce",
                error_code="INVALID_OAUTH_NONCE",
            )

        sub = claims.get("sub")
        email = claims.get("email")
        email_verified = claims.get("email_verified")
        if not isinstance(sub, str) or not sub.strip():
            raise AuthenticationError("Google ID token missing subject", error_code="INVALID_ID_TOKEN")
        if not isinstance(email, str) or not email.strip():
            raise AuthenticationError("Google ID token missing email", error_code="INVALID_ID_TOKEN")
        if email_verified is not True:
            raise AuthenticationError(
                "Google account email address must be verified",
                error_code="UNVERIFIED_GOOGLE_EMAIL",
            )

        full_name_raw = claims.get("name")
        full_name = full_name_raw.strip()[:255] if isinstance(full_name_raw, str) and full_name_raw.strip() else None

        return GoogleUserClaims(
            sub=sub.strip(),
            email=email.strip().lower(),
            email_verified=True,
            full_name=full_name,
        )

    @staticmethod
    def create_link_token(
        *,
        user_id: uuid.UUID,
        provider_subject: str,
        provider_email: str,
    ) -> str:
        ttl = max(60, int(settings.GOOGLE_OAUTH_LINK_TTL_SECONDS))
        now_epoch = int(time.time())
        return encrypt_scoped_payload(
            _OAUTH_LINK_PURPOSE,
            {
                "jti": uuid.uuid4().hex,
                "user_id": str(user_id),
                "provider": "google",
                "provider_subject": provider_subject,
                "provider_email": provider_email,
                "iat": now_epoch,
                "exp": now_epoch + ttl,
            },
        )

    @staticmethod
    async def verify_and_consume_link_token(link_token: str) -> Dict[str, Any]:
        if not link_token:
            raise AuthenticationError(
                "Missing account linking token",
                error_code="INVALID_LINK_TOKEN",
            )

        try:
            payload = decrypt_scoped_payload(_OAUTH_LINK_PURPOSE, link_token)
        except AuthenticationError as exc:
            raise AuthenticationError(
                "Invalid or expired account linking session",
                error_code="INVALID_LINK_TOKEN",
            ) from exc

        exp = payload.get("exp")
        jti = payload.get("jti")
        user_id = payload.get("user_id")
        provider_subject = payload.get("provider_subject")
        if (
            not isinstance(exp, int)
            or not isinstance(jti, str)
            or not isinstance(user_id, str)
            or not isinstance(provider_subject, str)
        ):
            raise AuthenticationError("Malformed account linking token", error_code="INVALID_LINK_TOKEN")

        now_epoch = int(time.time())
        if exp < now_epoch:
            raise AuthenticationError(
                "Account linking session has expired. Please sign in with Google again.",
                error_code="LINK_TOKEN_EXPIRED",
            )

        remaining_ttl = max(exp - now_epoch, 1)
        if not await _consume_jti("link", jti, remaining_ttl):
            raise AuthenticationError(
                "Account linking token has already been used",
                error_code="LINK_TOKEN_REPLAYED",
            )

        return payload


google_oauth_client = GoogleOAuthClient()
