"""Tracked LiteLLM completion path for Agate worker runs (invoked from ``agate_utils.llm``)."""

from __future__ import annotations

import logging
import time
from decimal import Decimal

from backfield_ai.catalog_runtime import resolve_llm_auth_for_model_config
from backfield_ai.completion import LiteLLMCompletionRejectedError, completion_text_sync
from backfield_ai.constants import (
    COST_ESTIMATE_SOURCE_NO_RESPONSE,
    DEFAULT_AI_CURRENCY,
    DEFAULT_LLM_MODEL,
)
from backfield_ai.json_clean import clean_json_response_text
from backfield_ai.tracking_context import current_llm_tracking_context, persist_llm_attempt

logger = logging.getLogger(__name__)


def _legacy_to_litellm_model(model: str) -> str:
    m = model.strip()
    low = m.lower()
    if m.startswith("claude"):
        return f"anthropic/{m}"
    if low.startswith("gemini") and "/" not in m:
        return f"gemini/{m}"
    if low.startswith("azure/"):
        return m
    if low.startswith("openrouter/"):
        return m
    return m


def _pick_litellm_auth(
    litellm_model: str,
    openai_key: str | None,
    anthropic_key: str | None,
    gemini_key: str | None,
    openrouter_key: str | None,
    azure_key: str | None,
    azure_api_base: str | None,
) -> tuple[str | None, str | None]:
    """Return ``(api_key, api_base)`` for LiteLLM; ``api_base`` is set for Azure OpenAI only."""
    m = litellm_model.strip().lower()
    if m.startswith("anthropic/") or m.startswith("claude"):
        return anthropic_key, None
    if m.startswith("gemini/") or m.startswith("gemini-"):
        return gemini_key, None
    if m.startswith("openrouter/"):
        return openrouter_key, None
    if m.startswith("azure/"):
        base = (azure_api_base or "").strip() or None
        return azure_key, base
    return openai_key, None


