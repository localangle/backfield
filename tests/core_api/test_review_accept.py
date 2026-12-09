"""Accepting review recommendations through the cleanup ledger, plus read-time staleness."""

from __future__ import annotations

from backfield_db import StylebookCleanupCheckResult, StylebookCleanupCheckRun
from backfield_entities.cleanup.entity_models import cleanup_entity_models
from backfield_entities.cleanup.envelope import REASON_NOT_FOUND
from backfield_entities.cleanup.ledger import ActionCaller
from backfield_entities.review.accept import (
    REASON_ALREADY_RESOLVED,
    REASON_CHANGED_SINCE_REVIEW,
    REASON_RECOMMENDATION_CHANGED,
    RecommendationAcceptItem,
    RecommendationAcceptRequest,
    accept_recommendations,
)
from backfield_entities.review.recommendation import Recommendation, RecommendationGroup
from backfield_entities.review.staleness import candidate_reviews, reviewed_item_state

from tests.core_api.cleanup_fixtures import seed_entity, seed_foreign_project, seed_substrate

CALLER = ActionCaller(credential_id=None, credential_label="editor@example.com", actor_user_id=1)


def _suggestion(action: str, *, fingerprint: str = "fp-1", target: str | None = None) -> dict:
    reason: dict = {
        "code": "canonical_suggestion",
        "suggested_action": action,
        "source": "review_run",
        "tier": "confident",
        "fingerprint": fingerprint,
        "reviewed_at": "2026-01-01T00:00:00+00:00",
    }
    if target is not None:
        reason["stylebook_person_canonical_id"] = target
    return reason


def _pending(session, world, name: str, reasons: list[dict] | None = None) -> int:
    return seed_substrate(
        session,
        "people",
        canonical_id=None,
        project_id=world.project_id,
        name=name,
        kind="individual",
        link_status="pending",
        review_reasons=reasons,
    )


def _person(session, world, label: str) -> str:
    return seed_entity(
        session,
        "people",
        stylebook_id=world.stylebook_id,
        project_id=world.project_id,
        label=label,
        kind="individual",
    ).canonical_id


def _accept(session, world, *items: RecommendationAcceptItem):
    return accept_recommendations(
        session,
        stylebook_id=world.stylebook_id,
        organization_id=world.organization_id,
        body=RecommendationAcceptRequest(items=list(items)),
        caller=CALLER,
        reindex=None,
    )


def _linked_canonical(session, candidate_id: int) -> str | None:
    session.expire_all()
    models = cleanup_entity_models("people")
    row = session.get(models.substrate, candidate_id)
    return getattr(row, models.substrate_canonical_column)


def test_create_recommendation_makes_one_record_and_links_the_group(
    cleanup_session, cleanup_world
) -> None:
    first = _pending(
        cleanup_session, cleanup_world, "Ada Lovelace", [_suggestion("materialize_new")]
    )
    second = _pending(
        cleanup_session, cleanup_world, "Ada Lovelace", [_suggestion("materialize_new")]
    )

    response = _accept(
        cleanup_session,
        cleanup_world,
        RecommendationAcceptItem(
            item_id="c1",
            kind="candidate",
            entity="people",
            candidate_id=first,
            group_candidate_ids=[second],
            fingerprint="fp-1",
        ),
    )

    [result] = response.items
    assert result.status == "applied", result
    assert result.applied_changes == 2
    created = _linked_canonical(cleanup_session, first)
    assert created is not None
    assert _linked_canonical(cleanup_session, second) == created


def test_group_with_a_changed_peer_is_refused_without_changes(
    cleanup_session, cleanup_world
) -> None:
    first = _pending(
        cleanup_session, cleanup_world, "Ada Lovelace", [_suggestion("materialize_new")]
    )
    relinked = _pending(
        cleanup_session,
        cleanup_world,
        "Ada Lovelace",
        [_suggestion("materialize_new", fingerprint="fp-newer")],
    )

    response = _accept(
        cleanup_session,
        cleanup_world,
        RecommendationAcceptItem(
            item_id="c1",
            kind="candidate",
            entity="people",
            candidate_id=first,
            group_candidate_ids=[relinked],
            fingerprint="fp-1",
        ),
    )

    [result] = response.items
    assert result.status == "error"
    assert result.reason == REASON_RECOMMENDATION_CHANGED
    assert _linked_canonical(cleanup_session, first) is None
    assert _linked_canonical(cleanup_session, relinked) is None


def test_candidate_in_another_organization_is_not_found(cleanup_session, cleanup_world) -> None:
    foreign = seed_substrate(
        cleanup_session,
        "people",
        canonical_id=None,
        project_id=seed_foreign_project(cleanup_session, cleanup_world),
        name="Grace Hopper",
        kind="individual",
        link_status="pending",
        review_reasons=[_suggestion("defer")],
    )

    response = _accept(
        cleanup_session,
        cleanup_world,
        RecommendationAcceptItem(
            item_id="c1",
            kind="candidate",
            entity="people",
            candidate_id=foreign,
            fingerprint="fp-1",
        ),
    )

    [result] = response.items
    assert result.status == "error"
    assert result.reason == REASON_NOT_FOUND


