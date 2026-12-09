from __future__ import annotations

import json
from typing import Any

import pytest
from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    BackfieldWorkspace,
    StylebookCleanupCheckResult,
    StylebookCleanupCheckRun,
    StylebookLocationAlias,
    StylebookLocationCanonical,
    StylebookReviewRun,
    StylebookReviewVerdict,
    SubstrateLocation,
)
from backfield_entities.canonical.candidate_review import merge_review_recommendation_reasons
from backfield_entities.canonical.link import CANONICAL_LINK_PENDING
from backfield_entities.canonical.plan_types import (
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    other_name_defer_plan,
)
from backfield_entities.catalog.bootstrap import ensure_default_stylebook_for_organization
from backfield_entities.matching.spatial import isolated_point_pairs
from backfield_entities.quality.cluster_partition import (
    CleanupClusterMember,
    CleanupClusterPartitionGroup,
)
from backfield_entities.review.check_recommendations import (
    partition_recommendation,
    rules_decisive_keeper,
)
from backfield_entities.review.recommendation import (
    Recommendation,
    assign_tier,
    candidate_recommendation_from_reasons,
)
from backfield_entities.review.runs import (
    ReviewRunActiveError,
    create_review_run,
    load_progress,
)
from sqlmodel import Session, SQLModel, create_engine, select
from worker.substrate.review import batched_adjudication
from worker.substrate.review.candidate_phase import candidate_unchanged
from worker.substrate.review.candidate_recommendations import (
    CandidateReviewPrepared,
    adjudication_answer_from_prior,
    candidate_question_fingerprint,
    review_recommendation_fields,
)
from worker.substrate.review.llm_auth import ReviewLlmContext, ReviewSetupError
from worker.substrate.review.run import execute_review_run
from worker.substrate.review.run_context import ReviewRunCancelled

from tests.project_helpers import project_ownership_fields


@pytest.fixture()
def engine():
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    return engine


