"""Storm AI Celery Research Execution Tasks.

Coordinates isolated research execution using StormEngineAdapter,
enforces explicit job state transitions, captures live progress events
via AdapterCallbackBridge into Redis Streams, provides periodic worker
heartbeat updates, and transactionally persists results, citations, and
durable artifacts.
"""

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse
from billiard.exceptions import SoftTimeLimitExceeded
from celery.exceptions import Retry
from sqlalchemy import case, delete, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.worker_capability import WorkerExecutionCapability
from app.core.exceptions import (
    ResearchExecutionCapacityDeferred,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    SecurityError,
)
from app.db.models.artifacts import ResearchArtifact
from app.db.models.citations import Citation
from app.db.models.documents import Document, DocumentChunk
from app.db.models.research_execution import ResearchExecutionCorpus, ResearchExecutionCorpusDocument
from app.db.models.outbox import OutboxEvent
from app.db.models.research import ResearchJob
from app.db.session import (
    bind_worker_execution_capability,
    get_bound_worker_execution_capability,
    get_session_factory,
    reset_worker_execution_capability,
    require_worker_execution_scope,
    set_workspace_context,
)
from app.services.chunking import DeterministicChunker
from app.services.document_extractors import DocumentExtractionError, extract_document_text
from app.services.providers.embedding_provider import get_embedding_provider
from app.services.storage import DocumentStorageService
from app.modules.documents.cleanup_execution import execute_document_cleanup
from app.modules.activity import (
    ActivityActorType, ActivityCategory, ActivityEventInput, ActivityEventType,
    ActivityResourceType, append_activity_event, research_display_label, stable_activity_key,
)
from app.services.event_stream import (
    EventStreamService,
    EventType,
    get_async_redis_client,
    get_sync_redis_client,
)
from app.worker.celery_app import celery_app
from app.engine.native.orchestrator import (
    NativeResearchOrchestrator,
    NativeResearchRequest,
    NativeResearchResult,
    ResearchExecutionContext,
)
from app.engine.native.orchestrator.checkpoint_contracts import (
    NATIVE_PIPELINE_COMPATIBILITY_VERSION,
    ResearchCheckpointEnvelope,
    ResearchExecutionConfigSnapshot,
)
from app.engine.native.orchestrator.models import (
    CheckpointAuthorizationError,
    CheckpointCompatibilityError,
    CheckpointOwnershipLostError,
    CheckpointPersistenceError,
    OrchestratorCancellationError,
)
from app.modules.research.checkpoint_repository import (
    CheckpointIntegrityError,
    CheckpointPublisher,
    CheckpointRepository,
    ExecutionAttemptRecorder,
    ExecutionFenceLost,
    PersistenceAuthorizationError,
    PersistenceConflict,
)
from app.engine.native.planning.models import ResearchSourceMode, RetrievalBudget
from app.services.providers.openai_provider import OpenAIProvider
from app.services.providers.tavily_provider import TavilySearchProvider

from app.engine.contracts import (
    EngineExecutionError,
    EngineType,
    ResearchRequest,
    ResearchResult,
)
from app.engine.harness.deterministic_engine import DeterministicResearchEngine

logger = logging.getLogger("storm_ai.worker")


def get_engine_adapter(engine_type_str: str = "native") -> Any:
    """Deprecated legacy adapter accessor. Retired in Phase E8-I."""
    raise EngineExecutionError(
        f"Legacy research engine adapter has been retired. Engine '{engine_type_str}' is no longer supported for execution."
    )


def sanitize_error_message(error_str: str) -> str:
    """Sanitize error messages removing API keys, file paths, and raw system traces."""
    if not error_str:
        return "Unknown research execution error"

    # Dispatch tickets and retry credentials are bearer secrets and must never reach job errors/logs.
    error_str = re.sub(r"[0-9a-f]{32,}\.[0-9a-f]{64}", "[REDACTED_WORKER_CAPABILITY]", error_str)
    error_str = re.sub(
        r"(?i)(retry_credential|pending_ingestion_retry_token_hash)\s*[=:]\s*['\"]?[0-9a-f]{64}['\"]?",
        r"\1=[REDACTED]",
        error_str,
    )

    # Redact OpenAI / Anthropic / Azure API keys
    sanitized = re.sub(r"sk-[a-zA-Z0-9_-]{15,}", "[REDACTED_API_KEY]", error_str)
    # Redact Tavily API keys
    sanitized = re.sub(r"tvly-[a-zA-Z0-9_-]{15,}", "[REDACTED_TAVILY_KEY]", sanitized)
    # Redact absolute Windows/Linux file paths
    sanitized = re.sub(r"[A-Za-z]:\\[\w\\\.-]+", "[SYSTEM_PATH]", sanitized)
    sanitized = re.sub(r"/(?:[\w\.-]+/)+[\w\.-]+", "[SYSTEM_PATH]", sanitized)

    # Clean up specific upstream provider error messages for user readability
    if "credit_balance_exhausted" in sanitized or "insufficient_quota" in sanitized:
        return "OpenAI API quota exceeded: credit balance exhausted. Add credits to your OpenAI organization account to continue."

    # Limit maximum error string length
    return sanitized[:500].strip()


_PRECLAIM_DIAGNOSTIC_STAGES = frozenset(
    {
        "required_task_metadata_validation",
        "execution_capability_binding",
        "worker_configuration_validation",
        "worker_resource_initialization",
        "worker_context_establishment",
        "research_job_lookup_and_current_dispatch_validation",
        "research_job_lookup_and_configuration_validation",
        "execution_admission",
        "execution_attempt_and_claim_transition",
        "precommit_corpus_configuration_and_attempt_validation",
        "execution_attempt_establishment",
        "claim_transaction_commit",
    }
)
_PRECLAIM_RECORDABLE_FAILURE_CLASSES = frozenset(
    {
        "authorization_rejected",
        "database_connection_failure",
        "database_integrity_rejected",
        "database_transaction_conflict",
        "worker_execution_failure",
    }
)


def _classify_research_execution_failure(
    exc: Optional[BaseException],
) -> tuple[Optional[str], str, Optional[str]]:
    """Extract validated SQLSTATE, controlled failure class, and safe exception class name."""
    original = getattr(exc, "orig", None) if exc is not None else None
    sqlstate = (
        getattr(original, "sqlstate", None)
        or getattr(original, "pgcode", None)
        or getattr(exc, "sqlstate", None)
        or getattr(exc, "pgcode", None)
    )
    if not isinstance(sqlstate, str) or not re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
        sqlstate = None

    if isinstance(exc, ResearchExecutionCapacityDeferred):
        failure_class = "admission_deferred"
    elif (sqlstate and sqlstate.startswith("28")) or sqlstate == "42501":
        failure_class = "authorization_rejected"
    elif sqlstate and sqlstate.startswith("08"):
        failure_class = "database_connection_failure"
    elif sqlstate and sqlstate.startswith("23"):
        failure_class = "database_integrity_rejected"
    elif sqlstate and sqlstate.startswith("40"):
        failure_class = "database_transaction_conflict"
    elif exc is not None:
        failure_class = "worker_execution_failure"
    else:
        failure_class = "none"

    exception_type = type(exc).__name__ if exc is not None else None
    if exception_type and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", exception_type):
        exception_type = "OtherException"
    return sqlstate, failure_class, exception_type


def _log_research_execution_diagnostic(
    *,
    stage: str,
    job_id: uuid.UUID,
    celery_task_id: Optional[str],
    exc: Optional[BaseException] = None,
    event_id: Optional[uuid.UUID] = None,
    generation: Optional[int] = None,
    context_established: bool = False,
    claim_mutated: bool = False,
    claim_committed: bool = False,
    failure_persistence: str = "not_started",
) -> None:
    """Log only safe correlation and error metadata; never exception text or task payloads."""
    sqlstate, failure_class, exception_type = _classify_research_execution_failure(exc)
    log_method = logger.warning if exc is None or isinstance(exc, ResearchExecutionCapacityDeferred) else logger.error
    log_method(
        "Research execution diagnostic job_id=%s celery_task_id=%s event_id=%s "
        "generation=%s stage=%s exception_type=%s sqlstate=%s failure_class=%s "
        "context_established=%s claim_mutated=%s claim_committed=%s failure_persistence=%s",
        job_id,
        celery_task_id,
        event_id,
        generation,
        stage,
        exception_type,
        sqlstate,
        failure_class,
        context_established,
        claim_mutated,
        claim_committed,
        failure_persistence,
    )


async def _record_research_preclaim_diagnostic(
    *,
    session_factory,
    job_id: uuid.UUID,
    celery_task_id: Optional[str],
    stage: str,
    exc: BaseException,
    event_id: Optional[uuid.UUID] = None,
    generation: Optional[int] = None,
    context_established: bool = False,
    claim_mutated: bool = False,
    claim_committed: bool = False,
) -> str:
    """Record a bounded pre-claim failure diagnostic through the restricted worker role."""
    capability = get_bound_worker_execution_capability()
    if not capability or not celery_task_id:
        outcome = "preclaim_skipped_missing_capability"
        _log_research_execution_diagnostic(
            stage=stage,
            job_id=job_id,
            celery_task_id=celery_task_id,
            exc=exc,
            event_id=event_id,
            generation=generation,
            context_established=context_established,
            claim_mutated=claim_mutated,
            claim_committed=claim_committed,
            failure_persistence=outcome,
        )
        return outcome

    sqlstate, failure_class, _ = _classify_research_execution_failure(exc)
    if (
        stage not in _PRECLAIM_DIAGNOSTIC_STAGES
        or failure_class not in _PRECLAIM_RECORDABLE_FAILURE_CLASSES
    ):
        outcome = "preclaim_skipped_ineligible_classification"
        _log_research_execution_diagnostic(
            stage=stage,
            job_id=job_id,
            celery_task_id=celery_task_id,
            exc=exc,
            event_id=event_id,
            generation=generation,
            context_established=context_established,
            claim_mutated=claim_mutated,
            claim_committed=claim_committed,
            failure_persistence=outcome,
        )
        return outcome

    try:
        async with session_factory() as diag_session:
            dialect_name = (
                diag_session.bind.dialect.name
                if diag_session.bind is not None
                else "postgresql"
            )
            if dialect_name != "postgresql":
                outcome = "preclaim_skipped_non_postgresql"
            else:
                raw_outcome = await diag_session.scalar(
                    text(
                        "SELECT public.record_research_preclaim_diagnostic("
                        ":capability, :task_id, :stage, :failure_class, :sqlstate)"
                    ),
                    {
                        "capability": capability,
                        "task_id": str(celery_task_id),
                        "stage": stage,
                        "failure_class": failure_class,
                        "sqlstate": sqlstate,
                    },
                )
                await diag_session.commit()
                outcome = f"preclaim_{str(raw_outcome or 'unknown')}"
        _log_research_execution_diagnostic(
            stage=stage,
            job_id=job_id,
            celery_task_id=celery_task_id,
            exc=exc,
            event_id=event_id,
            generation=generation,
            context_established=context_established,
            claim_mutated=claim_mutated,
            claim_committed=claim_committed,
            failure_persistence=outcome,
        )
        return outcome
    except Exception as record_exc:
        rec_sqlstate, rec_failure_class, rec_exc_type = _classify_research_execution_failure(
            record_exc
        )
        detail = rec_sqlstate or rec_exc_type or "error"
        outcome = (
            f"preclaim_persistence_rejected:{detail}"
            if rec_failure_class == "authorization_rejected"
            else f"preclaim_persistence_failed:{detail}"
        )
        _log_research_execution_diagnostic(
            stage="preclaim_diagnostic_persistence",
            job_id=job_id,
            celery_task_id=celery_task_id,
            exc=record_exc,
            event_id=event_id,
            generation=generation,
            context_established=context_established,
            claim_mutated=claim_mutated,
            claim_committed=claim_committed,
            failure_persistence=outcome,
        )
        return outcome


def map_adapter_event_type(event_type: str) -> EventType:
    """Map Phase 1 ResearchEvent type to canonical EventType enum."""
    et_upper = event_type.upper()
    if "STARTED" in et_upper or "BEGIN" in et_upper:
        return EventType.STAGE_STARTED
    elif "FINISHED" in et_upper or "COMPLETED" in et_upper:
        return EventType.STAGE_COMPLETED
    elif "SOURCE" in et_upper or "DISCOVER" in et_upper:
        return EventType.SOURCE_DISCOVERED
    elif "ARTICLE" in et_upper and ("GENERAT" in et_upper or "POLISH" in et_upper):
        return EventType.ARTICLE_GENERATED
    return EventType.STAGE_PROGRESS


async def _heartbeat_worker(
    session_factory,
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    stop_event: asyncio.Event,
    interval_seconds: int = 15,
    expected_attempt_count: Optional[int] = None,
) -> None:
    """Periodically renews job heartbeat_at in the database while this worker owns the attempt."""
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            break
        except asyncio.TimeoutError:
            pass

        now = datetime.now(timezone.utc)
        try:
            async with session_factory() as session:
                await set_workspace_context(session, workspace_id)
                where_clauses = [
                    ResearchJob.id == job_id,
                    ResearchJob.workspace_id == workspace_id,
                    ResearchJob.status == "running",
                ]
                if expected_attempt_count is not None:
                    where_clauses.append(ResearchJob.attempt_count == expected_attempt_count)
                stmt = (
                    update(ResearchJob)
                    .where(*where_clauses)
                    .values(heartbeat_at=now, updated_at=now)
                )
                hb_res = await session.execute(stmt)
                await session.commit()
                if expected_attempt_count is not None and hb_res.rowcount == 0:
                    logger.warning(
                        "Heartbeat stopping for job %s (attempt_count=%s): worker no longer owns 'running' attempt",
                        job_id,
                        expected_attempt_count,
                    )
                    break
                logger.debug("Heartbeat pulsed for job %s at %s", job_id, now.isoformat())
        except Exception as hb_err:
            logger.warning("Heartbeat update failed for job %s: %s", job_id, hb_err)


async def _stop_heartbeat_task(
    stop_event: asyncio.Event,
    heartbeat_task: Optional[asyncio.Task],
) -> None:
    """Signal the worker heartbeat task to stop and await its clean termination."""
    stop_event.set()
    if heartbeat_task is None:
        return
    if not heartbeat_task.done():
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass
            raise
        except Exception as hb_err:
            logger.warning("Heartbeat task exited with error during shutdown: %s", hb_err)
    else:
        try:
            heartbeat_task.result()
        except asyncio.CancelledError:
            pass
        except Exception as hb_err:
            logger.warning("Heartbeat task exited with error prior to shutdown: %s", hb_err)


