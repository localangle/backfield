"""Read-time staleness for reviewed items: inactive members drop out, later edits are flagged."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from backfield_db import StylebookActivity
from pydantic import BaseModel
from sqlmodel import Session, col, func, select

from backfield_entities.cleanup.entity_models import cleanup_entity_models_for_singular
from backfield_entities.review.recommendation import (
    Recommendation,
    RecommendationGroup,
    candidate_recommendation_from_reasons,
    parse_recommendation,
)


class ReviewedItemState(BaseModel):
    """What a reader (and accept) should see for one reviewed result right now."""

    recommendation: Recommendation | None
    active_canonical_ids: list[str]
    changed_since_review: bool
    hidden: bool
    """True when fewer than two members of a cluster are still active."""


def active_canonical_ids(
    session: Session, *, stylebook_id: int, entity_type: str, canonical_ids: list[str]
) -> set[str]:
    if not canonical_ids:
        return set()
    models = cleanup_entity_models_for_singular(entity_type)
    rows = session.exec(
        select(models.canonical.id).where(
            col(models.canonical.id).in_(canonical_ids),
            models.canonical.stylebook_id == stylebook_id,
            models.canonical.status == "active",
        )
    ).all()
    return {str(row) for row in rows if row is not None}


def canonicals_changed_since(
    session: Session,
    *,
    stylebook_id: int,
    entity_type: str,
    canonical_ids: list[str],
    since: datetime | None,
) -> set[str]:
    """Which of ``canonical_ids`` have Stylebook activity after ``since``."""
    if since is None or not canonical_ids:
        return set()
    rows = session.exec(
        select(StylebookActivity.entity_id)
        .where(
            StylebookActivity.stylebook_id == stylebook_id,
            StylebookActivity.entity_type == entity_type,
            col(StylebookActivity.entity_id).in_(canonical_ids),
            col(StylebookActivity.created_at) > since,
        )
        .distinct()
    ).all()
    return {str(row) for row in rows if row}


def _latest_activity_by_canonical(
    session: Session, *, stylebook_id: int, entity_type: str, canonical_ids: list[str]
) -> dict[str, datetime]:
    if not canonical_ids:
        return {}
    rows = session.exec(
        select(StylebookActivity.entity_id, func.max(StylebookActivity.created_at))
        .where(
            StylebookActivity.stylebook_id == stylebook_id,
            StylebookActivity.entity_type == entity_type,
            col(StylebookActivity.entity_id).in_(canonical_ids),
        )
        .group_by(col(StylebookActivity.entity_id))
    ).all()
    return {str(entity_id): latest for entity_id, latest in rows if entity_id and latest}


def candidates_changed_since_review(
    session: Session,
    *,
    stylebook_id: int,
    entity_type: str,
    recommendations: list[Recommendation | None],
) -> list[bool]:
    """Per candidate: was the recommended link target retired or edited after the review?"""
    targets = sorted(
        {
            rec.target_canonical_id
            for rec in recommendations
            if rec is not None and rec.action == "link" and rec.target_canonical_id
        }
    )
    active = active_canonical_ids(
        session, stylebook_id=stylebook_id, entity_type=entity_type, canonical_ids=targets
    )
    latest = _latest_activity_by_canonical(
        session, stylebook_id=stylebook_id, entity_type=entity_type, canonical_ids=targets
    )
    changed: list[bool] = []
    for rec in recommendations:
        target = rec.target_canonical_id if rec is not None and rec.action == "link" else None
        if target is None:
            changed.append(False)
            continue
        edited_at = latest.get(target)
        reviewed_at = rec.created_at if rec is not None else None
        changed.append(
            target not in active
            or (
                edited_at is not None
                and reviewed_at is not None
                and _as_utc(edited_at) > _as_utc(reviewed_at)
            )
        )
    return changed


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def candidate_reviews(
    session: Session, *, stylebook_id: int, entity_type: str, reasons: list[Any]
) -> list[tuple[Recommendation | None, bool]]:
    """``(recommendation, changed_since_review)`` per candidate, from its stored review reasons."""
    recommendations = [candidate_recommendation_from_reasons(item) for item in reasons]
    changed = candidates_changed_since_review(
        session,
        stylebook_id=stylebook_id,
        entity_type=entity_type,
        recommendations=recommendations,
    )
    return list(zip(recommendations, changed, strict=True))


def _narrow_groups(recommendation: Recommendation, active_ids: set[str]) -> Recommendation:
    groups: list[RecommendationGroup] = []
    for group in recommendation.groups:
        members = [member_id for member_id in group.member_ids if member_id in active_ids]
        if len(members) < 2:
            continue
        keeper = group.keeper_id if group.keeper_id in members else None
        groups.append(RecommendationGroup(member_ids=members, keeper_id=keeper))
    return recommendation.model_copy(update={"groups": groups})


def reviewed_item_state(
    *,
    item_kind: str,
    canonical_ids: list[str],
    recommendation_json: Any,
    active_ids: set[str],
    changed_ids: set[str],
) -> ReviewedItemState:
    """Combine one result's stored recommendation with current catalog state."""
    active = [canonical_id for canonical_id in canonical_ids if canonical_id in active_ids]
    recommendation = parse_recommendation(recommendation_json)
    if recommendation is not None and recommendation.groups:
        recommendation = _narrow_groups(recommendation, set(active))
    hidden = item_kind == "cluster" and len(active) < 2
    return ReviewedItemState(
        recommendation=recommendation,
        active_canonical_ids=active,
        changed_since_review=bool(set(canonical_ids) & changed_ids),
        hidden=hidden,
    )
