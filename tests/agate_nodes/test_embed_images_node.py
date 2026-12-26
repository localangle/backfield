"""Tests for EmbedImages description helpers and model resolution."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from agate_nodes.embed_images import node as node_module
from agate_nodes.embed_images.descriptions import (
    DEFAULT_PROMPT,
    TEXT_ONLY_PROMPT,
    build_description_prompt,
    image_text_fields,
    resolve_prompt,
)
from agate_nodes.embed_images.node import (
    _resolve_description_model,
    _resolve_embedding_model_config_id,
    run_embed_images,
)
from backfield_ai.embeddings import EmbeddingConfigurationError, embed_texts_sync
from backfield_ai.image_input import ImageInputError, ModelImage
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine

from tests.integration_helpers import patch_test_engine


def test_image_text_fields_reads_caption_alt_and_description() -> None:
    caption, alt, description = image_text_fields(
        {
            "caption": " Hero ",
            "alt": "Hero image",
            "description": "A storefront",
        }
    )
    assert caption == "Hero"
    assert alt == "Hero image"
    assert description == "A storefront"


def test_build_description_prompt_includes_context() -> None:
    prompt = build_description_prompt(
        "Summarize the image.",
        caption="Red barn",
        alt=None,
        description=None,
        article_text="Farm story",
    )
    assert "Summarize the image." in prompt
    assert "Caption: Red barn" in prompt
    assert "Article text: Farm story" in prompt


def test_resolve_description_model_requires_explicit_choice() -> None:
    with pytest.raises(EmbeddingConfigurationError, match="description model"):
        _resolve_description_model({}, project_id=1)


def test_resolve_description_model_honors_legacy_model_string() -> None:
    model, config_id = _resolve_description_model({"visionModel": "gpt-4o"}, project_id=1)
    assert model == "gpt-4o"
    assert config_id is None


def test_resolve_embedding_model_config_id_requires_explicit_or_project_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    patch_test_engine(monkeypatch, engine)

    with pytest.raises(EmbeddingConfigurationError):
        _resolve_embedding_model_config_id({}, project_id=999_999)


class _RecordingLLM:
    """Stands in for ``call_llm`` and records what each call sent."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return "A player in a gray uniform kneels on the infield grass."


def _patch_node_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    *,
    load_image: Any,
) -> _RecordingLLM:
    recorder = _RecordingLLM()
    monkeypatch.setattr(node_module, "call_llm", recorder)
    monkeypatch.setattr(node_module, "load_model_image", load_image)
    monkeypatch.setattr(
        node_module,
        "_resolve_description_model",
        lambda params, project_id: ("bedrock/us.anthropic.claude-haiku-5-5", None),
    )
    monkeypatch.setattr(
        node_module, "_resolve_embedding_model_config_id", lambda params, project_id: "emb-1"
    )

    def _embed(_session: Any, *, project_id: int, model_config_id: str, texts: list[str]) -> Any:
        return SimpleNamespace(
            batch_error=None,
            provider_model_id="embed-model",
            items=[SimpleNamespace(vector=[0.1, 0.2, 0.3], error_message=None) for _ in texts],
        )

    monkeypatch.setattr(node_module, "embed_texts_for_model_config", _embed)
    monkeypatch.setattr("agate_runtime.run_execution.current_project_id", lambda: 7)
    return recorder


_IMAGE_INPUT = {
    "text": "The ball was ruled foul after a review.",
    "images": [
        {
            "id": "lead",
            "url": "https://images.example.com/lead.jpg",
            "caption": "A player reacts during the review.",
            "credit": "Jane Doe / Example Wire",
        }
    ],
}