_worker_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def get_worker_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return or initialize worker session factory with NullPool to prevent event-loop cross-contamination.

    Uses WORKER_DATABASE_URL when configured (dedicated worker database role), falling back
    to DATABASE_URL for backward compatibility.
    """
    global _worker_session_factory
    if _worker_session_factory is None:
        if not settings.WORKER_REQUIRE_JOB_CAPABILITY and not settings.WORKER_ALLOW_LEGACY_WORKSPACE_AUTH:
            raise RuntimeError(
                "Worker execution requires job-scoped capabilities; explicitly enable legacy workspace auth only for controlled non-production compatibility"
            )
        if settings.WORKER_REQUIRE_JOB_CAPABILITY and not settings.WORKER_DATABASE_URL:
            raise RuntimeError("Secure worker mode requires the dedicated WORKER_DATABASE_URL")
        db_url = settings.WORKER_DATABASE_URL or settings.DATABASE_URL
        if not db_url:
            raise RuntimeError("WORKER_DATABASE_URL or DATABASE_URL must be configured for the worker process")
        engine = create_async_engine(
            db_url,
            poolclass=NullPool,
            echo=settings.DB_ECHO,
            future=True,
        )
        _worker_session_factory = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _worker_session_factory


def _build_native_orchestrator(offline: bool) -> NativeResearchOrchestrator:
    """Build an isolated Native E2-E6 pipeline for one research job."""
    from app.engine.native.perspective_discovery.adapter import PerspectiveProviderAdapter
    from app.engine.native.perspective_discovery.engine import NativePerspectiveDiscoveryEngine
    from app.engine.native.planning.planner import NativeResearchPlanner
    from app.engine.native.planning.question_generator import NativeQuestionGenerator
    from app.engine.native.evidence.retriever import NativeHybridRetriever
    from app.engine.native.synthesis.knowledge_synthesizer import NativeKnowledgeSynthesizer
    from app.engine.native.reporting.report_builder import NativeReportBuilder

    provider_authorized = bool(not offline and settings.ALLOW_REAL_PROVIDER_EXECUTION)
    provider = OpenAIProvider(max_retries=0, allow_live_execution=provider_authorized) if not offline else None
    perspective_engine = NativePerspectiveDiscoveryEngine(
        provider_adapter=PerspectiveProviderAdapter(provider=provider)
    )
    return NativeResearchOrchestrator(
        perspective_engine=perspective_engine,
        planner=NativeResearchPlanner(
            discovery_engine=perspective_engine,
            question_generator=NativeQuestionGenerator(provider=provider),
        ),
        retriever=NativeHybridRetriever(
            web_provider=TavilySearchProvider(allow_live_execution=provider_authorized),
            is_offline=offline,
            is_mock_mode=bool(settings.STORM_MOCK_ENGINE),
        ),
        knowledge_synthesizer=NativeKnowledgeSynthesizer(
            provider=provider,
            is_offline=offline,
        ),
        report_builder=NativeReportBuilder(
            provider=provider,
            is_offline=offline,
        ),
    )


def _normalize_native_result(result: NativeResearchResult):
    """Validate E7 output and produce the existing worker persistence fields."""
    if not isinstance(result, NativeResearchResult):
        raise RuntimeError("Native engine returned an invalid result.")
    if result.status == "cancelled":
        raise RuntimeError("Research execution cancelled by user request")
    if result.status == "failed":
        raise NativeResultExecutionError(result.error_code or "UNKNOWN_FAILURE")
    if result.status != "completed" or result.report is None:
        raise RuntimeError("Native engine completed without a valid report.")

    article_text = result.report.to_markdown()
    if not isinstance(article_text, str) or not article_text.strip():
        raise RuntimeError("Native engine returned an empty report.")
    draft_article = getattr(result.report, "draft_article", None) or getattr(result, "draft_article", None)
    if not isinstance(draft_article, str) or not draft_article.strip():
        draft_article = article_text
    references = []
    for idx, citation in enumerate(result.report.citations):
        raw_url = citation.url.strip() if isinstance(citation.url, str) else ""
        has_valid_web_url = bool(
            raw_url
            and urlparse(raw_url).scheme in {"http", "https"}
            and bool(urlparse(raw_url).netloc)
        )
        cit_source_type = (
            "local_document"
            if (citation.source_type == "local_document" or not has_valid_web_url)
            else "web"
        )
        title_clean = (citation.title or "Untitled Source").strip()
        filename_clean = (citation.original_filename or "").strip()
        if (
            cit_source_type == "local_document"
            and filename_clean
            and filename_clean.lower() not in title_clean.lower()
        ):
            ref_title = f"{title_clean} / {filename_clean}"
        else:
            ref_title = title_clean

        references.append(
            {
                "citation_index": citation.citation_number or (idx + 1),
                "source_type": cit_source_type,
                "title": ref_title[:500],
                "url": raw_url if has_valid_web_url and cit_source_type == "web" else None,
                "publication_date": citation.publication_date if cit_source_type == "web" else None,
                "retrieved_at": citation.retrieved_at if cit_source_type == "web" else None,
                "snippet": citation.snippet or "",
                "verification_status": citation.verification_status or "evidence_linked",
                "document_id": citation.document_id,
                "chunk_id": citation.chunk_id,
                "page": citation.page_number,
            }
        )
    evidence_sources = {}
    if result.evidence is not None:
        for passage in result.evidence.passages:
            source = passage.source
            source_type = source.source_type.value
            source_data = {"source_type": source_type, "title": source.title}
            if source_type == "web":
                source_data["publication_date"] = source.publication_date
                source_data["retrieved_at"] = source.retrieved_at.isoformat()
            if source.document_id is not None:
                source_data["document_id"] = str(source.document_id)
            if source.chunk_id is not None:
                source_data["chunk_id"] = str(source.chunk_id)
            if source_type == "local_document":
                prov_meta = source.provenance_metadata if isinstance(source.provenance_metadata, dict) else {}
                orig_fname = prov_meta.get("original_filename") or prov_meta.get("filename")
                if orig_fname:
                    source_data["original_filename"] = orig_fname
                if isinstance(prov_meta.get("chunk_index"), int):
                    source_data["chunk_index"] = prov_meta["chunk_index"]
                if isinstance(prov_meta.get("page_number"), int) and prov_meta["page_number"] >= 1:
                    source_data["page_number"] = prov_meta["page_number"]
                if passage.retrieval_method:
                    source_data["retrieval_method"] = passage.retrieval_method
            if (
                source_type != "local_document"
                and source.url
                and urlparse(source.url).scheme in {"http", "https"}
                and urlparse(source.url).netloc
            ):
                source_data["url"] = source.url
            evidence_sources[passage.evidence_id] = source_data

    evidence_quality_data = None
    if getattr(result, "evidence_assessment", None) is not None:
        evidence_quality_data = result.evidence_assessment.model_dump(mode="json")
    elif result.report and "evidence_quality_assessment" in result.report.metadata.audit_metadata:
        evidence_quality_data = result.report.metadata.audit_metadata["evidence_quality_assessment"]

    claim_verification_data = None
    if getattr(result, "claim_verification", None) is not None:
        claim_verification_data = result.claim_verification.model_dump(mode="json")
    elif result.report and "claim_verification" in result.report.metadata.audit_metadata:
        claim_verification_data = result.report.metadata.audit_metadata["claim_verification"]

    coverage_assessment_data = None
    if getattr(result, "coverage_assessment", None) is not None:
        coverage_assessment_data = result.coverage_assessment.model_dump(mode="json")
    elif result.report and "coverage_assessment" in result.report.metadata.audit_metadata:
        coverage_assessment_data = result.report.metadata.audit_metadata["coverage_assessment"]

    gap_backfilling_data = None
    if getattr(result, "gap_backfilling", None) is not None:
        gap_backfilling_data = result.gap_backfilling.model_dump(mode="json")
    elif result.report and "gap_backfilling" in result.report.metadata.audit_metadata:
        gap_backfilling_data = result.report.metadata.audit_metadata["gap_backfilling"]

    evidence_diagnostics = None
    if result.report and isinstance(result.report.metadata.audit_metadata, dict):
        evidence_diagnostics = result.report.metadata.audit_metadata.get("evidence_diagnostics")

    report_payload: Dict[str, Any] = {
        "report": result.report.model_dump(mode="json"),
        "evidence_sources": evidence_sources,
    }
    if evidence_quality_data is not None:
        report_payload["evidence_quality_assessment"] = evidence_quality_data
    if claim_verification_data is not None:
        report_payload["claim_verification"] = claim_verification_data
    if coverage_assessment_data is not None:
        report_payload["coverage_assessment"] = coverage_assessment_data
    if gap_backfilling_data is not None:
        report_payload["gap_backfilling"] = gap_backfilling_data
    if evidence_diagnostics is not None:
        report_payload["evidence_diagnostics"] = evidence_diagnostics

    report_json = json.dumps(
        report_payload,
        ensure_ascii=False,
    ).encode("utf-8")
    outline: Dict[str, Any] = {
        "title": result.report.title,
        "sections": [
            {"title": section.title, "level": section.level, "section_type": section.section_type}
            for section in result.report.sections
        ],
    }
    if evidence_diagnostics is not None:
        outline["evidence_diagnostics"] = evidence_diagnostics
    return article_text, outline, references, report_json, draft_article


class NativeResultExecutionError(RuntimeError):
    """Preserve the orchestrator's stable error code for durable attempt history."""

    def __init__(self, error_code: str) -> None:
        self.error_code = error_code[:100]
        super().__init__(f"Native execution failed ({self.error_code}).")


def _resume_failure_code(exc: BaseException, *, cancellation_requested: bool) -> str:
    """Classify only explicit known failure contracts; unknown failures stay ineligible."""
    if cancellation_requested or isinstance(exc, OrchestratorCancellationError):
        return "cancelled"
    if isinstance(exc, (SoftTimeLimitExceeded, asyncio.CancelledError)):
        return "worker_interrupted"
    if isinstance(exc, NativeResultExecutionError):
        code = exc.error_code
        if code == "EXECUTION_TIMEOUT":
            return "execution_timeout"
        if code == "PROVIDER_TIMEOUT":
            return "provider_timeout"
        if code == "PROVIDER_CONNECTION":
            return "provider_connection"
        if code == "PROVIDER_RATE_LIMIT":
            return "provider_rate_limit"
        if code == "PROVIDER_QUOTA":
            return "provider_quota"
        if code == "PROVIDER_AUTHENTICATION":
            return "provider_authentication"
        if code == "PROVIDER_CONFIGURATION_INVALID":
            return "provider_configuration_invalid"
        return "unknown_failure"
    if isinstance(exc, ProviderTimeoutError):
        return "provider_timeout"
    if isinstance(exc, ProviderConnectionError):
        return "provider_connection"
    if isinstance(exc, ProviderRateLimitError):
        return "provider_rate_limit"
    if isinstance(exc, ProviderQuotaError):
        return "provider_quota"
    if isinstance(exc, ProviderAuthenticationError):
        return "provider_authentication"
    if isinstance(exc, CheckpointPersistenceError):
        return "checkpoint_storage_transient"
    if isinstance(exc, DBAPIError):
        original = getattr(exc, "orig", None)
        sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
        if exc.connection_invalidated or (
            isinstance(sqlstate, str)
            and (sqlstate.startswith(("08", "53")) or sqlstate in {"55P03", "57P01"})
        ):
            return "transient_storage"
    if isinstance(exc, (CheckpointAuthorizationError, CheckpointOwnershipLostError, SecurityError)):
        return "security_or_fence_failure"
    if isinstance(exc, ProviderConfigurationError):
        return "provider_configuration_invalid"
    return "unknown_failure"


def _coerce_optional_uuid(raw_val: Any) -> Optional[uuid.UUID]:
    if raw_val is None or raw_val == "":
        return None
    if isinstance(raw_val, uuid.UUID):
        return raw_val
    try:
        return uuid.UUID(str(raw_val))
    except (ValueError, TypeError, AttributeError):
        return None


async def _persist_job_citations_upsert(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    references: Any,
    engine_type_str: str,
) -> int:
    """Persist all discovered web and local-document citations idempotently via upsert."""
    if not references:
        return 0

    ref_items = (
        list(references.values())
        if isinstance(references, dict)
        else list(references)
    )
    now = datetime.now(timezone.utc)
    deduped_rows: Dict[int, Dict[str, Any]] = {}
    for idx, ref in enumerate(ref_items):
        if isinstance(ref, dict):
            raw_idx = ref.get("citation_index")
            c_idx = int(raw_idx) if isinstance(raw_idx, int) and raw_idx >= 1 else (idx + 1)
            raw_url = ref.get("url")
            ref_url = raw_url.strip() if isinstance(raw_url, str) and raw_url.strip() else None
            raw_stype = ref.get("source_type")
            source_type = (
                raw_stype
                if raw_stype in ("web", "local_document")
                else ("web" if ref_url else "local_document")
            )
            if source_type == "local_document":
                ref_url = None
            ref_title = str(ref.get("title") or f"Source {c_idx}")[:500]
            ref_snippet = str(ref.get("snippet") or "")
            ver_status = str(
                ref.get("verification_status")
                or ("evidence_linked" if engine_type_str == "native" else "unverified")
            )[:50]
            doc_id = _coerce_optional_uuid(ref.get("document_id"))
            chunk_id = _coerce_optional_uuid(ref.get("chunk_id"))
            raw_page = ref.get("page") if ref.get("page") is not None else ref.get("page_number")
            page = int(raw_page) if isinstance(raw_page, int) and not isinstance(raw_page, bool) else None
        else:
            c_idx = idx + 1
            ref_url = str(ref).strip() or None
            source_type = "web" if ref_url else "local_document"
            ref_title = f"Source {c_idx}"
            ref_snippet = ""
            ver_status = "unverified"
            doc_id = None
            chunk_id = None
            page = None

        deduped_rows[c_idx] = {
            "id": uuid.uuid4(),
            "workspace_id": workspace_id,
            "research_job_id": job_id,
            "citation_index": c_idx,
            "source_type": source_type,
            "title": ref_title,
            "url": ref_url,
            "document_id": doc_id,
            "chunk_id": chunk_id,
            "page": page,
            "snippet": ref_snippet,
            "verification_status": ver_status,
            "created_at": now,
            "updated_at": now,
            "deleted_at": None,
        }

    rows = [deduped_rows[k] for k in sorted(deduped_rows)]
    if not rows:
        return 0

    dialect_name = session.bind.dialect.name if session.bind is not None else ""
    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        stmt = pg_insert(Citation).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["research_job_id", "citation_index"],
            set_={
                "source_type": stmt.excluded.source_type,
                "title": stmt.excluded.title,
                "url": stmt.excluded.url,
                "document_id": stmt.excluded.document_id,
                "chunk_id": stmt.excluded.chunk_id,
                "page": stmt.excluded.page,
                "snippet": stmt.excluded.snippet,
                "verification_status": stmt.excluded.verification_status,
                "updated_at": stmt.excluded.updated_at,
                "deleted_at": None,
            },
        )
        await session.execute(stmt)
    elif dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        stmt = sqlite_insert(Citation).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["research_job_id", "citation_index"],
            set_={
                "source_type": stmt.excluded.source_type,
                "title": stmt.excluded.title,
                "url": stmt.excluded.url,
                "document_id": stmt.excluded.document_id,
                "chunk_id": stmt.excluded.chunk_id,
                "page": stmt.excluded.page,
                "snippet": stmt.excluded.snippet,
                "verification_status": stmt.excluded.verification_status,
                "updated_at": stmt.excluded.updated_at,
                "deleted_at": None,
            },
        )
        await session.execute(stmt)
    else:
        for row in rows:
            session.add(Citation(**{k: v for k, v in row.items() if k not in ("created_at", "updated_at", "deleted_at")}))

    return len(rows)


