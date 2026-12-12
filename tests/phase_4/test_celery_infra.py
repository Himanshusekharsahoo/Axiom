"""Tests for Celery infrastructure, serialization security, and worker settings."""

import pytest
from app.core.config import settings
from app.worker.celery_app import celery_app


def test_celery_app_initialization_and_broker():
    """Verify Celery app instance is properly initialized and configured."""
    assert celery_app.main == "storm_ai_worker"
    assert celery_app.conf.broker_url is not None
    assert celery_app.conf.result_backend is None  # Result backend explicitly disabled


def test_celery_serialization_security():
    """Verify task serialization enforces JSON and rejects unsafe unpickling."""
    conf = celery_app.conf
    assert conf.task_serializer == "json"
    assert conf.result_serializer == "json"
    assert conf.accept_content == ["json"]
    # Ensure pickle / yaml are NOT accepted
    assert "pickle" not in conf.accept_content
    assert "yaml" not in conf.accept_content


def test_celery_worker_reliability_settings():
    """Verify late acknowledgment, single prefetch, and recovery on crash."""
    conf = celery_app.conf
    assert conf.task_acks_late is True
    assert conf.task_reject_on_worker_lost is True
    assert conf.worker_prefetch_multiplier == 1
    assert conf.task_default_queue == "research_jobs"
    assert "app.worker.tasks.*" in conf.task_routes


def test_celery_execution_time_limits():
    """Verify bounded execution limits to prevent hung tasks."""
    conf = celery_app.conf
    assert conf.task_time_limit == settings.CELERY_TASK_TIME_LIMIT
    assert conf.task_soft_time_limit == settings.CELERY_TASK_SOFT_TIME_LIMIT
    assert conf.task_soft_time_limit < conf.task_time_limit


def test_research_task_registered():
    """Verify that execute_research_job is properly registered in Celery registry."""
    assert "app.worker.tasks.execute_research_job" in celery_app.tasks
