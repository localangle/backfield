"""A create defers when matching hid a same-name canonical."""

from __future__ import annotations

from backfield_db import BackfieldOrganization, StylebookLocationCanonical, SubstrateLocation
from backfield_entities.canonical.plan_types import (
    SAME_NAME_UNMATCHED_CODE,
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    unconfirmed_link_canonical_id,
)
from backfield_entities.catalog.bootstrap import ensure_default_stylebook_for_organization
from backfield_entities.entities.location.persist import seed_aliases_for_canonical_label
from backfield_entities.entities.location.policy import defer_create_when_same_name_exists
from sqlmodel import Session, SQLModel, create_engine

_CREATE = CanonicalPersistPlan(decision=CanonicalPersistDecision.MATERIALIZE_NEW)


def _stylebook(session: Session) -> int:
    org = BackfieldOrganization(name="Org", slug="org-same-name")
    session.add(org)
    session.commit()
    session.refresh(org)
    return int(ensure_default_stylebook_for_organization(session, int(org.id)).id)  # type: ignore[arg-type]


def _canonical(
    session: Session,
    stylebook_id: int,
    *,
    label: str,
    location_type: str,
    subdivision_code: str = "NY",
    formatted_address: str | None = None,
) -> str:
    canonical = StylebookLocationCanonical(
        stylebook_id=stylebook_id,
        label=label,
        slug=label.lower().replace(" ", "-").replace(",", ""),
        location_type=location_type,
        status="active",
        country_code="US",
        subdivision_code=subdivision_code,
        formatted_address=formatted_address,
    )
    session.add(canonical)
    session.flush()
    seed_aliases_for_canonical_label(
        session, canon_id=str(canonical.id), label=label, provenance="test"
    )
    session.commit()
    return str(canonical.id)


def _broadway_street() -> SubstrateLocation:
    return SubstrateLocation(
        project_id=1,
        name="Broadway, New York, NY",
        normalized_name="broadway, new york, ny",
        location_type="street_road",
        status="resolved",
        identity_fingerprint="fp-broadway",
    )


def _guard(
    session: Session, stylebook_id: int, location: SubstrateLocation
) -> CanonicalPersistPlan:
    return defer_create_when_same_name_exists(
        session, stylebook_id=stylebook_id, location=location, plan=_CREATE
    )


def test_create_defers_to_same_name_canonical_of_another_type() -> None:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        stylebook_id = _stylebook(session)
        region_id = _canonical(
            session, stylebook_id, label="Broadway, New York City, NY", location_type="region_city"
        )
        plan = _guard(session, stylebook_id, _broadway_street())

    assert plan.decision == CanonicalPersistDecision.DEFER
    assert plan.resolution_reasons[-1]["code"] == SAME_NAME_UNMATCHED_CODE
    assert unconfirmed_link_canonical_id(plan) == region_id


def test_create_defers_to_same_name_canonical_that_fails_its_own_check() -> None:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        stylebook_id = _stylebook(session)
        broken_id = _canonical(
            session,
            stylebook_id,
            label="Broadway",
            location_type="place",
            formatted_address="Lincoln Center, New York, NY",
        )
        location = _broadway_street()
        location.location_type = "place"
        plan = _guard(session, stylebook_id, location)

    assert plan.decision == CanonicalPersistDecision.DEFER
    assert unconfirmed_link_canonical_id(plan) == broken_id


def test_create_stands_when_the_same_name_canonical_is_elsewhere_or_already_matchable() -> None:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        stylebook_id = _stylebook(session)
        _canonical(
            session,
            stylebook_id,
            label="Broadway, Nashville, TN",
            location_type="region_city",
            subdivision_code="TN",
        )
        _canonical(
            session, stylebook_id, label="Broadway, Manhattan, NY", location_type="street_road"
        )
        location = _broadway_street()
        location.source_details_json = {
            "place_extract_components": {"state": {"abbr": "NY"}, "country": {"abbr": "US"}}
        }
        plan = _guard(session, stylebook_id, location)

    assert plan == _CREATE