async def _monitor_native_cancellation(
    redis_client,
    job_id: uuid.UUID,
    cancellation_event,
    stop_event: asyncio.Event,
) -> None:
    """Poll the existing Redis cancellation flag without owning a Redis connection."""
    while not stop_event.is_set():
        try:
            if await EventStreamService.is_cancelled_async(redis_client, job_id):
                cancellation_event.set()
                return
        except Exception as poll_err:
            logger.debug("Transient error polling cancellation flag for %s: %s", job_id, poll_err)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=1.0)
            break
        except asyncio.TimeoutError:
            pass


def _build_native_research_request(
    *,
    topic: str,
    workspace_id: uuid.UUID,
    project_id: Optional[uuid.UUID],
    job_id: uuid.UUID,
    is_offline: bool,
    parameters: Optional[Dict[str, Any]] = None,
) -> NativeResearchRequest:
    """Build a validated NativeResearchRequest forwarding persisted job parameters safely."""
    params = parameters if isinstance(parameters, dict) else {}

    max_perspectives = 4
    raw_mp = (
        params.get("max_perspective_count")
        if params.get("max_perspective_count") is not None
        else (
            params.get("max_perspectives")
            if params.get("max_perspectives") is not None
            else params.get("perspectives")
        )
    )


    if raw_mp is not None and type(raw_mp) is not bool:
        try:
            parsed_mp = int(raw_mp)
            if 1 <= parsed_mp <= 10:
                max_perspectives = parsed_mp
            else:
                logger.warning(
                    "Job %s max_perspective_count=%r outside [1, 10]; clamping cleanly.",
                    job_id,
                    raw_mp,
                )
                max_perspectives = max(1, min(10, parsed_mp))
        except (TypeError, ValueError):
            logger.warning(
                "Job %s received invalid max_perspective_count=%r; defaulting to %d.",
                job_id,
                raw_mp,
                max_perspectives,
            )

    budget_kwargs: Dict[str, Any] = {}
    raw_sr = (
        params.get("max_search_results")
        if params.get("max_search_results") is not None
        else params.get("max_results")
    )
    if raw_sr is not None and type(raw_sr) is not bool:
        try:
            parsed_sr = int(raw_sr)
            if parsed_sr >= 1:
                budget_kwargs["max_local_passages"] = max(1, min(200, parsed_sr))
                budget_kwargs["max_web_results"] = max(0, min(100, parsed_sr))
        except (TypeError, ValueError):
            logger.warning("Job %s received invalid max_search_results=%r; using default budget.", job_id, raw_sr)

    budget = RetrievalBudget(**budget_kwargs)
    raw_source_mode = params.get("source_mode", ResearchSourceMode.HYBRID.value)
    try:
        source_mode = ResearchSourceMode(raw_source_mode)
    except (TypeError, ValueError) as exc:
        raise ValueError("Persisted research source mode is invalid") from exc
    return NativeResearchRequest(
        topic=topic,
        workspace_id=workspace_id,
        project_id=project_id,
        job_id=job_id,
        max_perspectives=max_perspectives,
        budget=budget,
        is_offline=is_offline,
        source_mode=source_mode,
    )


def _checkpoint_execution_request(
    snapshot: ResearchExecutionConfigSnapshot,
) -> NativeResearchRequest:
    """Rebuild the exact request controls captured by the immutable job snapshot."""
    return NativeResearchRequest(
        topic=snapshot.topic,
        workspace_id=snapshot.workspace_id,
        project_id=snapshot.project_id,
        job_id=snapshot.research_job_id,
        max_perspectives=snapshot.request.max_perspectives,
        budget=snapshot.request.budget,
        is_offline=snapshot.request.is_offline,
        source_mode=snapshot.request.source_mode,
    )


def _runtime_native_provider_profile() -> Dict[str, Any]:
    """Return only non-secret runtime identifiers represented by the snapshot contract."""
    return {
        "mock_mode": bool(settings.STORM_MOCK_ENGINE),
        "openai_model": str(settings.OPENAI_MODEL),
        "tavily_search_depth": str(settings.TAVILY_SEARCH_DEPTH),
        "tavily_max_results": int(settings.TAVILY_MAX_RESULTS),
        "embedding_provider": str(settings.EMBEDDING_PROVIDER),
        "embedding_model": str(settings.EMBEDDING_MODEL),
    }


async def _worker_execution_claims(session: AsyncSession) -> Dict[str, Any]:
    claims = await session.scalar(text("SELECT public.worker_execution_scope()"))
    if isinstance(claims, str):
        claims = json.loads(claims)
    if not isinstance(claims, dict):
        raise PermissionError("No validated worker execution claims are active")
    return claims


async def _load_trusted_restoration_intent(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    claims: Dict[str, Any],
) -> Optional[tuple[uuid.UUID, uuid.UUID]]:
    """Read restoration intent only from the outbox event bound by the DB-validated ticket."""
    event_id = _coerce_optional_uuid(claims.get("event_id"))
    if event_id is None:
        raise PermissionError("Validated worker claims do not identify a dispatch event")
    payload = await session.scalar(
        select(OutboxEvent.payload).where(
            OutboxEvent.id == event_id,
            OutboxEvent.workspace_id == workspace_id,
            OutboxEvent.aggregate_type == "research_jobs",
            OutboxEvent.aggregate_id == job_id,
            OutboxEvent.event_type == "job.dispatch",
            OutboxEvent.status.in_(["processing", "published"]),
        )
    )
    if not isinstance(payload, dict):
        raise PermissionError("Validated worker dispatch event is unavailable")
    if "checkpoint_restore" not in payload:
        if claims.get("checkpoint_id") is not None or claims.get("producing_attempt_id") is not None:
            raise PermissionError("Signed restoration claims do not match the persisted dispatch event")
        return None
    intent = payload.get("checkpoint_restore")
    if (
        not isinstance(intent, dict)
        or set(intent) != {"checkpoint_id", "producing_attempt_id"}
        or claims.get("origin") not in {"manual_resume", "automatic_retry"}
        or payload.get("execution_origin") != claims.get("origin")
    ):
        raise CheckpointCompatibilityError("Trusted checkpoint restoration intent is malformed")
    checkpoint_id = _coerce_optional_uuid(intent.get("checkpoint_id"))
    producing_attempt_id = _coerce_optional_uuid(intent.get("producing_attempt_id"))
    if (
        checkpoint_id is None
        or producing_attempt_id is None
        or str(claims.get("checkpoint_id", "")).lower() != str(checkpoint_id).lower()
        or str(claims.get("producing_attempt_id", "")).lower() != str(producing_attempt_id).lower()
    ):
        raise CheckpointCompatibilityError("Trusted checkpoint restoration identity is invalid")
    return checkpoint_id, producing_attempt_id


def _is_retryable_checkpoint_storage_error(exc: DBAPIError) -> bool:
    original = getattr(exc, "orig", None)
    sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    return bool(
        exc.connection_invalidated
        or (isinstance(sqlstate, str) and sqlstate.startswith(("08", "53")))
        or sqlstate in {"55P03", "57P01"}
    )


def _make_fenced_checkpoint_callback(
    *,
    session_factory,
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    job_id: uuid.UUID,
    attempt_id: uuid.UUID,
    fence_generation: int,
    execution_config_id: uuid.UUID,
    execution_config: ResearchExecutionConfigSnapshot,
    celery_task_id: str,
    cancellation_event,
):
    """Publish one checkpoint in a short, fresh, job-authorized transaction."""
    async def publish(envelope: ResearchCheckpointEnvelope) -> bool:
        if cancellation_event.is_set():
            raise OrchestratorCancellationError("Checkpoint publication cancelled before persistence")
        if (
            envelope.workspace_id != workspace_id
            or envelope.project_id != project_id
            or envelope.research_job_id != job_id
            or envelope.producing_attempt_id != attempt_id
            or envelope.execution_config_sha256 != execution_config.config_sha256
            or envelope.pipeline_compatibility_version != NATIVE_PIPELINE_COMPATIBILITY_VERSION
        ):
            raise CheckpointCompatibilityError("Engine checkpoint identity does not match its active worker attempt")

        try:
            async with session_factory() as session:
                async with session.begin():
                    await set_workspace_context(session, workspace_id)
                    await require_worker_execution_scope(
                        session,
                        purpose="research_job",
                        workspace_id=workspace_id,
                        resource_id=job_id,
                    )
                    claims = await _worker_execution_claims(session)
                    if (
                        str(claims.get("task_id", "")) != str(celery_task_id)
                        or str(claims.get("job_id", "")).lower() != str(job_id).lower()
                        or str(claims.get("workspace_id", "")).lower() != str(workspace_id).lower()
                        or str(claims.get("project_id", "")).lower() != str(project_id).lower()
                        or int(claims.get("generation", -1)) + 1 != fence_generation
                        or claims.get("config_id") != str(execution_config_id)
                        or claims.get("config_sha256") != execution_config.config_sha256
                    ):
                        raise CheckpointOwnershipLostError("Current dispatch no longer owns checkpoint publication")
                    if cancellation_event.is_set():
                        raise OrchestratorCancellationError("Checkpoint publication cancelled before persistence")
                    await CheckpointPublisher().publish(
                        session=session,
                        workspace_id=workspace_id,
                        project_id=project_id,
                        research_job_id=job_id,
                        expected_attempt_id=attempt_id,
                        expected_fence_generation=fence_generation,
                        execution_config_id=execution_config_id,
                        execution_config=execution_config,
                        completed_stage=envelope.completed_stage,
                        payload=envelope.payload,
                    )
            return True
        except PermissionError as exc:
            raise CheckpointAuthorizationError("Checkpoint persistence authorization was rejected") from exc
        except ExecutionFenceLost as exc:
            raise CheckpointOwnershipLostError("Checkpoint execution fence was lost") from exc
        except (CheckpointIntegrityError, PersistenceConflict) as exc:
            raise CheckpointCompatibilityError("Checkpoint persistence contract rejected the payload") from exc
        except DBAPIError as exc:
            if _is_retryable_checkpoint_storage_error(exc):
                raise CheckpointPersistenceError("Temporary checkpoint storage failure") from exc
            raise

    return publish


async def _execute_research_job_async(
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    enable_native_perspective_discovery: bool = False,
    celery_task_id: Optional[str] = None,
    parameters: Optional[Dict[str, Any]] = None,
    execution_capability: Optional[str] = None,
) -> None:
    """Bind the opaque broker ticket before any worker database access."""
    logger.info(
        "Research execution stage=task_entry job_id=%s celery_task_id=%s",
        job_id,
        celery_task_id,
    )
    stage = "required_task_metadata_validation"
    try:
        if execution_capability is not None and not settings.WORKER_REQUIRE_JOB_CAPABILITY:
            raise PermissionError("Worker received a dispatch ticket while secure capability mode is disabled")
        if settings.WORKER_REQUIRE_JOB_CAPABILITY:
            if not execution_capability or not celery_task_id:
                raise PermissionError("Secure research task is missing dispatch authorization")
            stage = "execution_capability_binding"
            token = bind_worker_execution_capability(execution_capability, celery_task_id)
            try:
                stage = "bound_worker_execution"
                await _execute_research_job_bound_async(
                    job_id, workspace_id, enable_native_perspective_discovery,
                    celery_task_id, parameters,
                )
            finally:
                reset_worker_execution_capability(token)
            return
    except Exception as exc:
        if stage != "bound_worker_execution":
            _log_research_execution_diagnostic(
                stage=stage,
                job_id=job_id,
                celery_task_id=celery_task_id,
                exc=exc,
            )
        raise
    await _execute_research_job_bound_async(
        job_id, workspace_id, enable_native_perspective_discovery,
        celery_task_id, parameters,
    )


