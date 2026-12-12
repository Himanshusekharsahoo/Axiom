"""Typed transport contract for PostgreSQL-issued worker execution tickets.

Python treats the signature as opaque: the database owns signing and
verification. This model validates the versioned claims returned by that
trusted issuer and keeps the bearer string redacted from object reprs.
"""

from __future__ import annotations

import json
import re
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


class WorkerExecutionCapabilityClaims(BaseModel):
    model_config = ConfigDict(frozen=True, populate_by_name=True)

    version: Literal[1] = Field(alias="v")
    audience: Literal["storm_worker"] = Field(alias="aud")
    purpose: Literal["research_job", "document_ingest", "document_cleanup", "notification_delivery"]
    workspace_id: UUID
    project_id: Optional[UUID] = None
    job_id: Optional[UUID]
    document_id: Optional[UUID]
    cleanup_operation_id: Optional[UUID] = None
    delivery_id: Optional[UUID] = None
    activity_event_id: Optional[UUID] = None
    event_id: UUID
    generation: Optional[int]
    origin: Literal[
        "initial",
        "automatic_retry",
        "manual_resume",
        "document_ingest",
        "document_cleanup",
        "notification_delivery",
    ]
    task_id: UUID
    config_id: Optional[UUID] = None
    config_sha256: Optional[str] = None
    issued_at: int = Field(alias="iat", ge=0)
    expires_at: int = Field(alias="exp", ge=1)
    nonce: str = Field(pattern=r"^[0-9a-f]{16}$")
    key_id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")

    @model_validator(mode="after")
    def validate_purpose_shape(self) -> "WorkerExecutionCapabilityClaims":
        if self.expires_at <= self.issued_at:
            raise ValueError("worker capability expiry must follow issuance")
        if self.purpose == "notification_delivery":
            if (
                self.project_id is not None
                or self.job_id is not None
                or self.document_id is not None
                or self.cleanup_operation_id is not None
                or self.delivery_id is None
                or self.activity_event_id is None
                or self.generation is None
                or self.generation < 1
            ):
                raise ValueError(
                    "notification-delivery capability must identify one delivery operation, "
                    "activity event, and positive generation"
                )
            if self.origin != "notification_delivery" or self.config_id is not None or self.config_sha256 is not None:
                raise ValueError("notification-delivery capability has incompatible scope")
            return self

        if self.project_id is None or self.delivery_id is not None or self.activity_event_id is not None:
            raise ValueError("workspace worker capability requires project_id and cannot carry notification scope")

        if self.purpose == "research_job":
            if self.job_id is None or self.document_id is not None or self.cleanup_operation_id is not None or self.generation is None:
                raise ValueError("research capability must identify one job and generation")
            if self.origin not in ("initial", "automatic_retry", "manual_resume"):
                raise ValueError("research capability has an incompatible origin")
            if (self.config_id is None) != (self.config_sha256 is None):
                raise ValueError("configuration identity and digest must appear together")
            if self.config_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", self.config_sha256):
                raise ValueError("configuration digest is malformed")
        elif self.purpose == "document_ingest":
            if (
                self.document_id is None
                or self.job_id is not None
                or self.generation is None
                or self.generation < 1
                or self.cleanup_operation_id is not None
            ):
                raise ValueError("document-ingestion capability must identify one document and positive generation")
            if self.origin != "document_ingest" or self.config_id is not None or self.config_sha256 is not None:
                raise ValueError("document-ingestion capability has incompatible scope")
        elif (
            self.document_id is None
            or self.cleanup_operation_id is None
            or self.job_id is not None
            or self.generation is not None
        ):
            raise ValueError("document-cleanup capability must identify one cleanup operation and document")
        elif self.origin != "document_cleanup" or self.config_id is not None or self.config_sha256 is not None:
            raise ValueError("document-cleanup capability cannot carry research configuration scope")
        return self


class WorkerExecutionCapability(BaseModel):
    """Opaque signed ticket plus its database-issued, typed public claims."""

    model_config = ConfigDict(frozen=True)

    claims: WorkerExecutionCapabilityClaims
    token: SecretStr

    @classmethod
    def from_database_ticket(cls, token: str) -> "WorkerExecutionCapability":
        if not isinstance(token, str) or len(token) > 16384:
            raise ValueError("worker capability ticket has an invalid size")
        payload_hex, separator, signature = token.partition(".")
        if not separator or not re.fullmatch(r"[0-9a-f]+", payload_hex) or len(payload_hex) % 2:
            raise ValueError("worker capability ticket is malformed")
        if not re.fullmatch(r"[0-9a-f]{64}", signature):
            raise ValueError("worker capability signature is malformed")
        payload = json.loads(bytes.fromhex(payload_hex).decode("utf-8"))
        claims = WorkerExecutionCapabilityClaims.model_validate(payload)
        return cls(claims=claims, token=SecretStr(token))
