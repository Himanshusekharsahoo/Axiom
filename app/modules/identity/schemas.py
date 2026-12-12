"""Identity and Authentication Pydantic Schemas."""

import unicodedata
import uuid
from datetime import datetime
from typing import List, Literal, Optional
import email_validator
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictInt, field_validator, model_validator

# Enable .local domain support for local development environments (e.g., admin@axiom.local)
if "local" in email_validator.SPECIAL_USE_DOMAIN_NAMES:
    email_validator.SPECIAL_USE_DOMAIN_NAMES.remove("local")


class UserRegisterRequest(BaseModel):
    """Schema for user registration."""
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128, description="Password must be between 8 and 128 characters")
    full_name: Optional[str] = Field(default=None, max_length=255)


class UserLoginRequest(BaseModel):
    """Schema for user authentication."""
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class TokenResponse(BaseModel):
    """Schema for token authentication response."""
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class RefreshTokenRequest(BaseModel):
    """Schema for refresh token submission."""
    refresh_token: str = Field(..., min_length=1, description="Refresh token string")


class LogoutRequest(BaseModel):
    """Schema for logging out with a refresh token."""
    refresh_token: str = Field(..., min_length=1, description="Refresh token string")


class LogoutResponse(BaseModel):
    """Schema for logout confirmation response."""
    message: str = "Successfully logged out"


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class SecurityMutationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str


class SessionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: uuid.UUID
    is_current: bool
    created_at: datetime = Field(description="Earliest retained token-record creation time for this family")
    last_refreshed_at: datetime = Field(description="Creation time of the active refresh-token head; not general user activity")
    expires_at: datetime
    client_label: Optional[str] = None


class SessionListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[SessionItem]
    total: int
    limit: int
    offset: int
    has_more: bool
    truncated: bool
    next_offset: Optional[int] = None


class UserPreferencesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    theme_preference: Optional[Literal["light", "dark", "system"]] = None
    max_search_results: Optional[StrictInt] = Field(default=None, ge=3, le=30)
    max_perspective_count: Optional[StrictInt] = Field(default=None, ge=1, le=8)

    @model_validator(mode="after")
    def require_nonempty_nonnull_update(self):
        if not self.model_fields_set:
            raise ValueError("At least one preference must be provided")
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Preference values cannot be null")
        return self


class UserPreferencesResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["appearance", "research", "all"]


class UserPreferencesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    theme_preference: Literal["light", "dark", "system"]
    max_search_results: int
    max_perspective_count: int
    is_persisted: bool
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class SessionRevocationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: uuid.UUID
    revoked_current: bool
    message: str


class LogoutAllResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessions_revoked: int
    message: str


class UserResponse(BaseModel):
    """Public user profile schema."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: Optional[str] = None
    is_active: bool
    is_verified: bool
    created_at: datetime


_DISALLOWED_NAME_CHAR_CATEGORIES = frozenset({"Cc", "Zl", "Zp"})
_DISALLOWED_BIDI_CONTROLS = frozenset({
    "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
})


class UserProfileUpdateRequest(BaseModel):
    """Allowlisted schema for updating the authenticated user's display name."""
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., description="Updated display name (1 to 255 characters after trimming)")

    @field_validator("full_name")
    @classmethod
    def validate_and_normalize_full_name(cls, value: str) -> str:
        for ch in value:
            if ch in _DISALLOWED_BIDI_CONTROLS or unicodedata.category(ch) in _DISALLOWED_NAME_CHAR_CATEGORIES:
                raise ValueError("Display name contains unsupported control characters")

        normalized = value.strip()
        if not normalized:
            raise ValueError("Display name cannot be empty or whitespace only")
        if len(normalized) > 255:
            raise ValueError("Display name must not exceed 255 characters")
        return normalized


AuthMethod = Literal["password", "google"]


class LinkedGoogleIdentitySummary(BaseModel):
    """Read-only summary of a linked Google identity without sensitive identifiers."""
    model_config = ConfigDict(extra="forbid")

    email: Optional[str] = None
    email_verified: bool


class AccountSecurityResponse(BaseModel):
    """Authoritative read-only summary of configured account authentication methods."""
    model_config = ConfigDict(extra="forbid")

    has_password: bool
    google_linked: bool
    auth_methods: List[AuthMethod]
    google: Optional[LinkedGoogleIdentitySummary] = None


class GoogleAuthorizeRequest(BaseModel):
    """Schema for initiating Google OAuth 2.0 / OIDC authorization flow."""
    mode: Literal["signin", "signup"] = "signin"
    redirect_uri: Optional[str] = Field(default=None, max_length=512)
    return_to: Optional[str] = Field(default="/workspaces", max_length=512)


class GoogleAuthorizeResponse(BaseModel):
    """Schema returned when initiating Google OAuth 2.0 flow."""
    authorization_url: str
    state: str
    state_token: str
    expires_in: int


class GoogleCallbackRequest(BaseModel):
    """Schema for completing Google OAuth 2.0 authorization code exchange."""
    code: str = Field(..., min_length=1, max_length=2048)
    state: str = Field(..., min_length=1, max_length=512)
    state_token: str = Field(..., min_length=1, max_length=4096)


class GoogleLinkRequest(BaseModel):
    """Schema for securely linking a verified Google identity to an existing account."""
    link_token: str = Field(..., min_length=1, max_length=4096)
    password: str = Field(..., min_length=1, max_length=128)