async def _execute_research_job_bound_async(
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    enable_native_perspective_discovery: bool = False,
    celery_task_id: Optional[str] = None,
    parameters: Optional[Dict[str, Any]] = None,
) -> None:
    """Asynchronous research execution orchestrator running inside Celery task."""
    diagnostic_stage = "required_task_metadata_validation"
    diagnostic_context_established = False
    diagnostic_claim_mutated = False
    diagnostic_claim_committed = False
    diagnostic_failure_persistence = "not_started"
    diagnostic_event_id: Optional[uuid.UUID] = None
    diagnostic_generation: Optional[int] = None
    if type(enable_native_perspective_discovery) is not bool:
        exc = ValueError(
            f"'enable_native_perspective_discovery' must be a boolean (got {enable_native_perspective_discovery!r} of type {type(enable_native_perspective_discovery).__name__})"
        )
        _log_research_execution_diagnostic(
            stage=diagnostic_stage,
            job_id=job_id,
            celery_task_id=celery_task_id,
            exc=exc,
        )
        raise exc
    task_started_at = time.monotonic()
    checkpoint_integration_requested = bool(settings.NATIVE_CHECKPOINT_INTEGRATION_ENABLED)
    if checkpoint_integration_requested and (
        not settings.WORKER_REQUIRE_JOB_CAPABILITY
        or not settings.WORKER_DATABASE_URL
        or not settings.NATIVE_CHECKPOINT_RUNTIME_READY
    ):
        exc = RuntimeError(
            "Checkpoint-aware execution requires the dedicated job-scoped worker identity "
            "and completed stale-attempt reconciliation acceptance"
        )
        _log_research_execution_diagnostic(
            stage="worker_configuration_validation",
            job_id=job_id,
            celery_task_id=celery_task_id,
            exc=exc,
        )
        raise exc
    diagnostic_stage = "worker_resource_initialization"
    session_factory = None
    try:
        session_factory = get_worker_session_factory()
        redis_client = get_async_redis_client()
        sync_redis = get_sync_redis_client()
    except Exception as exc:
        _log_research_execution_diagnostic(
            stage=diagnostic_stage,
            job_id=job_id,
            celery_task_id=celery_task_id,
            exc=exc,
        )
        if session_factory is not None:
            await _record_research_preclaim_diagnostic(
                session_factory=session_factory,
                job_id=job_id,
                celery_task_id=celery_task_id,
                stage=diagnostic_stage,
                exc=exc,
            )
        raise

    job_working_dir: Optional[Path] = None
    job_attempt_parent_dir: Optional[Path] = None
    claimed_attempt_count: Optional[int] = None
    checkpoint_mode = False
    checkpoint_attempt_initialized = False
    execution_attempt_id: Optional[uuid.UUID] = None
    execution_config_id: Optional[uuid.UUID] = None
    execution_config: Optional[ResearchExecutionConfigSnapshot] = None
    execution_document_ids: Optional[tuple[uuid.UUID, ...]] = None
    restoration_checkpoint: Optional[ResearchCheckpointEnvelope] = None
    restoration_checkpoint_id: Optional[uuid.UUID] = None
    restoration_producing_attempt_id: Optional[uuid.UUID] = None
    checkpoint_dispatch_claims: Optional[Dict[str, Any]] = None
    checkpoint_security_failures: list[BaseException] = []
    stop_heartbeat = asyncio.Event()
    heartbeat_task: Optional[asyncio.Task] = None
    native_report_json: Optional[bytes] = None
    normalized_references = None
    normalized_outline = None
    normalized_draft_article = None

    try:
        now = datetime.now(timezone.utc)

        # 1. State machine validation & atomic conditional claim
        async with session_factory() as session:
            diagnostic_stage = "worker_context_establishment"
            await set_workspace_context(session, workspace_id)
            diagnostic_context_established = True
            diagnostic_stage = "research_job_lookup_and_current_dispatch_validation"
            await require_worker_execution_scope(
                session,
                purpose="research_job",
                workspace_id=workspace_id,
                resource_id=job_id,
            )

            preclaim_job = None
            if checkpoint_integration_requested:
                diagnostic_stage = "research_job_lookup_and_configuration_validation"
                preclaim_job = (
                    await session.execute(
                        select(ResearchJob).where(
                            ResearchJob.id == job_id,
                            ResearchJob.workspace_id == workspace_id,
                        )
                    )
                ).scalar_one_or_none()
                checkpoint_mode = bool(preclaim_job and preclaim_job.engine_type == "native")
                if checkpoint_mode:
                    db_role = await session.scalar(text("SELECT session_user"))
                    if db_role != "storm_worker":
                        raise PermissionError("Checkpoint persistence requires the storm_worker database identity")
                    checkpoint_dispatch_claims = await _worker_execution_claims(session)
                    try:
                        diagnostic_event_id = uuid.UUID(str(checkpoint_dispatch_claims.get("event_id")))
                        diagnostic_generation = int(checkpoint_dispatch_claims.get("generation"))
                    except (TypeError, ValueError):
                        diagnostic_event_id = None
                        diagnostic_generation = None
                    if (
                        checkpoint_dispatch_claims.get("purpose") != "research_job"
                        or str(checkpoint_dispatch_claims.get("workspace_id", "")).lower() != str(workspace_id).lower()
                        or str(checkpoint_dispatch_claims.get("job_id", "")).lower() != str(job_id).lower()
                        or str(checkpoint_dispatch_claims.get("project_id", "")).lower() != str(preclaim_job.project_id).lower()
                        or str(checkpoint_dispatch_claims.get("task_id", "")) != str(celery_task_id or "")
                        or checkpoint_dispatch_claims.get("generation") != preclaim_job.attempt_count
                    ):
                        raise PermissionError("Validated worker claims do not match the pre-claim job generation")

                    stored_config = await CheckpointRepository.get_execution_config_record(
                        session, workspace_id=workspace_id, research_job_id=job_id
                    )
                    if stored_config is None:
                        raise CheckpointCompatibilityError(
                            "Checkpoint-aware execution requires an immutable submission configuration"
                        )
                    config_row, execution_config = stored_config
                    if (
                        checkpoint_dispatch_claims.get("config_id") != str(config_row.id)
                        or checkpoint_dispatch_claims.get("config_sha256") != config_row.config_sha256
                        or execution_config.topic != preclaim_job.topic
                        or execution_config.project_id != preclaim_job.project_id
                        or execution_config.engine_type != "native"
                        or execution_config.provider_profile.model_dump() != _runtime_native_provider_profile()
                        or execution_config.request.is_offline != bool(settings.STORM_MOCK_ENGINE)
                        or execution_config.source_scope != "project_scoped_at_execution"
                    ):
                        raise CheckpointCompatibilityError(
                            "Immutable Native execution configuration does not match the authorized job or current runtime"
                        )
                    execution_config_id = config_row.id
                    restoration_intent = await _load_trusted_restoration_intent(
                        session,
                        workspace_id=workspace_id,
                        job_id=job_id,
                        claims=checkpoint_dispatch_claims,
                    )
                    if restoration_intent is not None:
                        checkpoint_id, restoration_producing_attempt_id = restoration_intent
                        restoration_checkpoint_id = checkpoint_id
                        restoration_checkpoint = await CheckpointRepository.get_checkpoint(
                            session,
                            workspace_id=workspace_id,
                            research_job_id=job_id,
                            checkpoint_id=checkpoint_id,
                            expected_config=execution_config,
                        )
                        if (
                            restoration_checkpoint is None
                            or restoration_checkpoint.producing_attempt_id != restoration_producing_attempt_id
                            or restoration_checkpoint.pipeline_compatibility_version
                            != NATIVE_PIPELINE_COMPATIBILITY_VERSION
                        ):
                            raise CheckpointCompatibilityError(
                                "Explicit restoration checkpoint is missing or incompatible"
                            )

            # Check if cancellation was already requested in Redis before starting
            if await EventStreamService.is_cancelled_async(redis_client, job_id):
                cancelled_job = await session.scalar(
                    select(ResearchJob)
                    .where(ResearchJob.id == job_id, ResearchJob.workspace_id == workspace_id)
                    .with_for_update()
                )
                if cancelled_job is not None and cancelled_job.status in {"queued", "dispatching", "cancel_requested"}:
                    await append_activity_event(session, ActivityEventInput(
                        workspace_id=workspace_id,
                        category=ActivityCategory.RESEARCH,
                        event_type=ActivityEventType.RESEARCH_CANCELLED,
                        occurred_at=now,
                        actor_type=ActivityActorType.WORKER,
                        resource_type=ActivityResourceType.RESEARCH_JOB,
                        resource_id=job_id,
                        related_project_id=cancelled_job.project_id,
                        resource_label=research_display_label(cancelled_job.topic),
                        idempotency_key=stable_activity_key(
                            "research.cancelled", workspace_id, job_id, celery_task_id or now.isoformat()
                        ),
                    ))
                update_cancel = (
                    update(ResearchJob)
                    .where(
                        ResearchJob.id == job_id,
                        ResearchJob.workspace_id == workspace_id,
                        ResearchJob.status.in_(["queued", "dispatching", "cancel_requested"]),
                    )
                    .values(status="cancelled", completed_at=now, updated_at=now)
                )
                res_c = await session.execute(update_cancel)
                if res_c.rowcount > 0:
                    await session.commit()
                    await EventStreamService.publish_event_async(
                        redis_client, workspace_id, job_id, EventType.JOB_CANCELLED, {"reason": "Cancelled prior to execution"}
                    )
                else:
                    await session.rollback()
                return

            if (
                settings.WORKER_REQUIRE_JOB_CAPABILITY
                and session.bind is not None
                and session.bind.dialect.name == "postgresql"
                and celery_task_id
            ):
                diagnostic_stage = "execution_admission"
                admission_job = await session.scalar(
                    select(ResearchJob)
                    .where(ResearchJob.id == job_id, ResearchJob.workspace_id == workspace_id)
                    .with_for_update()
                )
                if admission_job is not None and admission_job.status in {"queued", "dispatching"}:
                    capacity_available = await session.scalar(
                        text("SELECT public.admit_research_execution(:job_id, :task_id, :per_user, :global_limit)"),
                        {
                            "job_id": job_id,
                            "task_id": uuid.UUID(str(celery_task_id)),
                            "per_user": settings.RESEARCH_MAX_EXECUTING_PER_USER,
                            "global_limit": settings.RESEARCH_MAX_EXECUTING_GLOBAL,
                        },
                    )
                    if capacity_available is not True:
                        await session.rollback()
                        deferred = ResearchExecutionCapacityDeferred()
                        _log_research_execution_diagnostic(
                            stage="execution_admission_deferred",
                            job_id=job_id,
                            celery_task_id=celery_task_id,
                            exc=deferred,
                            event_id=diagnostic_event_id,
                            generation=diagnostic_generation,
                            context_established=diagnostic_context_established,
                            failure_persistence="not_applicable",
                        )
                        raise deferred

            # Atomic conditional claim: transition from queued/dispatching to running
            diagnostic_stage = "execution_attempt_and_claim_transition"
            claim_values: Dict[str, Any] = {
                "status": "running",
                "heartbeat_at": now,
                "attempt_count": ResearchJob.attempt_count + 1,
                "updated_at": now,
            }
            if celery_task_id:
                claim_values["celery_task_id"] = str(celery_task_id)[:255]
            if checkpoint_mode:
                if checkpoint_dispatch_claims is None or not celery_task_id:
                    raise PermissionError("Checkpoint-aware claim lacks an authorized task identity")
                claimed_attempt_count = await session.scalar(
                    text(
                        "SELECT public.claim_research_job_execution("
                        ":workspace_id, :job_id, :project_id, :generation, :task_id)"
                    ),
                    {
                        "workspace_id": workspace_id,
                        "job_id": job_id,
                        "project_id": uuid.UUID(str(checkpoint_dispatch_claims["project_id"])),
                        "generation": int(checkpoint_dispatch_claims["generation"]),
                        "task_id": uuid.UUID(str(celery_task_id)),
                    },
                )
                claim_succeeded = claimed_attempt_count is not None
            else:
                claim_stmt = (
                    update(ResearchJob)
                    .where(
                        ResearchJob.id == job_id,
                        ResearchJob.workspace_id == workspace_id,
                        ResearchJob.status.in_(["queued", "dispatching"]),
                    )
                    .values(**claim_values)
                )
                claim_res = await session.execute(claim_stmt)
                claim_succeeded = claim_res.rowcount != 0

            if not claim_succeeded:
                logger.warning(
                    "Research execution claim not acquired job_id=%s celery_task_id=%s stage=claim_transition",
                    job_id,
                    celery_task_id,
                )
                # Could not claim row: either already running, terminal, or cancel_requested
                sel_stmt = select(ResearchJob).where(
                    ResearchJob.id == job_id,
                    ResearchJob.workspace_id == workspace_id,
                )
                res = await session.execute(sel_stmt)
                current_job = res.scalar_one_or_none()

                if current_job is None:
                    logger.error("Job %s not found in workspace %s", job_id, workspace_id)
                    return

                if current_job.status == "running":
                    logger.warning("Job %s is already claimed and running by another worker; skipping duplicate delivery", job_id)
                    return

                if current_job.status in ("completed", "failed", "cancelled"):
                    logger.warning("Job %s is already in terminal state '%s'; skipping duplicate execution", job_id, current_job.status)
                    return

                if current_job.status == "cancel_requested":
                    await append_activity_event(session, ActivityEventInput(
                        workspace_id=workspace_id,
                        category=ActivityCategory.RESEARCH,
                        event_type=ActivityEventType.RESEARCH_CANCELLED,
                        occurred_at=now,
                        actor_type=ActivityActorType.WORKER,
                        resource_type=ActivityResourceType.RESEARCH_JOB,
                        resource_id=job_id,
                        related_project_id=current_job.project_id,
                        resource_label=research_display_label(current_job.topic),
                        idempotency_key=stable_activity_key(
                            "research.cancelled", workspace_id, job_id, celery_task_id or now.isoformat()
                        ),
                    ))
                    current_job.status = "cancelled"
                    current_job.completed_at = now
                    await session.commit()
                    await EventStreamService.publish_event_async(
                        redis_client, workspace_id, job_id, EventType.JOB_CANCELLED, {"reason": "Cancelled prior to execution"}
                    )
                    return

                logger.warning("Job %s in unexpected status '%s'; skipping execution", job_id, current_job.status)
                return

            # Read snapshot parameters for execution and capture fenced attempt ownership
            diagnostic_claim_mutated = True
            diagnostic_stage = "precommit_corpus_configuration_and_attempt_validation"
            sel_stmt = select(ResearchJob).where(ResearchJob.id == job_id, ResearchJob.workspace_id == workspace_id)
            res = await session.execute(sel_stmt)
            job = res.scalar_one()
            topic = job.topic
            research_project_id = job.project_id
            engine_type_str = job.engine_type
            if engine_type_str == "native":
                corpus_row = await session.get(ResearchExecutionCorpus, (workspace_id, job_id))
                if job.requires_document_corpus and corpus_row is None:
                    raise CheckpointCompatibilityError(
                        "Native research job is missing its required captured document corpus"
                    )
                if not job.requires_document_corpus and corpus_row is not None:
                    raise CheckpointCompatibilityError(
                        "Native research job has an unexpected corpus classification"
                    )
                if corpus_row is not None:
                    corpus_ids = tuple((await session.scalars(
                        select(ResearchExecutionCorpusDocument.document_id)
                        .where(
                            ResearchExecutionCorpusDocument.workspace_id == workspace_id,
                            ResearchExecutionCorpusDocument.research_job_id == job_id,
                        )
                        .order_by(ResearchExecutionCorpusDocument.document_id)
                    )).all())
                    corpus_digest = hashlib.sha256(
                        json.dumps([str(doc_id) for doc_id in corpus_ids], separators=(",", ":")).encode("utf-8")
                    ).hexdigest()
                    if len(corpus_ids) != corpus_row.document_count or corpus_digest != corpus_row.corpus_sha256:
                        raise CheckpointCompatibilityError("Immutable research corpus failed integrity validation")
                    execution_document_ids = corpus_ids
                if job.requires_document_corpus and not checkpoint_mode:
                    stored_config = await CheckpointRepository.get_execution_config_record(
                        session, workspace_id=workspace_id, research_job_id=job_id
                    )
                    if stored_config is None:
                        raise CheckpointCompatibilityError(
                            "Native research job is missing its immutable execution configuration"
                        )
                    config_row, execution_config = stored_config
                    if (
                        execution_config.workspace_id != workspace_id
                        or execution_config.research_job_id != job_id
                        or execution_config.project_id != job.project_id
                        or execution_config.topic != job.topic
                        or execution_config.engine_type != "native"
                        or execution_config.provider_profile.model_dump() != _runtime_native_provider_profile()
                        or execution_config.request.is_offline != bool(settings.STORM_MOCK_ENGINE)
                        or execution_config.source_scope != "project_scoped_at_execution"
                    ):
                        raise CheckpointCompatibilityError(
                            "Persisted Native execution configuration does not match the authorized job or current runtime"
                        )
            created_at = job.created_at
            if created_at and created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            raw_attempt = getattr(job, "attempt_count", None)
            if claimed_attempt_count is None:
                claimed_attempt_count = raw_attempt if type(raw_attempt) is int else None
            # E2-R05: attempt-scoped artifact identity; None for legacy/non-checkpoint runs.
            execution_attempt_id: Optional[uuid.UUID] = None

            if checkpoint_mode:
                if (
                    claimed_attempt_count is None
                    or checkpoint_dispatch_claims is None
                    or execution_config is None
                    or execution_config_id is None
                    or claimed_attempt_count != int(checkpoint_dispatch_claims["generation"]) + 1
                    or str(job.celery_task_id or "") != str(celery_task_id or "")
                ):
                    raise PermissionError("Post-claim execution fence does not match the authorized dispatch")
                diagnostic_stage = "execution_attempt_establishment"
                attempt = await ExecutionAttemptRecorder().begin(
                    session=session,
                    workspace_id=workspace_id,
                    research_job_id=job_id,
                    fence_generation=claimed_attempt_count,
                    origin=str(checkpoint_dispatch_claims["origin"]),
                    celery_task_id=celery_task_id,
                )
                execution_attempt_id = attempt.id
                if restoration_checkpoint is not None:
                    if restoration_checkpoint_id is None:
                        raise CheckpointCompatibilityError("Restoration checkpoint identity is missing")
                    await CheckpointRepository.associate_source(
                        session,
                        workspace_id=workspace_id,
                        research_job_id=job_id,
                        consuming_attempt_id=execution_attempt_id,
                        fence_generation=claimed_attempt_count,
                        checkpoint_id=restoration_checkpoint_id,
                        expected_config=execution_config,
                    )

            job_parameters: Dict[str, Any] = dict(parameters) if isinstance(parameters, dict) else {}
            if not job_parameters:
                try:
                    outbox_stmt = (
                        select(OutboxEvent.payload)
                        .where(
                            OutboxEvent.aggregate_id == job_id,
                            OutboxEvent.workspace_id == workspace_id,
                            OutboxEvent.aggregate_type == "research_jobs",
                        )
                        .order_by(OutboxEvent.created_at.desc())
                        .limit(1)
                    )
                    outbox_res = await session.execute(outbox_stmt)
                    outbox_payload = outbox_res.scalar_one_or_none()
                    if isinstance(outbox_payload, dict) and isinstance(outbox_payload.get("parameters"), dict):
                        job_parameters = dict(outbox_payload["parameters"])
                except Exception as param_err:
                    _log_research_execution_diagnostic(
                        stage="precommit_parameter_lookup",
                        job_id=job_id,
                        celery_task_id=celery_task_id,
                        exc=param_err,
                        event_id=diagnostic_event_id,
                        generation=diagnostic_generation,
                        context_established=diagnostic_context_established,
                        claim_mutated=diagnostic_claim_mutated,
                        claim_committed=diagnostic_claim_committed,
                        failure_persistence="not_started",
                    )

            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.RESEARCH,
                event_type=ActivityEventType.RESEARCH_STARTED,
                occurred_at=now,
                actor_type=ActivityActorType.WORKER,
                resource_type=ActivityResourceType.RESEARCH_JOB,
                resource_id=job_id,
                related_project_id=research_project_id,
                resource_label=research_display_label(topic),
                idempotency_key=stable_activity_key(
                    "research.started", workspace_id, job_id, claimed_attempt_count or job.attempt_count
                ),
            ))
            diagnostic_stage = "claim_transaction_commit"
            await session.commit()
            diagnostic_claim_committed = True
            checkpoint_attempt_initialized = bool(checkpoint_mode and execution_attempt_id)

        diagnostic_stage = "research_execution"

        # Publish job.started event
        try:
            await EventStreamService.publish_event_async(
                redis_client,
                workspace_id,
                job_id,
                EventType.JOB_STARTED,
                {"topic": topic, "engine_type": engine_type_str},
            )
        except Exception as pub_err:
            logger.warning("Failed to publish JOB_STARTED event for job %s: %s", job_id, pub_err)

        # 2. Filesystem isolation & canonical path validation (isolated per attempt)
        base_dir = Path(settings.RESEARCH_WORKING_DIR).resolve()
        attempt_dir_name = (
            f"attempt_{claimed_attempt_count}" if claimed_attempt_count is not None else "attempt_unknown"
        )
        job_attempt_parent_dir = (base_dir / str(workspace_id) / str(job_id)).resolve()
        job_working_dir = (job_attempt_parent_dir / attempt_dir_name).resolve()

        # Strict containment verification against traversal and symlink escape
        try:
            job_working_dir.relative_to(base_dir)
        except ValueError:
            raise SecurityError(f"Path traversal detected: {job_working_dir} is outside base directory")

        if job_working_dir == base_dir or job_attempt_parent_dir == base_dir:
            raise SecurityError("Job working directory cannot be the base directory itself")

        job_working_dir.mkdir(parents=True, exist_ok=True)

        # 3. Callback Bridge connecting engine events to Redis Streams and checking cancellation
        def on_engine_event(event: Any) -> None:
            # Check for cooperative cancellation request
            if EventStreamService.is_cancelled_sync(sync_redis, job_id):
                raise EngineExecutionError("Research execution cancelled by user request")

            mapped_type = map_adapter_event_type(event.event_type)
            EventStreamService.publish_event_sync(
                sync_redis,
                workspace_id,
                job_id,
                mapped_type,
                {
                    "stage": event.stage,
                    "message": event.message,
                    "engine_event_type": event.event_type,
                    "details": event.payload,
                },
            )

        # 5. Launch independent periodic worker heartbeat task fenced to claimed_attempt_count
        hb_kwargs: Dict[str, Any] = {
            "interval_seconds": settings.WORKER_HEARTBEAT_INTERVAL_SECONDS,
        }
        hb_sig = inspect.signature(_heartbeat_worker)
        if "expected_attempt_count" in hb_sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in hb_sig.parameters.values()
        ):
            hb_kwargs["expected_attempt_count"] = claimed_attempt_count
        heartbeat_task = asyncio.create_task(
            _heartbeat_worker(
                session_factory,
                workspace_id,
                job_id,
                stop_heartbeat,
                **hb_kwargs,
            )
        )

        # 6. Dispatch Native jobs through a fresh, explicitly injected E2-E6 pipeline,
        # or legacy jobs through the legacy adapter boundary.
        normalized_engine = "costorm" if engine_type_str == "co_storm" else engine_type_str
        if normalized_engine == "native":
            offline = bool(settings.STORM_MOCK_ENGINE)
            orchestrator = _build_native_orchestrator(offline)
            if checkpoint_mode:
                if (
                    execution_config is None
                    or execution_config_id is None
                    or execution_attempt_id is None
                    or claimed_attempt_count is None
                ):
                    raise CheckpointCompatibilityError("Checkpoint-aware attempt initialization is incomplete")
                request = _checkpoint_execution_request(execution_config)
            else:
                request = _build_native_research_request(
                    topic=topic,
                    workspace_id=workspace_id,
                    project_id=job.project_id,
                    job_id=job_id,
                    is_offline=offline,
                    parameters=job_parameters,
                )
                if execution_config is not None and (
                    request.max_perspectives != execution_config.request.max_perspectives
                    or request.budget != execution_config.request.budget
                    or request.is_offline != execution_config.request.is_offline
                    or request.source_mode != execution_config.request.source_mode
                ):
                    raise CheckpointCompatibilityError(
                        "Persisted Native request configuration does not match the dispatched job parameters"
                    )

            def on_native_event(event) -> None:
                EventStreamService.publish_event_sync(
                    sync_redis,
                    workspace_id,
                    job_id,
                    map_adapter_event_type(event.event_type),
                    {
                        "stage": event.stage,
                        "message": event.message,
                        "engine_event_type": event.event_type,
                        "details": event.payload,
                    },
                )

            soft_limit = float(settings.CELERY_TASK_SOFT_TIME_LIMIT)
            provider_reserve = max(
                float(settings.OPENAI_REQUEST_TIMEOUT),
                float(settings.TAVILY_TIMEOUT),
            )
            drain_grace = 5.0
            persistence_reserve = 60.0
            execution_budget = max(
                0.0,
                soft_limit
                - (time.monotonic() - task_started_at)
                - provider_reserve
                - persistence_reserve
                - drain_grace,
            )
            context = ResearchExecutionContext(
                workspace_id=workspace_id,
                project_id=job.project_id,
                job_id=job_id,
                session_factory=session_factory,
                on_event=on_native_event,
                execution_config=execution_config if checkpoint_mode else None,
                execution_attempt_id=execution_attempt_id if checkpoint_mode else None,
                restoration_checkpoint=restoration_checkpoint if checkpoint_mode else None,
                restoration_producing_attempt_id=(
                    restoration_producing_attempt_id if checkpoint_mode else None
                ),
                total_timeout_seconds=execution_budget,
                drain_grace_period_seconds=drain_grace,
                allowed_document_ids=execution_document_ids,
            )
            if checkpoint_mode:
                if (
                    execution_attempt_id is None
                    or claimed_attempt_count is None
                    or execution_config_id is None
                    or execution_config is None
                    or job.project_id is None
                    or celery_task_id is None
                ):
                    raise CheckpointCompatibilityError("Checkpoint callback identity is incomplete")
                checkpoint_callback = _make_fenced_checkpoint_callback(
                    session_factory=session_factory,
                    workspace_id=workspace_id,
                    project_id=job.project_id,
                    job_id=job_id,
                    attempt_id=execution_attempt_id,
                    fence_generation=claimed_attempt_count,
                    execution_config_id=execution_config_id,
                    execution_config=execution_config,
                    celery_task_id=str(celery_task_id),
                    cancellation_event=context.cancellation_event,
                )

                async def tracked_checkpoint_callback(envelope: ResearchCheckpointEnvelope) -> bool:
                    try:
                        return await checkpoint_callback(envelope)
                    except (CheckpointAuthorizationError, CheckpointOwnershipLostError) as callback_err:
                        checkpoint_security_failures.append(callback_err)
                        raise

                context.checkpoint_callback = tracked_checkpoint_callback
            stop_native_monitor = asyncio.Event()

            async def monitor_native_cancellation() -> None:
                await _monitor_native_cancellation(
                    redis_client,
                    job_id,
                    context.cancellation_event,
                    stop_native_monitor,
                )

            cancellation_monitor = asyncio.create_task(monitor_native_cancellation())
            logger.info("Executing Native research job %s (offline=%s)", job_id, offline)
            try:
                result = await orchestrator.execute_async(request, context)
            finally:
                stop_native_monitor.set()
                await cancellation_monitor

            if checkpoint_security_failures:
                raise checkpoint_security_failures[0]

            (
                article_text,
                normalized_outline,
                normalized_references,
                native_report_json,
                normalized_draft_article,
            ) = _normalize_native_result(result)
        elif normalized_engine in ("storm", "costorm"):
            logger.warning(
                "Execution rejected for retired legacy research engine '%s' on job %s",
                normalized_engine,
                job_id,
            )
            raise EngineExecutionError(
                f"Research engine '{engine_type_str}' has been retired and is no longer available "
                "for execution. Please use 'native' (AXIOM Native Intelligence)."
            )
        else:
            raise EngineExecutionError(
                f"Unsupported engine type: '{engine_type_str}'. Supported engines: native."
            )

        # 7. Check for cancellation requested during execution
        if await EventStreamService.is_cancelled_async(redis_client, job_id):
            raise EngineExecutionError("Research execution cancelled by user request")

        # 8. Atomically transition job to completed with attempt fencing, then persist durable
        #    artifacts, citations, and artifact records while holding row ownership.
        #    (Heartbeat remains active through durable writes and final completion commit.)
        article_bytes = article_text.encode("utf-8") if article_text else b""
        durable_base = Path(settings.ARTIFACT_STORAGE_DIR).resolve()
        # E2-R05: attempt-scoped artifact storage path.
        # artifacts/{workspace_id}/{job_id}/{attempt_id}/{file_name}
        # Falls back to legacy path (without attempt_id) for non-checkpoint runs.
        if execution_attempt_id is not None:
            durable_artifact_rel = f"artifacts/{workspace_id}/{job_id}/{execution_attempt_id}/article.md"
            durable_job_dir = (
                durable_base / str(workspace_id) / str(job_id) / str(execution_attempt_id)
            ).resolve()
        else:
            durable_artifact_rel = f"artifacts/{workspace_id}/{job_id}/article.md"
            durable_job_dir = (durable_base / str(workspace_id) / str(job_id)).resolve()

        now = datetime.now(timezone.utc)
        if created_at and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        execution_time_seconds = (
            max(0, int((now - created_at).total_seconds()))
            if created_at
            else 0
        )
        completion_values: Dict[str, Any] = {
            "status": "completed",
            "completed_at": now,
            "polished_article": article_text,
            "draft_article": normalized_draft_article,
            "outline": (
                normalized_outline
                if isinstance(normalized_outline, dict)
                else {"outline": normalized_outline}
            ),
            "execution_time_seconds": execution_time_seconds,
            "updated_at": now,
        }

        completion_committed = False
        observed_status: Optional[str] = None
        diagnostic_stage = "completion_context_establishment"
        async with session_factory() as session:
            await set_workspace_context(session, workspace_id)
            if checkpoint_mode:
                await require_worker_execution_scope(
                    session, purpose="research_job", workspace_id=workspace_id, resource_id=job_id
                )
            completion_where = [
                ResearchJob.id == job_id,
                ResearchJob.workspace_id == workspace_id,
                ResearchJob.status == "running",
            ]
            if claimed_attempt_count is not None:
                completion_where.append(ResearchJob.attempt_count == claimed_attempt_count)
            completion_stmt = (
                update(ResearchJob)
                .where(*completion_where)
                .values(**completion_values)
            )
            diagnostic_stage = "terminal_state_persistence"
            completion_res = await session.execute(completion_stmt)

            if completion_res.rowcount == 0:
                status_stmt = select(ResearchJob.status).where(
                    ResearchJob.id == job_id,
                    ResearchJob.workspace_id == workspace_id,
                )
                status_res = await session.execute(status_stmt)
                observed_status = status_res.scalar_one_or_none()
                await session.rollback()
                if observed_status == "cancel_requested":
                    # The completion write lost to an accepted cancellation after
                    # the final Redis check; reuse the fenced terminal finalizer below.
                    raise EngineExecutionError("Research execution cancelled by user request")
            else:
                if article_text:
                    diagnostic_stage = "artifact_file_persistence"
                    # durable_job_dir is already defined above (E2-R05 attempt-scoped).
                    # Verify containment of durable artifact path
                    try:
                        durable_job_dir.relative_to(durable_base)
                    except ValueError:
                        raise SecurityError(f"Durable artifact path escape detected: {durable_job_dir}")

                    durable_job_dir.mkdir(parents=True, exist_ok=True)
                    durable_file_path = durable_job_dir / "article.md"
                    durable_file_path.write_bytes(article_bytes)
                    logger.info("Persisted durable research artifact to %s", durable_file_path)

                    if native_report_json is not None:
                        (durable_job_dir / "report.json").write_bytes(native_report_json)

                    if normalized_draft_article:
                        (durable_job_dir / "draft_article.md").write_bytes(
                            normalized_draft_article.encode("utf-8")
                        )

                # Idempotent persistence: clear prior artifacts for this job+attempt if any exist.
                # E2-R05: only clear artifacts for the current attempt; different attempts
                # keep independent artifact sets.
                diagnostic_stage = "artifact_metadata_persistence"
                await session.execute(
                    delete(Citation).where(
                        Citation.research_job_id == job_id,
                        Citation.workspace_id == workspace_id,
                    )
                )
                delete_artifact_where = [
                    ResearchArtifact.research_job_id == job_id,
                    ResearchArtifact.workspace_id == workspace_id,
                ]
                if execution_attempt_id is not None:
                    delete_artifact_where.append(
                        ResearchArtifact.attempt_id == execution_attempt_id
                    )
                else:
                    delete_artifact_where.append(
                        ResearchArtifact.attempt_id.is_(None)
                    )
                await session.execute(
                    delete(ResearchArtifact).where(*delete_artifact_where)
                )

                # Persist all discovered web and local-document citations via idempotent upsert
                await _persist_job_citations_upsert(
                    session=session,
                    workspace_id=workspace_id,
                    job_id=job_id,
                    references=normalized_references,
                    engine_type_str=engine_type_str,
                )

                # Persist durable artifact record
                if article_text:
                    artifact = ResearchArtifact(
                        workspace_id=workspace_id,
                        research_job_id=job_id,
                        attempt_id=execution_attempt_id,
                        artifact_type="markdown",
                        file_name="article.md",
                        s3_key=durable_artifact_rel,
                        content_type="text/markdown",
                        file_size_bytes=len(article_bytes),
                    )
                    session.add(artifact)

                if native_report_json is not None:
                    if execution_attempt_id is not None:
                        report_s3_key = f"artifacts/{workspace_id}/{job_id}/{execution_attempt_id}/report.json"
                    else:
                        report_s3_key = f"artifacts/{workspace_id}/{job_id}/report.json"
                    session.add(
                        ResearchArtifact(
                            workspace_id=workspace_id,
                            research_job_id=job_id,
                            attempt_id=execution_attempt_id,
                            artifact_type="report_json",
                            file_name="report.json",
                            s3_key=report_s3_key,
                            content_type="application/json",
                            file_size_bytes=len(native_report_json),
                        )
                    )

                if checkpoint_mode and execution_attempt_id is not None and claimed_attempt_count is not None:
                    diagnostic_stage = "execution_attempt_finalization"
                    await ExecutionAttemptRecorder().finish(
                        session=session,
                        workspace_id=workspace_id,
                        research_job_id=job_id,
                        attempt_id=execution_attempt_id,
                        expected_fence_generation=claimed_attempt_count,
                        terminal_state="completed",
                    )

                # Worker sessions disable autoflush. Persist pending artifact ORM
                # rows while the terminal proof is still available to worker RLS.
                diagnostic_stage = "artifact_metadata_persistence"
                await session.flush()

                attempt_identity = claimed_attempt_count or 1
                if article_text:
                    diagnostic_stage = "report_generated_activity_persistence"
                    await append_activity_event(session, ActivityEventInput(
                        workspace_id=workspace_id,
                        category=ActivityCategory.RESEARCH,
                        event_type=ActivityEventType.REPORT_GENERATED,
                        occurred_at=now,
                        actor_type=ActivityActorType.WORKER,
                        resource_type=ActivityResourceType.RESEARCH_JOB,
                        resource_id=job_id,
                        related_project_id=research_project_id,
                        resource_label=research_display_label(topic),
                        idempotency_key=stable_activity_key(
                            "research.report_generated", workspace_id, job_id, attempt_identity
                        ),
                    ))

                # Keep the proof-consuming terminal Activity last: its trigger
                # creates the notification obligation and consumes worker scope.
                diagnostic_stage = "completion_activity_persistence"
                await append_activity_event(session, ActivityEventInput(
                    workspace_id=workspace_id,
                    category=ActivityCategory.RESEARCH,
                    event_type=ActivityEventType.RESEARCH_COMPLETED,
                    occurred_at=now,
                    actor_type=ActivityActorType.WORKER,
                    resource_type=ActivityResourceType.RESEARCH_JOB,
                    resource_id=job_id,
                    related_project_id=research_project_id,
                    resource_label=research_display_label(topic),
                    idempotency_key=stable_activity_key(
                        "research.completed", workspace_id, job_id, attempt_identity
                    ),
                ))

                diagnostic_stage = "completion_transaction_commit"
                await session.commit()
                completion_committed = True

        # Stop heartbeat only after the durable completion transaction finishes.
        await _stop_heartbeat_task(stop_heartbeat, heartbeat_task)

        if not completion_committed:
            logger.warning(
                "Skipped completion transition for job %s (workspace=%s, claimed_attempt_count=%s): "
                "expected status 'running' for owned attempt, found status=%r "
                "(likely recovered, superseded by retry, or cancelled); preserving existing state",
                job_id,
                workspace_id,
                claimed_attempt_count,
                observed_status,
            )
            return

        # Publish job.completed event
        try:
            await EventStreamService.publish_event_async(
                redis_client,
                workspace_id,
                job_id,
                EventType.JOB_COMPLETED,
                {
                    "status": "completed",
                    "references_count": len(normalized_references) if normalized_references else 0,
                    "execution_time_seconds": execution_time_seconds,
                },
            )
        except Exception as pub_err:
            logger.warning("Failed to publish JOB_COMPLETED event to Redis for job %s: %s", job_id, pub_err)

        logger.info("Research job %s successfully completed and persisted", job_id)

    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, ResearchExecutionCapacityDeferred):
            raise
        failure_origin_stage = diagnostic_stage
        diagnostic_failure_persistence = "attempting"
        _log_research_execution_diagnostic(
            stage=failure_origin_stage,
            job_id=job_id,
            celery_task_id=celery_task_id,
            exc=exc,
            event_id=diagnostic_event_id,
            generation=diagnostic_generation,
            context_established=diagnostic_context_established,
            claim_mutated=diagnostic_claim_mutated,
            claim_committed=diagnostic_claim_committed,
            failure_persistence=diagnostic_failure_persistence,
        )
        is_cancelled = not isinstance(exc, asyncio.CancelledError) and "cancelled" in str(exc).lower()
        now = datetime.now(timezone.utc)
        sanitized_error = sanitize_error_message(str(exc))
        if isinstance(exc, SoftTimeLimitExceeded):
            failure_error_message = (
                "Research job exceeded maximum execution time limit (soft time limit exceeded)"
            )
        elif isinstance(exc, asyncio.CancelledError):
            failure_error_message = "Worker execution interrupted before completion"
        else:
            failure_error_message = sanitized_error
        terminal_status = None
        transitioned_in_except = False

        # Ensure heartbeat task is stopped before persisting failure/cancellation state
        await _stop_heartbeat_task(stop_heartbeat, heartbeat_task)

        # Check Redis cancellation flag prior to opening the DB transaction
        redis_cancelled = False
        if not is_cancelled:
            try:
                redis_cancelled = await EventStreamService.is_cancelled_async(redis_client, job_id)
            except Exception:
                pass
        cancellation_requested = is_cancelled or redis_cancelled

        should_attempt_terminal_failure = (
            cancellation_requested
            or diagnostic_claim_committed
            or claimed_attempt_count is not None
            or (
                failure_origin_stage == "research_job_lookup_and_configuration_validation"
                and isinstance(exc, (CheckpointCompatibilityError, PermissionError))
            )
        )

        if not should_attempt_terminal_failure:
            await _record_research_preclaim_diagnostic(
                session_factory=session_factory,
                job_id=job_id,
                celery_task_id=celery_task_id,
                stage=failure_origin_stage,
                exc=exc,
                event_id=diagnostic_event_id,
                generation=diagnostic_generation,
                context_established=diagnostic_context_established,
                claim_mutated=diagnostic_claim_mutated,
                claim_committed=diagnostic_claim_committed,
            )
            raise

        if cancellation_requested:
            target_status_expr: Any = "cancelled"
            target_error_expr: Any = "Job cancelled by user request"
        else:
            target_status_expr = case(
                (ResearchJob.status == "cancel_requested", "cancelled"),
                else_="failed",
            )
            target_error_expr = case(
                (ResearchJob.status == "cancel_requested", "Job cancelled by user request"),
                else_=failure_error_message,
            )

        terminal_persistence_error: Optional[BaseException] = None
        async with session_factory() as session:
            diagnostic_stage = "failure_handler_context_establishment"
            try:
                await set_workspace_context(session, workspace_id)
            except Exception as persistence_exc:
                diagnostic_failure_persistence = "context_establishment_failed"
                _log_research_execution_diagnostic(
                    stage=diagnostic_stage,
                    job_id=job_id,
                    celery_task_id=celery_task_id,
                    exc=persistence_exc,
                    event_id=diagnostic_event_id,
                    generation=diagnostic_generation,
                    context_established=diagnostic_context_established,
                    claim_mutated=diagnostic_claim_mutated,
                    claim_committed=diagnostic_claim_committed,
                    failure_persistence=diagnostic_failure_persistence,
                )
                terminal_persistence_error = persistence_exc

            if terminal_persistence_error is None:
                diagnostic_failure_persistence = "context_established"
                if checkpoint_mode:
                    diagnostic_stage = "failure_handler_scope_validation"
                    try:
                        await require_worker_execution_scope(
                            session, purpose="research_job", workspace_id=workspace_id, resource_id=job_id
                        )
                    except Exception as persistence_exc:
                        diagnostic_failure_persistence = "scope_validation_failed"
                        _log_research_execution_diagnostic(
                            stage=diagnostic_stage,
                            job_id=job_id,
                            celery_task_id=celery_task_id,
                            exc=persistence_exc,
                            event_id=diagnostic_event_id,
                            generation=diagnostic_generation,
                            context_established=diagnostic_context_established,
                            claim_mutated=diagnostic_claim_mutated,
                            claim_committed=diagnostic_claim_committed,
                            failure_persistence=diagnostic_failure_persistence,
                        )
                        terminal_persistence_error = persistence_exc

            if terminal_persistence_error is None:
                failure_where = [
                    ResearchJob.id == job_id,
                    ResearchJob.workspace_id == workspace_id,
                ]
                if claimed_attempt_count is not None:
                    failure_where.append(ResearchJob.attempt_count == claimed_attempt_count)
                    failure_where.append(ResearchJob.status.in_(["running", "cancel_requested"]))
                else:
                    failure_where.append(
                        ResearchJob.status.in_(["queued", "dispatching", "running", "cancel_requested"])
                    )
                try:
                    failure_candidate = await session.scalar(
                        select(ResearchJob)
                        .where(ResearchJob.id == job_id, ResearchJob.workspace_id == workspace_id)
                        .with_for_update()
                    )
                    candidate_eligible = failure_candidate is not None and (
                        (
                            claimed_attempt_count is not None
                            and failure_candidate.attempt_count == claimed_attempt_count
                            and failure_candidate.status in {"running", "cancel_requested"}
                        )
                        or (
                            claimed_attempt_count is None
                            and failure_candidate.status in {"queued", "dispatching", "running", "cancel_requested"}
                        )
                    )
                    candidate_terminal_status = None
                    if candidate_eligible:
                        candidate_terminal_status = (
                            "cancelled"
                            if cancellation_requested or failure_candidate.status == "cancel_requested"
                            else "failed"
                        )
                        failure_identity = (
                            claimed_attempt_count
                            if claimed_attempt_count is not None
                            else celery_task_id or now.isoformat()
                        )
                        await append_activity_event(session, ActivityEventInput(
                            workspace_id=workspace_id,
                            category=ActivityCategory.RESEARCH,
                            event_type=(
                                ActivityEventType.RESEARCH_CANCELLED
                                if candidate_terminal_status == "cancelled"
                                else ActivityEventType.RESEARCH_FAILED
                            ),
                            occurred_at=now,
                            actor_type=ActivityActorType.WORKER,
                            resource_type=ActivityResourceType.RESEARCH_JOB,
                            resource_id=job_id,
                            related_project_id=failure_candidate.project_id,
                            resource_label=research_display_label(failure_candidate.topic),
                            metadata=(
                                {"failure_code": "timeout" if isinstance(
                                    exc, (SoftTimeLimitExceeded, asyncio.TimeoutError, ProviderTimeoutError)
                                ) else "other"}
                                if candidate_terminal_status == "failed" else {}
                            ),
                            idempotency_key=stable_activity_key(
                                f"research.{candidate_terminal_status}", workspace_id, job_id, failure_identity
                            ),
                        ))
                    failure_stmt = (
                        update(ResearchJob)
                        .where(*failure_where)
                        .values(
                            status=target_status_expr,
                            completed_at=now,
                            error_message=target_error_expr,
                            updated_at=now,
                        )
                    )
                    failure_res = await session.execute(failure_stmt)

                    if failure_res.rowcount == 0:
                        status_res = await session.execute(
                            select(ResearchJob.status).where(
                                ResearchJob.id == job_id,
                                ResearchJob.workspace_id == workspace_id,
                            )
                        )
                        terminal_status = status_res.scalar_one_or_none()
                        await session.rollback()
                        diagnostic_failure_persistence = "rejected_by_execution_fence"
                        _log_research_execution_diagnostic(
                            stage="fenced_failure_persistence_rejected",
                            job_id=job_id,
                            celery_task_id=celery_task_id,
                            exc=exc,
                            event_id=diagnostic_event_id,
                            generation=diagnostic_generation,
                            context_established=diagnostic_context_established,
                            claim_mutated=diagnostic_claim_mutated,
                            claim_committed=diagnostic_claim_committed,
                            failure_persistence=diagnostic_failure_persistence,
                        )
                    else:
                        if candidate_terminal_status is None:
                            raise RuntimeError("Research failure transition has no matching Activity event candidate")
                        terminal_status = candidate_terminal_status
                        if (
                            checkpoint_mode
                            and execution_attempt_id is not None
                            and claimed_attempt_count is not None
                            and terminal_status in {"failed", "cancelled"}
                            and (checkpoint_attempt_initialized or failure_origin_stage == "claim_transaction_commit")
                        ):
                            await ExecutionAttemptRecorder().finish(
                                session=session,
                                workspace_id=workspace_id,
                                research_job_id=job_id,
                                attempt_id=execution_attempt_id,
                                expected_fence_generation=claimed_attempt_count,
                                terminal_state=terminal_status,
                                failure_code=(
                                    "cancelled"
                                    if terminal_status == "cancelled"
                                    else _resume_failure_code(exc, cancellation_requested=cancellation_requested)
                                ),
                                sanitized_failure_message=(
                                    "Job cancelled by user request"
                                    if terminal_status == "cancelled"
                                    else failure_error_message
                                ),
                            )
                        diagnostic_stage = "failure_persistence_commit"
                        await session.commit()
                        transitioned_in_except = True
                        diagnostic_failure_persistence = "committed"
                except Exception as persistence_exc:
                    await session.rollback()
                    diagnostic_failure_persistence = (
                        "commit_failed"
                        if diagnostic_stage == "failure_persistence_commit"
                        else "failure_persistence_failed"
                    )
                    _log_research_execution_diagnostic(
                        stage=diagnostic_stage,
                        job_id=job_id,
                        celery_task_id=celery_task_id,
                        exc=persistence_exc,
                        event_id=diagnostic_event_id,
                        generation=diagnostic_generation,
                        context_established=diagnostic_context_established,
                        claim_mutated=diagnostic_claim_mutated,
                        claim_committed=diagnostic_claim_committed,
                        failure_persistence=diagnostic_failure_persistence,
                    )
                    terminal_persistence_error = persistence_exc

        if not diagnostic_claim_committed and not transitioned_in_except:
            await _record_research_preclaim_diagnostic(
                session_factory=session_factory,
                job_id=job_id,
                celery_task_id=celery_task_id,
                stage=failure_origin_stage,
                exc=exc,
                event_id=diagnostic_event_id,
                generation=diagnostic_generation,
                context_established=diagnostic_context_established,
                claim_mutated=diagnostic_claim_mutated,
                claim_committed=diagnostic_claim_committed,
            )

        if terminal_persistence_error is not None:
            raise terminal_persistence_error

        if transitioned_in_except and terminal_status == "cancelled":
            try:
                await EventStreamService.publish_event_async(
                    redis_client,
                    workspace_id,
                    job_id,
                    EventType.JOB_CANCELLED,
                    {"reason": "Cancelled by user request"},
                )
            except Exception as pub_err:
                logger.warning("Failed to publish JOB_CANCELLED event for job %s: %s", job_id, pub_err)
            logger.info("Research job %s marked cancelled", job_id)
        elif transitioned_in_except and terminal_status == "failed":
            try:
                await EventStreamService.publish_event_async(
                    redis_client,
                    workspace_id,
                    job_id,
                    EventType.JOB_FAILED,
                    {"error": sanitized_error},
                )
            except Exception as pub_err:
                logger.warning("Failed to publish JOB_FAILED event for job %s: %s", job_id, pub_err)
            logger.info(
                "Research failure persistence completed job_id=%s failure_persistence=%s",
                job_id,
                diagnostic_failure_persistence,
            )
        else:
            logger.info(
                "Research job %s raised after reaching terminal state '%s'; preserving persisted state",
                job_id,
                terminal_status,
            )

        if (
            (checkpoint_mode and claimed_attempt_count is not None and not checkpoint_attempt_initialized)
            or (claimed_attempt_count is not None and not diagnostic_claim_committed and not transitioned_in_except)
        ):
            # Attempt initialization and job claim share one transaction. Re-raising
            # propagates the failure to Celery, but late acknowledgement does not
            # guarantee redelivery for ordinary task failures: Celery's
            # task_acks_on_failure_or_timeout policy may still acknowledge them.
            # Explicit retries and worker-loss handling use separate Celery paths;
            # expired-dispatch recovery remains the dispatcher's responsibility.
            raise

        if isinstance(exc, (CheckpointAuthorizationError, CheckpointOwnershipLostError)):
            raise

        if isinstance(exc, (SoftTimeLimitExceeded, asyncio.CancelledError)):
            if terminal_status != "completed":
                raise

    finally:
        try:
            await _stop_heartbeat_task(stop_heartbeat, heartbeat_task)
        finally:
            try:
                # Isolated resource cleanup (clean intermediate files within job_working_dir only)
                if job_working_dir and job_working_dir.exists():
                    try:
                        # Re-validate containment before deletion
                        base_dir_check = Path(settings.RESEARCH_WORKING_DIR).resolve()
                        resolved_dir = job_working_dir.resolve()
                        resolved_dir.relative_to(base_dir_check)
                        if resolved_dir == base_dir_check:
                            raise SecurityError("Refusing to delete base working directory")

                        shutil.rmtree(job_working_dir, ignore_errors=False)
                        logger.debug("Cleaned temporary job working directory: %s", job_working_dir)
                        if job_attempt_parent_dir and job_attempt_parent_dir.exists():
                            try:
                                job_attempt_parent_dir.rmdir()
                            except OSError:
                                pass
                    except Exception as clean_err:
                        sanitized_clean_err = sanitize_error_message(str(clean_err))
                        logger.error(
                            "Observable cleanup failure for job %s in directory %s: %s",
                            job_id,
                            job_working_dir.name,
                            sanitized_clean_err,
                        )
            finally:
                await redis_client.aclose()


