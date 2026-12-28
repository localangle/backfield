"""PostGIS coverage for the boundary layer load and the TIGER/Line review.

The shapes are synthetic rectangles. Each test runs inside one outer transaction that is
rolled back, and uses a source name and keys of its own, so a real TIGER/Line load in the same
database is never compared with the test's shapes.

These tests need ``BACKFIELD_DATABASE_URL_DIRECT`` pointing at PostgreSQL with PostGIS,
migrated to the head revision.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from backfield_db import BackfieldBoundary, BackfieldBoundaryLayer, BackfieldOrganization
from backfield_entities.geo.boundary_load import (
    BoundaryFeature,
    BoundaryLoadError,
    InvalidBoundaryShapeError,
    LayerSpec,
    LicenseSpec,
    load_boundary_layer,
)
from backfield_entities.geo.boundary_lock import BOUNDARY_LOAD_LOCK_KEY
from backfield_entities.geo.tiger import tiger_layer_spec, tiger_review
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from tests.project_helpers import (
    dispose_test_engines,  # noqa: F401 (autouse fixture)
    make_test_engine,
)

_DATABASE_URL = os.getenv("BACKFIELD_DATABASE_URL_DIRECT", "")

pytestmark = pytest.mark.skipif(
    not _DATABASE_URL.startswith("postgresql"),
    reason="requires BACKFIELD_DATABASE_URL_DIRECT for PostgreSQL",
)


def _box(west: float, south: float, east: float, north: float) -> dict:
    return {
        "type": "Polygon",
        "coordinates": [
            [[west, south], [east, south], [east, north], [west, north], [west, south]]
        ],
    }


# One state, two counties split at -76.5, and places inside them.
_STATE = _box(-77.0, 39.0, -76.0, 40.0)
_WEST = _box(-77.0, 39.0, -76.5, 40.0)
_EAST = _box(-76.5, 39.0, -76.0, 40.0)
_SPANNING = _box(-76.6, 39.4, -76.4, 39.5)  # 50% in each county
_TOWN = _box(-76.8, 39.5, -76.6, 39.6)  # inside the west county
_EDGE = _box(-76.6, 39.6, -76.4995, 39.7)  # 99.5% inside the west county


@pytest.fixture
def connection() -> Iterator[Connection]:
    engine = make_test_engine(_DATABASE_URL)
    with engine.connect() as conn:
        outer = conn.begin()
        try:
            yield conn
        finally:
            outer.rollback()


@pytest.fixture
def session(connection: Connection) -> Iterator[Session]:
    with Session(bind=connection, join_transaction_mode="create_savepoint") as db:
        yield db


def _license(tag: str) -> LicenseSpec:
    return LicenseSpec(key=f"test-license-{tag}", name="Test public domain", url=None)


def _spec(tag: str, name: str, source: str, **kwargs) -> LayerSpec:  # type: ignore[no-untyped-def]
    return LayerSpec(
        key=f"test-{name}-{tag}",
        name=name,
        source=source,
        vintage_year=kwargs.pop("vintage_year", 2026),
        license=kwargs.pop("license", _license(tag)),
        **kwargs,
    )


def _feature(external_id: str, unit_type: str, geometry: dict, name: str | None = None):  # type: ignore[no-untyped-def]
    return BoundaryFeature(
        external_id=external_id, name=name or external_id, unit_type=unit_type, geometry=geometry
    )


class _Tiger:
    """A state, two counties, and places, loaded under a source of this test's own."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.tag = uuid4().hex[:8]
        self.source = f"test-tiger-{self.tag}"
        self.state_fips = "99"

    def spec(self, kind: str, organization_id: int | None = None) -> LayerSpec:
        base = tiger_layer_spec(
            kind, 2026, self.state_fips, organization_id=organization_id, source=self.source
        )
        # A key of the test's own, so that a real load in the same database is untouched.
        return LayerSpec(
            key=f"{base.key}-{self.tag}",
            name=base.name,
            source=base.source,
            vintage_year=base.vintage_year,
            license=base.license,
            source_url=base.source_url,
            organization_id=base.organization_id,
        )

    def features(self) -> dict[str, list[BoundaryFeature]]:
        return {
            "state": [_feature("99", "state", _STATE, "State")],
            "county": [
                _feature("99001", "county", _WEST, "West County"),
                _feature("99003", "county", _EAST, "East County"),
            ],
            "place": [
                _feature("9900001", "city", _SPANNING, "Spanning town"),
                _feature("9900002", "city", _TOWN, "Town"),
                _feature("9900003", "cdp", _WEST, "West CDP"),  # equals the west county
            ],
        }

    def load(self, features: dict[str, list[BoundaryFeature]] | None = None):  # type: ignore[no-untyped-def]
        features = features or self.features()
        return {
            kind: load_boundary_layer(self.session, self.spec(kind), features[kind])
            for kind in ("state", "county", "place")
        }


