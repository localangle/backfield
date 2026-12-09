"""Stylebook review: estimate, start, follow, and cancel review runs; accept recommendations."""

from __future__ import annotations

import os
from typing import Any

from backfield_ai.review_model import (
    ReviewModel,
    ReviewModelChoice,
    ReviewModelUnavailableError,
    list_review_models,
    resolve_review_model,
)
from backfield_db import StylebookReviewRun
from backfield_entities.cleanup.ledger import ActionCaller
from backfield_entities.review.accept import (
    RecommendationAcceptRequest,
    RecommendationAcceptResponse,
    accept_recommendations,
)
from backfield_entities.review.estimate import ReviewEstimate, estimate_review_run
from backfield_entities.review.queues import ReviewQueuesOut, review_queues
from backfield_entities.review.runs import (
    REVIEW_NOT_QUEUED_MESSAGE,
    ReviewRunActiveError,
    ReviewRunOut,
    get_latest_review_run,
    mark_review_run_unqueued,
    request_review_run_cancel,
)
from backfield_entities.review.start import (
    REVIEW_RUN_TASK_NAME,
    ReviewConfirmationRequiredError,
    ReviewRunStartRequest,
    start_review_run,
)
from backfield_observability.celery_publish import register_publish_timestamp_hook
from celery import Celery
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import Session

from stylebook_api.deps import get_auth, get_session
from stylebook_api.semantic_reindex import enqueue_semantic_reindex_for_entity
from stylebook_api.stylebook_permissions import require_stylebook_edit_access
from stylebook_api.stylebook_scope import (
    optional_project_filter_to_ids,
    require_stylebook_by_slug_in_auth_org,
)

router = APIRouter(prefix="/v1/stylebooks", tags=["stylebook-review"])

celery_app = Celery(
    "agate_worker",
    broker=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
    backend=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
)
register_publish_timestamp_hook()


class StylebookReviewRunStartRequest(ReviewRunStartRequest):
    model_config_id: str | None = Field(
        default=None,
        description="Model to review with; defaults to the previous review's model.",
    )


class ReviewModelsOut(BaseModel):
    models: list[ReviewModelChoice]
    selected_model_config_id: str | None = Field(
        default=None,
        description="The model a review uses when none is chosen; null when one must be chosen.",
    )


def _celery_queue() -> str:
    return str(os.environ.get("CELERY_QUEUE", "agate"))


def _session_user_id(auth: dict[str, Any]) -> int | None:
    if auth.get("type") != "session" or auth.get("user") is None:
        return None
    return int(auth["user"].id)  # type: ignore[union-attr]


def _editor_caller(auth: dict[str, Any]) -> ActionCaller:
    user = auth.get("user") if auth.get("type") == "session" else None
    label = str(getattr(user, "email", "") or "Stylebook editor") if user is not None else None
    return ActionCaller(
        credential_id=None,
        credential_label=label or "service token",
        actor_user_id=_session_user_id(auth),
    )


def _stylebook_ids(session: Session, auth: dict[str, Any], stylebook_slug: str) -> tuple[int, int]:
    stylebook = require_stylebook_by_slug_in_auth_org(
        session, auth=auth, stylebook_slug=stylebook_slug
    )
    if stylebook.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    return int(stylebook.id), int(stylebook.organization_id)


def _previous_model_config_id(session: Session, stylebook_id: int) -> str | None:
    previous = get_latest_review_run(session, stylebook_id=stylebook_id)
    return str(previous.model_config_id) if previous and previous.model_config_id else None


def _review_model(
    session: Session,
    *,
    stylebook_id: int,
    organization_id: int,
    model_config_id: str | None,
) -> ReviewModel:
    try:
        return resolve_review_model(
            session,
            organization_id,
            model_config_id=model_config_id,
            previous_model_config_id=_previous_model_config_id(session, stylebook_id),
        )
    except ReviewModelUnavailableError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{stylebook_slug}/review/models", response_model=ReviewModelsOut)
def get_review_models(
    stylebook_slug: str,
    auth: dict[str, Any] = Depends(get_auth),
    session: Session = Depends(get_session),
) -> ReviewModelsOut:
    stylebook_id, organization_id = _stylebook_ids(session, auth, stylebook_slug)
    try:
        selected: str | None = resolve_review_model(
            session,
            organization_id,
            previous_model_config_id=_previous_model_config_id(session, stylebook_id),
        ).model_config_id
    except ReviewModelUnavailableError:
        selected = None
    return ReviewModelsOut(
        models=list_review_models(session, organization_id),
        selected_model_config_id=selected,
    )


