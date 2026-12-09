"""Every review queue in run order, with open, changed, and per-tier counts."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from sqlmodel import Session, col, select

from backfield_entities.canonical.link import CANONICAL_LINK_PENDING
from backfield_entities.cleanup.check_reads import CheckSummary, list_checks
from backfield_entities.cleanup.entity_models import (
    EntityName,
    cleanup_entity_models_for_singular,
)
from backfield_entities.review.candidate_queue import CANDIDATE_ENTITY_TYPES
from backfield_entities.review.recommendation import QueueCounts, count_queue
from backfield_entities.review.runs import PHASE_CHECK_IDS, REVIEW_PHASES, ReviewPhase
from backfield_entities.review.staleness import candidate_reviews


class ReviewQueue(BaseModel):
    id: str
    kind: Literal["candidates", "check"]
    phase: ReviewPhase
    entity: EntityName
    check_id: str | None = None
    counts: QueueCounts
    status: str = "ready"
    completed_at: datetime | None = None
    error_message: str | None = None


class ReviewQueuesOut(BaseModel):
    queues: list[ReviewQueue]


def candidate_queue_counts(
    session: Session, *, stylebook_id: int, entity_type: str, project_ids: list[int]
) -> QueueCounts:
    """Counts over every open candidate of one entity type in the projects."""
    if not project_ids:
        return QueueCounts()
    models = cleanup_entity_models_for_singular(entity_type)
    link_column = getattr(models.substrate, models.substrate_canonical_column)
    reasons = session.exec(
        select(models.substrate.canonical_review_reasons_json).where(
            col(models.substrate.project_id).in_(project_ids),
            col(link_column).is_(None),
            models.substrate.canonical_link_status == CANONICAL_LINK_PENDING,
        )
    ).all()
    return count_queue(
        candidate_reviews(
            session, stylebook_id=stylebook_id, entity_type=entity_type, reasons=list(reasons)
        )
    )


def _check_queue(phase: ReviewPhase, summary: CheckSummary) -> ReviewQueue:
    return ReviewQueue(
        id=summary.id,
        kind="check",
        phase=phase,
        entity=summary.entity,
        check_id=summary.id,
        counts=QueueCounts(
            open=summary.open_count, changed=summary.changed_count, tiers=summary.tiers
        ),
        status=summary.status,
        completed_at=summary.completed_at,
        error_message=summary.error_message,
    )


def review_queues(
    session: Session,
    *,
    stylebook_id: int,
    organization_id: int,
    candidate_project_ids: list[int],
) -> ReviewQueuesOut:
    """Candidate queues, then each check, in the order a review run works through them.

    Candidate queues cover the given projects; checks always cover the whole Stylebook.
    """
    queues = [
        ReviewQueue(
            id=f"candidates-{cleanup_entity_models_for_singular(entity_type).name}",
            kind="candidates",
            phase="candidates",
            entity=cleanup_entity_models_for_singular(entity_type).name,
            counts=candidate_queue_counts(
                session,
                stylebook_id=stylebook_id,
                entity_type=entity_type,
                project_ids=candidate_project_ids,
            ),
        )
        for entity_type in CANDIDATE_ENTITY_TYPES
    ]
    summaries = {
        summary.id: summary
        for summary in list_checks(
            session,
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            queue_scope="stylebook",
            project_id=None,
        ).checks
    }
    for phase in REVIEW_PHASES:
        queues.extend(
            _check_queue(phase, summaries[check_id]) for check_id in PHASE_CHECK_IDS[phase]
        )
    return ReviewQueuesOut(queues=queues)
