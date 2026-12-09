"""Review runs and recommendation write-back on the preview cleanup API, plus UI parity."""

from __future__ import annotations

import pytest
from backfield_ai.review_model import (
    ReviewModel,
    ReviewModelUnavailableError,
    list_review_models,
    resolve_review_model,
)
from backfield_db import (
    BackfieldAiModelConfig,
    StylebookCleanupCheckResult,
    StylebookCleanupCheckRun,
    SubstratePerson,
)
from backfield_entities.cleanup.candidates import list_candidates
from backfield_entities.cleanup.check_reads import (
    build_run_scope,
    get_check_results,
    require_check,
    review_fields_by_item_key,
)
from backfield_entities.cleanup.entity_models import cleanup_entity_models
from backfield_entities.cleanup.export import ExportFilters
from backfield_entities.quality.check_runs import cleanup_algorithm_version, cleanup_scope_hash
from backfield_entities.review.candidate_groups import create_recommendation_groups
from backfield_entities.review.queues import review_queues
from backfield_entities.review.recommendation import Recommendation, RecommendationGroup
from backfield_entities.review.write_back import carry_forward_tool_recommendations
from stylebook_api.helpers.candidate_review_display import attach_candidate_reviews

from tests.core_api.cleanup_fixtures import (
    CLEANUP_BASE,
    create_cleanup_key,
    seed_entity,
    seed_foreign_project,
    seed_substrate,
)

REVIEW_MODULE = "core_api.routers.public.cleanup.review"
CHECK_ID = "duplicate-people"
STUB_MODEL = ReviewModel(
    model_config_id="model-1", provider_model_id="gpt-test", litellm_model="gpt-test"
)


@pytest.fixture
def apply_headers(cleanup_client, cleanup_world) -> dict[str, str]:
    return create_cleanup_key(cleanup_client, credential_type="service", scopes=["cleanup:apply"])


@pytest.fixture
def queued(monkeypatch) -> list[tuple[str, list]]:
    calls: list[tuple[str, list]] = []
    monkeypatch.setattr(
        f"{REVIEW_MODULE}.resolve_review_model", lambda _session, _org, **_kw: STUB_MODEL
    )
    monkeypatch.setattr(
        f"{REVIEW_MODULE}.enqueue_worker_task", lambda task, args: calls.append((task, args))
    )
    return calls


def _person(session, world, label: str, *, project_id: int | None = None) -> str:
    return seed_entity(
        session,
        "people",
        stylebook_id=world.stylebook_id,
        project_id=project_id or world.project_id,
        label=label,
        kind="individual",
    ).canonical_id


def _pending(session, world, name: str, reasons: list[dict]) -> int:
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


def _suggestion(target: str, *, fingerprint: str = "fp-1") -> dict:
    return {
        "code": "canonical_suggestion",
        "suggested_action": "link_existing",
        "stylebook_person_canonical_id": target,
        "source": "review_run",
        "tier": "likely",
        "fingerprint": fingerprint,
        "model_confidence": 0.8,
        "reviewed_at": "2026-01-01T00:00:00+00:00",
    }


def _cluster_run(session, world, members: list[str], recommendation: Recommendation) -> int:
    scope = build_run_scope(
        check_id=CHECK_ID, stylebook_id=world.stylebook_id, organization_id=world.organization_id
    )
    run = StylebookCleanupCheckRun(
        stylebook_id=world.stylebook_id,
        check_id=CHECK_ID,
        status="succeeded",
        scope_hash=cleanup_scope_hash(scope),
        algorithm_version=cleanup_algorithm_version(CHECK_ID),
    )
    session.add(run)
    session.commit()
    result = StylebookCleanupCheckResult(
        run_id=str(run.id),
        stylebook_id=world.stylebook_id,
        check_id=CHECK_ID,
        ordinal=0,
        item_kind="cluster",
        item_key="cluster-0",
        label="Cluster",
        canonical_ids_json=members,
        pair_keys_json=[],
        recommendation_json=recommendation.model_dump(mode="json"),
        searchable_text="cluster",
    )
    session.add(result)
    session.commit()
    return int(result.id)


