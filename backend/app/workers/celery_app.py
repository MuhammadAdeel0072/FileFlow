"""Celery application (Stage 2).

Broker/result backend come from the environment (Redis in Docker Compose).
When ``CELERY_TASK_ALWAYS_EAGER`` is set (tests / local runs without
Redis), tasks execute in-process instead of being queued — the task code
is identical either way, so eager mode verifies the real task logic.
Live deployments must leave eager mode off; the queue is then the only
path to conversion, and that live-queue run is still outstanding (no
Redis/Docker in this VM).

The beat schedule (hourly retention cleanup) is defined in
``celery_app.conf.beat_schedule`` and runs in the Compose ``beat``
service (Stage 4 Phase 2).
"""

from __future__ import annotations

from celery import Celery
from kombu import Queue

from app.core.config import settings

celery_app = Celery(
    "fileflow",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_always_eager=settings.celery_task_always_eager,
    # In eager mode a task failure must not raise into the HTTP request;
    # the task itself records the failure on the job (see tasks.py).
    task_eager_propagates=False,
    worker_prefetch_multiplier=1,
    task_time_limit=300,  # 5-minute hard limit per conversion
    task_soft_time_limit=240,
    # Queue routing (uploads.py enqueues on "priority" or "default"):
    # the queues must be DECLARED here, otherwise a default worker only
    # consumes the built-in "celery" queue and jobs sit queued forever.
    # The Compose worker also consumes both explicitly (-Q
    # default,priority); task_default_queue covers any task sent with
    # no explicit queue.
    task_queues=(Queue("default"), Queue("priority")),
    task_default_queue="default",
    # Beat schedule (Stage 4 Phase 2): the retention cleanup sweep
    # runs hourly in the Compose `beat` service. The schedule lives in
    # code, not in a database, so a fresh beat container picks it up
    # with no extra setup.
    beat_schedule={
        "cleanup-expired-files": {
            "task": "fileflow.cleanup_expired",
            "schedule": 3600.0,  # every hour
        },
    },
)

# Importing tasks registers them on this app.
from app.workers import tasks  # noqa: E402,F401
from app.workers import cleanup  # noqa: E402,F401  (registers fileflow.cleanup_expired)
