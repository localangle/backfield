"""Tests for the shared matcher contract and its retrieval channels."""

from __future__ import annotations

from backfield_db import (
    BackfieldOrganization,
    BackfieldWorkspace,
    StylebookLocationCanonical,
    SubstrateLocation,
)
from backfield_entities.catalog.bootstrap import ensure_default_stylebook_for_organization
from backfield_entities.entities.location.policy import (
    CanonicalPersistDecision,
    decide_location_canonical_persist_plan,
    location_match_shortlist,
)
from backfield_entities.matching.contract import MatchEntry, merge_channel, shortlist_fingerprint
from backfield_entities.matching.fuzzy import fuzzy_canonical_ids
from backfield_entities.matching.spatial import (
    haversine_meters,
    nearby_point_location_canonical_ids,
    point_lon_lat,
)
from sqlmodel import Session, SQLModel, create_engine

# About 20 m and 500 m north of the base point.
_BASE = (-87.6298, 41.8781)
_NEAR = (-87.6298, 41.87828)
_FAR = (-87.6298, 41.8826)


def _point(lon_lat: tuple[float, float]) -> dict[str, object]:
    return {"type": "Point", "coordinates": [lon_lat[0], lon_lat[1]]}


def _make_engine():
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    return engine


def _bootstrap(session: Session, *, org_slug: str) -> int:
    org = BackfieldOrganization(name="Org", slug=org_slug)
    session.add(org)
    session.commit()
    session.refresh(org)
    sb = ensure_default_stylebook_for_organization(session, int(org.id))  # type: ignore[arg-type]
    sb_id = int(sb.id)  # type: ignore[arg-type]
    session.add(
        BackfieldWorkspace(
            organization_id=int(org.id),  # type: ignore[arg-type]
            stylebook_id=sb_id,
            name="W",
            slug=f"ws-{org_slug}",
        )
    )
    session.commit()
    return sb_id


def _canonical(
    session: Session,
    *,
    stylebook_id: int,
    label: str,
    location_type: str,
    geometry_json: dict[str, object] | None,
) -> str:
    row = StylebookLocationCanonical(
        stylebook_id=stylebook_id,
        label=label,
        slug=label.lower().replace(" ", "-"),
        location_type=location_type,
        status="active",
        geometry_json=geometry_json,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return str(row.id)


def _substrate(
    session: Session, *, name: str, geometry_json: dict[str, object]
) -> SubstrateLocation:
    row = SubstrateLocation(
        project_id=1,
        name=name,
        normalized_name=name.lower(),
        location_type="place",
        canonical_link_status="pending",
        identity_fingerprint=f"fp-{name}",
        geometry_json=geometry_json,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_shortlist_fingerprint_ignores_order_and_tracks_version() -> None:
    a = MatchEntry(canonical_id="a", label="A", score=1.0)
    b = MatchEntry(canonical_id="b", label="B", score=0.5)
    assert shortlist_fingerprint([a, b], "v1") == shortlist_fingerprint([b, a], "v1")
    assert shortlist_fingerprint([a, b], "v1") != shortlist_fingerprint([a, b], "v2")
    assert shortlist_fingerprint([a], "v1") != shortlist_fingerprint([a, b], "v1")


def test_merge_channel_deduplicates() -> None:
    entry = MatchEntry(canonical_id="a", label="A", score=1.0)
    merge_channel(entry, "proximity", "within_20m")
    merge_channel(entry, "proximity", "within_20m")
    assert entry.channels == ["proximity"]
    assert entry.reasons == ["within_20m"]


def test_point_lon_lat_rejects_non_points() -> None:
    assert point_lon_lat(_point(_BASE)) == _BASE
    polygon = {"type": "Polygon", "coordinates": [[[0, 0], [0, 1], [1, 1], [0, 0]]]}
    assert point_lon_lat(polygon) is None
    assert point_lon_lat(None) is None
    assert 15 < haversine_meters(_BASE, _NEAR) < 25


def test_nearby_points_only_within_radius() -> None:
    engine = _make_engine()
    with Session(engine) as session:
        sb_id = _bootstrap(session, org_slug="near")
        near_id = _canonical(
            session,
            stylebook_id=sb_id,
            label="Corner Diner",
            location_type="place",
            geometry_json=_point(_NEAR),
        )
        _canonical(
            session,
            stylebook_id=sb_id,
            label="Far Diner",
            location_type="place",
            geometry_json=_point(_FAR),
        )
        _canonical(
            session,
            stylebook_id=sb_id,
            label="Loop",
            location_type="neighborhood",
            geometry_json={
                "type": "Polygon",
                "coordinates": [
                    [
                        [-87.64, 41.87],
                        [-87.62, 41.87],
                        [-87.62, 41.89],
                        [-87.64, 41.89],
                        [-87.64, 41.87],
                    ]
                ],
            },
        )
        hits = nearby_point_location_canonical_ids(
            session, stylebook_id=sb_id, geometry_json=_point(_BASE)
        )
    assert [cid for cid, _m in hits] == [near_id]


def test_fuzzy_channel_finds_label_tokens() -> None:
    engine = _make_engine()
    with Session(engine) as session:
        sb_id = _bootstrap(session, org_slug="fuzzy")
        cid = _canonical(
            session,
            stylebook_id=sb_id,
            label="Wrigley Field",
            location_type="place",
            geometry_json=None,
        )
        _canonical(
            session,
            stylebook_id=sb_id,
            label="Soldier Field",
            location_type="place",
            geometry_json=None,
        )
        hits = fuzzy_canonical_ids(
            session, entity_type="location", stylebook_id=sb_id, queries=["wrigley field"]
        )
    assert cid in [hit_id for hit_id, _sim in hits]


def test_nearby_point_turns_create_into_review_question() -> None:
    engine = _make_engine()
    with Session(engine) as session:
        sb_id = _bootstrap(session, org_slug="defer")
        near_id = _canonical(
            session,
            stylebook_id=sb_id,
            label="Corner Diner",
            location_type="place",
            geometry_json=_point(_NEAR),
        )
        loc = _substrate(session, name="Blue Moon Cafe", geometry_json=_point(_BASE))
        plan = decide_location_canonical_persist_plan(
            session,
            stylebook_id=sb_id,
            places_bucket="points",
            location=loc,
            entry={"address_place_kind": "public_named"},
        )
        shortlist = location_match_shortlist(session, stylebook_id=sb_id, location=loc)

    assert plan.decision == CanonicalPersistDecision.DEFER
    reason = plan.resolution_reasons[0]
    assert reason["proximity_only"] is True
    assert reason["recall_canonical_ids"] == [near_id]
    entry = next(e for e in shortlist.entries if e.canonical_id == near_id)
    assert entry.strong is False
    assert "proximity" in entry.channels


def test_far_point_does_not_block_create() -> None:
    engine = _make_engine()
    with Session(engine) as session:
        sb_id = _bootstrap(session, org_slug="far")
        _canonical(
            session,
            stylebook_id=sb_id,
            label="Corner Diner",
            location_type="place",
            geometry_json=_point(_FAR),
        )
        loc = _substrate(session, name="Blue Moon Cafe", geometry_json=_point(_BASE))
        plan = decide_location_canonical_persist_plan(
            session,
            stylebook_id=sb_id,
            places_bucket="points",
            location=loc,
            entry={"address_place_kind": "public_named"},
        )
    assert not any(r.get("proximity_only") for r in plan.resolution_reasons)
