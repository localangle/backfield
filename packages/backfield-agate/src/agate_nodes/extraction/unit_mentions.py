"""Parse the ``mentions`` column of compact Person and Organization rows.

A mention is ``[unit, quote]`` where ``unit`` is the number of a numbered text unit (or a
``[first, last]`` range), or the older ``[text, quote]`` where ``text`` is copied from the
article. Unit numbers are turned into exact article text and character offsets here, so the
model never has to write article sentences back.
"""

from __future__ import annotations

from typing import Any

from agate_utils.text_units import UnitWindow, is_unit_ref


def coerce_bool_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def parse_compact_mentions(raw: Any, window: UnitWindow | None = None) -> list[dict[str, Any]]:
    """Expand a compact ``mentions`` list into ``{text, quote[, start_char, end_char]}`` dicts.

    Without ``window``, entries are read as copied text. With one, unit numbers are resolved
    against it; unit numbers outside the window are dropped.
    """
    if not isinstance(raw, list):
        raise ValueError("'mentions' field must be a list")
    mentions: list[dict[str, Any]] = []
    for item in raw:
        mention = _parse_unit_mention(item, window) if window is not None else None
        if mention is not None:
            _append_unit_mention(mentions, mention)
            continue
        if window is not None and _is_unit_item(item):
            continue  # a unit number the model got wrong; nothing to keep
        legacy = _parse_text_mention(item)
        if legacy is not None:
            mentions.append(legacy)
    return mentions


def _is_unit_item(item: Any) -> bool:
    if isinstance(item, list) and item:
        return is_unit_ref(item[0]) or _is_flat_range(item)
    return is_unit_ref(item)


def _is_flat_range(item: list[Any]) -> bool:
    """``[first, last, quote]``: three entries whose first two are whole unit numbers."""
    return (
        len(item) == 3
        and all(isinstance(value, int) and not isinstance(value, bool) for value in item[:2])
        and item[0] >= 1
        and item[1] >= item[0]
    )


def _parse_unit_mention(item: Any, window: UnitWindow) -> dict[str, Any] | None:
    if isinstance(item, list) and item:
        if _is_flat_range(item):
            return window.mention_for_ref([item[0], item[1]], quote=coerce_bool_flag(item[2]))
        if is_unit_ref(item[0]):
            quote = coerce_bool_flag(item[1]) if len(item) > 1 else False
            return window.mention_for_ref(item[0], quote=quote)
        return None
    if is_unit_ref(item):
        return window.mention_for_ref(item, quote=False)
    return None


def _append_unit_mention(mentions: list[dict[str, Any]], mention: dict[str, Any]) -> None:
    """Add a unit mention, merging a repeat of the same span into the earlier one."""
    for existing in mentions:
        same_span = (
            existing.get("start_char") == mention["start_char"]
            and existing.get("end_char") == mention["end_char"]
        )
        if same_span:
            existing["quote"] = bool(existing["quote"] or mention["quote"])
            return
    mentions.append(mention)


def _parse_text_mention(item: Any) -> dict[str, Any] | None:
    if isinstance(item, str):
        text = item.strip()
        return {"text": text, "quote": False} if text else None
    if isinstance(item, list) and len(item) >= 1:
        text = str(item[0] or "").strip()
        if not text:
            return None
        quote = coerce_bool_flag(item[1]) if len(item) > 1 else False
        return {"text": text, "quote": quote}
    if isinstance(item, dict):
        text = str(item.get("text") or item.get("content") or "").strip()
        if not text:
            return None
        return {"text": text, "quote": bool(item.get("quote", False))}
    raise ValueError("Each mention must be [text, quote] or an object with 'text' and 'quote'")
