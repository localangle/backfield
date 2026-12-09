"""Article Metadata node — LLM article classification with category, rationale, confidence."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

from agate_runtime.context import AgateEnvContext
from agate_utils.llm import call_llm
from agate_utils.text_chunking import (
    ARTICLE_METADATA_PROMPT_TOKENS,
    TRANSIENT_CHUNK_ENVELOPE_KEY,
)
from backfield_ai.constants import DEFAULT_LLM_MODEL
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agate_nodes.article_metadata.category_labels import (
    build_category_retry_suffix,
    is_invalid_category_error,
)
from agate_nodes.article_metadata.composer import (
    compose_article_metadata_prompt,
    flatten_input,
    load_package_file,
    resolve_text,
)
from agate_nodes.article_metadata.parse import (
    MissingMetadataFieldsError,
    build_missing_fields_retry_suffix,
    normalize_llm_json_payload,
    parse_article_metadata_response,
    parse_multi_value_metadata_response,
)
from agate_nodes.article_metadata.presets import (
    is_multi_value_preset,
    multi_value_list_key,
    normalize_prompt_preset,
    preset_output_format_relpath,
    preset_prompt_relpath,
    resolve_meta_type,
)
from agate_nodes.extraction.prompt_text import truncate_flattened_for_prompt
from agate_nodes.extraction.shared_llm import llm_attempt_timeout

logger = logging.getLogger(__name__)

TASK_SOFT_TIME_LIMIT = int(os.getenv("TASK_SOFT_TIME_LIMIT", "1500"))
CELERY_TIMEOUT_BUFFER = 300
_ARTICLE_METADATA_SYSTEM_MESSAGE = (
    "You are a specialized AI assistant for classifying news articles. "
    "Return only valid JSON. Every category or subject value must be copied verbatim "
    "from the allowed slug list in the user prompt — no synonyms, rewordings, "
    "reordered compound labels, or invented labels."
)


def _correction_suffix(exc: ValueError, allowed_categories: list[str]) -> str | None:
    """The corrective prompt addition for an answer worth one retry, or None to fail."""
    if is_invalid_category_error(exc):
        return build_category_retry_suffix(str(exc), allowed_categories)
    if isinstance(exc, MissingMetadataFieldsError):
        return build_missing_fields_retry_suffix(exc.missing_fields)
    return None


class ArticleMetadataInput(BaseModel):
    model_config = ConfigDict(extra="allow")


class ArticleMetadataParams(BaseModel):
    model: str = Field(default=DEFAULT_LLM_MODEL)
    aiModelConfigId: str | None = Field(default=None)
    prompt_preset: str = Field(default="subject")
    meta_type: str = Field(default="")
    prompt: str = Field(default="")
    llmTimeout: int = Field(default=600, ge=60, le=1800)

    @model_validator(mode="after")
    def _coerce_empty_model_string(self) -> ArticleMetadataParams:
        if not (self.model or "").strip():
            return self.model_copy(update={"model": DEFAULT_LLM_MODEL})
        return self


class ArticleMetadataOutput(BaseModel):
    model_config = ConfigDict(extra="allow")

    text: str
    article_metadata: dict[str, Any]


class ArticleMetadataNode:
    name = "ArticleMetadata"
    version = "0.1.0"
    category = "enrichment"

    Input = ArticleMetadataInput
    Output = ArticleMetadataOutput
    Params = ArticleMetadataParams

    def _resolve_prompt_template(self, params: ArticleMetadataParams) -> tuple[str, str]:
        preset_id = normalize_prompt_preset(params.prompt_preset)
        custom = params.prompt.strip()
        if preset_id == "custom":
            if not custom:
                raise ValueError("Custom preset requires prompt text on the Prompt tab.")
            return preset_id, custom

        if custom:
            return preset_id, custom

        relpath = preset_prompt_relpath(preset_id)
        if relpath is None:
            raise ValueError(f"No bundled prompt for preset {preset_id!r}.")
        return preset_id, load_package_file(relpath)

    def _build_article_metadata_block(
        self,
        *,
        response_data: Any,
        preset_id: str,
        resolved_meta_type: str,
        allowed_categories: list[str],
        fallback_to_other: bool,
    ) -> dict[str, Any]:
        if is_multi_value_preset(preset_id):
            parsed_items = parse_multi_value_metadata_response(
                response_data,
                allowed_categories=allowed_categories,
                fallback_to_other=fallback_to_other,
            )
            primary = parsed_items[0]
            list_key = multi_value_list_key(preset_id)
            items_payload = [
                {
                    "category": item.category,
                    "rationale": item.rationale,
                    "confidence": item.confidence,
                }
                for item in parsed_items
            ]
            return {
                "meta_type": resolved_meta_type,
                "category": primary.category,
                "rationale": primary.rationale,
                "confidence": primary.confidence,
                list_key: items_payload,
                "prompt_preset": preset_id,
            }

        parsed = parse_article_metadata_response(
            response_data,
            allowed_categories=allowed_categories,
            fallback_to_other=fallback_to_other,
        )
        metadata_block: dict[str, Any] = {
            "meta_type": resolved_meta_type,
            "category": parsed.category,
            "rationale": parsed.rationale,
            "confidence": parsed.confidence,
            "prompt_preset": preset_id,
        }
        if preset_id == "subject":
            metadata_block["subject"] = parsed.category
        return metadata_block

    async def run(
        self,
        inp: ArticleMetadataInput,
        params: ArticleMetadataParams,
        ctx: AgateEnvContext,
    ) -> ArticleMetadataOutput:
        start_time = time.time()
        input_dict = inp.model_dump()
        flattened = flatten_input(input_dict)
        text = resolve_text(flattened)
        prompt_flattened, _truncated = truncate_flattened_for_prompt(
            flattened,
            max_tokens=ARTICLE_METADATA_PROMPT_TOKENS,
        )

        preset_id, prompt_template = self._resolve_prompt_template(params)
        resolved_meta_type = resolve_meta_type(
            preset_id,
            custom_meta_type=params.meta_type,
        )
        output_format = load_package_file(preset_output_format_relpath(preset_id))
        prompt, allowed_categories = compose_article_metadata_prompt(
            prompt_template=prompt_template,
            flattened=prompt_flattened,
            output_format_json=output_format,
            preset_id=preset_id,
        )

        elapsed_time = time.time() - start_time
        max_safe_runtime = TASK_SOFT_TIME_LIMIT - CELERY_TIMEOUT_BUFFER
        if elapsed_time > max_safe_runtime:
            raise TimeoutError(
                f"Node exceeded safe runtime limit ({max_safe_runtime}s) before LLM call"
            )
        remaining_safe_time = max_safe_runtime - elapsed_time
        effective_timeout = min(params.llmTimeout, remaining_safe_time)
        if effective_timeout < 60:
            raise TimeoutError(
                "Insufficient time remaining "
                f"({effective_timeout:.1f}s) for Article Metadata LLM call"
            )

        resolved_model = params.model
        from agate_runtime.run_execution import current_project_id

        project_id = current_project_id()
        if project_id is not None:
            try:
                from backfield_ai.model_resolve import resolve_place_extract_litellm_model
                from backfield_db.session import get_engine
                from sqlmodel import Session

                with Session(get_engine()) as res_sess:
                    resolved_model = resolve_place_extract_litellm_model(
                        res_sess,
                        project_id,
                        params,
                    )
            except Exception as exc:
                logger.warning(
                    "[ArticleMetadata] could not resolve catalog AI model; using legacy id: %s",
                    exc,
                )

        raw_mc = getattr(params, "aiModelConfigId", None)
        model_config_id = str(raw_mc).strip() if raw_mc else None

        async def call_metadata_llm(prompt_text: str) -> str:
            return await asyncio.wait_for(
                asyncio.to_thread(
                    call_llm,
                    prompt=prompt_text,
                    model=resolved_model,
                    system_message=_ARTICLE_METADATA_SYSTEM_MESSAGE,
                    force_json=True,
                    temperature=0.0,
                    timeout=llm_attempt_timeout(effective_timeout),
                    openai_api_key=ctx.get_api_key("OPENAI_API_KEY"),
                    anthropic_api_key=ctx.get_api_key("ANTHROPIC_API_KEY"),
                    gemini_api_key=ctx.get_api_key("GEMINI_API_KEY"),
                    openrouter_api_key=ctx.get_api_key("OPENROUTER_API_KEY"),
                    azure_api_key=ctx.get_api_key("AZURE_API_KEY"),
                    azure_api_base=ctx.get_api_key("AZURE_API_BASE"),
                    project_system_prompt=ctx.project_system_prompt,
                    model_config_id=model_config_id,
                ),
                timeout=effective_timeout,
            )

        current_prompt = prompt
        try:
            response_text = await call_metadata_llm(current_prompt)
        except TimeoutError as exc:
            raise TimeoutError(
                f"Article Metadata LLM call exceeded its total time budget "
                f"of {effective_timeout}s"
            ) from exc

        try:
            response_data = normalize_llm_json_payload(json.loads(response_text))
        except json.JSONDecodeError as exc:
            preview = (response_text or "")[:800]
            raise ValueError(
                "Failed to parse LLM response as article metadata: "
                f"{exc}. Preview: {preview!r}"
            ) from exc

        def build_metadata(*, fallback_to_other: bool) -> dict[str, Any]:
            return self._build_article_metadata_block(
                response_data=response_data,
                preset_id=preset_id,
                resolved_meta_type=resolved_meta_type,
                allowed_categories=allowed_categories,
                fallback_to_other=fallback_to_other,
            )

        try:
            article_metadata = build_metadata(fallback_to_other=False)
        except ValueError as exc:
            correction = _correction_suffix(exc, allowed_categories)
            if correction is None:
                raise
            logger.warning(
                "[ArticleMetadata] unusable answer on first pass; retrying LLM (%s)",
                exc,
            )
            current_prompt = current_prompt + correction
            try:
                response_text = await call_metadata_llm(current_prompt)
            except TimeoutError as retry_exc:
                raise TimeoutError(
                    f"Article Metadata LLM call exceeded its total time budget "
                    f"of {effective_timeout}s"
                ) from retry_exc
            try:
                response_data = normalize_llm_json_payload(json.loads(response_text))
            except json.JSONDecodeError as retry_exc:
                preview = (response_text or "")[:800]
                raise ValueError(
                    "Failed to parse LLM response as article metadata: "
                    f"{retry_exc}. Preview: {preview!r}"
                ) from retry_exc
            try:
                article_metadata = build_metadata(fallback_to_other=False)
            except ValueError as retry_exc:
                if not is_invalid_category_error(retry_exc):
                    raise
                logger.warning(
                    "[ArticleMetadata] invalid category after retry; falling back to other (%s)",
                    retry_exc,
                )
                article_metadata = build_metadata(fallback_to_other=True)

        output_data: dict[str, Any] = dict(flattened)
        output_data.pop(TRANSIENT_CHUNK_ENVELOPE_KEY, None)
        output_data["text"] = text
        output_data["article_metadata"] = article_metadata

        return ArticleMetadataOutput(**output_data)
