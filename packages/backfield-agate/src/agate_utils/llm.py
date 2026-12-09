"""LLM entry point for Agate nodes, Stylebook review, and worker adjudication."""

import os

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


def resolve_project_system_prompt(explicit: str | None = None) -> str | None:
    """Return the project overlay: explicit kwarg, else the bound run-execution prompt."""
    if explicit is not None:
        text = str(explicit).strip()
        return text or None
    from agate_runtime.run_execution import current_project_system_prompt

    return current_project_system_prompt()


def merge_system_messages(
    system_message: str | None,
    project_system_prompt: str | None,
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


def call_llm(
    prompt: str,
    model: str | None = None,
    system_message: str | None = None,
    force_json: bool = True,
    max_retries: int = 3,
    temperature: float = 0.0,
    max_tokens: int | None = None,
    openai_api_key: str | None = None,
    anthropic_api_key: str | None = None,
    gemini_api_key: str | None = None,
    openrouter_api_key: str | None = None,
    azure_api_key: str | None = None,
    azure_api_base: str | None = None,
    project_system_prompt: str | None = None,
    timeout: float = 300.0,
    *,
    model_config_id: str | None = None,
    allow_max_tokens_bump: bool = True,
    reasoning_effort: str | None = None,
) -> str:
    """Call an LLM through LiteLLM with exponential-backoff retries.

    Every call goes through ``backfield_ai.agate_llm_bridge.call_llm_tracked_sync``, which
    records each attempt when an LLM tracking context is attached (Agate runs, Stylebook
    review runs).

    Args:
        prompt: The prompt to send to the LLM.
        model: Model id (e.g. ``gpt-6-luna``, ``claude-sonnet-4-5-20250929``). Defaults to
            ``DEFAULT_MODEL`` or ``backfield_ai.constants.DEFAULT_LLM_MODEL``.
        system_message: Task system message; a default is used when omitted.
        force_json: Ask for and clean a JSON response (default True).
        max_retries: Maximum attempts for transient failures (default 3).
        temperature: Sampling temperature, adjusted per model in ``backfield_ai.completion``.
        max_tokens: Optional output cap; None lets the provider or model default apply.
        openai_api_key / anthropic_api_key / gemini_api_key / openrouter_api_key /
            azure_api_key / azure_api_base: Provider credentials. Outside Agate runs, missing
            values fall back to the matching environment variables.
        project_system_prompt: Project overlay appended after ``system_message``; defaults to
            the bound run-execution prompt.
        timeout: Request timeout in seconds (default 300).
        model_config_id: Backfield AI catalog row id, resolved for Agate runs and recorded.
        allow_max_tokens_bump: Retry once with a larger budget when output is cut off.
        reasoning_effort: Optional ``reasoning_effort`` override.

    Raises:
        ValueError: If the prompt is empty or no API key is available for the model.
        Exception: If the LLM call fails after all retries.
    """
    if not prompt:
        raise ValueError("Prompt cannot be empty")

    from agate_runtime.run_execution import current_run_id
    from backfield_ai.agate_llm_bridge import call_llm_tracked_sync

    if not current_run_id():
        openai_api_key = openai_api_key or os.getenv("OPENAI_API_KEY")
        anthropic_api_key = anthropic_api_key or os.getenv("ANTHROPIC_API_KEY")
        gemini_api_key = gemini_api_key or os.getenv("GEMINI_API_KEY")
        openrouter_api_key = openrouter_api_key or os.getenv("OPENROUTER_API_KEY")
        azure_api_key = azure_api_key or os.getenv("AZURE_API_KEY")
        azure_api_base = azure_api_base or os.getenv("AZURE_API_BASE")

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
