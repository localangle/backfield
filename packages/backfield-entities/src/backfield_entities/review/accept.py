"""Accept review recommendations through the cleanup ledger.

Every accept opens one cleanup run and applies through the same item operations the cleanup API
uses (decisions, merges, dismissals), so accepts are recorded, capped, and undoable alike.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from backfield_db import StylebookCleanupCheckResult, StylebookCleanupCheckRun
from pydantic import BaseModel, Field
from sqlmodel import Session

from backfield_entities.cleanup.apply_merge import ReindexEntity
from backfield_entities.cleanup.candidates import stylebook_project_ids
from backfield_entities.cleanup.decision_items import (
    DecisionApplyItem,
    DecisionRequestBody,
    apply_decision_items,
)
from backfield_entities.cleanup.dismissal_items import (
    DismissalApplyItem,
    DismissalRequestBody,
    apply_dismissal_items,
)
from backfield_entities.cleanup.entity_models import (
    EntityName,
    cleanup_entity_models,
    cleanup_entity_models_for_singular,
)
from backfield_entities.cleanup.envelope import (
    MAX_ITEM_ID_LENGTH,
    MAX_ITEMS_PER_REQUEST,
    REASON_CEILING_REACHED,
    REASON_INVALID_ITEM,
    REASON_NOT_FOUND,
    ApplyCounts,
    ItemResult,
    count_statuses,
)
from backfield_entities.cleanup.ledger import ActionCaller
from backfield_entities.cleanup.merge_items import MergeItem, MergeRequestBody, apply_merge_items
from backfield_entities.cleanup.runs import close_run, open_run
from backfield_entities.quality.checks import cleanup_check_by_id
from backfield_entities.quality.dismissals import all_pairs_for_members
from backfield_entities.review.recommendation import (
    Recommendation,
    candidate_recommendation_from_reasons,
)
from backfield_entities.review.staleness import (
    ReviewedItemState,
    active_canonical_ids,
    candidates_changed_since_review,
    canonicals_changed_since,
    reviewed_item_state,
)

REASON_RECOMMENDATION_CHANGED = "recommendation_changed"
REASON_CHANGED_SINCE_REVIEW = "changed_since_review"
REASON_NEEDS_PERSON = "needs_person"
REASON_ALREADY_RESOLVED = "already_resolved"

ACCEPT_RUN_LABEL = "Accepted review recommendations"
ACCEPT_REASON_CODE = "review_recommendation"


class RecommendationAcceptItem(BaseModel):
    item_id: str = Field(min_length=1, max_length=MAX_ITEM_ID_LENGTH)
    kind: Literal["candidate", "check_result"]
    entity: EntityName | None = Field(default=None, description="Candidates: the entity list.")
    candidate_id: int | None = Field(default=None, description="Candidates: the pending row.")
    group_candidate_ids: list[int] = Field(
        default_factory=list,
        description=(
            "Candidates: other pendings for the same entity. `create` makes one record from "
            "`candidate_id` and links these to it; `link` links them all to the same record."
        ),
    )
    result_id: int | None = Field(default=None, description="Check results: the result row.")
    fingerprint: str = Field(
        min_length=1, description="The recommendation's fingerprint, as read; stale ones refuse."
    )
    allow_changed: bool = Field(
        default=False,
        description="Accept even though a record changed after the review (single accepts only).",
    )


class RecommendationAcceptRequest(BaseModel):
    items: list[RecommendationAcceptItem] = Field(min_length=1, max_length=MAX_ITEMS_PER_REQUEST)


class RecommendationAcceptResult(ItemResult):
    applied_changes: int = 0


class RecommendationAcceptResponse(BaseModel):
    cleanup_run_id: str
    counts: ApplyCounts
    items: list[RecommendationAcceptResult]
    ceiling_reached: bool = Field(
        default=False,
        description="A per-run limit stopped some changes; accept the rest to continue.",
    )


class _Refusal(Exception):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def _sub_results_to_item(item_id: str, results: list[ItemResult]) -> RecommendationAcceptResult:
    """One accept result from the ledger results of its changes (errors win)."""
    error = next((result for result in results if result.status == "error"), None)
    applied = sum(1 for result in results if result.status == "applied")
    if error is not None:
        return RecommendationAcceptResult(
            item_id=item_id,
            status="error",
            reason=error.reason,
            message=error.message,
            applied_changes=applied,
        )
    if applied == 0:
        first = results[0] if results else None
        return RecommendationAcceptResult(
            item_id=item_id,
            status="noop",
            reason=first.reason if first is not None else REASON_ALREADY_RESOLVED,
            message=first.message if first is not None else None,
        )
    return RecommendationAcceptResult(item_id=item_id, status="applied", applied_changes=applied)


def _check_run_started_at(session: Session, run_id: str) -> datetime | None:
    """Same baseline as result reads: edits after the check run started count as changes."""
    run = session.get(StylebookCleanupCheckRun, run_id)
    return (run.started_at or run.created_at) if run is not None else None


class _Acceptor:
    def __init__(
        self,
        session: Session,
        *,
        stylebook_id: int,
        organization_id: int,
        cleanup_run_id: str,
        caller: ActionCaller,
        reindex: ReindexEntity | None,
    ) -> None:
        self.session = session
        self.stylebook_id = stylebook_id
        self.organization_id = organization_id
        self.cleanup_run_id = cleanup_run_id
        self.caller = caller
        self.reindex = reindex
        self.project_ids = stylebook_project_ids(
            session, stylebook_id=stylebook_id, organization_id=organization_id
        )

    def _decide(self, entity: EntityName, items: list[DecisionApplyItem]) -> list[ItemResult]:
        response = apply_decision_items(
            self.session,
            cleanup_entity_models(entity),
            stylebook_id=self.stylebook_id,
            organization_id=self.organization_id,
            body=DecisionRequestBody(run_id=self.cleanup_run_id, dry_run=False, items=items),
            caller=self.caller,
            reindex=self.reindex,
        )
        return list(response.items)

    def _candidate_recommendation(self, entity: EntityName, candidate_id: int) -> Recommendation:
        models = cleanup_entity_models(entity)
        row = self.session.get(models.substrate, candidate_id)
        if row is None or int(row.project_id) not in self.project_ids:
            raise _Refusal(REASON_NOT_FOUND, "This candidate is not in this Stylebook.")
        recommendation = candidate_recommendation_from_reasons(row.canonical_review_reasons_json)
        if recommendation is None:
            raise _Refusal(REASON_ALREADY_RESOLVED, "This candidate has no recommendation.")
        return recommendation

    def _require_unchanged_group(
        self, entity: EntityName, peer_ids: list[int], fingerprint: str
    ) -> None:
        """Grouped candidates must still share the accepted recommendation."""
        for peer_id in peer_ids:
            if self._candidate_recommendation(entity, peer_id).fingerprint != fingerprint:
                raise _Refusal(
                    REASON_RECOMMENDATION_CHANGED,
                    "Another candidate in this group changed; reload and try again.",
                )

    def accept_candidate(self, item: RecommendationAcceptItem) -> RecommendationAcceptResult:
        if item.entity is None or item.candidate_id is None:
            raise _Refusal(REASON_INVALID_ITEM, "Candidates need `entity` and `candidate_id`.")
        recommendation = self._candidate_recommendation(item.entity, item.candidate_id)
        if recommendation.fingerprint != item.fingerprint:
            raise _Refusal(
                REASON_RECOMMENDATION_CHANGED, "The recommendation changed; reload and try again."
            )
        models = cleanup_entity_models(item.entity)
        if recommendation.action == "link" and recommendation.target_canonical_id:
            [changed] = candidates_changed_since_review(
                self.session,
                stylebook_id=self.stylebook_id,
                entity_type=models.singular,
                recommendations=[recommendation],
            )
            if changed and not item.allow_changed:
                raise _Refusal(
                    REASON_CHANGED_SINCE_REVIEW, "The suggested record changed after the review."
                )
        others = [cid for cid in item.group_candidate_ids if cid != item.candidate_id]
        self._require_unchanged_group(item.entity, others, recommendation.fingerprint)
        if recommendation.action == "defer":
            return _sub_results_to_item(
                item.item_id,
                self._decide(
                    item.entity,
                    [
                        DecisionApplyItem(
                            item_id=f"{item.item_id}:{cid}", candidate_id=cid, action="defer"
                        )
                        for cid in [item.candidate_id, *others]
                    ],
                ),
            )
        if recommendation.action == "link":
            target = str(recommendation.target_canonical_id or "")
            return _sub_results_to_item(
                item.item_id,
                self._decide(
                    item.entity,
                    [
                        DecisionApplyItem(
                            item_id=f"{item.item_id}:{cid}",
                            candidate_id=cid,
                            action="link",
                            canonical_id=target,
                        )
                        for cid in [item.candidate_id, *others]
                    ],
                ),
            )
        if recommendation.action != "create":
            raise _Refusal(REASON_NEEDS_PERSON, "This recommendation needs your decision.")
        created = self._decide(
            item.entity,
            [
                DecisionApplyItem(
                    item_id=f"{item.item_id}:{item.candidate_id}",
                    candidate_id=item.candidate_id,
                    action="create",
                )
            ],
        )
        new_id = next(
            (
                result.summary.canonical_id  # type: ignore[attr-defined]
                for result in created
                if result.status == "applied" and getattr(result, "summary", None) is not None
            ),
            None,
        )
        if new_id is None or not others:
            return _sub_results_to_item(item.item_id, created)
        linked = self._decide(
            item.entity,
            [
                DecisionApplyItem(
                    item_id=f"{item.item_id}:{cid}",
                    candidate_id=cid,
                    action="link",
                    canonical_id=new_id,
                )
                for cid in others
            ],
        )
        return _sub_results_to_item(item.item_id, created + linked)

    def _merge(self, entity_type: str, items: list[MergeItem]) -> list[ItemResult]:
        results: list[ItemResult] = []
        for start in range(0, len(items), MAX_ITEMS_PER_REQUEST):
            response = apply_merge_items(
                self.session,
                cleanup_entity_models_for_singular(entity_type),
                stylebook_id=self.stylebook_id,
                organization_id=self.organization_id,
                body=MergeRequestBody(
                    run_id=self.cleanup_run_id,
                    dry_run=False,
                    items=items[start : start + MAX_ITEMS_PER_REQUEST],
                ),
                caller=self.caller,
                reindex=self.reindex,
            )
            results.extend(response.items)
        return results

    def _keep_separate(self, check_id: str, pairs: list[tuple[str, str]]) -> list[ItemResult]:
        results: list[ItemResult] = []
        items = [
            DismissalApplyItem(
                item_id=f"keep-separate:{left}|{right}",
                check_id=check_id,
                left_id=left,
                right_id=right,
                reason_code=ACCEPT_REASON_CODE,
            )
            for left, right in pairs
        ]
        for start in range(0, len(items), MAX_ITEMS_PER_REQUEST):
            response = apply_dismissal_items(
                self.session,
                stylebook_id=self.stylebook_id,
                body=DismissalRequestBody(
                    run_id=self.cleanup_run_id,
                    dry_run=False,
                    items=items[start : start + MAX_ITEMS_PER_REQUEST],
                ),
                caller=self.caller,
            )
            results.extend(response.items)
        return results

    def accept_check_result(self, item: RecommendationAcceptItem) -> RecommendationAcceptResult:
        if item.result_id is None:
            raise _Refusal(REASON_INVALID_ITEM, "Check results need `result_id`.")
        result = self.session.get(StylebookCleanupCheckResult, item.result_id)
        if result is None or int(result.stylebook_id) != self.stylebook_id:
            raise _Refusal(REASON_NOT_FOUND, "This result is not in this Stylebook.")
        check = cleanup_check_by_id(str(result.check_id))
        if check is None:
            raise _Refusal(REASON_NOT_FOUND, "Unknown check.")
        canonical_ids = [str(cid) for cid in (result.canonical_ids_json or [])]
        stored = result.recommendation_json if isinstance(result.recommendation_json, dict) else {}
        state = reviewed_item_state(
            item_kind=str(result.item_kind),
            canonical_ids=canonical_ids,
            recommendation_json=stored,
            active_ids=active_canonical_ids(
                self.session,
                stylebook_id=self.stylebook_id,
                entity_type=check.entity_type,
                canonical_ids=canonical_ids,
            ),
            changed_ids=canonicals_changed_since(
                self.session,
                stylebook_id=self.stylebook_id,
                entity_type=check.entity_type,
                canonical_ids=canonical_ids,
                since=_check_run_started_at(self.session, str(result.run_id)),
            ),
        )
        recommendation = state.recommendation
        if recommendation is None or recommendation.fingerprint != item.fingerprint:
            raise _Refusal(
                REASON_RECOMMENDATION_CHANGED, "The recommendation changed; reload and try again."
            )
        if state.hidden:
            return RecommendationAcceptResult(
                item_id=item.item_id, status="noop", reason=REASON_ALREADY_RESOLVED
            )
        if state.changed_since_review and not item.allow_changed:
            raise _Refusal(
                REASON_CHANGED_SINCE_REVIEW, "A record in this result changed after the review."
            )
        if recommendation.action in ("merge", "split"):
            return self._accept_partition(item, check.id, check.entity_type, recommendation, state)
        if recommendation.action == "keep_separate":
            pairs = all_pairs_for_members(state.active_canonical_ids)
            return _sub_results_to_item(item.item_id, self._keep_separate(check.id, pairs))
        raise _Refusal(REASON_NEEDS_PERSON, "This result needs your decision.")

    def _accept_partition(
        self,
        item: RecommendationAcceptItem,
        check_id: str,
        entity_type: str,
        recommendation: Recommendation,
        state: ReviewedItemState,
    ) -> RecommendationAcceptResult:
        active = state.active_canonical_ids
        merges: list[MergeItem] = []
        survivors: list[str] = []
        grouped: set[str] = set()
        for group in recommendation.groups:
            keeper = group.keeper_id or group.member_ids[0]
            survivors.append(keeper)
            grouped.update(group.member_ids)
            merges.extend(
                MergeItem(
                    item_id=f"{item.item_id}:{member_id}",
                    source_id=member_id,
                    target_id=keeper,
                )
                for member_id in group.member_ids
                if member_id != keeper
            )
        if not merges:
            return RecommendationAcceptResult(
                item_id=item.item_id, status="noop", reason=REASON_ALREADY_RESOLVED
            )
        results = self._merge(entity_type, merges)
        if recommendation.action == "split":
            survivors.extend(member_id for member_id in active if member_id not in grouped)
            results.extend(self._keep_separate(check_id, all_pairs_for_members(survivors)))
        return _sub_results_to_item(item.item_id, results)


def accept_recommendations(
    session: Session,
    *,
    stylebook_id: int,
    organization_id: int,
    body: RecommendationAcceptRequest,
    caller: ActionCaller,
    reindex: ReindexEntity | None,
) -> RecommendationAcceptResponse:
    """Apply each accepted recommendation in its own cleanup run; per-item results."""
    run = open_run(
        session,
        stylebook_id=stylebook_id,
        label=ACCEPT_RUN_LABEL,
        client_run_ref=None,
        credential_id=caller.credential_id,
        credential_label=caller.credential_label,
    )
    session.commit()
    cleanup_run_id = str(run.id)
    acceptor = _Acceptor(
        session,
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        cleanup_run_id=cleanup_run_id,
        caller=caller,
        reindex=reindex,
    )
    results: list[RecommendationAcceptResult] = []
    for item in body.items:
        try:
            if item.kind == "candidate":
                results.append(acceptor.accept_candidate(item))
            else:
                results.append(acceptor.accept_check_result(item))
        except _Refusal as refusal:
            session.rollback()
            results.append(
                RecommendationAcceptResult(
                    item_id=item.item_id,
                    status="error",
                    reason=refusal.reason,
                    message=refusal.message,
                )
            )
    close_run(session, stylebook_id=stylebook_id, run_id=cleanup_run_id, status="closed")
    session.commit()
    return RecommendationAcceptResponse(
        cleanup_run_id=cleanup_run_id,
        counts=count_statuses([result.status for result in results]),
        items=results,
        ceiling_reached=any(result.reason == REASON_CEILING_REACHED for result in results),
    )