@celery_app.task(
    name="app.worker.tasks.execute_research_job",
    bind=True,
    acks_late=True,
    max_retries=18,  # Only explicit capacity deferrals retry; domain errors remain terminal.
)
def execute_research_job(
    self,
    job_id: str,
    workspace_id: str,
    enable_native_perspective_discovery: bool = False,
    execution_capability: Optional[str] = None,
) -> None:
    """Celery task entrypoint for research job execution."""
    logger.info(
        "Celery task execute_research_job invoked: job_id=%s, workspace_id=%s, enable_native_perspective_discovery=%s",
        job_id,
        workspace_id,
        enable_native_perspective_discovery,
    )
    if type(enable_native_perspective_discovery) is not bool:
        raise ValueError(
            f"'enable_native_perspective_discovery' must be a boolean (got {enable_native_perspective_discovery!r} of type {type(enable_native_perspective_discovery).__name__})"
        )
    celery_task_id = self.request.id if getattr(self, "request", None) and getattr(self.request, "id", None) else None
    try:
        asyncio.run(
            _execute_research_job_async(
                uuid.UUID(job_id),
                uuid.UUID(workspace_id),
                enable_native_perspective_discovery=enable_native_perspective_discovery,
                celery_task_id=celery_task_id,
                execution_capability=execution_capability,
            )
        )
    except ResearchExecutionCapacityDeferred as exc:
        raise self.retry(
            exc=exc,
            countdown=settings.RESEARCH_EXECUTION_ADMISSION_RETRY_SECONDS,
            max_retries=18,
        )


