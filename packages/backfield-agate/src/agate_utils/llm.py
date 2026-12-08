"""LLM utilities for calling OpenAI, Anthropic, and Gemini APIs."""

import anthropic
import time
import os
import base64
from openai import OpenAI
from typing import Optional, Union

# Anthropic Messages API requires ``max_tokens``. Used only for the non-LiteLLM ``call_llm`` path
# when the caller does not pass ``max_tokens`` (worker runs omit it and use LiteLLM defaults).
ANTHROPIC_MESSAGES_MAX_TOKENS_FALLBACK = 128_000

_DEFAULT_JSON_SYSTEM_MESSAGE = (
    "You are a helpful assistant that returns only structured JSON output."
)
_DEFAULT_PLAIN_SYSTEM_MESSAGE = (
    "You are a helpful assistant that returns direct, concise responses "
    "without markdown formatting or explanations."
)


def default_system_message(*, force_json: bool) -> str:
    """Baseline system role when a call site does not supply ``system_message``."""
    return _DEFAULT_JSON_SYSTEM_MESSAGE if force_json else _DEFAULT_PLAIN_SYSTEM_MESSAGE


def resolve_project_system_prompt(explicit: Optional[str] = None) -> Optional[str]:
    """Return the project overlay: explicit kwarg, else the bound run-execution prompt."""
    if explicit is not None:
        text = str(explicit).strip()
        return text or None
    from agate_runtime.run_execution import current_project_system_prompt

    return current_project_system_prompt()


def merge_system_messages(
    system_message: Optional[str],
    project_system_prompt: Optional[str],
    *,
    force_json: bool,
) -> str:
    """Append the project system prompt after the node- or task-specific system message."""
    base = str(system_message or "").strip()
    if not base:
        base = default_system_message(force_json=force_json)
    overlay = str(project_system_prompt or "").strip()
    if not overlay:
        return base
    return f"{base}\n\n{overlay}"


def _get_anthropic_client(api_key: Optional[str] = None, timeout: float = 300.0) -> anthropic.Anthropic:
    """Get or create Anthropic client with provided API key and timeout.
    
    Args:
        api_key: Anthropic API key
        timeout: Request timeout in seconds (default: 300s / 5 minutes)
    """
    if api_key is None:
        raise ValueError("ANTHROPIC_API_KEY must be provided (configure in project settings)")
    
    return anthropic.Anthropic(api_key=api_key, timeout=timeout)


def _get_openai_client(api_key: Optional[str] = None, timeout: float = 300.0) -> OpenAI:
    """Get or create OpenAI client with provided API key and timeout.
    
    Args:
        api_key: OpenAI API key
        timeout: Request timeout in seconds (default: 300s / 5 minutes)
    """
    if api_key is None:
        raise ValueError("OPENAI_API_KEY must be provided (configure in project settings)")
    
    return OpenAI(api_key=api_key, timeout=timeout)


def _clean_json_response(response_text: str) -> str:
    """
    Clean up markdown code blocks from LLM responses.
    
    Args:
        response_text: Raw response text from LLM
        
    Returns:
        Cleaned response text without markdown formatting
    """
    cleaned = response_text.strip()
    
    # Remove markdown code blocks if present
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]  # Remove ```json
    if cleaned.startswith("```"):
        cleaned = cleaned[3:]  # Remove ```
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]  # Remove trailing ```
    
    return cleaned.strip()


