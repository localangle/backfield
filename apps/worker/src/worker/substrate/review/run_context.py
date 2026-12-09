"""Shared state and bookkeeping for one executing Stylebook review run."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any, TypeVar

from backfield_db import StylebookReviewRun
from backfield_entities.review.runs import (
    ReviewPhase,
    ReviewPhaseProgress,
    load_progress,
    save_progress,
)
from sqlmodel import Session

from worker.substrate.review.llm_auth import ReviewLlmContext, call_llm_kwargs_from_overlay

T = TypeVar("T")
R = TypeVar("R")


PHASE_FAILED_MESSAGE = "This part of the review could not finish."


class ReviewRunCancelled(Exception):
    """The run was cancelled; stop at the next item boundary."""


@dataclass(frozen=True)
class ReviewRunContext:
    engine: Any
    run_id: str
    stylebook_id: int
    organization_id: int
    llm: ReviewLlmContext
    max_workers: int

    @property
    def key_kwargs(self) -> dict[str, str]:
        return call_llm_kwargs_from_overlay(self.llm.api_key_overlay)

    def raise_if_cancelled(self) -> None:
        with Session(self.engine) as session:
            run = session.get(StylebookReviewRun, self.run_id)
            if run is None or str(run.status) == "cancelled":
                raise ReviewRunCancelled()

    def update_phase(
        self, phase: ReviewPhase, update: Callable[[ReviewPhaseProgress], None]
    ) -> None:
        with Session(self.engine) as session:
            run = session.get(StylebookReviewRun, self.run_id)
            if run is None:
                return
            progress = load_progress(run)
            update(progress.phase(phase))
            save_progress(run, progress)
            session.add(run)
            session.commit()

    def map_parallel(self, fn: Callable[[T], R], items: Iterable[T]) -> list[R]:
        """Order-preserving map; each thread keeps the model-call tracking context."""
        work = list(items)
        if self.max_workers <= 1 or len(work) <= 1:
            return [fn(item) for item in work]
        with ThreadPoolExecutor(max_workers=min(self.max_workers, len(work))) as pool:
            futures = [pool.submit(copy_context().run, fn, item) for item in work]
            return [future.result() for future in futures]
