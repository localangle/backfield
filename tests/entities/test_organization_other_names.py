"""Organization matching through other names the article gives (``also_known_as``)."""

from __future__ import annotations

from typing import Any

from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    Stylebook,
    StylebookOrganizationCanonical,
    SubstrateOrganization,
)
from backfield_entities.canonical.plan_types import (
    MATCHED_OTHER_NAME_CODE,
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    unconfirmed_link_canonical_id,
)
from backfield_entities.entities.organization.policy import (
    decide_organization_canonical_persist_plan,
)
from backfield_entities.entities.organization.recall import organization_match_shortlist
from sqlmodel import Session, SQLModel, create_engine
from worker.substrate.entities.organization.adjudication import (
    OrganizationAdjudicationPrepared,
    resolve_organization_adjudication_plan,
)

from tests.project_helpers import project_ownership_fields


def _seed(session: Session) -> tuple[int, int]:
    org = BackfieldOrganization(name="Org", slug="org-organization-other-names")
    session.add(org)
    session.commit()
    session.refresh(org)
    oid = int(org.id)  # type: ignore[arg-type]
    stylebook = Stylebook(organization_id=oid, slug="default", name="Default", is_default=True)
    session.add(stylebook)
    project = BackfieldProject(
        **project_ownership_fields(session, oid),
        name="Demo",
        slug="demo-org-other-names",
        organization_id=oid,
    )
    session.add(project)
    session.commit()
    return int(stylebook.id), int(project.id)  # type: ignore[arg-type]


def _canonical(session: Session, stylebook_id: int, label: str) -> str:
    canonical = StylebookOrganizationCanonical(
        stylebook_id=stylebook_id,
        label=label,
        slug=label.lower().replace(" ", "-"),
        organization_type="company",
    )
    session.add(canonical)
    session.commit()
    session.refresh(canonical)
    return str(canonical.id)


def _organization(project_id: int, name: str, details: dict[str, Any]) -> SubstrateOrganization:
    return SubstrateOrganization(
        project_id=project_id,
        name=name,
        normalized_name=name.lower(),
        organization_type="company",
        identity_fingerprint=f"fp-{name}",
        source_details_json=details,
    )


def _session() -> Session:
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def test_former_name_defers_with_the_existing_entry_suggested() -> None:
    with _session() as session:
        stylebook_id, project_id = _seed(session)
        cid = _canonical(session, stylebook_id, "Twitter")
        organization = _organization(project_id, "X Corp", {"also_known_as": ["Twitter"]})
        plan = decide_organization_canonical_persist_plan(
            session, stylebook_id=stylebook_id, organization=organization
        )
        shortlist = organization_match_shortlist(
            session, stylebook_id=stylebook_id, organization=organization
        )

    assert plan.decision == CanonicalPersistDecision.DEFER
    assert plan.resolution_reasons[-1]["code"] == MATCHED_OTHER_NAME_CODE
    assert "Twitter" in plan.resolution_reasons[-1]["message"]
    assert unconfirmed_link_canonical_id(plan) == cid
    assert shortlist.entries[0].channels == ["article_alias"]
    assert shortlist.entries[0].strong is False


def test_organization_without_other_names_is_unchanged() -> None:
    with _session() as session:
        stylebook_id, project_id = _seed(session)
        _canonical(session, stylebook_id, "Twitter")
        organization = _organization(project_id, "X Corp", {})
        plan = decide_organization_canonical_persist_plan(
            session, stylebook_id=stylebook_id, organization=organization
        )

    assert plan.decision == CanonicalPersistDecision.MATERIALIZE_NEW


def test_model_link_through_another_name_only_becomes_a_suggestion() -> None:
    with _session() as session:
        stylebook_id, project_id = _seed(session)
        cid = _canonical(session, stylebook_id, "Twitter")
        organization = _organization(project_id, "X Corp", {"also_known_as": ["Twitter"]})
        prepared = OrganizationAdjudicationPrepared(
            organization=organization,
            model="test-model",
            model_config_id=None,
            candidates=((cid, "Twitter", "company", ()),),
            prompt="",
        )
        plan = resolve_organization_adjudication_plan(
            CanonicalPersistPlan(decision=CanonicalPersistDecision.DEFER),
            prepared=prepared,
            llm_data={
                "decision": "link_existing",
                "canonical_id": cid,
                "confidence": 0.97,
                "same_identity": True,
                "conflicting_identity_evidence": False,
                "specific_entity": True,
                "rationale": "The article says X Corp was formerly Twitter.",
            },
            session=session,
            stylebook_id=stylebook_id,
        )

    assert plan.decision == CanonicalPersistDecision.DEFER
    assert plan.resolution_reasons[-1]["code"] == MATCHED_OTHER_NAME_CODE
    assert unconfirmed_link_canonical_id(plan) == cid