def call_llm(
    prompt: str,
    model: Optional[str] = None,
    system_message: Optional[str] = None,
    force_json: bool = True,
    max_retries: int = 3,
    temperature: float = 0.0,
    max_tokens: Optional[int] = None,
    openai_api_key: Optional[str] = None,
    anthropic_api_key: Optional[str] = None,
    gemini_api_key: Optional[str] = None,
    openrouter_api_key: Optional[str] = None,
    azure_api_key: Optional[str] = None,
    azure_api_base: Optional[str] = None,
    project_system_prompt: Optional[str] = None,
    timeout: float = 300.0,
    *,
    model_config_id: Optional[str] = None,
    allow_max_tokens_bump: bool = True,
    reasoning_effort: Optional[str] = None,
) -> str:
    """
    Call an LLM with the given prompt and model with exponential backoff retries.
    
    Args:
        prompt: The prompt to send to the LLM
        model: The model name (e.g., 'gpt-4o-mini', 'claude-sonnet-4-5-20250929').
               Defaults to os.getenv("DEFAULT_MODEL", "gpt-4o-mini")
        system_message: Optional system message. If not provided and force_json is True,
                       uses a default JSON system message.
        force_json: Whether to force JSON output (default: True)
        max_retries: Maximum number of retry attempts (default: 3)
        temperature: Temperature for generation (default: 0.0)
        max_tokens: Optional max completion tokens. Default None omits the parameter so OpenAI /
            LiteLLM use the model/provider default (recommended), except GPT-5.6 models which
            receive an explicit budget in ``completion_text_sync``. Required only when you need an
            explicit cap; legacy Anthropic direct calls use ANTHROPIC_MESSAGES_MAX_TOKENS_FALLBACK.
        openai_api_key: OpenAI API key (required for OpenAI models)
        anthropic_api_key: Anthropic API key (required for Anthropic models)
        gemini_api_key: Gemini API key (Google AI Studio; required for Gemini models)
        openrouter_api_key: OpenRouter API key when using OpenRouter-routed models
        azure_api_key: Azure OpenAI API key when using Azure deployments
        azure_api_base: Azure OpenAI resource endpoint URL when using Azure deployments
        project_system_prompt: Optional project-level system prompt (appended after system_message;
            when omitted, uses ``BACKFIELD_PROJECT_SYSTEM_PROMPT`` in worker runs)
        timeout: Request timeout in seconds (default: 300s / 5 minutes)
        model_config_id: Optional Backfield AI catalog row id for ``backfield_ai_call_record``.
        reasoning_effort: Optional ``reasoning_effort`` for GPT-5 models that wins over the
            default chosen in ``completion_text_sync``. Applied on the worker (LiteLLM) path only.
        
    Returns:
        The LLM response text
        
    Raises:
        ValueError: If prompt is empty or no API key is available for the required provider
        Exception: If the LLM call fails after all retries
    """
    if not prompt:
        raise ValueError("Prompt cannot be empty")

    # Worker runs: route through LiteLLM + optional tracked persistence per attempt.
    from agate_runtime.run_execution import current_run_id

    if current_run_id():
        from backfield_ai.agate_llm_bridge import call_llm_tracked_sync

        return call_llm_tracked_sync(
            prompt=prompt,
            model=model,
            system_message=system_message,
            force_json=force_json,
            max_retries=max_retries,
            temperature=temperature,
            max_tokens=max_tokens,
            openai_api_key=openai_api_key,
            anthropic_api_key=anthropic_api_key,
            gemini_api_key=gemini_api_key,
            openrouter_api_key=openrouter_api_key,
            azure_api_key=azure_api_key,
            azure_api_base=azure_api_base,
            project_system_prompt=project_system_prompt,
            timeout=timeout,
            model_config_id=model_config_id,
            allow_max_tokens_bump=allow_max_tokens_bump,
            reasoning_effort=reasoning_effort,
        )

    # Get model from environment if not specified
    if not model:
        model = os.getenv("DEFAULT_MODEL", "gpt-4o-mini")

    system_message = merge_system_messages(
        system_message,
        resolve_project_system_prompt(project_system_prompt),
        force_json=force_json,
    )

    # Determine which client to use based on model name.
    # OpenAI GPT ids (including Stylebook review, which has no BACKFIELD_RUN_ID) go through
    # completion_text_sync so GPT-5/GPT-6 temperature and reasoning rules stay in one place.
    if model.startswith("gpt") or model.strip().lower().startswith("openai/"):
        from backfield_ai.completion import completion_text_sync

        key = openai_api_key or os.getenv("OPENAI_API_KEY")
        if not key:
            raise ValueError(
                "OPENAI_API_KEY must be provided for OpenAI models "
                "(configure in organization AI integrations or project keys)"
            )
        lm_raw = model.strip()
        lm_model = lm_raw if "/" in lm_raw else f"openai/{lm_raw}"
        messages = [
            {"role": "system", "content": system_message or ""},
            {"role": "user", "content": prompt},
        ]
        for attempt in range(max_retries):
            try:
                result = completion_text_sync(
                    litellm_model=lm_model,
                    messages=messages,
                    api_key=key,
                    max_tokens=max_tokens,
                    temperature=float(temperature),
                    timeout=float(timeout),
                    force_json_response=bool(force_json),
                    allow_max_tokens_bump=allow_max_tokens_bump,
                    reasoning_effort=reasoning_effort,
                )
                response_text = result.text.strip()
                return _clean_json_response(response_text) if force_json else response_text
            except Exception as e:
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    print(f"OpenAI API call failed (attempt {attempt + 1}/{max_retries}): {str(e)}")
                    print(f"Retrying in {wait_time} seconds...")
                    time.sleep(wait_time)
                else:
                    raise Exception(
                        f"OpenAI API call failed after {max_retries} attempts: {str(e)}"
                    ) from e

    elif model.startswith(('claude-', 'claude')):
        # Anthropic model
        client = _get_anthropic_client(anthropic_api_key, timeout=timeout)
        anthropic_max = (
            max_tokens if max_tokens is not None else ANTHROPIC_MESSAGES_MAX_TOKENS_FALLBACK
        )

        for attempt in range(max_retries):
            try:
                response = client.messages.create(
                    model=model,
                    max_tokens=anthropic_max,
                    temperature=temperature,
                    system=system_message,
                    messages=[
                        {"role": "user", "content": prompt}
                    ]
                )
                response_text = response.content[0].text.strip()
                return _clean_json_response(response_text) if force_json else response_text
            except Exception as e:
                if attempt < max_retries - 1:
                    wait_time = 2 ** attempt  # Exponential backoff: 1s, 2s, 4s
                    print(f"Anthropic API call failed (attempt {attempt + 1}/{max_retries}): {str(e)}")
                    print(f"Retrying in {wait_time} seconds...")
                    time.sleep(wait_time)
                else:
                    raise Exception(f"Anthropic API call failed after {max_retries} attempts: {str(e)}")

    elif model.strip().lower().startswith("gemini") or model.strip().lower().startswith("gemini/"):
        from backfield_ai.completion import completion_text_sync

        key = gemini_api_key or os.getenv("GEMINI_API_KEY")
        if not key:
            raise ValueError(
                "GEMINI_API_KEY must be provided for Gemini models "
                "(configure in organization AI integrations or project keys)"
            )
        lm_raw = model.strip()
        lm_model = lm_raw if "/" in lm_raw else f"gemini/{lm_raw}"
        messages = [
            {"role": "system", "content": system_message or ""},
            {"role": "user", "content": prompt},
        ]
        for attempt in range(max_retries):
            try:
                result = completion_text_sync(
                    litellm_model=lm_model,
                    messages=messages,
                    api_key=key,
                    max_tokens=max_tokens,
                    temperature=float(temperature),
                    timeout=float(timeout),
                    force_json_response=bool(force_json),
                )
                response_text = result.text.strip()
                return _clean_json_response(response_text) if force_json else response_text
            except Exception as e:
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    print(f"Gemini API call failed (attempt {attempt + 1}/{max_retries}): {str(e)}")
                    print(f"Retrying in {wait_time} seconds...")
                    time.sleep(wait_time)
                else:
                    raise Exception(f"Gemini API call failed after {max_retries} attempts: {str(e)}") from e

    elif model.strip().lower().startswith("openrouter"):
        from backfield_ai.completion import completion_text_sync

        key = openrouter_api_key or os.getenv("OPENROUTER_API_KEY")
        if not key:
            raise ValueError(
                "OPENROUTER_API_KEY must be provided for OpenRouter models "
                "(configure in organization AI integrations or project keys)"
            )
        lm_raw = model.strip()
        lm_model = lm_raw if lm_raw.lower().startswith("openrouter/") else f"openrouter/{lm_raw}"
        messages = [
            {"role": "system", "content": system_message or ""},
            {"role": "user", "content": prompt},
        ]
        for attempt in range(max_retries):
            try:
                result = completion_text_sync(
                    litellm_model=lm_model,
                    messages=messages,
                    api_key=key,
                    max_tokens=max_tokens,
                    temperature=float(temperature),
                    timeout=float(timeout),
                    force_json_response=bool(force_json),
                )
                response_text = result.text.strip()
                return _clean_json_response(response_text) if force_json else response_text
            except Exception as e:
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    print(f"OpenRouter call failed (attempt {attempt + 1}/{max_retries}): {str(e)}")
                    print(f"Retrying in {wait_time} seconds...")
                    time.sleep(wait_time)
                else:
                    raise Exception(f"OpenRouter call failed after {max_retries} attempts: {str(e)}") from e

    elif model.strip().lower().startswith("azure/"):
        from backfield_ai.completion import completion_text_sync

        key = azure_api_key or os.getenv("AZURE_API_KEY")
        base = (azure_api_base or os.getenv("AZURE_API_BASE") or "").strip()
        if not key:
            raise ValueError(
                "AZURE_API_KEY must be provided for Azure OpenAI models "
                "(configure in organization AI integrations or project keys)"
            )
        if not base:
            raise ValueError(
                "Azure OpenAI requires a resource endpoint URL "
                "(configure in organization AI integrations or project keys)"
            )
        lm_model = model.strip()
        messages = [
            {"role": "system", "content": system_message or ""},
            {"role": "user", "content": prompt},
        ]
        for attempt in range(max_retries):
            try:
                result = completion_text_sync(
                    litellm_model=lm_model,
                    messages=messages,
                    api_key=key,
                    api_base=base,
                    max_tokens=max_tokens,
                    temperature=float(temperature),
                    timeout=float(timeout),
                    force_json_response=bool(force_json),
                )
                response_text = result.text.strip()
                return _clean_json_response(response_text) if force_json else response_text
            except Exception as e:
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    print(f"Azure OpenAI call failed (attempt {attempt + 1}/{max_retries}): {str(e)}")
                    print(f"Retrying in {wait_time} seconds...")
                    time.sleep(wait_time)
                else:
                    raise Exception(
                        f"Azure OpenAI call failed after {max_retries} attempts: {str(e)}"
                    ) from e

    else:
        # Unknown provider id: still use the shared OpenAI/LiteLLM completion boundary.
        from backfield_ai.completion import completion_text_sync

        key = openai_api_key or os.getenv("OPENAI_API_KEY")
        if not key:
            raise ValueError(
                "OPENAI_API_KEY must be provided for OpenAI models "
                "(configure in organization AI integrations or project keys)"
            )
        lm_raw = model.strip()
        lm_model = lm_raw if "/" in lm_raw else f"openai/{lm_raw}"
        messages = [
            {"role": "system", "content": system_message or ""},
            {"role": "user", "content": prompt},
        ]
        for attempt in range(max_retries):
            try:
                result = completion_text_sync(
                    litellm_model=lm_model,
                    messages=messages,
                    api_key=key,
                    max_tokens=max_tokens,
                    temperature=float(temperature),
                    timeout=float(timeout),
                    force_json_response=bool(force_json),
                    allow_max_tokens_bump=allow_max_tokens_bump,
                    reasoning_effort=reasoning_effort,
                )
                response_text = result.text.strip()
                return _clean_json_response(response_text) if force_json else response_text
            except Exception as e:
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    print(f"OpenAI API call failed (attempt {attempt + 1}/{max_retries}): {str(e)}")
                    print(f"Retrying in {wait_time} seconds...")
                    time.sleep(wait_time)
                else:
                    raise Exception(
                        f"OpenAI API call failed after {max_retries} attempts: {str(e)}"
                    ) from e

    # Should never reach here, but for type safety
    raise Exception("Unexpected error in call_llm")


