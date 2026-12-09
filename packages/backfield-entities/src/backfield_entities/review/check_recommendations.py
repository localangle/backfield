"""Recommendations for cleanup check results written by the review run."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from backfield_entities.entities.location.link_identity import location_merge_pair_blocked
from backfield_entities.quality.cluster_partition import (
    CleanupClusterMember,
    CleanupClusterPartitionGroup,
    choose_keeper_member_id,
)
from backfield_entities.review.recommendation import (
    Recommendation,
    RecommendationGroup,
    assign_tier,
)
from backfield_entities.text.match_normalize import match_fold_key

CLUSTER_QUESTION_VERSION = "cluster-question-v1"

# Questionable checks report a category; these stand in for model confidence when tiering.
_CATEGORY_CONFIDENCE: dict[str, float] = {"high": 0.9, "medium": 0.75, "low": 0.5}


def _member_type(member: CleanupClusterMember) -> str:
    return (member.person_type or member.organization_type or member.location_type or "").lower()


def cluster_question_fingerprint(check_id: str, members: list[CleanupClusterMember]) -> str:
    """Same members with the same labels and types ask the same partition question."""
    payload = json.dumps(
        {
            "version": CLUSTER_QUESTION_VERSION,
            "check_id": check_id,
            "members": sorted(
                [str(member.id), match_fold_key(member.label), _member_type(member)]
                for member in members
            ),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def list_item_fingerprint(check_id: str, item_key: str, label: str | None) -> str:
    payload = f"{check_id}|{item_key}|{match_fold_key(label)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def rules_decisive_keeper(check_id: str, members: list[CleanupClusterMember]) -> str | None:
    """Keeper id when every member has the same folded label and type, so rules can merge."""
    if len(members) < 2:
        return None
    labels = {match_fold_key(member.label) for member in members}
    types = {_member_type(member) for member in members}
    if len(labels) != 1 or len(types) != 1 or "" in labels:
        return None
    keeper_id = choose_keeper_member_id(members)
    if check_id == "duplicate-locations":
        keeper = next(member for member in members if str(member.id) == keeper_id)
        if any(
            location_merge_pair_blocked(source_label=member.label, target_label=keeper.label)
            for member in members
            if str(member.id) != keeper_id
        ):
            return None
    return keeper_id


def rules_cluster_recommendation(
    *,
    members: list[CleanupClusterMember],
    keeper_id: str,
    fingerprint: str,
    review_run_id: str,
) -> Recommendation:
    return Recommendation(
        action="merge",
        groups=[
            RecommendationGroup(
                member_ids=sorted(str(member.id) for member in members), keeper_id=keeper_id
            )
        ],
        tier="confident",
        source="review_run",
        fingerprint=fingerprint,
        rationale="Every name in this group is identical.",
        review_run_id=review_run_id,
    )


def partition_recommendation(
    *,
    check_id: str,
    members: list[CleanupClusterMember],
    groups: list[CleanupClusterPartitionGroup],
    fingerprint: str,
    review_run_id: str,
    model: str,
    proximity_only: bool = False,
) -> Recommendation:
    """Model partition to one recommendation: merge, split, or keep separate."""
    by_id = {str(member.id): member for member in members}
    merge_groups: list[RecommendationGroup] = []
    for group in groups:
        group_members = [by_id[member_id] for member_id in group.member_ids if member_id in by_id]
        if len(group_members) < 2:
            continue
        keeper_id = choose_keeper_member_id(group_members)
        merge_groups.append(
            RecommendationGroup(member_ids=list(group.member_ids), keeper_id=keeper_id)
        )
    if not merge_groups:
        action = "keep_separate"
    elif len(merge_groups) == 1 and len(merge_groups[0].member_ids) == len(members):
        action = "merge"
    else:
        action = "split"
    confidence = min((group.confidence for group in groups), default=0.0)
    blocked = check_id == "duplicate-locations" and any(
        location_merge_pair_blocked(
            source_label=by_id[member_id].label,
            target_label=by_id[group.keeper_id].label,
        )
        for group in merge_groups
        if group.keeper_id
        for member_id in group.member_ids
        if member_id != group.keeper_id and member_id in by_id
    )
    rationales = {group.rationale for group in groups if group.rationale}
    return Recommendation(
        action=action,
        groups=merge_groups,
        tier=assign_tier(
            rules_decisive=False,
            model_confidence=confidence,
            proximity_only=proximity_only or blocked,
        ),
        source="review_run",
        model=model,
        model_confidence=confidence,
        fingerprint=fingerprint,
        rationale=" ".join(sorted(rationales)) or None,
        review_run_id=review_run_id,
    )


def questionable_recommendation(
    *,
    check_id: str,
    item_key: str,
    label: str | None,
    payload: dict[str, Any] | None,
    review_run_id: str,
    model: str | None,
) -> Recommendation:
    """Flag a questionable canonical; only model-reviewed organizations can be confident."""
    data = payload or {}
    category_confidence = _CATEGORY_CONFIDENCE.get(str(data.get("confidence") or "").lower())
    model_reviewed = check_id == "questionable-organization-canonicals"
    if model_reviewed:
        tier = assign_tier(rules_decisive=False, model_confidence=category_confidence)
    else:
        tier = "likely" if (category_confidence or 0.0) >= 0.9 else "needs_review"
    return Recommendation(
        action="flag",
        tier=tier,
        source="review_run",
        model=model if model_reviewed else None,
        model_confidence=category_confidence if model_reviewed else None,
        fingerprint=list_item_fingerprint(check_id, item_key, label),
        rationale=str(data.get("explanation") or "") or None,
        review_run_id=review_run_id,
    )


def list_check_recommendation(
    *,
    check_id: str,
    item_key: str,
    label: str | None,
    review_run_id: str,
) -> Recommendation:
    """Rules-only list checks (mismatches, missing geography) always need a person."""
    return Recommendation(
        action="flag",
        tier="needs_review",
        source="review_run",
        fingerprint=list_item_fingerprint(check_id, item_key, label),
        review_run_id=review_run_id,
    )