class _DocumentIngestionRetryAuthorization(Exception):
    """Internal carrier for committed single-use retry credentials without secret exposure in str/repr."""

    def __init__(
        self,
        original_exc: Exception,
        *,
        retry_credential: str,
        execution_capability: Optional[str],
    ) -> None:
        super().__init__(sanitize_error_message(str(original_exc)))
        self.original_exc = original_exc
        self._retry_credential = retry_credential
        self._execution_capability = execution_capability

    def __repr__(self) -> str:
        return f"_DocumentIngestionRetryAuthorization(original_type={type(self.original_exc).__name__})"


async def _ingest_document_async(
    document_id: uuid.UUID,
    workspace_id: uuid.UUID,
    execution_capability: Optional[str] = None,
    celery_task_id: Optional[str] = None,
    *,
    retry_credential: Optional[str] = None,
    allow_retry: bool = False,
) -> None:
    if execution_capability is not None and not settings.WORKER_REQUIRE_JOB_CAPABILITY:
        raise PermissionError("Worker received a dispatch ticket while secure capability mode is disabled")
    if settings.WORKER_REQUIRE_JOB_CAPABILITY:
        if not execution_capability or not celery_task_id:
            raise PermissionError("Secure document task is missing dispatch authorization")
        capability = WorkerExecutionCapability.from_database_ticket(execution_capability)
        claims = capability.claims
        if (
            claims.purpose != "document_ingest"
            or claims.document_id != document_id
            or claims.workspace_id != workspace_id
            or claims.task_id != uuid.UUID(celery_task_id)
            or claims.origin != "document_ingest"
            or claims.generation is None
            or claims.generation < 1
        ):
            raise PermissionError("Document ingestion task does not match its database-issued capability")
        token = bind_worker_execution_capability(execution_capability, celery_task_id)
        try:
            await _ingest_document_bound_async(
                document_id,
                workspace_id,
                celery_task_id,
                retry_credential=retry_credential,
                allow_retry=allow_retry,
            )
        finally:
            reset_worker_execution_capability(token)
        return
    await _ingest_document_bound_async(
        document_id,
        workspace_id,
        celery_task_id,
        retry_credential=retry_credential,
        allow_retry=allow_retry,
    )