def test_stale_fingerprint_is_refused_without_changes(cleanup_session, cleanup_world) -> None:
    candidate = _pending(cleanup_session, cleanup_world, "Grace Hopper", [_suggestion("defer")])

    response = _accept(
        cleanup_session,
        cleanup_world,
        RecommendationAcceptItem(
            item_id="c1",
            kind="candidate",
            entity="people",
            candidate_id=candidate,
            fingerprint="older-question",
        ),
    )

    [result] = response.items
    assert result.status == "error"
    assert result.reason == REASON_RECOMMENDATION_CHANGED
    assert _linked_canonical(cleanup_session, candidate) is None


def test_link_to_a_retired_record_is_flagged_and_refused(cleanup_session, cleanup_world) -> None:
    target = _person(cleanup_session, cleanup_world, "Alan Turing")
    reasons = [_suggestion("link_existing", target=target)]
    candidate = _pending(cleanup_session, cleanup_world, "A. Turing", reasons)
    models = cleanup_entity_models("people")
    canonical = cleanup_session.get(models.canonical, target)
    canonical.status = "merged"
    cleanup_session.add(canonical)
    cleanup_session.commit()

    [(recommendation, changed)] = candidate_reviews(
        cleanup_session,
        stylebook_id=cleanup_world.stylebook_id,
        entity_type="person",
        reasons=[reasons],
    )
    assert recommendation is not None and recommendation.action == "link"
    assert changed is True

    response = _accept(
        cleanup_session,
        cleanup_world,
        RecommendationAcceptItem(
            item_id="c1",
            kind="candidate",
            entity="people",
            candidate_id=candidate,
            fingerprint="fp-1",
        ),
    )
    assert response.items[0].reason == REASON_CHANGED_SINCE_REVIEW
    assert _linked_canonical(cleanup_session, candidate) is None


def _cluster_result(session, world, member_ids: list[str], recommendation: Recommendation) -> int:
    run = StylebookCleanupCheckRun(
        stylebook_id=world.stylebook_id,
        check_id="duplicate-people",
        status="succeeded",
        scope_hash="test",
        algorithm_version="test",
    )
    session.add(run)
    session.commit()
    result = StylebookCleanupCheckResult(
        run_id=str(run.id),
        stylebook_id=world.stylebook_id,
        check_id="duplicate-people",
        ordinal=0,
        item_kind="cluster",
        item_key="cluster-1",
        canonical_ids_json=member_ids,
        pair_keys_json=[],
        recommendation_json=recommendation.model_dump(mode="json"),
        searchable_text="",
    )
    session.add(result)
    session.commit()
    return int(result.id)


def _status(session, canonical_id: str) -> str | None:
    """None once a merge has removed the record."""
    session.expire_all()
    row = session.get(cleanup_entity_models("people").canonical, canonical_id)
    return str(row.status) if row is not None else None


def test_split_merges_the_group_and_keeps_the_rest_separate(cleanup_session, cleanup_world) -> None:
    keeper = _person(cleanup_session, cleanup_world, "Katherine Johnson")
    duplicate = _person(cleanup_session, cleanup_world, "Katherine G Johnson")
    other = _person(cleanup_session, cleanup_world, "Katherine Jones")
    recommendation = Recommendation(
        action="split",
        groups=[RecommendationGroup(member_ids=[keeper, duplicate], keeper_id=keeper)],
        tier="likely",
        source="review_run",
        fingerprint="cluster-fp",
    )
    result_id = _cluster_result(
        cleanup_session, cleanup_world, [keeper, duplicate, other], recommendation
    )

    response = _accept(
        cleanup_session,
        cleanup_world,
        RecommendationAcceptItem(
            item_id="r1", kind="check_result", result_id=result_id, fingerprint="cluster-fp"
        ),
    )

    [result] = response.items
    assert result.status == "applied", result
    assert result.applied_changes == 2
    assert _status(cleanup_session, keeper) == "active"
    assert _status(cleanup_session, duplicate) != "active"
    assert _status(cleanup_session, other) == "active"


def test_cluster_with_one_active_member_is_hidden_and_resolved(
    cleanup_session, cleanup_world
) -> None:
    left = _person(cleanup_session, cleanup_world, "Mary Jackson")
    right = _person(cleanup_session, cleanup_world, "Mary W Jackson")
    recommendation = Recommendation(
        action="merge",
        groups=[RecommendationGroup(member_ids=[left, right], keeper_id=left)],
        tier="confident",
        source="review_run",
        fingerprint="pair-fp",
    )
    result_id = _cluster_result(cleanup_session, cleanup_world, [left, right], recommendation)
    state = reviewed_item_state(
        item_kind="cluster",
        canonical_ids=[left, right],
        recommendation_json=recommendation.model_dump(mode="json"),
        active_ids={left},
        changed_ids=set(),
    )
    assert state.hidden is True
    assert state.recommendation is not None and state.recommendation.groups == []

    canonical = cleanup_session.get(cleanup_entity_models("people").canonical, right)
    canonical.status = "merged"
    cleanup_session.add(canonical)
    cleanup_session.commit()

    response = _accept(
        cleanup_session,
        cleanup_world,
        RecommendationAcceptItem(
            item_id="r1", kind="check_result", result_id=result_id, fingerprint="pair-fp"
        ),
    )
    assert response.items[0].status == "noop"
    assert response.items[0].reason == REASON_ALREADY_RESOLVED
