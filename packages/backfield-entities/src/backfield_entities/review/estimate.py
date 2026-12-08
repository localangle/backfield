"""Pre-run estimate of a review run's model calls and approximate dollar cost.

Counts are upper bounds: candidates whose stored reasons show a model question, duplicate
clusters from the most recent check runs plus same-spot location pairs, and the
questionable-organization prefilter. Calls
skipped by the verdict cache or by rules only make the real run cheaper.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from decimal import Decimal
from typing import Literal

from backfield_db import BackfieldAiCallRecord, StylebookCleanupCheckRun
from pydantic import BaseModel
from sqlalchemy import func
from sqlmodel import Session, col, select

from backfield_entities.cleanup.ceilings import review_confirm_model_calls
from backfield_entities.matching.spatial import isolated_point_pairs
from backfield_entities.quality.finders.questionable_organizations import (
    prefilter_questionable_organization_canonicals,
)
from backfield_entities.quality.llm_questionable_organizations import (
    DEFAULT_QUESTIONABLE_ORG_BATCH_SIZE,
)
from backfield_entities.review.candidate_queue import (
    CANDIDATE_ENTITY_TYPES,
    count_pending_candidates,
)

ReviewCallPurpose = Literal["review_candidate", "review_cluster", "review_questionable"]

REVIEW_QUESTIONS_PER_PROMPT = 10
DUPLICATE_CHECK_IDS = ("duplicate-people", "duplicate-organizations", "duplicate-locations")

# (prompt, completion) tokens per call until this organization has review-run history.
DEFAULT_TOKENS_PER_CALL: dict[ReviewCallPurpose, tuple[int, int]] = {
    "review_candidate": (12000, 1500),
    "review_cluster": (1500, 300),
    "review_questionable": (6000, 2500),
}
_TOKEN_HISTORY_SAMPLE = 200

PriceTokens = Callable[[int, int], Decimal | None]
"""Cost in USD for (prompt tokens, completion tokens) with the chosen model; None if unpriced."""


class ReviewEstimatePhase(BaseModel):
    phase: str
    questions: int
    model_calls: int


class ReviewEstimate(BaseModel):
    model_config_id: str
    provider_model_id: str
    phases: list[ReviewEstimatePhase]
    model_calls: int
    estimated_cost_usd: float | None
    price_known: bool
    requires_confirmation: bool
    confirmation_threshold: int


def _latest_duplicate_cluster_count(session: Session, *, stylebook_id: int, check_id: str) -> int:
    count = session.exec(
        select(StylebookCleanupCheckRun.candidate_count)
        .where(
            StylebookCleanupCheckRun.stylebook_id == stylebook_id,
            StylebookCleanupCheckRun.check_id == check_id,
            StylebookCleanupCheckRun.status == "succeeded",
        )
        .order_by(col(StylebookCleanupCheckRun.created_at).desc())
    ).first()
    return int(count or 0)


def average_tokens_per_call(
    session: Session, *, organization_id: int, purpose: ReviewCallPurpose
) -> tuple[int, int]:
    """Mean tokens from this organization's recent review calls, else a conservative default."""
    recent = (
        select(BackfieldAiCallRecord.prompt_tokens, BackfieldAiCallRecord.completion_tokens)
        .where(
            BackfieldAiCallRecord.organization_id == organization_id,
            BackfieldAiCallRecord.call_purpose == purpose,
            col(BackfieldAiCallRecord.prompt_tokens).is_not(None),
        )
        .order_by(col(BackfieldAiCallRecord.created_at).desc())
        .limit(_TOKEN_HISTORY_SAMPLE)
        .subquery()
    )
    row = session.exec(
        select(
            func.count(),
            func.avg(recent.c.prompt_tokens),
            func.avg(recent.c.completion_tokens),
        )
    ).one()
    sampled, prompt_avg, completion_avg = row
    if not sampled:
        return DEFAULT_TOKENS_PER_CALL[purpose]
    return int(round(float(prompt_avg or 0))), int(round(float(completion_avg or 0)))


def _candidate_phase(
    session: Session, *, stylebook_id: int, organization_id: int
) -> ReviewEstimatePhase:
    questions = 0
    for entity_type in CANDIDATE_ENTITY_TYPES:
        _pending, entity_questions = count_pending_candidates(
            session,
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            entity_type=entity_type,
        )
        questions += entity_questions
    return ReviewEstimatePhase(
        phase="candidates",
        questions=questions,
        model_calls=math.ceil(questions / REVIEW_QUESTIONS_PER_PROMPT),
    )


def _questionable_phase(session: Session, *, stylebook_id: int) -> ReviewEstimatePhase:
    prefiltered = len(
        prefilter_questionable_organization_canonicals(session, stylebook_id=stylebook_id)
    )
    return ReviewEstimatePhase(
        phase="questionable",
        questions=prefiltered,
        model_calls=math.ceil(prefiltered / DEFAULT_QUESTIONABLE_ORG_BATCH_SIZE),
    )


def _duplicates_phase(session: Session, *, stylebook_id: int) -> ReviewEstimatePhase:
    clusters = sum(
        _latest_duplicate_cluster_count(session, stylebook_id=stylebook_id, check_id=check_id)
        for check_id in DUPLICATE_CHECK_IDS
    ) + len(isolated_point_pairs(session, stylebook_id=stylebook_id))
    return ReviewEstimatePhase(phase="duplicates", questions=clusters, model_calls=clusters)


def _phase_cost(
    session: Session,
    *,
    organization_id: int,
    purpose: ReviewCallPurpose,
    calls: int,
    price_tokens: PriceTokens,
) -> Decimal | None:
    if calls <= 0:
        return Decimal(0)
    prompt_tokens, completion_tokens = average_tokens_per_call(
        session, organization_id=organization_id, purpose=purpose
    )
    per_call = price_tokens(prompt_tokens, completion_tokens)
    return None if per_call is None else per_call * calls


def estimate_review_run(
    session: Session,
    *,
    stylebook_id: int,
    organization_id: int,
    model_config_id: str,
    provider_model_id: str,
    price_tokens: PriceTokens,
) -> ReviewEstimate:
    phases = [
        _candidate_phase(session, stylebook_id=stylebook_id, organization_id=organization_id),
        _questionable_phase(session, stylebook_id=stylebook_id),
        _duplicates_phase(session, stylebook_id=stylebook_id),
        ReviewEstimatePhase(phase="mismatches", questions=0, model_calls=0),
        ReviewEstimatePhase(phase="geography", questions=0, model_calls=0),
    ]
    purposes: dict[str, ReviewCallPurpose] = {
        "candidates": "review_candidate",
        "questionable": "review_questionable",
        "duplicates": "review_cluster",
    }
    total_cost: Decimal | None = Decimal(0)
    for phase in phases:
        purpose = purposes.get(phase.phase)
        if purpose is None:
            continue
        cost = _phase_cost(
            session,
            organization_id=organization_id,
            purpose=purpose,
            calls=phase.model_calls,
            price_tokens=price_tokens,
        )
        total_cost = None if cost is None or total_cost is None else total_cost + cost
    model_calls = sum(phase.model_calls for phase in phases)
    threshold = review_confirm_model_calls()
    return ReviewEstimate(
        model_config_id=model_config_id,
        provider_model_id=provider_model_id,
        phases=phases,
        model_calls=model_calls,
        estimated_cost_usd=float(round(total_cost, 2)) if total_cost is not None else None,
        price_known=total_cost is not None,
        requires_confirmation=model_calls > threshold,
        confirmation_threshold=threshold,
    )
