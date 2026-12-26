"""EmbedImages node — a description of each image from a vision model, then an embedding."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agate_utils.llm import call_llm
from backfield_ai.embeddings import EmbeddingConfigurationError, embed_texts_for_model_config
from backfield_ai.image_input import ImageInputError, ModelImage, load_model_image
from sqlmodel import Session

from agate_nodes.embed_images.descriptions import (
    build_description_prompt,
    image_text_fields,
    resolve_prompt,
)
from agate_nodes.embed_images.images import (
    extract_images,
    find_article_text,
    flatten_input,
    image_credit,
    resolve_image_id,
)


def _resolve_description_model(params: dict[str, Any], project_id: int) -> tuple[str, str | None]:
    config_id: str | None = None
    for key in (
        "descriptionAiModelConfigId",
        "description_ai_model_config_id",
        "visionAiModelConfigId",
        "vision_ai_model_config_id",
    ):
        raw = params.get(key)
        if isinstance(raw, str) and raw.strip():
            config_id = raw.strip()
            break

    model_str = ""
    for key in ("descriptionModel", "description_model", "visionModel", "vision_model"):
        raw = params.get(key)
        if isinstance(raw, str) and raw.strip():
            model_str = raw.strip()
            break

    if not config_id:
        if model_str:
            return model_str, None
        raise EmbeddingConfigurationError(
            "Embed Images requires a description model. Choose one in the node settings."
        )

    from backfield_ai.model_resolve import resolve_place_extract_litellm_model
    from backfield_db.session import get_engine

    class _DescriptionParams:
        model = model_str
        aiModelConfigId = config_id

    with Session(get_engine()) as session:
        resolved = resolve_place_extract_litellm_model(session, project_id, _DescriptionParams())
    return resolved, config_id


def _resolve_embedding_model_config_id(params: dict[str, Any], project_id: int) -> str:
    for key in ("embeddingAiModelConfigId", "embedding_ai_model_config_id", "aiModelConfigId"):
        raw = params.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()

    from backfield_ai.model_resolve import resolve_semantic_embedding_model_config_id
    from backfield_db.session import get_engine

    with Session(get_engine()) as session:
        return resolve_semantic_embedding_model_config_id(session, project_id)


def _load_image_for_model(image_obj: dict[str, Any]) -> tuple[ModelImage | None, str | None]:
    """Return the size-bounded image to send to the model, or None and the reason it failed."""
    url = image_obj.get("url")
    base64_data = image_obj.get("base64")
    try:
        model_image = load_model_image(
            url=url if isinstance(url, str) else None,
            base64_data=base64_data if isinstance(base64_data, str) else None,
        )
    except ImageInputError as exc:
        return None, str(exc)
    return model_image, None


def _error_class(exc: BaseException) -> str:
    """Name a failed call by its error class only, never by its message.

    ``call_llm`` wraps the provider error ("LLM call failed after N attempts: ..."), so the class
    of the original error comes from ``__cause__`` when there is one. Provider messages can quote
    keys, URLs, or the request, so a warning carries none of their text.
    """
    root = exc.__cause__ if exc.__cause__ is not None else exc
    return type(root).__name__


def _call_description_model(
    prompt: str,
    *,
    model: str,
    model_config_id: str | None,
    image: ModelImage | None,
) -> str:
    return call_llm(
        prompt=prompt,
        model=model,
        force_json=False,
        model_config_id=model_config_id,
        images=[image] if image is not None else None,
    )


@dataclass(frozen=True)
class _DescriptionOutcome:
    """The description of one image, or the error class when every call failed."""

    text: str | None
    vision_input: bool
    warnings: list[str] = field(default_factory=list)
    error_class: str | None = None


def _describe_with_text_fallback(
    *,
    image_prompt: str,
    text_prompt: str,
    model_image: ModelImage | None,
    model: str,
    model_config_id: str | None,
    index: int,
) -> _DescriptionOutcome:
    """Describe one image; when the call with the image fails, describe it from text once more.

    The outcome says whether the image was part of the request that produced the description,
    and carries any warnings. A model that cannot read images then still gets the caption-based
    description it wrote before images were sent. When no image could be attached, there is one
    text-only call and no retry. When every call fails, there is no description: the outcome
    carries the error class of the last call only, so that no provider text is stored.
    """
    image_failure: str | None = None
    if model_image is not None:
        try:
            text = _call_description_model(
                image_prompt, model=model, model_config_id=model_config_id, image=model_image
            )
            return _DescriptionOutcome(text=text, vision_input=True)
        except Exception as exc:
            image_failure = _error_class(exc)
    try:
        text = _call_description_model(
            text_prompt, model=model, model_config_id=model_config_id, image=None
        )
    except Exception as exc:
        error_class = _error_class(exc)
        warnings: list[str] = []
        if image_failure is not None:
            warnings.append(
                f"Image at index {index}: image description failed ({image_failure}); "
                "the text-only retry failed too."
            )
        warnings.append(
            f"Image at index {index}: the description model call failed ({error_class})."
        )
        return _DescriptionOutcome(
            text=None, vision_input=False, warnings=warnings, error_class=error_class
        )
    if image_failure is not None:
        return _DescriptionOutcome(
            text=text,
            vision_input=False,
            warnings=[
                f"Image at index {index}: image description failed ({image_failure}); "
                "described from text only."
            ],
        )
    return _DescriptionOutcome(text=text, vision_input=False)


def _description_failed_row(item: dict[str, Any], embedding_config_id: str) -> dict[str, Any]:
    """The row for an image with no description: nothing was embedded, so it has no vector."""
    return {
        **item,
        "embedding": [],
        "embedding_model": None,
        "embedding_dimensions": 0,
        "embedding_ai_model_config_id": embedding_config_id,
    }


def run_embed_images(params: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    flattened = flatten_input(inputs if isinstance(inputs, dict) else {})
    images = extract_images(flattened)

    article_text = find_article_text(flattened)

    if not images:
        return {
            "image_embeddings": [],
            "warnings": [
                (
                    "No images found in upstream input. Expected an images array "
                    "or objects with url or base64."
                )
            ],
        }

    from agate_runtime.run_execution import current_project_id

    project_id = current_project_id()
    if project_id is None:
        raise RuntimeError(
            "Embed Images requires a bound project "
            "(run inside the Agate worker with a project)."
        )

    description_model, description_config_id = _resolve_description_model(params, project_id)
    embedding_config_id = _resolve_embedding_model_config_id(params, project_id)

    prepared: list[dict[str, Any]] = []
    warnings: list[str] = []

    for index, image_obj in enumerate(images):
        if not isinstance(image_obj, dict):
            raise ValueError(f"Image at index {index} is not an object.")
        image_input = image_obj.get("url") or image_obj.get("base64")
        if not isinstance(image_input, str) or not image_input.strip():
            raise ValueError(f"Image at index {index} must have a url or base64 field.")

        model_image, image_error = _load_image_for_model(image_obj)
        if image_error:
            warnings.append(
                f"Image at index {index} was described from its text only: {image_error}"
            )

        caption, alt, existing_description = image_text_fields(image_obj)

        prompt_inputs: dict[str, Any] = {
            "caption": caption,
            "alt": alt,
            "description": existing_description,
            "article_text": article_text,
        }
        image_prompt = build_description_prompt(
            resolve_prompt(params.get("prompt"), image_attached=True), **prompt_inputs
        )
        text_prompt = build_description_prompt(
            resolve_prompt(params.get("prompt"), image_attached=False), **prompt_inputs
        )

        outcome = _describe_with_text_fallback(
            image_prompt=image_prompt,
            text_prompt=text_prompt,
            model_image=model_image,
            model=description_model,
            model_config_id=description_config_id,
            index=index,
        )
        warnings.extend(outcome.warnings)

        result_data = dict(image_obj)
        # Failure fields belong to this run; an input row from an earlier run may carry them.
        result_data.pop("description_error", None)
        result_data.pop("embedding_error", None)
        image_id = resolve_image_id(image_obj)
        result_data["id"] = image_id
        result_data["image_id"] = image_id
        # A failed description keeps an empty ``generated_text`` so that every row has the
        # same keys; ``description_error`` holds the error class only.
        result_data["generated_text"] = (outcome.text or "").strip()
        result_data["description_model"] = description_model
        result_data["vision_input"] = outcome.vision_input
        if outcome.error_class is not None:
            result_data["description_error"] = outcome.error_class
        credit = image_credit(image_obj)
        if credit:
            result_data["credit"] = credit
        if description_config_id:
            result_data["description_ai_model_config_id"] = description_config_id
        prepared.append(result_data)

    # Only the images with a description are embedded; a failed description is never embedded.
    described = [item for item in prepared if "description_error" not in item]
    vector_items: list[Any] = []
    embedding_model: str | None = None
    if described:
        batch = embed_texts_for_model_config(
            None,
            project_id=project_id,
            model_config_id=embedding_config_id,
            texts=[item["generated_text"] for item in described],
        )
        if batch.batch_error:
            # The run stores this text, so it names the error class and no provider text.
            raise EmbeddingConfigurationError(
                f"The embedding call failed ({batch.batch_error_class or 'unknown error'})."
            )
        vector_items = list(batch.items)
        embedding_model = batch.provider_model_id

    results: list[dict[str, Any]] = []
    described_index = 0
    for item in prepared:
        if "description_error" in item:
            results.append(_description_failed_row(item, embedding_config_id))
            continue
        vector_item = vector_items[described_index] if described_index < len(vector_items) else None
        described_index += 1
        if vector_item is None or vector_item.vector is None:
            error_class = vector_item.error_class if vector_item else None
            results.append(
                {
                    **item,
                    "embedding": [],
                    "embedding_model": embedding_model,
                    "embedding_dimensions": 0,
                    "embedding_ai_model_config_id": embedding_config_id,
                    "embedding_error": error_class or "Embedding failed.",
                }
            )
            continue

        vector = list(vector_item.vector)
        dimensions = len(vector)
        results.append(
            {
                **item,
                "embedding": vector,
                "embedding_model": embedding_model,
                "embedding_dimensions": dimensions,
                "embedding_ai_model_config_id": embedding_config_id,
            }
        )

    substrate_images = [
        {
            "id": row.get("id") or row.get("image_id"),
            "url": row.get("url"),
            "caption": row.get("caption"),
            "credit": row.get("credit"),
        }
        for row in results
        if isinstance(row.get("url"), str) and row["url"].strip()
    ]

    failed_descriptions = len(prepared) - len(described)
    if failed_descriptions:
        warnings.append(
            f"{failed_descriptions} of {len(prepared)} image(s) got no description, "
            "so they were not embedded."
        )

    output: dict[str, Any] = {"image_embeddings": results}
    if substrate_images:
        output["images"] = substrate_images
    if warnings:
        output["warnings"] = warnings
    return output