async def _deliver_notification_async(
    delivery_id: uuid.UUID,
    workspace_id: uuid.UUID,
    execution_capability: str,
    celery_task_id: str,
) -> None:
    """Persist one notification through the database's capability-scoped functions."""
    capability = WorkerExecutionCapability.from_database_ticket(execution_capability)
    claims = capability.claims
    if (
        claims.purpose != "notification_delivery"
        or claims.delivery_id != delivery_id
        or claims.workspace_id != workspace_id
        or claims.task_id != uuid.UUID(celery_task_id)
        or claims.origin != "notification_delivery"
    ):
        raise PermissionError("Notification task does not match its database-issued capability")

    token = bind_worker_execution_capability(
        execution_capability,
        celery_task_id,
        purpose="notification_delivery",
    )
    claim_committed = False
    try:
        session_factory = get_worker_session_factory()
        async with session_factory() as session:
            await set_workspace_context(session, workspace_id)
            await require_worker_execution_scope(
                session,
                purpose="notification_delivery",
                workspace_id=workspace_id,
                resource_id=delivery_id,
            )
            scope = await session.scalar(text("SELECT public.notification_delivery_execution_scope()"))
            if isinstance(scope, str):
                scope = json.loads(scope)
            if scope is None:
                await session.rollback()
                logger.info("Ignoring stale notification delivery capability (delivery_id=%s)", delivery_id)
                return
            if not isinstance(scope, dict) or any((
                str(scope.get("delivery_id", "")).lower() != str(claims.delivery_id).lower(),
                str(scope.get("activity_event_id", "")).lower() != str(claims.activity_event_id).lower(),
                str(scope.get("workspace_id", "")).lower() != str(claims.workspace_id).lower(),
                str(scope.get("event_id", "")).lower() != str(claims.event_id).lower(),
                str(scope.get("task_id", "")).lower() != str(claims.task_id).lower(),
                scope.get("generation") != claims.generation,
                scope.get("purpose") != claims.purpose,
            )):
                raise PermissionError("Notification execution scope does not match its capability")

            claimed = await session.scalar(
                text("SELECT public.claim_notification_delivery_operation(:delivery_id)"),
                {"delivery_id": delivery_id},
            )
            if isinstance(claimed, str):
                claimed = json.loads(claimed)
            if (
                not isinstance(claimed, dict)
                or str(claimed.get("id", "")).lower() != str(delivery_id).lower()
                or claimed.get("generation") != claims.generation
            ):
                raise PermissionError("Notification claim does not match the authorized generation")
            await session.commit()
            claim_committed = True

        # Keep the durable attempt claim separate so completion failures can be
        # recorded against the committed lease without making notification insertions
        # non-atomic with delivery completion.
        async with session_factory() as session:
            await set_workspace_context(session, workspace_id)
            await require_worker_execution_scope(
                session,
                purpose="notification_delivery",
                workspace_id=workspace_id,
                resource_id=delivery_id,
            )
            completed = await session.scalar(
                text("SELECT public.complete_notification_delivery_operation(:delivery_id)"),
                {"delivery_id": delivery_id},
            )
            if isinstance(completed, str):
                completed = json.loads(completed)
            if not isinstance(completed, dict):
                raise RuntimeError("Notification completion returned an invalid result")
            await session.commit()
            logger.info(
                "Notification delivery finalized (delivery_id=%s, status=%s)",
                delivery_id,
                completed.get("status"),
            )
    except Exception as exc:
        logger.warning(
            "Notification delivery execution failed (delivery_id=%s, error_type=%s)",
            delivery_id,
            type(exc).__name__,
        )
        # The database owns retry timing and exhaustion. Record a failure only if the
        # capability still owns the current generation; never invoke Celery retry.
        if claim_committed:
            try:
                async with get_worker_session_factory()() as failure_session:
                    await set_workspace_context(failure_session, workspace_id)
                    await require_worker_execution_scope(
                        failure_session,
                        purpose="notification_delivery",
                        workspace_id=workspace_id,
                        resource_id=delivery_id,
                    )
                    await failure_session.scalar(
                        text("SELECT public.fail_notification_delivery_operation(:delivery_id, :failure_code)"),
                        {
                            "delivery_id": delivery_id,
                            "failure_code": "transient_db" if isinstance(exc, DBAPIError) else "other",
                        },
                    )
                    await failure_session.commit()
                    logger.info("Notification delivery retry state recorded (delivery_id=%s)", delivery_id)
            except Exception as failure_error:
                logger.warning(
                    "Notification failure state was not recorded (delivery_id=%s, error_type=%s)",
                    delivery_id,
                    type(failure_error).__name__,
                )
        raise
    finally:
        reset_worker_execution_capability(token)


