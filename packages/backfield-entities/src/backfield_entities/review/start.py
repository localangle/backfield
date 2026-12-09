"""Start a review run: estimate first, require confirmation above the limit, then queue it."""

from __future__ import annotations

from backfield_db import StylebookReviewRun
from pydantic import BaseModel, Field
from sqlmodel import Session

from backfield_entities.review.estimate import PriceTokens, ReviewEstimate, estimate_review_run
from backfield_entities.review.runs import create_review_run

REVIEW_RUN_TASK_NAME = "worker.tasks.execute_review_run"


class ReviewRunStartRequest(BaseModel):
    confirm: bool = Field(
        default=False,
        description="Start even when the estimate is above the confirmation limit.",
    )


class ReviewConfirmationRequiredError(RuntimeError):
    """The estimate is above the limit and the caller did not confirm."""

    def __init__(self, estimate: ReviewEstimate) -> None:
        super().__init__("This review needs confirmation before it starts.")
        self.estimate = estimate


def start_review_run(
    session: Session,
    *,
    stylebook_id: int,
    organization_id: int,
    model_config_id: str,
    provider_model_id: str,
    price_tokens: PriceTokens,
    confirm: bool,
    created_by_user_id: int | None,
) -> StylebookReviewRun:
    """Queue a run (the caller enqueues the worker task).

    Raises ``ReviewConfirmationRequiredError`` or ``ReviewRunActiveError``.
    """
    estimate = estimate_review_run(
        session,
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        model_config_id=model_config_id,
        provider_model_id=provider_model_id,
        price_tokens=price_tokens,
    )
    if estimate.requires_confirmation and not confirm:
        raise ReviewConfirmationRequiredError(estimate)
    return create_review_run(
        session,
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        model_config_id=model_config_id,
        provider_model_id=provider_model_id,
        estimate=estimate.model_dump(mode="json"),
        created_by_user_id=created_by_user_id,
    )