def _bootstrap(session: Session) -> tuple[int, int, int]:
    organization = BackfieldOrganization(name="Review Run", slug="review-run")
    session.add(organization)
    session.commit()
    session.refresh(organization)
    organization_id = int(organization.id)  # type: ignore[arg-type]
    stylebook = ensure_default_stylebook_for_organization(session, organization_id)
    stylebook_id = int(stylebook.id)  # type: ignore[arg-type]
    workspace = BackfieldWorkspace(
        organization_id=organization_id,
        stylebook_id=stylebook_id,
        name="Review Run",
        slug="review-run",
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    project = BackfieldProject(
        **project_ownership_fields(session, organization_id, workspace_id=int(workspace.id)),
        organization_id=organization_id,
        workspace_id=int(workspace.id),  # type: ignore[arg-type]
        name="Review Run",
        slug="review-run",
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    return organization_id, stylebook_id, int(project.id)  # type: ignore[arg-type]


def _adjudication_prepared(prompt: str, candidate_ids: list[str]) -> Any:
    return batched_adjudication.LocationAdjudicationPrepared(
        location=None,  # type: ignore[arg-type]
        model="gpt-test",
        model_config_id=None,
        candidates=tuple((cid, cid, None, None, None, None, None, None) for cid in candidate_ids),
        prompt=prompt,
    )


def _link_answer(canonical_id: str, confidence: float = 0.95) -> dict[str, Any]:
    return {
        "decision": "link_existing",
        "canonical_id": canonical_id,
        "confidence": confidence,
        "same_identity": True,
        "conflicting_identity_evidence": False,
        "rationale": "same",
    }


def test_batched_adjudication_asks_missing_questions_one_at_a_time(monkeypatch) -> None:
    prompts: list[str] = []

    def fake_call(prompt: str, **_kwargs: Any) -> str:
        prompts.append(prompt)
        if prompt.startswith("You will answer"):
            # Only the first question comes back; the second must be retried alone.
            return json.dumps({"answers": [{"question": 1, **_link_answer("a")}]})
        return json.dumps(_link_answer("b"))

    monkeypatch.setattr(batched_adjudication, "call_llm", fake_call)
    answers = batched_adjudication.adjudicate_batch(
        [_adjudication_prepared("Q one", ["a"]), _adjudication_prepared("Q two", ["b"])],
        key_kwargs={"openai_api_key": "k"},
    )

    assert [answer["canonical_id"] for answer in answers if answer] == ["a", "b"]
    assert len(prompts) == 2
    assert "### Question 2\nQ two" in prompts[0]


def test_batched_answers_reject_unknown_candidates() -> None:
    prepared = [_adjudication_prepared("Q", ["a"])]
    answers = batched_adjudication.parse_batched_answers(
        {"answers": [{"question": 1, **_link_answer("not-offered")}]}, prepared
    )
    assert answers == [None]


def test_assign_tier_rules_and_proximity() -> None:
    assert assign_tier(rules_decisive=True, model_confidence=None) == "confident"
    assert assign_tier(rules_decisive=False, model_confidence=0.95) == "confident"
    assert assign_tier(rules_decisive=False, model_confidence=0.75) == "likely"
    assert assign_tier(rules_decisive=False, model_confidence=0.5) == "needs_review"
    assert (
        assign_tier(rules_decisive=False, model_confidence=0.99, proximity_only=True)
        == "needs_review"
    )


def _prepared_with_model_question() -> CandidateReviewPrepared:
    return CandidateReviewPrepared(
        entity_type="location",
        candidate_id=1,
        plan=CanonicalPersistPlan(decision=CanonicalPersistDecision.DEFER),
        adjudication=_adjudication_prepared("prompt", ["canon-a"]),
        fingerprint="fp",
        question_canonical_ids=("canon-a",),
        prior=None,
    )


def _tier_for(plan: CanonicalPersistPlan, answer: dict[str, Any]) -> str:
    fields = review_recommendation_fields(
        prepared=_prepared_with_model_question(),
        resolved_plan=plan,
        llm_data=answer,
        review_run_id="run",
        model="gpt-test",
    )
    return str(fields["tier"])


def test_model_confidence_backs_the_tier_only_when_the_plan_follows_the_model() -> None:
    linked = CanonicalPersistPlan(
        decision=CanonicalPersistDecision.LINK_EXISTING, existing_canonical_id="canon-a"
    )
    created = CanonicalPersistPlan(decision=CanonicalPersistDecision.MATERIALIZE_NEW)
    no_match = {**_link_answer("canon-a", 0.99), "decision": "no_match", "canonical_id": None}

    assert _tier_for(linked, _link_answer("canon-a", 0.99)) == "confident"
    assert _tier_for(created, no_match) == "confident"
    # A check refused the model's link, so 0.99 says nothing about creating a new entry.
    assert _tier_for(created, _link_answer("canon-a", 0.99)) == "needs_review"
    assert _tier_for(linked, _link_answer("canon-b", 0.99)) == "needs_review"


def test_old_suggestions_without_fingerprint_need_review() -> None:
    recommendation = candidate_recommendation_from_reasons(
        [
            {"code": "canonical_adjudication", "confidence": 0.97, "model": "gpt-old"},
            {
                "code": "canonical_suggestion",
                "source": "canonical_adjudication",
                "suggested_action": "link_existing",
                "stylebook_location_canonical_id": "c1",
                "tier": "confident",
            },
        ]
    )
    assert recommendation is not None
    assert recommendation.action == "link"
    assert recommendation.target_canonical_id == "c1"
    assert recommendation.tier == "needs_review"
    assert recommendation.model_confidence == 0.97
    assert recommendation.source == "ingest"


def test_merge_helper_replaces_recommendations_but_keeps_ingest_context() -> None:
    raw = [
        {"code": "geocode_quality_warning", "message": "low precision"},
        {"code": "deferred_policy", "places_bucket": "review"},
        {"code": "canonical_adjudication", "confidence": 0.4},
        {"code": "canonical_suggestion", "suggested_action": "materialize_new"},
    ]
    merged = merge_review_recommendation_reasons(
        raw,
        plan_reasons=[{"code": "ambiguous_canonical_match", "best_canonical_id": "c1"}],
        suggestion={"code": "canonical_suggestion", "suggested_action": "link_existing"},
        also_replace_codes=frozenset({"deferred_policy"}),
    )
    codes = [reason["code"] for reason in merged]
    assert codes == [
        "geocode_quality_warning",
        "ambiguous_canonical_match",
        "canonical_suggestion",
    ]
    assert merged[-1]["suggested_action"] == "link_existing"
    again = merge_review_recommendation_reasons(
        merged,
        plan_reasons=[{"code": "ambiguous_canonical_match", "best_canonical_id": "c1"}],
        suggestion={"code": "canonical_suggestion", "suggested_action": "link_existing"},
    )
    assert again == merged


def _prepared(
    *, fingerprint: str, prior: Recommendation | None, question_ids: tuple[str, ...]
) -> CandidateReviewPrepared:
    return CandidateReviewPrepared(
        entity_type="location",
        candidate_id=1,
        plan=CanonicalPersistPlan(decision=CanonicalPersistDecision.DEFER),
        adjudication=None,
        fingerprint=fingerprint,
        question_canonical_ids=question_ids,
        prior=prior,
    )


def test_candidate_skipped_only_when_question_and_canonicals_are_unchanged() -> None:
    prior = Recommendation(
        action="link",
        target_canonical_id="c1",
        tier="confident",
        source="review_run",
        fingerprint="fp",
        model_confidence=0.95,
    )
    same = _prepared(fingerprint="fp", prior=prior, question_ids=("c1", "c2"))
    assert candidate_unchanged(same, touched_canonical_ids=set()) is True
    assert candidate_unchanged(same, touched_canonical_ids={"c2"}) is False
    assert candidate_unchanged(same, touched_canonical_ids=None) is False
    changed = _prepared(fingerprint="new", prior=prior, question_ids=("c1",))
    assert candidate_unchanged(changed, touched_canonical_ids=set()) is False


def test_a_new_other_name_suggestion_is_a_new_question() -> None:
    plain = CanonicalPersistPlan(decision=CanonicalPersistDecision.DEFER)
    suggesting = other_name_defer_plan(
        other_names=["Eric Jaglicic"], canonical_ids=["c9"], kind="person"
    )

    def fingerprint(plan: CanonicalPersistPlan) -> str:
        return candidate_question_fingerprint(
            entity_type="person",
            normalized_name="blaxican",
            candidate_type=None,
            plan=plan,
            question_canonical_ids=(),
        )

    assert fingerprint(plain) != fingerprint(suggesting)

    prior = Recommendation(
        action="defer", tier="needs_review", source="review_run", fingerprint="fp"
    )
    prepared = CandidateReviewPrepared(
        entity_type="person",
        candidate_id=1,
        plan=suggesting,
        adjudication=None,
        fingerprint="fp",
        question_canonical_ids=(),
        prior=prior,
    )
    assert candidate_unchanged(prepared, touched_canonical_ids={"c9"}) is False


def test_prior_link_reused_only_when_target_is_still_offered() -> None:
    prior = Recommendation(
        action="link",
        target_canonical_id="c1",
        tier="needs_review",
        source="ingest",
        model_confidence=0.93,
    )
    offered = _prepared(fingerprint="fp", prior=prior, question_ids=("c1", "c2"))
    answer = adjudication_answer_from_prior(offered)
    assert answer is not None and answer["canonical_id"] == "c1"
    gone = _prepared(fingerprint="fp", prior=prior, question_ids=("c3",))
    assert adjudication_answer_from_prior(gone) is None
    create = prior.model_copy(update={"action": "create", "target_canonical_id": None})
    assert (
        adjudication_answer_from_prior(
            _prepared(fingerprint="fp", prior=create, question_ids=("c1",))
        )
        is None
    )


def _member(member_id: str, label: str, *, links: int = 0) -> CleanupClusterMember:
    return CleanupClusterMember(
        id=member_id,
        label=label,
        linked_substrate_count=links,
        mention_count=0,
        person_type="individual",
    )


def test_identical_cluster_names_are_rules_decisive() -> None:
    members = [_member("a", "Jane Doe"), _member("b", "jane  doe", links=3)]
    assert rules_decisive_keeper("duplicate-people", members) == "b"
    assert rules_decisive_keeper("duplicate-people", [*members, _member("c", "J. Doe")]) is None


def test_partition_recommendation_shapes() -> None:
    members = [_member("a", "A"), _member("b", "B"), _member("c", "C")]
    split = partition_recommendation(
        check_id="duplicate-people",
        members=members,
        groups=[
            CleanupClusterPartitionGroup(member_ids=("a", "b"), confidence=0.95, rationale=None),
            CleanupClusterPartitionGroup(member_ids=("c",), confidence=0.8, rationale=None),
        ],
        fingerprint="fp",
        review_run_id="run",
        model="gpt-test",
    )
    assert split.action == "split"
    assert split.tier == "likely"
    keep = partition_recommendation(
        check_id="duplicate-people",
        members=members[:2],
        groups=[
            CleanupClusterPartitionGroup(member_ids=("a",), confidence=0.95, rationale=None),
            CleanupClusterPartitionGroup(member_ids=("b",), confidence=0.95, rationale=None),
        ],
        fingerprint="fp",
        review_run_id="run",
        model="gpt-test",
        proximity_only=True,
    )
    assert keep.action == "keep_separate"
    assert keep.tier == "needs_review"


def _point_canonical(stylebook_id: int, label: str, lon: float, lat: float) -> Any:
    return StylebookLocationCanonical(
        stylebook_id=stylebook_id,
        label=label,
        slug=label.lower().replace(" ", "-"),
        location_type="place",
        status="active",
        geometry_json={"type": "Point", "coordinates": [lon, lat]},
    )


def test_isolated_point_pairs_skip_dense_spots(engine) -> None:
    with Session(engine) as session:
        _organization_id, stylebook_id, _project_id = _bootstrap(session)
        session.add_all(
            [
                _point_canonical(stylebook_id, "Lone A", -87.60, 41.80),
                _point_canonical(stylebook_id, "Lone B", -87.6001, 41.80),
                _point_canonical(stylebook_id, "Mall 1", -87.70, 41.90),
                _point_canonical(stylebook_id, "Mall 2", -87.7001, 41.90),
                _point_canonical(stylebook_id, "Mall 3", -87.70, 41.9001),
            ]
        )
        session.commit()
        pairs = isolated_point_pairs(session, stylebook_id=stylebook_id)
        labels = {
            str(row.id): row.label for row in session.exec(select(StylebookLocationCanonical)).all()
        }
    assert [(labels[a], labels[b]) for a, b, _m in pairs] in (
        [("Lone A", "Lone B")],
        [("Lone B", "Lone A")],
    )


def test_one_review_run_in_flight_per_stylebook(engine) -> None:
    with Session(engine) as session:
        organization_id, stylebook_id, _project_id = _bootstrap(session)
        create_review_run(
            session,
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            model_config_id=None,
            provider_model_id=None,
            estimate=None,
            created_by_user_id=None,
        )
        with pytest.raises(ReviewRunActiveError):
            create_review_run(
                session,
                stylebook_id=stylebook_id,
                organization_id=organization_id,
                model_config_id=None,
                provider_model_id=None,
                estimate=None,
                created_by_user_id=None,
            )


def test_review_run_writes_tiered_candidate_recommendation(engine, monkeypatch) -> None:
    with Session(engine) as session:
        organization_id, stylebook_id, project_id = _bootstrap(session)
        canonical = StylebookLocationCanonical(
            stylebook_id=stylebook_id,
            label="Robie House, Hyde Park, Chicago, IL",
            slug="robie-house-hyde-park-chicago-il",
            location_type="place",
            status="active",
        )
        session.add(canonical)
        session.commit()
        session.refresh(canonical)
        canonical_id = str(canonical.id)
        session.add(
            StylebookLocationAlias(
                location_canonical_id=canonical_id,
                alias_text=str(canonical.label),
                normalized_alias="robie house, hyde park, chicago, il",
                provenance="stylebook_ui_manual",
                suppressed=False,
            )
        )
        candidate = SubstrateLocation(
            project_id=project_id,
            name="Robie House, Chicago, IL",
            normalized_name="robie house, chicago, il",
            location_type="place",
            status="needs_review",
            canonical_link_status=CANONICAL_LINK_PENDING,
            identity_fingerprint="review-run-robie-house",
        )
        session.add(candidate)
        session.commit()
        session.refresh(candidate)
        candidate_id = int(candidate.id)  # type: ignore[arg-type]
        run = create_review_run(
            session,
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            model_config_id=None,
            provider_model_id=None,
            estimate=None,
            created_by_user_id=None,
        )
        run_id = str(run.id)

    calls: list[str] = []

    def fake_adjudication(prompt: str, **_kwargs: Any) -> str:
        calls.append(prompt)
        return json.dumps(_link_answer(canonical_id, 0.97))

    monkeypatch.setattr(batched_adjudication, "call_llm", fake_adjudication)
    monkeypatch.setattr(
        "worker.substrate.review.check_phase.call_llm",
        lambda *_a, **_k: json.dumps({"results": []}),
    )
    monkeypatch.setattr(
        "worker.substrate.review.run.resolve_review_llm_context",
        lambda *_a, **_k: ReviewLlmContext(
            model="gpt-test", model_config_id="cfg", api_key_overlay={"OPENAI_API_KEY": "k"}
        ),
    )
    monkeypatch.setattr(
        "worker.substrate.review.run.canonical_adjudication_max_concurrent", lambda: 1
    )

    execute_review_run(engine, run_id)

    with Session(engine) as session:
        run = session.get(StylebookReviewRun, run_id)
        assert run is not None
        assert run.status == "succeeded", run.error_message
        progress = load_progress(run)
        assert progress.phase("candidates").status == "done"
        assert progress.phase("candidates").done == 1
        location = session.get(SubstrateLocation, candidate_id)
        assert location is not None
        recommendation = candidate_recommendation_from_reasons(
            location.canonical_review_reasons_json
        )
        assert recommendation is not None
        assert recommendation.action == "link"
        assert recommendation.tier == "confident"
        assert recommendation.review_run_id == run_id
        assert session.exec(select(StylebookReviewVerdict)).first() is not None
        check_runs = session.exec(
            select(StylebookCleanupCheckRun).where(StylebookCleanupCheckRun.review_run_id == run_id)
        ).all()
        assert {row.check_id for row in check_runs} >= {
            "duplicate-locations",
            "missing-geometry-locations",
        }
        results = session.exec(select(StylebookCleanupCheckResult)).all()
        assert all(row.recommendation_json for row in results)

    # A second run reuses the stored answer: nothing changed, so no new model calls.
    calls.clear()
    with Session(engine) as session:
        second = create_review_run(
            session,
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            model_config_id=None,
            provider_model_id=None,
            estimate=None,
            created_by_user_id=None,
        )
        second_id = str(second.id)
    execute_review_run(engine, second_id)
    assert calls == []


def _queued_review_run(engine) -> str:
    with Session(engine) as session:
        organization_id, stylebook_id, _project_id = _bootstrap(session)
        run = create_review_run(
            session,
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            model_config_id=None,
            provider_model_id=None,
            estimate=None,
            created_by_user_id=None,
        )
        return str(run.id)


def _use_test_model(monkeypatch) -> None:
    monkeypatch.setattr(
        "worker.substrate.review.run.resolve_review_llm_context",
        lambda *_a, **_k: ReviewLlmContext(
            model="gpt-test", model_config_id="cfg", api_key_overlay={"OPENAI_API_KEY": "k"}
        ),
    )
    monkeypatch.setattr(
        "worker.substrate.review.run.canonical_adjudication_max_concurrent", lambda: 1
    )


def test_review_with_a_failed_check_fails_with_plain_language(engine, monkeypatch) -> None:
    run_id = _queued_review_run(engine)
    _use_test_model(monkeypatch)

    def broken_build(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("psycopg.errors.InternalError: connection detail")

    monkeypatch.setattr("worker.substrate.review.check_phase._build_items", broken_build)

    execute_review_run(engine, run_id)

    with Session(engine) as session:
        run = session.get(StylebookReviewRun, run_id)
        assert run is not None
        assert run.status == "failed"
        assert run.error_message is not None
        assert "psycopg" not in run.error_message
        progress = load_progress(run)
        assert progress.phase("duplicates").error == "This part of the review could not finish."
        check_errors = session.exec(select(StylebookCleanupCheckRun.error_message)).all()
        assert check_errors and not any("psycopg" in str(error) for error in check_errors)


def test_stopping_a_review_does_not_record_a_failed_phase(engine, monkeypatch) -> None:
    run_id = _queued_review_run(engine)
    _use_test_model(monkeypatch)

    def stop_review(*_args: Any, **_kwargs: Any) -> Any:
        raise ReviewRunCancelled()

    monkeypatch.setattr("worker.substrate.review.check_phase._build_items", stop_review)

    execute_review_run(engine, run_id)

    with Session(engine) as session:
        run = session.get(StylebookReviewRun, run_id)
        assert run is not None
        progress = load_progress(run)
        assert progress.phase("questionable").error is None
        [check_run] = session.exec(select(StylebookCleanupCheckRun)).all()
        assert check_run.status == "failed"
        assert check_run.error_message == "This check stopped because the review was stopped."


def test_review_start_errors_show_only_editor_messages(engine, monkeypatch) -> None:
    setup_run = _queued_review_run(engine)
    monkeypatch.setattr(
        "worker.substrate.review.run.resolve_review_llm_context",
        lambda *_a, **_k: (_ for _ in ()).throw(ReviewSetupError("Add AI credentials first.")),
    )
    execute_review_run(engine, setup_run)

    with Session(engine) as session:
        run = session.get(StylebookReviewRun, setup_run)
        assert run is not None
        assert run.status == "failed"
        assert run.error_message == "Add AI credentials first."
        unexpected_run = create_review_run(
            session,
            stylebook_id=int(run.stylebook_id),
            organization_id=int(run.organization_id),
            model_config_id=None,
            provider_model_id=None,
            estimate=None,
            created_by_user_id=None,
        )
        unexpected_id = str(unexpected_run.id)

    monkeypatch.setattr(
        "worker.substrate.review.run.resolve_review_llm_context",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("relation does not exist")),
    )
    execute_review_run(engine, unexpected_id)

    with Session(engine) as session:
        run = session.get(StylebookReviewRun, unexpected_id)
        assert run is not None
        assert run.status == "failed"
        assert "relation" not in str(run.error_message)
