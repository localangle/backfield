"""Review runs and recommendation write-back on the preview cleanup surface."""

from __future__ import annotations

from datetime import UTC, datetime

from backfield_ai.review_model import ReviewModel, ReviewModelUnavailableError, resolve_review_model
from backfield_db import StylebookReviewRun
from backfield_entities.review.estimate import ReviewEstimate, estimate_review_run
from backfield_entities.review.runs import (
    ReviewRunActiveError,
    ReviewRunOut,
    get_latest_review_run,
)
from backfield_entities.review.start import (
    REVIEW_RUN_TASK_NAME,
    ReviewConfirmationRequiredError,
    ReviewRunStartRequest,
    start_review_run,
)
from backfield_entities.review.write_back import (
    RecommendationWriteRequest,
    RecommendationWriteResponse,
    write_recommendations,
)
from fastapi import Depends, HTTPException, status
from sqlmodel import Session

from core_api.deps import get_session
from core_api.routers.public.cleanup.deps import (
    CleanupContext,
    get_cleanup_context,
    require_cleanup_apply,
    require_cleanup_read,
)
from core_api.run_enqueue import enqueue_worker_task


def _review_model(session: Session, context: CleanupContext) -> ReviewModel:
    """The previous review's model, else the organization default."""
    previous = get_latest_review_run(session, stylebook_id=context.stylebook_id)
    try:
        return resolve_review_model(
            session,
            int(context.project.organization_id),
            previous_model_config_id=(
                str(previous.model_config_id) if previous and previous.model_config_id else None
            ),
        )
    except ReviewModelUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


def _mark_unqueued(session: Session, run: StylebookReviewRun) -> None:
    run.status = "failed"
    run.error_message = "The review could not be queued."
    run.finished_at = datetime.now(UTC)
    session.add(run)
    session.commit()


def get_cleanup_review_estimate(
    _auth: dict = Depends(require_cleanup_read),
    context: CleanupContext = Depends(get_cleanup_context),
    session: Session = Depends(get_session),
) -> ReviewEstimate:
    """Model calls and approximate cost of a review run now.

    Uses the model of the Stylebook's previous review, else the organization's default. Before
    the first review, choose a model by running one from the Stylebook's Review page.
    """
    model = _review_model(session, context)
    return estimate_review_run(
        session,
        stylebook_id=context.stylebook_id,
        organization_id=int(context.project.organization_id),
        model_config_id=model.model_config_id,
        provider_model_id=model.provider_model_id,
        price_tokens=model.price_tokens,
    )


def post_cleanup_review_run(
    body: ReviewRunStartRequest,
    _auth: dict = Depends(require_cleanup_apply),
    context: CleanupContext = Depends(get_cleanup_context),
    session: Session = Depends(get_session),
) -> ReviewRunOut:
    """Start a review of the whole Stylebook: every candidate and every check.

    Above the confirmation limit this answers `409` with `reason: confirmation_required` and the
    estimate; send `confirm: true` to start anyway. A review already in flight answers `409` with
    `reason: review_running`. Changes nothing in the catalog; it only writes recommendations.
    """
    model = _review_model(session, context)
    try:
        run = start_review_run(
            session,
            stylebook_id=context.stylebook_id,
            organization_id=int(context.project.organization_id),
            model_config_id=model.model_config_id,
            provider_model_id=model.provider_model_id,
            price_tokens=model.price_tokens,
            confirm=body.confirm,
            created_by_user_id=None,
        )
    except ReviewConfirmationRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "reason": "confirmation_required",
                "message": str(exc),
                "estimate": exc.estimate.model_dump(mode="json"),
            },
        ) from exc
    except ReviewRunActiveError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "reason": "review_running",
                "message": str(exc),
                "run": ReviewRunOut.from_row(exc.run).model_dump(mode="json"),
            },
        ) from exc
    try:
        enqueue_worker_task(REVIEW_RUN_TASK_NAME, [str(run.id)])
    except Exception as exc:  # broker errors vary; never leave a run stuck in `queued`
        _mark_unqueued(session, run)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The review could not be queued.",
        ) from exc
    return ReviewRunOut.from_row(run)


def get_cleanup_latest_review_run(
    _auth: dict = Depends(require_cleanup_read),
    context: CleanupContext = Depends(get_cleanup_context),
    session: Session = Depends(get_session),
) -> ReviewRunOut:
    """The newest review run with its phase progress and spend; 404 before the first one."""
    run = get_latest_review_run(session, stylebook_id=context.stylebook_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No review yet")
    return ReviewRunOut.from_row(run)


def post_cleanup_recommendations(
    body: RecommendationWriteRequest,
    _auth: dict = Depends(require_cleanup_apply),
    context: CleanupContext = Depends(get_cleanup_context),
    session: Session = Depends(get_session),
) -> RecommendationWriteResponse:
    """Write your own recommendation for candidates and check results.

    Send the `fingerprint` you read; if the item has changed since, the write is refused with
    `recommendation_changed`. Accepted writes show `source: cleanup_tool` and keep through later
    reviews until the item changes. Nothing in the catalog changes until someone accepts.
    """
    return write_recommendations(session, stylebook_id=context.stylebook_id, body=body)
