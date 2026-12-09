"""Review-run check phases: run each check Stylebook-wide and attach a recommendation per row."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from agate_utils.llm import call_llm
from backfield_db import StylebookCleanupCheckRun
from backfield_entities.quality.check_runs import (
    CleanupCheckItem,
    CleanupRunScope,
    build_cleanup_check_items,
    cleanup_algorithm_version,
    cleanup_scope_hash,
    persist_cleanup_check_results,
    scope_to_json,
)
from backfield_entities.quality.cluster_partition import (
    CleanupClusterMember,
    build_cluster_partition_prompt,
    parse_cluster_partition_response,
)
from backfield_entities.review.check_recommendations import (
    CLUSTER_QUESTION_VERSION,
    cluster_question_fingerprint,
    list_check_recommendation,
    partition_recommendation,
    questionable_recommendation,
    rules_cluster_recommendation,
    rules_decisive_keeper,
)
from backfield_entities.review.recommendation import (
    Recommendation,
    RecommendationGroup,
)
from backfield_entities.review.runs import PHASE_CHECK_IDS, ReviewPhase, review_check_scope
from backfield_entities.review.same_spot import same_spot_location_items
from backfield_entities.review.verdicts import get_cached_verdict, store_verdict
from backfield_entities.review.write_back import carry_forward_tool_recommendations
from sqlmodel import Session

from worker.substrate.review.cluster_partition import (
    load_cluster_members,
    run_cluster_partition_llm,
)
from worker.substrate.review.llm_auth import is_llm_auth_error
from worker.substrate.review.run_context import (
    PHASE_FAILED_MESSAGE,
    ReviewRunCancelled,
    ReviewRunContext,
)

logger = logging.getLogger(__name__)

_CHECK_FAILED_MESSAGE = "This check could not finish. Run the review again to retry it."
_CHECK_STOPPED_MESSAGE = "This check stopped because the review was stopped."

RecommendItems = Callable[
    [ReviewRunContext, str, list[CleanupCheckItem]], dict[str, dict[str, Any]]
]


def _create_check_run(ctx: ReviewRunContext, check_id: str) -> tuple[str, CleanupRunScope]:
    scope = review_check_scope(
        stylebook_id=ctx.stylebook_id, organization_id=ctx.organization_id, check_id=check_id
    )
    now = datetime.now(UTC)
    check_run_id = str(uuid.uuid4())
    run = StylebookCleanupCheckRun(
        id=check_run_id,
        stylebook_id=ctx.stylebook_id,
        check_id=check_id,
        status="running",
        scope_hash=cleanup_scope_hash(scope),
        scope_json=scope_to_json(scope),
        algorithm_version=cleanup_algorithm_version(check_id),
        review_run_id=ctx.run_id,
        started_at=now,
    )
    with Session(ctx.engine) as session:
        session.add(run)
        session.commit()
    return check_run_id, scope


def _finish_check_run(
    ctx: ReviewRunContext,
    check_run_id: str,
    *,
    items: list[CleanupCheckItem] | None,
    recommendations: dict[str, dict[str, Any]] | None,
    error: str | None,
) -> None:
    with Session(ctx.engine) as session:
        run = session.get(StylebookCleanupCheckRun, check_run_id)
        if run is None:
            return
        now = datetime.now(UTC)
        if error is None and items is not None:
            if recommendations:
                recommendations = carry_forward_tool_recommendations(
                    session,
                    stylebook_id=ctx.stylebook_id,
                    check_id=str(run.check_id),
                    scope_hash=str(run.scope_hash),
                    recommendations=recommendations,
                )
            persist_cleanup_check_results(
                session, run=run, items=items, recommendations=recommendations
            )
            run.status = "succeeded"
        else:
            run.status = "failed"
            run.error_message = error or _CHECK_FAILED_MESSAGE
        run.completed_at = now
        run.updated_at = now
        session.add(run)
        session.commit()


def _call_llm_with_keys(ctx: ReviewRunContext) -> Callable[..., str]:
    def call(prompt: str, **kwargs: Any) -> str:
        return call_llm(prompt, **ctx.key_kwargs, **kwargs)

    return call


def _build_items(
    ctx: ReviewRunContext, check_id: str, scope: CleanupRunScope
) -> list[CleanupCheckItem]:
    with Session(ctx.engine) as session:
        if check_id == "questionable-organization-canonicals":
            return build_cleanup_check_items(
                session,
                scope=scope,
                call_llm=_call_llm_with_keys(ctx),
                questionable_org_model=ctx.llm.model,
                questionable_org_model_config_id=ctx.llm.model_config_id,
                questionable_org_max_workers=ctx.max_workers,
            )
        items = build_cleanup_check_items(session, scope=scope, call_llm=None)
        if check_id == "duplicate-locations":
            items = items + same_spot_location_items(
                session, stylebook_id=ctx.stylebook_id, existing_items=items
            )
        return items


def _run_one_check(
    ctx: ReviewRunContext, phase: ReviewPhase, check_id: str, recommend: RecommendItems
) -> None:
    ctx.raise_if_cancelled()
    check_run_id, scope = _create_check_run(ctx, check_id)
    ctx.update_phase(
        phase, lambda progress: progress.check_run_ids.update({check_id: check_run_id})
    )
    try:
        items = _build_items(ctx, check_id, scope)
        ctx.update_phase(
            phase, lambda progress: setattr(progress, "total", progress.total + len(items))
        )
        recommendations = recommend(ctx, check_id, items)
    except ReviewRunCancelled:
        _finish_check_run(
            ctx, check_run_id, items=None, recommendations=None, error=_CHECK_STOPPED_MESSAGE
        )
        raise
    except Exception as exc:
        _finish_check_run(
            ctx, check_run_id, items=None, recommendations=None, error=_CHECK_FAILED_MESSAGE
        )
        if is_llm_auth_error(exc):
            raise
        logger.exception("review run check failed check_id=%s", check_id)
        ctx.update_phase(phase, lambda progress: setattr(progress, "error", PHASE_FAILED_MESSAGE))
        return
    _finish_check_run(ctx, check_run_id, items=items, recommendations=recommendations, error=None)


def _advance(ctx: ReviewRunContext, phase: ReviewPhase, count: int) -> None:
    ctx.update_phase(phase, lambda progress: setattr(progress, "done", progress.done + count))


def _questionable_recommendations(
    ctx: ReviewRunContext, check_id: str, items: list[CleanupCheckItem]
) -> dict[str, dict[str, Any]]:
    recommendations = {
        item.item_key: questionable_recommendation(
            check_id=check_id,
            item_key=item.item_key,
            label=item.label,
            payload=item.payload,
            review_run_id=ctx.run_id,
            model=ctx.llm.model,
        ).model_dump(mode="json")
        for item in items
    }
    _advance(ctx, "questionable", len(items))
    return recommendations


def _list_recommendations(phase: ReviewPhase) -> RecommendItems:
    def recommend(
        ctx: ReviewRunContext, check_id: str, items: list[CleanupCheckItem]
    ) -> dict[str, dict[str, Any]]:
        recommendations = {
            item.item_key: list_check_recommendation(
                check_id=check_id,
                item_key=item.item_key,
                label=item.label,
                review_run_id=ctx.run_id,
            ).model_dump(mode="json")
            for item in items
        }
        _advance(ctx, phase, len(items))
        return recommendations

    return recommend


def _fallback_cluster_recommendation(
    members: list[CleanupClusterMember], *, fingerprint: str, review_run_id: str
) -> Recommendation:
    """The finder's own grouping, for a person to decide, when the model gave no answer."""
    return Recommendation(
        action="merge",
        groups=[RecommendationGroup(member_ids=sorted(str(member.id) for member in members))],
        tier="needs_review",
        source="review_run",
        fingerprint=fingerprint,
        review_run_id=review_run_id,
    )


