"""Workspaces Pydantic Schemas."""

import re
import uuid
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


def slugify(text: str) -> str:
    """Convert text to URL-safe slug."""
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_-]+", "-", text)
    return text.strip("-")


class WorkspaceCreate(BaseModel):
    """Schema for creating a workspace."""
    name: str = Field(..., min_length=1, max_length=255)
    slug: Optional[str] = Field(default=None, max_length=100)
    organization_id: Optional[uuid.UUID] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        stripped = v.strip() if isinstance(v, str) else v
        if not stripped:
            raise ValueError("Workspace name cannot be empty or whitespace only")
        return stripped

    @field_validator("slug", mode="before")
    @classmethod
    def generate_slug_if_missing(cls, v: Optional[str], info) -> Optional[str]:
        if v and str(v).strip():
            return slugify(str(v))[:100]
        name = info.data.get("name") if hasattr(info, "data") else None
        if name and str(name).strip():
            return slugify(str(name))[:100]
        return None


class WorkspaceResponse(BaseModel):
    """Workspace response schema."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    organization_id: Optional[uuid.UUID] = None
    description: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    deleted_at: Optional[datetime] = None


class WorkspaceSettingsResponse(BaseModel):
    """Workspace metadata and the authenticated member's current Settings capabilities."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: Optional[str] = None
    created_at: datetime
    current_user_role: str
    can_update_settings: bool
    can_delete_workspace: bool


class WorkspaceUpdate(BaseModel):
    """Schema for updating/renaming a workspace."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = Field(default=None)

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        if not isinstance(v, str):
            raise ValueError("Workspace name must be a string")
        stripped = v.strip()
        if not stripped:
            raise ValueError("Workspace name cannot be empty or whitespace only")
        if len(stripped) > 255:
            raise ValueError("Workspace name exceeds maximum length of 255 characters")
        return stripped


class WorkspaceDeleteResponse(BaseModel):
    """Schema for workspace deletion response."""
    message: str = "Workspace deleted successfully"
    id: uuid.UUID


class WorkspaceMemberAddRequest(BaseModel):
    """Schema for adding a member to a workspace."""
    user_id: uuid.UUID
    role: str = Field(default="researcher", pattern="^(workspace_admin|researcher|viewer)$")


class WorkspaceMemberResponse(BaseModel):
    """Workspace member response schema."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    role: str
    created_at: datetime
