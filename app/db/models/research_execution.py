"""Durable Native execution configuration, attempts, and checkpoint metadata."""

import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, GUID

JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


class ResearchExecutionConfig(Base):
    """Immutable submission-time configuration used to assess resume compatibility."""

    __tablename__ = "research_execution_configs"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    engine_type: Mapped[str] = mapped_column(String(32), nullable=False)
    config_json: Mapped[Dict[str, Any]] = mapped_column(JSON_DOCUMENT, nullable=False)
    config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_execution_configs_ws_job",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_research_execution_configs_ws_id"),
        UniqueConstraint(
            "workspace_id", "research_job_id", "id",
            name="uq_research_execution_configs_ws_job_id",
        ),
        UniqueConstraint(
            "workspace_id", "research_job_id", name="uq_research_execution_configs_ws_job"
        ),
        CheckConstraint("schema_version = 1", name="ck_research_execution_configs_schema_v1"),
        CheckConstraint("engine_type = 'native'", name="ck_research_execution_configs_native"),
        CheckConstraint("length(config_sha256) = 64", name="ck_research_execution_configs_hash"),
    )


class ResearchExecutionCorpus(Base):
    """Immutable header distinguishing a captured empty corpus from legacy jobs."""

    __tablename__ = "research_execution_corpora"

    workspace_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    document_count: Mapped[int] = mapped_column(Integer, nullable=False)
    corpus_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_execution_corpora_ws_job",
            ondelete="RESTRICT",
        ),
        CheckConstraint("schema_version = 1", name="ck_research_execution_corpora_v1"),
        CheckConstraint("document_count >= 0", name="ck_research_execution_corpora_count"),
        CheckConstraint("length(corpus_sha256) = 64", name="ck_research_execution_corpora_hash"),
    )


class ResearchExecutionCorpusDocument(Base):
    """One immutable document identity in a job's captured research corpus."""

    __tablename__ = "research_execution_corpus_documents"

    workspace_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_execution_corpora.workspace_id", "research_execution_corpora.research_job_id"],
            name="fk_research_execution_corpus_documents_corpus",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_research_execution_corpus_documents_document",
            ondelete="RESTRICT",
        ),
        Index("ix_research_execution_corpus_documents_ws_document", "workspace_id", "document_id"),
    )


class ResearchExecutionAttempt(Base):
    """Durable attempt history; a running row is finalized once at termination."""

    __tablename__ = "research_execution_attempts"

    # The UUID is the attempt identity; fence_generation mirrors the existing
    # post-claim ResearchJob.attempt_count and is not an independent counter.
    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    fence_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    origin: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    celery_task_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_code: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    failure_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
        onupdate=func.now(),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_execution_attempts_ws_job",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_research_execution_attempts_ws_id"),
        UniqueConstraint(
            "workspace_id", "research_job_id", "id",
            name="uq_research_execution_attempts_ws_job_id",
        ),
        UniqueConstraint(
            "workspace_id", "research_job_id", "fence_generation",
            name="uq_research_execution_attempts_ws_job_generation",
        ),
        CheckConstraint("fence_generation >= 1", name="ck_research_execution_attempts_generation"),
        CheckConstraint(
            "origin IN ('initial', 'automatic_retry', 'manual_resume')",
            name="ck_research_execution_attempts_origin",
        ),
        CheckConstraint(
            "state IN ('running', 'completed', 'failed', 'cancelled', 'interrupted')",
            name="ck_research_execution_attempts_state",
        ),
        CheckConstraint(
            "(state = 'running' AND ended_at IS NULL) OR (state <> 'running' AND ended_at IS NOT NULL)",
            name="ck_research_execution_attempts_terminal_time",
        ),
        Index("ix_research_execution_attempts_ws_job_started", "workspace_id", "research_job_id", "started_at"),
        Index(
            "uq_research_execution_attempts_one_running_per_job",
            "workspace_id",
            "research_job_id",
            unique=True,
            postgresql_where=text("state = 'running'"),
            sqlite_where=text("state = 'running'"),
        ),
    )


