"""LiteLLM-backed completion with normalized usage/cost hints."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import litellm

from backfield_ai.cost_estimate import litellm_estimated_cost_from_response
from backfield_ai.json_clean import clean_json_response_text
from backfield_ai.prompt_budget import resolve_model_context_limits

logger = logging.getLogger(__name__)

# Largest completion budget the one-time retry will ask for, even when the model allows more.
# A reply this long is almost always a long legitimate list; anything beyond is likely a
# runaway that would only cost more, so the ceiling bounds the cost of a bad call.
_MAX_OUTPUT_RETRY_CEILING = 65_536
# Each retry after a length cut-off asks for this many times the previous budget.
_OUTPUT_RETRY_GROWTH = 4
# GPT-5.6 / GPT-6 omit a usable provider default for visible JSON; LiteLLM remaps this to
# ``max_completion_tokens`` (visible + reasoning tokens).
_GPT56_DEFAULT_MAX_COMPLETION_TOKENS = 8192
_JSON_EXTRACT_DEFAULT_MAX_COMPLETION_TOKENS = _GPT56_DEFAULT_MAX_COMPLETION_TOKENS


@dataclass(frozen=True)
class LiteLLMCompletionResult:
    text: str
    provider: str
    provider_model_id: str
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    estimated_cost: Decimal | None
    currency: str
    cost_estimate_incomplete: bool
    cost_estimate_source: str
    latency_ms: int


class LiteLLMCompletionRejectedError(RuntimeError):
    """LiteLLM returned HTTP-successfully but output was unusable (empty JSON, refusal, etc.).

    Includes usage and normalized provider ids so failed attempts persist tokens accurately.
    """

    def __init__(self, message: str, *, result: LiteLLMCompletionResult) -> None:
        super().__init__(message)
        self.result = result


def _litellm_json_object_response_format_supported(litellm_model: str) -> bool:
    """Whether to pass OpenAI-style ``response_format: json_object`` through LiteLLM.

    Bare OpenAI ids (``gpt-…``) are common; org catalogs may use ``openai/…`` or ``anthropic/…``.
    Requesting JSON mode only where LiteLLM maps it reduces empty/non-JSON completions.
    """
    m = litellm_model.strip().lower()
    if m.startswith("gpt") or m.startswith("o1") or m.startswith("o3") or m.startswith("o4"):
        return True
    if m.startswith("openai/") or m.startswith("azure/"):
        return True
    if m.startswith("anthropic/"):
        return True
    if m.startswith("gemini/"):
        return True
    if m.startswith("openrouter/"):
        return True
    return False


def _extract_message_content_text(message: Any) -> str:
    """Normalize assistant ``message.content`` from LiteLLM (string or content-block list)."""
    if message is None:
        return ""
    raw = getattr(message, "content", None)
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, list):
        parts: list[str] = []
        for block in raw:
            if isinstance(block, dict):
                btype = block.get("type")
                if btype == "reasoning":
                    continue
                tx = block.get("text")
                if isinstance(tx, str) and tx.strip():
                    parts.append(tx)
                    continue
                content_val = block.get("content")
                if isinstance(content_val, str) and content_val.strip():
                    parts.append(content_val)
                    continue
                output_text = block.get("output_text")
                if isinstance(output_text, str) and output_text.strip():
                    parts.append(output_text)
                    continue
                if isinstance(output_text, dict):
                    inner = output_text.get("text")
                    if isinstance(inner, str) and inner.strip():
                        parts.append(inner)
            else:
                tx = getattr(block, "text", None)
                if isinstance(tx, str):
                    parts.append(tx)
        return "".join(parts).strip()
    return str(raw).strip()


def _usage_from_response(resp: Any) -> tuple[int | None, int | None, int | None]:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return None, None, None
    if isinstance(usage, dict):
        pt_raw = usage.get("prompt_tokens")
        ct_raw = usage.get("completion_tokens")
        tt_raw = usage.get("total_tokens")
    else:
        pt_raw = getattr(usage, "prompt_tokens", None)
        ct_raw = getattr(usage, "completion_tokens", None)
        tt_raw = getattr(usage, "total_tokens", None)
    return (
        int(pt_raw) if pt_raw is not None else None,
        int(ct_raw) if ct_raw is not None else None,
        int(tt_raw) if tt_raw is not None else None,
    )


def _build_completion_result(
    *,
    resp: Any,
    litellm_model: str,
    text: str,
    latency_ms: int,
) -> LiteLLMCompletionResult:
    """Normalize LiteLLM ``completion`` response into our result shape (success or rejected)."""
    pt, ct, tt = _usage_from_response(resp)
    incomplete = pt is None and ct is None and tt is None
    est_cost, cost_incomplete, cost_source, currency = litellm_estimated_cost_from_response(
        resp,
        litellm_model=litellm_model,
    )
    if not cost_incomplete:
        incomplete = False

    provider = ""
    provider_model_id = litellm_model
    if "/" in litellm_model:
        provider, _, rest = litellm_model.partition("/")
        provider_model_id = rest or litellm_model
    elif litellm_model.startswith("gpt"):
        provider = "openai"
        provider_model_id = litellm_model

    return LiteLLMCompletionResult(
        text=text,
        provider=provider or "unknown",
        provider_model_id=provider_model_id,
        prompt_tokens=pt,
        completion_tokens=ct,
        total_tokens=tt,
        estimated_cost=est_cost,
        currency=currency,
        cost_estimate_incomplete=incomplete or cost_incomplete,
        cost_estimate_source=cost_source,
        latency_ms=latency_ms,
    )


def _provider_model_id_from_litellm(litellm_model: str) -> str:
    """Bare provider model id (e.g. ``gpt-5-nano``) from a LiteLLM model string."""
    m = litellm_model.strip()
    if "/" in m:
        _, _, rest = m.partition("/")
        return rest.lower()
    return m.lower()


def _gpt_major_version(model_id: str) -> int | None:
    """Major version from a bare id such as ``gpt-6-luna``, or None."""
    if not model_id.startswith("gpt-"):
        return None
    digits = ""
    for char in model_id[4:]:
        if not char.isdigit():
            break
        digits += char
    if not digits:
        return None
    return int(digits)


def _model_supports_sampling_params(litellm_model: str) -> bool:
    """False when LiteLLM's model map sets ``supports_sampling_params`` to false.

    The map keys Anthropic models by bare id (``claude-opus-5-5``), so check the
    full route and the id without its provider prefix. Models with no flag are
    treated as supporting sampling params.
    """
    model = litellm_model.strip()
    for candidate in (model, _provider_model_id_from_litellm(model)):
        flag = (litellm.model_cost.get(candidate) or {}).get("supports_sampling_params")
        if isinstance(flag, bool):
            return flag
    return True


def _litellm_completion_temperature(
    litellm_model: str,
    temperature: float | None,
    *,
    reasoning_effort: str | None = None,
) -> float | None:
    """Return temperature to pass to LiteLLM, or None to use provider defaults.

    GPT-5 family models reject non-default temperature values (LiteLLM raises
    ``UnsupportedParamsError`` for e.g. ``temperature=0.2``).

    GPT-6 and later reject any temperature other than ``1`` while reasoning is
    on. An unset effort leaves the provider default, which is reasoning on.
    ``reasoning_effort="none"`` may still send the caller's temperature.

    Models LiteLLM flags ``supports_sampling_params: false`` (Claude Opus 5.5 and
    other recent Claude models) get no temperature: LiteLLM raises
    ``UnsupportedParamsError`` for any value but ``1``, and the Anthropic API
    rejects the parameter ("`temperature` is deprecated for this model").
    """
    if temperature is None:
        return None
    if not _model_supports_sampling_params(litellm_model):
        return None
    model_id = _provider_model_id_from_litellm(litellm_model)
    if model_id.startswith("gpt-5"):
        return None
    major = _gpt_major_version(model_id)
    if major is not None and major >= 6 and reasoning_effort != "none" and temperature != 1:
        return None
    return temperature


def _is_gpt56_family(litellm_model: str) -> bool:
    """True for ``gpt-5.6`` and named variants (sol / terra / luna)."""
    return _provider_model_id_from_litellm(litellm_model).startswith("gpt-5.6")


def _is_gpt6_family(litellm_model: str) -> bool:
    """True for ``gpt-6`` and named variants (e.g. luna)."""
    major = _gpt_major_version(_provider_model_id_from_litellm(litellm_model))
    return major is not None and major >= 6


def _needs_json_completion_guardrails(litellm_model: str) -> bool:
    """Models that need an explicit completion budget and truncated-JSON retry for JSON extract."""
    return _is_gpt56_family(litellm_model) or _is_gpt6_family(litellm_model)


def _assistant_json_is_parseable(text: str) -> bool:
    """Whether assistant text is parseable JSON after fence stripping."""
    candidate = clean_json_response_text(text)
    if not candidate:
        return False
    try:
        json.loads(candidate)
    except json.JSONDecodeError:
        return False
    return True


def _effective_max_tokens(litellm_model: str, max_tokens: int | None) -> int | None:
    """Caller cap, or a GPT-5.6 / GPT-6 default so JSON extract is not left uncapped."""
    if max_tokens is not None:
        return max_tokens
    if _needs_json_completion_guardrails(litellm_model):
        return _JSON_EXTRACT_DEFAULT_MAX_COMPLETION_TOKENS
    return None


def _retry_max_tokens(litellm_model: str, current: int, finish: str | None) -> int | None:
    """Budget for the one-time retry, or None when a retry cannot help.

    A reply cut off by the length limit is retried with a larger budget, up to the model's own
    output limit and ``_MAX_OUTPUT_RETRY_CEILING``. A reply that ended normally but was unusable
    (invalid JSON) was not short of budget, so it is simply asked again with the same one.
    """
    if finish != "length":
        return current
    model_limit = resolve_model_context_limits(litellm_model).max_output_tokens
    ceiling = min(model_limit or _MAX_OUTPUT_RETRY_CEILING, _MAX_OUTPUT_RETRY_CEILING)
    grown = min(max(current * _OUTPUT_RETRY_GROWTH, 8192), ceiling)
    if grown <= current:
        return None
    return grown


def _filtered_content_categories(choice: object) -> str:
    """Name the provider filter categories that fired, when the provider reports them."""
    fields = getattr(choice, "provider_specific_fields", None)
    results = fields.get("content_filter_results") if isinstance(fields, dict) else None
    if not isinstance(results, dict):
        return "the provider did not say which"
    fired = sorted(
        name
        for name, verdict in results.items()
        if isinstance(verdict, dict) and (verdict.get("filtered") or verdict.get("detected"))
    )
    return ", ".join(fired) if fired else "the provider did not say which"


def _needs_output_budget_retry(
    *,
    text: str,
    finish: str | None,
    force_json_response: bool,
    litellm_model: str,
) -> bool:
    """Retry once when the model spent the budget before usable JSON arrived."""
    if finish == "content_filter":
        # The provider stopped the reply on purpose; asking again gets the same answer.
        return False
    if text == "" and finish == "length":
        return True
    if (
        _needs_json_completion_guardrails(litellm_model)
        and force_json_response
        and text != ""
        and not _assistant_json_is_parseable(text)
    ):
        return True
    return False


def _gpt5_reasoning_effort_for_simple_completion(litellm_model: str) -> str | None:
    """Use the lowest supported reasoning setting so short completions emit visible text.

    GPT-5.6 and GPT-6 support ``none`` and can spend the completion budget on hidden
    reasoning when uncapped. Force ``none`` for those families so extract/JSON calls
    emit visible text. Other GPT-5 models pick the lowest LiteLLM-supported effort.
    """
    model_id = _provider_model_id_from_litellm(litellm_model)
    if _is_gpt6_family(litellm_model) or _is_gpt56_family(litellm_model):
        return "none"
    if not model_id.startswith("gpt-5"):
        return None
    try:
        from litellm.llms.openai.chat.gpt_5_transformation import OpenAIGPT5Config

        cfg = OpenAIGPT5Config()
        if not cfg.is_model_gpt_5_model(litellm_model):
            return None
        if cfg._supports_reasoning_effort_level(litellm_model, "none"):
            return "none"
        if cfg._supports_reasoning_effort_level(litellm_model, "minimal"):
            return "minimal"
    except Exception:
        logger.debug(
            "Could not resolve GPT-5 reasoning_effort for %s",
            litellm_model,
            exc_info=True,
        )
    return None


def _apply_gpt5_litellm_kwargs(litellm_model: str, kwargs: dict[str, Any]) -> None:
    effort = _gpt5_reasoning_effort_for_simple_completion(litellm_model)
    if effort is not None and "reasoning_effort" not in kwargs:
        kwargs["reasoning_effort"] = effort


def completion_text_sync(
    *,
    litellm_model: str,
    messages: list[dict[str, str]],
    api_key: str | None,
    api_base: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None,
    timeout: float,
    force_json_response: bool,
    allow_max_tokens_bump: bool = True,
    reasoning_effort: str | None = None,
) -> LiteLLMCompletionResult:
    """Single LiteLLM completion (no Backfield-level retries here).

    When ``max_tokens`` is None, it is omitted so the provider applies model defaults
    (recommended for most OpenAI models). GPT-5.6 and GPT-6 are the exception: those
    models get an explicit completion budget so JSON extract is not truncated by hidden
    reasoning. LiteLLM remaps ``max_tokens`` to ``max_completion_tokens`` for the GPT-5
    family (and GPT-6 when the provider expects the same shape).
    """
    kwargs: dict[str, Any] = {
        "model": litellm_model,
        "messages": messages,
        "timeout": timeout,
        "num_retries": 0,
    }
    effective_max_tokens = _effective_max_tokens(litellm_model, max_tokens)
    if effective_max_tokens is not None:
        kwargs["max_tokens"] = effective_max_tokens
    if api_key:
        kwargs["api_key"] = api_key
    if api_base and str(api_base).strip():
        kwargs["api_base"] = str(api_base).strip()
    if reasoning_effort:
        # An explicit caller choice wins over the "lowest supported" default below.
        kwargs["reasoning_effort"] = reasoning_effort
    _apply_gpt5_litellm_kwargs(litellm_model, kwargs)
    # Judge temperature by the caller's effort, not the visible-text default chosen above:
    # GPT-6 at the default ``none`` effort with temperature 0 often returns empty JSON.
    effective_temperature = _litellm_completion_temperature(
        litellm_model,
        temperature,
        reasoning_effort=reasoning_effort,
    )
    if effective_temperature is not None:
        kwargs["temperature"] = effective_temperature
    if force_json_response and _litellm_json_object_response_format_supported(litellm_model):
        kwargs["response_format"] = {"type": "json_object"}

    t0 = time.perf_counter()
    try:
        resp = litellm.completion(**kwargs)
    except Exception as exc:
        from backfield_observability.external import emit_external_request

        emit_external_request(
            operation="llm",
            duration_seconds=time.perf_counter() - t0,
            failed=True,
            provider="litellm",
            error_type=type(exc).__name__,
            outcome="exception",
        )
        raise

    choice = resp.choices[0]
    msg = choice.message
    text = _extract_message_content_text(msg)
    finish = getattr(choice, "finish_reason", None)

    refusal = getattr(msg, "refusal", None)
    if refusal is not None and str(refusal).strip():
        latency_ms_ref = int((time.perf_counter() - t0) * 1000)
        partial = _build_completion_result(
            resp=resp,
            litellm_model=litellm_model,
            text="",
            latency_ms=latency_ms_ref,
        )
        raise LiteLLMCompletionRejectedError(
            f"Model refused to produce output: {refusal!r}",
            result=partial,
        )

    # Reasoning models can exhaust max_completion_tokens on hidden reasoning before any
    # visible assistant text is emitted. GPT-5.6 / GPT-6 can also stop with truncated
    # nonempty JSON. Retry once with a larger cap when that happens.
    if allow_max_tokens_bump and _needs_output_budget_retry(
        text=text,
        finish=finish,
        force_json_response=force_json_response,
        litellm_model=litellm_model,
    ):
        current = kwargs.get("max_tokens")
        if current is not None:
            current_cap = int(current)
            retry_cap = _retry_max_tokens(litellm_model, current_cap, finish)
            if retry_cap is not None:
                logger.info(
                    "LiteLLM unusable JSON output; retry max_tokens=%s (was %s, "
                    "finish_reason=%s, empty=%s)",
                    retry_cap,
                    current_cap,
                    finish,
                    text == "",
                )
                kwargs["max_tokens"] = retry_cap
                resp = litellm.completion(**kwargs)
                choice = resp.choices[0]
                msg = choice.message
                text = _extract_message_content_text(msg)
                finish = getattr(choice, "finish_reason", None)

    latency_ms = int((time.perf_counter() - t0) * 1000)

    from backfield_observability.external import emit_external_request

    emit_external_request(
        operation="llm",
        duration_seconds=latency_ms / 1000.0,
        failed=False,
        provider="litellm",
        outcome="success",
    )

    if (
        force_json_response
        and finish == "content_filter"
        and (text == "" or not _assistant_json_is_parseable(text))
    ):
        partial = _build_completion_result(
            resp=resp,
            litellm_model=litellm_model,
            text=text,
            latency_ms=latency_ms,
        )
        raise LiteLLMCompletionRejectedError(
            "The model provider's content filter stopped the reply before it was complete "
            f"(model={litellm_model!r}, output_chars={len(text)}, "
            f"filter={_filtered_content_categories(choice)}). Retrying the same input "
            "gives the same result.",
            result=partial,
        )

    if force_json_response and text == "":
        prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
        mt_display = kwargs.get("max_tokens")
        if mt_display is None:
            mt_display = "omitted (provider default)"
        partial = _build_completion_result(
            resp=resp,
            litellm_model=litellm_model,
            text="",
            latency_ms=latency_ms,
        )
        raise LiteLLMCompletionRejectedError(
            "LiteLLM returned empty assistant content while JSON output was required "
            f"(model={litellm_model!r}, finish_reason={finish!r}, "
            f"max_tokens={mt_display}, approx_prompt_chars={prompt_chars}). "
            "If finish_reason is 'length', the completion budget was exhausted before any JSON was "
            "emitted—shorten the input or pass a higher explicit max_tokens if your provider "
            "requires one.",
            result=partial,
        )

    if (
        force_json_response
        and _needs_json_completion_guardrails(litellm_model)
        and text != ""
        and not _assistant_json_is_parseable(text)
    ):
        prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
        mt_display = kwargs.get("max_tokens")
        if mt_display is None:
            mt_display = "omitted (provider default)"
        preview = text[:400]
        # The end of a cut-off reply shows whether the model was repeating itself.
        tail = text[-300:] if len(text) > 700 else ""
        partial = _build_completion_result(
            resp=resp,
            litellm_model=litellm_model,
            text=text,
            latency_ms=latency_ms,
        )
        raise LiteLLMCompletionRejectedError(
            "LiteLLM returned truncated or invalid JSON while JSON output was required "
            f"(model={litellm_model!r}, finish_reason={finish!r}, "
            f"max_tokens={mt_display}, approx_prompt_chars={prompt_chars}, "
            f"output_chars={len(text)}, preview={preview!r}"
            + (f", tail={tail!r}" if tail else "")
            + ").",
            result=partial,
        )

    return _build_completion_result(
        resp=resp,
        litellm_model=litellm_model,
        text=text,
        latency_ms=latency_ms,
    )
