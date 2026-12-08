"""Human-readable lines from substrate ``canonical_review_reasons_json`` for candidate lists."""

from __future__ import annotations

from typing import Any

from backfield_entities.entities.location.review_display import deferred_policy_display_message
from backfield_entities.entities.organization.review_display import (
    ORGANIZATION_CANONICAL_TYPE_MISMATCH_MESSAGE,
    borderline_organization_boundary_display_message,
    organization_canonical_type_mismatch_display_message,
)
from backfield_entities.review.candidate_groups import create_recommendation_groups
from backfield_entities.review.recommendation import candidate_recommendation_from_reasons
from backfield_entities.review.staleness import candidate_reviews
from sqlmodel import Session

_SKIP_LIST_DISPLAY_CODES: frozenset[str] = frozenset(
    {
        "canonical_suggestion",
        "review_note",
        "deferred_manual",
        # Ambiguity is already expressed by Suggested actions / the link picker.
        "ambiguous_canonical_match",
        "ambiguous_person_canonical_match",
        "ambiguous_organization_canonical_match",
    }
)

_DEFAULT_CODE_MESSAGES: dict[str, str] = {
    "organization_canonical_type_mismatch": ORGANIZATION_CANONICAL_TYPE_MISMATCH_MESSAGE,
    "child": "Identified as a child",
    "animal": "Identified as an animal",
    "not_a_person": "Not a person — organization, institution, role label, or product",
    "stage_name_or_alias": "Stage name or alias — confirm full identity before linking",
    "pseudonym": "Descriptive pseudonym — defer linking until a legal identity is known",
    "first_name_only": "First name only — confirm full identity before linking",
    "private_place_or_residence": "Private place or residence",
    "road_span_not_canonicalized": "Road spans are not auto-canonicalized",
    "geocode_country_mismatch": (
        "Place extraction disagrees with the geocoded address on country — confirm before linking"
    ),
    "geocode_state_mismatch": (
        "Place extraction disagrees with the geocoded address on state or province — "
        "confirm before linking"
    ),
}


def parse_review_reason_items(
    raw: list[Any] | dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    if isinstance(raw, dict):
        return [raw]
    return []


def _line_for_reason(item: dict[str, Any]) -> str | None:
    code = str(item.get("code") or "").strip()
    if not code or code in _SKIP_LIST_DISPLAY_CODES:
        return None

    message = item.get("message")
    if isinstance(message, str) and message.strip():
        return message.strip()

    if code == "canonical_adjudication":
        outcome = str(item.get("outcome") or "").strip()
        if item.get("specific_entity") is False:
            return "This mention is not a specific place, person, or organization."
        # Gate coerces keep the LLM rationale for audit, but editors should see the
        # structured outcome — otherwise a vetoed link reads like a create recommendation.
        if outcome == "content_unconfirmed_coerced":
            return (
                "The name matches an existing Stylebook entry, but its details could not be "
                "confirmed — check before linking."
            )
        if outcome == "content_sanity_coerced":
            return (
                "The review matched this to an existing Stylebook entry, but the names differ "
                "— check before linking."
            )
        if outcome == "district_kind_mismatch_coerced":
            return "District kind does not match the recalled Stylebook entry."
        if outcome == "district_key_mismatch_coerced":
            return "District identity does not match the recalled Stylebook entry."
        rationale = item.get("rationale")
        if isinstance(rationale, str) and rationale.strip():
            return rationale.strip()
        if outcome == "no_high_confidence_link":
            return "No confident Stylebook match for this mention."
        if outcome == "link_existing":
            return "Ingest suggested linking to an existing Stylebook entry."
        return None

    if code == "deferred_policy":
        return deferred_policy_display_message(item)

    if code == "organization_canonical_type_mismatch":
        return organization_canonical_type_mismatch_display_message(item)

    if code == "borderline_organization_boundary":
        return borderline_organization_boundary_display_message(item)

    return _DEFAULT_CODE_MESSAGES.get(code)


def format_candidate_review_lines(
    raw: list[Any] | dict[str, Any] | None,
) -> list[str]:
    """Ordered, de-duplicated display lines for Stylebook candidate queue rows.

    The recommendation already shows its rationale, so the same text is not repeated here.
    """
    lines: list[str] = []
    seen: set[str] = set()
    recommendation = candidate_recommendation_from_reasons(raw)
    if recommendation is not None and recommendation.rationale:
        seen.add(recommendation.rationale.strip())
    for item in parse_review_reason_items(raw):
        line = _line_for_reason(item)
        if not line or line in seen:
            continue
        seen.add(line)
        lines.append(line)
    return lines


def first_candidate_review_line(
    raw: list[Any] | dict[str, Any] | None,
) -> str | None:
    lines = format_candidate_review_lines(raw)
    return lines[0] if lines else None


def attach_candidate_reviews(
    session: Session,
    *,
    stylebook_id: int | None,
    entity_type: str,
    project_ids: list[int],
    rows: list[Any],
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Add ``recommendation``, ``changed_since_review``, and ``review_group`` to candidate rows.

    ``review_group`` lists the open candidates (this one included) that ask the same question
    and are all recommended for a new record; accepting one creates it once for all of them.
    """
    if stylebook_id is None:
        return candidates
    reviews = candidate_reviews(
        session,
        stylebook_id=stylebook_id,
        entity_type=entity_type,
        reasons=[row.canonical_review_reasons_json for row in rows],
    )
    for candidate, (recommendation, changed) in zip(candidates, reviews, strict=True):
        candidate["recommendation"] = (
            recommendation.model_dump(mode="json") if recommendation is not None else None
        )
        candidate["changed_since_review"] = changed
    groups = create_recommendation_groups(
        session, entity_type=entity_type, project_ids=project_ids, rows=rows
    )
    for candidate, row in zip(candidates, rows, strict=True):
        candidate["review_group"] = groups.get(int(row.id), [])
    return candidates
