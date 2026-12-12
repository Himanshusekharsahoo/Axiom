"""Database-side, workspace-scoped Analytics aggregation."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable, Optional
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.db.models.citations import Citation
from app.db.models.documents import Document, DocumentChunk, DocumentProjectAssociation
from app.db.models.projects import Project
from app.db.models.research import ResearchJob
from app.db.models.research_execution import ResearchExecutionAttempt, ResearchExecutionConfig
from app.modules.analytics.schemas import (
    AnalyticsRequest,
    CountBucket,
    DurationBucket,
    DurationMeasurement,
    ExecutionModeCount,
    ProjectResearchCount,
    RateMetrics,
    ResearchAnalyticsResponse,
    ReportsCitationsAnalyticsResponse,
    ReportAvailabilityDistribution,
    CitationSourceCount,
    PerformanceAnalyticsResponse,
    KnowledgeBaseAnalyticsResponse,
    BreakdownItem,
    StatusCount,
)


ACTIVE_STATUSES = ("queued", "dispatching", "running", "cancel_requested")
KNOWN_STATUSES = (*ACTIVE_STATUSES, "completed", "failed", "cancelled")
PROJECT_RESULT_LIMIT = 200
DISTRIBUTION_RESULT_LIMIT = 100
MAX_CALENDAR_BUCKETS = 120


def _status_category(status: str) -> str:
    if status == "completed":
        return "completed"
    if status in ACTIVE_STATUSES:
        return "active"
    if status == "failed":
        return "failed"
    if status == "cancelled":
        return "cancelled"
    return "unexpected"


def _rate(numerator: int, denominator: int) -> Optional[float]:
    return numerator / denominator if denominator else None


def _granularity(start: Optional[date], end: Optional[date]) -> str:
    if start is None or end is None:
        return "month"
    span = (end - start).days
    if span <= 93:
        return "day"
    if span <= 730:
        return "week"
    if span <= 3650:
        return "month"
    if span <= 36500:
        return "year"
    return "decade"


def _floor_period(value: date, granularity: str) -> date:
    if granularity == "week":
        return value - timedelta(days=value.weekday())
    if granularity == "month":
        return value.replace(day=1)
    if granularity == "year":
        return value.replace(month=1, day=1)
    if granularity == "decade":
        return value.replace(year=(value.year // 10) * 10, month=1, day=1)
    return value


def _next_period(value: date, granularity: str) -> date:
    if granularity == "week":
        return value + timedelta(days=7)
    if granularity == "month":
        return value.replace(year=value.year + (value.month == 12), month=1 if value.month == 12 else value.month + 1)
    if granularity == "year":
        return value.replace(year=value.year + 1)
    if granularity == "decade":
        return value.replace(year=value.year + 10)
    return value + timedelta(days=1)


def _local_period_date(value: Any) -> date:
    return value.date() if isinstance(value, datetime) else value


def _bucket_bounds(
    filters: AnalyticsRequest,
    tz: ZoneInfo,
    observed: Iterable[date],
) -> tuple[Optional[date], Optional[date], str]:
    observed_dates = list(observed)
    start = filters.date_from.astimezone(tz).date() if filters.date_from else (min(observed_dates) if observed_dates else None)
    if filters.date_before:
        end = (filters.date_before - timedelta(microseconds=1)).astimezone(tz).date()
    else:
        end = max(observed_dates) if observed_dates else None
    if start is not None and end is None:
        end = datetime.now(tz).date()
    if end is not None and start is None:
        start = min(observed_dates) if observed_dates else end
    granularity = _granularity(start, end)
    return start, end, granularity


def _filled_buckets(
    grouped: Iterable[tuple[Any, Any]],
    filters: AnalyticsRequest,
    tz: ZoneInfo,
    *,
    value_name: str,
) -> tuple[str, list[dict[str, Any]]]:
    rows = [(_local_period_date(period), value) for period, value in grouped]
    start, end, granularity = _bucket_bounds(filters, tz, (period for period, _ in rows))
    if start is None or end is None or start > end:
        return granularity, []
    counts: dict[date, int] = {}
    for period, value in rows:
        key = _floor_period(period, granularity)
        counts[key] = counts.get(key, 0) + int(value)
    current = _floor_period(start, granularity)
    last = _floor_period(end, granularity)
    periods: list[date] = []
    while current <= last and len(periods) < MAX_CALENDAR_BUCKETS:
        periods.append(current)
        current = _next_period(current, granularity)
    return granularity, [
        {"period_start": item.isoformat(), value_name: counts.get(item, 0)}
        for item in periods
    ]


def _where_date(column: Any, filters: AnalyticsRequest) -> list[Any]:
    clauses: list[Any] = []
    if filters.date_from is not None:
        clauses.append(column >= filters.date_from)
    if filters.date_before is not None:
        clauses.append(column < filters.date_before)
    return clauses


async def _project_scope(
    session: AsyncSession,
    workspace_id: UUID,
    project_id: Optional[UUID],
    *,
    require_active: bool = False,
) -> tuple[Optional[str], Optional[bool]]:
    if project_id is None:
        return None, None
    row = (await session.execute(
        select(Project.name, Project.deleted_at)
        .where(Project.id == project_id, Project.workspace_id == workspace_id)
    )).one_or_none()
    if row is None or (require_active and row.deleted_at is not None):
        raise NotFoundError("Project not found in workspace")
    return row.name, row.deleted_at is not None


def _research_scope(workspace_id: UUID, filters: AnalyticsRequest) -> list[Any]:
    clauses: list[Any] = [ResearchJob.workspace_id == workspace_id]
    if filters.project_id is not None:
        clauses.append(ResearchJob.project_id == filters.project_id)
    return clauses


def _duration_aggregate(duration: Any, valid: Any, prefix: str) -> tuple[Any, ...]:
    return (
        func.count().label(f"{prefix}_eligible"),
        func.count(case((valid, 1))).label(f"{prefix}_measured"),
        func.count(case((~valid, 1))).label(f"{prefix}_missing"),
        func.avg(case((valid, duration), else_=None)).label(f"{prefix}_average"),
        func.min(case((valid, duration), else_=None)).label(f"{prefix}_minimum"),
        func.max(case((valid, duration), else_=None)).label(f"{prefix}_maximum"),
    )


async def _aggregate_duration(
    session: AsyncSession,
    from_clause: Any,
    base: list[Any],
    mode_expr: Any,
    selected_mode: str,
    duration: Any,
    valid: Any,
    prefix: str,
) -> dict[str, Any]:
    """Aggregate one independent duration family without mixing its measurements."""
    groups = (await session.execute(
        select(mode_expr, *_duration_aggregate(duration, valid, prefix))
        .select_from(from_clause).where(*base).group_by(mode_expr).order_by(mode_expr)
    )).all()
    selected = [row for row in groups if selected_mode == "all" or row.execution_mode == selected_mode]
    eligible = sum(int(getattr(row, f"{prefix}_eligible")) for row in selected)
    measured = sum(int(getattr(row, f"{prefix}_measured")) for row in selected)
    missing = eligible - measured
    average = (
        sum(
            float(getattr(row, f"{prefix}_average")) * int(getattr(row, f"{prefix}_measured"))
            for row in selected
            if getattr(row, f"{prefix}_average") is not None
        ) / measured
        if measured else None
    )
    minimum = min(
        (float(getattr(row, f"{prefix}_minimum")) for row in selected if getattr(row, f"{prefix}_minimum") is not None),
        default=None,
    )
    maximum = max(
        (float(getattr(row, f"{prefix}_maximum")) for row in selected if getattr(row, f"{prefix}_maximum") is not None),
        default=None,
    )
    median_value = case((valid, duration), else_=None)
    median_stmt = select(func.percentile_cont(0.5).within_group(median_value)).select_from(from_clause).where(*base)
    if selected_mode != "all":
        median_stmt = median_stmt.where(mode_expr == selected_mode)
    median = (await session.execute(median_stmt)).scalar_one_or_none()
    return {
        "eligible": eligible,
        "measured": measured,
        "missing": missing,
        "average": average,
        "median": float(median) if median is not None else None,
        "minimum": minimum,
        "maximum": maximum,
    }


async def _duration_trend(
    session: AsyncSession,
    from_clause: Any,
    base: list[Any],
    mode_expr: Any,
    selected_mode: str,
    duration: Any,
    valid: Any,
    filters: AnalyticsRequest,
) -> tuple[str, list[DurationBucket]]:
    """Build one duration trend; eligible job days remain present with null metric values."""
    period_expr = func.date_trunc("day", func.timezone(filters.timezone, ResearchJob.completed_at)).label("period")
    stmt = (
        select(
            period_expr,
            func.avg(case((valid, duration), else_=None)).label("average"),
            func.count(case((valid, 1))).label("measured"),
        )
        .select_from(from_clause).where(*base)
        .group_by("period").order_by("period")
    )
    if selected_mode != "all":
        stmt = stmt.where(mode_expr == selected_mode)
    rows = (await session.execute(stmt)).all()
    tz = ZoneInfo(filters.timezone)
    daily = {
        _local_period_date(row.period): (float(row.average) if row.average is not None else None, int(row.measured))
        for row in rows
    }
    start, end, granularity = _bucket_bounds(filters, tz, daily.keys())
    weighted: dict[date, float] = {}
    samples: dict[date, int] = {}
    for day, (average, sample) in daily.items():
        bucket = _floor_period(day, granularity)
        samples[bucket] = samples.get(bucket, 0) + sample
        if average is not None:
            weighted[bucket] = weighted.get(bucket, 0.0) + average * sample
    buckets: list[DurationBucket] = []
    if start is not None and end is not None and start <= end:
        current, last = _floor_period(start, granularity), _floor_period(end, granularity)
        while current <= last and len(buckets) < MAX_CALENDAR_BUCKETS:
            sample = samples.get(current, 0)
            average = weighted[current] / sample if sample and current in weighted else None
            buckets.append(DurationBucket(
                period_start=current.isoformat(), average_seconds=average, measured_jobs=sample
            ))
            current = _next_period(current, granularity)
    return granularity, buckets


async def _duration_mode_counts(
    session: AsyncSession,
    from_clause: Any,
    base: list[Any],
    mode_expr: Any,
    duration: Any,
    valid: Any,
) -> dict[str, int]:
    rows = (await session.execute(
        select(
            mode_expr,
            func.count(case((valid, 1))).label("measured"),
        ).select_from(from_clause).where(*base).group_by(mode_expr)
    )).all()
    return {row.execution_mode: int(row.measured) for row in rows}


def _duration_measurement(
    stats: dict[str, Any], granularity: str, trend: list[DurationBucket]
) -> DurationMeasurement:
    return DurationMeasurement(
        measured_jobs=stats["measured"],
        missing_or_invalid_measurements=stats["missing"],
        measurement_coverage=_rate(stats["measured"], stats["eligible"]),
        average_seconds=stats["average"], median_seconds=stats["median"],
        minimum_seconds=stats["minimum"], maximum_seconds=stats["maximum"],
        trend_granularity=granularity, trend=trend,
    )


class AnalyticsService:
    """Read-only tab-specific aggregates; caller owns session and workspace RLS context."""

    @staticmethod
    async def summarize(
        session: AsyncSession,
        workspace_id: UUID,
        filters: AnalyticsRequest,
    ):
        if filters.tab == "research":
            return await AnalyticsService.research(session, workspace_id, filters)
        if filters.tab == "performance":
            return await AnalyticsService.performance(session, workspace_id, filters)
        if filters.tab == "knowledge_base":
            return await AnalyticsService.knowledge_base(session, workspace_id, filters)
        return await AnalyticsService.reports_citations(session, workspace_id, filters)

    @staticmethod
    async def research(session: AsyncSession, workspace_id: UUID, filters: AnalyticsRequest):
        project_name, project_deleted = await _project_scope(session, workspace_id, filters.project_id)
        base = _research_scope(workspace_id, filters)
        submission_scope = [*base, *_where_date(ResearchJob.created_at, filters)]
        status_rows = (await session.execute(
            select(ResearchJob.status, func.count(ResearchJob.id))
            .where(*submission_scope).group_by(ResearchJob.status).order_by(ResearchJob.status)
            .limit(DISTRIBUTION_RESULT_LIMIT + 1)
        )).all()
        count_row = (await session.execute(
            select(
                func.count(ResearchJob.id),
                func.count(case((ResearchJob.status == "completed", 1))),
                func.count(case((ResearchJob.status == "failed", 1))),
                func.count(case((ResearchJob.status == "cancelled", 1))),
                func.count(case((ResearchJob.status.in_(ACTIVE_STATUSES), 1))),
                func.count(case((~ResearchJob.status.in_(KNOWN_STATUSES), 1))),
            ).where(*submission_scope)
        )).one()
        total, completed, failed, cancelled, active, unexpected_count = map(int, count_row)
        terminal = completed + failed + cancelled
        distribution = [
            StatusCount(status=status, category=_status_category(status), count=count)
            for status, count in status_rows[:DISTRIBUTION_RESULT_LIMIT]
        ]
        unexpected = [item for item in distribution if item.category == "unexpected"]

        tz = ZoneInfo(filters.timezone)
        created_group = func.date_trunc("day", func.timezone(filters.timezone, ResearchJob.created_at))
        submit_rows = (await session.execute(
            select(created_group.label("period"), func.count(ResearchJob.id))
            .where(*submission_scope).group_by("period").order_by("period")
        )).all()
        submission_granularity, submission_buckets = _filled_buckets(
            submit_rows, filters, tz, value_name="count"
        )

        completion_scope = [
            *base,
            ResearchJob.status == "completed",
            ResearchJob.completed_at.is_not(None),
            *_where_date(ResearchJob.completed_at, filters),
        ]
        completion_group = func.date_trunc("day", func.timezone(filters.timezone, ResearchJob.completed_at))
        completion_rows = (await session.execute(
            select(completion_group.label("period"), func.count(ResearchJob.id))
            .where(*completion_scope).group_by("period").order_by("period")
        )).all()
        completion_granularity, completion_buckets = _filled_buckets(
            completion_rows, filters, tz, value_name="count"
        )
        missing_completion = await session.scalar(select(func.count(ResearchJob.id)).where(
            *base, ResearchJob.status == "completed", ResearchJob.completed_at.is_(None)
        ))

        project_rows = (await session.execute(
            select(
                ResearchJob.project_id,
                Project.name,
                Project.deleted_at,
                func.count(ResearchJob.id).label("count"),
            )
            .select_from(ResearchJob)
            .outerjoin(Project, and_(
                Project.id == ResearchJob.project_id,
                Project.workspace_id == workspace_id,
            ))
            .where(*submission_scope)
            .group_by(ResearchJob.project_id, Project.name, Project.deleted_at)
            .order_by(func.count(ResearchJob.id).desc(), ResearchJob.project_id.asc())
            .limit(PROJECT_RESULT_LIMIT + 1)
        )).all()
        project_total = await session.scalar(
            select(func.count()).select_from(
                select(ResearchJob.project_id).where(*submission_scope).group_by(ResearchJob.project_id).subquery()
            )
        )
        truncated = len(project_rows) > PROJECT_RESULT_LIMIT
        shown_rows = project_rows[:PROJECT_RESULT_LIMIT]
        shown_count = sum(int(row.count) for row in shown_rows)

        return ResearchAnalyticsResponse(
            tab="research", generated_at=datetime.now(timezone.utc),
            date_from=filters.date_from, date_before=filters.date_before,
            timezone=filters.timezone, project_id=filters.project_id,
            project_name=project_name, cohort="Research KPI and status counts use created_at in [date_from, date_before). Completion trend uses completed_at in the same range.",
            sample_counts={"submission_cohort": total, "terminal": terminal, "completion_trend": sum(int(row[1]) for row in completion_rows)},
            missing_data={"completed_jobs_missing_completion_timestamp": int(missing_completion or 0)},
            unsupported_metrics=[
                "true_queue_wait", "stage_execution_time", "provider_latency",
                "research_quality_aggregate", "token_usage", "monetary_cost",
            ],
            limitations=[
                "Completion timestamps missing from jobs cannot be assigned to a date bucket; the missing count is across the full workspace/project scope, independent of date filters.",
                "Project results are capped at 200 and ordered by count then project UUID; omitted counts are reported.",
                "Separate aggregate statements use the session's current isolation level; concurrent writes can cause small cross-metric differences.",
            ],
            total_inquiries=total, completed=completed, failed=failed, cancelled=cancelled,
            active=active, terminal=terminal, unexpected_status_count=unexpected_count,
            unexpected_statuses=unexpected,
            status_distribution_truncated=len(status_rows) > DISTRIBUTION_RESULT_LIMIT,
            rates=RateMetrics(
                completion=_rate(completed, terminal), failure=_rate(failed, terminal),
                cancellation=_rate(cancelled, terminal), denominator=terminal,
            ),
            status_distribution=distribution,
            submission_granularity=submission_granularity, submission_trend=submission_buckets,
            completion_granularity=completion_granularity, completion_trend=completion_buckets,
            completion_timestamp_missing=int(missing_completion or 0),
            projects=[ProjectResearchCount(
                project_id=row.project_id, project_name=row.name,
                project_deleted=(row.deleted_at is not None) if row.name is not None else None,
                project_unavailable=row.name is None, count=int(row.count),
            ) for row in shown_rows],
            projects_truncated=truncated, project_count_total=int(project_total or 0),
            research_inquiries_in_omitted_projects=max(0, total - shown_count),
        )

    @staticmethod
    async def performance(session: AsyncSession, workspace_id: UUID, filters: AnalyticsRequest):
        project_name, _ = await _project_scope(session, workspace_id, filters.project_id)
        base = [
            *_research_scope(workspace_id, filters),
            ResearchJob.status == "completed",
            ResearchJob.completed_at.is_not(None),
            *_where_date(ResearchJob.completed_at, filters),
        ]
        mode_value = ResearchExecutionConfig.config_json["provider_profile"]["mock_mode"].as_string()
        mode_expr = case(
            (ResearchExecutionConfig.id.is_(None), "unknown"),
            (mode_value == "true", "mock"),
            (mode_value == "false", "real"),
            else_="unknown",
        ).label("execution_mode")
        config_join = ResearchJob.__table__.outerjoin(
            ResearchExecutionConfig.__table__, and_(
                ResearchExecutionConfig.workspace_id == ResearchJob.workspace_id,
                ResearchExecutionConfig.research_job_id == ResearchJob.id,
            )
        )
        selected_mode = filters.execution_mode or "all"

        # The denominator is one shared completed-job cohort. The two metrics below
        # have independent validity predicates and never substitute for one another.
        cohort_stmt = select(mode_expr, func.count(ResearchJob.id).label("eligible")).select_from(
            config_join
        ).where(*base).group_by(mode_expr).order_by(mode_expr)
        mode_groups = (await session.execute(cohort_stmt)).all()
        included_groups = [
            row for row in mode_groups
            if selected_mode == "all" or row.execution_mode == selected_mode
        ]
        eligible = sum(int(row.eligible) for row in included_groups)

        end_to_end = ResearchJob.execution_time_seconds
        valid_end_to_end = and_(end_to_end.is_not(None), end_to_end >= 0)
        end_stats = await _aggregate_duration(
            session, config_join, base, mode_expr, selected_mode,
            end_to_end, valid_end_to_end, "e2e",
        )
        end_granularity, end_trend = await _duration_trend(
            session, config_join, base, mode_expr, selected_mode,
            end_to_end, valid_end_to_end, filters,
        )

        attempt_join = and_(
            ResearchExecutionAttempt.workspace_id == ResearchJob.workspace_id,
            ResearchExecutionAttempt.research_job_id == ResearchJob.id,
            ResearchExecutionAttempt.fence_generation == ResearchJob.attempt_count,
            ResearchExecutionAttempt.state == "completed",
        )
        from_clause = ResearchJob.__table__.outerjoin(
            ResearchExecutionAttempt.__table__, attempt_join
        ).outerjoin(
            ResearchExecutionConfig.__table__, and_(
                ResearchExecutionConfig.workspace_id == ResearchJob.workspace_id,
                ResearchExecutionConfig.research_job_id == ResearchJob.id,
            )
        )
        final_duration = func.extract(
            "epoch", ResearchExecutionAttempt.ended_at - ResearchExecutionAttempt.started_at
        )
        valid_final_duration = and_(
            ResearchExecutionAttempt.id.is_not(None),
            ResearchExecutionAttempt.started_at.is_not(None),
            ResearchExecutionAttempt.ended_at.is_not(None),
            func.isfinite(ResearchExecutionAttempt.started_at),
            func.isfinite(ResearchExecutionAttempt.ended_at),
            final_duration >= 0,
        )
        final_stats = await _aggregate_duration(
            session, from_clause, base, mode_expr, selected_mode,
            final_duration, valid_final_duration, "final",
        )
        final_granularity, final_trend = await _duration_trend(
            session, from_clause, base, mode_expr, selected_mode,
            final_duration, valid_final_duration, filters,
        )

        end_mode_measured = await _duration_mode_counts(
            session, config_join, base, mode_expr, end_to_end, valid_end_to_end
        )
        final_mode_measured = await _duration_mode_counts(
            session, from_clause, base, mode_expr, final_duration, valid_final_duration
        )
        mode_counts: dict[str, int] = {row.execution_mode: int(row.eligible) for row in mode_groups}
        distribution = [
            ExecutionModeCount(
                mode=key,
                eligible_jobs=mode_counts[key],
                end_to_end_measured_jobs=end_mode_measured.get(key, 0),
                final_attempt_measured_jobs=final_mode_measured.get(key, 0),
            ) for key in ("mock", "real", "unknown") if key in mode_counts
        ]

        missing_completion_stmt = select(func.count(ResearchJob.id)).select_from(config_join).where(
                *_research_scope(workspace_id, filters),
                ResearchJob.status == "completed", ResearchJob.completed_at.is_(None),
            )
        if selected_mode != "all":
            missing_completion_stmt = missing_completion_stmt.where(mode_expr == selected_mode)
        missing_completion = (await session.execute(missing_completion_stmt)).scalar_one()
        return PerformanceAnalyticsResponse(
            tab="performance", generated_at=datetime.now(timezone.utc),
            date_from=filters.date_from, date_before=filters.date_before,
            timezone=filters.timezone, project_id=filters.project_id,
            project_name=project_name,
            cohort="Both measurement families use completed jobs with completed_at in [date_from, date_before); the completion-date-missing count is reported separately because those jobs cannot be assigned to this interval.",
            sample_counts={
                "eligible_completed_jobs": eligible,
                "end_to_end_measured_jobs": end_stats["measured"],
                "final_attempt_measured_jobs": final_stats["measured"],
            },
            missing_data={
                "completed_jobs_missing_completion_timestamp": int(missing_completion or 0),
                "end_to_end_missing_or_invalid": end_stats["missing"],
                "final_attempt_missing_or_invalid": final_stats["missing"],
            },
            unsupported_metrics=[
                "true_queue_wait", "stage_execution_time", "provider_response_latency",
                "provider_cost", "cross-version benchmark normalization",
            ],
            limitations=[
                "Mode is read from the submission-time execution config provider_profile.mock_mode; absent or malformed historical configuration is unknown.",
                "End-to-end completion time uses the persisted ResearchJob.execution_time_seconds field, which spans job creation to completion and may include dispatch, queue, retries, and other intervening delays; it is not pure execution, queue, or provider latency.",
                "Final-attempt execution time uses only the matching completed attempt interval (started_at to ended_at, fence_generation = job.attempt_count). It is not cumulative across prior attempts and does not fall back to the end-to-end field.",
                "Historical jobs without a valid persisted end-to-end value or matching durable final attempt remain unmeasured for that metric; the measurement families have independent coverage.",
                "ResearchExecutionAttempt does not persist a pipeline release identifier; final-attempt durations are not a cross-version benchmark.",
                "Separate aggregate statements use the session's current isolation level; concurrent writes can cause small cross-metric differences.",
            ],
            execution_mode_filter=selected_mode, eligible_completed_jobs=eligible,
            end_to_end_completion_time=_duration_measurement(end_stats, end_granularity, end_trend),
            final_attempt_execution_time=_duration_measurement(final_stats, final_granularity, final_trend),
            execution_mode_distribution=distribution,
        )

    @staticmethod
    async def knowledge_base(session: AsyncSession, workspace_id: UUID, filters: AnalyticsRequest):
        project_name, project_deleted = await _project_scope(
            session, workspace_id, filters.project_id, require_active=True
        )
        document_scope: list[Any] = [Document.workspace_id == workspace_id, Document.deleted_at.is_(None)]
        project_membership = None
        if filters.project_id is not None:
            project_membership = select(1).where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.document_id == Document.id,
                DocumentProjectAssociation.project_id == filters.project_id,
                DocumentProjectAssociation.deleted_at.is_(None),
            ).exists()
            document_scope.append(project_membership)
        status_rows = (await session.execute(
            select(Document.parsing_status, func.count(Document.id))
            .where(*document_scope).group_by(Document.parsing_status).order_by(Document.parsing_status)
            .limit(DISTRIBUTION_RESULT_LIMIT + 1)
        )).all()
        known_status = {"completed", "pending", "processing", "failed"}
        status_totals = (await session.execute(
            select(
                func.count(Document.id),
                func.count(case((Document.parsing_status == "completed", 1))),
                func.count(case((Document.parsing_status == "pending", 1))),
                func.count(case((Document.parsing_status == "processing", 1))),
                func.count(case((Document.parsing_status == "failed", 1))),
                func.count(case((~Document.parsing_status.in_(tuple(known_status)), 1))),
            ).where(*document_scope)
        )).one()
        total, indexed, pending, processing, failed_documents, unexpected = map(int, status_totals)
        format_rows = (await session.execute(
            select(Document.file_type, func.count(Document.id))
            .where(*document_scope).group_by(Document.file_type)
            .order_by(func.count(Document.id).desc(), Document.file_type.asc())
            .limit(DISTRIBUTION_RESULT_LIMIT + 1)
        )).all()
        formats_truncated = len(format_rows) > DISTRIBUTION_RESULT_LIMIT

        file_row = (await session.execute(
            select(
                func.coalesce(func.sum(Document.file_size_bytes), 0),
                func.count(case((Document.file_size_bytes.is_not(None), 1))),
                func.count(case((Document.file_size_bytes.is_(None), 1))),
            ).where(*document_scope)
        )).one()

        active_project = Project.deleted_at.is_(None)
        associations_from = DocumentProjectAssociation.__table__.join(
            Project.__table__, and_(
                Project.id == DocumentProjectAssociation.project_id,
                Project.workspace_id == workspace_id,
                active_project,
            )
        ).join(
            Document.__table__, and_(
                Document.id == DocumentProjectAssociation.document_id,
                Document.workspace_id == workspace_id,
                Document.deleted_at.is_(None),
            )
        )
        association_filter: list[Any] = [
            DocumentProjectAssociation.workspace_id == workspace_id,
            DocumentProjectAssociation.deleted_at.is_(None),
        ]
        if filters.project_id is not None:
            association_filter.append(DocumentProjectAssociation.project_id == filters.project_id)
        association_count = await session.scalar(
            select(func.count()).select_from(associations_from).where(*association_filter)
        )

        associated_count = (
            select(
                DocumentProjectAssociation.document_id.label("document_id"),
                func.count(func.distinct(DocumentProjectAssociation.project_id)).label("project_count"),
            )
            .select_from(associations_from)
            .where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.deleted_at.is_(None),
            )
            .group_by(DocumentProjectAssociation.document_id)
        ).subquery()
        if filters.project_id is not None:
            selected_documents = select(DocumentProjectAssociation.document_id).where(
                DocumentProjectAssociation.workspace_id == workspace_id,
                DocumentProjectAssociation.project_id == filters.project_id,
                DocumentProjectAssociation.deleted_at.is_(None),
            )
            associated_count_query = select(func.count()).select_from(associated_count).where(
                associated_count.c.project_count > 1,
                associated_count.c.document_id.in_(selected_documents),
            )
        else:
            associated_count_query = select(func.count()).select_from(associated_count).where(
                associated_count.c.project_count > 1
            )
        shared_documents = await session.scalar(associated_count_query)

        chunk_query = select(func.count(DocumentChunk.id)).select_from(DocumentChunk).join(
            Document,
            and_(Document.id == DocumentChunk.document_id, Document.workspace_id == DocumentChunk.workspace_id),
        ).where(
            DocumentChunk.workspace_id == workspace_id,
            DocumentChunk.deleted_at.is_(None),
            Document.deleted_at.is_(None),
        )
        if project_membership is not None:
            chunk_query = chunk_query.where(project_membership)
        chunk_count = await session.scalar(chunk_query)

        status_items = [BreakdownItem(key=str(key), count=int(count)) for key, count in status_rows[:DISTRIBUTION_RESULT_LIMIT]]
        formats = [BreakdownItem(key=str(key), count=int(count)) for key, count in format_rows[:DISTRIBUTION_RESULT_LIMIT]]
        return KnowledgeBaseAnalyticsResponse(
            tab="knowledge_base", generated_at=datetime.now(timezone.utc),
            date_from=None, date_before=None, timezone=filters.timezone,
            project_id=filters.project_id, project_name=project_name,
            cohort="Current non-deleted workspace documents; selected project uses current non-deleted association membership. Inventory ignores date boundaries.",
            sample_counts={"documents": total, "chunks": int(chunk_count or 0)},
            missing_data={"documents_missing_file_size": int(file_row[2])},
            unsupported_metrics=[
                "physical_storage_usage", "historical_inventory_at_date", "retrieved_evidence_usage",
                "citation_usage", "historical_upload_trends",
            ],
            limitations=[
                "Recorded source-file bytes are not physical storage usage and exclude storage overhead.",
                "Chunks count non-deleted persisted chunk rows for the selected current document inventory; chunk count is not retrieval or citation usage.",
                "Shared documents means documents associated with more than one currently active project; for a selected project, reuse is measured across all active workspace projects.",
                "Status and format distributions are capped at 100 entries; status vocabulary is expected to be small. Separate queries may observe concurrent changes.",
            ],
            total_documents=total,
            indexed_documents=indexed,
            pending_documents=pending,
            processing_documents=processing,
            failed_documents=failed_documents,
            unexpected_status_count=unexpected,
            status_distribution=status_items,
            status_distribution_truncated=len(status_rows) > DISTRIBUTION_RESULT_LIMIT,
            format_distribution=formats, format_distribution_truncated=formats_truncated,
            total_persisted_chunks=int(chunk_count or 0),
            total_recorded_source_file_bytes=int(file_row[0] or 0),
            documents_with_known_file_size=int(file_row[1]),
            documents_with_missing_file_size=int(file_row[2]),
            current_project_associations=int(association_count or 0),
            documents_associated_with_multiple_projects=int(shared_documents or 0),
            shared_document_scope="Across eligible active workspace projects" if filters.project_id else "All eligible active workspace projects",
        )

    @staticmethod
    async def reports_citations(session: AsyncSession, workspace_id: UUID, filters: AnalyticsRequest):
        project_name, _ = await _project_scope(session, workspace_id, filters.project_id)
        base = [
            *_research_scope(workspace_id, filters),
            ResearchJob.status == "completed",
        ]
        completed_with_time = [*base, ResearchJob.completed_at.is_not(None), *_where_date(ResearchJob.completed_at, filters)]
        report_available = or_(
            and_(ResearchJob.draft_article.is_not(None), ResearchJob.draft_article != ""),
            and_(ResearchJob.polished_article.is_not(None), ResearchJob.polished_article != ""),
        )
        draft = and_(ResearchJob.draft_article.is_not(None), ResearchJob.draft_article != "")
        polished = and_(ResearchJob.polished_article.is_not(None), ResearchJob.polished_article != "")
        report_row = (await session.execute(
            select(
                func.count(ResearchJob.id),
                func.count(case((and_(draft, ~polished), 1))),
                func.count(case((and_(polished, ~draft), 1))),
                func.count(case((and_(draft, polished), 1))),
                func.count(case((~report_available, 1))),
                func.count(case((report_available, 1))),
            ).where(*completed_with_time)
        )).one()
        eligible = int(report_row[0])
        missing_completion = await session.scalar(select(func.count(ResearchJob.id)).where(
            *base, ResearchJob.completed_at.is_(None)
        ))
        citation_scope = [
            Citation.workspace_id == workspace_id,
            ResearchJob.workspace_id == workspace_id,
            ResearchJob.status == "completed",
            ResearchJob.completed_at.is_not(None),
            *_where_date(ResearchJob.completed_at, filters),
        ]
        if filters.project_id is not None:
            citation_scope.append(ResearchJob.project_id == filters.project_id)
        citation_rows = (await session.execute(
            select(
                Citation.source_type,
                func.count(Citation.id),
            )
            .select_from(Citation)
            .join(ResearchJob, and_(
                ResearchJob.workspace_id == Citation.workspace_id,
                ResearchJob.id == Citation.research_job_id,
            ))
            .where(*citation_scope)
            .group_by(Citation.source_type)
            .order_by(func.count(Citation.id).desc(), Citation.source_type.asc())
            .limit(DISTRIBUTION_RESULT_LIMIT + 1)
        )).all()
        citation_totals = (await session.execute(
            select(
                func.count(Citation.id),
                func.count(case((Citation.source_type == "local_document", 1))),
                func.count(case((Citation.source_type == "web", 1))),
                func.count(case((~Citation.source_type.in_(("local_document", "web")), 1))),
                func.count(func.distinct(case((Citation.source_type == "local_document", Citation.document_id), else_=None))),
                func.count(func.distinct(ResearchJob.id)),
            ).select_from(Citation).join(ResearchJob, and_(
                ResearchJob.workspace_id == Citation.workspace_id,
                ResearchJob.id == Citation.research_job_id,
            )).where(*citation_scope)
        )).one()
        citation_total, local_count, web_count, other_count, unique_local_documents, jobs_with_citations = map(int, citation_totals)
        return ReportsCitationsAnalyticsResponse(
            tab="reports_citations", generated_at=datetime.now(timezone.utc),
            date_from=filters.date_from, date_before=filters.date_before,
            timezone=filters.timezone, project_id=filters.project_id,
            project_name=project_name,
            cohort="Completed jobs with completed_at in [date_from, date_before); report and citation metrics use that same completion cohort.",
            sample_counts={"eligible_completed_jobs": eligible, "jobs_with_citations": jobs_with_citations},
            missing_data={"completed_jobs_missing_completion_timestamp": int(missing_completion or 0)},
            unsupported_metrics=[
                "canonical_source_diversity", "report_downloadability", "report_file_integrity",
                "historical_sources_without_persisted_citations",
            ],
            limitations=[
                "All-time and date-filtered cohorts exclude completed jobs with no completed_at; their count is reported for the entire workspace/project scope, independent of date filters.",
                "Report availability reflects persisted non-empty draft/polished fields, not artifact downloadability or file integrity.",
                "A missing citation row does not prove that a historical job never used a source. Citation joins are scoped by workspace and job.",
                "Source-type groups are capped at 100 and separately aggregated citation counts are not derived from report text.",
            ],
            eligible_completed_jobs=eligible,
            completed_jobs_missing_completion_timestamp=int(missing_completion or 0),
            jobs_with_report=int(report_row[5]), jobs_without_report=int(report_row[4]),
            report_availability_rate=_rate(int(report_row[5]), eligible),
            report_distribution=ReportAvailabilityDistribution(
                draft_only=int(report_row[1]), polished_only=int(report_row[2]),
                both=int(report_row[3]), neither=int(report_row[4]),
            ),
            total_citations=citation_total, local_document_citations=local_count,
            web_citations=web_count, other_or_unknown_citations=other_count,
            citation_source_distribution=[CitationSourceCount(source_type=str(row[0]), count=int(row[1])) for row in citation_rows[:DISTRIBUTION_RESULT_LIMIT]],
            citation_source_distribution_truncated=len(citation_rows) > DISTRIBUTION_RESULT_LIMIT,
            average_citations_per_completed_job=_rate(citation_total, eligible),
            unique_cited_local_documents=int(unique_local_documents or 0),
        )
