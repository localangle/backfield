"""Pending candidates the review run visits, and change signals that let it skip unchanged ones."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from backfield_db import (
    StylebookActivity,
    SubstrateLocation,
    SubstrateOrganization,
    SubstratePerson,
)
from sqlmodel import Session, col, select

from backfield_entities.canonical.link import CANONICAL_LINK_PENDING
from backfield_entities.cleanup.candidates import stylebook_project_ids

CandidateEntityType = Literal["person", "organization", "location"]
CANDIDATE_ENTITY_TYPES: tuple[CandidateEntityType, ...] = ("person", "organization", "location")

_PENDING_ROW_MODELS: dict[CandidateEntityType, Any] = {
    "person": SubstratePerson,
    "organization": SubstrateOrganization,
    "location": SubstrateLocation,
}
_LINK_COLUMNS: dict[CandidateEntityType, str] = {
    "person": "stylebook_person_canonical_id",
    "organization": "stylebook_organization_canonical_id",
    "location": "stylebook_location_canonical_id",
}
# Stored reason codes showing ingest needed (or would need) the model for this candidate.
_MODEL_QUESTION_REASON_CODES = frozenset(
    {"ambiguous_canonical_match", "canonical_adjudication", "linked_fuzzy_autolink"}
)


def _pending_filters(entity_type: CandidateEntityType, project_ids: list[int]) -> list[Any]:
    model = _PENDING_ROW_MODELS[entity_type]
    return [
        col(model.project_id).in_(project_ids),
        model.canonical_link_status == CANONICAL_LINK_PENDING,
        getattr(model, _LINK_COLUMNS[entity_type]).is_(None),
    ]


def pending_candidate_ids(
    session: Session,
    *,
    stylebook_id: int,
    organization_id: int,
    entity_type: CandidateEntityType,
    after_id: int | None = None,
) -> list[int]:
    """Pending (unlinked) candidate ids in id order, optionally resuming after ``after_id``."""
    project_ids = stylebook_project_ids(
        session, stylebook_id=stylebook_id, organization_id=organization_id
    )
    if not project_ids:
        return []
    model = _PENDING_ROW_MODELS[entity_type]
    query = select(model.id).where(*_pending_filters(entity_type, project_ids))
    if after_id is not None:
        query = query.where(model.id > after_id)
    return [int(row) for row in session.exec(query.order_by(model.id)).all() if row is not None]


def _reasons_need_model(reasons: Any) -> bool:
    if not isinstance(reasons, list):
        return False
    return any(
        isinstance(reason, dict) and str(reason.get("code") or "") in _MODEL_QUESTION_REASON_CODES
        for reason in reasons
    )


def count_pending_candidates(
    session: Session,
    *,
    stylebook_id: int,
    organization_id: int,
    entity_type: CandidateEntityType,
) -> tuple[int, int]:
    """(pending, likely model questions) — the second is an upper bound for the estimate."""
    project_ids = stylebook_project_ids(
        session, stylebook_id=stylebook_id, organization_id=organization_id
    )
    if not project_ids:
        return 0, 0
    model = _PENDING_ROW_MODELS[entity_type]
    rows = session.exec(
        select(model.canonical_review_reasons_json).where(
            *_pending_filters(entity_type, project_ids)
        )
    )
    pending = 0
    questions = 0
    for reasons in rows:
        pending += 1
        if _reasons_need_model(reasons):
            questions += 1
    return pending, questions


def canonical_ids_touched_since(
    session: Session,
    *,
    stylebook_id: int,
    entity_type: CandidateEntityType,
    since: datetime,
) -> set[str]:
    """Canonicals with Stylebook activity since ``since`` (edits, merges, aliases, deletes)."""
    rows = session.exec(
        select(StylebookActivity.entity_id)
        .where(
            StylebookActivity.stylebook_id == stylebook_id,
            StylebookActivity.entity_type == entity_type,
            col(StylebookActivity.created_at) >= since,
        )
        .distinct()
    ).all()
    return {str(row) for row in rows if row}
