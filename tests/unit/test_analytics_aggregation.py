"""Pure contract tests for Analytics request semantics and calendar helpers."""

from datetime import date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.modules.analytics.schemas import AnalyticsRequest, DurationBucket
from app.modules.analytics.service import (
    _filled_buckets,
    _duration_measurement,
    _granularity,
    _rate,
    _status_category,
)
from zoneinfo import ZoneInfo


def test_request_requires_aware_ordered_date_boundaries():
    with pytest.raises(ValidationError):
        AnalyticsRequest(tab="research", date_from=datetime(2026, 1, 1))
    with pytest.raises(ValidationError):
        AnalyticsRequest(
            tab="research",
            date_from=datetime(2026, 1, 2, tzinfo=timezone.utc),
            date_before=datetime(2026, 1, 2, tzinfo=timezone.utc),
        )


def test_request_rejects_incompatible_filters_and_unknown_fields():
    with pytest.raises(ValidationError):
        AnalyticsRequest(tab="knowledge_base", date_from=datetime(2026, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(ValidationError):
        AnalyticsRequest(tab="research", execution_mode="mock")
    with pytest.raises(ValidationError):
        AnalyticsRequest(tab="research", unexpected=True)


def test_request_normalizes_boundaries_and_validates_iana_timezone():
    request = AnalyticsRequest(
        tab="performance",
        date_from=datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        timezone="Asia/Kolkata",
        execution_mode="mock",
    )
    assert request.date_from == datetime(2025, 12, 31, 18, 30, tzinfo=timezone.utc)
    with pytest.raises(ValidationError):
        AnalyticsRequest(tab="research", timezone="not/a-timezone")


def test_terminal_rates_are_nullable_for_empty_denominator():
    assert _rate(0, 0) is None
    assert _rate(1, 4) == 0.25


def test_active_and_unexpected_status_classification():
    assert _status_category("cancel_requested") == "active"
    assert _status_category("cancelled") == "cancelled"
    assert _status_category("future_state") == "unexpected"


def test_calendar_buckets_zero_fill_local_days_across_dst():
    request = AnalyticsRequest(
        tab="research",
        timezone="America/New_York",
        date_from=datetime(2026, 3, 7, 5, tzinfo=timezone.utc),
        date_before=datetime(2026, 3, 10, 4, tzinfo=timezone.utc),
    )
    granularity, buckets = _filled_buckets(
        [(datetime(2026, 3, 7), 2), (datetime(2026, 3, 9), 1)],
        request,
        ZoneInfo(request.timezone),
        value_name="count",
    )
    assert granularity == "day"
    assert buckets == [
        {"period_start": "2026-03-07", "count": 2},
        {"period_start": "2026-03-08", "count": 0},
        {"period_start": "2026-03-09", "count": 1},
    ]


def test_long_ranges_use_bounded_calendar_granularity():
    assert _granularity(date(2026, 1, 1), date(2026, 2, 1)) == "day"
    assert _granularity(date(2020, 1, 1), date(2024, 1, 1)) == "month"
    assert _granularity(date(1900, 1, 1), date(2026, 1, 1)) == "decade"


def test_duration_measurements_keep_independent_cohorts_and_null_empty_statistics():
    end_to_end = _duration_measurement(
        {"eligible": 4, "measured": 3, "missing": 1, "average": 12.0, "median": 10.0,
         "minimum": 4.0, "maximum": 22.0},
        "day", [DurationBucket(period_start="2026-12-01", average_seconds=12.0, measured_jobs=3)],
    )
    final_attempt = _duration_measurement(
        {"eligible": 4, "measured": 1, "missing": 3, "average": 5.0, "median": 5.0,
         "minimum": 5.0, "maximum": 5.0},
        "day", [DurationBucket(period_start="2026-12-01", average_seconds=5.0, measured_jobs=1)],
    )
    assert end_to_end.measurement_coverage == 0.75
    assert final_attempt.measurement_coverage == 0.25
    assert end_to_end.average_seconds != final_attempt.average_seconds
    assert end_to_end.trend[0].measured_jobs == 3
    assert final_attempt.trend[0].measured_jobs == 1

    empty = _duration_measurement(
        {"eligible": 2, "measured": 0, "missing": 2, "average": None, "median": None,
         "minimum": None, "maximum": None},
        "day", [DurationBucket(period_start="2026-12-01", average_seconds=None, measured_jobs=0)],
    )
    assert empty.measurement_coverage == 0.0
    assert empty.average_seconds is empty.median_seconds is empty.minimum_seconds is empty.maximum_seconds is None
