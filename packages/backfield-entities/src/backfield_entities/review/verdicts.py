"""Verdict cache: a model answer is reused until its question (fingerprint) changes."""

from __future__ import annotations

from typing import Any, Literal

from backfield_db import StylebookReviewVerdict
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

QuestionKind = Literal["candidate", "cluster", "questionable"]


def get_cached_verdict(
    session: Session,
    *,
    stylebook_id: int,
    entity_type: str,
    question_kind: QuestionKind,
    fingerprint: str,
    algorithm_version: str,
) -> dict[str, Any] | None:
    row = session.exec(
        select(StylebookReviewVerdict).where(
            StylebookReviewVerdict.stylebook_id == stylebook_id,
            StylebookReviewVerdict.entity_type == entity_type,
            StylebookReviewVerdict.question_kind == question_kind,
            StylebookReviewVerdict.fingerprint == fingerprint,
            StylebookReviewVerdict.algorithm_version == algorithm_version,
        )
    ).first()
    if row is None or not isinstance(row.verdict_json, dict):
        return None
    return dict(row.verdict_json)


def store_verdict(
    session: Session,
    *,
    stylebook_id: int,
    entity_type: str,
    question_kind: QuestionKind,
    fingerprint: str,
    algorithm_version: str,
    verdict: dict[str, Any],
    provider_model_id: str | None,
    review_run_id: str | None,
) -> None:
    """Insert or replace the cached answer for one question (commits)."""
    existing = session.exec(
        select(StylebookReviewVerdict).where(
            StylebookReviewVerdict.stylebook_id == stylebook_id,
            StylebookReviewVerdict.entity_type == entity_type,
            StylebookReviewVerdict.question_kind == question_kind,
            StylebookReviewVerdict.fingerprint == fingerprint,
            StylebookReviewVerdict.algorithm_version == algorithm_version,
        )
    ).first()
    if existing is not None:
        existing.verdict_json = verdict
        existing.provider_model_id = provider_model_id
        existing.review_run_id = review_run_id
        session.add(existing)
        session.commit()
        return
    session.add(
        StylebookReviewVerdict(
            stylebook_id=stylebook_id,
            entity_type=entity_type,
            question_kind=question_kind,
            fingerprint=fingerprint,
            algorithm_version=algorithm_version,
            verdict_json=verdict,
            provider_model_id=provider_model_id,
            review_run_id=review_run_id,
        )
    )
    try:
        session.commit()
    except IntegrityError:
        # Another worker thread cached the same question first; its answer is as good.
        session.rollback()
