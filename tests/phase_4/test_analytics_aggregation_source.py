"""Source-contract checks for Analytics isolation and aggregation boundaries."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_analytics_route_uses_workspace_membership_and_is_registered():
    router = (ROOT / "app/modules/analytics/router.py").read_text(encoding="utf-8")
    api_router = (ROOT / "app/api/router.py").read_text(encoding="utf-8")
    assert "require_workspace_member" in router
    assert '"/summary"' in router
    assert "analytics_router" in api_router
    assert "api_v1_router.include_router(analytics_router)" in api_router


def test_analytics_queries_keep_workspace_predicates_and_no_writes():
    service = (ROOT / "app/modules/analytics/service.py").read_text(encoding="utf-8")
    assert "ResearchJob.workspace_id == workspace_id" in service
    assert "Document.workspace_id == workspace_id" in service
    assert "Citation.workspace_id == workspace_id" in service
    assert "ResearchExecutionConfig.workspace_id == ResearchJob.workspace_id" in service
    assert ".commit(" not in service
    assert "session.add(" not in service


def test_analytics_contract_preserves_terminal_rates_and_completion_cohort():
    service = (ROOT / "app/modules/analytics/service.py").read_text(encoding="utf-8")
    assert 'terminal = completed + failed + cancelled' in service
    assert "ResearchJob.completed_at.is_not(None)" in service
    assert "ResearchJob.completed_at.is_(None)" in service
    assert "cancel_requested" in service


def test_submission_and_completion_trends_use_independent_authoritative_timestamps():
    service = (ROOT / "app/modules/analytics/service.py").read_text(encoding="utf-8")
    assert "_where_date(ResearchJob.created_at, filters)" in service
    assert "_where_date(ResearchJob.completed_at, filters)" in service
    assert 'func.timezone(filters.timezone, ResearchJob.created_at)' in service
    assert 'func.timezone(filters.timezone, ResearchJob.completed_at)' in service
    assert "ResearchJob.updated_at" not in service


def test_performance_keeps_elapsed_and_final_attempt_metrics_independent():
    service = (ROOT / "app/modules/analytics/service.py").read_text(encoding="utf-8")
    schemas = (ROOT / "app/modules/analytics/schemas.py").read_text(encoding="utf-8")
    assert "ResearchExecutionAttempt.started_at" in service
    assert "ResearchExecutionAttempt.ended_at" in service
    assert "ResearchExecutionAttempt.fence_generation == ResearchJob.attempt_count" in service
    assert "ResearchJob.execution_time_seconds" in service
    assert "valid_end_to_end = and_(end_to_end.is_not(None), end_to_end >= 0)" in service
    assert "valid_final_duration" in service
    final_expression = service.split("final_duration =", 1)[1].split("valid_final_duration =", 1)[0]
    assert "ResearchJob.execution_time_seconds" not in final_expression
    assert 'end_to_end_completion_time: DurationMeasurement' in schemas
    assert 'final_attempt_execution_time: DurationMeasurement' in schemas
    assert 'end_to_end_missing_or_invalid' in service
    assert 'final_attempt_missing_or_invalid' in service
    assert 'func.percentile_cont(0.5)' in service
    assert "settings.STORM_MOCK_ENGINE" not in service


def test_performance_duration_families_share_completion_cohort_and_mode_filter():
    service = (ROOT / "app/modules/analytics/service.py").read_text(encoding="utf-8")
    method = service.split("async def performance", 1)[1].split("async def knowledge_base", 1)[0]
    assert 'ResearchJob.status == "completed"' in method
    assert "ResearchJob.completed_at.is_not(None)" in method
    assert "_where_date(ResearchJob.completed_at, filters)" in method
    assert "ResearchJob.workspace_id == workspace_id" in service
    assert "ResearchExecutionConfig.config_json[\"provider_profile\"][\"mock_mode\"]" in method
    assert "end_to_end_measured_jobs" in method
    assert "final_attempt_measured_jobs" in method
    assert "_duration_trend(" in method
    assert "end_to_end_completion_time=_duration_measurement(end_stats" in method
    assert "final_attempt_execution_time=_duration_measurement(final_stats" in method
    assert "final_stats = await _aggregate_duration" in method
    assert "end_stats = await _aggregate_duration" in method
    assert "ResearchExecutionAttempt.workspace_id == ResearchJob.workspace_id" in method
    assert "ResearchExecutionAttempt.research_job_id == ResearchJob.id" in method
    assert "ResearchExecutionAttempt.state == \"completed\"" in method
    assert "func.isfinite(ResearchExecutionAttempt.started_at)" in method
    assert "func.isfinite(ResearchExecutionAttempt.ended_at)" in method
    assert "end_to_end_missing_or_invalid" in method
    assert "final_attempt_missing_or_invalid" in method


def test_performance_response_has_two_explicit_measurement_groups():
    schemas = (ROOT / "app/modules/analytics/schemas.py").read_text(encoding="utf-8")
    performance = schemas.split("class PerformanceAnalyticsResponse", 1)[1].split("class BreakdownItem", 1)[0]
    assert "eligible_completed_jobs: int" in performance
    assert "end_to_end_completion_time: DurationMeasurement" in performance
    assert "final_attempt_execution_time: DurationMeasurement" in performance
    for field in (
        "measured_jobs", "missing_or_invalid_measurements", "measurement_coverage",
        "average_seconds", "median_seconds", "minimum_seconds", "maximum_seconds", "trend",
    ):
        assert field in schemas.split("class DurationMeasurement", 1)[1].split("class ProjectResearchCount", 1)[0]


def test_project_filtering_and_workspace_predicates_are_explicit():
    service = (ROOT / "app/modules/analytics/service.py").read_text(encoding="utf-8")
    assert "Project.id == project_id, Project.workspace_id == workspace_id" in service
    assert "Project.workspace_id == workspace_id" in service
    assert "ResearchJob.project_id == filters.project_id" in service
    assert "DocumentProjectAssociation.project_id == filters.project_id" in service


def test_analytics_inventory_and_citation_queries_deduplicate_resources():
    service = (ROOT / "app/modules/analytics/service.py").read_text(encoding="utf-8")
    assert "DocumentProjectAssociation.document_id == Document.id" in service
    assert "func.count(func.distinct(DocumentProjectAssociation.project_id))" in service
    assert "func.count(func.distinct(case((Citation.source_type == \"local_document\", Citation.document_id), else_=None)))" in service
    assert "Document.deleted_at.is_(None)" in service


def test_no_activity_backfill_or_unsupported_cost_metric_is_added():
    service = (ROOT / "app/modules/analytics/service.py").read_text(encoding="utf-8")
    assert "ActivityEvent" not in service
    assert "UsageRecord" not in service