class ResearchCheckpoint(Base):
    """Immutable complete stage output, retained with its producing attempt."""

    __tablename__ = "research_checkpoints"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    producing_attempt_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    execution_config_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    engine_type: Mapped[str] = mapped_column(String(32), nullable=False)
    completed_stage: Mapped[str] = mapped_column(String(32), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    pipeline_compatibility_version: Mapped[str] = mapped_column(String(64), nullable=False)
    execution_config_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_json: Mapped[Dict[str, Any]] = mapped_column(JSON_DOCUMENT, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_checkpoints_ws_job",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "producing_attempt_id"],
            ["research_execution_attempts.workspace_id", "research_execution_attempts.research_job_id", "research_execution_attempts.id"],
            name="fk_research_checkpoints_attempt",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "execution_config_id"],
            ["research_execution_configs.workspace_id", "research_execution_configs.research_job_id", "research_execution_configs.id"],
            name="fk_research_checkpoints_config",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_research_checkpoints_ws_id"),
        UniqueConstraint(
            "workspace_id", "research_job_id", "id",
            name="uq_research_checkpoints_ws_job_id",
        ),
        UniqueConstraint(
            "workspace_id", "research_job_id", "producing_attempt_id", "completed_stage",
            name="uq_research_checkpoints_attempt_stage",
        ),
        CheckConstraint("engine_type = 'native'", name="ck_research_checkpoints_native"),
        CheckConstraint("completed_stage IN ('evidence_ready', 'knowledge_ready', 'report_ready')", name="ck_research_checkpoints_stage"),
        CheckConstraint("schema_version = 1", name="ck_research_checkpoints_schema_v1"),
        CheckConstraint("payload_bytes BETWEEN 1 AND 8388608", name="ck_research_checkpoints_payload_size"),
        CheckConstraint("length(execution_config_sha256) = 64", name="ck_research_checkpoints_config_hash"),
        CheckConstraint("length(payload_sha256) = 64", name="ck_research_checkpoints_payload_hash"),
        Index("ix_research_checkpoints_ws_job_stage_created", "workspace_id", "research_job_id", "completed_stage", "created_at"),
        Index("ix_research_checkpoints_ws_job_attempt", "workspace_id", "research_job_id", "producing_attempt_id"),
        Index("ix_research_checkpoints_ws_job_config", "workspace_id", "research_job_id", "execution_config_id"),
    )


class ResearchAttemptCheckpointSource(Base):
    """Links a resumed attempt to the exact prior checkpoint it consumes."""

    __tablename__ = "research_attempt_checkpoint_sources"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    attempt_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    checkpoint_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "attempt_id"],
            ["research_execution_attempts.workspace_id", "research_execution_attempts.research_job_id", "research_execution_attempts.id"],
            name="fk_research_attempt_checkpoint_sources_attempt",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "checkpoint_id"],
            ["research_checkpoints.workspace_id", "research_checkpoints.research_job_id", "research_checkpoints.id"],
            name="fk_research_attempt_checkpoint_sources_checkpoint",
            ondelete="CASCADE",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_research_attempt_checkpoint_sources_ws_id"),
        UniqueConstraint(
            "workspace_id", "research_job_id", "attempt_id",
            name="uq_research_attempt_checkpoint_sources_attempt",
        ),
        Index("ix_research_attempt_checkpoint_sources_checkpoint", "workspace_id", "research_job_id", "checkpoint_id"),
    )


class ResearchResumeRequest(Base):
    """Immutable, workspace-scoped idempotency receipt for manual resume acceptance."""

    __tablename__ = "research_resume_requests"

    id: Mapped[uuid.UUID] = mapped_column(GUID(), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    research_job_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    idempotency_key_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    checkpoint_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    checkpoint_stage: Mapped[str] = mapped_column(String(32), nullable=False)
    checkpoint_created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    outbox_event_id: Mapped[uuid.UUID] = mapped_column(GUID(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id"],
            ["research_jobs.workspace_id", "research_jobs.id"],
            name="fk_research_resume_requests_ws_job",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "research_job_id", "checkpoint_id"],
            ["research_checkpoints.workspace_id", "research_checkpoints.research_job_id", "research_checkpoints.id"],
            name="fk_research_resume_requests_checkpoint",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["outbox_event_id"],
            ["outbox_events.id"],
            name="fk_research_resume_requests_outbox_event",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("workspace_id", "id", name="uq_research_resume_requests_ws_id"),
        UniqueConstraint(
            "workspace_id", "research_job_id", "user_id", "idempotency_key_sha256",
            name="uq_research_resume_requests_idempotency",
        ),
        CheckConstraint("length(idempotency_key_sha256) = 64", name="ck_research_resume_requests_key_hash"),
        CheckConstraint("length(request_fingerprint) = 64", name="ck_research_resume_requests_fingerprint"),
        CheckConstraint(
            "checkpoint_stage IN ('evidence_ready', 'knowledge_ready', 'report_ready')",
            name="ck_research_resume_requests_stage",
        ),
        Index("ix_research_resume_requests_ws_job_created", "workspace_id", "research_job_id", "created_at"),
    )