@router.get("/{stylebook_slug}/review/estimate", response_model=ReviewEstimate)
def get_review_estimate(
    stylebook_slug: str,
    model_config_id: str | None = Query(
        None, description="Model to estimate with; defaults to the previous review's model."
    ),
    auth: dict[str, Any] = Depends(get_auth),
    session: Session = Depends(get_session),
) -> ReviewEstimate:
    stylebook_id, organization_id = _stylebook_ids(session, auth, stylebook_slug)
    model = _review_model(
        session,
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        model_config_id=model_config_id,
    )
    return estimate_review_run(
        session,
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        model_config_id=model.model_config_id,
        provider_model_id=model.provider_model_id,
        price_tokens=model.price_tokens,
    )


@router.post("/{stylebook_slug}/review/runs", response_model=ReviewRunOut)
def post_review_run(
    stylebook_slug: str,
    body: StylebookReviewRunStartRequest,
    auth: dict[str, Any] = Depends(get_auth),
    session: Session = Depends(get_session),
) -> ReviewRunOut:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    stylebook_id, organization_id = _stylebook_ids(session, auth, stylebook_slug)
    model = _review_model(
        session,
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        model_config_id=body.model_config_id,
    )
    try:
        run = start_review_run(
            session,
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            model_config_id=model.model_config_id,
            provider_model_id=model.provider_model_id,
            price_tokens=model.price_tokens,
            confirm=body.confirm,
            created_by_user_id=_session_user_id(auth),
        )
    except ReviewConfirmationRequiredError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "reason": "confirmation_required",
                "message": str(exc),
                "estimate": exc.estimate.model_dump(mode="json"),
            },
        ) from exc
    except ReviewRunActiveError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "reason": "review_running",
                "message": str(exc),
                "run": ReviewRunOut.from_row(exc.run).model_dump(mode="json"),
            },
        ) from exc
    try:
        celery_app.send_task(REVIEW_RUN_TASK_NAME, args=[str(run.id)], queue=_celery_queue())
    except Exception as exc:  # broker errors vary; never leave a run stuck in `queued`
        mark_review_run_unqueued(session, run)
        raise HTTPException(status_code=503, detail=REVIEW_NOT_QUEUED_MESSAGE) from exc
    return ReviewRunOut.from_row(run)


@router.get("/{stylebook_slug}/review/runs/latest", response_model=ReviewRunOut | None)
def get_latest_review(
    stylebook_slug: str,
    auth: dict[str, Any] = Depends(get_auth),
    session: Session = Depends(get_session),
) -> ReviewRunOut | None:
    stylebook_id, _organization_id = _stylebook_ids(session, auth, stylebook_slug)
    run = get_latest_review_run(session, stylebook_id=stylebook_id)
    return ReviewRunOut.from_row(run) if run is not None else None


@router.post("/{stylebook_slug}/review/runs/{run_id}/cancel", response_model=ReviewRunOut)
def cancel_review_run(
    stylebook_slug: str,
    run_id: str,
    auth: dict[str, Any] = Depends(get_auth),
    session: Session = Depends(get_session),
) -> ReviewRunOut:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    stylebook_id, _organization_id = _stylebook_ids(session, auth, stylebook_slug)
    run = session.get(StylebookReviewRun, run_id)
    if run is None or int(run.stylebook_id) != stylebook_id:
        raise HTTPException(status_code=404, detail="Review not found")
    return ReviewRunOut.from_row(request_review_run_cancel(session, run=run))


@router.get("/{stylebook_slug}/review/queues", response_model=ReviewQueuesOut)
def get_review_queues(
    stylebook_slug: str,
    project: str | None = Query(
        None, description="Optional project slug; narrows the candidate queues only."
    ),
    auth: dict[str, Any] = Depends(get_auth),
    session: Session = Depends(get_session),
) -> ReviewQueuesOut:
    stylebook_id, organization_id = _stylebook_ids(session, auth, stylebook_slug)
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=organization_id,
        stylebook_id=stylebook_id,
    )
    return review_queues(
        session,
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        candidate_project_ids=project_ids,
    )


@router.post(
    "/{stylebook_slug}/review/recommendations/accept",
    response_model=RecommendationAcceptResponse,
)
def accept_review_recommendations(
    stylebook_slug: str,
    body: RecommendationAcceptRequest,
    auth: dict[str, Any] = Depends(get_auth),
    session: Session = Depends(get_session),
) -> RecommendationAcceptResponse:
    """Apply recommendations through the cleanup ledger (one run per request, undoable)."""
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    stylebook_id, organization_id = _stylebook_ids(session, auth, stylebook_slug)
    return accept_recommendations(
        session,
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        body=body,
        caller=_editor_caller(auth),
        reindex=enqueue_semantic_reindex_for_entity,
    )
