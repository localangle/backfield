"""From a place name to a stored boundary, to a saved place, to a search result.

The map is a small square state. Its names are the hard ones from Maryland: a city and a county
that are both called Baltimore, two places called Woodlawn, and a town and a CDP called Bel Air.
Each test runs inside one outer transaction that is rolled back.

These tests need ``BACKFIELD_DATABASE_URL_DIRECT`` pointing at PostgreSQL with PostGIS,
migrated to head.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import uuid4

import pytest
from agate_nodes.geocode_agent.agent import run_advanced_geocoding_agent
from agate_nodes.place_extract.article_context import extract_article_context
from agate_nodes.place_extract.components_build import build_components
from backfield_db import (
    AgateGraph,
    AgateProcessedItem,
    AgateRun,
    BackfieldBoundary,
    BackfieldBoundaryLayer,
    BackfieldBoundaryLicense,
    BackfieldOrganization,
    BackfieldProject,
    StylebookLocationCanonical,
    SubstrateArticle,
    SubstrateLocation,
    SubstrateLocationCache,
    SubstrateLocationMention,
)
from backfield_entities.cleanup.decision_ops import _create_location
from backfield_entities.entities.location.geometry_apply import (
    apply_canonical_geometry_to_substrates,
    mark_geometry_editorial_override,
)
from backfield_entities.entities.location.merge import _apply_source_geography
from backfield_entities.entities.location.persist import materialize_new_canonical_and_link
from backfield_entities.geo.boundary_lookup import (
    BoundaryLookupStatus,
    find_place_boundary,
    find_project_place_boundary,
    fold_place_name,
)
from backfield_entities.geo.boundary_match import BoundaryMatchClass
from backfield_entities.geo.boundary_overlap import record_layer_overlaps
from backfield_entities.geo.geometry_bind import (
    assign_geojson_geometry,
    assign_geojson_geometry_exact_kind,
)
from backfield_entities.geo.place_shape import boundary_outlines, place_shape
from backfield_entities.ingest.geocode_cache.resolve import (
    resolve_geocode_cache_strict_with_outcome,
    try_resolve_substrate_location_cache_geometry,
)
from backfield_entities.public.article_geo_search import (
    ArticleBoundaryParams,
    match_articles_in_boundary,
)
from backfield_entities.public.article_hub import location_mentions_out_by_ids
from backfield_entities.public.locations import _location_to_public_out
from h3 import latlng_to_cell
from sqlalchemy import func
from sqlmodel import Session, select
from worker.geocoder_health import collect_run_geometry_coverage, coverage_failure_reason
from worker.substrate.content.geography_guard import (
    DestructiveGeographyReplaceBlocked,
    assert_geography_retained,
)
from worker.substrate.entities.location.upsert import _upsert_location

from tests.project_helpers import (
    dispose_test_engines,  # noqa: F401 (autouse fixture)
    make_test_engine,
    project_ownership_fields,
)

_DATABASE_URL = os.getenv("BACKFIELD_DATABASE_URL_DIRECT", "")

requires_postgres = pytest.mark.skipif(
    not _DATABASE_URL.startswith("postgresql"),
    reason="requires BACKFIELD_DATABASE_URL_DIRECT for PostgreSQL",
)

_MD = {"name": "Testland", "abbr": "TL"}
_US = {"name": "United States", "abbr": "US"}
_BOX = {
    "type": "Polygon",
    "coordinates": [[[-76.9, 39.1], [-76.1, 39.1], [-76.1, 39.9], [-76.9, 39.9], [-76.9, 39.1]]],
}
_OUTLINE = {
    "type": "Polygon",
    "coordinates": [[[-76.9, 39.1], [-76.1, 39.1], [-76.3, 39.9], [-76.9, 39.1]]],
}

_COUNTIES = {
    "Baltimore County": (-77.0, 39.0, -76.5, 40.0),
    "Baltimore city": (-76.5, 39.0, -76.4, 39.1),
    "St. Mary's County": (-76.4, 39.0, -76.0, 40.0),
}
_PLACES = {
    "Baltimore city": ("city", (-76.5, 39.0, -76.4, 39.1)),
    "Bel Air town": ("city", (-76.3, 39.1, -76.2, 39.2)),
    "Bel Air CDP": ("cdp", (-76.3, 39.3, -76.2, 39.4)),
    "Woodlawn CDP west": ("cdp", (-76.9, 39.1, -76.8, 39.2)),
    "Woodlawn CDP east": ("cdp", (-76.3, 39.5, -76.2, 39.6)),
    "Mount Airy town": ("city", (-76.6, 39.5, -76.35, 39.6)),
}


def _wkt(box: tuple[float, float, float, float]) -> str:
    west, south, east, north = box
    return (
        f"MULTIPOLYGON((({west} {south},{east} {south},{east} {north},"
        f"{west} {north},{west} {south})))"
    )


@dataclass
class _World:
    session: Session
    organization_id: int
    project_id: int
    stylebook_id: int
    license_id: int
    source: str = field(default_factory=lambda: f"test-{uuid4().hex[:8]}")

    def layer(
        self,
        units: list[tuple[str, str, str, tuple[float, float, float, float]]],
        **values: object,
    ) -> dict[str, int]:
        """One layer of (type, name, id, box). Returns boundary ids by source id."""
        layer = BackfieldBoundaryLayer(
            **{
                "key": uuid4().hex,
                "name": "Test",
                "source": self.source,
                "vintage_year": 2026,
                "license_id": self.license_id,
                **values,
            }
        )
        self.session.add(layer)
        self.session.flush()
        ids: dict[str, int] = {}
        for unit_type, name, external_id, box in units:
            row = BackfieldBoundary(
                layer_id=layer.id,
                unit_type=unit_type,
                external_id=external_id,
                name=name,
                geometry=func.ST_GeomFromText(_wkt(box), 4326),
            )
            self.session.add(row)
            self.session.flush()
            ids[external_id] = int(row.id)  # type: ignore[arg-type]
        record_layer_overlaps(self.session, int(layer.id))  # type: ignore[arg-type]
        return ids

    def state_map(self, vintage_year: int = 2026) -> dict[str, int]:
        """State, counties, and places. Keys: ``state``, ``county:<name>``, ``place:<name>``."""
        ids = self.layer(
            [("state", "Testland", "state", (-77.0, 39.0, -76.0, 40.0))], vintage_year=vintage_year
        )
        ids |= self.layer(
            [("county", name, f"county:{name}", box) for name, box in _COUNTIES.items()],
            vintage_year=vintage_year,
        )
        return ids | self.layer(
            [
                (unit, name.removesuffix(" west").removesuffix(" east"), f"place:{name}", box)
                for name, (unit, box) in _PLACES.items()
            ],
            vintage_year=vintage_year,
        )

    def find(self, location_type: str, text: str, **components: Any) -> int | str:
        """The linked boundary id, or the status."""
        answer = find_place_boundary(
            self.session,
            organization_id=self.organization_id,
            location_type=location_type,
            location_text=text,
            components={"state": _MD, "country": _US, **components},
        )
        if answer.link is None:
            assert answer.status is not BoundaryLookupStatus.linked
            return answer.status.value
        return answer.link.boundary_id

    def geocode(
        self, location_type: str, text: str, *, use_cache: bool = False, **components: Any
    ) -> tuple[str, dict[str, Any]]:
        """Run the real agent graph against this database. Returns (bucket, entry)."""

        def look_up(name: str, kind: str, comps: dict[str, Any]) -> dict[str, Any]:
            answer = find_project_place_boundary(
                self.session,
                project_id=self.project_id,
                location_type=kind,
                location_text=name,
                components=comps,
            )
            return {
                "status": answer.status.value,
                "link": answer.link.model_dump() if answer.link else None,
            }

        def strict(name: str, kind: str, comps: dict[str, Any]) -> dict[str, Any]:
            outcome = resolve_geocode_cache_strict_with_outcome(
                self.session,
                project_id=self.project_id,
                stylebook_id=self.stylebook_id,
                location_text=name,
                location_type=kind,
                components=comps,
            )
            return {
                "match_dict": outcome.match_dict,
                "ambiguous_tier1": outcome.ambiguous_tier1,
                "tier2_sanity_failed": outcome.tier2_sanity_failed,
            }

        comps = {"state": _MD, "country": _US, **components}
        output = asyncio.run(
            run_advanced_geocoding_agent(
                text,
                location_type,
                comps,
                text,
                extra_fields={"components": comps},
                use_cache=use_cache,
                geocode_cache_bundle={"strict_resolve_with_outcome": strict},
                boundary_lookup=look_up,
            )
        )
        assert output is not None
        assert output["places"]["needs_review"] == []
        areas = output["places"]["areas"].items()
        rows = [(f"areas.{bucket}", entry) for bucket, entries in areas for entry in entries]
        rows += [("points", entry) for entry in output["places"]["points"]]
        assert len(rows) == 1
        return rows[0]

    def save(self, bucket: str, entry: dict[str, Any]) -> SubstrateLocation:
        saved = _upsert_location(
            self.session,
            project_id=self.project_id,
            bucket=bucket,
            entry=entry,
            run_id="run",
            graph_id="graph",
        )
        assert saved is not None
        self.session.flush()
        self.session.refresh(saved.location)
        return saved.location

    def article(self, *locations: SubstrateLocation) -> int:
        article = SubstrateArticle(
            project_id=self.project_id, headline="T", text="T", pub_date=date(2026, 5, 1)
        )
        self.session.add(article)
        self.session.flush()
        for location in locations:
            self.session.add(
                SubstrateLocationMention(
                    article_id=article.id, location_id=location.id, nature="primary"
                )
            )
        self.session.flush()
        return int(article.id)  # type: ignore[arg-type]

    def search(self, boundary_id: int) -> dict[int, str]:
        found = match_articles_in_boundary(
            self.session,
            project_id=self.project_id,
            params=ArticleBoundaryParams(boundary_id=boundary_id),
        )
        return {item.article_id: item.match.match_class.value for item in found}

    def has_the_outline_of(self, location: SubstrateLocation, boundary_id: int) -> bool:
        """The place holds the link only, and its shape is the stored outline."""
        assert (location.geometry, location.geometry_json) == (None, None)
        assert location.boundary_id == boundary_id
        return place_shape(self.session, location) == boundary_outlines(
            self.session, [boundary_id]
        ).get(boundary_id)


def _organization(session: Session) -> int:
    row = BackfieldOrganization(name="Test", slug=f"boundary-link-{uuid4().hex[:8]}")
    session.add(row)
    session.flush()
    return int(row.id)  # type: ignore[arg-type]


@pytest.fixture
def world() -> Iterator[_World]:
    engine = make_test_engine(_DATABASE_URL)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            with Session(connection, join_transaction_mode="create_savepoint") as session:
                organization_id = _organization(session)
                project = BackfieldProject(
                    **project_ownership_fields(session, organization_id),
                    organization_id=organization_id,
                    name="Test",
                    slug=f"boundary-link-{uuid4().hex[:8]}",
                )
                license_row = BackfieldBoundaryLicense(key=uuid4().hex, name="Test")
                session.add(project)
                session.add(license_row)
                session.flush()
                yield _World(
                    session,
                    organization_id,
                    int(project.id),  # type: ignore[arg-type]
                    int(project.stylebook_id),
                    int(license_row.id),  # type: ignore[arg-type]
                )
        finally:
            transaction.rollback()


# --- names -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("St. Mary's County", "saint marys county"),
        ("St. Mary\u2019s County", "St. Mary's County"),
        ("Mt. Airy", "Mount Airy"),
        ("Ashton-Sandy Spring", "ashton sandy spring"),
        ("Cañon City", "Canon City"),
    ],
)
def test_spelling_variants_fold_to_one_name(left: str, right: str) -> None:
    assert fold_place_name(left) == fold_place_name(right)


@requires_postgres
def test_the_type_separates_the_two_baltimores(world: _World) -> None:
    ids = world.state_map()
    city, county = ids["place:Baltimore city"], ids["county:Baltimore County"]
    assert world.find("city", "Baltimore, TL", city="Baltimore") == city
    assert world.find("city", "Baltimore City, TL", city="Baltimore City") == city
    assert world.find("county", "Baltimore County, TL", county="Baltimore County") == county
    # A bare county name is never the independent city.
    assert world.find("county", "Baltimore, TL", county="Baltimore") == county
    assert (
        world.find("county", "Baltimore City, TL", county="Baltimore City")
        == ids["county:Baltimore city"]
    )


@requires_postgres
@pytest.mark.parametrize(
    ("location", "linked"),
    [
        ("Baltimore City, MD", "24510"),
        ("Baltimore City, Md.", "24510"),
        ("Baltimore City", "24510"),
        ("Baltimore City 21202", "24510"),
        ("City of Baltimore, MD", "24510"),
        ("Baltimore County, MD", "24005"),
    ],
)
def test_extracted_baltimore_counties_link_to_their_own_boundary(
    world: _World, location: str, linked: str
) -> None:
    world.layer([("state", "Maryland", "24", (-77.0, 39.0, -76.0, 40.0))])
    ids = world.layer(
        [
            ("county", "Baltimore County", "24005", _COUNTIES["Baltimore County"]),
            ("county", "Baltimore city", "24510", _COUNTIES["Baltimore city"]),
        ]
    )
    components = build_components(location, "county", extract_article_context(""))
    answer = find_place_boundary(
        world.session,
        organization_id=world.organization_id,
        location_type="county",
        location_text=location,
        components=components,
    )
    assert answer.link is not None
    assert answer.link.boundary_id == ids[linked]


@requires_postgres
def test_a_wrong_county_does_not_reject_a_single_match(world: _World) -> None:
    ids = world.state_map()
    found = world.find("city", "Baltimore, TL", city="Baltimore", county="Baltimore County")
    assert found == ids["place:Baltimore city"]


@requires_postgres
def test_places_that_share_a_name(world: _World) -> None:
    ids = world.state_map()
    # An incorporated town comes before a CDP.
    assert world.find("city", "Bel Air, TL", city="Bel Air") == ids["place:Bel Air town"]
    # Two CDPs: only a county tells them apart.
    assert world.find("city", "Woodlawn, TL", city="Woodlawn") == "ambiguous"
    west = world.find("city", "Woodlawn, TL", city="Woodlawn", county="Baltimore County")
    assert west == ids["place:Woodlawn CDP west"]
    east = world.find("city", "Woodlawn, TL", city="Woodlawn", county="St. Mary's")
    assert east == ids["place:Woodlawn CDP east"]


@requires_postgres
def test_state_links_and_the_name_can_come_from_the_text(world: _World) -> None:
    ids = world.state_map()
    assert world.find("state", "Testland") == ids["state"]
    assert world.find("state", "Testland", state={"name": "", "abbr": ""}) == ids["state"]


@requires_postgres
def test_what_the_store_does_not_have_is_not_found(world: _World) -> None:
    world.state_map()
    assert world.find("city", "Philadelphia, TL", city="Philadelphia") == "not_found"
    assert world.find("city", "Baltimore", city="Baltimore", state={}) == "not_found"
    other_state = {"name": "Ohio", "abbr": "OH"}
    assert world.find("city", "Baltimore, OH", city="Baltimore", state=other_state) == "not_found"
    abroad = {"name": "Ireland", "abbr": "IE"}
    assert world.find("city", "Baltimore", city="Baltimore", country=abroad) == "not_found"
    for kind in ("region_state", "natural", "country", "span", "political_district"):
        assert world.find(kind, "Testland") == "not_found"


@requires_postgres
def test_a_neighborhood_is_looked_up_inside_its_city(world: _World) -> None:
    ids = world.state_map()
    hoods = world.layer(
        [("neighborhood", "Canton", "canton", (-76.45, 39.01, -76.44, 39.02))],
        source=f"{world.source}-hoods",
        organization_id=world.organization_id,
        declared_parent_boundary_id=ids["place:Baltimore city"],
        declared_by="test",
        declared_on=date(2026, 1, 1),
    )
    found = world.find("neighborhood", "Canton", neighborhood="Canton", city="Baltimore")
    assert found == hoods["canton"]
    wrong_city = world.find("neighborhood", "Canton", neighborhood="Canton", city="Bel Air")
    assert wrong_city == "not_found"
    assert world.find("neighborhood", "Canton", neighborhood="Canton") == "not_found"


@requires_postgres
def test_the_newest_vintage_is_used(world: _World) -> None:
    newest = world.state_map(2027)
    world.state_map(2026)
    assert world.find("state", "Testland") == newest["state"]
    found = world.find("city", "Baltimore, TL", city="Baltimore")
    assert found == newest["place:Baltimore city"]


@requires_postgres
def test_another_organizations_layer_is_not_used(world: _World) -> None:
    other = _organization(world.session)
    world.layer([("state", "Testland", "state", (-77.0, 39.0, -76.0, 40.0))], organization_id=other)
    assert world.find("state", "Testland") == "not_found"


# --- the saved place ---------------------------------------------------------


@requires_postgres
def test_a_linked_place_is_saved_with_the_link_and_found_by_search(world: _World) -> None:
    ids = world.state_map()
    city = world.save(*world.geocode("city", "Mount Airy, TL", city="Mount Airy"))
    state = world.save(*world.geocode("state", "Testland"))
    assert city.boundary_id == ids["place:Mount Airy town"]
    assert city.geometry_kind == "boundary"
    assert city.status == "resolved"
    assert city.h3_cell is not None
    assert world.has_the_outline_of(city, ids["place:Mount Airy town"])
    assert state.boundary_id == ids["state"]

    city_story, state_story = world.article(city), world.article(state)
    contained, partial = BoundaryMatchClass.contained.value, BoundaryMatchClass.partial.value
    assert world.search(ids["state"]) == {city_story: contained, state_story: contained}
    assert world.search(ids["county:Baltimore County"])[city_story] == partial
    assert world.search(ids["county:St. Mary's County"])[city_story] == partial
    assert city_story not in world.search(ids["county:Baltimore city"])


@requires_postgres
def test_a_second_article_is_linked_when_the_cache_is_on(world: _World) -> None:
    ids = world.state_map()
    first = world.save(*world.geocode("city", "Baltimore, TL", use_cache=True, city="Baltimore"))
    cached = world.session.exec(
        select(SubstrateLocationCache).where(SubstrateLocationCache.project_id == world.project_id)
    ).one()
    # The cache row has the link too. The check of a venue's distance from its city reads it.
    assert (cached.geometry, cached.geometry_json) == (None, None)
    assert cached.boundary_id == ids["place:Baltimore city"]
    assert try_resolve_substrate_location_cache_geometry(
        world.session, project_id=world.project_id, location_text="Baltimore, TL"
    ) == place_shape(world.session, first)
    assert "geometry" not in cached.response_payload_json["geocode_result"]
    second = world.save(*world.geocode("city", "Baltimore, TL", use_cache=True, city="Baltimore"))
    assert second.id == first.id
    assert second.boundary_id == ids["place:Baltimore city"]


@requires_postgres
def test_an_unlinked_area_is_saved_with_no_shape(world: _World) -> None:
    world.state_map()
    bucket, entry = world.geocode("region_state", "Eastern Shore, TL")
    place = world.save(bucket, entry)
    assert (place.geometry_json, place.geometry_kind, place.boundary_id) == (None, None, None)
    assert place.status == "provisional"
    assert place.source_details_json["geocode_disposition"] == "abstained_no_boundary"


@requires_postgres
def test_a_boundary_that_is_gone_or_not_visible_is_not_linked(world: _World) -> None:
    world.state_map()
    hidden = world.layer(
        [("state", "Hidden", "hidden", (-77.0, 39.0, -76.0, 40.0))],
        organization_id=_organization(world.session),
        source=f"{world.source}-other",
    )
    bucket, entry = world.geocode("city", "Baltimore, TL", city="Baltimore")
    for boundary_id in (hidden["hidden"], 2_000_000_000):
        entry["geocode"]["result"]["boundary_id"] = boundary_id
        place = world.save(bucket, entry)
        assert (place.boundary_id, place.geometry_json) == (None, None)


# --- every writer of a shape sets or clears the link -------------------------


def _linked(world: _World) -> SubstrateLocation:
    world.state_map()
    return world.save(*world.geocode("city", "Baltimore, TL", city="Baltimore"))


def _entry_for(place: SubstrateLocation, geometry: dict[str, Any] | None) -> dict[str, Any]:
    result: dict[str, Any] = {"id": place.external_id, "formatted_address": "Baltimore"}
    if geometry is not None:
        result["geometry"] = geometry
    return {
        "id": "x",
        "location": place.name,
        "type": place.location_type,
        "geocode": {"geocode_type": "pelias", "result": result},
    }


@requires_postgres
def test_a_later_geocode_replaces_or_keeps_the_link(world: _World) -> None:
    place = _linked(world)
    linked_to = place.boundary_id
    kept = world.save("areas.cities", _entry_for(place, None))
    assert (kept.id, kept.boundary_id) == (place.id, linked_to)
    replaced = world.save("areas.cities", _entry_for(place, _BOX))
    assert (replaced.id, replaced.boundary_id) == (place.id, None)
    assert replaced.geometry_kind == "viewport_box"


@requires_postgres
def test_a_link_replaces_an_old_box_on_the_same_place(world: _World) -> None:
    ids = world.state_map()
    bucket, entry = world.geocode("city", "Baltimore, TL", city="Baltimore")
    old = {
        **entry,
        "geocode": {
            "geocode_type": "pelias",
            "result": {"id": entry["geocode"]["result"]["id"], "geometry": _BOX},
        },
    }
    before = world.save(bucket, old)
    assert before.boundary_id is None
    after = world.save(bucket, entry)
    assert after.id == before.id
    assert after.boundary_id == ids["place:Baltimore city"]
    assert world.has_the_outline_of(after, ids["place:Baltimore city"])


def _abstained(place: SubstrateLocation, disposition: str) -> dict[str, Any]:
    """An entry that finds ``place`` again by its identity and brings no shape."""
    return {**_entry_for(place, None), "geocode_disposition": disposition}


@requires_postgres
@pytest.mark.parametrize(
    ("disposition", "editorial", "kept"),
    [
        ("abstained_no_boundary", False, False),
        ("abstained_ambiguous_boundary", False, False),
        ("abstained_no_boundary_lookup", False, True),  # nobody looked
        ("abstained_no_boundary", True, True),
    ],
)
def test_an_abstention_removes_an_old_box(
    world: _World, disposition: str, editorial: bool, kept: bool
) -> None:
    place = _linked(world)
    assign_geojson_geometry(world.session, place, _BOX)
    if editorial:
        mark_geometry_editorial_override(place)
    world.session.flush()
    again = world.save("areas.cities", _abstained(place, disposition))
    assert again.id == place.id
    if kept:
        assert again.geometry_json == _BOX
        return
    cleared = (again.geometry, again.geometry_json, again.geometry_type, again.geometry_kind)
    assert cleared == (None, None, None, None)
    assert (again.h3_cell, again.h3_resolution) == (None, None)


@requires_postgres
def test_an_abstention_does_not_remove_a_link(world: _World) -> None:
    place = _linked(world)
    linked_to = place.boundary_id
    again = world.save("areas.cities", _abstained(place, "abstained_ambiguous_boundary"))
    assert (again.id, again.boundary_id) == (place.id, linked_to)
    assert place_shape(world.session, again) is not None


@requires_postgres
def test_the_outline_of_a_deleted_boundary_goes_away(world: _World) -> None:
    ids = world.state_map()
    bucket, entry = world.geocode("city", "Baltimore, TL", city="Baltimore")
    assert place_shape(world.session, world.save(bucket, entry)) is not None
    world.session.delete(world.session.get(BackfieldBoundary, ids["place:Baltimore city"]))
    world.session.flush()
    again = world.save(bucket, entry)
    assert (again.boundary_id, again.geometry_json, again.geometry_kind) == (None, None, None)
    assert (again.geometry_type, again.h3_cell) == (None, None)


@requires_postgres
def test_an_editors_shape_on_a_saved_place_is_not_linked(world: _World) -> None:
    place = _linked(world)
    assign_geojson_geometry(world.session, place, _BOX, geometry_kind="caller_box")
    mark_geometry_editorial_override(place)
    world.session.flush()
    assert place.boundary_id is None
    again = world.save(*world.geocode("city", "Baltimore, TL", city="Baltimore"))
    assert (again.id, again.boundary_id) == (place.id, None)
    assert again.geometry_kind == "caller_box"


@requires_postgres
def test_a_new_stylebook_record_takes_the_link_and_gives_it_back(world: _World) -> None:
    place = _linked(world)
    materialize_new_canonical_and_link(
        world.session, stylebook_id=world.stylebook_id, location=place
    )
    record = world.session.get(StylebookLocationCanonical, place.stylebook_location_canonical_id)
    assert record is not None
    assert (record.boundary_id, record.geometry_kind) == (place.boundary_id, "boundary")

    # A cache hit on the record keeps the record and the link.
    _, entry = world.geocode("city", "Baltimore, TL", use_cache=True, city="Baltimore")
    assert entry["geocode"]["result"]["canonical_id"] == str(record.id)
    assert entry["geocode"]["result"]["boundary_id"] == place.boundary_id

    def apply_to_place() -> None:
        apply_canonical_geometry_to_substrates(
            world.session,
            canon=record,
            substrate_ids=[int(place.id)],  # type: ignore[arg-type]
            visible_project_ids=[world.project_id],
        )

    boundary_id = record.boundary_id
    assign_geojson_geometry(world.session, record, _OUTLINE)
    apply_to_place()
    assert (record.boundary_id, place.boundary_id) == (None, None)
    assign_geojson_geometry_exact_kind(
        world.session, record, _OUTLINE, kind="boundary", boundary_id=boundary_id
    )
    apply_to_place()
    assert place.boundary_id == boundary_id


@requires_postgres
def test_a_merge_moves_the_link_with_the_shape(world: _World) -> None:
    place = _linked(world)

    def record(label: str) -> StylebookLocationCanonical:
        row = StylebookLocationCanonical(
            stylebook_id=world.stylebook_id, label=label, slug=uuid4().hex
        )
        world.session.add(row)
        return row

    source, target = record("Source"), record("Target")
    assign_geojson_geometry_exact_kind(
        world.session,
        source,
        place_shape(world.session, place),
        kind="boundary",
        boundary_id=place.boundary_id,
    )
    assign_geojson_geometry(world.session, target, _BOX)
    _apply_source_geography(world.session, source=source, target=target, overwrite_fields=True)
    assert target.boundary_id == place.boundary_id
    # The other way: an unlinked box replaces a linked outline, and the link goes.
    assign_geojson_geometry(world.session, source, _BOX)
    _apply_source_geography(world.session, source=source, target=target, overwrite_fields=True)
    assert target.boundary_id is None


@requires_postgres
@pytest.mark.parametrize("drawn", [None, _OUTLINE])
def test_a_reviewed_candidate_gives_its_record_the_link_unless_redrawn(
    world: _World, drawn: dict[str, Any] | None
) -> None:
    place = _linked(world)
    record_id = _create_location(
        world.session,
        place,
        stylebook_id=world.stylebook_id,
        label="Baltimore",
        kind=None,
        geometry_json=drawn,
        provenance="manual",
    )
    record = world.session.get(StylebookLocationCanonical, record_id)
    assert record is not None
    assert record.boundary_id == (place.boundary_id if drawn is None else None)
    assert record.geometry_kind == "boundary"


@requires_postgres
def test_every_copy_of_an_outline_gets_the_same_map_cell(world: _World) -> None:
    ids = world.state_map()
    # Open on the east side, so the center of its box is outside it.
    crescent = (
        "MULTIPOLYGON(((-77 39,-76 39,-76 39.2,-76.8 39.2,-76.8 39.8,-76 39.8,-76 40,-77 40,"
        "-77 39)))"
    )
    boundary = world.session.get(BackfieldBoundary, ids["place:Baltimore city"])
    assert boundary is not None
    boundary.geometry = func.ST_GeomFromText(crescent, 4326)
    world.session.flush()
    place = world.save(*world.geocode("city", "Baltimore, TL", city="Baltimore"))
    in_the_crescent = (latlng_to_cell(39.5, -76.9, 4), 4)
    assert (place.h3_cell, place.h3_resolution) == in_the_crescent

    # A place that was saved under an older rule does not pass its cell on.
    old_cell = latlng_to_cell(39.5, -76.5, 4)
    place.h3_cell = old_cell
    reviewed_id = _create_location(
        world.session,
        place,
        stylebook_id=world.stylebook_id,
        label="Reviewed",
        kind=None,
        geometry_json=None,
        provenance="manual",
    )
    materialize_new_canonical_and_link(
        world.session, stylebook_id=world.stylebook_id, location=place
    )
    merged = StylebookLocationCanonical(
        stylebook_id=world.stylebook_id, label="Merged", slug=uuid4().hex
    )
    world.session.add(merged)
    reviewed = world.session.get(StylebookLocationCanonical, reviewed_id)
    created = world.session.get(StylebookLocationCanonical, place.stylebook_location_canonical_id)
    assert reviewed is not None and created is not None and created.id != reviewed.id
    _apply_source_geography(world.session, source=created, target=merged, overwrite_fields=True)
    for record in (reviewed, created, merged):
        assert record.boundary_id == place.boundary_id
        assert (record.h3_cell, record.h3_resolution) == in_the_crescent

    # The saved place itself gets the new cell when it is geocoded again.
    assert place.h3_cell == old_cell
    again = world.save(*world.geocode("city", "Baltimore, TL", city="Baltimore"))
    assert (again.id, again.h3_cell) == (place.id, in_the_crescent[0])


@requires_postgres
def test_public_output_leaves_out_a_stored_outline(world: _World) -> None:
    place = _linked(world)
    drawn = world.save(
        "areas.cities",
        {**_entry_for(place, _OUTLINE), "location": "Elsewhere"}
        | {"geocode": {"geocode_type": "pelias", "result": {"id": "other", "geometry": _OUTLINE}}},
    )
    article_id = world.article(place, drawn)
    mention_ids = world.session.exec(
        select(SubstrateLocationMention.id).where(SubstrateLocationMention.article_id == article_id)
    ).all()
    mentions = location_mentions_out_by_ids(world.session, [int(m) for m in mention_ids if m])
    out = {o.label: o for o in mentions.values()}
    assert out[place.name].geometry_json is None
    assert out[place.name].geometry_type == "MultiPolygon"
    assert out["Elsewhere"].geometry_json == _OUTLINE

    materialize_new_canonical_and_link(
        world.session, stylebook_id=world.stylebook_id, location=place
    )
    record = world.session.get(StylebookLocationCanonical, place.stylebook_location_canonical_id)
    assert record is not None and place_shape(world.session, record) is not None
    assert _location_to_public_out(record).geometry_json is None


# --- an abstention is not a geocoder failure ---------------------------------


@requires_postgres
def test_the_replace_guard_allows_boxes_that_go_away_on_purpose(world: _World) -> None:
    world.state_map()
    shore = world.save(*world.geocode("region_state", "Eastern Shore, TL"))
    west = world.save(*world.geocode("region_state", "Western Testland, TL"))
    article_id = world.article(shore, west)
    assert_geography_retained(world.session, article_id=article_id, before=2)

    # The same two places without the recorded decision look like a failed geocoder.
    for place in (shore, west):
        place.source_details_json = {}
        world.session.add(place)
    world.session.flush()
    with pytest.raises(DestructiveGeographyReplaceBlocked):
        assert_geography_retained(world.session, article_id=article_id, before=2)


@requires_postgres
def test_run_coverage_counts_the_areas_with_no_shape_by_decision(world: _World) -> None:
    world.state_map()
    shore = world.save(*world.geocode("region_state", "Eastern Shore, TL"))
    linked = world.save(*world.geocode("city", "Baltimore, TL", city="Baltimore"))
    failed = world.save("areas.cities", {"id": "x", "location": "Failed", "type": "city"})
    graph = AgateGraph(id=uuid4().hex, name="Test", spec_json="{}", project_id=world.project_id)
    run = AgateRun(id=uuid4().hex, graph_id=graph.id, status="running")
    for row in (graph, run):
        world.session.add(row)
        world.session.flush()
    world.session.add(
        AgateProcessedItem(
            run_id=run.id,
            source_file="x.json",
            input_json="{}",
            result_json="{}",
            status="succeeded",
            substrate_article_id=world.article(shore, linked, failed),
        )
    )
    world.session.flush()
    assert collect_run_geometry_coverage(world.session, str(run.id)) == {
        "articles": 1,
        "mentions": 3,
        "with_geometry": 1,
        "shapeless_by_decision": 1,
    }


def test_coverage_does_not_count_areas_with_no_shape_by_decision() -> None:
    coverage = {"articles": 5, "mentions": 60, "with_geometry": 25}
    assert coverage_failure_reason(coverage) is not None
    assert coverage_failure_reason({**coverage, "shapeless_by_decision": 30}) is None