def test_node_sends_the_image_to_the_description_model(monkeypatch: pytest.MonkeyPatch) -> None:
    sent_image = ModelImage(media_type="image/jpeg", data=b"\xff\xd8jpeg", width=1024, height=678)
    loaded: list[dict[str, Any]] = []

    def _load(**kwargs: Any) -> ModelImage:
        loaded.append(kwargs)
        return sent_image

    recorder = _patch_node_dependencies(monkeypatch, load_image=_load)

    output = run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    assert loaded == [{"url": "https://images.example.com/lead.jpg", "base64_data": None}]
    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call["images"] == [sent_image]
    assert call["prompt"].startswith(DEFAULT_PROMPT)
    assert "Caption: A player reacts during the review." in call["prompt"]

    row = output["image_embeddings"][0]
    assert row["vision_input"] is True
    assert row["credit"] == "Jane Doe / Example Wire"
    assert output["images"] == [
        {
            "id": "lead",
            "url": "https://images.example.com/lead.jpg",
            "caption": "A player reacts during the review.",
            "credit": "Jane Doe / Example Wire",
        }
    ]
    assert "warnings" not in output


def test_node_falls_back_to_text_with_a_warning_when_the_image_cannot_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _load(**_kwargs: Any) -> ModelImage:
        raise ImageInputError("The data is not an image in a supported format.")

    recorder = _patch_node_dependencies(monkeypatch, load_image=_load)

    output = run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    assert len(recorder.calls) == 1
    call = recorder.calls[0]
    assert call["images"] is None
    assert call["prompt"].startswith(TEXT_ONLY_PROMPT)
    assert output["image_embeddings"][0]["vision_input"] is False
    assert output["warnings"] == [
        "Image at index 0 was described from its text only: "
        "The data is not an image in a supported format."
    ]


def test_saved_text_only_default_prompt_is_replaced_when_the_image_is_attached() -> None:
    assert resolve_prompt(TEXT_ONLY_PROMPT, image_attached=True) == DEFAULT_PROMPT
    assert resolve_prompt("", image_attached=True) == DEFAULT_PROMPT
    assert resolve_prompt(None, image_attached=False) == TEXT_ONLY_PROMPT
    assert resolve_prompt("Describe the mood.", image_attached=True) == "Describe the mood."
    assert resolve_prompt("Describe the mood.", image_attached=False) == "Describe the mood."


def test_node_metadata_default_prompt_matches_the_code() -> None:
    metadata_path = Path(node_module.__file__).with_name("metadata.json")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert metadata["defaultParams"]["prompt"] == DEFAULT_PROMPT


