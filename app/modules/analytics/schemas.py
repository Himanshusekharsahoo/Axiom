"""Validated request and response contracts for workspace Analytics."""

from datetime import datetime, timezone
from typing import Annotated, Literal, Optional, Union
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


AnalyticsTab = Literal["research", "performance", "knowledge_base", "reports_citations"]
ExecutionMode = Literal["all", "mock", "real", "unknown"]


class AnalyticsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tab: AnalyticsTab
    project_id: Optional[UUID] = None
    date_from: Optional[datetime] = None
    date_before: Optional[datetime] = None
    timezone: str = "UTC"
    execution_mode: Optional[ExecutionMode] = None

    @field_validator("date_from", "date_before")
    @classmethod
    def normalize_aware_boundaries(cls, value: Optional[datetime]) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Date boundaries must include a timezone")
        return value.astimezone(timezone.utc)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
            raise ValueError("timezone must be a valid IANA timezone") from exc
        return value

    @model_validator(mode="after")
    def validate_filter_compatibility(self) -> "AnalyticsRequest":
        if self.date_from is not None and self.date_before is not None:
            if self.date_from >= self.date_before:
                raise ValueError("date_before must be later than date_from")
        if self.tab == "knowledge_base" and (self.date_from is not None or self.date_before is not None):
            raise ValueError("Knowledge Base analytics are a current inventory and do not accept date filters")
        if self.execution_mode is not None and self.tab != "performance":
            raise ValueError("execution_mode is supported only for the performance tab")
        return self


class AnalyticsResponseBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tab: AnalyticsTab
    generated_at: datetime
    date_from: Optional[datetime]
    date_before: Optional[datetime]
    timezone: str
    project_id: Optional[UUID]
    project_name: Optional[str]
    cohort: str
    sample_counts: dict[str, int] = Field(default_factory=dict)
    missing_data: dict[str, int] = Field(default_factory=dict)
    unsupported_metrics: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class RateMetrics(BaseModel):
    completion: Optional[float]
    failure: Optional[float]
    cancellation: Optional[float]
    denominator: int
    unit: Literal["fraction"] = "fraction"


class StatusCount(BaseModel):
    status: str
    category: Literal["completed", "active", "failed", "cancelled", "unexpected"]
    count: int


class CountBucket(BaseModel):
    period_start: str
    count: int


class DurationBucket(BaseModel):
    period_start: str
    average_seconds: Optional[float]
    measured_jobs: int


class DurationMeasurement(BaseModel):
    measured_jobs: int
    missing_or_invalid_measurements: int
    measurement_coverage: Optional[float]
    average_seconds: Optional[float]
    median_seconds: Optional[float]
    minimum_seconds: Optional[float]
    maximum_seconds: Optional[float]
    trend_granularity: Literal["day", "week", "month", "year", "decade"]
    trend: list[DurationBucket]


class ProjectResearchCount(BaseModel):
    project_id: UUID
    project_name: Optional[str]
    project_deleted: Optional[bool]
    project_unavailable: bool
    count: int


class ResearchAnalyticsResponse(AnalyticsResponseBase):
    tab: Literal["research"]
    total_inquiries: int
    completed: int
    failed: int
    cancelled: int
    active: int
    terminal: int
    unexpected_status_count: int
    unexpected_statuses: list[StatusCount]
    status_distribution_truncated: bool
    rates: RateMetrics
    status_distribution: list[StatusCount]
    submission_granularity: Literal["day", "week", "month", "year", "decade"]
    submission_trend: list[CountBucket]
    completion_granularity: Literal["day", "week", "month", "year", "decade"]
    completion_trend: list[CountBucket]
    completion_timestamp_missing: int
    projects: list[ProjectResearchCount]
    projects_truncated: bool
    project_count_total: int
    research_inquiries_in_omitted_projects: int


class ExecutionModeCount(BaseModel):
    mode: Literal["mock", "real", "unknown"]
    eligible_jobs: int
    end_to_end_measured_jobs: int
    final_attempt_measured_jobs: int


class PerformanceAnalyticsResponse(AnalyticsResponseBase):
    tab: Literal["performance"]
    execution_mode_filter: ExecutionMode
    eligible_completed_jobs: int
    end_to_end_completion_time: DurationMeasurement
    final_attempt_execution_time: DurationMeasurement
    execution_mode_distribution: list[ExecutionModeCount]


class BreakdownItem(BaseModel):
    key: str
    count: int


class KnowledgeBaseAnalyticsResponse(AnalyticsResponseBase):
    tab: Literal["knowledge_base"]
    total_documents: int
    indexed_documents: int
    pending_documents: int
    processing_documents: int
    failed_documents: int
    unexpected_status_count: int
    status_distribution: list[BreakdownItem]
    status_distribution_truncated: bool
    format_distribution: list[BreakdownItem]
    format_distribution_truncated: bool
    total_persisted_chunks: int
    total_recorded_source_file_bytes: int
    documents_with_known_file_size: int
    documents_with_missing_file_size: int
    current_project_associations: int
    documents_associated_with_multiple_projects: int
    shared_document_scope: str


class ReportAvailabilityDistribution(BaseModel):
    draft_only: int
    polished_only: int
    both: int
    neither: int


class CitationSourceCount(BaseModel):
    source_type: str
    count: int


class ReportsCitationsAnalyticsResponse(AnalyticsResponseBase):
    tab: Literal["reports_citations"]
    eligible_completed_jobs: int
    completed_jobs_missing_completion_timestamp: int
    jobs_with_report: int
    jobs_without_report: int
    report_availability_rate: Optional[float]
    report_distribution: ReportAvailabilityDistribution
    total_citations: int
    local_document_citations: int
    web_citations: int
    other_or_unknown_citations: int
    citation_source_distribution: list[CitationSourceCount]
    citation_source_distribution_truncated: bool
    average_citations_per_completed_job: Optional[float]
    unique_cited_local_documents: int


AnalyticsResponse = Annotated[
    Union[
        ResearchAnalyticsResponse,
        PerformanceAnalyticsResponse,
        KnowledgeBaseAnalyticsResponse,
        ReportsCitationsAnalyticsResponse,
    ],
    Field(discriminator="tab"),
]
