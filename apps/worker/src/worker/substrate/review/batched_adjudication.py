"""Ask several candidate adjudication questions in one model call during a review run."""

from __future__ import annotations

import json
import logging
from typing import Any

from agate_utils.llm import call_llm

from worker.substrate.canonical.adjudication import LocationAdjudicationPrepared
from worker.substrate.canonical.adjudication_result import (
    ADJUDICATION_CORRECTIVE_SUFFIX,
    parse_canonical_adjudication_result,
)
from worker.substrate.canonical.llm_call_policy import (
    ADJUDICATION_LLM_MAX_RETRIES,
    ADJUDICATION_LLM_TIMEOUT_S,
)
from worker.substrate.entities.organization.adjudication import OrganizationAdjudicationPrepared
from worker.substrate.entities.person.adjudication import PersonAdjudicationPrepared
from worker.substrate.review.llm_auth import is_llm_auth_error

logger = logging.getLogger(__name__)

AdjudicationPrepared = (
    PersonAdjudicationPrepared | OrganizationAdjudicationPrepared | LocationAdjudicationPrepared
)

REVIEW_QUESTIONS_PER_PROMPT = 10

_BATCH_HEADER = (
    "You will answer {count} independent questions. Each question is complete on its own, "
    "with its own candidates and rules; never use one question's details to answer another.\n"
    "Each question ends with the keys its answer needs. Put those keys in that question's "
    "answer object instead of returning them on their own.\n"
    'Return JSON only: {{"answers": [{{"question": 1, ...answer keys...}}, ...]}} with exactly '
    "one answer per question.\n"
)


def _candidate_ids(prepared: AdjudicationPrepared) -> set[str]:
    return {str(candidate[0]) for candidate in prepared.candidates}


def _call_json(
    prompt: str,
    *,
    model: str,
    model_config_id: str | None,
    key_kwargs: dict[str, str],
) -> dict[str, Any] | None:
    try:
        raw = call_llm(
            prompt,
            model=model,
            force_json=True,
            temperature=0.0,
            max_retries=ADJUDICATION_LLM_MAX_RETRIES,
            timeout=ADJUDICATION_LLM_TIMEOUT_S,
            model_config_id=model_config_id,
            **key_kwargs,
        )
        data = json.loads(raw)
    except Exception as exc:
        if is_llm_auth_error(exc):
            raise
        logger.warning("review run adjudication call failed for model=%s: %s", model, exc)
        return None
    return data if isinstance(data, dict) else None


def adjudicate_single(
    prepared: AdjudicationPrepared,
    *,
    key_kwargs: dict[str, str],
) -> dict[str, Any] | None:
    """One question per call, retried once with the corrective suffix."""
    candidate_ids = _candidate_ids(prepared)
    for prompt in (prepared.prompt, prepared.prompt + ADJUDICATION_CORRECTIVE_SUFFIX):
        data = _call_json(
            prompt,
            model=prepared.model,
            model_config_id=prepared.model_config_id,
            key_kwargs=key_kwargs,
        )
        if parse_canonical_adjudication_result(data, candidate_ids=candidate_ids) is not None:
            return data
    return None


def build_batched_adjudication_prompt(prompts: list[str]) -> str:
    sections = [
        f"### Question {index}\n{prompt.strip()}" for index, prompt in enumerate(prompts, start=1)
    ]
    return _BATCH_HEADER.format(count=len(prompts)) + "\n\n" + "\n\n".join(sections)


def parse_batched_answers(
    data: dict[str, Any] | None,
    prepared_list: list[AdjudicationPrepared],
) -> list[dict[str, Any] | None]:
    """Valid answers by question position; anything missing or malformed is ``None``."""
    answers: list[dict[str, Any] | None] = [None] * len(prepared_list)
    raw_answers = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(raw_answers, list):
        return answers
    for raw in raw_answers:
        if not isinstance(raw, dict):
            continue
        answer = dict(raw)
        question = answer.pop("question", None)
        if isinstance(question, bool) or not isinstance(question, int):
            continue
        index = question - 1
        if index < 0 or index >= len(prepared_list) or answers[index] is not None:
            continue
        candidate_ids = _candidate_ids(prepared_list[index])
        if parse_canonical_adjudication_result(answer, candidate_ids=candidate_ids) is not None:
            answers[index] = answer
    return answers


def adjudicate_batch(
    prepared_list: list[AdjudicationPrepared],
    *,
    key_kwargs: dict[str, str],
) -> list[dict[str, Any] | None]:
    """Answers in input order; questions the batch missed are asked one at a time."""
    if not prepared_list:
        return []
    if len(prepared_list) == 1:
        return [adjudicate_single(prepared_list[0], key_kwargs=key_kwargs)]
    first = prepared_list[0]
    data = _call_json(
        build_batched_adjudication_prompt([prepared.prompt for prepared in prepared_list]),
        model=first.model,
        model_config_id=first.model_config_id,
        key_kwargs=key_kwargs,
    )
    answers = parse_batched_answers(data, prepared_list)
    for index, answer in enumerate(answers):
        if answer is None:
            answers[index] = adjudicate_single(prepared_list[index], key_kwargs=key_kwargs)
    return answers
