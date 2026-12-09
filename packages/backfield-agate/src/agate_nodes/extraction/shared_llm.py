"""Shared LLM timing, model resolution, and prompt-budget helpers for extract nodes."""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from backfield_ai.constants import DEFAULT_LLM_MODEL
from backfield_ai.prompt_budget import assert_prompt_fits

logger = logging.getLogger(__name__)

TASK_SOFT_TIME_LIMIT = int(os.getenv("TASK_SOFT_TIME_LIMIT", "1500"))
CELERY_TIMEOUT_BUFFER = 300

# One model request gets at most this long before the retry loop sends it again. The slowest
# extract call seen across ~10k calls was about 66 s, while a stalled request never answers.
_DEFAULT_LLM_ATTEMPT_TIMEOUT_S = 120.0


def node_deadline_monotonic(start_time: float) -> float:
    return start_time + max(60.0, TASK_SOFT_TIME_LIMIT - CELERY_TIMEOUT_BUFFER)


def llm_attempt_timeout(budget_s: float) -> float:
    """Timeout for a single model request inside a node's total LLM time budget.

    ``call_llm`` retries a failed request up to three times, but each request used to get the
    whole budget, so one stalled request used up the node's wait and no retry could finish. A
    shorter per-request timeout lets a stalled request be retried within the same budget.
    ``EXTRACT_LLM_ATTEMPT_TIMEOUT_S`` overrides the default; 0 gives each request the whole budget.
    """
    raw = os.getenv("EXTRACT_LLM_ATTEMPT_TIMEOUT_S", "").strip()
    try:
        cap = float(raw) if raw else _DEFAULT_LLM_ATTEMPT_TIMEOUT_S
    except ValueError:
        cap = _DEFAULT_LLM_ATTEMPT_TIMEOUT_S
    if cap <= 0:
        return budget_s
    return min(budget_s, cap)


def effective_llm_timeout(*, start_time: float, llm_timeout: int) -> float:
    max_safe_runtime = TASK_SOFT_TIME_LIMIT - CELERY_TIMEOUT_BUFFER
    elapsed = time.time() - start_time
    if elapsed > max_safe_runtime:
        raise TimeoutError(
            f"Node exceeded safe runtime limit ({max_safe_runtime}s) before LLM call"
        )
    remaining = max_safe_runtime - elapsed
    timeout = min(float(llm_timeout), remaining)
    if timeout < 60:
        raise TimeoutError(
            f"Insufficient time remaining ({timeout:.1f}s) for LLM call"
        )
    return timeout


def resolve_extract_litellm_model(params: Any, *, log_label: str) -> str:
    from agate_runtime.run_execution import current_project_id

    model = str(getattr(params, "model", "") or DEFAULT_LLM_MODEL)
    project_id = current_project_id()
    if project_id is None:
        return model
    try:
        from backfield_ai.model_resolve import resolve_place_extract_litellm_model
        from backfield_db.session import get_engine
        from sqlmodel import Session

        with Session(get_engine()) as res_sess:
            return resolve_place_extract_litellm_model(
                res_sess,
                project_id,
                params,
            )
    except Exception as exc:
        logger.warning(
            "[%s] could not resolve catalog AI model; using legacy id: %s",
            log_label,
            exc,
        )
        return model


def extract_reasoning_effort(litellm_model: str) -> str | None:
    """Reasoning effort for entity extraction on the original GPT-5 family.

    ``completion_text_sync`` defaults every gpt-5 / gpt-5-mini / gpt-5-nano call to
    ``reasoning_effort="minimal"`` so short completions emit visible text. On the extract
    prompts that default makes gpt-5-nano answer ``{"locations": []}`` (14 completion tokens,
    0 reasoning) for articles full of places, people and organizations (issue #176).
    ``"low"`` extracts them. GPT-5.6 keeps its own ``"none"`` default; other models get none.
    """
    model_id = litellm_model.strip().lower().split("/")[-1]
    if model_id.startswith("gpt-5.") or model_id.startswith("gpt-5-chat"):
        return None
    if model_id.startswith("gpt-5"):
        return "low"
    return None


def model_config_id_from_params(params: Any) -> str | None:
    raw_mc = getattr(params, "aiModelConfigId", None)
    if raw_mc is None:
        return None
    value = str(raw_mc).strip()
    return value or None


def preflight_unchunked_prompt(
    *,
    litellm_model: str,
    system_message: str,
    user_prompt: str,
    project_system_prompt: str | None,
) -> None:
    merged_system = system_message
    overlay = (project_system_prompt or "").strip()
    if overlay:
        merged_system = f"{system_message}\n\n{overlay}"
    assert_prompt_fits(
        litellm_model=litellm_model,
        system_message=merged_system,
        user_prompt=user_prompt,
        chunker_guidance=True,
    )
