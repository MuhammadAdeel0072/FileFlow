"""Celery beat schedule (Stage 4 Phase 2).

The hourly retention cleanup is wired in ``celery_app.conf`` and runs
in the Compose ``beat`` service. These tests need no infrastructure:
they assert the schedule and the task registration in-process.
"""

from app.workers.celery_app import celery_app


def test_cleanup_task_is_registered() -> None:
    assert "fileflow.cleanup_expired" in celery_app.tasks


def test_beat_schedule_runs_hourly_cleanup() -> None:
    schedule = celery_app.conf.beat_schedule
    assert "cleanup-expired-files" in schedule
    entry = schedule["cleanup-expired-files"]
    assert entry["task"] == "fileflow.cleanup_expired"
    assert entry["schedule"] == 3600.0


def test_conversion_task_still_registered() -> None:
    assert "fileflow.run_conversion" in celery_app.tasks
