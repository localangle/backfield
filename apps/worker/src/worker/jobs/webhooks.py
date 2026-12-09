"""Webhook dispatch and delivery tasks."""

from __future__ import annotations

import logging
import os

from backfield_db.session import get_engine
from backfield_events import pop_recorded_events
from backfield_events.delivery import find_due_delivery_ids
from sqlmodel import Session

from worker.celery_app import celery_app
from worker.webhooks.delivery import deliver_webhook_delivery

logger = logging.getLogger(__name__)


def kick_webhook_dispatch(session: Session) -> None:
    """Best-effort post-commit dispatcher kick; the recovery sweep remains authoritative."""
    recorded = pop_recorded_events(session)
    if not any(event.delivery_ids for event in recorded):
        return
    try:
        celery_app.send_task(
            "worker.tasks.dispatch_webhook_deliveries",
            queue=os.environ.get("CELERY_QUEUE", "agate"),
        )
    except Exception:
        logger.warning(
            "Webhook dispatch kick failed; scheduled recovery will deliver",
            exc_info=True,
        )


@celery_app.task(name="worker.tasks.dispatch_webhook_deliveries")
def dispatch_webhook_deliveries() -> int:
    """Fan out due webhook deliveries to per-delivery tasks; returns how many were queued."""
    engine = get_engine()
    with Session(engine) as session:
        due = find_due_delivery_ids(session)
    queue = os.environ.get("CELERY_QUEUE", "agate")
    for delivery_id in due:
        deliver_webhook.apply_async(args=[delivery_id], queue=queue)
    return len(due)


@celery_app.task(name="worker.tasks.deliver_webhook")
def deliver_webhook(delivery_id: str) -> str:
    """Attempt one leased webhook delivery (claim → signed HTTP → fenced terminalize)."""
    return deliver_webhook_delivery(get_engine(), delivery_id)
