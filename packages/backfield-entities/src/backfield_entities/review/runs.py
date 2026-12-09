"""Stylebook review runs: phases, persisted progress, and the one-in-flight rule."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from backfield_db import StylebookReviewRun
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from backfield_entities.cleanup.check_reads import build_run_scope
from backfield_entities.quality.check_runs import CleanupRunScope

ReviewPhase = Literal["candidates", "questionable", "duplicates", "mismatches", "geography"]
ReviewRunStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
PhaseStatus = Literal["pending", "running", "done", "failed"]

REVIEW_PHASES: tuple[ReviewPhase, ...] = (
    "candidates",
    "questionable",
    "duplicates",
    "mismatches",
    "geography",
)
PHASE_CHECK_IDS: dict[ReviewPhase, tuple[str, ...]] = {
    "candidates": (),
    "questionable": ("questionable-person-canonicals", "questionable-organization-canonicals"),
    "duplicates": ("duplicate-people", "duplicate-organizations", "duplicate-locations"),
    "mismatches": ("mismatched-people", "mismatched-organizations", "mismatched-locations"),
    "geography": ("missing-geometry-locations",),
}
ACTIVE_REVIEW_STATUSES: frozenset[str] = frozenset({"queued", "running"})


class ReviewPhaseProgress(BaseModel):
    status: PhaseStatus = "pending"
    total: int = 0
    done: int = 0
    model_calls: int = 0
    check_run_ids: dict[str, str] = Field(default_factory=dict)
    error: str | None = None


class ReviewRunProgress(BaseModel):
    phases: dict[str, ReviewPhaseProgress] = Field(
        default_factory=lambda: {phase: ReviewPhaseProgress() for phase in REVIEW_PHASES}
    )

    def phase(self, phase: ReviewPhase) -> ReviewPhaseProgress:
        return self.phases.setdefault(phase, ReviewPhaseProgress())


class ReviewRunOut(BaseModel):
    id: str
    status: str
    phase: str | None
    progress: ReviewRunProgress
    provider_model_id: str | None
    model_call_count: int
    actual_cost: Decimal | None
    estimate: dict[str, object] | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @classmethod
    def from_row(cls, row: StylebookReviewRun) -> ReviewRunOut:
        return cls(
            id=str(row.id),
            status=str(row.status),
            phase=row.phase,
            progress=load_progress(row),
            provider_model_id=row.provider_model_id,
            model_call_count=int(row.model_call_count or 0),
            actual_cost=row.actual_cost,
            estimate=row.estimate_json,
            error_message=row.error_message,
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
        )


class ReviewRunActiveError(RuntimeError):
    """Raised when a Stylebook already has a queued or running review."""

    def __init__(self, run: StylebookReviewRun) -> None:
        super().__init__("A review is already running for this Stylebook.")
        self.run = run


def load_progress(run: StylebookReviewRun) -> ReviewRunProgress:
    raw = run.progress_json if isinstance(run.progress_json, dict) else {}
    try:
        return ReviewRunProgress.model_validate(raw) if raw else ReviewRunProgress()
    except ValueError:
        return ReviewRunProgress()


def save_progress(run: StylebookReviewRun, progress: ReviewRunProgress) -> None:
    run.progress_json = progress.model_dump(mode="json")
    run.updated_at = datetime.now(UTC)


def review_check_scope(
    *, stylebook_id: int, organization_id: int, check_id: str
) -> CleanupRunScope:
    """Whole-Stylebook scope with each check's fixed thresholds (shared with check reads)."""
    return build_run_scope(
        check_id=check_id, stylebook_id=stylebook_id, organization_id=organization_id
    )


def get_active_review_run(session: Session, *, stylebook_id: int) -> StylebookReviewRun | None:
    return session.exec(
        select(StylebookReviewRun)
        .where(
            StylebookReviewRun.stylebook_id == stylebook_id,
            col(StylebookReviewRun.status).in_(ACTIVE_REVIEW_STATUSES),
        )
        .order_by(col(StylebookReviewRun.created_at).desc())
    ).first()


def get_latest_review_run(session: Session, *, stylebook_id: int) -> StylebookReviewRun | None:
    return session.exec(
        select(StylebookReviewRun)
        .where(StylebookReviewRun.stylebook_id == stylebook_id)
        .order_by(col(StylebookReviewRun.created_at).desc())
    ).first()


def get_last_finished_review_run(
    session: Session, *, stylebook_id: int, before_run_id: str | None = None
) -> StylebookReviewRun | None:
    """The newest succeeded run, optionally excluding the one in progress."""
    stmt = select(StylebookReviewRun).where(
        StylebookReviewRun.stylebook_id == stylebook_id,
        StylebookReviewRun.status == "succeeded",
    )
    if before_run_id is not None:
        stmt = stmt.where(StylebookReviewRun.id != before_run_id)
    return session.exec(stmt.order_by(col(StylebookReviewRun.finished_at).desc())).first()


REVIEW_NOT_QUEUED_MESSAGE = "The review could not be queued."


def mark_review_run_unqueued(session: Session, run: StylebookReviewRun) -> None:
    """Fail a run whose task never reached the broker, so it does not block the next review."""
    now = datetime.now(UTC)
    run.status = "failed"
    run.error_message = REVIEW_NOT_QUEUED_MESSAGE
    run.finished_at = now
    run.updated_at = now
    session.add(run)
    session.commit()


def create_review_run(
    session: Session,
    *,
    stylebook_id: int,
    organization_id: int,
    model_config_id: str | None,
    provider_model_id: str | None,
    estimate: dict[str, object] | None,
    created_by_user_id: int | None,
) -> StylebookReviewRun:
    """Queue a review, or raise ``ReviewRunActiveError`` when one is already in flight."""
    active = get_active_review_run(session, stylebook_id=stylebook_id)
    if active is not None:
        raise ReviewRunActiveError(active)
    run = StylebookReviewRun(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        status="queued",
        progress_json=ReviewRunProgress().model_dump(mode="json"),
        model_config_id=model_config_id,
        provider_model_id=provider_model_id,
        estimate_json=estimate,
        created_by_user_id=created_by_user_id,
    )
    session.add(run)
    try:
        session.commit()
    except IntegrityError:
        # A concurrent request won the partial unique index on in-flight runs.
        session.rollback()
        active = get_active_review_run(session, stylebook_id=stylebook_id)
        if active is not None:
            raise ReviewRunActiveError(active) from None
        raise
    session.refresh(run)
    return run


def request_review_run_cancel(session: Session, *, run: StylebookReviewRun) -> StylebookReviewRun:
    """Mark a queued or running review cancelled; the worker stops at the next item."""
    if str(run.status) in ACTIVE_REVIEW_STATUSES:
        run.status = "cancelled"
        run.finished_at = datetime.now(UTC)
        run.updated_at = datetime.now(UTC)
        session.add(run)
        session.commit()
        session.refresh(run)
    return run
