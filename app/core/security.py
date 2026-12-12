"""Storm AI Security Utilities Module.

Provides Argon2id password hashing, JWT generation/validation,
cryptographically secure token generation, and encrypted token pair storage.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import argon2
from argon2 import exceptions as argon2_exceptions
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import jwt

from app.core.config import settings
from app.core.exceptions import AuthenticationError, TokenExpiredError

# Argon2id password hasher per Phase 2 security specifications
_hasher = argon2.PasswordHasher(
    time_cost=3,
    memory_cost=65536,  # 64 MB
    parallelism=4,
    hash_len=32,
    type=argon2.Type.ID,
)


def hash_password(password: str) -> str:
    """Hash a password using Argon2id."""
    if not password:
        raise ValueError("Password cannot be empty")
    return _hasher.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain password against an Argon2id hash."""
    if not plain_password or not hashed_password:
        return False
    try:
        return _hasher.verify(hashed_password, plain_password)
    except (argon2_exceptions.VerifyMismatchError, argon2_exceptions.VerificationError, argon2_exceptions.InvalidHash):
        return False


def create_access_token(
    subject: str,
    *,
    session_id: str,
    token_version: int,
    expires_delta: Optional[timedelta] = None,
) -> str:
    """Generate a signed JWT access token."""
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    payload: Dict[str, Any] = {
        "sub": subject,
        "sid": session_id,
        "tv": token_version,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "nbf": int(now.timestamp()),
        "iss": "storm-ai-platform",
        "aud": "storm-ai-api",
    }
    if not _is_uuid(subject) or not _is_uuid(session_id):
        raise ValueError("Access tokens require a valid session family claim")
    if isinstance(token_version, bool) or not isinstance(token_version, int) or token_version < 1:
        raise ValueError("Access tokens require a positive account token version")

    encoded_jwt = jwt.encode(
        payload,
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    return encoded_jwt


def decode_access_token(token: str) -> Dict[str, Any]:
    """Decode and validate a JWT access token."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            issuer="storm-ai-platform",
            audience="storm-ai-api",
            options={"require": ["exp", "iat", "sub", "iss", "aud", "sid", "tv"]},
        )
        if not isinstance(payload.get("sid"), str) or not _is_uuid(payload["sid"]):
            raise AuthenticationError("Invalid session claim")
        if not isinstance(payload.get("sub"), str) or not _is_uuid(payload["sub"]):
            raise AuthenticationError("Invalid subject claim")
        version = payload.get("tv")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise AuthenticationError("Invalid account token version claim")
        return payload
    except jwt.ExpiredSignatureError:
        raise TokenExpiredError("Access token has expired")
    except jwt.PyJWTError as e:
        raise AuthenticationError(f"Could not validate credentials: {str(e)}")


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def generate_secure_token() -> str:
    """Generate a cryptographically secure random token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Return the SHA-256 hash of a token string."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# Backward-compatible and standard aliases
decode_token = decode_access_token
generate_random_token = generate_secure_token

def _get_aesgcm_cipher() -> AESGCM:
    key_bytes = hashlib.sha256(settings.TOKEN_PAIR_ENCRYPTION_KEY.encode("utf-8")).digest()
    return AESGCM(key_bytes)


def encrypt_token_pair(access_token: str, refresh_token: str) -> str:
    """Encrypt a token pair for secure server-side storage during rotation grace period."""
    data = json.dumps({"access_token": access_token, "refresh_token": refresh_token}).encode("utf-8")
    aesgcm = _get_aesgcm_cipher()
    nonce = os.urandom(12)
    ciphertext = aesgcm.encrypt(nonce, data, None)
    payload = nonce + ciphertext
    return base64.b64encode(payload).decode("utf-8")


def decrypt_token_pair(encrypted_blob: str) -> Tuple[str, str]:
    """Decrypt a token pair during the 15-second grace window."""
    try:
        payload = base64.b64decode(encrypted_blob.encode("utf-8"))
        nonce = payload[:12]
        ciphertext = payload[12:]
        aesgcm = _get_aesgcm_cipher()
        decrypted = aesgcm.decrypt(nonce, ciphertext, None)
        data = json.loads(decrypted.decode("utf-8"))
        return data["access_token"], data["refresh_token"]
    except Exception as e:
        raise AuthenticationError(f"Failed to decrypt successor token pair: {str(e)}")


def _get_scoped_aesgcm_cipher(purpose: str) -> AESGCM:
    key_bytes = hashlib.sha256(
        f"{purpose}:{settings.TOKEN_PAIR_ENCRYPTION_KEY}".encode("utf-8")
    ).digest()
    return AESGCM(key_bytes)


def encrypt_scoped_payload(purpose: str, payload: Dict[str, Any]) -> str:
    """Encrypt a domain-separated JSON payload using AES-256-GCM with AAD binding."""
    data = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    aesgcm = _get_scoped_aesgcm_cipher(purpose)
    nonce = os.urandom(12)
    ciphertext = aesgcm.encrypt(nonce, data, purpose.encode("utf-8"))
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")


def decrypt_scoped_payload(purpose: str, token: str) -> Dict[str, Any]:
    """Decrypt and authenticate a domain-separated AES-256-GCM payload."""
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        if len(raw) < 13:
            raise ValueError("Token payload too short")
        nonce = raw[:12]
        ciphertext = raw[12:]
        aesgcm = _get_scoped_aesgcm_cipher(purpose)
        decrypted = aesgcm.decrypt(nonce, ciphertext, purpose.encode("utf-8"))
        data = json.loads(decrypted.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Invalid payload structure")
        return data
    except Exception as exc:
        raise AuthenticationError("Invalid or tampered security token") from exc


def to_base64url(s: str) -> str:
    """Encode string UTF-8 bytes to unpadded URL-safe base64."""
    return base64.urlsafe_b64encode(s.encode("utf-8")).decode("ascii").rstrip("=")


def get_derived_capability_key(secret_hex: str) -> bytes:
    """Derive domain-separated key for standard workspace capability tokens."""
    master = bytes.fromhex(secret_hex)
    return hmac.new(master, b"storm-capability-key:v1", hashlib.sha256).digest()


def get_derived_bootstrap_key(secret_hex: str) -> bytes:
    """Derive domain-separated key for workspace bootstrap assertions."""
    master = bytes.fromhex(secret_hex)
    return hmac.new(master, b"storm-bootstrap-key:v1", hashlib.sha256).digest()


def generate_workspace_capability(
    workspace_id: uuid.UUID,
    secret_hex: str,
    key_id: str = "v1",
    ttl_seconds: int = 300,
) -> Tuple[str, str, str, str]:
    """Generate (token, expiry_epoch_str, nonce, key_id) for PostgreSQL RLS."""
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    expiry_epoch = now_epoch + ttl_seconds
    expiry_str = str(expiry_epoch)
    nonce = secrets.token_hex(8)
    ws_str = str(workspace_id).lower()

    message = f"{key_id}:{ws_str}:{expiry_str}:{nonce}"
    cap_key = get_derived_capability_key(secret_hex)
    token = hmac.new(cap_key, message.encode("utf-8"), hashlib.sha256).hexdigest().lower()

    return token, expiry_str, nonce, key_id


def generate_bootstrap_assertion(
    owner_user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    name: str,
    slug: str,
    organization_id: Optional[uuid.UUID],
    description: Optional[str],
    secret_hex: str,
    key_id: str = "v1",
    ttl_seconds: int = 60,
) -> Tuple[str, int, str]:
    """Generate (assertion_token, expiry_epoch, nonce) for atomic workspace bootstrap.
    
    Canonical message structure (newline-separated):
    storm-bootstrap:v1
    key_id
    owner_user_id (lowercase uuid)
    workspace_id (lowercase uuid)
    name (unpadded base64url)
    slug
    org_id_str (lowercase uuid or explicit null sentinel '~null~')
    desc_str (unpadded base64url or explicit null sentinel '~null~')
    expiry_epoch
    nonce
    """
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    expiry_epoch = now_epoch + ttl_seconds
    nonce = secrets.token_hex(8)

    name_clean = name.strip()
    name_b64 = to_base64url(name_clean)
    desc_str = to_base64url(description) if description is not None else "~null~"
    org_str = str(organization_id).lower() if organization_id is not None else "~null~"

    message = (
        f"storm-bootstrap:v1\n"
        f"{key_id}\n"
        f"{str(owner_user_id).lower()}\n"
        f"{str(workspace_id).lower()}\n"
        f"{name_b64}\n"
        f"{slug}\n"
        f"{org_str}\n"
        f"{desc_str}\n"
        f"{expiry_epoch}\n"
        f"{nonce}"
    )

    boot_key = get_derived_bootstrap_key(secret_hex)
    token = hmac.new(boot_key, message.encode("utf-8"), hashlib.sha256).hexdigest().lower()

    return token, expiry_epoch, nonce


_ACCOUNT_KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def get_derived_account_context_key(secret_hex: str) -> bytes:
    """Derive domain-separated key for signed transaction-scoped account context."""
    master = bytes.fromhex(secret_hex)
    return hmac.new(master, b"storm-account-context-key:v1", hashlib.sha256).digest()


def validate_account_context_signing_config(
    *,
    secret_hex: Optional[str],
    key_id: str = "v1",
    ttl_seconds: int = 300,
) -> None:
    """Validate account-context HMAC secret format, key_id, TTL, and domain separation."""
    if not isinstance(secret_hex, str) or len(secret_hex) != 64:
        raise ValueError("Database RLS HMAC secret is unavailable or invalid")
    account_key = get_derived_account_context_key(secret_hex)
    workspace_key = get_derived_capability_key(secret_hex)
    bootstrap_key = get_derived_bootstrap_key(secret_hex)
    if account_key == workspace_key or account_key == bootstrap_key:
        raise ValueError("Account-context HMAC key derivation lacks domain separation")
    generate_account_authorization_context(
        user_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        token_version=1,
        secret_hex=secret_hex,
        key_id=key_id,
        ttl_seconds=ttl_seconds,
    )


def generate_account_authorization_context(
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    token_version: int,
    secret_hex: str,
    key_id: str = "v1",
    ttl_seconds: int = 300,
    max_expiry: Optional[datetime] = None,
) -> Dict[str, str]:
    """Generate signed, transaction-scoped account authorization GUCs for PostgreSQL RLS."""
    if not isinstance(secret_hex, str) or len(secret_hex) != 64:
        raise ValueError("Database RLS HMAC secret is unavailable or invalid")
    if isinstance(token_version, bool) or not isinstance(token_version, int) or token_version < 1:
        raise ValueError("token_version must be a positive integer")
    if not _ACCOUNT_KEY_ID_PATTERN.fullmatch(key_id):
        raise ValueError("key_id contains invalid characters")
    if ttl_seconds < 1 or ttl_seconds > 86400:
        raise ValueError("ttl_seconds must be between 1 and 86400")

    now_epoch = int(datetime.now(timezone.utc).timestamp())
    expiry_epoch = now_epoch + ttl_seconds
    if max_expiry is not None:
        max_epoch = int(max_expiry.astimezone(timezone.utc).timestamp())
        expiry_epoch = min(expiry_epoch, max_epoch)
    if expiry_epoch <= now_epoch:
        raise AuthenticationError("Authenticated session has expired")

    nonce = secrets.token_hex(8)
    user_str = str(user_id).lower()
    session_str = str(session_id).lower()
    tv_str = str(token_version)
    expiry_str = str(expiry_epoch)

    message = (
        f"storm-account-context:v1:{key_id}:{user_str}:"
        f"{session_str}:{tv_str}:{expiry_str}:{nonce}"
    )
    account_key = get_derived_account_context_key(secret_hex)
    token = hmac.new(account_key, message.encode("utf-8"), hashlib.sha256).hexdigest().lower()

    return {
        "user_id": user_str,
        "session_id": session_str,
        "token_version": tv_str,
        "token": token,
        "expiry": expiry_str,
        "nonce": nonce,
        "key_id": key_id,
    }

