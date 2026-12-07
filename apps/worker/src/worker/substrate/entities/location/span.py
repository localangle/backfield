"""Shared occurrence span matching compatibility wrapper."""

from __future__ import annotations

from typing import Any

from backfield_entities.occurrence_spans import find_proven_occurrence_span


def _find_mention_span(
    *, haystack: str, needle: str, search_from: int = 0
) -> tuple[int, int] | None:
    return find_proven_occurrence_span(
        article_text=haystack,
        evidence_texts=(needle,),
        search_from=search_from,
    )


def _span_from_stated_offsets(
    *, haystack: str, mention_text: str, item: dict[str, Any]
) -> tuple[int, int] | None:
    """Use ``start_char``/``end_char`` from an extractor when they point at the mention text.

    Numbered-unit extraction states exact offsets. They are ignored unless the article still
    holds the same text there, so a stale or wrong offset falls back to searching for the text.
    """
    start, end = item.get("start_char"), item.get("end_char")
    if not (isinstance(start, int) and isinstance(end, int)):
        return None
    if not 0 <= start < end <= len(haystack):
        return None
    return (start, end) if haystack[start:end].strip() == mention_text else None