def _keep_separate(fingerprint: str = "cluster-fp") -> Recommendation:
    return Recommendation(
        action="keep_separate", tier="likely", source="review_run", fingerprint=fingerprint
    )


def test_estimate_needs_an_organization_model(cleanup_client, cleanup_world, monkeypatch) -> None:
    def unavailable(_session, _org, **_kw):
        raise ReviewModelUnavailableError("No AI credentials are set up for this organization.")

    monkeypatch.setattr(f"{REVIEW_MODULE}.resolve_review_model", unavailable)
    headers = create_cleanup_key(cleanup_client)

    response = cleanup_client.get(f"{CLEANUP_BASE}/review-runs/estimate", headers=headers)

    assert response.status_code == 422
    assert "credentials" in response.json()["error"]["message"]


def _generative_model(session, world, name: str, *, status: str = "active") -> str:
    cfg = BackfieldAiModelConfig(
        organization_id=world.organization_id,
        name=name,
        provider="openai",
        provider_model_id=f"{name}-id",
        status=status,
    )
    session.add(cfg)
    session.commit()
    return str(cfg.id)


def _chosen_model_id(session, world, **kwargs) -> str:
    return resolve_review_model(session, world.organization_id, **kwargs).model_config_id


def test_review_model_prefers_the_choice_then_the_previous_review(
    cleanup_session, cleanup_world, monkeypatch
) -> None:
    monkeypatch.setattr(
        "backfield_ai.review_model.organization_llm_api_keys", lambda *_a: {"openai": "sk-test"}
    )
    first = _generative_model(cleanup_session, cleanup_world, "beta")
    second = _generative_model(cleanup_session, cleanup_world, "alpha")
    retired = _generative_model(cleanup_session, cleanup_world, "gamma", status="inactive")
    world = cleanup_world

    with pytest.raises(ReviewModelUnavailableError, match="Choose a model"):
        resolve_review_model(cleanup_session, world.organization_id)
    with pytest.raises(ReviewModelUnavailableError, match="not available"):
        resolve_review_model(cleanup_session, world.organization_id, model_config_id=retired)

    assert _chosen_model_id(cleanup_session, world, model_config_id=first) == first
    assert _chosen_model_id(cleanup_session, world, previous_model_config_id=second) == second
    assert (
        _chosen_model_id(
            cleanup_session, world, model_config_id=first, previous_model_config_id=second
        )
        == first
    )
    with pytest.raises(ReviewModelUnavailableError, match="Choose a model"):
        resolve_review_model(
            cleanup_session, world.organization_id, previous_model_config_id=retired
        )
    assert [
        choice.name for choice in list_review_models(cleanup_session, world.organization_id)
    ] == [
        "alpha",
        "beta",
    ]


def test_start_asks_for_confirmation_then_queues_one_review(
    cleanup_client, cleanup_world, cleanup_session, apply_headers, queued, monkeypatch
) -> None:
    monkeypatch.setenv("BACKFIELD_REVIEW_CONFIRM_MODEL_CALLS", "0")
    _pending(cleanup_session, cleanup_world, "Ada", [{"code": "ambiguous_canonical_match"}])
    url = f"{CLEANUP_BASE}/review-runs"

    estimate = cleanup_client.get(f"{url}/estimate", headers=apply_headers).json()
    unconfirmed = cleanup_client.post(url, headers=apply_headers, json={})
    started = cleanup_client.post(url, headers=apply_headers, json={"confirm": True})
    again = cleanup_client.post(url, headers=apply_headers, json={"confirm": True})
    latest = cleanup_client.get(f"{url}/latest", headers=apply_headers)

    assert estimate["model_calls"] >= 1
    assert estimate["provider_model_id"] == "gpt-test"
    assert unconfirmed.status_code == 409
    assert unconfirmed.json()["error"]["details"]["reason"] == "confirmation_required"
    details = unconfirmed.json()["error"]["details"]
    assert details["estimate"]["model_calls"] == estimate["model_calls"]
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "queued"
    assert queued == [("worker.tasks.execute_review_run", [started.json()["id"]])]
    assert again.status_code == 409
    assert again.json()["error"]["details"]["reason"] == "review_running"
    assert latest.json()["id"] == started.json()["id"]