def _partition_answer(
    ctx: ReviewRunContext,
    *,
    check_id: str,
    members: list[CleanupClusterMember],
    fingerprint: str,
) -> dict[str, Any] | None:
    algorithm_version = f"{CLUSTER_QUESTION_VERSION}:{ctx.llm.model}"
    with Session(ctx.engine) as session:
        cached = get_cached_verdict(
            session,
            stylebook_id=ctx.stylebook_id,
            entity_type=check_id,
            question_kind="cluster",
            fingerprint=fingerprint,
            algorithm_version=algorithm_version,
        )
    if cached is not None:
        return cached
    try:
        answer = run_cluster_partition_llm(
            prompt=build_cluster_partition_prompt(check_id=check_id, members=members),
            model=ctx.llm.model,
            model_config_id=ctx.llm.model_config_id,
            api_key_overlay=ctx.llm.api_key_overlay,
        )
    except Exception as exc:
        if is_llm_auth_error(exc):
            raise
        logger.warning("review run partition call failed check_id=%s: %s", check_id, exc)
        return None
    valid_ids = {str(member.id) for member in members}
    if parse_cluster_partition_response(answer, valid_member_ids=valid_ids) is None:
        return None
    with Session(ctx.engine) as session:
        store_verdict(
            session,
            stylebook_id=ctx.stylebook_id,
            entity_type=check_id,
            question_kind="cluster",
            fingerprint=fingerprint,
            algorithm_version=algorithm_version,
            verdict=answer or {},
            provider_model_id=ctx.llm.model,
            review_run_id=ctx.run_id,
        )
    return answer


