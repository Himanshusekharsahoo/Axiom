"""Research Domain Service with Transactional Outbox Pattern."""

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import List, Optional
from sqlalchemy import and_, case, exists, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ConflictError, NotFoundError
from app.db.models.identity import User
from app.db.models.documents import Document, DocumentChunk, DocumentProjectAssociation
from app.db.models.outbox import OutboxEvent
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.research_execution import (
    ResearchExecutionConfig,
)
from app.db.session import set_workspace_context
from app.modules.research.schemas import (
    ResearchExecutionParametersResponse,
    ResearchJobCreate,
    ResearchListingRequest,
)
from app.core.config import settings
from app.engine.native.orchestrator.checkpoint_contracts import ResearchExecutionConfigSnapshot
from app.engine.native.planning.models import ResearchSourceMode, RetrievalBudget
from app.modules.activity import (
    ActivityActorType, ActivityCategory, ActivityEventInput, ActivityEventType,
    ActivityResourceType, append_activity_event, research_display_label, stable_activity_key,
)

logger = logging.getLogger("storm_ai.research")


def _build_native_execution_snapshot(
    *,
    workspace_id: uuid.UUID,
    project_id: uuid.UUID,
    job_id: uuid.UUID,
    topic: str,
    parameters: dict,
    source_mode: ResearchSourceMode = ResearchSourceMode.HYBRID,
) -> ResearchExecutionConfigSnapshot:
    """Capture the effective Native request controls without persisting secrets."""
    raw_perspectives = next(
        (parameters.get(key) for key in ("max_perspective_count", "max_perspectives", "perspectives")
         if parameters.get(key) is not None),
        None,
    )
    max_perspectives = 4
    if raw_perspectives is not None and type(raw_perspectives) is not bool:
        try:
            max_perspectives = max(1, min(10, int(raw_perspectives)))
        except (TypeError, ValueError):
            pass

    raw_results = next(
        (parameters.get(key) for key in ("max_search_results", "max_results")
         if parameters.get(key) is not None),
        None,
    )
    budget = RetrievalBudget()
    if raw_results is not None and type(raw_results) is not bool:
        try:
            parsed_results = int(raw_results)
            if parsed_results >= 1:
                budget = RetrievalBudget(
                    max_local_passages=max(1, min(200, parsed_results)),
                    max_web_results=max(0, min(100, parsed_results)),
                )
        except (TypeError, ValueError):
            pass

    request = {
        "max_perspectives": max_perspectives,
        "budget": budget.model_dump(mode="json"),
        "is_offline": bool(settings.STORM_MOCK_ENGINE),
        "source_mode": source_mode.value,
    }
    # Provider identity/profile values are not credentials. A later worker
    # integration must compare this snapshot with its effective runtime profile.
    provider_profile = {
        "mock_mode": bool(settings.STORM_MOCK_ENGINE),
        "openai_model": settings.OPENAI_MODEL,
        "tavily_search_depth": settings.TAVILY_SEARCH_DEPTH,
        "tavily_max_results": settings.TAVILY_MAX_RESULTS,
        "embedding_provider": settings.EMBEDDING_PROVIDER,
        "embedding_model": settings.EMBEDDING_MODEL,
    }
    return ResearchExecutionConfigSnapshot.create(
        workspace_id=workspace_id,
        project_id=project_id,
        research_job_id=job_id,
        topic=topic,
        engine_type="native",
        request=request,
        provider_profile=provider_profile,
    )


