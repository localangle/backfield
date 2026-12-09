"""Celery dispatch and post-commit event helpers for run routes."""

from __future__ import annotations

import logging
import os
from typing import Any

from backfield_db import (
    SubstrateArticle,
)
from backfield_events import (
    pop_recorded_events,
    record_article_updated,
)
from backfield_observability.celery_publish import register_publish_timestamp_hook
from celery import Celery
from sqlmodel import Session

logger = logging.getLogger(__name__)


celery_app = Celery(
    "agate_worker",
    broker=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
    backend=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
)

register_publish_timestamp_hook()


def celery_queue() -> str:
    return str(os.environ.get("CELERY_QUEUE", "agate"))


def record_article_metadata_event(
    session: Session,
    *,
    run_id: str,
    article_id: int | None,
) -> None:
    """Record article.updated for a review metadata change (same transaction)."""
    if article_id is None:
        return
    article = session.get(SubstrateArticle, int(article_id))
    record_article_updated(
        session,
        run_id=run_id,
        article_id=int(article_id),
        headline=article.headline if article else None,
        change="metadata",
    )


def kick_webhook_dispatch(session: Session) -> None:
    """Best-effort post-commit dispatcher kick; the recovery sweep remains authoritative."""
    recorded = pop_recorded_events(session)
    if not any(event.delivery_ids for event in recorded):
        return
    try:
        celery_app.send_task(
            "worker.tasks.dispatch_webhook_deliveries",
            queue=celery_queue(),
        )
    except Exception:
        logger.warning(
            "Webhook dispatch kick failed; scheduled recovery will deliver",
            exc_info=True,
        )


def send_execute_processed_item(
    item_id: int,
    spec_json: str | None = None,
    *,
    continue_past_processing_guard: bool = False,
) -> None:
    kwargs: dict[str, Any] = {}
    if spec_json:
        kwargs["spec_json"] = spec_json
    if continue_past_processing_guard:
        kwargs["continue_past_processing_guard"] = True
    celery_app.send_task(
        "worker.tasks.execute_processed_item",
        args=[item_id],
        kwargs=kwargs,
        queue=celery_queue(),
    )


def send_execute_agate_run(
    run_id: str,
    spec_json: str | None = None,
    *,
    continue_past_processing_guard: bool = False,
) -> None:
    kwargs: dict[str, Any] = {}
    if spec_json:
        kwargs["spec_json"] = spec_json
    if continue_past_processing_guard:
        kwargs["continue_past_processing_guard"] = True
    celery_app.send_task(
        "worker.tasks.execute_agate_run",
        args=[run_id],
        kwargs=kwargs,
        queue=celery_queue(),
    )