def cluster_recommendation(
    ctx: ReviewRunContext, *, check_id: str, item: CleanupCheckItem
) -> Recommendation | None:
    """Rules first; the partition prompt only for clusters the rules cannot settle."""
    with Session(ctx.engine) as session:
        members = load_cluster_members(
            session,
            check_id=check_id,
            stylebook_id=ctx.stylebook_id,
            organization_id=ctx.organization_id,
            member_ids=list(item.canonical_ids),
        )
    if len(members) < 2:
        return None
    fingerprint = cluster_question_fingerprint(check_id, members)
    same_spot = bool((item.payload or {}).get("same_spot"))
    keeper_id = None if same_spot else rules_decisive_keeper(check_id, members)
    if keeper_id is not None:
        return rules_cluster_recommendation(
            members=members, keeper_id=keeper_id, fingerprint=fingerprint, review_run_id=ctx.run_id
        )
    answer = _partition_answer(ctx, check_id=check_id, members=members, fingerprint=fingerprint)
    groups = parse_cluster_partition_response(
        answer, valid_member_ids={str(member.id) for member in members}
    )
    if groups is None:
        return _fallback_cluster_recommendation(
            members, fingerprint=fingerprint, review_run_id=ctx.run_id
        )
    return partition_recommendation(
        check_id=check_id,
        members=members,
        groups=groups,
        fingerprint=fingerprint,
        review_run_id=ctx.run_id,
        model=ctx.llm.model,
        proximity_only=same_spot,
    )


def _cluster_recommendations(
    ctx: ReviewRunContext, check_id: str, items: list[CleanupCheckItem]
) -> dict[str, dict[str, Any]]:
    recommendations: dict[str, dict[str, Any]] = {}
    chunk_size = max(1, ctx.max_workers) * 4
    for start in range(0, len(items), chunk_size):
        ctx.raise_if_cancelled()
        chunk = items[start : start + chunk_size]
        results = ctx.map_parallel(
            lambda item: cluster_recommendation(ctx, check_id=check_id, item=item), chunk
        )
        for item, recommendation in zip(chunk, results, strict=True):
            if recommendation is not None:
                recommendations[item.item_key] = recommendation.model_dump(mode="json")
        _advance(ctx, "duplicates", len(chunk))
    return recommendations


_PHASE_RECOMMENDERS: dict[ReviewPhase, RecommendItems] = {
    "questionable": _questionable_recommendations,
    "duplicates": _cluster_recommendations,
    "mismatches": _list_recommendations("mismatches"),
    "geography": _list_recommendations("geography"),
}


def run_check_phase(ctx: ReviewRunContext, phase: ReviewPhase) -> None:
    recommend = _PHASE_RECOMMENDERS[phase]
    for check_id in PHASE_CHECK_IDS[phase]:
        _run_one_check(ctx, phase, check_id, recommend)