def _row_versions(session: Session, layer_ids: list[int]) -> dict[str, list[tuple]]:
    """Physical row versions: an UPDATE, or a DELETE and INSERT, changes the ctid."""
    params = {"ids": layer_ids}
    return {
        "layer": session.execute(
            text(
                "SELECT id, ctid::text, xmin::text FROM backfield_boundary_layer "
                "WHERE id = ANY(:ids) ORDER BY id"
            ),
            params,
        ).all(),
        "license": session.execute(
            text(
                "SELECT l.id, l.ctid::text, l.xmin::text FROM backfield_boundary_license l "
                "WHERE l.id IN (SELECT license_id FROM backfield_boundary_layer "
                "WHERE id = ANY(:ids)) ORDER BY l.id"
            ),
            params,
        ).all(),
        "boundary": session.execute(
            text(
                "SELECT id, ctid::text, xmin::text FROM backfield_boundary "
                "WHERE layer_id = ANY(:ids) ORDER BY id"
            ),
            params,
        ).all(),
        "overlap": session.execute(
            text(
                "SELECT o.boundary_a_id, o.boundary_b_id, o.ctid::text, o.xmin::text "
                "FROM backfield_boundary_overlap o "
                "JOIN backfield_boundary a ON a.id = o.boundary_a_id "
                "WHERE a.layer_id = ANY(:ids) ORDER BY 1, 2"
            ),
            params,
        ).all(),
    }


def _boundary(session: Session, layer_id: int, external_id: str) -> BackfieldBoundary:
    row = session.exec(
        select(BackfieldBoundary).where(
            BackfieldBoundary.layer_id == layer_id, BackfieldBoundary.external_id == external_id
        )
    ).one()
    session.refresh(row)
    return row


# --- idempotency ----------------------------------------------------------------------------


def test_a_second_load_of_the_same_files_writes_no_row(session: Session) -> None:
    tiger = _Tiger(session)
    first = tiger.load()
    layer_ids = [load.layer_id for load in first.values()]
    assert all(load.overlaps is not None for load in first.values())
    before = _row_versions(session, layer_ids)
    assert before["overlap"], "the first load records overlaps"

    second = tiger.load()

    for load in second.values():
        assert not load.changed
        assert (load.inserted, load.updated, load.deleted) == (0, 0, 0)
        assert load.overlaps is None
    assert _row_versions(session, layer_ids) == before


def test_a_changed_shape_updates_only_that_row_and_records_overlaps_again(
    session: Session,
) -> None:
    tiger = _Tiger(session)
    first = tiger.load()
    place_layer = first["place"].layer_id
    town = _boundary(session, place_layer, "9900002")
    other = _boundary(session, place_layer, "9900001")
    versions = dict((row[0], row[1:]) for row in _row_versions(session, [place_layer])["boundary"])

    features = tiger.features()
    features["place"][1] = _feature("9900002", "city", _box(-76.4, 39.5, -76.2, 39.6), "Town")
    second = tiger.load(features)

    assert (second["place"].inserted, second["place"].updated, second["place"].deleted) == (
        0,
        1,
        0,
    )
    assert second["place"].overlaps is not None
    assert second["county"].overlaps is None
    after = dict((row[0], row[1:]) for row in _row_versions(session, [place_layer])["boundary"])
    assert after[other.id] == versions[other.id]
    assert after[town.id] != versions[town.id]
    county_layer = first["county"].layer_id
    assert _boundary(session, place_layer, "9900002").parent_boundary_id == (
        _boundary(session, county_layer, "99003").id
    )