def call_llm_with_image(
    prompt: str,
    image: Union[str, bytes],
    image_format: str = "auto",
    model: Optional[str] = None,
    system_message: Optional[str] = None,
    force_json: bool = True,
    max_retries: int = 3,
    openai_api_key: Optional[str] = None,
    project_system_prompt: Optional[str] = None,
) -> str:
    """
    Call OpenAI LLM with image input (URL or base64 encoded).
    
    Args:
        prompt: Text prompt to send with the image
        image: Image input - can be:
            - URL string (e.g., "https://example.com/image.jpg")
            - Base64 encoded string (e.g., base64 string or "data:image/jpeg;base64,...")
            - Bytes (will be base64 encoded)
            - File path (will be read and base64 encoded)
        image_format: Format hint for the image. If "auto", will try to detect from:
            - URL: from extension or data URI
            - Base64: from data URI prefix
            - Bytes: default to "image/jpeg"
        model: The OpenAI model name (e.g., 'gpt-4.1-mini', 'gpt-4.1').
               Defaults to os.getenv("DEFAULT_MODEL", "gpt-4o-mini")
        system_message: Optional system message. If not provided and force_json is True,
                       uses a default JSON system message.
        force_json: Whether to force JSON output (default: True)
        max_retries: Maximum number of retry attempts (default: 3)
        openai_api_key: OpenAI API key (required)
        project_system_prompt: Optional project-level system prompt (appended after system_message;
            when omitted, uses ``BACKFIELD_PROJECT_SYSTEM_PROMPT`` in worker runs)
        
    Returns:
        The LLM response text
        
    Raises:
        ValueError: If prompt is empty, no API key is available, or model is not an OpenAI model
        Exception: If the LLM call fails after all retries
    """
    if not prompt:
        raise ValueError("Prompt cannot be empty")
    
    # Get model from environment if not specified
    if not model:
        model = os.getenv("DEFAULT_MODEL", "gpt-4o-mini")
    
    # Check if model is an OpenAI model
    if not model.startswith('gpt'):
        raise ValueError(f"Image input is only supported for OpenAI models. Got model: {model}")
    
    system_message = merge_system_messages(
        system_message,
        resolve_project_system_prompt(project_system_prompt),
        force_json=force_json,
    )

    # Combine system message with prompt
    full_prompt = f"{system_message}\n\n{prompt}" if system_message else prompt
    
    # Process image input
    image_url = None
    
    if isinstance(image, bytes):
        # Bytes input - encode to base64
        base64_image = base64.b64encode(image).decode("utf-8")
        # Determine MIME type from image_format or default to jpeg
        if image_format == "auto":
            mime_type = "image/jpeg"
        else:
            mime_type = image_format if "/" in image_format else f"image/{image_format}"
        image_url = f"data:{mime_type};base64,{base64_image}"
    elif isinstance(image, str):
        if image.startswith("http://") or image.startswith("https://"):
            # URL input
            image_url = image
        elif image.startswith("data:image/"):
            # Already in data URI format
            image_url = image
        elif os.path.exists(image):
            # File path - read and encode
            with open(image, "rb") as image_file:
                base64_image = base64.b64encode(image_file.read()).decode("utf-8")
            # Try to determine MIME type from file extension
            if image_format == "auto":
                ext = os.path.splitext(image)[1].lower()
                mime_map = {
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".png": "image/png",
                    ".gif": "image/gif",
                    ".webp": "image/webp"
                }
                mime_type = mime_map.get(ext, "image/jpeg")
            else:
                mime_type = image_format if "/" in image_format else f"image/{image_format}"
            image_url = f"data:{mime_type};base64,{base64_image}"
        else:
            # Assume it's a base64 string (without data URI prefix)
            if image_format == "auto":
                mime_type = "image/jpeg"
            else:
                mime_type = image_format if "/" in image_format else f"image/{image_format}"
            image_url = f"data:{mime_type};base64,{image}"
    else:
        raise ValueError(f"Invalid image input type: {type(image)}. Expected str (URL/path/base64) or bytes.")
    
    # Get OpenAI client (use default timeout for image calls)
    client = _get_openai_client(openai_api_key, timeout=300.0)
    
    for attempt in range(max_retries):
        try:
            response = client.responses.create(
                model=model,
                input=[{
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": full_prompt},
                        {
                            "type": "input_image",
                            "image_url": image_url,
                        },
                    ],
                }],
            )
            response_text = response.output_text.strip()
            return _clean_json_response(response_text) if force_json else response_text
        except Exception as e:
            if attempt < max_retries - 1:
                wait_time = 2 ** attempt  # Exponential backoff: 1s, 2s, 4s
                print(f"OpenAI API call with image failed (attempt {attempt + 1}/{max_retries}): {str(e)}")
                print(f"Retrying in {wait_time} seconds...")
                time.sleep(wait_time)
            else:
                raise Exception(f"OpenAI API call with image failed after {max_retries} attempts: {str(e)}")
    
    # Should never reach here, but for type safety
    raise Exception("Unexpected error in call_llm_with_image")

