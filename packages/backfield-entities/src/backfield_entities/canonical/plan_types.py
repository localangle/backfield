"""Shared canonical persist plan types (entity-neutral)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

# LLM must assert definitive same-entity identity; below this we keep review / materialize.
ADJUDICATION_LINK_MIN_CONFIDENCE = 0.9
# When in doubt, defer: a model answer only creates a canonical when it is a confident no_match.
ADJUDICATION_CREATE_MIN_CONFIDENCE = 0.9
# When organization_type labels differ only within editorially compatible pairs, accept a
# slightly lower LLM confidence after alias/name match (see organization_types_are_link_compatible).
ADJUDICATION_COMPATIBLE_TYPE_LINK_MIN_CONFIDENCE = 0.75


class CanonicalPersistDecision(StrEnum):
    DEFER = "defer"
    LINK_EXISTING = "link_existing"
    MATERIALIZE_NEW = "materialize_new"


@dataclass(frozen=True)
class CanonicalPersistPlan:
    decision: CanonicalPersistDecision
    """When ``LINK_EXISTING``, the canonical row id to attach."""

    existing_canonical_id: str | None = None
    """Structured audit trail persisted on substrate ``canonical_review_reasons_json``."""

    resolution_reasons: tuple[dict[str, Any], ...] = ()


# Name and content checks can block an automatic link, but string evidence cannot prove two
# names are different entities (translations, spelling variants, missing street numbers). These
# refusals defer and the queue suggests the refused canonical to an editor. Structural refusals
# (type, jurisdiction, district) are contradictions and are not listed here.
SYNC_LINK_COMMIT_VETO_CODE = "sync_link_commit_veto"
UNCONFIRMED_SYNC_VETO_CODES: frozenset[str] = frozenset(
    {"content_unconfirmed", "content_sanity_blocked"}
)
UNCONFIRMED_ADJUDICATION_OUTCOMES: frozenset[str] = frozenset(
    {"content_unconfirmed_coerced", "content_sanity_coerced"}
)


# A create deferred because matching never offered a same-name canonical (type or consistency).
SAME_NAME_UNMATCHED_CODE = "same_name_unmatched"
# A deferral whose only matches came through another name the article gives for the entity.
MATCHED_OTHER_NAME_CODE = "matched_other_name"
SUGGESTED_CANONICAL_REASON_CODES: frozenset[str] = frozenset(
    {SAME_NAME_UNMATCHED_CODE, MATCHED_OTHER_NAME_CODE}
)


def other_name_defer_plan(
    *,
    other_names: list[str],
    canonical_ids: list[str],
    kind: str,
    leading_reasons: tuple[dict[str, Any], ...] = (),
) -> CanonicalPersistPlan:
    """Defer and suggest the entry an article-stated other name matched; never link outright."""
    reason: dict[str, Any] = {
        "code": MATCHED_OTHER_NAME_CODE,
        "canonical_ids": canonical_ids,
        "other_names": other_names,
        "message": (
            f"The article also calls this {kind} {', '.join(other_names)}, which matches an "
            "existing Stylebook entry. Check that it is the same before linking."
        ),
    }
    return CanonicalPersistPlan(
        decision=CanonicalPersistDecision.DEFER,
        resolution_reasons=(*leading_reasons, reason),
    )


def unconfirmed_link_canonical_id(plan: CanonicalPersistPlan) -> str | None:
    """The canonical a deferred plan would have linked to had a content check confirmed it."""
    if plan.decision != CanonicalPersistDecision.DEFER:
        return None
    for reason in reversed(plan.resolution_reasons):
        if not isinstance(reason, dict):
            continue
        code = str(reason.get("code") or "")
        if code in SUGGESTED_CANONICAL_REASON_CODES:
            suggested = reason.get("canonical_ids") or []
            return str(suggested[0]) if suggested else None
        if code == SYNC_LINK_COMMIT_VETO_CODE:
            if str(reason.get("veto_code") or "") not in UNCONFIRMED_SYNC_VETO_CODES:
                return None
            blocked = reason.get("blocked_canonical_id")
        elif code == "canonical_adjudication":
            if str(reason.get("outcome") or "") not in UNCONFIRMED_ADJUDICATION_OUTCOMES:
                return None
            blocked = reason.get("canonical_id")
        else:
            continue
        return str(blocked).strip() if blocked is not None and str(blocked).strip() else None
    return None