class _ImageRefusingLLM(_RecordingLLM):
    """Fails every call that carries an image; answers text-only calls."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def __call__(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        if kwargs.get("images"):
            raise self.error
        return "A caption-based description."


def _wrapped(error: Exception) -> Exception:
    """The shape ``call_llm`` raises: a wrapper whose cause is the provider error."""
    try:
        raise Exception(f"LLM call failed after 3 attempts: {error}") from error
    except Exception as wrapped:
        return wrapped


class BadRequestError(Exception):
    """Stands in for a provider error class."""


_SENT_IMAGE = ModelImage(media_type="image/jpeg", data=b"\xff\xd8jpeg", width=10, height=10)


def test_failed_image_call_falls_back_to_one_text_only_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    recorder = _ImageRefusingLLM(_wrapped(BadRequestError("model does not accept image input")))
    monkeypatch.setattr(node_module, "call_llm", recorder)

    output = run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    assert [call["images"] for call in recorder.calls] == [[_SENT_IMAGE], None]
    assert recorder.calls[0]["prompt"].startswith(DEFAULT_PROMPT)
    assert recorder.calls[1]["prompt"].startswith(TEXT_ONLY_PROMPT)
    assert "Caption: A player reacts during the review." in recorder.calls[1]["prompt"]
    row = output["image_embeddings"][0]
    assert row["generated_text"] == "A caption-based description."
    assert row["vision_input"] is False
    assert output["warnings"] == [
        "Image at index 0: image description failed (BadRequestError); described from text only."
    ]


def test_text_only_fallback_keeps_a_custom_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    recorder = _ImageRefusingLLM(RuntimeError("no images"))
    monkeypatch.setattr(node_module, "call_llm", recorder)

    run_embed_images({"prompt": "Describe the mood."}, {"node-2": dict(_IMAGE_INPUT)})

    assert [call["prompt"].split("\n")[0] for call in recorder.calls] == [
        "Describe the mood.",
        "Describe the mood.",
    ]


def test_warnings_carry_the_error_class_and_no_provider_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    secret_message = "api_key=sk-test-123 Basic dXNlcjpwYXNz"
    calls: list[dict[str, Any]] = []

    def _failing_llm(**kwargs: Any) -> str:
        calls.append(kwargs)
        raise _wrapped(BadRequestError(secret_message))

    monkeypatch.setattr(node_module, "call_llm", _failing_llm)

    output = run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    assert len(calls) == 2
    warnings = output["warnings"]
    assert warnings == [
        "Image at index 0: image description failed (BadRequestError); "
        "the text-only retry failed too.",
        "Image at index 0: the description model call failed (BadRequestError).",
        "1 of 1 image(s) got no description, so they were not embedded.",
    ]
    for warning in warnings:
        for fragment in ("sk-test-123", "dXNlcjpwYXNz", "api_key", "Basic"):
            assert fragment not in warning


class _RecordingEmbedder:
    """Stands in for ``embed_texts_for_model_config`` and records the texts it embeds."""

    def __init__(self) -> None:
        self.texts: list[list[str]] = []

    def __call__(
        self, _session: Any, *, project_id: int, model_config_id: str, texts: list[str]
    ) -> Any:
        self.texts.append(list(texts))
        return SimpleNamespace(
            batch_error=None,
            provider_model_id="embed-model",
            items=[
                SimpleNamespace(vector=[float(len(text)), 0.5], error_message=None)
                for text in texts
            ],
        )


def test_node_stores_no_description_and_no_vector_when_every_call_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    embedder = _RecordingEmbedder()
    monkeypatch.setattr(node_module, "embed_texts_for_model_config", embedder)
    calls: list[dict[str, Any]] = []

    def _failing_llm(**kwargs: Any) -> str:
        calls.append(kwargs)
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(node_module, "call_llm", _failing_llm)

    output = run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    assert [call["images"] for call in calls] == [[_SENT_IMAGE], None]
    row = output["image_embeddings"][0]
    assert row["generated_text"] == ""
    assert row["embedding"] == []
    assert row["embedding_dimensions"] == 0
    assert row["description_error"] == "RuntimeError"
    assert "embedding_error" not in row
    assert row["vision_input"] is False
    assert embedder.texts == []
    assert output["images"][0]["id"] == "lead"
    assert output["warnings"] == [
        "Image at index 0: image description failed (RuntimeError); "
        "the text-only retry failed too.",
        "Image at index 0: the description model call failed (RuntimeError).",
        "1 of 1 image(s) got no description, so they were not embedded.",
    ]


def test_provider_error_text_is_not_stored_or_warned(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    marker = "SECRET-MARKER-xyz"

    def _failing_llm(**_kwargs: Any) -> str:
        raise _wrapped(BadRequestError(f"request req-1 refused for account {marker}"))

    monkeypatch.setattr(node_module, "call_llm", _failing_llm)

    output = run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    serialized = json.dumps(output)
    assert marker not in serialized
    assert "req-1" not in serialized
    assert output["image_embeddings"][0]["description_error"] == "BadRequestError"


@pytest.mark.parametrize(
    ("error_class", "stored"),
    [("RateLimitError", "RateLimitError"), (None, "Embedding failed.")],
)
def test_embedding_error_of_an_image_names_the_error_class_only(
    monkeypatch: pytest.MonkeyPatch, error_class: str | None, stored: str
) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    marker = "SECRET-MARKER-xyz"
    item = SimpleNamespace(
        vector=None, error_message=f"refused for account {marker}", error_class=error_class
    )
    monkeypatch.setattr(
        node_module,
        "embed_texts_for_model_config",
        lambda *_args, **_kwargs: SimpleNamespace(
            batch_error=None, provider_model_id="embed-model", items=[item]
        ),
    )

    output = run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    assert marker not in json.dumps(output)
    assert output["image_embeddings"][0]["embedding_error"] == stored


def test_failed_embedding_call_raises_the_error_class_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    marker = "SECRET-MARKER-xyz"

    def _refuse(**_kwargs: Any) -> Any:
        raise BadRequestError(f"request req-1 refused for account {marker}")

    monkeypatch.setattr("backfield_ai.embeddings.litellm.embedding", _refuse)
    monkeypatch.setattr(
        node_module,
        "embed_texts_for_model_config",
        lambda _session, *, texts, **_kwargs: embed_texts_sync(
            litellm_model="openai/embed-model", texts=texts, api_key="sk-test", track_attempt=False
        ),
    )

    with pytest.raises(EmbeddingConfigurationError) as raised:
        run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    assert marker not in str(raised.value)
    assert str(raised.value) == "The embedding call failed (BadRequestError)."


def test_only_described_images_are_embedded(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    embedder = _RecordingEmbedder()
    monkeypatch.setattr(node_module, "embed_texts_for_model_config", embedder)

    def _llm(**kwargs: Any) -> str:
        if "Caption: A broken frame." in kwargs["prompt"]:
            raise RuntimeError("model unavailable")
        return "A crowd stands in the rain."

    monkeypatch.setattr(node_module, "call_llm", _llm)
    inputs = {
        "text": "Fans waited outside the stadium.",
        "images": [
            {
                "id": "broken",
                "url": "https://images.example.com/a.jpg",
                "caption": "A broken frame.",
            },
            {"id": "crowd", "url": "https://images.example.com/b.jpg", "caption": "The crowd."},
        ],
    }

    output = run_embed_images({}, {"node-2": inputs})

    assert embedder.texts == [["A crowd stands in the rain."]]
    failed, described = output["image_embeddings"]
    assert failed["id"] == "broken"
    assert failed["generated_text"] == ""
    assert failed["embedding"] == []
    assert failed["description_error"] == "RuntimeError"
    assert described["id"] == "crowd"
    assert described["generated_text"] == "A crowd stands in the rain."
    assert described["embedding"] == [float(len("A crowd stands in the rain.")), 0.5]
    assert described["embedding_model"] == "embed-model"
    assert "description_error" not in described
    assert output["warnings"][-1] == (
        "1 of 2 image(s) got no description, so they were not embedded."
    )


def test_failure_fields_from_an_earlier_run_are_not_carried_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_node_dependencies(monkeypatch, load_image=lambda **_kwargs: _SENT_IMAGE)
    embedder = _RecordingEmbedder()
    monkeypatch.setattr(node_module, "embed_texts_for_model_config", embedder)
    earlier_row = {
        **_IMAGE_INPUT["images"][0],
        "generated_text": "",
        "description_error": "RuntimeError",
        "embedding_error": "Embedding failed.",
    }

    output = run_embed_images({}, {"node-2": {**_IMAGE_INPUT, "images": [earlier_row]}})

    row = output["image_embeddings"][0]
    assert "description_error" not in row
    assert "embedding_error" not in row
    assert row["generated_text"] == "A player in a gray uniform kneels on the infield grass."
    assert embedder.texts == [["A player in a gray uniform kneels on the infield grass."]]
    assert "warnings" not in output


def test_no_retry_when_no_image_was_attached(monkeypatch: pytest.MonkeyPatch) -> None:
    def _load(**_kwargs: Any) -> ModelImage:
        raise ImageInputError("The data is not an image in a supported format.")

    _patch_node_dependencies(monkeypatch, load_image=_load)
    calls: list[dict[str, Any]] = []

    def _failing_llm(**kwargs: Any) -> str:
        calls.append(kwargs)
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(node_module, "call_llm", _failing_llm)

    output = run_embed_images({}, {"node-2": dict(_IMAGE_INPUT)})

    assert [call["images"] for call in calls] == [None]
    assert output["image_embeddings"][0]["vision_input"] is False