@celery_app.task(
    name="app.worker.tasks.deliver_notification",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def deliver_notification(
    self,
    delivery_id: str,
    workspace_id: str,
    execution_capability: str,
) -> None:
    """Run a single notification delivery authorized by the Dispatcher ticket."""
    if not isinstance(delivery_id, str) or not isinstance(workspace_id, str):
        raise ValueError("Notification task identifiers must be UUID strings")
    if not isinstance(execution_capability, str) or not execution_capability:
        raise PermissionError("Notification delivery requires a dispatch capability")
    task_id = getattr(getattr(self, "request", None), "id", None)
    if not isinstance(task_id, str) or not task_id:
        raise PermissionError("Notification delivery requires a bound task identifier")
    asyncio.run(
        _deliver_notification_async(
            uuid.UUID(delivery_id),
            uuid.UUID(workspace_id),
            execution_capability,
            task_id,
        )
    )


async def _ingest_document_bound_async(
    document_id: uuid.UUID,
    workspace_id: uuid.UUID,
    celery_task_id: Optional[str] = None,
    *,
    retry_credential: Optional[str] = None,
    allow_retry: bool = False,
) -> None:
    """Asynchronously extracts, chunks, embeds, and persists document text and pgvector embeddings."""
    session_factory = get_worker_session_factory()
    logger.info("Starting document ingestion: doc_id=%s, workspace_id=%s", document_id, workspace_id)

    claim_id: Optional[uuid.UUID] = None
    claim_committed = False
    completion_committed = False
    is_pg = False

    # 1. Atomic conditional claim: database-fenced on PostgreSQL, conditional update on SQLite.
    async with session_factory() as session:
        is_pg = session.bind is not None and session.bind.dialect.name == "postgresql"
        await set_workspace_context(session, workspace_id)
        await require_worker_execution_scope(
            session,
            purpose="document_ingest",
            workspace_id=workspace_id,
            resource_id=document_id,
        )
        now = datetime.now(timezone.utc)
        if is_pg:
            if not celery_task_id:
                raise PermissionError("PostgreSQL document ingestion requires a bound task identifier")
            claim_raw = await session.scalar(
                text(
                    "SELECT public.claim_document_ingestion_execution("
                    ":workspace_id, :document_id, :task_id, :retry_credential)"
                ),
                {
                    "workspace_id": workspace_id,
                    "document_id": document_id,
                    "task_id": uuid.UUID(celery_task_id),
                    "retry_credential": retry_credential,
                },
            )
            claim_data = json.loads(claim_raw) if isinstance(claim_raw, str) else claim_raw
            if not isinstance(claim_data, dict):
                raise RuntimeError("Database returned an invalid document ingestion claim payload")
            if not claim_data.get("claimed"):
                await session.rollback()
                logger.info(
                    "Skipping document %s ingestion claim (workspace=%s, reason=%s)",
                    document_id,
                    workspace_id,
                    claim_data.get("reason"),
                )
                return
            claim_id = uuid.UUID(str(claim_data["claim_id"]))
            project_id = uuid.UUID(str(claim_data["project_id"]))
            file_type = str(claim_data["file_type"])
            document_title = claim_data.get("title")
            original_filename = claim_data.get("original_filename")
            claimed_at_raw = claim_data.get("claimed_at")
            claim_occurred_at = (
                datetime.fromisoformat(str(claimed_at_raw).replace("Z", "+00:00"))
                if claimed_at_raw
                else now
            )
            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.DOCUMENTS,
                event_type=ActivityEventType.DOCUMENT_PROCESSING_STARTED,
                occurred_at=claim_occurred_at,
                actor_type=ActivityActorType.WORKER,
                resource_type=ActivityResourceType.DOCUMENT,
                resource_id=document_id,
                related_project_id=project_id,
                resource_label=document_title or original_filename,
                idempotency_key=stable_activity_key(
                    "document.processing_started", workspace_id, document_id, claim_id
                ),
            ))
            await session.commit()
            claim_committed = True
        else:
            claim_id = uuid.uuid4()
            claim_stmt = (
                update(Document)
                .where(
                    Document.id == document_id,
                    Document.workspace_id == workspace_id,
                    Document.deleted_at.is_(None),
                    Document.parsing_status.in_(["pending", "failed"]),
                    Document.active_ingestion_claim_id.is_(None),
                )
                .values(
                    parsing_status="processing",
                    active_ingestion_claim_id=claim_id,
                    pending_ingestion_retry_token_hash=None,
                    updated_at=now,
                )
            )
            claim_res = await session.execute(claim_stmt)

            if claim_res.rowcount == 0:
                status_stmt = select(Document.parsing_status, Document.deleted_at).where(
                    Document.id == document_id,
                    Document.workspace_id == workspace_id,
                )
                status_row = (await session.execute(status_stmt)).first()
                await session.rollback()

                if status_row is None or status_row.deleted_at is not None:
                    logger.warning("Document %s not found or deleted in workspace %s; aborting ingestion", document_id, workspace_id)
                    return
                current_status = status_row.parsing_status
                if current_status == "completed":
                    logger.info("Document %s already marked completed; skipping duplicate ingestion", document_id)
                    return
                if current_status == "processing":
                    logger.warning(
                        "Document %s is already claimed and processing by another worker; skipping duplicate ingestion",
                        document_id,
                    )
                    return

                logger.warning("Document %s in non-claimable status '%s'; skipping ingestion", document_id, current_status)
                return

            meta_stmt = select(
                Document.project_id, Document.file_type, Document.title, Document.original_filename
            ).where(
                Document.id == document_id,
                Document.workspace_id == workspace_id,
            )
            meta_res = await session.execute(meta_stmt)
            project_id, file_type, document_title, original_filename = meta_res.one()
            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.DOCUMENTS,
                event_type=ActivityEventType.DOCUMENT_PROCESSING_STARTED,
                occurred_at=now,
                actor_type=ActivityActorType.WORKER,
                resource_type=ActivityResourceType.DOCUMENT,
                resource_id=document_id,
                related_project_id=project_id,
                resource_label=document_title or original_filename,
                idempotency_key=stable_activity_key(
                    "document.processing_started", workspace_id, document_id, claim_id
                ),
            ))
            await session.commit()
            claim_committed = True

    try:
        # 2. Resolve document on disk
        ext = f".{file_type}"
        file_path = DocumentStorageService.resolve_document_path(workspace_id, project_id, document_id, ext)

        # 3. Extract text
        extracted_doc = extract_document_text(file_path, file_type)

        # 4. Deterministic chunking
        chunker = DeterministicChunker()
        base_meta = {
            "document_id": str(document_id),
            "project_id": str(project_id),
            "file_type": file_type,
        }
        chunks = chunker.chunk_document(extracted_doc, base_metadata=base_meta)
        if not chunks:
            raise DocumentExtractionError("No valid text chunks generated from document")

        # 5. Generate embeddings
        provider = get_embedding_provider()
        texts = [c.chunk_text for c in chunks]
        embeddings = provider.embed_texts(texts)

        # 6. Transactional persistence (fenced against concurrent deletion and stale claims)
        async with session_factory() as session:
            await set_workspace_context(session, workspace_id)
            await require_worker_execution_scope(
                session,
                purpose="document_ingest",
                workspace_id=workspace_id,
                resource_id=document_id,
            )

            if is_pg:
                ready = await session.scalar(
                    text(
                        "SELECT public.begin_document_ingestion_completion("
                        ":workspace_id, :document_id, :claim_id)"
                    ),
                    {
                        "workspace_id": workspace_id,
                        "document_id": document_id,
                        "claim_id": claim_id,
                    },
                )
                if not ready:
                    await session.rollback()
                    logger.warning(
                        "Document %s deleted during ingestion (workspace=%s); skipping chunk persistence",
                        document_id,
                        workspace_id,
                    )
                    return

                await session.execute(
                    delete(DocumentChunk).where(
                        DocumentChunk.document_id == document_id,
                        DocumentChunk.workspace_id == workspace_id,
                    )
                )

                for idx, chunk in enumerate(chunks):
                    vec = embeddings[idx]
                    db_chunk = DocumentChunk(
                        id=uuid.uuid4(),
                        document_id=document_id,
                        workspace_id=workspace_id,
                        chunk_index=chunk.chunk_index,
                        chunk_text=chunk.chunk_text,
                        token_count=chunk.token_count,
                        embedding_provider=provider.provider_name,
                        embedding_model=provider.model_name,
                        embedding_dimension=provider.dimension,
                        is_normalized=provider.is_normalized,
                        embedding=vec,
                        chunk_metadata=chunk.metadata,
                    )
                    session.add(db_chunk)
                await session.flush()

                comp_raw = await session.scalar(
                    text(
                        "SELECT public.complete_document_ingestion_execution("
                        ":workspace_id, :document_id, :claim_id)"
                    ),
                    {
                        "workspace_id": workspace_id,
                        "document_id": document_id,
                        "claim_id": claim_id,
                    },
                )
                comp_data = json.loads(comp_raw) if isinstance(comp_raw, str) else comp_raw
                if not isinstance(comp_data, dict):
                    raise RuntimeError("Database returned an invalid document completion payload")
                completed_raw = comp_data.get("completed_at")
                completed_at = (
                    datetime.fromisoformat(str(completed_raw).replace("Z", "+00:00"))
                    if completed_raw
                    else datetime.now(timezone.utc)
                )
                await append_activity_event(session, ActivityEventInput(
                    workspace_id=workspace_id,
                    category=ActivityCategory.DOCUMENTS,
                    event_type=ActivityEventType.DOCUMENT_INDEXED,
                    occurred_at=completed_at,
                    actor_type=ActivityActorType.WORKER,
                    resource_type=ActivityResourceType.DOCUMENT,
                    resource_id=document_id,
                    related_project_id=project_id,
                    resource_label=comp_data.get("title") or comp_data.get("original_filename") or document_title or original_filename,
                    idempotency_key=stable_activity_key(
                        "document.indexed", workspace_id, document_id, claim_id
                    ),
                ))
                await session.commit()
                completion_committed = True
                logger.info("Successfully ingested document %s (%d chunks persisted)", document_id, len(chunks))
            else:
                completed_at = datetime.now(timezone.utc)
                comp_res = await session.execute(
                    update(Document)
                    .where(
                        Document.id == document_id,
                        Document.workspace_id == workspace_id,
                        Document.deleted_at.is_(None),
                        Document.parsing_status == "processing",
                        Document.active_ingestion_claim_id == claim_id,
                    )
                    .values(
                        parsing_status="completed",
                        active_ingestion_claim_id=None,
                        pending_ingestion_retry_token_hash=None,
                        updated_at=completed_at,
                    )
                )
                if comp_res.rowcount == 0:
                    await session.rollback()
                    logger.warning(
                        "Document %s deleted or no longer processing during ingestion (workspace=%s); skipping chunk persistence",
                        document_id,
                        workspace_id,
                    )
                    return

                # Delete any previous chunks for idempotency on retry
                await session.execute(
                    delete(DocumentChunk).where(
                        DocumentChunk.document_id == document_id,
                        DocumentChunk.workspace_id == workspace_id,
                    )
                )

                # Persist all chunks with vector embeddings
                for idx, chunk in enumerate(chunks):
                    vec = embeddings[idx]
                    db_chunk = DocumentChunk(
                        id=uuid.uuid4(),
                        document_id=document_id,
                        workspace_id=workspace_id,
                        chunk_index=chunk.chunk_index,
                        chunk_text=chunk.chunk_text,
                        token_count=chunk.token_count,
                        embedding_provider=provider.provider_name,
                        embedding_model=provider.model_name,
                        embedding_dimension=provider.dimension,
                        is_normalized=provider.is_normalized,
                        embedding=vec,
                        chunk_metadata=chunk.metadata,
                    )
                    session.add(db_chunk)

                await append_activity_event(session, ActivityEventInput(
                    workspace_id=workspace_id,
                    category=ActivityCategory.DOCUMENTS,
                    event_type=ActivityEventType.DOCUMENT_INDEXED,
                    occurred_at=completed_at,
                    actor_type=ActivityActorType.WORKER,
                    resource_type=ActivityResourceType.DOCUMENT,
                    resource_id=document_id,
                    related_project_id=project_id,
                    resource_label=document_title or original_filename,
                    idempotency_key=stable_activity_key(
                        "document.indexed", workspace_id, document_id, claim_id
                    ),
                ))

                await session.commit()
                completion_committed = True
                logger.info("Successfully ingested document %s (%d chunks persisted)", document_id, len(chunks))

    except Exception as exc:
        sanitized_err = sanitize_error_message(str(exc))
        logger.error("Document %s ingestion failed: %s", document_id, sanitized_err)
        issued_retry_credential: Optional[str] = None
        if claim_committed and not completion_committed and claim_id is not None:
            if isinstance(exc, DocumentExtractionError):
                failure_code = "validation"
            elif isinstance(exc, (asyncio.TimeoutError, ProviderTimeoutError)):
                failure_code = "timeout"
            elif isinstance(exc, OSError):
                failure_code = "storage"
            else:
                failure_code = "other"

            async with session_factory() as session:
                try:
                    await set_workspace_context(session, workspace_id)
                    await require_worker_execution_scope(
                        session,
                        purpose="document_ingest",
                        workspace_id=workspace_id,
                        resource_id=document_id,
                    )
                    if is_pg:
                        if not celery_task_id:
                            raise PermissionError("PostgreSQL document failure requires a bound task identifier")
                        fail_raw = await session.scalar(
                            text(
                                "SELECT public.fail_document_ingestion_execution("
                                ":workspace_id, :document_id, :task_id, :claim_id, :request_retry)"
                            ),
                            {
                                "workspace_id": workspace_id,
                                "document_id": document_id,
                                "task_id": uuid.UUID(celery_task_id),
                                "claim_id": claim_id,
                                "request_retry": bool(allow_retry),
                            },
                        )
                        fail_data = json.loads(fail_raw) if isinstance(fail_raw, str) else fail_raw
                        if isinstance(fail_data, dict) and fail_data.get("transitioned"):
                            failed_raw = fail_data.get("failed_at")
                            failed_at = (
                                datetime.fromisoformat(str(failed_raw).replace("Z", "+00:00"))
                                if failed_raw
                                else datetime.now(timezone.utc)
                            )
                            await append_activity_event(session, ActivityEventInput(
                                workspace_id=workspace_id,
                                category=ActivityCategory.DOCUMENTS,
                                event_type=ActivityEventType.DOCUMENT_PROCESSING_FAILED,
                                occurred_at=failed_at,
                                actor_type=ActivityActorType.WORKER,
                                resource_type=ActivityResourceType.DOCUMENT,
                                resource_id=document_id,
                                related_project_id=uuid.UUID(str(fail_data["project_id"])),
                                resource_label=fail_data.get("title") or fail_data.get("original_filename"),
                                metadata={"failure_code": failure_code},
                                idempotency_key=stable_activity_key(
                                    "document.processing_failed", workspace_id, document_id, claim_id
                                ),
                            ))
                            await session.commit()
                            if fail_data.get("retry_authorized") and fail_data.get("retry_credential"):
                                issued_retry_credential = str(fail_data["retry_credential"])
                        else:
                            await session.rollback()
                    else:
                        failed_at = datetime.now(timezone.utc)
                        fail_res = await session.execute(
                            update(Document)
                            .where(
                                Document.id == document_id,
                                Document.workspace_id == workspace_id,
                                Document.deleted_at.is_(None),
                                Document.parsing_status == "processing",
                                Document.active_ingestion_claim_id == claim_id,
                            )
                            .values(
                                parsing_status="failed",
                                active_ingestion_claim_id=None,
                                updated_at=failed_at,
                            )
                        )
                        if fail_res.rowcount > 0:
                            failure_doc = await session.scalar(select(Document).where(
                                Document.id == document_id,
                                Document.workspace_id == workspace_id,
                            ))
                            if failure_doc is not None:
                                await append_activity_event(session, ActivityEventInput(
                                    workspace_id=workspace_id,
                                    category=ActivityCategory.DOCUMENTS,
                                    event_type=ActivityEventType.DOCUMENT_PROCESSING_FAILED,
                                    occurred_at=failed_at,
                                    actor_type=ActivityActorType.WORKER,
                                    resource_type=ActivityResourceType.DOCUMENT,
                                    resource_id=document_id,
                                    related_project_id=failure_doc.project_id,
                                    resource_label=failure_doc.title or failure_doc.original_filename,
                                    metadata={"failure_code": failure_code},
                                    idempotency_key=stable_activity_key(
                                        "document.processing_failed", workspace_id, document_id, claim_id
                                    ),
                                ))
                            await session.commit()
                        else:
                            await session.rollback()
                except Exception as update_err:
                    logger.error(
                        "Failed to mark document %s as failed: %s",
                        document_id,
                        sanitize_error_message(str(update_err)),
                    )
        if issued_retry_credential is not None:
            raise _DocumentIngestionRetryAuthorization(
                exc,
                retry_credential=issued_retry_credential,
                execution_capability=get_bound_worker_execution_capability(),
            ) from exc
        raise


@celery_app.task(
    name="app.worker.tasks.ingest_document",
    bind=True,
    acks_late=True,
    max_retries=2,
)
def ingest_document(
    self,
    document_id: str,
    workspace_id: str,
    execution_capability: Optional[str] = None,
    retry_credential: Optional[str] = None,
) -> None:
    """Celery task entrypoint for asynchronous document text extraction and vector embedding."""
    logger.info("Celery task ingest_document invoked: doc_id=%s, workspace_id=%s", document_id, workspace_id)
    try:
        celery_task_id = self.request.id if getattr(self, "request", None) and getattr(self.request, "id", None) else None
        current_retries = int(getattr(getattr(self, "request", None), "retries", 0) or 0)
        max_retries = int(getattr(self, "max_retries", 2) or 0)
        asyncio.run(_ingest_document_async(
            uuid.UUID(document_id),
            uuid.UUID(workspace_id),
            execution_capability,
            celery_task_id,
            retry_credential=retry_credential,
            allow_retry=(current_retries < max_retries),
        ))
    except _DocumentIngestionRetryAuthorization as retry_auth:
        retry_exc = retry_auth.original_exc
        logger.error("Celery task ingest_document failed: %s", sanitize_error_message(str(retry_exc)))
        retry_kwargs: Dict[str, Any] = {
            "document_id": document_id,
            "workspace_id": workspace_id,
        }
        cap = retry_auth._execution_capability or execution_capability
        if cap is not None:
            retry_kwargs["execution_capability"] = cap
        if retry_auth._retry_credential:
            retry_kwargs["retry_credential"] = retry_auth._retry_credential
        try:
            raise self.retry(
                exc=retry_exc,
                countdown=10,
                kwargs=retry_kwargs,
                kwargsrepr=(
                    "{'document_id': '[id]', 'workspace_id': '[id]', "
                    "'execution_capability': '[REDACTED]', 'retry_credential': '[REDACTED]'}"
                ),
            )
        except Retry:
            raise
        except Exception as retry_pub_exc:
            logger.error(
                "Celery retry publication failed for document %s (error_type=%s): %s",
                document_id,
                type(retry_pub_exc).__name__,
                sanitize_error_message(str(retry_pub_exc)),
            )
            raise retry_exc from retry_pub_exc
    except Exception as exc:
        logger.error("Celery task ingest_document failed: %s", sanitize_error_message(str(exc)))
        raise


@celery_app.task(
    name="app.worker.tasks.cleanup_document_source",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def cleanup_document_source(
    self,
    cleanup_operation_id: str,
    workspace_id: str,
    execution_capability: Optional[str] = None,
) -> str:
    """Execute one database-authorized source cleanup; durable retries use PostgreSQL."""
    celery_task_id = (
        self.request.id
        if getattr(self, "request", None) and getattr(self.request, "id", None)
        else None
    )
    try:
        operation_uuid = uuid.UUID(cleanup_operation_id)
        workspace_uuid = uuid.UUID(workspace_id)
        if not celery_task_id:
            raise PermissionError("Cleanup task is missing its Celery execution identity")
        return asyncio.run(execute_document_cleanup(
            operation_uuid,
            workspace_uuid,
            execution_capability or "",
            celery_task_id,
        ))
    except Exception as exc:
        logger.error(
            "Celery document cleanup failed operation_id=%s workspace_id=%s error_type=%s",
            cleanup_operation_id,
            workspace_id,
            type(exc).__name__,
        )
        raise

