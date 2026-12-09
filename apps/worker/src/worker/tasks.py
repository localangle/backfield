"""Celery entry point for the worker (``celery -A worker.tasks``).

Importing the job modules registers every task on ``celery_app``. Task names stay
``worker.tasks.*`` so API and runtime ``send_task`` calls are unaffected by module layout.
"""

from worker.celery_app import celery_app
from worker.jobs import runs, s3, stylebook, webhooks

__all__ = ["celery_app", "runs", "s3", "stylebook", "webhooks"]