def test_a_shape_missing_from_the_file_is_removed_and_parents_follow(session: Session) -> None:
    tiger = _Tiger(session)
    first = tiger.load()
    county_layer, place_layer = first["county"].layer_id, first["place"].layer_id
    west = _boundary(session, county_layer, "99001")
    west_cdp = _boundary(session, place_layer, "9900003")
    # The west CDP has the west county's shape. The two tie on area, and the lower id, the
    # county, wins.
    assert _boundary(session, place_layer, "9900002").parent_boundary_id == west.id

    features = tiger.features()
    features["county"] = [f for f in features["county"] if f.external_id != "99001"]
    second = tiger.load(features)

    assert second["county"].deleted == 1
    assert second["place"].overlaps is None, "the place layer did not change"
    assert (
        session.execute(
            text("SELECT count(*) FROM backfield_boundary WHERE id = :id"), {"id": west.id}
        ).scalar_one()
        == 0
    )
    # The town's parent was the removed county. The place layer was not recorded again, so
    # only the removal step can give the town its next parent.
    assert second["county"].parents_reassigned >= 1
    assert _boundary(session, place_layer, "9900002").parent_boundary_id == west_cdp.id


# --- refusals -------------------------------------------------------------------------------


def test_an_invalid_shape_is_refused_and_nothing_is_written(session: Session) -> None:
    tag = uuid4().hex[:8]
    bowtie = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]],
    }
    spec = _spec(tag, "bad", f"test-src-{tag}")
    with pytest.raises(InvalidBoundaryShapeError) as raised:
        load_boundary_layer(
            session, spec, [_feature("ok", "city", _TOWN), _feature("bowtie", "city", bowtie)]
        )
    assert [external_id for external_id, _ in raised.value.problems] == ["bowtie"]
    assert (
        session.exec(
            select(BackfieldBoundaryLayer).where(BackfieldBoundaryLayer.key == spec.key)
        ).first()
        is None
    )


@pytest.mark.parametrize(
    "features",
    [
        [_feature("a", "city", _TOWN), _feature("a", "city", _EDGE)],
        [_feature("line", "city", {"type": "LineString", "coordinates": [[0, 0], [1, 1]]})],
    ],
    ids=["duplicate-external-id", "not-a-polygon"],
)
def test_input_that_cannot_be_loaded_is_refused(
    session: Session, features: list[BoundaryFeature]
) -> None:
    tag = uuid4().hex[:8]
    with pytest.raises(BoundaryLoadError):
        load_boundary_layer(session, _spec(tag, "bad", f"test-src-{tag}"), features)


def test_a_load_never_changes_the_source_or_vintage_of_a_stored_layer(session: Session) -> None:
    tag = uuid4().hex[:8]
    source = f"test-src-{tag}"
    load_boundary_layer(session, _spec(tag, "towns", source), [_feature("a", "city", _TOWN)])
    with pytest.raises(BoundaryLoadError, match="never changes"):
        load_boundary_layer(
            session,
            _spec(tag, "towns", source, vintage_year=2027),
            [_feature("a", "city", _TOWN)],
        )


def test_a_load_never_changes_the_terms_of_a_stored_license(session: Session) -> None:
    tag = uuid4().hex[:8]
    source = f"test-src-{tag}"
    load_boundary_layer(session, _spec(tag, "towns", source), [_feature("a", "city", _TOWN)])
    changed = LicenseSpec(key=f"test-license-{tag}", name="Another license")
    with pytest.raises(BoundaryLoadError, match="different terms"):
        load_boundary_layer(
            session,
            _spec(tag, "more-towns", source, license=changed),
            [_feature("b", "city", _EDGE)],
        )


# --- owner ----------------------------------------------------------------------------------


