"""Shared helpers for Stylebook candidate queue review JSON."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

AI_RECOMMENDATION_REASON_CODES: frozenset[str] = frozenset(
    {"canonical_suggestion", "canonical_adjudication"}
)


def review_reason_items(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [dict(r) for r in raw if isinstance(r, dict)]
    if isinstance(raw, dict):
        return [dict(raw)]
    return []


def strip_ai_recommendations_from_review_reasons(raw: Any) -> list[dict[str, Any]]:
    """Remove AI link/create/defer suggestions while keeping ingest review context."""
    return [
        item
        for item in review_reason_items(raw)
        if str(item.get("code") or "") not in AI_RECOMMENDATION_REASON_CODES
    ]


def merge_review_recommendation_reasons(
    raw: Any,
    *,
    plan_reasons: Sequence[Any],
    suggestion: dict[str, Any] | None,
    also_replace_codes: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Replace only what a fresh plan re-derives; keep every other ingest reason.

    Old suggestions, old adjudications, and earlier copies of any reason code the new plan
    emits are dropped, so repeated review runs never pile up duplicate entries.
    """
    fresh = [dict(reason) for reason in plan_reasons if isinstance(reason, dict)]
    replaced = (
        AI_RECOMMENDATION_REASON_CODES
        | also_replace_codes
        | {str(reason.get("code") or "") for reason in fresh}
    )
    kept = [
        item
        for item in review_reason_items(raw)
        if str(item.get("code") or "") not in replaced
    ]
    merged = [*kept, *fresh]
    if suggestion is not None:
        merged.append(dict(suggestion))
    return merged
