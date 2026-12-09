"""Unit tests for LiteLLM completion helpers (content extraction, JSON mode routing)."""

from __future__ import annotations

import litellm
import pytest
from backfield_ai import completion
from backfield_ai.completion import (
    _GPT56_DEFAULT_MAX_COMPLETION_TOKENS,
    LiteLLMCompletionRejectedError,
    _assistant_json_is_parseable,
    _extract_message_content_text,
    _gpt5_reasoning_effort_for_simple_completion,
    _is_gpt6_family,
    _is_gpt56_family,
    _litellm_completion_temperature,
    _litellm_json_object_response_format_supported,
    _needs_json_completion_guardrails,
    completion_text_sync,
)
from backfield_ai.constants import COST_ESTIMATE_SOURCE_LITELLM
from backfield_ai.prompt_budget import ModelContextLimits


class _Msg:
    def __init__(self, content: object) -> None:
        self.content = content


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gpt-4o-mini", True),
        ("openai/gpt-4o", True),
        ("azure/my-deployment", True),
        ("anthropic/claude-sonnet-4-5-20250929", True),
        ("groq/llama-3.1-8b-instant", False),
    ],
)
def test_litellm_json_mode_flag(model: str, expected: bool) -> None:
    assert _litellm_json_object_response_format_supported(model) is expected


@pytest.mark.parametrize(
    ("model", "temperature", "expected"),
    [
        ("gpt-5-nano", 0.2, None),
        ("openai/gpt-5-mini", 0.2, None),
        ("gpt-4o-mini", 0.2, 0.2),
        ("anthropic/claude-sonnet-4-5-20250929", 0.2, 0.2),
        ("anthropic/claude-opus-5-5", 0.0, None),
        ("claude-opus-5-5", 0.2, None),
        ("gpt-5-nano", None, None),
    ],
)
def test_litellm_completion_temperature(model: str, temperature: float | None, expected) -> None:
    assert _litellm_completion_temperature(model, temperature) == expected


