"""System messages sent with every tracked LLM call."""

from __future__ import annotations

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