def test_a_review_the_broker_refuses_fails_and_frees_the_next_start(
    cleanup_client, cleanup_world, cleanup_session, apply_headers, queued, monkeypatch
) -> None:
    monkeypatch.setenv("BACKFIELD_REVIEW_CONFIRM_MODEL_CALLS", "0")
    _pending(cleanup_session, cleanup_world, "Ada", [{"code": "ambiguous_canonical_match"}])
    url = f"{CLEANUP_BASE}/review-runs"

    def broker_down(_task, _args):
        raise ConnectionError("redis unreachable")

    monkeypatch.setattr(f"{REVIEW_MODULE}.enqueue_worker_task", broker_down)
    refused = cleanup_client.post(url, headers=apply_headers, json={"confirm": True})
    latest = cleanup_client.get(f"{url}/latest", headers=apply_headers).json()
    monkeypatch.setattr(f"{REVIEW_MODULE}.enqueue_worker_task", lambda _task, _args: None)
    retried = cleanup_client.post(url, headers=apply_headers, json={"confirm": True})

    assert refused.status_code == 503
    assert refused.json()["error"]["message"] == "The review could not be queued."
    assert latest["status"] == "failed"
    assert latest["error_message"] == "The review could not be queued."
    assert latest["finished_at"] is not None
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "queued"


def test_starting_a_review_needs_cleanup_apply(cleanup_client, cleanup_world, queued) -> None:
    headers = create_cleanup_key(cleanup_client, scopes=["cleanup:read"])
    response = cleanup_client.post(f"{CLEANUP_BASE}/review-runs", headers=headers, json={})
    assert response.status_code == 403
    assert queued == []


def test_tool_write_back_lands_only_on_the_current_question(
    cleanup_client, cleanup_world, cleanup_session, apply_headers
) -> None:
    first = _person(cleanup_session, cleanup_world, "Ada Lovelace")
    second = _person(cleanup_session, cleanup_world, "Augusta Ada King")
    candidate = _pending(cleanup_session, cleanup_world, "A. Lovelace", [_suggestion(first)])
    url = f"{CLEANUP_BASE}/recommendations"
    item = {
        "item_id": "w1",
        "kind": "candidate",
        "entity": "people",
        "candidate_id": candidate,
        "action": "link",
        "target_canonical_id": second,
        "model": "tool-model",
        "model_confidence": 0.95,
        "rationale": "Same person, married name.",
    }

    stale = cleanup_client.post(
        url, headers=apply_headers, json={"items": [{**item, "fingerprint": "old"}]}
    ).json()
    written = cleanup_client.post(
        url, headers=apply_headers, json={"items": [{**item, "fingerprint": "fp-1"}]}
    ).json()
    [queued_item] = cleanup_client.get(
        f"{CLEANUP_BASE}/candidates/people", headers=apply_headers
    ).json()["items"]

    assert stale["items"][0]["reason"] == "recommendation_changed"
    assert written["items"][0]["status"] == "applied", written
    recommendation = queued_item["recommendation"]
    assert recommendation["source"] == "cleanup_tool"
    assert recommendation["target_canonical_id"] == second
    assert recommendation["tier"] == "confident"
    assert recommendation["fingerprint"] == "fp-1"


def test_tool_write_back_refuses_a_candidate_in_another_organization(
    cleanup_client, cleanup_world, cleanup_session, apply_headers
) -> None:
    target = _person(cleanup_session, cleanup_world, "Ada Lovelace")
    foreign = seed_substrate(
        cleanup_session,
        "people",
        canonical_id=None,
        project_id=seed_foreign_project(cleanup_session, cleanup_world),
        name="A. Lovelace",
        kind="individual",
        link_status="pending",
        review_reasons=[_suggestion(target)],
    )

    response = cleanup_client.post(
        f"{CLEANUP_BASE}/recommendations",
        headers=apply_headers,
        json={
            "items": [
                {
                    "item_id": "w1",
                    "kind": "candidate",
                    "entity": "people",
                    "candidate_id": foreign,
                    "fingerprint": "fp-1",
                    "action": "defer",
                }
            ]
        },
    ).json()

    assert response["items"][0]["reason"] == "not_found"
    cleanup_session.expire_all()
    row = cleanup_session.get(SubstratePerson, foreign)
    assert row is not None
    assert row.canonical_review_reasons_json == [_suggestion(target)]


