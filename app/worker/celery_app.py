"""Storm AI Celery Application and Configuration Module.

Configured for high-reliability, long-running research execution:
- JSON-only serialization (rejects unsafe pickle / eval)
- Late acknowledgment (task_acks_late=True)
- Worker recovery on crash (task_reject_on_worker_lost=True)
- Single prefetch per worker process (worker_prefetch_multiplier=1)
- Bounded execution timeouts (task_time_limit)
- Decoupled from result backends (Redis Streams and PostgreSQL used for state)
"""

import logging
from celery import Celery
from celery.signals import task_failure, task_postrun, task_prerun, worker_ready, worker_shutdown

from app.core.config import mask_url, settings

logger = logging.getLogger("storm_ai.celery")

celery_app = Celery("storm_ai_worker")

# Configure Celery
celery_app.conf.update(
    broker_url=settings.CELERY_BROKER_URL,
    result_backend=None,  # Do not use Celery result backend; PostgreSQL & Redis Streams handle state
    task_ignore_result=True,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    # Worker execution behavior
    task_acks_late=settings.CELERY_ACKS_LATE,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=settings.CELERY_PREFETCH_MULTIPLIER,
    task_time_limit=settings.CELERY_TASK_TIME_LIMIT,
    task_soft_time_limit=settings.CELERY_TASK_SOFT_TIME_LIMIT,
    task_default_queue="research_jobs",
    task_routes={
        "app.worker.tasks.*": {"queue": "research_jobs"},
    },
    broker_connection_retry_on_startup=True,
)

# Auto-discover task modules
celery_app.autodiscover_tasks(["app.worker"])


@worker_ready.connect
def on_worker_ready(sender=None, **kwargs):
    logger.info("Celery research worker ready. Broker: %s (Queue: research_jobs)", mask_url(settings.CELERY_BROKER_URL))


@worker_shutdown.connect
def on_worker_shutdown(sender=None, **kwargs):
    logger.info("Celery research worker shutting down gracefully.")


@task_prerun.connect
def on_task_prerun(task_id=None, task=None, args=None, kwargs=None, **extra):
    job_id = kwargs.get("job_id") if kwargs else None
    logger.info("Task %s [%s] starting for job_id=%s", task.name, task_id, job_id)


@task_postrun.connect
def on_task_postrun(task_id=None, task=None, retval=None, state=None, **extra):
    logger.info("Task %s [%s] finished with state=%s", task.name, task_id, state)


@task_failure.connect
def on_task_failure(task_id=None, exception=None, traceback=None, einfo=None, **extra):
    from app.worker.tasks import sanitize_error_message

    logger.error("Task %s failed: %s", task_id, sanitize_error_message(str(exception)))
