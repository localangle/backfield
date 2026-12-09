"""One recommendation shape for every review item: candidates, clusters, and list checks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

RecommendationTier = Literal["confident", "likely", "needs_review"]
RecommendationSource = Literal["review_run", "ingest", "cleanup_tool"]
RecommendationAction = Literal[
    "link",
    "create",
    "defer",
    "merge",
    "keep_separate",
    "split",
    "flag",
    "keep",
]

# Model confidence at or above these values earns the tier (rules-decisive items are confident).
CONFIDENT_MODEL_CONFIDENCE = 0.9
LIKELY_MODEL_CONFIDENCE = 0.7

_SUGGESTED_ACTION_TO_RECOMMENDATION: dict[str, RecommendationAction] = {
    "link_existing": "link",
    "materialize_new": "create",
    "defer": "defer",
}
_CANDIDATE_TARGET_KEYS = (
    "stylebook_person_canonical_id",
    "stylebook_organization_canonical_id",
    "stylebook_location_canonical_id",
    "canonical_id",
)


class RecommendationGroup(BaseModel):
    """Members that should end up as one canonical; ``keeper_id`` survives a merge."""

    member_ids: list[str]
    keeper_id: str | None = None


class Recommendation(BaseModel):
    action: RecommendationAction
    target_canonical_id: str | None = Field(
        default=None, description="Canonical to link to (candidates)."
    )
    groups: list[RecommendationGroup] = Field(
        default_factory=list, description="Merge groups (duplicate clusters)."
    )
    tier: RecommendationTier
    source: RecommendationSource
    model: str | None = None
    model_confidence: float | None = None
    fingerprint: str | None = Field(
        default=None,
        description="The question this answers; a changed fingerprint means the item changed.",
    )
    rationale: str | None = None
    review_run_id: str | None = None
    created_at: datetime | None = None


class TierCounts(BaseModel):
    confident: int = 0
    likely: int = 0
    needs_review: int = 0


class QueueCounts(BaseModel):
    open: int = Field(default=0, description="Open items in the queue.")
    changed: int = Field(default=0, description="Items with a record changed after the review.")
    tiers: TierCounts = Field(
        default_factory=TierCounts,
        description="Recommendations by tier; changed items count as needs review.",
    )


def count_queue(reviews: list[tuple[Recommendation | None, bool]]) -> QueueCounts:
    """Tally ``(recommendation, changed_since_review)`` pairs for one queue."""
    counts = QueueCounts(open=len(reviews))
    for recommendation, changed in reviews:
        if changed:
            counts.changed += 1
        if recommendation is None:
            continue
        tier = "needs_review" if changed else recommendation.tier
        setattr(counts.tiers, tier, getattr(counts.tiers, tier) + 1)
    return counts


def assign_tier(
    *,
    rules_decisive: bool,
    model_confidence: float | None,
    proximity_only: bool = False,
    has_fingerprint: bool = True,
) -> RecommendationTier:
    """Server-side tier: rules beat the model, and nearby-only matches always need a person."""
    if proximity_only or not has_fingerprint:
        return "needs_review"
    if rules_decisive:
        return "confident"
    if model_confidence is None:
        return "needs_review"
    if model_confidence >= CONFIDENT_MODEL_CONFIDENCE:
        return "confident"
    if model_confidence >= LIKELY_MODEL_CONFIDENCE:
        return "likely"
    return "needs_review"


def parse_recommendation(raw: Any) -> Recommendation | None:
    """Stored JSON to a recommendation; anything without a fingerprint shows as needs_review."""
    if not isinstance(raw, dict):
        return None
    try:
        recommendation = Recommendation.model_validate(raw)
    except ValidationError:
        return None
    if not recommendation.fingerprint:
        recommendation.tier = "needs_review"
    return recommendation


def _newest_reason(reasons: list[Any], code: str) -> dict[str, Any] | None:
    return next(
        (
            item
            for item in reversed(reasons)
            if isinstance(item, dict) and str(item.get("code") or "") == code
        ),
        None,
    )


def candidate_recommendation_from_reasons(reasons: Any) -> Recommendation | None:
    """The newest ``canonical_suggestion`` reason as a recommendation (old ones lack tiers).

    Model confidence, model, and rationale come from the newest ``canonical_adjudication``
    reason when the suggestion does not carry them.
    """
    if not isinstance(reasons, list):
        return None
    suggestion = _newest_reason(reasons, "canonical_suggestion")
    if suggestion is None:
        return None
    action = _SUGGESTED_ACTION_TO_RECOMMENDATION.get(str(suggestion.get("suggested_action") or ""))
    if action is None:
        return None
    target = next(
        (str(suggestion[key]) for key in _CANDIDATE_TARGET_KEYS if suggestion.get(key)),
        None,
    )
    adjudication = _newest_reason(reasons, "canonical_adjudication") or {}
    source = str(suggestion.get("source") or "")
    fingerprint = suggestion.get("fingerprint")
    confidence = suggestion.get("model_confidence", adjudication.get("confidence"))
    stored_tier = suggestion.get("tier")
    tier: RecommendationTier = (
        stored_tier
        if fingerprint and stored_tier in ("confident", "likely", "needs_review")
        else "needs_review"
    )
    return Recommendation(
        action=action,
        target_canonical_id=target if action == "link" else None,
        tier=tier,
        source="review_run"
        if source == "review_run"
        else ("cleanup_tool" if source == "cleanup_tool" else "ingest"),
        model=suggestion.get("model") or adjudication.get("model"),
        model_confidence=(
            float(confidence)
            if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
            else None
        ),
        fingerprint=str(fingerprint) if fingerprint else None,
        rationale=suggestion.get("rationale") or adjudication.get("rationale"),
        review_run_id=suggestion.get("review_run_id"),
        created_at=_parse_timestamp(suggestion.get("reviewed_at")),
    )


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