def test_tool_write_back_validates_cluster_groups(
    cleanup_client, cleanup_world, cleanup_session, apply_headers
) -> None:
    left = _person(cleanup_session, cleanup_world, "Mary Jackson")
    right = _person(cleanup_session, cleanup_world, "Mary W Jackson")
    outsider = _person(cleanup_session, cleanup_world, "Someone Else")
    result_id = _cluster_run(cleanup_session, cleanup_world, [left, right], _keep_separate())
    url = f"{CLEANUP_BASE}/recommendations"
    item = {
        "item_id": "w1",
        "kind": "check_result",
        "result_id": result_id,
        "fingerprint": "cluster-fp",
        "action": "merge",
        "model_confidence": 0.75,
    }

    invalid = cleanup_client.post(
        url,
        headers=apply_headers,
        json={"items": [{**item, "groups": [{"member_ids": [left, outsider]}]}]},
    ).json()
    written = cleanup_client.post(
        url,
        headers=apply_headers,
        json={"items": [{**item, "groups": [{"member_ids": [left, right], "keeper_id": left}]}]},
    ).json()

    assert invalid["items"][0]["reason"] == "invalid_item"
    assert written["items"][0]["status"] == "applied", written
    stored = cleanup_session.get(StylebookCleanupCheckResult, result_id)
    cleanup_session.refresh(stored)
    assert stored.recommendation_json["action"] == "merge"
    assert stored.recommendation_json["source"] == "cleanup_tool"
    assert stored.recommendation_json["tier"] == "likely"


def test_review_runs_keep_a_tool_answer_while_the_question_is_unchanged(
    cleanup_session, cleanup_world
) -> None:
    left = _person(cleanup_session, cleanup_world, "Dorothy Vaughan")
    right = _person(cleanup_session, cleanup_world, "Dorothy J Vaughan")
    tool_answer = Recommendation(
        action="merge",
        groups=[RecommendationGroup(member_ids=[left, right], keeper_id=left)],
        tier="confident",
        source="cleanup_tool",
        fingerprint="cluster-fp",
    )
    _cluster_run(cleanup_session, cleanup_world, [left, right], tool_answer)
    scope_hash = cleanup_scope_hash(
        build_run_scope(
            check_id=CHECK_ID,
            stylebook_id=cleanup_world.stylebook_id,
            organization_id=cleanup_world.organization_id,
        )
    )

    def carried(fingerprint: str) -> dict:
        return carry_forward_tool_recommendations(
            cleanup_session,
            stylebook_id=cleanup_world.stylebook_id,
            check_id=CHECK_ID,
            scope_hash=scope_hash,
            recommendations={"cluster-0": _keep_separate(fingerprint).model_dump(mode="json")},
        )["cluster-0"]

    assert carried("cluster-fp")["source"] == "cleanup_tool"
    assert carried("new-question")["source"] == "review_run"


