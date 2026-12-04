"""Repair of chain venues saved without a street address in their name."""

from __future__ import annotations

import itertools

from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    Stylebook,
    StylebookLocationCanonical,
    SubstrateLocation,
)
from backfield_entities.entities.location.repair_chain_labels import repair_chain_venue_labels
from sqlmodel import Session, SQLModel, create_engine

from tests.project_helpers import project_ownership_fields

_fingerprints = itertools.count(1)


def _session() -> Session:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def _seed(session: Session) -> tuple[int, int]:
    org = BackfieldOrganization(name="Org", slug="org-chain-repair")
    session.add(org)
    session.commit()
    session.refresh(org)
    oid = int(org.id)  # type: ignore[arg-type]
    sb = Stylebook(organization_id=oid, slug="default", name="Default", is_default=True)
    session.add(sb)
    session.commit()
    session.refresh(sb)
    proj = BackfieldProject(
        **project_ownership_fields(session, oid),
        name="Demo",
        slug="demo-chain-repair",
        organization_id=oid,
    )
    session.add(proj)
    session.commit()
    session.refresh(proj)
    return int(sb.id), int(proj.id)  # type: ignore[arg-type]


def _branch(
    session: Session,
    sb_id: int,
    project_id: int,
    *,
    venue: str,
    street: str,
    lon: float,
    name: str | None = None,
) -> SubstrateLocation:
    label = name or f"{venue}, Chicago, IL"
    canonical = StylebookLocationCanonical(
        stylebook_id=sb_id,
        label=label,
        slug=f"slug-{next(_fingerprints)}",
        location_type="place",
    )
    session.add(canonical)
    session.flush()
    row = SubstrateLocation(
        project_id=project_id,
        name=label,
        normalized_name=label.lower(),
        location_type="place",
        identity_fingerprint=f"fp-{next(_fingerprints)}",
        canonical_link_status="linked",
        stylebook_location_canonical_id=str(canonical.id),
        geometry_json={"type": "Point", "coordinates": [lon, 41.85]},
        source_details_json={
            "place_extract_components": {
                "address": street,
                "city": "Chicago",
                "state": {"abbr": "IL"},
            }
        },
    )
    session.add(row)
    session.flush()
    return row


def test_chain_branches_get_their_street_address_and_own_canonical() -> None:
    with _session() as session:
        sb_id, project_id = _seed(session)
        branches = [
            _branch(session, sb_id, project_id, venue="Starbucks", street=street, lon=lon)
            for street, lon in [
                ("5807 S. Western Ave.", -87.68),
                ("131 S. State St.", -87.63),
                ("3845 N. Broadway", -87.65),
                ("1588 N. Milwaukee Ave.", -87.67),
            ]
        ]
        campus = [
            _branch(session, sb_id, project_id, venue="Soldier Field", street=street, lon=-87.617)
            for street in ("1410 S. Museum Campus Dr.", "1410 Special Olympics Dr.")
        ]
        session.commit()

        dry = repair_chain_venue_labels(session, dry_run=True)
        assert dry.action_counts() == {"create_canonical": 4}
        session.expire_all()
        assert branches[0].name == "Starbucks, Chicago, IL"

        repair_chain_venue_labels(session, dry_run=False)
        session.commit()
        session.expire_all()
        names = {row.name for row in branches}
        assert names == {
            "Starbucks, 5807 S. Western Ave., Chicago, IL",
            "Starbucks, 131 S. State St., Chicago, IL",
            "Starbucks, 3845 N. Broadway, Chicago, IL",
            "Starbucks, 1588 N. Milwaukee Ave., Chicago, IL",
        }
        assert len({row.stylebook_location_canonical_id for row in branches}) == 4
        for row in branches:
            canonical = session.get(StylebookLocationCanonical, row.stylebook_location_canonical_id)
            assert canonical is not None and canonical.label == row.name
        # One venue found at several addresses is not a chain.
        assert all(row.name == "Soldier Field, Chicago, IL" for row in campus)


def test_excluded_venue_is_left_alone() -> None:
    with _session() as session:
        sb_id, project_id = _seed(session)
        rows = [
            _branch(
                session,
                sb_id,
                project_id,
                venue="McCormick Place",
                street=f"{n} S. King Dr.",
                lon=lon,
            )
            for n, lon in [(2301, -87.60), (2310, -87.64), (2320, -87.68), (2330, -87.72)]
        ]
        session.commit()
        result = repair_chain_venue_labels(
            session, exclude_venues=("mccormick place",), dry_run=False
        )
        assert result.repairs == []
        assert all(row.name == "McCormick Place, Chicago, IL" for row in rows)
