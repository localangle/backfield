"""Recommendations written back by an outside cleanup tool.

A tool answers the same question a review run asked, identified by the item's fingerprint. A write
lands only while that fingerprint is still current, so the newest answer to the current question
wins; the recommendation shows ``source="cleanup_tool"``. Review runs keep a tool's answer for as
long as the question is unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from backfield_db import Stylebook, StylebookCleanupCheckResult
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from backfield_entities.canonical.candidate_review import merge_review_recommendation_reasons
from backfield_entities.cleanup.candidates import stylebook_project_ids
from backfield_entities.cleanup.entity_models import EntityName, cleanup_entity_models
from backfield_entities.cleanup.envelope import (
    MAX_ITEM_ID_LENGTH,
    MAX_ITEMS_PER_REQUEST,
    REASON_INVALID_ITEM,
    REASON_NOT_FOUND,
    ApplyCounts,
    ItemResult,
    count_statuses,
)
from backfield_entities.quality.check_runs import get_latest_succeeded_cleanup_check_run
from backfield_entities.review.recommendation import (
    Recommendation,
    RecommendationAction,
    RecommendationGroup,
    RecommendationTier,
    assign_tier,
    candidate_recommendation_from_reasons,
    parse_recommendation,
)
from backfield_entities.review.staleness import active_canonical_ids

REASON_RECOMMENDATION_CHANGED = "recommendation_changed"
TOOL_SOURCE = "cleanup_tool"

_CANDIDATE_ACTIONS: dict[str, str] = {
    "link": "link_existing",
    "create": "materialize_new",
    "defer": "defer",
}
_CLUSTER_ACTIONS = frozenset({"merge", "split", "keep_separate"})
_LIST_ACTIONS = frozenset({"flag", "keep"})


class RecommendationWriteItem(BaseModel):
    item_id: str = Field(min_length=1, max_length=MAX_ITEM_ID_LENGTH)
    kind: Literal["candidate", "check_result"]
    entity: EntityName | None = Field(default=None, description="Candidates: the entity list.")
    candidate_id: int | None = Field(default=None, description="Candidates: the pending row.")
    result_id: int | None = Field(default=None, description="Check results: the result row.")
    fingerprint: str = Field(
        min_length=1, description="The fingerprint you read; a newer question refuses the write."
    )
    action: RecommendationAction
    target_canonical_id: str | None = Field(default=None, description="`link`: the record.")
    groups: list[RecommendationGroup] = Field(
        default_factory=list, description="`merge` and `split`: groups of result members."
    )
    model: str | None = Field(default=None, max_length=200)
    model_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rationale: str | None = Field(default=None, max_length=2000)


class RecommendationWriteRequest(BaseModel):
    items: list[RecommendationWriteItem] = Field(min_length=1, max_length=MAX_ITEMS_PER_REQUEST)


class RecommendationWriteResponse(BaseModel):
    counts: ApplyCounts
    items: list[ItemResult]


class _Refusal(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _tool_tier(item: RecommendationWriteItem) -> RecommendationTier:
    return assign_tier(rules_decisive=False, model_confidence=item.model_confidence)


def _require_fingerprint(current: Recommendation | None, fingerprint: str) -> None:
    if current is None or current.fingerprint != fingerprint:
        raise _Refusal(
            REASON_RECOMMENDATION_CHANGED, "This item changed since you read it; read it again."
        )


def _write_candidate(
    session: Session,
    *,
    stylebook_id: int,
    project_ids: list[int],
    item: RecommendationWriteItem,
) -> None:
    if item.entity is None or item.candidate_id is None:
        raise _Refusal(REASON_INVALID_ITEM, "Candidates need `entity` and `candidate_id`.")
    suggested_action = _CANDIDATE_ACTIONS.get(item.action)
    if suggested_action is None:
        raise _Refusal(REASON_INVALID_ITEM, "Candidates take `link`, `create`, or `defer`.")
    models = cleanup_entity_models(item.entity)
    row = session.get(models.substrate, item.candidate_id)
    if row is None or int(row.project_id) not in project_ids:
        raise _Refusal(REASON_NOT_FOUND, "This candidate is not in this Stylebook.")
    current = candidate_recommendation_from_reasons(row.canonical_review_reasons_json)
    _require_fingerprint(current, item.fingerprint)
    link_key = f"stylebook_{models.singular}_canonical_id"
    suggestion: dict[str, Any] = {
        "code": "canonical_suggestion",
        "suggested_action": suggested_action,
        "source": TOOL_SOURCE,
        "tier": _tool_tier(item),
        "fingerprint": item.fingerprint,
        "review_run_id": current.review_run_id if current is not None else None,
        "reviewed_at": datetime.now(UTC).isoformat(),
        "model": item.model,
        "model_confidence": item.model_confidence,
        "rationale": item.rationale,
    }
    if item.action == "link":
        target = (item.target_canonical_id or "").strip()
        active = active_canonical_ids(
            session,
            stylebook_id=stylebook_id,
            entity_type=models.singular,
            canonical_ids=[target] if target else [],
        )
        if target not in active:
            raise _Refusal(REASON_INVALID_ITEM, "`link` needs an active record in this Stylebook.")
        suggestion[link_key] = target
    row.canonical_review_reasons_json = merge_review_recommendation_reasons(
        row.canonical_review_reasons_json, plan_reasons=[], suggestion=suggestion
    )
    session.add(row)


def _validate_groups(item: RecommendationWriteItem, members: set[str]) -> None:
    if item.action not in ("merge", "split"):
        return
    if not item.groups:
        raise _Refusal(REASON_INVALID_ITEM, "`merge` and `split` need `groups`.")
    seen: set[str] = set()
    for group in item.groups:
        group_members = set(group.member_ids)
        if len(group_members) < 2 or not group_members <= members or group_members & seen:
            raise _Refusal(
                REASON_INVALID_ITEM,
                "Each group needs two or more of the result's members, in one group only.",
            )
        if group.keeper_id is not None and group.keeper_id not in group_members:
            raise _Refusal(REASON_INVALID_ITEM, "A group's `keeper_id` must be one of its members.")
        seen |= group_members


def _write_check_result(
    session: Session, *, stylebook_id: int, item: RecommendationWriteItem
) -> None:
    if item.result_id is None:
        raise _Refusal(REASON_INVALID_ITEM, "Check results need `result_id`.")
    row = session.get(StylebookCleanupCheckResult, item.result_id)
    if row is None or int(row.stylebook_id) != stylebook_id:
        raise _Refusal(REASON_NOT_FOUND, "This result is not in this Stylebook.")
    allowed = _CLUSTER_ACTIONS if row.item_kind == "cluster" else _LIST_ACTIONS
    if item.action not in allowed:
        raise _Refusal(
            REASON_INVALID_ITEM, f"This result takes one of: {', '.join(sorted(allowed))}."
        )
    current = parse_recommendation(row.recommendation_json)
    _require_fingerprint(current, item.fingerprint)
    _validate_groups(item, {str(cid) for cid in row.canonical_ids_json or []})
    recommendation = Recommendation(
        action=item.action,
        groups=item.groups if item.action in ("merge", "split") else [],
        tier=_tool_tier(item),
        source=TOOL_SOURCE,
        model=item.model,
        model_confidence=item.model_confidence,
        fingerprint=item.fingerprint,
        rationale=item.rationale,
        review_run_id=current.review_run_id if current is not None else None,
        created_at=datetime.now(UTC),
    )
    row.recommendation_json = recommendation.model_dump(mode="json")
    session.add(row)


def write_recommendations(
    session: Session, *, stylebook_id: int, body: RecommendationWriteRequest
) -> RecommendationWriteResponse:
    """Store each item's recommendation when its fingerprint is current; per-item results."""
    stylebook = session.get(Stylebook, stylebook_id)
    project_ids = (
        stylebook_project_ids(
            session, stylebook_id=stylebook_id, organization_id=int(stylebook.organization_id)
        )
        if stylebook is not None
        else []
    )
    results: list[ItemResult] = []
    for item in body.items:
        try:
            if item.kind == "candidate":
                _write_candidate(
                    session, stylebook_id=stylebook_id, project_ids=project_ids, item=item
                )
            else:
                _write_check_result(session, stylebook_id=stylebook_id, item=item)
            session.commit()
            results.append(ItemResult(item_id=item.item_id, status="applied"))
        except _Refusal as refusal:
            session.rollback()
            results.append(
                ItemResult(
                    item_id=item.item_id,
                    status="error",
                    reason=refusal.reason,
                    message=refusal.message,
                )
            )
    return RecommendationWriteResponse(
        counts=count_statuses([result.status for result in results]), items=results
    )


def carry_forward_tool_recommendations(
    session: Session,
    *,
    stylebook_id: int,
    check_id: str,
    scope_hash: str,
    recommendations: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Keep a tool's answer from the previous run where the new run asks the same question."""
    previous = get_latest_succeeded_cleanup_check_run(
        session, stylebook_id=stylebook_id, check_id=check_id, scope_hash=scope_hash
    )
    if previous is None:
        return recommendations
    rows = session.exec(
        select(StylebookCleanupCheckResult).where(
            StylebookCleanupCheckResult.run_id == str(previous.id)
        )
    ).all()
    merged = dict(recommendations)
    for row in rows:
        prior = parse_recommendation(row.recommendation_json)
        fresh = merged.get(str(row.item_key))
        if prior is None or prior.source != TOOL_SOURCE or fresh is None:
            continue
        if fresh.get("fingerprint") and fresh.get("fingerprint") == prior.fingerprint:
            merged[str(row.item_key)] = prior.model_dump(mode="json")
    return merged