def test_stylebook_ui_and_public_api_serialize_the_same_review_fields(
    cleanup_session, cleanup_world
) -> None:
    left = _person(cleanup_session, cleanup_world, "Katherine Johnson")
    right = _person(cleanup_session, cleanup_world, "Katherine G Johnson")
    result_id = _cluster_run(cleanup_session, cleanup_world, [left, right], _keep_separate())
    check = require_check(CHECK_ID)
    run = cleanup_session.get(StylebookCleanupCheckResult, result_id)
    run_row = cleanup_session.get(StylebookCleanupCheckRun, run.run_id)

    public = get_check_results(
        cleanup_session,
        check,
        scope=build_run_scope(
            check_id=CHECK_ID,
            stylebook_id=cleanup_world.stylebook_id,
            organization_id=cleanup_world.organization_id,
        ),
        queue_scope="stylebook",
        project_id=None,
        filters=ExportFilters(),
        query=None,
        cursor=None,
        limit=10,
    )
    ui = review_fields_by_item_key(cleanup_session, check_id=CHECK_ID, run=run_row, rows=[run])

    [public_item] = public.items
    ui_item = ui[public_item.item_key]
    assert ui_item.result_id == public_item.result_id
    assert ui_item.recommendation == public_item.recommendation
    assert ui_item.changed_since_review == public_item.changed_since_review

    candidate = _pending(cleanup_session, cleanup_world, "K. Johnson", [_suggestion(left)])
    models = cleanup_entity_models("people")
    page = list_candidates(
        cleanup_session,
        models,
        stylebook_id=cleanup_world.stylebook_id,
        project_ids=[cleanup_world.project_id],
        queue_scope="project",
        status="open",
        q=None,
        kind=None,
        needs_review=None,
        date_filters=ExportFilters(),
        cursor=None,
        limit=10,
    )
    row = cleanup_session.get(models.substrate, candidate)
    [ui_candidate] = attach_candidate_reviews(
        cleanup_session,
        stylebook_id=cleanup_world.stylebook_id,
        entity_type="person",
        project_ids=[cleanup_world.project_id],
        rows=[row],
        candidates=[{"id": candidate}],
    )
    [public_candidate] = page.items
    assert ui_candidate["recommendation"] == public_candidate.recommendation.model_dump(mode="json")
    assert ui_candidate["changed_since_review"] == public_candidate.changed_since_review


def _create_suggestion(fingerprint: str) -> dict:
    return {
        "code": "canonical_suggestion",
        "suggested_action": "materialize_new",
        "source": "review_run",
        "tier": "confident",
        "fingerprint": fingerprint,
        "model_confidence": 0.95,
        "reviewed_at": "2026-01-01T00:00:00+00:00",
    }


def test_same_name_create_recommendations_form_one_group(cleanup_session, cleanup_world) -> None:
    first = _pending(cleanup_session, cleanup_world, "Ada Lovelace", [_create_suggestion("fp-ada")])
    second = _pending(
        cleanup_session, cleanup_world, "Ada Lovelace", [_create_suggestion("fp-ada")]
    )
    other = _pending(cleanup_session, cleanup_world, "Ada Lovelace", [_create_suggestion("fp-2")])
    rows = [cleanup_session.get(SubstratePerson, cid) for cid in (first, second, other)]

    groups = create_recommendation_groups(
        cleanup_session, entity_type="person", project_ids=[cleanup_world.project_id], rows=rows
    )

    assert groups == {first: sorted([first, second]), second: sorted([first, second])}


def test_review_queues_list_candidates_then_checks_with_tier_counts(
    cleanup_session, cleanup_world
) -> None:
    target = _person(cleanup_session, cleanup_world, "Grace Hopper")
    _pending(cleanup_session, cleanup_world, "Grace Hopper", [_suggestion(target)])
    _pending(cleanup_session, cleanup_world, "New Person", [_create_suggestion("fp-new")])
    members = [
        _person(cleanup_session, cleanup_world, "Alan Turing"),
        _person(cleanup_session, cleanup_world, "Alan M. Turing"),
    ]
    _cluster_run(cleanup_session, cleanup_world, members, _keep_separate())

    queues = review_queues(
        cleanup_session,
        stylebook_id=cleanup_world.stylebook_id,
        organization_id=cleanup_world.organization_id,
        candidate_project_ids=[cleanup_world.project_id],
    ).queues

    assert [queue.kind for queue in queues[:3]] == ["candidates"] * 3
    assert queues[3].check_id == "questionable-person-canonicals"
    people = next(queue for queue in queues if queue.id == "candidates-people")
    assert people.counts.open == 2
    assert people.counts.tiers.likely == 1
    assert people.counts.tiers.confident == 1
    duplicates = next(queue for queue in queues if queue.check_id == CHECK_ID)
    assert duplicates.counts.open == 1
    assert duplicates.status == "succeeded"
