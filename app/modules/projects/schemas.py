"""Projects Pydantic Schemas."""

import uuid
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ProjectCreate(BaseModel):
    """Schema for project creation."""
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        stripped = v.strip() if isinstance(v, str) else v
        if not stripped:
            raise ValueError("Project name cannot be empty or whitespace only")
        return stripped


class ProjectUpdate(BaseModel):
    """Schema for partial project updates (PATCH)."""
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            raise ValueError("Project name cannot be null")
        stripped = v.strip()
        if not stripped:
            raise ValueError("Project name cannot be empty or whitespace only")
        return stripped

    @model_validator(mode="after")
    def validate_non_empty_patch(self) -> "ProjectUpdate":
        if "name" not in self.model_fields_set and "description" not in self.model_fields_set:
            raise ValueError("At least one editable field ('name' or 'description') must be provided")
        return self


class ProjectDeleteResponse(BaseModel):
    """Schema for project soft-delete response."""
    message: str = "Project deleted successfully"
    id: uuid.UUID


class ProjectResponse(BaseModel):
    """Project response schema."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    description: Optional[str] = None
    created_at: datetime
    updated_at: datetime