def call_llm_tracked_sync(
    prompt: str,
    model: str | None,
    system_message: str | None,
    force_json: bool,
    max_retries: int,
    temperature: float,
    openai_api_key: str | None,
    anthropic_api_key: str | None,
    gemini_api_key: str | None,
    openrouter_api_key: str | None,
    azure_api_key: str | None,
    azure_api_base: str | None,
    project_system_prompt: str | None,
    timeout: float,
    max_tokens: int | None = None,
    model_config_id: str | None = None,
    allow_max_tokens_bump: bool = True,
    reasoning_effort: str | None = None,
) -> str:
    if not prompt:
        raise ValueError("Prompt cannot be empty")

    import os

    mc_norm = (model_config_id or "").strip() or None

    raw_model = model or os.getenv("DEFAULT_MODEL", DEFAULT_LLM_MODEL)
    lm_model = _legacy_to_litellm_model(raw_model.strip())

    track_ctx = current_llm_tracking_context()
    catalog_api_key: str | None = None
    catalog_api_base: str | None = None
    if track_ctx and mc_norm:
        from backfield_db.session import get_engine
        from sqlmodel import Session

        with Session(get_engine()) as session:
            lm_model, catalog_api_key, catalog_api_base = resolve_llm_auth_for_model_config(
                session,
                project_id=track_ctx.project_id,
                model_config_id=mc_norm,
                fallback_litellm_model=lm_model,
            )

    from agate_utils.llm import merge_system_messages, resolve_project_system_prompt

    system_message = merge_system_messages(
        system_message,
        resolve_project_system_prompt(project_system_prompt),
        force_json=force_json,
    )

    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_message},
        {"role": "user", "content": prompt},
    ]

    if catalog_api_key:
        api_key, api_base = catalog_api_key, catalog_api_base
    else:
        api_key, api_base = _pick_litellm_auth(
            lm_model,
            openai_api_key,
            anthropic_api_key,
            gemini_api_key,
            openrouter_api_key,
            azure_api_key,
            azure_api_base,
        )
    if not api_key:
        raise ValueError("No API key available for the selected model.")
    if lm_model.strip().lower().startswith("azure/") and not (api_base or "").strip():
        raise ValueError(
            "Azure OpenAI needs a resource endpoint URL in organization AI integrations."
        )

    from backfield_ai.completion import _litellm_completion_temperature

    temp_arg = _litellm_completion_temperature(
        lm_model,
        float(temperature),
        reasoning_effort=reasoning_effort,
    )

    sys_chars = len(system_message or "")
    prompt_chars = len(prompt)

    last_err: Exception | None = None
    for attempt_idx in range(max_retries):
        try:
            logger.info(
                "LiteLLM attempt %s/%s model=%s prompt_chars=%d system_chars=%d "
                "max_tokens=%s force_json=%s timeout_s=%s model_config_id=%s",
                attempt_idx + 1,
                max_retries,
                lm_model,
                prompt_chars,
                sys_chars,
                max_tokens,
                force_json,
                timeout,
                mc_norm or "none",
            )
            result = completion_text_sync(
                litellm_model=lm_model,
                messages=messages,
                api_key=api_key,
                api_base=api_base,
                max_tokens=max_tokens,
                temperature=temp_arg,
                timeout=float(timeout),
                force_json_response=bool(force_json),
                allow_max_tokens_bump=allow_max_tokens_bump,
                reasoning_effort=reasoning_effort,
            )
            snap = {"provider": result.provider, "provider_model_id": result.provider_model_id}
            persist_llm_attempt(
                provider=result.provider,
                provider_model_id=result.provider_model_id,
                status="succeeded",
                attempt_number=attempt_idx + 1,
                model_config_id=mc_norm,
                model_config_snapshot_json=snap,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                total_tokens=result.total_tokens,
                estimated_cost=result.estimated_cost,
                currency=result.currency,
                cost_estimate_incomplete=result.cost_estimate_incomplete,
                latency_ms=result.latency_ms,
                provider_request_id=None,
                error_type=None,
                error_message=None,
                cost_estimate_source=result.cost_estimate_source,
            )
            logger.info(
                "LiteLLM ok model=%s latency_ms=%s prompt_tokens=%s completion_tokens=%s "
                "total_tokens=%s est_cost=%s cost_incomplete=%s provider=%s",
                lm_model,
                result.latency_ms,
                result.prompt_tokens,
                result.completion_tokens,
                result.total_tokens,
                result.estimated_cost,
                result.cost_estimate_incomplete,
                result.provider,
            )
            text = result.text
            return clean_json_response_text(text) if force_json else text
        except LiteLLMCompletionRejectedError as exc:
            last_err = exc
            r = exc.result
            err_type = type(exc).__name__
            err_msg = str(exc)[:2000]
            logger.warning(
                "LiteLLM attempt failed model=%s attempt=%s/%s err_type=%s err_msg=%s",
                lm_model,
                attempt_idx + 1,
                max_retries,
                err_type,
                err_msg[:500],
            )
            snap = {"provider": r.provider, "provider_model_id": r.provider_model_id}
            persist_llm_attempt(
                provider=r.provider,
                provider_model_id=r.provider_model_id,
                status="failed",
                attempt_number=attempt_idx + 1,
                model_config_id=mc_norm,
                model_config_snapshot_json=snap,
                prompt_tokens=r.prompt_tokens,
                completion_tokens=r.completion_tokens,
                total_tokens=r.total_tokens,
                estimated_cost=r.estimated_cost,
                currency=r.currency,
                cost_estimate_incomplete=r.cost_estimate_incomplete,
                latency_ms=r.latency_ms,
                provider_request_id=None,
                error_type=err_type,
                error_message=err_msg,
                cost_estimate_source=r.cost_estimate_source,
            )
            # Deterministic reject (empty JSON, refusal): identical input fails again; do not retry.
            raise Exception(f"LLM call failed: {exc}") from exc
        except Exception as exc:
            last_err = exc
            err_type = type(exc).__name__
            err_msg = str(exc)[:2000]
            logger.warning(
                "LiteLLM attempt failed model=%s attempt=%s/%s err_type=%s err_msg=%s",
                lm_model,
                attempt_idx + 1,
                max_retries,
                err_type,
                err_msg[:500],
            )
            snap = {"litellm_model": lm_model}
            persist_llm_attempt(
                provider="unknown",
                provider_model_id=lm_model,
                status="failed",
                attempt_number=attempt_idx + 1,
                model_config_id=mc_norm,
                model_config_snapshot_json=snap,
                prompt_tokens=None,
                completion_tokens=None,
                total_tokens=None,
                # No response came back, so there was nothing to bill or price.
                estimated_cost=Decimal(0),
                currency=DEFAULT_AI_CURRENCY,
                cost_estimate_incomplete=False,
                latency_ms=None,
                provider_request_id=None,
                error_type=err_type,
                error_message=err_msg,
                cost_estimate_source=COST_ESTIMATE_SOURCE_NO_RESPONSE,
            )
            if attempt_idx < max_retries - 1:
                wait_time = 2**attempt_idx
                time.sleep(wait_time)
            else:
                raise Exception(f"LLM call failed after {max_retries} attempts: {exc}") from exc

    raise Exception(f"LLM call failed after {max_retries} attempts: {last_err}")
