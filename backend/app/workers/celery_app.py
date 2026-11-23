"""Celery application (Stage 2).

Broker/result backend come from the environment (Redis in Docker Compose).
When ``CELERY_TASK_ALWAYS_EAGER`` is set (tests / local runs without
Redis), tasks execute in-process instead of being queued — the task code
is identical either way, so eager mode verifies the real task logic.
Live deployments must leave eager mode off; the queue is then the only
path to conversion, and that live-queue run is still outstanding (no
Redis/Docker in this VM).
"""

from __future__ import annotations

from celery import Celery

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
)

# Importing tasks registers them on this app.
from app.workers import tasks  # noqa: E402,F401
