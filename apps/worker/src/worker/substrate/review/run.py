"""Execute one Stylebook review run: candidates, questionable, duplicates, mismatches, geography.

Each phase saves progress as it goes; a restarted worker resumes at the first unfinished
phase (and, for candidates, after the last finished chunk). Cancelling stops at the next item.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from backfield_ai.tracking_context import (
    LlmAttemptTrackingContext,
    attach_llm_tracking_context,
    reset_llm_tracking_context,
)
from backfield_db import BackfieldAiCallRecord, StylebookReviewRun
from backfield_entities.review.runs import (
    REVIEW_PHASES,
    ReviewPhase,
    ReviewPhaseProgress,
    load_progress,
)
from sqlalchemy import func
from sqlmodel import Session, select

from worker.substrate.canonical.parallel_llm import canonical_adjudication_max_concurrent
from worker.substrate.review.candidate_phase import run_candidate_phase
from worker.substrate.review.check_phase import run_check_phase
from worker.substrate.review.llm_auth import (
    ReviewSetupError,
    is_llm_auth_error,
    resolve_review_llm_context,
)
from worker.substrate.review.run_context import (
    PHASE_FAILED_MESSAGE,
    ReviewRunCancelled,
    ReviewRunContext,
)

logger = logging.getLogger(__name__)

_REVIEW_FAILED_MESSAGE = (
    "The review stopped because of an unexpected problem. Run it again, or contact your "
    "administrator if this keeps happening."
)
_CREDENTIALS_REJECTED_MESSAGE = (
    "The AI provider did not accept this organization's credentials. Check AI settings, then run "
    "the review again."
)
_PARTIAL_REVIEW_MESSAGE = (
    "Some parts of the review could not finish. Run the review again to retry them."
)

PHASE_CALL_PURPOSES: dict[ReviewPhase, str] = {
    "candidates": "review_candidate",
    "questionable": "review_questionable",
    "duplicates": "review_cluster",
    "mismatches": "review_mismatch",
    "geography": "review_geography",
}
_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


def _claim_run(engine: Any, run_id: str) -> ReviewRunContext | None:
    """Mark the run running (or resume it) and resolve its model; None when not runnable."""
    with Session(engine) as session:
        run = session.get(StylebookReviewRun, run_id)
        if run is None or str(run.status) in _TERMINAL_STATUSES:
            return None
        llm = resolve_review_llm_context(
            session,
            organization_id=int(run.organization_id),
            model_config_id=run.model_config_id,
        )
        now = datetime.now(UTC)
        run.status = "running"
        run.started_at = run.started_at or now
        run.model_config_id = llm.model_config_id
        run.provider_model_id = llm.model
        run.error_message = None
        run.updated_at = now
        session.add(run)
        session.commit()
        return ReviewRunContext(
            engine=engine,
            run_id=run_id,
            stylebook_id=int(run.stylebook_id),
            organization_id=int(run.organization_id),
            llm=llm,
            max_workers=canonical_adjudication_max_concurrent(),
        )


def _finish_run(engine: Any, run_id: str, *, status: str, error: str | None = None) -> None:
    with Session(engine) as session:
        run = session.get(StylebookReviewRun, run_id)
        if run is None or str(run.status) in _TERMINAL_STATUSES:
            return
        now = datetime.now(UTC)
        run.status = status
        run.phase = None
        run.error_message = error[:10000] if error else None
        run.finished_at = now
        run.updated_at = now
        session.add(run)
        session.commit()


def _refresh_usage(engine: Any, run_id: str) -> None:
    """Copy model call counts and cost from AI call records onto the run and its phases."""
    with Session(engine) as session:
        run = session.get(StylebookReviewRun, run_id)
        if run is None:
            return
        rows = session.exec(
            select(
                BackfieldAiCallRecord.call_purpose,
                func.count(),
                func.sum(BackfieldAiCallRecord.estimated_cost),
            )
            .where(BackfieldAiCallRecord.stylebook_review_run_id == run_id)
            .group_by(BackfieldAiCallRecord.call_purpose)
        ).all()
        calls_by_purpose = {str(purpose): int(count) for purpose, count, _cost in rows}
        progress = load_progress(run)
        for phase, purpose in PHASE_CALL_PURPOSES.items():
            progress.phase(phase).model_calls = calls_by_purpose.get(purpose, 0)
        run.progress_json = progress.model_dump(mode="json")
        run.model_call_count = sum(calls_by_purpose.values())
        run.actual_cost = sum((Decimal(cost or 0) for _p, _c, cost in rows), Decimal(0))
        run.updated_at = datetime.now(UTC)
        session.add(run)
        session.commit()


def _set_phase(
    ctx: ReviewRunContext, phase: ReviewPhase, *, status: str, error: str | None
) -> None:
    def update(progress: ReviewPhaseProgress) -> None:
        if status == "running" and phase != "candidates":
            # Check phases restart from scratch on resume, so their counts restart too.
            progress.total = 0
            progress.done = 0
            progress.check_run_ids = {}
        progress.status = status  # type: ignore[assignment]
        if error is not None:
            progress.error = error[:500]

    ctx.update_phase(phase, update)
    with Session(ctx.engine) as session:
        run = session.get(StylebookReviewRun, ctx.run_id)
        if run is not None and str(run.status) == "running":
            run.phase = phase
            session.add(run)
            session.commit()


def _phase_finished(ctx: ReviewRunContext, phase: ReviewPhase) -> bool:
    with Session(ctx.engine) as session:
        run = session.get(StylebookReviewRun, ctx.run_id)
        return run is not None and load_progress(run).phase(phase).status in ("done", "failed")


def _run_phase(ctx: ReviewRunContext, phase: ReviewPhase) -> None:
    token = attach_llm_tracking_context(
        LlmAttemptTrackingContext(
            project_id=None,
            run_id=None,
            organization_id=ctx.organization_id,
            stylebook_review_run_id=ctx.run_id,
            call_purpose=PHASE_CALL_PURPOSES[phase],
        )
    )
    try:
        if phase == "candidates":
            run_candidate_phase(ctx)
        else:
            run_check_phase(ctx, phase)
    finally:
        reset_llm_tracking_context(token)


def _failure_message(exc: Exception) -> str:
    """What editors see when a review stops early; the detail stays in the logs."""
    if isinstance(exc, ReviewSetupError):
        return str(exc)
    if is_llm_auth_error(exc):
        return _CREDENTIALS_REJECTED_MESSAGE
    return _REVIEW_FAILED_MESSAGE


def _some_phase_failed(engine: Any, run_id: str) -> bool:
    with Session(engine) as session:
        run = session.get(StylebookReviewRun, run_id)
        if run is None:
            return False
        progress = load_progress(run)
        return any(
            progress.phase(phase).status == "failed" or progress.phase(phase).error
            for phase in REVIEW_PHASES
        )


def execute_review_run(engine: Any, run_id: str) -> None:
    try:
        ctx = _claim_run(engine, run_id)
    except Exception as exc:
        logger.exception("review run could not start run_id=%s", run_id)
        _finish_run(engine, run_id, status="failed", error=_failure_message(exc))
        return
    if ctx is None:
        return
    try:
        for phase in REVIEW_PHASES:
            if _phase_finished(ctx, phase):
                continue
            ctx.raise_if_cancelled()
            _set_phase(ctx, phase, status="running", error=None)
            try:
                _run_phase(ctx, phase)
            except ReviewRunCancelled:
                raise
            except Exception as exc:
                if is_llm_auth_error(exc):
                    raise
                logger.exception("review run phase failed run_id=%s phase=%s", run_id, phase)
                _set_phase(ctx, phase, status="failed", error=PHASE_FAILED_MESSAGE)
                continue
            finally:
                _refresh_usage(engine, run_id)
            _set_phase(ctx, phase, status="done", error=None)
    except ReviewRunCancelled:
        _refresh_usage(engine, run_id)
        return
    except Exception as exc:
        logger.exception("review run failed run_id=%s", run_id)
        _refresh_usage(engine, run_id)
        _finish_run(engine, run_id, status="failed", error=_failure_message(exc))
        return
    if _some_phase_failed(engine, run_id):
        _finish_run(engine, run_id, status="failed", error=_PARTIAL_REVIEW_MESSAGE)
        return
    _finish_run(engine, run_id, status="succeeded")