class ResearchService:
    """Service handling research job lifecycle and atomic transactional outbox events."""

    @staticmethod
    def _ensure_idempotency_payload_matches(
        existing_job: ResearchJob,
        data: ResearchJobCreate,
        workspace_id: uuid.UUID,
    ) -> ResearchJob:
        """Verify an idempotent replay matches the original job's project_id and topic."""
        existing_topic = (existing_job.topic or "").strip()
        incoming_topic = (data.topic or "").strip()
        if existing_job.project_id != data.project_id or existing_topic != incoming_topic:
            logger.warning(
                "Idempotency key conflict for job_id=%s workspace_id=%s (project_mismatch=%s, topic_mismatch=%s)",
                existing_job.id,
                workspace_id,
                existing_job.project_id != data.project_id,
                existing_topic != incoming_topic,
            )
            raise ConflictError(
                "Idempotency key already used for a different research job payload",
                error_code="IDEMPOTENCY_KEY_CONFLICT",
            )
        return existing_job

    @staticmethod
    async def _ensure_idempotency_source_mode_matches(
        session: AsyncSession,
        existing_job: ResearchJob,
        requested_mode: ResearchSourceMode,
    ) -> None:
        if existing_job.engine_type != "native":
            return
        raw = await session.scalar(select(ResearchExecutionConfig.config_json).where(
            ResearchExecutionConfig.workspace_id == existing_job.workspace_id,
            ResearchExecutionConfig.research_job_id == existing_job.id,
        ))
        request = raw.get("request") if isinstance(raw, dict) else None
        stored_mode = request.get("source_mode", ResearchSourceMode.HYBRID.value) if isinstance(request, dict) else ResearchSourceMode.HYBRID.value
        if stored_mode != requested_mode.value:
            raise ConflictError(
                "An idempotency key cannot be reused with a different research source mode.",
                error_code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
    @staticmethod
    async def create_research_job_atomic(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        user: User,
        data: ResearchJobCreate,
    ) -> ResearchJob:
        """Create a ResearchJob and an OutboxEvent atomically within a single database transaction."""
        # 1. Verify active project exists within the workspace (lock row on PG)
        p_stmt = select(Project).where(
            Project.id == data.project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        )
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            p_stmt = p_stmt.with_for_update()
        p_res = await session.execute(p_stmt)
        project = p_res.scalar_one_or_none()
        if project is None:
            raise NotFoundError(f"Project '{data.project_id}' not found in workspace")

        # 2. Check workspace-scoped idempotency if an idempotency key was supplied
        idempotency_key = data.idempotency_key
        if idempotency_key:
            existing_stmt = select(ResearchJob).where(
                ResearchJob.workspace_id == workspace_id,
                ResearchJob.idempotency_key == idempotency_key,
            )
            res = await session.execute(existing_stmt)
            existing_job = res.scalar_one_or_none()
            if existing_job is not None:
                ResearchService._ensure_idempotency_payload_matches(existing_job, data, workspace_id)
                await ResearchService._ensure_idempotency_source_mode_matches(session, existing_job, data.source_mode)
                logger.info(
                    "Idempotent research job submission returned: job_id=%s workspace_id=%s",
                    existing_job.id,
                    workspace_id,
                )
                return existing_job
        else:
            idempotency_key = uuid.uuid4().hex

        if session.bind is not None and session.bind.dialect.name == "postgresql":
            admitted = await session.scalar(
                text("SELECT public.admit_research_submission(:user_id, :per_user, :global_limit)"),
                {
                    "user_id": user.id,
                    "per_user": settings.RESEARCH_MAX_QUEUED_PER_USER,
                    "global_limit": settings.RESEARCH_MAX_QUEUED_GLOBAL,
                },
            )
            if data.idempotency_key:
                concurrent_replay = await session.scalar(
                    select(ResearchJob).where(
                        ResearchJob.workspace_id == workspace_id,
                        ResearchJob.idempotency_key == data.idempotency_key,
                    )
                )
                if concurrent_replay is not None:
                    ResearchService._ensure_idempotency_payload_matches(
                        concurrent_replay, data, workspace_id
                    )
                    await ResearchService._ensure_idempotency_source_mode_matches(
                        session, concurrent_replay, data.source_mode
                    )
                    return concurrent_replay
            if admitted is not True:
                raise ConflictError(
                    "Research queue capacity is currently full. Try again after queued work progresses.",
                    error_code="RESEARCH_CAPACITY_REACHED",
                )

        # 3. Create ResearchJob and OutboxEvent atomically in a single transaction
        if data.engine_type in ("storm", "costorm", "co_storm"):
            logger.warning(
                "Legacy research engine requested: workspace_id=%s project_id=%s engine_type=%s. "
                "Legacy execution is retired; execution will be rejected deterministically by worker.",
                workspace_id,
                data.project_id,
                data.engine_type,
            )

        # Consolidate parameters ensuring enable_native_perspective_discovery is preserved
        params = dict(data.parameters or {})
        params["source_mode"] = data.source_mode.value
        if getattr(data, "enable_native_perspective_discovery", None) is not None:
            if "enable_native_perspective_discovery" not in params:
                params["enable_native_perspective_discovery"] = data.enable_native_perspective_discovery

        job = ResearchJob(
            workspace_id=workspace_id,
            project_id=data.project_id,
            created_by_user_id=user.id,
            idempotency_key=idempotency_key,
            topic=data.topic,
            engine_type=data.engine_type,
            requires_document_corpus=(data.engine_type == "native"),
            status="queued",
        )
        session.add(job)
        try:
            await session.flush()  # Assigns job.id and checks composite unique constraint

            if job.engine_type == "native":
                config_snapshot = _build_native_execution_snapshot(
                    workspace_id=workspace_id,
                    project_id=data.project_id,
                    job_id=job.id,
                    topic=job.topic,
                    parameters=params,
                    source_mode=data.source_mode,
                )
                session.add(
                    ResearchExecutionConfig(
                        workspace_id=workspace_id,
                        research_job_id=job.id,
                        schema_version=config_snapshot.schema_version,
                        engine_type=config_snapshot.engine_type,
                        config_json=config_snapshot.model_dump(mode="json"),
                        config_sha256=config_snapshot.config_sha256,
                    )
                )
                await session.flush()

                if session.get_bind().dialect.name == "postgresql":
                    # PostgreSQL derives the full eligible corpus from this
                    # persisted, job-bound configuration in the same transaction.
                    await session.execute(
                        text("""
                            SELECT public.capture_research_execution_corpus(
                                :workspace_id, :research_job_id, :project_id
                            )
                        """),
                        {
                            "workspace_id": workspace_id,
                            "research_job_id": job.id,
                            "project_id": data.project_id,
                        },
                    )
                    if data.source_mode == ResearchSourceMode.KNOWLEDGE_BASE:
                        corpus_count = await session.scalar(text(
                            "SELECT document_count FROM public.research_execution_corpora "
                            "WHERE workspace_id = :workspace_id AND research_job_id = :job_id"
                        ), {"workspace_id": workspace_id, "job_id": job.id})
                        if not corpus_count:
                            await session.rollback()
                            raise AppException(
                                422,
                                "Knowledge Base research requires at least one eligible indexed document in the selected project.",
                                error_code="RESEARCH_SOURCE_CORPUS_UNAVAILABLE",
                            )
                else:
                    # SQLite unit fixtures do not install the protected PostgreSQL function.
                    import hashlib
                    import json
                    from app.db.models.research_execution import ResearchExecutionCorpus, ResearchExecutionCorpusDocument

                    corpus_chunks = select(DocumentChunk.id).where(
                        DocumentChunk.workspace_id == workspace_id,
                        DocumentChunk.document_id == Document.id,
                        DocumentChunk.deleted_at.is_(None),
                    )
                    if not settings.STORM_MOCK_ENGINE:
                        corpus_chunks = corpus_chunks.where(
                            DocumentChunk.embedding.is_not(None),
                            DocumentChunk.embedding_provider == settings.EMBEDDING_PROVIDER,
                            DocumentChunk.embedding_model == settings.EMBEDDING_MODEL,
                        )
                    corpus_ids = list((await session.scalars(
                        select(Document.id)
                        .join(
                            DocumentProjectAssociation,
                            (DocumentProjectAssociation.workspace_id == Document.workspace_id)
                            & (DocumentProjectAssociation.document_id == Document.id),
                        )
                        .where(
                            Document.workspace_id == workspace_id,
                            DocumentProjectAssociation.project_id == data.project_id,
                            DocumentProjectAssociation.deleted_at.is_(None),
                            Document.deleted_at.is_(None),
                            Document.parsing_status == "completed",
                            exists(corpus_chunks),
                        )
                        .order_by(Document.id)
                    )).all())
                    corpus_sha256 = hashlib.sha256(
                        json.dumps([str(doc_id) for doc_id in corpus_ids], separators=(",", ":")).encode("utf-8")
                    ).hexdigest()
                    session.add(ResearchExecutionCorpus(
                        workspace_id=workspace_id,
                        research_job_id=job.id,
                        schema_version=1,
                        document_count=len(corpus_ids),
                        corpus_sha256=corpus_sha256,
                    ))
                    session.add_all([
                        ResearchExecutionCorpusDocument(
                            workspace_id=workspace_id,
                            research_job_id=job.id,
                            document_id=doc_id,
                        )
                        for doc_id in corpus_ids
                    ])
                    if data.source_mode == ResearchSourceMode.KNOWLEDGE_BASE and not corpus_ids:
                        await session.rollback()
                        raise AppException(
                            422,
                            "Knowledge Base research requires at least one eligible indexed document in the selected project.",
                            error_code="RESEARCH_SOURCE_CORPUS_UNAVAILABLE",
                        )

            outbox_event = OutboxEvent(
                workspace_id=workspace_id,
                aggregate_type="research_jobs",
                aggregate_id=job.id,
                event_type="job.dispatch",
                payload={
                    "job_id": str(job.id),
                    "workspace_id": str(workspace_id),
                    "project_id": str(data.project_id),
                    "topic": data.topic,
                    "engine_type": data.engine_type,
                    "parameters": params,
                },
                status="pending",
            )
            session.add(outbox_event)
            await session.flush()
            job.current_dispatch_event_id = outbox_event.id

            # Re-verify active project prior to commit (serializes against concurrent project soft-delete)
            still_active = (
                await session.execute(
                    select(Project.id).where(
                        Project.id == data.project_id,
                        Project.workspace_id == workspace_id,
                        Project.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if still_active is None:
                await session.rollback()
                raise NotFoundError(f"Project '{data.project_id}' not found in workspace")

            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.RESEARCH,
                event_type=ActivityEventType.RESEARCH_SUBMITTED,
                occurred_at=job.created_at or datetime.now(timezone.utc),
                actor_type=ActivityActorType.USER,
                actor_user_id=user.id,
                resource_type=ActivityResourceType.RESEARCH_JOB,
                resource_id=job.id,
                related_project_id=job.project_id,
                resource_label=research_display_label(job.topic),
                idempotency_key=stable_activity_key("research.submitted", workspace_id, job.id),
            ))

            # Atomic commit
            await session.commit()
        except IntegrityError:
            await session.rollback()
            await set_workspace_context(session, workspace_id)

            existing_stmt = select(ResearchJob).where(
                ResearchJob.workspace_id == workspace_id,
                ResearchJob.idempotency_key == idempotency_key,
            )
            res = await session.execute(existing_stmt)
            existing_job = res.scalar_one_or_none()
            if existing_job is not None:
                ResearchService._ensure_idempotency_payload_matches(existing_job, data, workspace_id)
                await ResearchService._ensure_idempotency_source_mode_matches(session, existing_job, data.source_mode)
                logger.info(
                    "Concurrent idempotent research job submission resolved: job_id=%s workspace_id=%s",
                    existing_job.id,
                    workspace_id,
                )
                return existing_job
            raise

        await set_workspace_context(session, workspace_id)
        await session.refresh(job)
        logger.info("Created research job %s with atomic outbox event %s", job.id, outbox_event.id)
        return job

    @staticmethod
    def _extract_recoverable_execution_parameters(
        raw_config_json: object,
    ) -> ResearchExecutionParametersResponse:
        """Recover unambiguous submission-time slider values from a validated config JSON."""
        request_data = raw_config_json.get("request") if isinstance(raw_config_json, dict) else None
        if not isinstance(request_data, dict):
            return ResearchExecutionParametersResponse()

        max_search_results: Optional[int] = None
        budget_data = request_data.get("budget")
        if isinstance(budget_data, dict):
            local_passages = budget_data.get("max_local_passages")
            web_results = budget_data.get("max_web_results")
            if (
                type(local_passages) is int
                and type(web_results) is int
                and local_passages == web_results
                and 3 <= local_passages <= 30
            ):
                max_search_results = local_passages

        max_perspective_count: Optional[int] = None
        raw_perspectives = request_data.get("max_perspectives")
        if type(raw_perspectives) is int and raw_perspectives in {2, 3, 5, 6, 7, 8}:
            max_perspective_count = raw_perspectives

        return ResearchExecutionParametersResponse(
            max_search_results=max_search_results,
            max_perspective_count=max_perspective_count,
            source_mode=(
                request_data.get("source_mode")
                if request_data.get("source_mode") in {item.value for item in ResearchSourceMode}
                else None
            ),
        )

    @staticmethod
    async def get_recoverable_execution_parameters(
        session: AsyncSession,
        *,
        workspace_id: uuid.UUID,
        job: ResearchJob,
        can_manage: bool,
    ) -> Optional[ResearchExecutionParametersResponse]:
        """Return safely recoverable submission parameters for authorized edit prefill."""
        if not can_manage or job.engine_type != "native":
            return None

        from app.modules.research.checkpoint_repository import (
            CheckpointIntegrityError,
            CheckpointRepository,
        )

        try:
            stored_config = await CheckpointRepository.get_execution_config_record(
                session, workspace_id=workspace_id, research_job_id=job.id
            )
        except CheckpointIntegrityError:
            return None

        if stored_config is None:
            return None

        row, snapshot = stored_config
        if snapshot.engine_type != "native" or (snapshot.topic or "").strip() != (job.topic or "").strip():
            return None

        return ResearchService._extract_recoverable_execution_parameters(row.config_json)

    @staticmethod
    async def get_research_job(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
    ) -> ResearchJob:
        """Fetch research job scoped to the workspace."""
        stmt = select(ResearchJob).where(
            ResearchJob.id == job_id,
            ResearchJob.workspace_id == workspace_id,
        )
        res = await session.execute(stmt)
        job = res.scalar_one_or_none()
        if job is None:
            raise NotFoundError(f"Research job '{job_id}' not found in workspace")
        return job

    @staticmethod
    def _extract_recoverable_execution_parameters(
        raw_config_json: object,
    ) -> ResearchExecutionParametersResponse:
        """Recover unambiguous submission-time slider values from a validated config JSON."""
        request_data = raw_config_json.get("request") if isinstance(raw_config_json, dict) else None
        if not isinstance(request_data, dict):
            return ResearchExecutionParametersResponse()

        max_search_results: Optional[int] = None
        budget_data = request_data.get("budget")
        if isinstance(budget_data, dict):
            local_passages = budget_data.get("max_local_passages")
            web_results = budget_data.get("max_web_results")
            if (
                type(local_passages) is int
                and type(web_results) is int
                and local_passages == web_results
                and 3 <= local_passages <= 30
            ):
                max_search_results = local_passages

        max_perspective_count: Optional[int] = None
        raw_perspectives = request_data.get("max_perspectives")
        if type(raw_perspectives) is int and raw_perspectives in {2, 3, 5, 6, 7, 8}:
            max_perspective_count = raw_perspectives

        return ResearchExecutionParametersResponse(
            max_search_results=max_search_results,
            max_perspective_count=max_perspective_count,
            source_mode=(
                request_data.get("source_mode")
                if request_data.get("source_mode") in {item.value for item in ResearchSourceMode}
                else None
            ),
        )

    @staticmethod
    async def get_recoverable_execution_parameters(
        session: AsyncSession,
        *,
        workspace_id: uuid.UUID,
        job: ResearchJob,
        can_manage: bool,
    ) -> Optional[ResearchExecutionParametersResponse]:
        """Return safely recoverable submission parameters for authorized edit prefill."""
        if not can_manage or job.engine_type != "native":
            return None

        from app.modules.research.checkpoint_repository import (
            CheckpointIntegrityError,
            CheckpointRepository,
        )

        try:
            stored_config = await CheckpointRepository.get_execution_config_record(
                session, workspace_id=workspace_id, research_job_id=job.id
            )
        except CheckpointIntegrityError:
            return None

        if stored_config is None:
            return None

        row, snapshot = stored_config
        if snapshot.engine_type != "native" or (snapshot.topic or "").strip() != (job.topic or "").strip():
            return None

        return ResearchService._extract_recoverable_execution_parameters(row.config_json)

    @staticmethod
    async def list_research_jobs(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        project_id: Optional[uuid.UUID] = None,
        skip: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> List[ResearchJob]:
        """List research jobs within a workspace, optionally filtered by project and paginated."""
        stmt = select(ResearchJob).where(ResearchJob.workspace_id == workspace_id)
        if project_id is not None:
            stmt = stmt.where(ResearchJob.project_id == project_id)
        stmt = stmt.order_by(ResearchJob.created_at.desc())
        if skip is not None and skip > 0:
            stmt = stmt.offset(skip)
        if limit is not None:
            stmt = stmt.limit(limit)
        res = await session.execute(stmt)
        return list(res.scalars().all())

    @staticmethod
    def _management_engine_family(engine_type: str) -> str:
        normalized = engine_type.strip().lower().replace("-", "_")
        if normalized in {"native", "axiom", "axiom_native"}:
            return "native"
        if normalized in {"storm", "storm_wiki", "stormwiki"}:
            return "storm"
        if normalized in {"costorm", "co_storm", "collaborative_storm"}:
            return "costorm"
        return "other"

    @staticmethod
    def _management_topic_label(topic: str, max_chars: int = 160) -> str:
        normalized = re.sub(r"\s+", " ", topic).strip()
        if not normalized:
            return "Research Inquiry"
        if len(normalized) <= max_chars:
            return normalized
        cutoff = max(1, max_chars - 3)
        window = normalized[:cutoff]
        last_space = window.rfind(" ")
        bounded = window[:last_space] if last_space >= cutoff // 2 else window
        trimmed = re.sub(r"[\s,;:-]+$", "", bounded) or normalized[:cutoff]
        return f"{trimmed}..."

    @staticmethod
    async def list_research_management(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        filters: ResearchListingRequest,
    ) -> dict:
        """Return scoped aggregate counts and a lightweight, filtered management page."""
        base = [ResearchJob.workspace_id == workspace_id]
        if filters.project_id is not None:
            active_project = await session.scalar(
                select(Project.id).where(
                    Project.id == filters.project_id,
                    Project.workspace_id == workspace_id,
                    Project.deleted_at.is_(None),
                )
            )
            if active_project is None:
                raise NotFoundError("Project not found in workspace")
            base.append(ResearchJob.project_id == filters.project_id)

        active_statuses = ("queued", "dispatching", "running", "cancel_requested")
        summary_row = (await session.execute(
            select(
                func.count(ResearchJob.id),
                func.coalesce(func.sum(case((ResearchJob.status == "completed", 1), else_=0)), 0),
                func.coalesce(func.sum(case((ResearchJob.status.in_(active_statuses), 1), else_=0)), 0),
                func.coalesce(func.sum(case((ResearchJob.status.in_(("failed", "cancelled")), 1), else_=0)), 0),
            ).where(*base)
        )).one()

        project_join = and_(
            Project.id == ResearchJob.project_id,
            Project.workspace_id == workspace_id,
            Project.deleted_at.is_(None),
        )
        filters_where = list(base)
        if filters.status is not None:
            filters_where.append(ResearchJob.status == filters.status)
        if filters.engine_family is not None:
            family_aliases = {
                "native": ("native", "axiom", "axiom_native"),
                "storm": ("storm", "storm_wiki", "stormwiki"),
                "costorm": ("costorm", "co_storm", "collaborative_storm"),
            }
            filters_where.append(ResearchJob.engine_type.in_(family_aliases[filters.engine_family]))
        if filters.search:
            escaped = filters.search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            filters_where.append(or_(
                ResearchJob.topic.ilike(pattern, escape="\\"),
                Project.name.ilike(pattern, escape="\\"),
            ))

        report_available = and_(
            ResearchJob.status == "completed",
            or_(
                and_(ResearchJob.polished_article.is_not(None), ResearchJob.polished_article != ""),
                and_(ResearchJob.draft_article.is_not(None), ResearchJob.draft_article != ""),
            ),
        )
        total = await session.scalar(
            select(func.count(ResearchJob.id))
            .select_from(ResearchJob)
            .outerjoin(Project, project_join)
            .where(*filters_where)
        )

        order_by = ResearchJob.created_at.desc() if filters.sort == "newest" else ResearchJob.created_at.asc()
        rows = (await session.execute(
            select(
                ResearchJob.id,
                ResearchJob.workspace_id,
                ResearchJob.project_id,
                Project.name.label("project_name"),
                ResearchJob.topic,
                ResearchJob.status,
                ResearchJob.engine_type,
                ResearchJob.created_at,
                ResearchJob.updated_at,
                ResearchJob.completed_at,
                ResearchJob.execution_time_seconds,
                (ResearchJob.polished_article.is_not(None) & (ResearchJob.polished_article != "")).label("has_polished_report"),
                (ResearchJob.draft_article.is_not(None) & (ResearchJob.draft_article != "")).label("has_draft_report"),
                report_available.label("report_available"),
            )
            .select_from(ResearchJob)
            .outerjoin(Project, project_join)
            .where(*filters_where)
            .order_by(order_by, ResearchJob.id.asc())
            .offset(filters.skip)
            .limit(filters.limit)
        )).mappings().all()

        items = []
        for row in rows:
            engine_type = row["engine_type"]
            items.append({
                "id": row["id"],
                "workspace_id": row["workspace_id"],
                "project_id": row["project_id"],
                "project_name": row["project_name"],
                "project_available": row["project_name"] is not None,
                "topic_label": ResearchService._management_topic_label(row["topic"]),
                "status": row["status"],
                "engine_type": engine_type,
                "engine_family": ResearchService._management_engine_family(engine_type),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "completed_at": row["completed_at"],
                "execution_time_seconds": row["execution_time_seconds"],
                "report_available": bool(row["report_available"]),
                "has_polished_report": bool(row["has_polished_report"]),
                "has_draft_report": bool(row["has_draft_report"]),
            })

        total_value = int(total or 0)
        return {
            "items": items,
            "total": total_value,
            "skip": filters.skip,
            "limit": filters.limit,
            "has_more": filters.skip + len(items) < total_value,
            "summary": {
                "inquiries": int(summary_row[0]),
                "completed": int(summary_row[1]),
                "active": int(summary_row[2]),
                "failed_or_cancelled": int(summary_row[3]),
            },
        }

    @staticmethod
    async def cancel_research_job(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
    ) -> ResearchJob:
        """Request cancellation of an active or queued research job."""
        stmt = select(ResearchJob).where(
            ResearchJob.id == job_id,
            ResearchJob.workspace_id == workspace_id,
        ).with_for_update().execution_options(populate_existing=True)
        res = await session.execute(stmt)
        job = res.scalar_one_or_none()
        if job is None:
            raise NotFoundError(f"Research job '{job_id}' not found in workspace")

        if job.status in ("completed", "failed", "cancelled"):
            raise ConflictError(f"Job is already in terminal state '{job.status}'")
        if job.status not in ("queued", "dispatching", "running", "cancel_requested"):
            raise ConflictError(f"Job cannot be cancelled from state '{job.status}'")

        changed = job.status != "cancel_requested"
        occurred_at = datetime.now(timezone.utc)
        job.status = "cancel_requested"
        job.updated_at = occurred_at
        if changed:
            await append_activity_event(session, ActivityEventInput(
                workspace_id=workspace_id,
                category=ActivityCategory.RESEARCH,
                event_type=ActivityEventType.RESEARCH_CANCELLATION_REQUESTED,
                occurred_at=occurred_at,
                actor_type=ActivityActorType.USER,
                actor_user_id=actor_user_id,
                resource_type=ActivityResourceType.RESEARCH_JOB,
                resource_id=job.id,
                related_project_id=job.project_id,
                resource_label=research_display_label(job.topic),
                idempotency_key=uuid.uuid4(),
            ))
        await session.commit()
        await set_workspace_context(session, workspace_id)
        await session.refresh(job)

        # Flag in Redis for active worker loop
        from app.services.event_stream import EventStreamService, get_async_redis_client
        redis_client = get_async_redis_client()
        try:
            await EventStreamService.set_cancelled_async(redis_client, job_id)
        finally:
            await redis_client.aclose()

        logger.info("Cancellation requested for job %s (workspace=%s)", job_id, workspace_id)
        return job

    @staticmethod
    def _extract_recoverable_execution_parameters(
        raw_config_json: object,
    ) -> ResearchExecutionParametersResponse:
        """Recover unambiguous submission-time slider values from a validated config JSON."""
        request_data = raw_config_json.get("request") if isinstance(raw_config_json, dict) else None
        if not isinstance(request_data, dict):
            return ResearchExecutionParametersResponse()

        max_search_results: Optional[int] = None
        budget_data = request_data.get("budget")
        if isinstance(budget_data, dict):
            local_passages = budget_data.get("max_local_passages")
            web_results = budget_data.get("max_web_results")
            if (
                type(local_passages) is int
                and type(web_results) is int
                and local_passages == web_results
                and 3 <= local_passages <= 30
            ):
                max_search_results = local_passages

        max_perspective_count: Optional[int] = None
        raw_perspectives = request_data.get("max_perspectives")
        if type(raw_perspectives) is int and raw_perspectives in {2, 3, 5, 6, 7, 8}:
            max_perspective_count = raw_perspectives

        return ResearchExecutionParametersResponse(
            max_search_results=max_search_results,
            max_perspective_count=max_perspective_count,
            source_mode=(
                request_data.get("source_mode")
                if request_data.get("source_mode") in {item.value for item in ResearchSourceMode}
                else None
            ),
        )

    @staticmethod
    async def get_recoverable_execution_parameters(
        session: AsyncSession,
        *,
        workspace_id: uuid.UUID,
        job: ResearchJob,
        can_manage: bool,
    ) -> Optional[ResearchExecutionParametersResponse]:
        """Return safely recoverable submission parameters for authorized edit prefill."""
        if not can_manage or job.engine_type != "native":
            return None

        from app.modules.research.checkpoint_repository import (
            CheckpointIntegrityError,
            CheckpointRepository,
        )

        try:
            stored_config = await CheckpointRepository.get_execution_config_record(
                session, workspace_id=workspace_id, research_job_id=job.id
            )
        except CheckpointIntegrityError:
            return None

        if stored_config is None:
            return None

        row, snapshot = stored_config
        if snapshot.engine_type != "native" or (snapshot.topic or "").strip() != (job.topic or "").strip():
            return None

        return ResearchService._extract_recoverable_execution_parameters(row.config_json)

    @staticmethod
    async def list_job_citations(
        session: AsyncSession,
        workspace_id: uuid.UUID,
        job_id: uuid.UUID,
        skip: int = 0,
        limit: Optional[int] = None,
    ):
        """List fine-grained citations and source provenance records for a research job."""
        from app.db.models.citations import Citation

        # Verify research job belongs to workspace
        job = await ResearchService.get_research_job(session, workspace_id, job_id)

        stmt = (
            select(Citation)
            .where(
                Citation.workspace_id == workspace_id,
                Citation.research_job_id == job.id,
            )
            .order_by(Citation.citation_index.asc())
        )
        if skip > 0:
            stmt = stmt.offset(skip)
        if limit is not None:
            stmt = stmt.limit(limit)

        res = await session.execute(stmt)
        return list(res.scalars().all())
