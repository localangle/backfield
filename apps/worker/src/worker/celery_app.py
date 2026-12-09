"""Celery application, broker settings, and worker process hooks."""

from __future__ import annotations

import os

from backfield_observability.celery_publish import register_publish_timestamp_hook
from celery import Celery

celery_app = Celery(
    "agate_worker",
    broker=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
    backend=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
)

celery_app.conf.task_acks_late = True

celery_app.conf.task_reject_on_worker_lost = True

register_publish_timestamp_hook()
