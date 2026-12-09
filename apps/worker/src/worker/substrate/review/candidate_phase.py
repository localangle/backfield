"""Review-run candidate phase: re-plan changed pendings, batch model questions, write tiers."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from backfield_db import StylebookReviewRun
from backfield_entities.canonical.plan_types import unconfirmed_link_canonical_id
from backfield_entities.review.candidate_queue import (
    CANDIDATE_ENTITY_TYPES,
    CandidateEntityType,
    canonical_ids_touched_since,
    pending_candidate_ids,
)
from backfield_entities.review.runs import get_last_finished_review_run
from backfield_entities.review.verdicts import get_cached_verdict, store_verdict
from sqlmodel import Session

from worker.substrate.review.batched_adjudication import (
    REVIEW_QUESTIONS_PER_PROMPT,
    adjudicate_batch,
)
from worker.substrate.review.candidate_recommendations import (
    CANDIDATE_QUESTION_VERSION,
    CandidateReviewPrepared,
    adjudication_answer_from_prior,
    apply_candidate_review,
    prepare_candidate_review,
)
from worker.substrate.review.run_context import ReviewRunContext

CANDIDATE_CHUNK_SIZE = REVIEW_QUESTIONS_PER_PROMPT * 4
_CURSOR_KEY = "candidates"


def _chunks(values: list[Any], size: int) -> list[list[Any]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def _verdict_version(ctx: ReviewRunContext) -> str:
    return f"{CANDIDATE_QUESTION_VERSION}:{ctx.llm.model}"


def candidate_unchanged(
    prepared: CandidateReviewPrepared, *, touched_canonical_ids: set[str] | None
) -> bool:
    """Skip when an earlier review answered this exact question and nothing it named changed."""
    prior = prepared.prior
    if prior is None or prior.source != "review_run" or prior.fingerprint != prepared.fingerprint:
        return False
    if touched_canonical_ids is None:
        return False
    named = set(prepared.question_canonical_ids)
    if prepared.plan.existing_canonical_id:
        named.add(prepared.plan.existing_canonical_id)
    suggested = unconfirmed_link_canonical_id(prepared.plan)
    if suggested:
        named.add(suggested)
    return not (named & touched_canonical_ids)


def _answer_from_cache_or_prior(
    ctx: ReviewRunContext, prepared: CandidateReviewPrepared
) -> dict[str, Any] | None:
    with Session(ctx.engine) as session:
        cached = get_cached_verdict(
            session,
            stylebook_id=ctx.stylebook_id,
            entity_type=prepared.entity_type,
            question_kind="candidate",
            fingerprint=prepared.fingerprint,
            algorithm_version=_verdict_version(ctx),
        )
    return cached or adjudication_answer_from_prior(prepared)


def _store_answer(
    ctx: ReviewRunContext, prepared: CandidateReviewPrepared, answer: dict[str, Any]
) -> None:
    with Session(ctx.engine) as session:
        store_verdict(
            session,
            stylebook_id=ctx.stylebook_id,
            entity_type=prepared.entity_type,
            question_kind="candidate",
            fingerprint=prepared.fingerprint,
            algorithm_version=_verdict_version(ctx),
            verdict=answer,
            provider_model_id=ctx.llm.model,
            review_run_id=ctx.run_id,
        )


def _ask_model(
    ctx: ReviewRunContext, questions: dict[str, list[CandidateReviewPrepared]]
) -> list[tuple[CandidateReviewPrepared, dict[str, Any] | None]]:
    """One model answer per distinct question, shared by every pending that asks it."""
    representatives = [group[0] for group in questions.values()]
    batches = _chunks(representatives, REVIEW_QUESTIONS_PER_PROMPT)
    batch_answers = ctx.map_parallel(
        lambda batch: adjudicate_batch(
            [prepared.adjudication for prepared in batch], key_kwargs=ctx.key_kwargs
        ),
        batches,
    )
    resolved: list[tuple[CandidateReviewPrepared, dict[str, Any] | None]] = []
    for batch, answers in zip(batches, batch_answers, strict=True):
        for representative, answer in zip(batch, answers, strict=True):
            if answer is not None:
                _store_answer(ctx, representative, answer)
            resolved.extend((member, answer) for member in questions[representative.fingerprint])
    return resolved


def review_candidate_chunk(
    ctx: ReviewRunContext,
    *,
    entity_type: CandidateEntityType,
    candidate_ids: list[int],
    touched_canonical_ids: set[str] | None,
) -> int:
    """Review one chunk of pendings; returns how many recommendations were written."""
    prepared_rows = ctx.map_parallel(
        lambda candidate_id: prepare_candidate_review(
            ctx.engine,
            entity_type=entity_type,
            stylebook_id=ctx.stylebook_id,
            candidate_id=candidate_id,
            model=ctx.llm.model,
            model_config_id=ctx.llm.model_config_id,
        ),
        candidate_ids,
    )
    to_apply: list[tuple[CandidateReviewPrepared, dict[str, Any] | None]] = []
    questions: dict[str, list[CandidateReviewPrepared]] = {}
    for prepared in prepared_rows:
        if prepared is None:
            continue
        if candidate_unchanged(prepared, touched_canonical_ids=touched_canonical_ids):
            continue
        if prepared.adjudication is None:
            to_apply.append((prepared, None))
            continue
        known = _answer_from_cache_or_prior(ctx, prepared)
        if known is not None:
            to_apply.append((prepared, known))
            continue
        questions.setdefault(prepared.fingerprint, []).append(prepared)
    if questions:
        to_apply.extend(_ask_model(ctx, questions))
    written = ctx.map_parallel(
        lambda pair: apply_candidate_review(
            ctx.engine,
            stylebook_id=ctx.stylebook_id,
            prepared=pair[0],
            llm_data=pair[1],
            review_run_id=ctx.run_id,
            model=ctx.llm.model,
        ),
        to_apply,
    )
    return sum(1 for value in written if value)


def _load_work(
    ctx: ReviewRunContext,
) -> tuple[list[tuple[CandidateEntityType, list[int]]], dict[str, set[str] | None]]:
    with Session(ctx.engine) as session:
        run = session.get(StylebookReviewRun, ctx.run_id)
        cursor = (run.cursor_json or {}).get(_CURSOR_KEY) if run is not None else None
        last = get_last_finished_review_run(
            session, stylebook_id=ctx.stylebook_id, before_run_id=ctx.run_id
        )
        since: datetime | None = last.started_at if last is not None else None
        work: list[tuple[CandidateEntityType, list[int]]] = []
        touched: dict[str, set[str] | None] = {}
        resume_type = cursor.get("entity_type") if isinstance(cursor, dict) else None
        skipping = resume_type in CANDIDATE_ENTITY_TYPES
        for entity_type in CANDIDATE_ENTITY_TYPES:
            if skipping and entity_type != resume_type:
                continue
            after_id = None
            if skipping:
                after_id = int(cursor.get("after_id") or 0)  # type: ignore[union-attr]
                skipping = False
            work.append(
                (
                    entity_type,
                    pending_candidate_ids(
                        session,
                        stylebook_id=ctx.stylebook_id,
                        organization_id=ctx.organization_id,
                        entity_type=entity_type,
                        after_id=after_id,
                    ),
                )
            )
            touched[entity_type] = (
                canonical_ids_touched_since(
                    session,
                    stylebook_id=ctx.stylebook_id,
                    entity_type=entity_type,
                    since=since,
                )
                if since is not None
                else None
            )
    return work, touched


def _save_cursor(ctx: ReviewRunContext, *, entity_type: str, after_id: int) -> None:
    with Session(ctx.engine) as session:
        run = session.get(StylebookReviewRun, ctx.run_id)
        if run is None:
            return
        cursor = dict(run.cursor_json or {})
        cursor[_CURSOR_KEY] = {"entity_type": entity_type, "after_id": after_id}
        run.cursor_json = cursor
        session.add(run)
        session.commit()


def run_candidate_phase(ctx: ReviewRunContext) -> None:
    work, touched = _load_work(ctx)
    remaining = sum(len(ids) for _entity_type, ids in work)

    def set_total(progress: Any) -> None:
        progress.total = progress.done + remaining

    ctx.update_phase("candidates", set_total)
    for entity_type, ids in work:
        for chunk in _chunks(ids, CANDIDATE_CHUNK_SIZE):
            ctx.raise_if_cancelled()
            review_candidate_chunk(
                ctx,
                entity_type=entity_type,
                candidate_ids=chunk,
                touched_canonical_ids=touched.get(entity_type),
            )
            _save_cursor(ctx, entity_type=entity_type, after_id=chunk[-1])

            def advance(progress: Any, count: int = len(chunk)) -> None:
                progress.done += count

            ctx.update_phase("candidates", advance)
