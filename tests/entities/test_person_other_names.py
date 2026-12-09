"""Person matching through other names the article gives (``also_known_as``)."""

from __future__ import annotations

from typing import Any

from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    Stylebook,
    SubstratePerson,
)
from backfield_entities.canonical.plan_types import (
    MATCHED_OTHER_NAME_CODE,
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    unconfirmed_link_canonical_id,
)
from backfield_entities.entities.person.persist import create_standalone_canonical
from backfield_entities.entities.person.policy import decide_person_canonical_persist_plan
from backfield_entities.entities.person.recall import person_match_shortlist
from sqlmodel import Session, SQLModel, create_engine
from worker.substrate.entities.person.adjudication import (
    PersonAdjudicationPrepared,
    resolve_person_adjudication_plan,
)

from tests.project_helpers import project_ownership_fields


def _seed(session: Session) -> tuple[int, int]:
    org = BackfieldOrganization(name="Org", slug="org-person-other-names")
    session.add(org)
    session.commit()
    session.refresh(org)
    oid = int(org.id)  # type: ignore[arg-type]
    stylebook = Stylebook(organization_id=oid, slug="default", name="Default", is_default=True)
    session.add(stylebook)
    project = BackfieldProject(
        **project_ownership_fields(session, oid),
        name="Demo",
        slug="demo-other-names",
        organization_id=oid,
    )
    session.add(project)
    session.commit()
    return int(stylebook.id), int(project.id)  # type: ignore[arg-type]


def _person(project_id: int, name: str, details: dict[str, Any]) -> SubstratePerson:
    return SubstratePerson(
        project_id=project_id,
        name=name,
        normalized_name=name.lower(),
        status="provisional",
        identity_fingerprint=f"fp-{name}",
        source_details_json=details,
    )


def _session() -> Session:
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def test_stage_name_defers_with_the_legal_name_entry_suggested() -> None:
    with _session() as session:
        stylebook_id, project_id = _seed(session)
        canonical = create_standalone_canonical(
            session, stylebook_id=stylebook_id, label="Eric Jaglicic"
        )
        session.commit()
        person = _person(
            project_id,
            "Blaxican",
            {
                "also_known_as": ["Eric Jaglicic"],
                "review_handling": "flag_review",
                "review_reason_code": "stage_name_or_alias",
            },
        )
        plan = decide_person_canonical_persist_plan(
            session, stylebook_id=stylebook_id, person=person
        )

    assert plan.decision == CanonicalPersistDecision.DEFER
    assert plan.resolution_reasons[-1]["code"] == MATCHED_OTHER_NAME_CODE
    assert "Eric Jaglicic" in plan.resolution_reasons[-1]["message"]
    assert unconfirmed_link_canonical_id(plan) == str(canonical.id)


def test_other_name_match_without_a_review_flag_still_only_suggests() -> None:
    with _session() as session:
        stylebook_id, project_id = _seed(session)
        canonical = create_standalone_canonical(
            session, stylebook_id=stylebook_id, label="Durk Banks"
        )
        session.commit()
        person = _person(project_id, "Lil Durk", {"also_known_as": ["Durk Banks"]})
        plan = decide_person_canonical_persist_plan(
            session, stylebook_id=stylebook_id, person=person
        )
        shortlist = person_match_shortlist(session, stylebook_id=stylebook_id, person=person)

    assert plan.decision == CanonicalPersistDecision.DEFER
    assert unconfirmed_link_canonical_id(plan) == str(canonical.id)
    assert shortlist.entries[0].channels == ["article_alias"]
    assert shortlist.entries[0].strong is False


def test_person_without_other_names_is_unchanged() -> None:
    with _session() as session:
        stylebook_id, project_id = _seed(session)
        create_standalone_canonical(session, stylebook_id=stylebook_id, label="Durk Banks")
        session.commit()
        person = _person(project_id, "Lil Durk", {})
        plan = decide_person_canonical_persist_plan(
            session, stylebook_id=stylebook_id, person=person
        )
        shortlist = person_match_shortlist(session, stylebook_id=stylebook_id, person=person)

    assert shortlist.entries == []
    assert plan.decision == CanonicalPersistDecision.MATERIALIZE_NEW


def test_model_link_through_another_name_only_becomes_a_suggestion() -> None:
    with _session() as session:
        stylebook_id, project_id = _seed(session)
        canonical = create_standalone_canonical(
            session, stylebook_id=stylebook_id, label="Eric Jaglicic"
        )
        session.commit()
        cid = str(canonical.id)
        person = _person(project_id, "Blaxican", {"also_known_as": ["Eric Jaglicic"]})
        prepared = PersonAdjudicationPrepared(
            person=person,
            model="test-model",
            model_config_id=None,
            candidates=((cid, "Eric Jaglicic", None, None),),
            prompt="",
        )
        plan = resolve_person_adjudication_plan(
            CanonicalPersistPlan(decision=CanonicalPersistDecision.DEFER),
            prepared=prepared,
            llm_data={
                "decision": "link_existing",
                "canonical_id": cid,
                "confidence": 0.97,
                "same_identity": True,
                "conflicting_identity_evidence": False,
                "specific_entity": True,
                "rationale": "The article gives Eric Jaglicic as his real name.",
            },
            session=session,
            stylebook_id=stylebook_id,
        )

    assert plan.decision == CanonicalPersistDecision.DEFER
    assert plan.resolution_reasons[-1]["code"] == MATCHED_OTHER_NAME_CODE
    assert unconfirmed_link_canonical_id(plan) == cid
