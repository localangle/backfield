"""``call_llm`` request shaping and attempt recording, inside and outside worker runs."""

from __future__ import annotations

from unittest.mock import patch

import litellm
import pytest
from agate_utils.llm import call_llm
from backfield_ai.tracking_context import (
    LlmAttemptTrackingContext,
    attach_llm_tracking_context,
    reset_llm_tracking_context,
)


class _Msg:
    refusal = None
    content = '{"locations": []}'


class _Choice:
    finish_reason = "stop"
    message = _Msg()


class _Resp:
    choices = [_Choice()]
    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}


@pytest.mark.parametrize(("requested", "expected"), [("low", "low"), (None, "minimal")])
def test_call_llm_forwards_reasoning_effort_to_litellm(
    monkeypatch: pytest.MonkeyPatch,
    requested: str | None,
    expected: str,
) -> None:
    monkeypatch.setenv("BACKFIELD_RUN_ID", "1")
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> _Resp:
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    with patch("backfield_ai.agate_llm_bridge.persist_llm_attempt"):
        call_llm(
            prompt="Extract places.",
            model="gpt-5-nano",
            openai_api_key="sk-test",
            reasoning_effort=requested,
        )

    assert captured["model"] == "gpt-5-nano"
    assert captured.get("reasoning_effort") == expected


def test_call_llm_without_run_id_defaults_gpt6_to_no_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stylebook reviews call ``call_llm`` without ``BACKFIELD_RUN_ID``.

    GPT-6 defaults to ``reasoning_effort=none`` so JSON completions stay visible, and
    temperature is omitted because the caller did not ask for ``none`` explicitly.
    """
    monkeypatch.delenv("BACKFIELD_RUN_ID", raising=False)
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> _Resp:
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    call_llm(
        prompt="Recommend a canonical link.",
        model="gpt-6-luna",
        openai_api_key="sk-test",
        temperature=0.0,
    )

    assert captured["model"] == "gpt-6-luna"
    assert captured.get("reasoning_effort") == "none"
    assert "temperature" not in captured
    assert captured.get("max_tokens") == 8192


def test_call_llm_without_run_id_records_attempt_for_review_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BACKFIELD_RUN_ID", raising=False)
    monkeypatch.setattr(litellm, "completion", lambda **_kw: _Resp())
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)
    token = attach_llm_tracking_context(
        LlmAttemptTrackingContext(project_id=None, run_id=None, stylebook_review_run_id="rr-1")
    )
    try:
        with patch("backfield_ai.agate_llm_bridge.persist_llm_attempt") as persist:
            call_llm(prompt="Recommend a canonical link.", model="gpt-6-luna", openai_api_key="k")
    finally:
        reset_llm_tracking_context(token)

    persist.assert_called_once()
    assert persist.call_args.kwargs["status"] == "succeeded"


def test_call_llm_without_run_id_falls_back_to_env_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BACKFIELD_RUN_ID", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-anthropic")
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> _Resp:
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    call_llm(prompt="Recommend a canonical link.", model="claude-haiku-4-5-20251001")

    assert captured["model"] == "anthropic/claude-haiku-4-5-20251001"
    assert captured["api_key"] == "env-anthropic"


def test_call_llm_without_run_id_omits_gpt5_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BACKFIELD_RUN_ID", raising=False)
    captured: dict[str, object] = {}

    def fake_completion(**kwargs: object) -> _Resp:
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_kw: 0.0)

    call_llm(
        prompt="Recommend a canonical link.",
        model="gpt-5-nano",
        openai_api_key="sk-test",
        temperature=0.0,
    )

    assert captured["model"] == "gpt-5-nano"
    assert "temperature" not in captured
    assert captured.get("reasoning_effort") == "minimal"