def test_the_owner_is_an_input_and_a_key_is_unique_for_each_owner(session: Session) -> None:
    organization = BackfieldOrganization(name="Test", slug=f"test-{uuid4().hex[:8]}")
    session.add(organization)
    session.flush()
    tag = uuid4().hex[:8]
    source = f"test-src-{tag}"

    shared = load_boundary_layer(
        session, _spec(tag, "towns", source), [_feature("a", "city", _TOWN)]
    )
    owned = load_boundary_layer(
        session,
        _spec(tag, "towns", source, organization_id=organization.id),
        [_feature("a", "city", _TOWN)],
    )

    assert shared.layer_id != owned.layer_id
    assert session.get(BackfieldBoundaryLayer, shared.layer_id).organization_id is None  # type: ignore[union-attr]
    assert session.get(BackfieldBoundaryLayer, owned.layer_id).organization_id == organization.id  # type: ignore[union-attr]
    # Two owners under one source label: the identical shapes are not compared.
    assert owned.overlaps is not None and owned.overlaps.same_source.pairs_recorded == 0


# --- serialized loads -----------------------------------------------------------------------


def test_a_load_waits_for_a_load_that_holds_the_lock(session: Session) -> None:
    other_engine = make_test_engine(_DATABASE_URL)
    with other_engine.connect() as other:
        held = other.begin()
        other.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": BOUNDARY_LOAD_LOCK_KEY})
        try:
            tag = uuid4().hex[:8]
            with pytest.raises(OperationalError, match="lock timeout"):
                with session.begin_nested():
                    session.execute(text("SET LOCAL lock_timeout = '300ms'"))
                    load_boundary_layer(
                        session,
                        _spec(tag, "towns", f"test-src-{tag}"),
                        [_feature("a", "city", _TOWN)],
                    )
        finally:
            held.rollback()


# --- TIGER/Line review ----------------------------------------------------------------------


def test_the_review_counts_places_inside_one_county_and_lists_splits(session: Session) -> None:
    tiger = _Tiger(session)
    loads = tiger.load()
    layer_ids = {kind: load.layer_id for kind, load in loads.items()}

    review = tiger_review(session, layer_ids=layer_ids)

    # The town is inside the west county; the west CDP is equivalent to it.
    assert review.places_inside_one_county == 2
    assert [split.external_id for split in review.places_split] == ["9900001"]
    split = review.places_split[0]
    assert sorted(round(c.share, 3) for c in split.counties) == [0.5, 0.5]
    assert split.parent_external_id == "99"
    assert review.counties_without_state_parent == []
    assert review.places_in_no_county == []
    # A town is a tiny share of the state and of its county. That is no data problem.
    assert review.suspect_shares == []
    assert not review.needs_attention


def test_the_review_reports_a_place_almost_inside_a_county_once(session: Session) -> None:
    tiger = _Tiger(session)
    features = tiger.features()
    features["place"].append(_feature("9900004", "city", _EDGE, "Edge town"))
    loads = tiger.load(features)

    review = tiger_review(session, layer_ids={k: v.layer_id for k, v in loads.items()})

    # The west CDP has the west county's shape, so the edge town is almost inside both, and
    # its 0.5% sliver over the east county is in the low band. Each pair is reported once,
    # from the side of the smaller shape.
    shares = {
        (row.external_id, row.other_external_id): round(row.share, 3)
        for row in review.suspect_shares
    }
    assert shares == {
        ("9900004", "99001"): 0.995,
        ("9900004", "9900003"): 0.995,
        ("9900004", "99003"): 0.005,
    }
    assert len(review.suspect_shares) == 3
    assert review.needs_attention


def test_the_review_flags_an_area_far_from_the_census_area(session: Session) -> None:
    tiger = _Tiger(session)
    loads = tiger.load()
    layer_ids = {kind: load.layer_id for kind, load in loads.items()}
    stored = float(
        session.execute(
            text(
                "SELECT ST_Area(geometry::geography) FROM backfield_boundary "
                "WHERE layer_id = :layer_id AND external_id = '9900002'"
            ),
            {"layer_id": layer_ids["place"]},
        ).scalar_one()
    )

    close = tiger_review(
        session, layer_ids=layer_ids, census_areas={"place": {"9900002": stored * 1.0005}}
    )
    far = tiger_review(
        session, layer_ids=layer_ids, census_areas={"place": {"9900002": stored * 1.01}}
    )

    assert close.area_outside_tolerance == []
    assert [check.external_id for check in far.area_outside_tolerance] == ["9900002"]
    assert far.needs_attention