def test_completion_text_sync_omits_temperature_for_claude_opus_55(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LiteLLM raised UnsupportedParamsError for Claude Opus 5.5 with temperature=0.0.

    ``mock_response`` skips the network call but still runs LiteLLM's param validation.
    """
    captured: dict[str, object] = {}
    real_completion = litellm.completion

    def mock_completion(**kwargs: object) -> object:
        captured.update(kwargs)
        return real_completion(**kwargs, mock_response="OK")

    monkeypatch.setattr(litellm, "completion", mock_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    result = completion_text_sync(
        litellm_model="anthropic/claude-opus-5-5",
        messages=[
            {"role": "system", "content": "Reply with exactly OK."},
            {"role": "user", "content": "ping"},
        ],
        api_key="sk-ant-test",
        max_tokens=8,
        temperature=0.0,
        timeout=30.0,
        force_json_response=False,
    )

    assert result.text == "OK"
    assert "temperature" not in captured


@pytest.mark.parametrize(
    ("model", "temperature", "reasoning_effort", "expected"),
    [
        ("gpt-6-luna", 0.0, None, None),
        ("openai/gpt-6-luna", 0.0, None, None),
        ("gpt-6-luna", 0.0, "none", 0.0),
        ("gpt-6-luna", 1, None, 1),
        ("gpt-6", 0.2, "low", None),
    ],
)
def test_gpt6_temperature_depends_on_reasoning(
    model: str,
    temperature: float,
    reasoning_effort: str | None,
    expected: float | None,
) -> None:
    assert (
        _litellm_completion_temperature(
            model,
            temperature,
            reasoning_effort=reasoning_effort,
        )
        == expected
    )


def test_completion_text_sync_omits_temperature_for_gpt5(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class Msg:
        content = "ok"
        refusal = None

    class Choice:
        finish_reason = "stop"
        message = Msg()

    class Resp:
        choices = [Choice()]
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}

    def fake_completion(**kwargs: object) -> Resp:
        captured.update(kwargs)
        return Resp()

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    completion_text_sync(
        litellm_model="openai/gpt-5-nano",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=32,
        temperature=0.2,
        timeout=30.0,
        force_json_response=False,
    )

    assert "temperature" not in captured
    assert captured.get("reasoning_effort") == "minimal"


@pytest.mark.parametrize(
    ("temperature", "reasoning_effort", "expected_temperature", "expected_effort"),
    [
        # GPT-6 defaults to reasoning_effort=none but still omits temperature unless the
        # caller asked for ``none``: temperature 0 at the default often returns empty JSON.
        (0.0, None, None, "none"),
        (0.0, "none", 0.0, "none"),
        # Explicit non-none effort keeps temperature omitted unless it is 1.
        (0.0, "low", None, "low"),
        (1, None, 1, "none"),
        (1, "low", 1, "low"),
    ],
)
def test_completion_text_sync_gpt6_temperature(
    monkeypatch: pytest.MonkeyPatch,
    temperature: float,
    reasoning_effort: str | None,
    expected_temperature: float | None,
    expected_effort: str,
) -> None:
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> object:
        captured.update(kwargs)
        return _ok_resp("ok")

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    completion_text_sync(
        litellm_model="gpt-6-luna",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=32,
        temperature=temperature,
        timeout=30.0,
        force_json_response=False,
        reasoning_effort=reasoning_effort,
    )

    if expected_temperature is None:
        assert "temperature" not in captured
    else:
        assert captured.get("temperature") == expected_temperature
    assert captured.get("reasoning_effort") == expected_effort


@pytest.mark.parametrize(
    "model",
    [
        "gpt-5.6",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-5.6-luna",
        "openai/gpt-5.6-terra",
    ],
)
def test_gpt56_family_forces_reasoning_effort_none(model: str) -> None:
    assert _is_gpt56_family(model) is True
    assert _gpt5_reasoning_effort_for_simple_completion(model) == "none"


def test_gpt55_is_not_gpt56_family() -> None:
    assert _is_gpt56_family("gpt-5.5") is False
    assert _is_gpt56_family("openai/gpt-5.5") is False


@pytest.mark.parametrize(
    "model",
    [
        "gpt-6",
        "gpt-6-luna",
        "openai/gpt-6-luna",
    ],
)
def test_gpt6_family_forces_reasoning_effort_none(model: str) -> None:
    assert _is_gpt6_family(model) is True
    assert _needs_json_completion_guardrails(model) is True
    assert _gpt5_reasoning_effort_for_simple_completion(model) == "none"


def test_gpt5_is_not_gpt6_family() -> None:
    assert _is_gpt6_family("gpt-5.6-luna") is False
    assert _is_gpt6_family("gpt-5-mini") is False


def test_assistant_json_is_parseable() -> None:
    assert _assistant_json_is_parseable('{"people":[]}') is True
    assert _assistant_json_is_parseable('```json\n{"people":[]}\n```') is True
    assert _assistant_json_is_parseable('{"people":[{"n":"Robert Kopp","m":"Kopp') is False
    assert _assistant_json_is_parseable("") is False


def _ok_resp(content: str, finish_reason: str = "stop") -> object:
    class Msg:
        refusal = None

        def __init__(self, text: str) -> None:
            self.content = text

    class Choice:
        def __init__(self, text: str, finish: str) -> None:
            self.message = Msg(text)
            self.finish_reason = finish

    class Resp:
        def __init__(self, text: str, finish: str) -> None:
            self.choices = [Choice(text, finish)]
            self.usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}

    return Resp(content, finish_reason)


def test_completion_text_sync_gpt56_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> object:
        captured.update(kwargs)
        return _ok_resp('{"people":[]}')

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    completion_text_sync(
        litellm_model="gpt-5.6-terra",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=None,
        temperature=None,
        timeout=30.0,
        force_json_response=True,
    )

    assert captured.get("reasoning_effort") == "none"
    assert captured.get("max_tokens") == _GPT56_DEFAULT_MAX_COMPLETION_TOKENS
    assert captured.get("response_format") == {"type": "json_object"}


@pytest.mark.parametrize(
    ("model", "requested", "expected"),
    [
        ("openai/gpt-5-nano", "low", "low"),
        ("gpt-5-mini", "medium", "medium"),
        ("gpt-5.6-terra", "low", "low"),
        ("openai/gpt-5-nano", None, "minimal"),
        ("gpt-5.6-terra", None, "none"),
        ("gpt-6-luna", None, "none"),
        ("gpt-6-luna", "low", "low"),
    ],
)
def test_completion_text_sync_explicit_reasoning_effort_wins(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    requested: str | None,
    expected: str,
) -> None:
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> object:
        captured.update(kwargs)
        return _ok_resp('{"locations":[]}')

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    completion_text_sync(
        litellm_model=model,
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=None,
        temperature=None,
        timeout=30.0,
        force_json_response=True,
        reasoning_effort=requested,
    )

    assert captured.get("reasoning_effort") == expected


def test_completion_text_sync_sends_no_reasoning_effort_for_non_gpt5_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> object:
        captured.update(kwargs)
        return _ok_resp('{"locations":[]}')

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    completion_text_sync(
        litellm_model="gpt-4o-mini",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=None,
        temperature=0.0,
        timeout=30.0,
        force_json_response=True,
    )

    assert "reasoning_effort" not in captured


def test_completion_text_sync_omits_max_tokens_for_non_gpt56(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> object:
        captured.update(kwargs)
        return _ok_resp("ok")

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    completion_text_sync(
        litellm_model="gpt-4o-mini",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=None,
        temperature=0.0,
        timeout=30.0,
        force_json_response=False,
    )

    assert "max_tokens" not in captured


def test_completion_text_sync_gpt56_retries_truncated_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_completion(**kwargs: object) -> object:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            return _ok_resp('{"people":[{"n":"Robert Kopp","m":"Kopp', "stop")
        return _ok_resp('{"people":[]}')

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    result = completion_text_sync(
        litellm_model="openai/gpt-5.6-luna",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=None,
        temperature=None,
        timeout=30.0,
        force_json_response=True,
    )

    assert result.text == '{"people":[]}'
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == _GPT56_DEFAULT_MAX_COMPLETION_TOKENS
    assert calls[1]["max_tokens"] == _GPT56_DEFAULT_MAX_COMPLETION_TOKENS
    assert calls[0]["reasoning_effort"] == "none"
    assert calls[1]["reasoning_effort"] == "none"


def test_completion_text_sync_gpt56_rejects_truncated_json_after_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_completion(**kwargs: object) -> object:
        return _ok_resp('{"people":[{"n":"Robert Kopp","m":"Kopp')

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    with pytest.raises(LiteLLMCompletionRejectedError) as ctx:
        completion_text_sync(
            litellm_model="gpt-5.6-terra",
            messages=[{"role": "user", "content": "hi"}],
            api_key="sk-test",
            max_tokens=None,
            temperature=None,
            timeout=30.0,
            force_json_response=True,
        )
    assert "truncated or invalid JSON" in str(ctx.value)
    assert ctx.value.result.text.startswith('{"people":')


def test_completion_text_sync_content_filter_is_not_retried_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_completion(**kwargs: object) -> object:
        calls.append(dict(kwargs))
        return _ok_resp('{"people":[["Ann","","",0,"un","x","ot",[["Ann said', "content_filter")

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    with pytest.raises(LiteLLMCompletionRejectedError) as ctx:
        completion_text_sync(
            litellm_model="gpt-5.6-terra",
            messages=[{"role": "user", "content": "hi"}],
            api_key="sk-test",
            max_tokens=None,
            temperature=None,
            timeout=30.0,
            force_json_response=True,
        )
    assert len(calls) == 1
    assert "content filter" in str(ctx.value)


def test_completion_text_sync_content_filter_error_names_the_filter_that_fired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _ok_resp('{"people":[["Ann","","",0,"un","x","ot",[["Ann said', "content_filter")
    response.choices[0].provider_specific_fields = {  # type: ignore[attr-defined]
        "content_filter_results": {
            "hate": {"filtered": False, "severity": "safe"},
            "protected_material_text": {"filtered": True, "detected": True},
        }
    }
    monkeypatch.setattr(litellm, "completion", lambda **_kw: response)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    with pytest.raises(LiteLLMCompletionRejectedError) as ctx:
        completion_text_sync(
            litellm_model="gpt-5.6-terra",
            messages=[{"role": "user", "content": "hi"}],
            api_key="sk-test",
            max_tokens=None,
            temperature=None,
            timeout=30.0,
            force_json_response=True,
        )
    assert "filter=protected_material_text" in str(ctx.value)


def test_completion_text_sync_truncated_json_error_shows_the_end_of_a_long_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looping = '{"people":[' + '["Ann","","",0,"un","x","ot",[["Ann said hi.",1]]],' * 40

    monkeypatch.setattr(litellm, "completion", lambda **_kw: _ok_resp(looping))
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    with pytest.raises(LiteLLMCompletionRejectedError) as ctx:
        completion_text_sync(
            litellm_model="gpt-5.6-terra",
            messages=[{"role": "user", "content": "hi"}],
            api_key="sk-test",
            max_tokens=None,
            temperature=None,
            timeout=30.0,
            force_json_response=True,
            allow_max_tokens_bump=False,
        )
    message = str(ctx.value)
    assert f"output_chars={len(looping)}" in message
    assert ", tail=" in message


def test_completion_text_sync_gpt6_defaults_and_retries_truncated_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_completion(**kwargs: object) -> object:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            return _ok_resp('{"people":[["Iain D. Johnston","Judge","",1,"jud"', "stop")
        return _ok_resp('{"people":[]}')

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    result = completion_text_sync(
        litellm_model="openai/gpt-6-luna",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=None,
        temperature=0.0,
        timeout=30.0,
        force_json_response=True,
    )

    assert result.text == '{"people":[]}'
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == _GPT56_DEFAULT_MAX_COMPLETION_TOKENS
    assert calls[1]["max_tokens"] == _GPT56_DEFAULT_MAX_COMPLETION_TOKENS
    assert calls[0]["reasoning_effort"] == "none"
    assert "temperature" not in calls[0]


def test_completion_text_sync_gpt6_grows_the_budget_after_a_length_cutoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_completion(**kwargs: object) -> object:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            return _ok_resp('{"people":[["Iain D. Johnston","Judge","",1,"jud"', "length")
        return _ok_resp('{"people":[]}')

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    completion_text_sync(
        litellm_model="openai/gpt-6-luna",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=None,
        temperature=0.0,
        timeout=30.0,
        force_json_response=True,
    )

    assert calls[0]["max_tokens"] == _GPT56_DEFAULT_MAX_COMPLETION_TOKENS
    assert calls[1]["max_tokens"] == 32768


@pytest.mark.parametrize(
    ("model_limit", "current", "finish", "expected"),
    [
        (128_000, 8192, "length", 32768),
        (128_000, 32768, "length", 65536),
        (128_000, 65536, "length", None),
        (16_384, 8192, "length", 16384),
        (16_384, 16384, "length", None),
        (None, 8192, "length", 32768),
        (128_000, 512, "length", 8192),
        (128_000, 8192, "stop", 8192),
    ],
)
def test_retry_max_tokens_respects_the_model_limit_and_the_ceiling(
    monkeypatch: pytest.MonkeyPatch,
    model_limit: int | None,
    current: int,
    finish: str,
    expected: int | None,
) -> None:
    monkeypatch.setattr(
        completion,
        "resolve_model_context_limits",
        lambda model: ModelContextLimits(model, 100_000, model_limit, "test"),
    )

    assert completion._retry_max_tokens("openai/gpt-6-luna", current, finish) == expected


def test_completion_text_sync_retries_empty_output_on_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    class EmptyMsg:
        content = ""
        refusal = None

    class OkMsg:
        content = "Generated passage."
        refusal = None

    class Choice:
        def __init__(self, message: object, finish_reason: str) -> None:
            self.message = message
            self.finish_reason = finish_reason

    class Resp:
        def __init__(self, message: object, finish_reason: str) -> None:
            self.choices = [Choice(message, finish_reason)]
            self.usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}

    def fake_completion(**kwargs: object) -> Resp:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            return Resp(EmptyMsg(), "length")
        return Resp(OkMsg(), "stop")

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    result = completion_text_sync(
        litellm_model="gpt-4o-mini",
        messages=[{"role": "user", "content": "hi"}],
        api_key="sk-test",
        max_tokens=512,
        temperature=0.2,
        timeout=30.0,
        force_json_response=False,
    )

    assert result.text == "Generated passage."
    assert len(calls) == 2
    assert calls[1]["max_tokens"] == 8192


def test_extract_plain_string() -> None:
    assert _extract_message_content_text(_Msg('  {"a": 1}  ')) == '{"a": 1}'


def test_extract_none_content() -> None:
    assert _extract_message_content_text(_Msg(None)) == ""


def test_extract_list_text_blocks() -> None:
    msg = _Msg([{"type": "text", "text": '{"locations":[]}'}])
    assert _extract_message_content_text(msg) == '{"locations":[]}'


def test_extract_list_output_text_blocks() -> None:
    msg = _Msg([{"type": "output_text", "text": "[ ]"}])
    assert _extract_message_content_text(msg) == "[ ]"


def test_extract_nonstandard_block_type_with_text() -> None:
    msg = _Msg(
        [
            {"type": "reasoning", "text": "internal chain of thought..."},
            {"type": "output", "text": "Council members debated the stadium plan."},
        ],
    )
    assert _extract_message_content_text(msg) == "Council members debated the stadium plan."


def test_extract_content_field_on_block() -> None:
    msg = _Msg([{"type": "message", "content": "Short news passage."}])
    assert _extract_message_content_text(msg) == "Short news passage."


def test_extract_object_blocks_with_text_attr() -> None:
    class Block:
        text = "ok"

    assert _extract_message_content_text(_Msg([Block()])) == "ok"


def test_extract_skips_reasoning_then_keeps_json_block() -> None:
    msg = _Msg(
        [
            {"type": "reasoning", "text": "internal chain of thought..."},
            {"type": "output_text", "text": '{"locations":[]}'},
        ],
    )
    assert _extract_message_content_text(msg) == '{"locations":[]}'


def test_empty_json_rejected_error_carries_tokens_and_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed JSON completions still get usage from LiteLLM so call rows can record tokens."""

    class Msg:
        content = ""
        refusal = None

    class Choice:
        finish_reason = "length"
        message = Msg()

    class Resp:
        choices = [Choice()]
        usage = {"prompt_tokens": 621, "completion_tokens": 633, "total_tokens": 1254}

    def fake_completion(**kwargs: object) -> Resp:
        return Resp()

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.00028425)

    with pytest.raises(LiteLLMCompletionRejectedError) as ctx:
        completion_text_sync(
            litellm_model="gpt-5-nano",
            messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
            api_key="sk-test",
            max_tokens=None,
            temperature=None,
            timeout=60.0,
            force_json_response=True,
        )
    r = ctx.value.result
    assert r.prompt_tokens == 621
    assert r.completion_tokens == 633
    assert r.total_tokens == 1254
    assert r.provider == "openai"
    assert r.provider_model_id == "gpt-5-nano"
    assert r.latency_ms >= 0
    assert r.cost_estimate_source == COST_ESTIMATE_SOURCE_LITELLM
