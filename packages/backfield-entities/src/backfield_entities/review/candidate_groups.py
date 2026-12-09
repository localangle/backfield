"""Open candidates that ask the same question and are all recommended for a new record.

Accepting one such group creates the record once and links the rest to it, so the queue never
fills with duplicate new records for one name.
"""

from __future__ import annotations

from typing import Any

from sqlmodel import Session, col, select

from backfield_entities.canonical.link import CANONICAL_LINK_PENDING
from backfield_entities.cleanup.entity_models import cleanup_entity_models_for_singular
from backfield_entities.review.recommendation import (
    Recommendation,
    candidate_recommendation_from_reasons,
)


def _create_fingerprint(recommendation: Recommendation | None) -> str | None:
    if recommendation is None or recommendation.action != "create":
        return None
    return recommendation.fingerprint


def create_recommendation_groups(
    session: Session,
    *,
    entity_type: str,
    project_ids: list[int],
    rows: list[Any],
) -> dict[int, list[int]]:
    """Candidate id to its group (itself included) for page rows in groups of two or more."""
    fingerprint_by_id = {
        int(row.id): fingerprint
        for row in rows
        if (
            fingerprint := _create_fingerprint(
                candidate_recommendation_from_reasons(row.canonical_review_reasons_json)
            )
        )
    }
    if not fingerprint_by_id or not project_ids:
        return {}
    models = cleanup_entity_models_for_singular(entity_type)
    substrate = models.substrate
    link_column = getattr(substrate, models.substrate_canonical_column)
    names = sorted({str(row.normalized_name) for row in rows if int(row.id) in fingerprint_by_id})
    peers = session.exec(
        select(substrate.id, substrate.canonical_review_reasons_json).where(
            col(substrate.project_id).in_(project_ids),
            col(substrate.normalized_name).in_(names),
            col(link_column).is_(None),
            substrate.canonical_link_status == CANONICAL_LINK_PENDING,
        )
    ).all()
    members: dict[str, list[int]] = {}
    for peer_id, reasons in peers:
        fingerprint = _create_fingerprint(candidate_recommendation_from_reasons(reasons))
        if fingerprint is not None:
            members.setdefault(fingerprint, []).append(int(peer_id))
    return {
        candidate_id: sorted(members[fingerprint])
        for candidate_id, fingerprint in fingerprint_by_id.items()
        if len(members.get(fingerprint, [])) >= 2
    }
