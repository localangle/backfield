"""A linked place has its shape in the boundary store, and every reader finds it there.

The dangerous failure is silent: a reader that takes the empty ``geometry`` of a linked place for a
place with no shape. So each reader has a test here with a place that holds the link and nothing
else.

The searches are compared with ``_Reference``: queries that read the shape from a copy on the row,
which is how the searches worked when a linked place had one. They are also compared with
``data/searches_with_outline_copies.json``: the answers of that earlier code for the same places.

These tests need ``BACKFIELD_DATABASE_URL_DIRECT`` pointing at PostgreSQL with PostGIS, migrated to
head. Each test runs inside one outer transaction that is rolled back.
"""

# The shared ``world`` fixture is imported, and each test takes it as an argument.
# ruff: noqa: F811

from __future__ import annotations

import json
import math
from argparse import Namespace
from collections.abc import Callable, Iterator, Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from time import sleep
from typing import Any
from uuid import uuid4

import backfield_entities.entities.location.merge as merge_module
import pytest
import worker.substrate.entities.location.handler as handler_module
from agate_nodes.geocode_agent.nodes.consolidate import _point_entry_without_geometry
from api.processed_item.entities.location.locations_merge import build_merged_locations_lane
from api.processed_item.entities.location.review_enrichment import (
    _apply_persisted_geometry_to_place,
    _attach_location_identity,
    enrich_merged_locations_for_review,
)
from api.processed_item.overlay.validate import validate_processed_item_overlay_geometry
from backfield_cli.boundaries import _run_restore_copies, format_copies_report
from backfield_db import (
    AgateGraph,
    AgateProcessedItem,
    AgateRun,
    BackfieldBoundary,
    BackfieldBoundaryLayer,
    BackfieldProject,
    BackfieldUser,
    Stylebook,
    StylebookCleanupAction,
    StylebookLocationCanonical,
    SubstrateArticle,
    SubstrateLocation,
    SubstrateLocationCache,
    SubstrateLocationMention,
)
from backfield_entities.canonical.link_commit_gate import _location_link_blocked
from backfield_entities.canonical.plan_types import CanonicalPersistDecision, CanonicalPersistPlan
from backfield_entities.catalog.full_bundle import (
    _iter_locations_with_shapes,
    location_canonical_to_export_dict,
)
from backfield_entities.catalog.project_teardown import delete_project
from backfield_entities.catalog.stylebook_library import (
    _reset_substrate_links_for_stylebook_delete,
)
from backfield_entities.cleanup import removal_items, removal_ops
from backfield_entities.cleanup.before_state import capture_merge_before_state
from backfield_entities.cleanup.decision_items import DecisionApplyItem, _before_state
from backfield_entities.cleanup.edit_items import (
    EditApplyItem,
    EditApplyResult,
    EditRequestBody,
    _saved_places_to_update,
    _set_geometry,
    apply_edit_items,
)
from backfield_entities.cleanup.entity_models import cleanup_entity_models
from backfield_entities.cleanup.export import canonical_export_details
from backfield_entities.cleanup.ledger import ActionCaller
from backfield_entities.cleanup.removal_items import (
    DeletionRequestBody,
    RetirementRequestBody,
    apply_deletion_items,
    apply_retirement_items,
)
from backfield_entities.cleanup.removal_ops import delete_canonical, retire_canonical
from backfield_entities.cleanup.runs import open_run
from backfield_entities.entities.linking.substrate_actions import (
    dispose_orphan_substrate_without_requeue,
    link_substrate_to_canonical_atomic,
    unlink_substrate_from_canonical,
)
from backfield_entities.entities.location import geometry_apply, linked_locks
from backfield_entities.entities.location.geometry_apply import (
    GEOMETRY_EDITORIAL_OVERRIDE_KEY,
    NoGeographyToApplyError,
    adopt_saved_place_geometry,
    apply_canonical_geometry_to_substrates,
    substrate_has_editorial_geometry_override,
)
from backfield_entities.entities.location.merge import (
    _merge_geography,
    merge_location_canonical_into,
)
from backfield_entities.entities.location.persist import (
    apply_canonical_persist_plan,
    create_standalone_canonical,
    materialize_new_canonical_and_link,
)
from backfield_entities.entities.location.policy import (
    _substrate_preflight_strict_gates,
    rank_scored_canonical_recall_matches,
)
from backfield_entities.geo import geometry_bind, linked_places
from backfield_entities.geo.area_disposition import shapeless_by_decision
from backfield_entities.geo.boundary_load import (
    BoundaryFeature,
    LayerLoadResult,
    LayerSpec,
    LicenseSpec,
    load_boundary_layer,
)
from backfield_entities.geo.boundary_lock import lock_boundary_loads
from backfield_entities.geo.boundary_lookup import visible_boundary_geometry
from backfield_entities.geo.geometry_bind import (
    assign_geojson_geometry,
    assign_geojson_geometry_exact_kind,
    geometry_bind_value,
)
from backfield_entities.geo.geometry_kind_backfill import BackfillScope, backfill_geometry_kind
from backfield_entities.geo.h3_index import apply_h3_fields
from backfield_entities.geo.linked_places import (
    drop_cache_rows_without_boundary,
    refresh_all_map_cells,
    refresh_all_types,
    remove_outline_copies,
    restore_outline_copies,
)
from backfield_entities.geo.place_shape import boundary_outlines, place_shape, place_shapes
from backfield_entities.geo.radius_match import SEARCH_CIRCLE_SQL, near_place_ctes
from backfield_entities.ingest.geocode_cache.resolve import _canonical_winner_passes_content_sanity
from backfield_entities.matching.spatial import (
    _postgres_point_pairs,
    nearby_point_location_canonical_ids,
)
from backfield_entities.public.article_geo_cell_detail import (
    PublicArticleGeoCellDetailParams,
    search_public_articles_in_cell,
)
from backfield_entities.public.article_geo_cells import (
    PublicArticleGeoCellsParams,
    _postgres_candidate_rows,
    aggregate_article_geo_cells_in_boundary,
)
from backfield_entities.public.article_geo_cells_batch import (
    PublicArticleGeoCellsBatchParams,
    search_public_articles_in_cells,
)
from backfield_entities.public.article_geo_search import (
    MILES_TO_METERS,
    ArticleBoundaryParams,
    PublicArticleGeoSearchMode,
    PublicArticleGeoSearchParams,
    _postgres_matching_pairs,
    match_articles_in_boundary,
)
from backfield_entities.public.article_hub import location_mentions_out_by_ids
from backfield_entities.public.location_geo_search import (
    PublicLocationGeoSearchMode,
    PublicLocationGeoSearchParams,
    _postgres_geo_ids,
    match_locations_in_boundary,
)
from backfield_entities.public.locations import (
    PublicLocationSearchParams,
    _location_to_public_out,
)
from backfield_entities.quality.finders.location_geography_issues import (
    list_location_geography_issues,
)
from fastapi.testclient import TestClient
from sqlalchemy import event, func, text
from sqlalchemy.engine import Engine
from sqlmodel import Session, select
from stylebook_api.deps import get_auth, get_session
from stylebook_api.entities.location.locations import PatchGeometryBody, patch_location_geometry
from stylebook_api.main import app
from stylebook_api.routers.stylebook_canonicals import (
    PatchCanonicalGeometryBody,
    patch_canonical_location_geometry,
)
from stylebook_api.routers.stylebook_cleanup_actions import (
    delete_empty_cleanup_canonical_location,
)
from worker.geocoder_health import collect_run_geometry_coverage, coverage_failure_reason
from worker.substrate.canonical.adjudication import LocationAdjudicationPrepared
from worker.substrate.content.geography_guard import (
    DestructiveGeographyReplaceBlocked,
    assert_geography_retained,
    count_article_geometry,
    count_article_shapeless_by_decision,
)
from worker.substrate.entities.location.mentions import demote_container_mentions_for_article
from worker.substrate.orchestration import persist_from_consolidated

from tests.project_helpers import (
    delete_test_project_tree,
    dispose_test_engines,  # noqa: F401 (autouse fixture)
    make_test_engine,
    project_ownership_fields,
)
from tests.worker.test_boundary_link_postgres import (
    _BOX,
    _DATABASE_URL,
    _OUTLINE,
    _US,
    _abstained,
    _entry_for,
    _organization,
    _World,
    requires_postgres,
    world,  # noqa: F401 (fixture)
)

pytestmark = requires_postgres

_TABLES = ("substrate_location", "stylebook_location_canonical", "substrate_location_cache")


def _point(lng: float, lat: float) -> dict[str, Any]:
    return {"type": "Point", "coordinates": [lng, lat]}


def _city(world: _World, name: str = "Baltimore") -> SubstrateLocation:
    return world.save(*world.geocode("city", f"{name}, TL", city=name))


def _record_of(world: _World, place: SubstrateLocation) -> StylebookLocationCanonical:
    materialize_new_canonical_and_link(
        world.session, stylebook_id=world.stylebook_id, location=place
    )
    record = world.session.get(StylebookLocationCanonical, place.stylebook_location_canonical_id)
    assert record is not None
    world.session.refresh(record)
    return record


def _place(
    world: _World,
    name: str,
    shape: dict[str, Any],
    location_type: str = "place",
) -> SubstrateLocation:
    row = SubstrateLocation(
        project_id=world.project_id,
        name=name,
        normalized_name=name.lower(),
        location_type=location_type,
        status="resolved",
    )
    assign_geojson_geometry(world.session, row, shape)
    world.session.add(row)
    world.session.flush()
    return row


def _put_copies_back(world: _World) -> None:
    """Give every linked row of the test the copy of the outline that it used to have."""
    for table, json_type in zip(_TABLES, ("json", "jsonb", "json"), strict=True):
        world.session.execute(
            text(
                f"UPDATE {table} p SET geometry = b.geometry, "
                f"geometry_json = ST_AsGeoJSON(b.geometry, 15)::{json_type} "
                f"FROM backfield_boundary b WHERE b.id = p.boundary_id AND {_owner(table)}"
            ),
            {"project_id": world.project_id, "stylebook_id": world.stylebook_id},
        )
    world.session.expire_all()


def _owner(table: str) -> str:
    """Only the rows of the test. Another test can have committed rows."""
    if table == "stylebook_location_canonical":
        return "p.stylebook_id = :stylebook_id AND CAST(:project_id AS integer) IS NOT NULL"
    return "p.project_id = :project_id AND CAST(:stylebook_id AS integer) IS NOT NULL"


def _own_shapes(world: _World, table: str) -> int:
    """Linked rows of the test that hold a shape of their own."""
    return int(
        world.session.execute(
            text(
                f"SELECT count(*) FROM {table} p WHERE boundary_id IS NOT NULL AND {_owner(table)}"
                " AND (geometry IS NOT NULL OR COALESCE(geometry_json::text, 'null') <> 'null')"
            ),
            {"project_id": world.project_id, "stylebook_id": world.stylebook_id},
        ).scalar_one()
    )


# --- the searches ------------------------------------------------------------

_EARLIER_ANSWERS = Path(__file__).parent / "data" / "searches_with_outline_copies.json"
_CENTERS = {"in the city": (-76.45, 39.05), "in the town": (-76.45, 39.55), "far": (-75.0, 38.0)}
_RADII = (1.0, 6.0, 12.0, 60.0, 400.0)
_BOXES = {
    "around the city": (-76.6, 38.9, -76.3, 39.2),
    "in the state": (-76.9, 39.1, -76.1, 39.9),
    "all": (-78.0, 38.0, -75.0, 41.0),
    "nothing": (-70.0, 30.0, -69.0, 31.0),
}


class _Reference:
    """The searches as they were: each one reads the shape from the row itself."""

    _AREA = "ST_MakeEnvelope(:west, :south, :east, :north, 4326)"
    _UNIT = (
        "LEFT JOIN backfield_boundary bd ON bd.id = p.boundary_id "
        "LEFT JOIN backfield_unit_type ut ON ut.key = bd.unit_type"
    )

    def __init__(self, world: _World) -> None:
        self.session = world.session
        self.ids = {"project_id": world.project_id, "stylebook_id": world.stylebook_id}

    def _rows(self, sql: str, **values: object) -> list[tuple[Any, ...]]:
        used = {k: v for k, v in {**self.ids, **values}.items() if f":{k}" in sql}
        return [tuple(row) for row in self.session.execute(text(sql), used).all()]

    @staticmethod
    def _circle() -> tuple[str, str]:
        center = "ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography"
        return center, f"ST_Buffer({center}, :meters, 32)::geometry"

    def articles_by_radius(self, lng: float, lat: float, meters: float) -> list[tuple[Any, ...]]:
        center, circle = self._circle()
        return self._rows(
            f"""
            SELECT lm.id, lm.article_id FROM substrate_location_mention lm
            JOIN substrate_location p ON p.id = lm.location_id {self._UNIT}
            WHERE p.project_id = :project_id
              AND ST_DWithin(p.geometry::geography, {center}, :meters)
              AND (ST_CoveredBy(p.geometry, {circle})
                   OR (ut.is_administrative IS NOT TRUE
                       AND lm.extent IS DISTINCT FROM 'within_place'))
            """,
            lng=lng,
            lat=lat,
            meters=meters,
        )

    def records_by_radius(self, lng: float, lat: float, meters: float) -> list[str]:
        center, circle = self._circle()
        rows = self._rows(
            f"""
            SELECT p.id FROM stylebook_location_canonical p {self._UNIT}
            WHERE p.stylebook_id = :stylebook_id AND p.status = 'active'
              AND ST_DWithin(p.geometry::geography, {center}, :meters)
              AND (ut.is_administrative IS NOT TRUE OR ST_CoveredBy(p.geometry, {circle}))
            ORDER BY ST_Distance(p.geometry::geography, {center}), lower(p.label), p.id
            """,
            lng=lng,
            lat=lat,
            meters=meters,
        )
        return [row[0] for row in rows]

    def by_box(self, box: dict[str, float], columns: str, extra: str = "") -> list[tuple[Any, ...]]:
        return self._rows(
            f"""
            SELECT {columns} FROM substrate_location_mention lm
            JOIN substrate_location p ON p.id = lm.location_id
            WHERE p.project_id = :project_id
              AND ST_DWithin(p.geometry::geography, {self._AREA}::geography, 0)
              AND (lm.extent IS DISTINCT FROM 'within_place'
                   OR ST_CoveredBy(p.geometry, {self._AREA})) {extra}
            """,
            **box,
        )

    def records_by_box(self, box: dict[str, float]) -> list[str]:
        rows = self._rows(
            f"""
            SELECT p.id FROM stylebook_location_canonical p
            WHERE p.stylebook_id = :stylebook_id AND p.status = 'active'
              AND ST_DWithin(p.geometry::geography, {self._AREA}::geography, 0)
            ORDER BY lower(p.label), p.id
            """,
            **box,
        )
        return [row[0] for row in rows]

    def all(self) -> dict[str, list[Any]]:
        found: dict[str, list[Any]] = {}
        for name, (lng, lat) in _CENTERS.items():
            for miles in _RADII:
                meters = miles * MILES_TO_METERS
                key = f"{miles} miles {name}"
                found[f"articles {key}"] = sorted(self.articles_by_radius(lng, lat, meters))
                found[f"records {key}"] = self.records_by_radius(lng, lat, meters)
        for name, corners in _BOXES.items():
            box = dict(zip(("west", "south", "east", "north"), corners, strict=True))
            found[f"articles {name}"] = sorted(self.by_box(box, "lm.id, lm.article_id"))
            found[f"records {name}"] = self.records_by_box(box)
            found[f"cells {name}"] = sorted(
                self.by_box(box, "lm.article_id, p.h3_cell, p.h3_resolution", "AND p.h3_cell <> ''")
            )
        return found


def _searches(world: _World) -> dict[str, list[Any]]:
    """The real searches, under the same keys as ``_Reference.all``."""
    ids = {"project_id": world.project_id}
    found: dict[str, list[Any]] = {}
    for name, (lng, lat) in _CENTERS.items():
        for miles in _RADII:
            point = {"center_lng": lng, "center_lat": lat, "radius_miles": miles}
            key = f"{miles} miles {name}"
            found[f"articles {key}"] = sorted(
                _postgres_matching_pairs(
                    world.session,
                    **ids,
                    params=PublicArticleGeoSearchParams(PublicArticleGeoSearchMode.point, **point),
                )
            )
            found[f"records {key}"] = _postgres_geo_ids(
                world.session,
                stylebook_id=world.stylebook_id,
                params=PublicLocationGeoSearchParams(PublicLocationGeoSearchMode.point, **point),
            )
    for name, corners in _BOXES.items():
        box = dict(zip(("min_lng", "min_lat", "max_lng", "max_lat"), corners, strict=True))
        found[f"articles {name}"] = sorted(
            _postgres_matching_pairs(
                world.session,
                **ids,
                params=PublicArticleGeoSearchParams(PublicArticleGeoSearchMode.bbox, **box),
            )
        )
        found[f"records {name}"] = _postgres_geo_ids(
            world.session,
            stylebook_id=world.stylebook_id,
            params=PublicLocationGeoSearchParams(PublicLocationGeoSearchMode.bbox, **box),
        )
        found[f"cells {name}"] = sorted(
            _postgres_candidate_rows(
                world.session, **ids, params=PublicArticleGeoCellsParams(**box)
            )
        )
    return found


def _named_searches(world: _World) -> dict[str, str]:
    """``_searches`` with names for ids. ``Pier:cnw`` is three articles about the pier, by extent:
    coextensive, none, and within_place.
    """
    names = {
        article_id: (name, (extent or "none")[0])
        for article_id, name, extent in world.session.execute(
            text(
                "SELECT m.article_id, p.name, m.extent FROM substrate_location_mention m "
                "JOIN substrate_location p ON p.id = m.location_id WHERE p.project_id = :id"
            ),
            {"id": world.project_id},
        )
    }
    labels = {
        str(row.id): row.label
        for row in world.session.exec(
            select(StylebookLocationCanonical).where(
                StylebookLocationCanonical.stylebook_id == world.stylebook_id
            )
        )
    }
    found: dict[str, str] = {}
    for key, rows in _searches(world).items():
        if key.startswith("records"):
            found[key] = " > ".join(labels[row] for row in rows)
            continue
        extents: dict[str, list[str]] = {}
        for row in rows:
            is_cell = key.startswith("cells")
            name, extent = names[row[0] if is_cell else row[1]]
            extents.setdefault(f"{name} {row[1]}" if is_cell else name, []).append(extent)
        found[key] = " | ".join(
            f"{name}:{''.join(sorted(extents[name]))}" for name in sorted(extents)
        )
    return found


def _boundary_searches(world: _World, boundary_ids: list[int]) -> list[Any]:
    session, project_id = world.session, world.project_id
    whole = PublicArticleGeoCellsParams(0, 0, 0, 0)
    return [
        (
            match_articles_in_boundary(
                session, project_id=project_id, params=ArticleBoundaryParams(boundary_id=b)
            ),
            match_locations_in_boundary(
                session,
                stylebook_id=world.stylebook_id,
                project_id=project_id,
                boundary_id=b,
                params=PublicLocationSearchParams(),
            ),
            aggregate_article_geo_cells_in_boundary(
                session, project_id=project_id, boundary_id=b, params=whole
            ),
        )
        for b in boundary_ids
    ]


def _populate(world: _World) -> dict[str, int]:
    """Linked and unlinked places of every kind, with mentions of every extent, and records."""
    ids = world.state_map()
    places = [
        _city(world),
        _city(world, "Mount Airy"),
        _city(world, "Bel Air"),
        world.save(*world.geocode("city", "Woodlawn, TL", city="Woodlawn", county="St. Mary's")),
        world.save(*world.geocode("state", "Testland")),
        world.save(*world.geocode("county", "Baltimore County, TL", county="Baltimore County")),
        _place(world, "Pier", _point(-76.45, 39.05)),
        _place(world, "Farm", _point(-76.7, 39.7)),
        _place(world, "Old box", _BOX, "county"),
        _place(world, "Drawn", _OUTLINE, "region_city"),
        _place(
            world,
            "Street",
            {"type": "LineString", "coordinates": [[-76.46, 39.02], [-76.42, 39.03]]},
            "street_road",
        ),
    ]
    for place in places:
        for extent in (None, "coextensive", "within_place"):
            article_id = world.article(place)
            mention = world.session.exec(
                select(SubstrateLocationMention).where(
                    SubstrateLocationMention.article_id == article_id
                )
            ).one()
            mention.extent = extent
        _record_of(world, place)
    world.session.flush()
    return ids


def test_each_search_gives_the_same_result_with_the_copy_and_without_it(world: _World) -> None:
    ids = _populate(world)
    linked = [ids["state"], ids["place:Baltimore city"], ids["county:Baltimore County"]]
    assert all(_own_shapes(world, table) == 0 for table in _TABLES)
    without_copies = _searches(world)
    boundary_without_copies = _boundary_searches(world, linked)
    # The answers of the code from when each linked row had a copy, for the same places.
    assert _named_searches(world) == json.loads(_EARLIER_ANSWERS.read_text())

    _put_copies_back(world)
    assert _own_shapes(world, "substrate_location") == 6
    reference = _Reference(world).all()
    assert without_copies == reference
    assert _searches(world) == reference
    assert _boundary_searches(world, linked) == boundary_without_copies

    # The comparison means something only when linked places are in the results.
    city = _city(world)
    city_mentions = set(
        world.session.exec(
            select(SubstrateLocationMention.id).where(
                SubstrateLocationMention.location_id == city.id
            )
        ).all()
    )
    for key in ("articles 12.0 miles in the city", "articles around the city"):
        assert city_mentions <= {mention_id for mention_id, _ in reference[key]}
    assert not city_mentions & {m for m, _ in reference["articles 1.0 miles in the city"]}
    assert str(city.stylebook_location_canonical_id) in reference["records 12.0 miles in the city"]
    assert all(articles and records for articles, records, _ in boundary_without_copies)
    assert reference["articles nothing"] == reference["cells nothing"] == []


def test_each_filter_applies_to_the_places_that_share_an_outline(world: _World) -> None:
    ids = world.state_map()
    city = _city(world)
    entry = _entry_for(city, None)
    entry["geocode"]["result"] = {"id": "area", "boundary_id": ids["place:Baltimore city"]}
    area = world.save("areas.other", {**entry, "location": "Area", "type": "region_city"})
    pier = _place(world, "Pier", _point(-76.45, 39.05))
    assert area.id != city.id and area.boundary_id == city.boundary_id
    point = {"center_lng": -76.45, "center_lat": 39.05, "radius_miles": 20.0}

    for place in (city, area, pier):
        article_id = world.article(place)
        params = PublicArticleGeoSearchParams(
            PublicArticleGeoSearchMode.point, **point, location_types=(str(place.location_type),)
        )
        pairs = _postgres_matching_pairs(world.session, project_id=world.project_id, params=params)
        assert [article for _, article in pairs] == [article_id]

    record, _ = _record_of(world, city), _record_of(world, area)
    other = Stylebook(
        organization_id=world.organization_id, name="Other", slug=uuid4().hex, is_default=False
    )
    world.session.add(other)
    world.session.flush()
    for values in ({"stylebook_id": other.id}, {"status": "inactive"}):
        world.session.add(
            StylebookLocationCanonical(
                **{"stylebook_id": world.stylebook_id, "label": "Baltimore", **values},
                slug=uuid4().hex,
                location_type="city",
                boundary_id=city.boundary_id,
            )
        )
    world.session.flush()
    for mode, where in (
        (PublicLocationGeoSearchMode.point, point),
        (
            PublicLocationGeoSearchMode.bbox,
            {"min_lng": -77.0, "min_lat": 39.0, "max_lng": -76.0, "max_lat": 40.0},
        ),
    ):
        found = _postgres_geo_ids(
            world.session,
            stylebook_id=world.stylebook_id,
            params=PublicLocationGeoSearchParams(mode, **where, location_type="city"),
        )
        assert found == [str(record.id)]


# --- a layer that is loaded again --------------------------------------------


def test_a_radius_search_of_records_does_not_measure_a_unit_that_cannot_match(
    world: _World,
) -> None:
    """The state around the circle is a large outline, and its distance is slow to compute."""
    world.state_map()
    _record_of(world, _city(world))

    def near_units(meters: int, *, measure: bool) -> int:
        ctes = near_place_ctes(
            "stylebook_location_canonical",
            "slc",
            where="slc.stylebook_id = :id",
            distance_sql=":radius_meters",
            units_must_fit=True,
            measure=measure,
        )
        sql = f"""
            WITH search_area AS (
                SELECT ST_SetSRID(ST_MakePoint(:center_lng, :center_lat), 4326)::geography AS geom,
                       {SEARCH_CIRCLE_SQL} AS area
            ), {ctes}
            SELECT count(*) FROM near_boundary
        """
        lng, lat = _CENTERS["in the city"]
        values = {"id": world.stylebook_id, "radius_meters": meters}
        found = world.session.execute(text(sql), {**values, "center_lng": lng, "center_lat": lat})
        return int(found.scalar_one())

    assert near_units(100, measure=True) == 0
    assert near_units(100_000, measure=True) == 1
    # The search of articles reads the flag, so it needs the row.
    assert near_units(100, measure=False) == 1


def _runs_before(plan: str, first: str, then: str) -> bool:
    """``first`` is in a step inside the step of ``then``, or before it in the same filter."""
    conditions = [line for line in plan.splitlines() if "Filter: " in line or "Cond: " in line]
    inner, outer = (
        next((line for line in conditions if part in line), "") for part in (first, then)
    )
    assert outer
    if inner == outer:
        return inner.index(first) < inner.index(then)
    return len(inner) - len(inner.lstrip()) > len(outer) - len(outer.lstrip())


def test_a_cell_search_tests_only_the_places_that_the_filters_keep(world: _World) -> None:
    """A box can hold each place of a project, and a filter can keep a few of them."""
    session = world.session
    world.state_map()
    city, hall = _city(world), _place(world, "Hall", _point(-76.6, 39.3))
    session.flush()
    kept = _place(world, "Kept", _point(-76.6, 39.3))
    for place in (city, hall, kept):
        world.article(place)
    mention = session.exec(
        select(SubstrateLocationMention).where(SubstrateLocationMention.location_id == kept.id)
    ).one()
    mention.nature = "historical"
    kept.location_type = "address"
    session.flush()
    statements: list[tuple[str, Any]] = []

    def keep(_c: Any, _cursor: Any, statement: str, parameters: Any, *_rest: Any) -> None:
        if "near_place" in statement:
            statements.append((statement, parameters))

    def search(**filters: Any) -> tuple[set[int], int, str]:
        """The places that were tested, the number of outlines, and the plan."""
        statements.clear()
        connection = session.connection()
        event.listen(connection, "before_cursor_execute", keep)
        params = PublicArticleGeoCellsParams(-80.0, 37.0, -74.0, 41.0, **filters)
        rows = _postgres_candidate_rows(session, project_id=world.project_id, params=params)
        event.remove(connection, "before_cursor_execute", keep)
        [(statement, parameters)] = statements
        ctes = statement[: statement.index("SELECT lm.article_id")]
        assert rows
        with connection.connection.cursor() as cursor:
            cursor.execute(ctes + "SELECT id FROM near_place", parameters)
            places = {int(row[0]) for row in cursor.fetchall()}
            cursor.execute(ctes + "SELECT count(*) FROM near_boundary", parameters)
            [outlines] = cursor.fetchone() or [None]
            cursor.execute("EXPLAIN " + statement, parameters)
            plan = "\n".join(row[0] for row in cursor.fetchall())
        return places, int(outlines), plan

    places, outlines, _plan = search()
    assert {city.id, hall.id, kept.id} <= places and outlines == 1
    for filters in ({"natures": ("historical",)}, {"location_type": "address"}):
        places, outlines, plan = search(**filters)
        assert (places, outlines) == ({kept.id}, 0)
        # An outline is measured only after the test that a place of the search is linked to it.
        measured = plan.split("CTE near_boundary")[1].split("CTE near_place")[0]
        assert _runs_before(measured, "SubPlan", "st_dwithin")
    # The places of the kept mentions are read first, and then compared with the box.
    _places, _outlines, plan = search(natures=("historical",))
    assert _runs_before(plan.split("CTE near_place")[1], "(nature = ", "st_dwithin")


class _Layer:
    """One town in a layer that the real loader writes, so that it can be loaded again."""

    def __init__(self, world: _World) -> None:
        self.world = world
        tag = uuid4().hex[:8]
        self.spec = LayerSpec(
            key=f"reload-{tag}",
            name="Reload",
            source=f"reload-{tag}",
            vintage_year=2026,
            license=LicenseSpec(key=f"reload-{tag}", name="Test", url=None),
        )

    def load(self, *towns: tuple[str, dict[str, Any]]) -> LayerLoadResult:
        # A neighbor keeps the layer from being empty.
        features = [("Neighbor", _square(-70.0, 40.0)), *towns]
        result = load_boundary_layer(
            self.world.session,
            self.spec,
            [
                BoundaryFeature(external_id=name, name=name, unit_type="cdp", geometry=shape)
                for name, shape in features
            ],
        )
        self.world.session.expire_all()
        return result

    def boundary_id(self) -> int:
        found = self.world.session.exec(
            select(BackfieldBoundary.id)
            .join(BackfieldBoundaryLayer, BackfieldBoundaryLayer.id == BackfieldBoundary.layer_id)
            .where(BackfieldBoundaryLayer.key == self.spec.key, BackfieldBoundary.name == "Town")
        ).one()
        return int(found)  # type: ignore[arg-type]

    def link(self, place: SubstrateLocation) -> int:
        """Save ``place`` again with a link to the town, as the agent does. Returns the id."""
        boundary_id = self.boundary_id()
        entry = _entry_for(place, None)
        entry["geocode"]["result"]["boundary_id"] = boundary_id
        self.world.save("areas.cities", entry)
        return boundary_id


def _square(west: float, south: float, size: float = 0.1) -> dict[str, Any]:
    east, north = west + size, south + size
    return {
        "type": "Polygon",
        "coordinates": [
            [[west, south], [east, south], [east, north], [west, north], [west, south]]
        ],
    }


def _town(world: _World, layer: _Layer) -> tuple[SubstrateLocation, StylebookLocationCanonical]:
    layer.load(("Town", _square(-76.5, 39.0)))
    place = world.save(
        "areas.cities",
        {
            "id": "town",
            "location": "Town",
            "type": "city",
            "geocode": {"geocode_type": "boundary_store", "result": {"id": f"town-{uuid4().hex}"}},
        },
    )
    layer.link(place)
    return place, _record_of(world, place)


def test_a_load_with_no_boundary_empties_the_layer_and_its_places(world: _World) -> None:
    """The guide names this call. ``load-tiger`` refuses an empty file.

    The three rows are the place, its record, and its cache row.
    """
    layer = _Layer(world)
    place, record = _town(world, layer)
    result = load_boundary_layer(world.session, layer.spec, [])
    assert (result.deleted, result.places_without_shape) == (2, 3)
    world.session.expire_all()
    for row in (place, record):
        assert (row.boundary_id, row.h3_cell, row.geometry_type) == (None, None, None)
        assert place_shape(world.session, row) is None


def test_every_search_uses_the_new_shape_after_a_reload(world: _World) -> None:
    layer = _Layer(world)
    place, record = _town(world, layer)
    article_id = world.article(place)
    saved_at = place.updated_at

    def found(lng: float, lat: float) -> tuple[bool, bool, bool, bool, bool]:
        box = dict(
            zip(
                ("min_lng", "min_lat", "max_lng", "max_lat"),
                (lng - 0.2, lat - 0.2, lng + 0.2, lat + 0.2),
                strict=True,
            )
        )
        point = {"center_lng": lng, "center_lat": lat, "radius_miles": 5.0}
        ids = {"project_id": world.project_id}
        record_ids = {"stylebook_id": world.stylebook_id}
        articles, records = PublicArticleGeoSearchParams, PublicLocationGeoSearchParams
        by_point, by_box = PublicArticleGeoSearchMode.point, PublicArticleGeoSearchMode.bbox
        session = world.session
        cell = apply_h3_fields(geometry_json=_square(lng, lat))
        rows = _postgres_candidate_rows(session, **ids, params=PublicArticleGeoCellsParams(**box))
        return (
            bool(_postgres_matching_pairs(session, **ids, params=articles(by_point, **point))),
            bool(_postgres_matching_pairs(session, **ids, params=articles(by_box, **box))),
            rows == [(article_id, *cell)],
            _postgres_geo_ids(
                session,
                **record_ids,
                params=records(PublicLocationGeoSearchMode.point, **point),
            )
            == [str(record.id)],
            _postgres_geo_ids(
                session, **record_ids, params=records(PublicLocationGeoSearchMode.bbox, **box)
            )
            == [str(record.id)],
        )

    old, new = (-76.5, 39.0), (-79.0, 39.5)
    assert (found(*old), found(*new)) == ((True,) * 5, (False,) * 5)
    result = layer.load(("Town", _square(*new)))
    # The saved place, its record, and its cache row.
    assert (result.updated, result.map_cells_moved) == (1, 3)
    assert (found(*old), found(*new)) == ((False,) * 5, (True,) * 5)
    assert place.updated_at == saved_at
    assert place_shape(world.session, place) == place_shape(world.session, record)
    # The same file once more changes no row.
    assert layer.load(("Town", _square(*new))).map_cells_moved == 0


@pytest.mark.parametrize("with_copies", [False, True])
def test_a_removed_boundary_leaves_its_places_with_no_shape(
    world: _World, with_copies: bool
) -> None:
    layer = _Layer(world)
    place, record = _town(world, layer)
    article_id = world.article(place)
    if with_copies:
        _put_copies_back(world)
    cell, resolution = place.h3_cell, place.h3_resolution

    def stories_in_the_cell() -> list[int]:
        items = search_public_articles_in_cell(
            world.session,
            project_id=world.project_id,
            params=PublicArticleGeoCellDetailParams(h3_cell=str(cell)),
        )
        return [item.article.id for item in items.items]

    assert resolution is not None and stories_in_the_cell() == [article_id]
    assert _issues(world) == {}
    result = layer.load()
    assert (result.deleted, result.places_without_shape) == (1, 3)
    cached = world.session.exec(
        select(SubstrateLocationCache).where(SubstrateLocationCache.project_id == world.project_id)
    ).one()
    for row in (place, record, cached):
        assert row.boundary_id is None
        assert (row.geometry, row.geometry_json, row.geometry_type) == (None, None, None)
        assert (row.geometry_kind, row.h3_cell, row.h3_resolution) == (None, None, None)
    # The record stays, and the check for missing geography lists it.
    assert record.status == "active"
    assert _issues(world) == {str(record.id): "missing_geometry"}
    assert stories_in_the_cell() == []
    # The place is linked again when a later story names it and the boundary is back.
    layer.load(("Town", _square(-76.5, 39.0)))
    boundary_id = layer.link(place)
    assert world.has_the_outline_of(place, boundary_id)


@pytest.mark.parametrize("step", ["cleanup", "load"])
@pytest.mark.parametrize("redrawn", [False, True])
def test_a_copy_that_lost_its_last_digits_is_still_a_copy(
    world: _World, redrawn: bool, step: str
) -> None:
    """The old worker wrote the copy from GeoJSON, which has 15 digits after the point."""
    session, layer = world.session, _Layer(world)
    west, south = 1.1234567890123457, 1 / 700
    place, record = _town(world, layer)
    layer.load(("Town", _square(west, south)))
    outline = visible_boundary_geometry(
        session, project_id=world.project_id, boundary_id=layer.boundary_id()
    )
    assert outline is not None
    for row in (place, record):  # as the old worker did
        row.geometry_json, row.geometry = outline, geometry_bind_value(session, outline)
    session.flush()
    if redrawn:
        # One point moves by the smallest possible step.
        corner = outline["coordinates"][0][0][2]
        corner[0] = math.nextafter(corner[0], 10)
        for row in (place, record):
            row.geometry = geometry_bind_value(session, outline)
        session.flush()
    raw = session.execute(
        text(
            "SELECT ST_AsEWKB(p.geometry) = ST_AsEWKB(b.geometry) FROM substrate_location p "
            "JOIN backfield_boundary b ON b.id = p.boundary_id WHERE p.id = :id"
        ),
        {"id": place.id},
    ).scalar_one()
    assert raw is False
    ids = {
        "substrate_location": [str(place.id)],
        "stylebook_location_canonical": [str(record.id)],
    }
    if step == "load":
        assert layer.load().places_with_other_shape == (ids if redrawn else {})
    else:
        report = _run(world)
        for table, [row_id] in ids.items():
            assert (row_id in report[table][1]) is redrawn
    session.expire_all()
    for row in (place, record):
        assert (row.geometry is not None) is redrawn
        assert (row.geometry_json is not None) is redrawn


_OTHER, _THIRD = _square(-76.2, 39.0), _square(-76.0, 39.0)
_MARK = {GEOMETRY_EDITORIAL_OVERRIDE_KEY: True}


@pytest.mark.parametrize(
    ("in_json", "in_postgis", "json_after", "postgis_after"),
    [
        (_OTHER, _OTHER, _OTHER, _OTHER),
        # One column is empty or a copy: it gets the shape that the person wrote.
        (_OTHER, None, _OTHER, _OTHER),
        (_OTHER, "copy", _OTHER, _OTHER),
        (None, _OTHER, _OTHER, _OTHER),
        ("copy", _OTHER, _OTHER, _OTHER),
        # Nothing tells which one is right, so nothing is lost.
        (_OTHER, _THIRD, _OTHER, _THIRD),
        # Not a shape that PostGIS can hold. It must not stop the load.
        ({"type": "Nothing"}, "copy", {"type": "Nothing"}, None),
        (["nothing"], None, ["nothing"], None),
    ],
)
def test_a_removed_boundary_leaves_a_shape_that_is_not_its_outline(
    world: _World, in_json: Any, in_postgis: Any, json_after: Any, postgis_after: Any
) -> None:
    layer = _Layer(world)
    place, record = _town(world, layer)
    article_id = world.article(place)
    session, outline = world.session, place_shape(world.session, place)
    place.source_details_json = {**(place.source_details_json or {}), **_MARK}
    details = place.source_details_json
    cached = session.exec(
        select(SubstrateLocationCache).where(SubstrateLocationCache.project_id == world.project_id)
    ).one()
    for row in (place, record, cached):
        shape = outline if in_postgis == "copy" else in_postgis
        row.geometry_json = outline if in_json == "copy" else in_json
        row.geometry = geometry_bind_value(session, shape) if shape else None
    session.flush()

    result = layer.load()
    # The cache row always loses its shape, because no person edits the cache.
    assert (result.deleted, result.places_without_shape) == (1, 1)
    assert result.places_with_other_shape == {
        "substrate_location": [str(place.id)],
        "stylebook_location_canonical": [str(record.id)],
    }
    assert (cached.geometry, cached.geometry_json, cached.h3_cell) == (None, None, None)
    for table, row in (("substrate_location", place), ("stylebook_location_canonical", record)):
        assert (row.boundary_id, row.geometry_json) == (None, json_after)
        stored = session.execute(
            text(f"SELECT ST_AsGeoJSON(geometry, 15) FROM {table} WHERE id = :id"), {"id": row.id}
        ).scalar_one()
        assert (json.loads(stored) if stored else None) == postgis_after
        valid = json_after == _OTHER
        assert (row.geometry_type, row.geometry_kind) == (
            ("Polygon", "boundary") if valid else (None, None)
        )
        cell = apply_h3_fields(geometry_json=_OTHER) if valid else (None, None)
        assert (row.h3_cell, row.h3_resolution) == cell
    # The mark of an editor stays with the shape, and no reason for a missing shape is recorded.
    assert place.source_details_json == details
    if postgis_after == _OTHER:
        found = world.session.execute(
            text(
                "SELECT 1 FROM substrate_location WHERE id = :id AND ST_Intersects(geometry, "
                "ST_SetSRID(ST_MakePoint(-76.15, 39.05), 4326))"
            ),
            {"id": place.id},
        ).all()
        assert found and count_article_geometry(session, article_id=article_id) == 1


def test_an_editors_choice_of_a_linked_outline_ends_with_the_outline(world: _World) -> None:
    layer = _Layer(world)
    place, record = _town(world, layer)
    apply_canonical_geometry_to_substrates(
        world.session,
        canon=record,
        substrate_ids=[int(place.id)],  # type: ignore[arg-type]
        visible_project_ids=[world.project_id],
    )
    world.session.flush()
    assert substrate_has_editorial_geometry_override(place)
    details = dict(place.source_details_json or {})

    # While the outline exists, the editor's choice stays.
    layer.load(("Town", _square(-76.4, 39.0)))
    assert substrate_has_editorial_geometry_override(place)
    layer.load()
    assert place.boundary_id is None
    details.pop(GEOMETRY_EDITORIAL_OVERRIDE_KEY)
    assert place.source_details_json == {
        **details,
        "geocode_disposition": "outline_removed",
    }

    layer.load(("Town", _square(-76.5, 39.0)))
    assert world.has_the_outline_of(place, layer.link(place))


def test_the_type_of_a_shape_stays_when_a_reload_adds_an_island(world: _World) -> None:
    """The store keeps each outline as a MultiPolygon, also one that came as a Polygon."""
    layer = _Layer(world)
    place, record = _town(world, layer)
    town, island = _square(-76.5, 39.0), _square(-76.3, 39.0, 0.001)
    before = place_shape(world.session, place)
    assert before is not None and before["type"] == "MultiPolygon"
    layer.load(
        (
            "Town",
            {"type": "MultiPolygon", "coordinates": [town["coordinates"], island["coordinates"]]},
        )
    )
    after = place_shape(world.session, place)
    assert after is not None and len(after["coordinates"]) == 2
    assert {place.geometry_type, record.geometry_type, after["type"]} == {"MultiPolygon"}


def test_a_place_with_only_geojson_is_found_by_its_cell(world: _World) -> None:
    """PostGIS cannot store each shape, such as a box around the world. The place has a cell."""
    session = world.session
    place = _place(world, "Hall", _point(-76.6, 39.3))
    article_id = world.article(place)
    empty = _place(world, "Empty", _point(-76.6, 39.3))
    world.article(empty)
    for row in (place, empty):
        row.geometry = None
    empty.geometry_json = None
    session.flush()
    assert place.h3_cell is not None and place.h3_cell == empty.h3_cell
    detail = search_public_articles_in_cell(
        session,
        project_id=world.project_id,
        params=PublicArticleGeoCellDetailParams(h3_cell=str(place.h3_cell)),
    )
    assert [item.article.id for item in detail.items] == [article_id]
    batch = search_public_articles_in_cells(
        session,
        project_id=world.project_id,
        params=PublicArticleGeoCellsBatchParams(
            cells=(str(place.h3_cell),), resolution=int(place.h3_resolution or 0)
        ),
    )
    assert batch.total == 1


def test_a_cell_left_by_a_deleted_boundary_is_not_counted(world: _World) -> None:
    """A boundary can also be deleted by hand, and then nothing clears the map cell."""
    world.state_map()
    place = _city(world)
    world.article(place)
    cell = place.h3_cell

    def in_a_batch() -> int:
        return search_public_articles_in_cells(
            world.session,
            project_id=world.project_id,
            params=PublicArticleGeoCellsBatchParams(
                cells=(str(cell),), resolution=int(place.h3_resolution or 0)
            ),
        ).total

    assert in_a_batch() == 1
    world.session.execute(
        text("DELETE FROM backfield_boundary WHERE id = :id"), {"id": place.boundary_id}
    )
    world.session.expire_all()
    assert (place.boundary_id, place.h3_cell) == (None, cell)
    detail = search_public_articles_in_cell(
        world.session,
        project_id=world.project_id,
        params=PublicArticleGeoCellDetailParams(h3_cell=str(cell)),
    )
    assert detail.items == []
    assert in_a_batch() == 0


# --- a load and a save at the same time --------------------------------------

_OLD_TOWN, _NEW_TOWN = _square(-76.5, 39.0), _square(-79.0, 39.5)


class _Shared:
    """A project and a town that are committed, so that two connections can use them."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        with Session(engine) as session:
            organization_id = self.organization_id = _organization(session)
            project = BackfieldProject(
                **project_ownership_fields(session, organization_id),
                organization_id=organization_id,
                name="Shared",
                slug=f"shared-{uuid4().hex[:8]}",
            )
            session.add(project)
            session.flush()
            self.project_id = int(project.id)  # type: ignore[arg-type]
            user = BackfieldUser(email=f"{uuid4().hex}@example.com", password_hash="x")
            session.add(user)
            session.flush()
            self.user_id = int(user.id)  # type: ignore[arg-type]
            world = _World(session, organization_id, self.project_id, int(project.stylebook_id), 0)
            layer = _Layer(world)
            layer.load(("Town", _OLD_TOWN))
            self.spec = layer.spec
            self.run_id = f"shared-{uuid4().hex}"
            for row in (
                AgateGraph(
                    id=self.run_id, name="Shared", spec_json="{}", project_id=self.project_id
                ),
                AgateRun(id=self.run_id, graph_id=self.run_id, status="running"),
            ):
                session.add(row)
                session.flush()
            session.commit()
            self.boundary_id = int(layer.boundary_id())
        self.entry = {
            "id": "town",
            "location": "Town",
            "type": "city",
            "original_text": "Town",
            "geocode": {
                "geocode_type": "boundary_store",
                "result": {"id": f"town-{uuid4().hex}", "boundary_id": self.boundary_id},
            },
        }

    def load(self, session: Session, town: dict[str, Any] | None) -> None:
        shapes = {"Neighbor": _square(-70.0, 40.0)}
        if town is not None:
            shapes["Town"] = town
        features = [
            BoundaryFeature(external_id=name, name=name, unit_type="cdp", geometry=shape)
            for name, shape in shapes.items()
        ]
        load_boundary_layer(session, self.spec, features)

    def persist(
        self,
        session: Session,
        *,
        entry: dict[str, Any] | None = None,
        policy: str = "smart_merge",
    ) -> None:
        persist_from_consolidated(
            session,
            project_id=self.project_id,
            graph_id=self.run_id,
            run_id=self.run_id,
            consolidated={
                "text": "A story about Town.",
                "url": f"https://example.com/{self.project_id}",
                "places": {"areas": {"cities": [entry or self.entry]}},
            },
            db_output_params={"reconciliation_policy": policy},
        )

    def second_layer(self, place_id: int) -> Callable[[Session], None]:
        """Link the place to a boundary of another layer. Returns a load that changes that layer."""
        spec = replace(self.spec, key=f"{self.spec.key}-second")

        def load(session: Session, shape: dict[str, Any]) -> None:
            feature = BoundaryFeature(
                external_id="Second", name="Second", unit_type="cdp", geometry=shape
            )
            load_boundary_layer(session, spec, [feature])

        with Session(self.engine) as session:
            load(session, _OLD_TOWN)
            session.execute(
                text(
                    "UPDATE substrate_location SET boundary_id = (SELECT b.id "
                    "FROM backfield_boundary b JOIN backfield_boundary_layer l "
                    "ON l.id = b.layer_id WHERE l.key = :key) WHERE id = :id"
                ),
                {"key": spec.key, "id": place_id},
            )
            session.commit()
        return lambda session: load(session, _NEW_TOWN)

    def linked_record(self) -> tuple[int, str]:
        """Commit a linked place and its record, both with a copy of the outline."""
        with Session(self.engine) as session:
            self.persist(session)
            place = session.exec(
                select(SubstrateLocation).where(SubstrateLocation.project_id == self.project_id)
            ).one()
            project = session.get(BackfieldProject, self.project_id)
            assert project is not None and project.stylebook_id is not None
            if place.stylebook_location_canonical_id is None:
                materialize_new_canonical_and_link(
                    session, stylebook_id=int(project.stylebook_id), location=place
                )
            session.flush()
            record_id = str(place.stylebook_location_canonical_id)
            for table, json_type, row_id in (
                ("substrate_location", "json", place.id),
                ("stylebook_location_canonical", "jsonb", record_id),
            ):
                session.execute(
                    text(
                        f"UPDATE {table} p SET geometry = b.geometry, "
                        f"geometry_json = ST_AsGeoJSON(b.geometry, 15)::{json_type} "
                        "FROM backfield_boundary b WHERE b.id = p.boundary_id AND p.id = :id"
                    ),
                    {"id": row_id},
                )
            place_id = int(place.id)  # type: ignore[arg-type]
            session.commit()
        return place_id, record_id

    def place(self) -> tuple[Any, ...]:
        with Session(self.engine) as session:
            return tuple(
                session.execute(
                    text(
                        "SELECT boundary_id, h3_cell, h3_resolution, geometry_type, geometry_kind "
                        "FROM substrate_location WHERE project_id = :id"
                    ),
                    {"id": self.project_id},
                ).one()
            )

    def wait_until_blocked(self, thread: Thread, pid: int) -> bool:
        """True when the other connection waits for a lock. False when it finished first."""
        for _ in range(200):
            with self.engine.connect() as connection:
                waiting = connection.execute(
                    text("SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = :pid"),
                    {"pid": pid},
                ).scalar()
            if waiting:
                return True
            if not thread.is_alive():
                return False
            sleep(0.05)
        raise AssertionError("the other connection neither finished nor waited")

    def start(self, work: Callable[[Session], None]) -> tuple[Thread, int, list[BaseException]]:
        """Run ``work`` and commit it on another connection."""
        ready, pids, errors = Event(), [], []

        def run() -> None:
            try:
                with Session(self.engine) as session:
                    pids.append(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
                    ready.set()
                    work(session)
                    session.commit()
            except BaseException as exc:
                errors.append(exc)

        thread = Thread(target=run)
        thread.start()
        assert ready.wait(10)
        return thread, pids[0], errors


@pytest.fixture
def shared() -> Iterator[_Shared]:
    engine = make_test_engine(_DATABASE_URL)
    state = _Shared(engine)
    try:
        yield state
    finally:
        with Session(engine) as session:
            for statement in (
                "DELETE FROM substrate_location_mention_occurrence WHERE location_mention_id IN "
                "(SELECT m.id FROM substrate_location_mention m JOIN substrate_article a "
                "ON a.id = m.article_id WHERE a.project_id = :id)",
                "DELETE FROM substrate_location_mention WHERE article_id IN "
                "(SELECT id FROM substrate_article WHERE project_id = :id)",
                "DELETE FROM substrate_article WHERE project_id = :id",
                "DELETE FROM agate_processed_item WHERE run_id IN (SELECT r.id FROM agate_run r "
                "JOIN agate_graph g ON g.id = r.graph_id WHERE g.project_id = :id)",
                "DELETE FROM agate_run WHERE graph_id IN "
                "(SELECT id FROM agate_graph WHERE project_id = :id)",
                "DELETE FROM agate_graph WHERE project_id = :id",
                "DELETE FROM stylebook_activity WHERE project_id = :id",
                *(
                    f"DELETE FROM {table} WHERE stylebook_id = "
                    "(SELECT stylebook_id FROM backfield_project WHERE id = :id)"
                    for table in (
                        "stylebook_activity",
                        "stylebook_cleanup_action",
                        "stylebook_cleanup_run",
                    )
                ),
            ):
                session.execute(text(statement), {"id": state.project_id})
            delete_test_project_tree(session, state.project_id)
            session.execute(
                text("DELETE FROM backfield_boundary_layer WHERE key LIKE :key || '%'"),
                {"key": state.spec.key},
            )
            session.execute(
                text("DELETE FROM backfield_boundary_license WHERE key = :key"),
                {"key": state.spec.license.key},
            )
            session.execute(
                text("DELETE FROM backfield_user WHERE id = :id"), {"id": state.user_id}
            )
            session.commit()


@pytest.mark.parametrize("removed", [False, True])
def test_a_load_waits_for_a_save_that_has_read_the_outline(shared: _Shared, removed: bool) -> None:
    town = None if removed else _NEW_TOWN
    with Session(shared.engine) as writer:
        shared.persist(writer)
        thread, pid, errors = shared.start(lambda session: shared.load(session, town))
        waited = shared.wait_until_blocked(thread, pid)
        writer.commit()
    thread.join(30)
    assert errors == []
    cell = apply_h3_fields(geometry_json=_NEW_TOWN)
    expected = (shared.boundary_id, *cell, "MultiPolygon", "boundary")
    assert shared.place() == ((None,) * 5 if removed else expected)
    assert waited


def test_a_save_waits_for_a_load_before_it_locks_a_place(shared: _Shared) -> None:
    with Session(shared.engine) as session:
        shared.persist(session)
        session.commit()
    with Session(shared.engine) as loader:
        lock_boundary_loads(loader)
        thread, pid, errors = shared.start(shared.persist)
        assert shared.wait_until_blocked(thread, pid)
        # The waiting save holds no place, so the load can change it. Otherwise: a deadlock.
        loader.execute(
            text("SELECT id FROM substrate_location WHERE project_id = :id FOR UPDATE NOWAIT"),
            {"id": shared.project_id},
        ).one()
        shared.load(loader, _NEW_TOWN)
        loader.commit()
    thread.join(30)
    assert errors == []
    cell = apply_h3_fields(geometry_json=_NEW_TOWN)
    assert shared.place() == (shared.boundary_id, *cell, "MultiPolygon", "boundary")


@pytest.mark.parametrize("operation", ["delete the record", "delete the stylebook"])
def test_a_delete_waits_for_a_load_before_it_locks_a_place(shared: _Shared, operation: str) -> None:
    place_id, record_id = shared.linked_record()

    def work(session: Session) -> None:
        record = session.get(StylebookLocationCanonical, record_id)
        assert record is not None
        if operation == "delete the stylebook":
            _reset_substrate_links_for_stylebook_delete(session, stylebook_id=record.stylebook_id)
            return
        delete_canonical(
            session,
            cleanup_entity_models("locations"),
            record,
            stylebook_id=record.stylebook_id,
            organization_id=shared.organization_id,
        )

    with Session(shared.engine) as loader:
        lock_boundary_loads(loader)
        thread, pid, errors = shared.start(work)
        assert shared.wait_until_blocked(thread, pid)
        loader.execute(
            text("SELECT id FROM substrate_location WHERE id = :id FOR UPDATE NOWAIT"),
            {"id": place_id},
        ).one()
        loader.commit()
    thread.join(30)
    assert errors == []


def test_a_replace_goes_on_when_a_load_removes_the_new_outline(
    shared: _Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The persist commits while it waits for the model. By then the old geography is gone."""
    point = {
        **shared.entry,
        "id": "old",
        "geocode": {
            "geocode_type": "pelias",
            "result": {"id": uuid4().hex, "geometry": _point(-76.4, 39.1)},
        },
    }
    with Session(shared.engine) as session:
        shared.persist(session, entry=point)
        session.commit()
    committed: list[bool] = []

    def model(tasks: Any, **_kwargs: Any) -> list[Any]:
        with Session(shared.engine) as loader:
            loader.execute(text("SET LOCAL lock_timeout = '5s'"))
            shared.load(loader, None)
            loader.commit()
        committed.append(True)
        return [{} for _ in tasks]

    monkeypatch.setattr(handler_module, "run_callables_parallel", model)
    for name, answer in (
        ("plan_requires_llm_canonical_adjudication", True),
        (
            "prepare_location_adjudication",
            LocationAdjudicationPrepared.__new__(LocationAdjudicationPrepared),
        ),
    ):
        monkeypatch.setattr(handler_module, name, lambda *_a, _answer=answer, **_k: _answer)
    monkeypatch.setattr(handler_module, "replace", lambda prepared, **_k: prepared)
    monkeypatch.setattr(
        handler_module, "resolve_location_adjudication_plan", lambda plan, **_k: plan
    )
    monkeypatch.setattr(
        "worker.substrate.adjudication_llm.resolve_adjudication_llm",
        lambda *_a, **_k: ("model", None),
    )
    with Session(shared.engine) as session:
        shared.persist(session, policy="replace")
        session.commit()
        assert committed == [True]
        [place] = session.exec(
            select(SubstrateLocation)
            .join(SubstrateLocationMention)
            .where(
                SubstrateLocation.project_id == shared.project_id,
                SubstrateLocationMention.deleted.is_(False),  # type: ignore[attr-defined]
            )
        ).all()
        assert (place.boundary_id, place_shape(session, place)) == (None, None)


@pytest.mark.parametrize("old", ["point", "outline that a load removed"])
def test_a_replace_keeps_an_old_shape_when_the_new_boundary_was_gone_before_the_save(
    shared: _Shared, old: str
) -> None:
    """The missing boundary explains the new area. It does not explain the loss of the old point."""
    point = {
        **shared.entry,
        "id": "old",
        "location": "Hall",
        "original_text": "Hall",
        "geocode": {
            "geocode_type": "pelias",
            "result": {"id": uuid4().hex, "geometry": _point(-76.4, 39.1)},
        },
    }

    def shapes(session: Session) -> list[dict[str, Any] | None]:
        places = session.exec(
            select(SubstrateLocation)
            .join(SubstrateLocationMention)
            .where(
                SubstrateLocation.project_id == shared.project_id,
                SubstrateLocationMention.deleted.is_(False),  # type: ignore[attr-defined]
            )
        ).all()
        return place_shapes(session, places)

    with Session(shared.engine) as session:
        shared.persist(session, entry=point if old == "point" else None)
        session.commit()
        assert len(shapes(session)) == 1 and shapes(session) != [None]
        # Between the lookup of the agent and the save, a load removes the boundary.
        shared.load(session, None)
        session.commit()
    with Session(shared.engine) as session:
        if old == "point":
            with pytest.raises(DestructiveGeographyReplaceBlocked):
                shared.persist(session, policy="replace")
            session.rollback()
            assert shapes(session) == [_point(-76.4, 39.1)]
        else:
            # The load took the old shape too, so the replace has nothing to lose.
            shared.persist(session, policy="replace")
            session.commit()
            assert shapes(session) == [None]


def test_a_run_does_not_fail_when_a_load_removes_its_outlines(shared: _Shared) -> None:
    """The load comes after the persist and before the check at the end of the run."""

    def coverage(session: Session) -> dict[str, int]:
        found = collect_run_geometry_coverage(session, shared.run_id)
        return {name: count * 30 for name, count in found.items()}  # enough for the check

    with Session(shared.engine) as session:
        shared.persist(session)
        article_id = session.exec(
            select(SubstrateArticle.id).where(SubstrateArticle.project_id == shared.project_id)
        ).one()
        session.add(
            AgateProcessedItem(
                run_id=shared.run_id,
                source_file="story",
                status="succeeded",
                substrate_article_id=article_id,
            )
        )
        session.commit()
        assert coverage(session)["with_geometry"] == 30
        shared.load(session, None)
        session.commit()
        after = coverage(session)
        assert (after["with_geometry"], after["shapeless_by_decision"]) == (0, 30)
        assert coverage_failure_reason(after) is None

        # The next run of the story finds nothing, and that is a failure again.
        failed = {key: value for key, value in shared.entry.items() if key != "geocode"}
        shared.persist(session, entry={**failed, "id": shared.entry["geocode"]["result"]["id"]})
        place = session.exec(
            select(SubstrateLocation).where(SubstrateLocation.project_id == shared.project_id)
        ).all()[-1]
        assert place.source_details_json["geocode_disposition"] is None
        assert "geocode_disposition" not in failed
        last = coverage(session)
        assert (last["with_geometry"], last["shapeless_by_decision"]) == (0, 0)
        assert coverage_failure_reason(last) is not None
        session.rollback()


@pytest.mark.parametrize("removed", [True, False])
def test_a_boundary_that_is_gone_before_the_save_is_not_a_failed_geocoder(
    world: _World, removed: bool
) -> None:
    """A boundary that exists, and that the project cannot see, is another matter."""
    world.state_map()
    bucket, entry = world.geocode("city", "Baltimore, TL", city="Baltimore")
    if not removed:
        hidden = world.layer(
            [("state", "Hidden", "hidden", (-77.0, 39.0, -76.0, 40.0))],
            organization_id=_organization(world.session),
            source=f"{world.source}-other",
        )
    entry["geocode"]["result"]["boundary_id"] = 2_000_000_000 if removed else hidden["hidden"]
    place = world.save(bucket, entry)
    article_id = world.article(place)
    assert (place.boundary_id, place_shape(world.session, place)) == (None, None)
    # The check of the run accepts it. The guard of a replace does not: see the test of a replace
    # that keeps an old shape.
    explained = world.session.scalar(
        select(func.count()).where(SubstrateLocation.id == place.id, shapeless_by_decision())
    )
    assert explained == (1 if removed else 0)
    assert count_article_shapeless_by_decision(world.session, article_id=article_id) == 0
    reason = (place.source_details_json or {})["geocode_disposition"]
    assert (reason == "outline_gone_before_save") is removed


@pytest.mark.parametrize("own", [_NEW_TOWN, None])
def test_a_reader_that_met_a_load_shows_the_shape_of_after_the_load(
    shared: _Shared, own: dict[str, Any] | None
) -> None:
    """The load commits after the reader got the rows and before it asks for the shapes."""
    place_id, record_id = shared.linked_record()
    with Session(shared.engine) as session:
        for model, row_id in (
            (SubstrateLocation, place_id),
            (StylebookLocationCanonical, record_id),
        ):
            row = session.get(model, row_id)
            assert row is not None and row.boundary_id is not None
            row.geometry_json = own
        session.commit()
    with Session(shared.engine) as reader, Session(shared.engine) as loader:
        place = reader.get(SubstrateLocation, place_id)
        record = reader.get(StylebookLocationCanonical, record_id)
        assert place is not None and record is not None
        assert place.geometry_type == record.geometry_type == "MultiPolygon"
        shared.load(loader, None)
        loader.commit()
        assert (place_shape(reader, place), place_shape(reader, record)) == (own, own)
        # The other fields are of the same moment. A record whose type is not the type of its shape
        # gets no new links.
        for row in (place, record):
            assert (row.boundary_id, row.geometry_type) == (None, own and own["type"])


def test_a_bundle_never_has_an_outline_that_the_record_did_not_have(shared: _Shared) -> None:
    """The export has the record in memory. An editor draws a shape, and then a load changes the
    outline that the record had before."""
    _place_id, record_id = shared.linked_record()
    with Session(shared.engine) as reader, Session(shared.engine) as other:
        record = reader.get(StylebookLocationCanonical, record_id)
        assert record is not None and record.boundary_id is not None
        edited = other.get(StylebookLocationCanonical, record_id)
        assert edited is not None
        assign_geojson_geometry(other, edited, _OUTLINE)
        other.commit()
        shared.load(other, _NEW_TOWN)
        other.commit()

        statements: list[str] = []

        def note(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            statements.append(statement)

        connection = reader.connection()
        event.listen(connection, "before_cursor_execute", note)
        [(exported, shape)] = _iter_locations_with_shapes(reader, int(record.stylebook_id))
        event.remove(connection, "before_cursor_execute", note)
        assert (str(exported.id), exported.boundary_id, shape) == (record_id, None, _OUTLINE)
        # One statement for the page, and one that finds no more. Nothing is read in between.
        assert len(statements) == 2
        assert all("stylebook_location_canonical" in statement for statement in statements)


def test_a_bundle_has_each_record_once_and_in_pages(world: _World) -> None:
    layer = _Layer(world)
    _place, record = _town(world, layer)
    expected = {str(record.id): place_shape(world.session, record)}
    for number in range(101):
        other = StylebookLocationCanonical(
            stylebook_id=world.stylebook_id, label=f"Hall {number}", slug=uuid4().hex
        )
        if number:
            assign_geojson_geometry(world.session, other, _point(-76.0, 39.0 + number / 1000))
        world.session.add(other)
        world.session.flush()
        expected[str(other.id)] = other.geometry_json
    found = [
        (str(row.id), shape)
        for row, shape in _iter_locations_with_shapes(world.session, world.stylebook_id)
    ]
    assert len(found) == 102 and dict(found) == expected


def test_a_reader_goes_on_when_the_row_was_deleted_too(shared: _Shared) -> None:
    place_id, _record_id = shared.linked_record()
    with Session(shared.engine) as reader, Session(shared.engine) as other:
        place = reader.get(SubstrateLocation, place_id)
        assert place is not None and place.boundary_id is not None
        shared.load(other, None)
        other.execute(
            text("DELETE FROM substrate_location_mention WHERE location_id = :id"),
            {"id": place_id},
        )
        other.execute(text("DELETE FROM substrate_location WHERE id = :id"), {"id": place_id})
        other.commit()
        assert place_shape(reader, place) is None
        assert place.name  # the reader can still answer


def test_the_counts_of_a_run_and_of_the_guard_see_one_moment(shared: _Shared) -> None:
    with Session(shared.engine) as session:
        shared.persist(session)
        article_id = session.exec(
            select(SubstrateArticle.id).where(SubstrateArticle.project_id == shared.project_id)
        ).one()
        session.add(
            AgateProcessedItem(
                run_id=shared.run_id,
                source_file="story",
                status="succeeded",
                substrate_article_id=article_id,
            )
        )
        session.commit()
        counted: list[str] = []

        def note(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            if "count(" in statement:
                counted.append(statement)

        connection = session.connection()
        event.listen(connection, "before_cursor_execute", note)
        coverage = collect_run_geometry_coverage(session, shared.run_id)
        assert len(counted) == 1
        assert (coverage["mentions"], coverage["with_geometry"]) == (1, 1)
        with pytest.raises(DestructiveGeographyReplaceBlocked):
            assert_geography_retained(session, article_id=article_id, before=3)
        assert len(counted) == 2


def _apply_to_place(session: Session, record_id: str, place_id: int, project_id: int) -> None:
    record = session.get(StylebookLocationCanonical, record_id)
    place = session.get(SubstrateLocation, place_id)
    assert record is not None and place is not None
    apply_canonical_geometry_to_substrates(
        session, canon=record, substrate_ids=[place_id], visible_project_ids=[project_id]
    )


@pytest.mark.parametrize("own_shape", [False, True])
def test_a_save_that_waited_for_a_load_does_not_use_an_old_copy(
    shared: _Shared, own_shape: bool
) -> None:
    """The load removes the boundary while the save has the linked rows, with a copy, in memory.

    With ``own_shape`` the record has the same shape as the outline and no link to it. Without it
    the record has nothing left to apply, and an editor drew the shape of the saved place.
    """
    place_id, record_id = shared.linked_record()
    drawn = _point(-76.4, 39.1)
    with Session(shared.engine) as session:
        record = session.get(StylebookLocationCanonical, record_id)
        place = session.get(SubstrateLocation, place_id)
        assert record is not None and place is not None
        if own_shape:
            assign_geojson_geometry(session, record, place_shape(session, record))
        else:
            assign_geojson_geometry(session, place, drawn)
        session.commit()
    with Session(shared.engine) as loader:
        lock_boundary_loads(loader)
        thread, pid, errors = shared.start(
            lambda session: _apply_to_place(session, record_id, place_id, shared.project_id)
        )
        assert shared.wait_until_blocked(thread, pid)
        shared.load(loader, None)
        loader.commit()
    thread.join(30)
    assert [type(error) for error in errors] == ([] if own_shape else [NoGeographyToApplyError])
    with Session(shared.engine) as session:
        place = session.get(SubstrateLocation, place_id)
        assert place is not None and place.boundary_id is None
        if own_shape:
            # Every shape field is written, also one that had the same value before the load.
            cell = apply_h3_fields(geometry_json=place.geometry_json)
            assert place.geometry_json is not None and place.geometry_type == "MultiPolygon"
            assert (place.h3_cell, place.h3_resolution) == cell
        else:
            assert place.geometry is not None and place.geometry_json == drawn


@pytest.mark.parametrize(
    ("edit", "gone"),
    [
        ("patch", "place"),
        ("patch", "record"),
        ("adopt", "place"),
        ("adopt", "record"),
        ("apply", "place"),
        ("apply", "record"),
        ("create", "place"),
        ("cleanup edit", "record"),
    ],
)
def test_an_edit_of_a_deleted_row_is_not_found(shared: _Shared, edit: str, gone: str) -> None:
    """Another request deletes the row after the edit read it."""
    place_id, record_id = shared.linked_record()
    with Session(shared.engine) as session, Session(shared.engine) as other:
        place = session.get(SubstrateLocation, place_id)
        record = session.get(StylebookLocationCanonical, record_id)
        assert place is not None and record is not None
        project = session.get(BackfieldProject, shared.project_id)
        stylebook = session.get(Stylebook, record.stylebook_id)
        assert project is not None and stylebook is not None
        auth = {
            "type": "session",
            "user": session.get(BackfieldUser, shared.user_id),
            "token_data": {},
            "organization_id": shared.organization_id,
            "org_role": "org_admin",
            "is_admin": True,
        }
        run_id = ""
        if edit == "cleanup edit":
            run = open_run(
                session,
                stylebook_id=record.stylebook_id,
                label=None,
                client_run_ref=None,
                credential_id=None,
                credential_label=None,
            )
            run_id = str(run.id)
            session.commit()
            assert record.boundary_id is not None  # the record is in memory again
        if gone == "place":
            for statement in (
                "DELETE FROM substrate_location_mention_occurrence WHERE location_mention_id IN "
                "(SELECT id FROM substrate_location_mention WHERE location_id = :id)",
                "DELETE FROM substrate_location_mention WHERE location_id = :id",
                "DELETE FROM substrate_location WHERE id = :id",
            ):
                other.execute(text(statement), {"id": place_id})
        else:
            # The place keeps its link in the memory of the edit.
            other.execute(
                text("DELETE FROM stylebook_location_canonical WHERE id = :id"), {"id": record_id}
            )
        other.commit()

        if edit == "cleanup edit":
            item = EditApplyItem(
                item_id="a", canonical_id=record_id, changes={"geometry": _OUTLINE}
            )
            [result] = apply_edit_items(
                session,
                cleanup_entity_models("locations"),
                stylebook_id=stylebook.id,  # type: ignore[arg-type]
                organization_id=shared.organization_id,
                body=EditRequestBody(run_id=run_id, dry_run=False, items=[item]),
                caller=ActionCaller(credential_id=None, credential_label=None),
            ).items
            assert (result.status, result.reason) == ("error", "not_found")
            return
        base = f"/v1/stylebooks/{stylebook.slug}/canonical-locations/{record_id}/geometry"
        in_project = f"?project_slug={project.slug}"
        url, body = {
            "adopt": (f"{base}/adopt-from-substrate", {"substrate_location_id": place_id}),
            "apply": (f"{base}/apply-to-substrates", {"substrate_location_ids": [place_id]}),
            "create": (f"/v1/candidates/{place_id}/accept{in_project}", {"create_new": True}),
            "patch": (
                base if gone == "record" else f"/v1/locations/{place_id}/geometry{in_project}",
                {"geometry_json": _OUTLINE},
            ),
        }[edit]
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_auth] = lambda: auth
        try:
            response = TestClient(app).request(
                "PATCH" if edit == "patch" else "POST", url, json=body
            )
        finally:
            app.dependency_overrides.pop(get_session, None)
            app.dependency_overrides.pop(get_auth, None)
        if edit == "apply" and gone == "place":
            assert response.json()["skipped"] == [{"id": place_id, "reason": "not_found"}]
            assert response.json()["updated_ids"] == []
        else:
            assert response.status_code == 404, response.text


@pytest.mark.parametrize("edit", ["adopt", "apply"])
def test_a_place_of_another_record_is_refused_before_the_record_is_locked(
    shared: _Shared, edit: str
) -> None:
    """Another request holds the record, as a merge into it does, and then wants the place."""
    place_id, record_id = shared.linked_record()
    with Session(shared.engine) as session:
        record = session.get(StylebookLocationCanonical, record_id)
        assert record is not None
        other = create_standalone_canonical(
            session, stylebook_id=int(record.stylebook_id), label="Other"
        )
        other_id = str(other.id)
        session.commit()
    results: list[Any] = []

    def work(session: Session) -> None:
        record = session.get(StylebookLocationCanonical, record_id)
        place = session.get(SubstrateLocation, place_id)
        assert record is not None and place is not None
        assert place.stylebook_location_canonical_id == record_id
        if edit == "adopt":
            with pytest.raises(LookupError):
                adopt_saved_place_geometry(session, canon=record, place=place)
            session.rollback()
            return
        results.append(
            apply_canonical_geometry_to_substrates(
                session,
                canon=record,
                substrate_ids=[place_id],
                visible_project_ids=[shared.project_id],
            )
        )

    with Session(shared.engine) as holder, Session(shared.engine) as mover:
        mover.execute(
            text(
                "UPDATE substrate_location SET stylebook_location_canonical_id = :other "
                "WHERE id = :id"
            ),
            {"other": other_id, "id": place_id},
        )
        holder.execute(
            text("SELECT id FROM stylebook_location_canonical WHERE id = :id FOR NO KEY UPDATE"),
            {"id": record_id},
        )
        thread, pid, errors = shared.start(work)
        assert shared.wait_until_blocked(thread, pid)  # it waits for the place
        mover.commit()
        if edit == "adopt":
            thread.join(10)  # it does not wait for the record
            assert not thread.is_alive()
        else:
            holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
            for _ in range(200):
                with shared.engine.connect() as connection:
                    blockers = connection.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}
                    ).scalar_one()
                if blockers == [holder_pid]:
                    break
                sleep(0.05)
            assert blockers == [holder_pid]
        holder.execute(
            text("SELECT id FROM substrate_location WHERE id = :id FOR UPDATE NOWAIT"),
            {"id": place_id},
        ).one()
        holder.commit()
    thread.join(30)
    assert errors == []
    if edit == "apply":
        assert results[0].updated_ids == ()
        assert [(skip.id, skip.reason) for skip in results[0].skipped] == [(place_id, "not_linked")]


@pytest.mark.parametrize(
    ("edit", "moved"),
    [
        ("apply", "before the query"),
        ("apply", "while the query waits"),
        ("cleanup edit", "while the query waits"),
    ],
)
def test_apply_never_waits_with_a_place_of_another_record(
    shared: _Shared, edit: str, moved: str
) -> None:
    """A merge of the other record can hold the second place and want the first one."""
    first_id, record_id = shared.linked_record()
    with Session(shared.engine) as session:
        first = session.get(SubstrateLocation, first_id)
        record = session.get(StylebookLocationCanonical, record_id)
        assert first is not None and record is not None
        second = SubstrateLocation(
            project_id=shared.project_id,
            name="Second",
            normalized_name="second",
            location_type="city",
            status="resolved",
            stylebook_location_canonical_id=record_id,
            canonical_link_status="linked",
        )
        session.add(second)
        other = create_standalone_canonical(
            session, stylebook_id=int(record.stylebook_id), label="Other"
        )
        session.flush()
        second_id, other_id = int(second.id), str(other.id)  # type: ignore[arg-type]
        stylebook_id = int(record.stylebook_id)
        run = open_run(
            session,
            stylebook_id=stylebook_id,
            label=None,
            client_run_ref=None,
            credential_id=None,
            credential_label=None,
        )
        run_id = str(run.id)
        session.commit()
    assert first_id < second_id
    move = text("UPDATE substrate_location SET stylebook_location_canonical_id = :o WHERE id = :id")
    hold = text("SELECT id FROM substrate_location WHERE id = :id FOR NO KEY UPDATE")
    take = text("SELECT id FROM substrate_location WHERE id = :id FOR UPDATE NOWAIT")
    read, go, results = Event(), Event(), []

    def work(session: Session) -> None:
        record = session.get(StylebookLocationCanonical, record_id)
        rows = [session.get(SubstrateLocation, row_id) for row_id in (first_id, second_id)]
        assert record is not None and None not in rows
        read.set()
        assert go.wait(10)
        if edit == "cleanup edit":
            item = EditApplyItem(
                item_id="a",
                canonical_id=record_id,
                changes={},
                apply_geometry_to_saved_places=True,
            )
            [edited] = apply_edit_items(
                session,
                cleanup_entity_models("locations"),
                stylebook_id=stylebook_id,
                organization_id=shared.organization_id,
                body=EditRequestBody(run_id=run_id, dry_run=False, items=[item]),
                caller=ActionCaller(credential_id=None, credential_label=None),
            ).items
            results.append(edited.status)
            return
        results.append(
            apply_canonical_geometry_to_substrates(
                session,
                canon=record,
                substrate_ids=[second_id, first_id],
                visible_project_ids=[shared.project_id],
            )
        )

    with Session(shared.engine) as mover, Session(shared.engine) as merge:
        thread, pid, errors = shared.start(work)
        assert read.wait(10)
        mover.execute(move, {"o": other_id, "id": first_id})
        if moved == "before the query":
            mover.execute(move, {"o": other_id, "id": second_id})
            mover.commit()
            merge.execute(hold, {"id": second_id})
            go.set()
            thread.join(10)
            assert not thread.is_alive()  # it does not wait for a place of the other record
        else:
            merge.execute(hold, {"id": second_id})
            go.set()
            assert shared.wait_until_blocked(thread, pid)
            mover.commit()
            merge_pid = merge.execute(text("SELECT pg_backend_pid()")).scalar_one()
            for _ in range(200):
                with shared.engine.connect() as connection:
                    blockers = connection.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}
                    ).scalar_one()
                if blockers == [merge_pid]:
                    break
                sleep(0.05)
            assert blockers == [merge_pid]
            merge.execute(take, {"id": first_id}).one()  # the first place is free again
        merge.commit()
    thread.join(30)
    assert errors == []
    [result] = results
    if edit == "cleanup edit":
        assert result == "applied"
        return
    skipped = [(skip.id, skip.reason) for skip in result.skipped]
    if moved == "before the query":
        assert (result.updated_ids, skipped) == (
            (),
            [(second_id, "not_linked"), (first_id, "not_linked")],
        )
    else:
        assert (result.updated_ids, skipped) == ((second_id,), [(first_id, "not_linked")])


def test_apply_reads_a_large_outline_once(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    session = world.session
    place, record = _town(world, _Layer(world))
    others = [_place(world, f"Other {number}", _point(-76.4, 39.1)) for number in range(3)]
    for row in others:
        row.stylebook_location_canonical_id = str(record.id)
    session.flush()
    calls: list[str] = []
    for module, name in (
        (geometry_bind, "geometry_bind_value"),
        (geometry_bind, "apply_h3_fields"),
        (geometry_apply, "apply_h3_fields"),
    ):
        real = getattr(module, name)

        def note(*args: Any, _real: Any = real, _name: str = name, **values: Any) -> Any:
            calls.append(_name)
            return _real(*args, **values)

        monkeypatch.setattr(module, name, note)
    result = apply_canonical_geometry_to_substrates(
        session,
        canon=record,
        substrate_ids=[int(row.id) for row in others],  # type: ignore[arg-type]
        visible_project_ids=[world.project_id],
    )
    assert len(result.updated_ids) == 3
    assert calls == ["apply_h3_fields"]
    for row in others:
        assert (row.boundary_id, row.geometry, row.geometry_json) == (place.boundary_id, None, None)
        assert (row.h3_cell, row.h3_resolution) == (place.h3_cell, place.h3_resolution)
        assert (row.geometry_type, row.geometry_kind) == ("MultiPolygon", "boundary")


_MANY = ("unlink", "link", "delete place", "retire", "delete project", "delete empty record")


@pytest.mark.parametrize("change", _MANY)
def test_a_load_of_two_layers_and_a_change_of_two_rows_take_turns(
    shared: _Shared, change: str
) -> None:
    """The record is linked in the first layer, and its last place is linked in the second."""
    place_id, record_id = shared.linked_record()
    second = shared.second_layer(place_id)
    with Session(shared.engine) as session:
        record = session.get(StylebookLocationCanonical, record_id)
        assert record is not None
        stylebook_id = int(record.stylebook_id)
        other = create_standalone_canonical(session, stylebook_id=stylebook_id, label="Other")
        other_id = str(other.id)
        if change == "delete empty record":
            place = session.get(SubstrateLocation, place_id)
            assert place is not None
            place.stylebook_location_canonical_id = None
        session.commit()

    def work(session: Session) -> None:
        place = session.get(SubstrateLocation, place_id)
        record = session.get(StylebookLocationCanonical, record_id)
        assert place is not None and record is not None
        if change == "unlink":
            unlink_substrate_from_canonical(session, stylebook_id=stylebook_id, location=place)
        elif change == "link":
            link_substrate_to_canonical_atomic(
                session,
                stylebook_id=stylebook_id,
                location=place,
                target_canonical_id=other_id,
            )
        elif change == "delete place":
            dispose_orphan_substrate_without_requeue(session, location=place, provenance="test")
            session.rollback()  # the mentions of the test keep the place
        elif change == "retire":
            retire_canonical(
                session,
                cleanup_entity_models("locations"),
                record,
                stylebook_id=stylebook_id,
                organization_id=shared.organization_id,
                disposition="requeue",
            )
        elif change == "delete project":
            delete_project(session, shared.project_id)
            session.rollback()
        else:
            project = session.get(BackfieldProject, shared.project_id)
            stylebook = session.get(Stylebook, stylebook_id)
            assert project is not None and stylebook is not None
            auth = {
                "type": "session",
                "user": session.get(BackfieldUser, shared.user_id),
                "token_data": {},
                "organization_id": shared.organization_id,
                "org_role": "org_admin",
                "is_admin": True,
            }
            delete_empty_cleanup_canonical_location(stylebook.slug, record_id, session, auth)

    with Session(shared.engine) as loader:
        shared.load(loader, _NEW_TOWN)  # holds the record
        thread, pid, errors = shared.start(work)
        assert shared.wait_until_blocked(thread, pid)
        loader.execute(
            text("SELECT id FROM substrate_location WHERE id = :id FOR UPDATE NOWAIT"),
            {"id": place_id},
        ).one()
        second(loader)  # wants the place
        loader.commit()
    thread.join(30)
    assert errors == []


@pytest.mark.parametrize("captured", [False, True])
def test_two_opposite_merges_take_turns(
    shared: _Shared, monkeypatch: pytest.MonkeyPatch, captured: bool
) -> None:
    """The second one finds that its record is gone, and does not wait for ever."""
    _, record_id = shared.linked_record()
    with Session(shared.engine) as session:
        record = session.get(StylebookLocationCanonical, record_id)
        assert record is not None
        stylebook_id = int(record.stylebook_id)
        other = create_standalone_canonical(session, stylebook_id=stylebook_id, label="Other")
        other_id = str(other.id)
        session.commit()

    def merge(session: Session, source: str, target: str) -> None:
        for record_id in (source, target):  # in memory, from before the other merge
            assert session.get(StylebookLocationCanonical, record_id) is not None
        ids = {
            "stylebook_id": stylebook_id,
            "organization_id": shared.organization_id,
            "source_canonical_id": source,
            "target_canonical_id": target,
        }
        if captured:
            capture_merge_before_state(session, cleanup_entity_models("locations"), **ids)
        merge_location_canonical_into(session, **ids)

    started: list[tuple[Thread, int, list[BaseException]]] = []
    real = merge_module.record_canonical_merged

    def start_the_other(*args: Any, **kwargs: Any) -> Any:
        # The first merge is about to delete its source.
        if not started:
            started.append(shared.start(lambda session: merge(session, record_id, other_id)))
            thread, pid, _ = started[0]
            assert shared.wait_until_blocked(thread, pid)
        return real(*args, **kwargs)

    monkeypatch.setattr(merge_module, "record_canonical_merged", start_the_other)
    with Session(shared.engine) as session:
        merge(session, other_id, record_id)
        session.commit()
    thread, _, errors = started[0]
    thread.join(30)
    assert [str(error) for error in errors] == ["target canonical not in this stylebook"]


def _with_a_late_place(shared: _Shared) -> tuple[int, int, str, str, int, str]:
    """A record with one place, a place with a lower id that is not linked yet, and a cleanup run.

    Returns the ids of the late place, the linked place, the record, another record, the
    Stylebook, and the run.
    """
    late_id, record_id = shared.linked_record()
    with Session(shared.engine) as session:
        late = session.get(SubstrateLocation, late_id)
        record = session.get(StylebookLocationCanonical, record_id)
        assert late is not None and record is not None
        stylebook_id = int(record.stylebook_id)
        late.stylebook_location_canonical_id = None
        early = SubstrateLocation(
            project_id=shared.project_id,
            name="Early",
            normalized_name="early",
            location_type="city",
            status="resolved",
            stylebook_location_canonical_id=record_id,
            canonical_link_status="linked",
        )
        session.add(early)
        target = create_standalone_canonical(session, stylebook_id=stylebook_id, label="Other")
        run = open_run(
            session,
            stylebook_id=stylebook_id,
            label=None,
            client_run_ref=None,
            credential_id=None,
            credential_label=None,
        )
        session.flush()
        early_id, target_id, run_id = int(early.id), str(target.id), str(run.id)  # type: ignore[arg-type]
        session.commit()
    assert late_id < early_id
    return late_id, early_id, record_id, target_id, stylebook_id, run_id


def _link(shared: _Shared, place_id: int, record_id: str) -> None:
    with Session(shared.engine) as session:
        session.execute(
            text(
                "UPDATE substrate_location SET stylebook_location_canonical_id = :record, "
                "canonical_link_status = 'linked' WHERE id = :id"
            ),
            {"record": record_id, "id": place_id},
        )
        session.commit()


@pytest.mark.parametrize("edit", ["apply", "cleanup edit", "adopt"])
def test_an_edit_waits_for_a_merge_of_the_same_record(
    shared: _Shared, monkeypatch: pytest.MonkeyPatch, edit: str
) -> None:
    """The merge wants a place that was linked after it locked the others, out of the id order."""
    late_id, early_id, record_id, target_id, stylebook_id, run_id = _with_a_late_place(shared)
    results: list[Any] = []

    def work(session: Session) -> None:
        record = session.get(StylebookLocationCanonical, record_id)
        late = session.get(SubstrateLocation, late_id)
        assert record is not None and late is not None
        if edit == "cleanup edit":
            item = EditApplyItem(
                item_id="a",
                canonical_id=record_id,
                changes={},
                apply_geometry_to_saved_places=True,
            )
            [result] = apply_edit_items(
                session,
                cleanup_entity_models("locations"),
                stylebook_id=stylebook_id,
                organization_id=shared.organization_id,
                body=EditRequestBody(run_id=run_id, dry_run=False, items=[item]),
                caller=ActionCaller(credential_id=None, credential_label=None),
            ).items
            results.append(result.reason)
            return
        with pytest.raises(LookupError):  # the merge deleted the record
            if edit == "adopt":
                adopt_saved_place_geometry(session, canon=record, place=late)
            else:
                apply_canonical_geometry_to_substrates(
                    session,
                    canon=record,
                    substrate_ids=[early_id, late_id],
                    visible_project_ids=[shared.project_id],
                )
        session.rollback()
        results.append("not_found")

    started: list[tuple[Thread, int, list[BaseException]]] = []
    real = merge_module.lock_for_merge

    def lock_and_link_late(session: Session, **records: Any) -> None:
        real(session, **records)
        _link(shared, late_id, record_id)
        started.append(shared.start(work))
        thread, pid, _ = started[0]
        assert shared.wait_until_blocked(thread, pid)

    monkeypatch.setattr(merge_module, "lock_for_merge", lock_and_link_late)
    with Session(shared.engine) as session:
        merge_location_canonical_into(
            session,
            stylebook_id=stylebook_id,
            organization_id=shared.organization_id,
            source_canonical_id=record_id,
            target_canonical_id=target_id,
        )
        session.commit()
    thread, _, errors = started[0]
    thread.join(30)
    assert (errors, results) == ([], ["not_found"])
    with Session(shared.engine) as session:
        for place_id in (late_id, early_id):
            place = session.get(SubstrateLocation, place_id)
            assert place is not None and place.stylebook_location_canonical_id == target_id


@pytest.mark.parametrize("removal", ["retire", "delete", "delete in a cleanup run"])
def test_an_apply_waits_for_a_removal_of_the_same_record(
    shared: _Shared, monkeypatch: pytest.MonkeyPatch, removal: str
) -> None:
    """A removal locks the places twice, and one can be linked in between."""
    late_id, early_id, record_id, _, stylebook_id, run_id = _with_a_late_place(shared)
    results: list[Any] = []

    def work(session: Session) -> None:
        record = session.get(StylebookLocationCanonical, record_id)
        assert record is not None
        try:
            result = apply_canonical_geometry_to_substrates(
                session,
                canon=record,
                substrate_ids=[early_id, late_id],
                visible_project_ids=[shared.project_id],
            )
            results.append(result.updated_ids)
        except LookupError:
            session.rollback()
            results.append("not found")

    started: list[tuple[Thread, int, list[BaseException]]] = []
    module, name = (
        (removal_ops, "lock_places_for_removal")
        if removal == "delete"
        else (removal_items, "lock_for_removal")
    )
    real = getattr(module, name)

    def lock_and_link_late(*args: Any) -> None:
        real(*args)
        _link(shared, late_id, record_id)
        started.append(shared.start(work))
        thread, pid, _ = started[0]
        assert shared.wait_until_blocked(thread, pid)

    monkeypatch.setattr(module, name, lock_and_link_late)
    ids = {"stylebook_id": stylebook_id, "organization_id": shared.organization_id}
    models = cleanup_entity_models("locations")
    caller = ActionCaller(credential_id=None, credential_label=None)
    fields = {"item_id": "a", "canonical_id": record_id, "mention_disposition": "requeue"}
    with Session(shared.engine) as session:
        if removal == "delete":
            record = session.get(StylebookLocationCanonical, record_id)
            delete_canonical(session, models, record, **ids)
            session.commit()
        else:
            retire = removal == "retire"
            apply_items = apply_retirement_items if retire else apply_deletion_items
            request = RetirementRequestBody if retire else DeletionRequestBody
            body = request.model_validate({"run_id": run_id, "dry_run": False, "items": [fields]})
            [item] = apply_items(
                session, models, **ids, body=body, caller=caller, reindex=None
            ).items
            assert item.status == "applied", item.message
    thread, _, errors = started[0]
    thread.join(30)
    assert (errors, results) == ([], [() if removal == "retire" else "not found"])


def test_a_merge_checks_the_labels_that_the_records_have_after_the_wait(shared: _Shared) -> None:
    _, early_id, record_id, target_id, stylebook_id, _ = _with_a_late_place(shared)
    rename = text("UPDATE stylebook_location_canonical SET label = :label WHERE id = :id")
    with Session(shared.engine) as session:
        session.execute(rename, {"label": "Congressional District 1, IL", "id": target_id})
        session.commit()

    def merge(session: Session) -> None:
        merge_location_canonical_into(
            session,
            stylebook_id=stylebook_id,
            organization_id=shared.organization_id,
            source_canonical_id=record_id,
            target_canonical_id=target_id,
        )

    with Session(shared.engine) as editor:
        editor.execute(
            text("SELECT id FROM substrate_location WHERE id = :id FOR UPDATE"), {"id": early_id}
        )
        thread, pid, errors = shared.start(merge)
        assert shared.wait_until_blocked(thread, pid)
        editor.execute(rename, {"label": "1st Judicial Subcircuit, IL", "id": record_id})
        editor.commit()
    thread.join(30)
    assert len(errors) == 1 and "different kinds of districts" in str(errors[0])
    with Session(shared.engine) as session:
        place = session.get(SubstrateLocation, early_id)
        assert session.get(StylebookLocationCanonical, record_id) is not None
        assert place is not None and place.stylebook_location_canonical_id == record_id


def test_two_records_with_the_same_key_take_one_turn(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record ids can be in another order than the keys that are locked."""
    monkeypatch.setattr(linked_locks, "_turn_key", {"a": 5, "b": -3, "c": 5}.__getitem__)
    locked: list[int] = []

    def note(_c: Any, _cursor: Any, statement: str, parameters: Any, *_rest: Any) -> None:
        if "pg_advisory_xact_lock" in statement:
            locked.append(parameters["key"])

    connection = world.session.connection()
    event.listen(connection, "before_cursor_execute", note)
    linked_locks.take_merge_turn(world.session, ["a", "b", "c"])
    event.remove(connection, "before_cursor_execute", note)
    assert locked == [-3, 5]


def test_a_preview_goes_on_when_a_load_removes_a_boundary(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _legacy(world)
    monkeypatch.setattr("backfield_entities.geo.linked_places.boundary_outlines", lambda *_args: {})
    report = _run(world, apply=False)
    assert not any(_mine(rows, report).values())


def test_a_load_reads_only_the_outlines_that_a_place_uses(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    layer = _Layer(world)
    layer.load(("Town", _square(-76.5, 39.0)), ("Empty", _square(-77.5, 39.0)))
    place = world.save(*world.geocode("city", "Town, TL", city="Town"))
    place.boundary_id, place.geometry, place.geometry_json = layer.boundary_id(), None, None
    world.session.flush()
    reads: list[set[int]] = []

    def spy(session: Session, ids: Any) -> Any:
        reads.append(set(ids))
        return boundary_outlines(session, ids)

    monkeypatch.setattr("backfield_entities.geo.linked_places.boundary_outlines", spy)
    result = layer.load(("Town", _NEW_TOWN), ("Empty", _square(-77.6, 39.0)))
    assert (result.updated, result.map_cells_moved) == (2, 1)
    assert reads == [{layer.boundary_id()}]


_EDITS = (
    "patch place",
    "patch record",
    "apply",
    "apply link",
    "adopt",
    "edit",
    "edit places",
    "merge",
    "create",
)


@pytest.mark.parametrize("edit", _EDITS)
def test_an_edit_that_waited_for_a_link_keeps_the_shape_of_the_editor(
    shared: _Shared, edit: str
) -> None:
    """Another writer links the row after the edit read it without a link, and commits first."""
    place_id, record_id = shared.linked_record()
    # The row that the other writer links. The edit gives it ``_OUTLINE``. But "create" and
    # "apply link" give the new link to another row.
    changes_place = edit in ("patch place", "apply", "edit places", "create")
    other_id, run_id = "", ""
    with Session(shared.engine) as session:
        record = session.get(StylebookLocationCanonical, record_id)
        place = session.get(SubstrateLocation, place_id)
        project = session.get(BackfieldProject, shared.project_id)
        assert record is not None and place is not None and project is not None
        stylebook = session.get(Stylebook, record.stylebook_id)
        assert stylebook is not None
        project_slug, stylebook_slug = project.slug, stylebook.slug
        assign_geojson_geometry(session, place, _OUTLINE if edit == "adopt" else _point(-76, 39))
        assign_geojson_geometry(
            session, record, _OUTLINE if edit in ("apply", "edit places") else _point(-76, 39)
        )
        if edit == "create":
            place.stylebook_location_canonical_id = None
        if edit == "merge":
            other = StylebookLocationCanonical(
                stylebook_id=record.stylebook_id, label="Other", slug=uuid4().hex
            )
            assign_geojson_geometry(session, other, _OUTLINE)
            session.add(other)
            session.flush()
            other_id = str(other.id)
        if edit in ("edit", "edit places"):
            run_id = str(
                open_run(
                    session,
                    stylebook_id=record.stylebook_id,
                    label=None,
                    client_run_ref=None,
                    credential_id=None,
                    credential_label=None,
                ).id
            )
        session.commit()

    def work(session: Session) -> None:
        auth = {
            "type": "session",
            "user": session.get(BackfieldUser, shared.user_id),
            "token_data": {},
            "organization_id": shared.organization_id,
            "org_role": "org_admin",
            "is_admin": True,
        }
        record = session.get(StylebookLocationCanonical, record_id)
        place = session.get(SubstrateLocation, place_id)
        assert record is not None and place is not None
        assert (place.boundary_id, record.boundary_id) == (None, None)
        if edit == "patch place":
            body = PatchGeometryBody(geometry_json=_OUTLINE)
            patch_location_geometry(place_id, body, project_slug, session, auth)
        elif edit == "patch record":
            record_body = PatchCanonicalGeometryBody(geometry_json=_OUTLINE)
            patch_canonical_location_geometry(stylebook_slug, record_id, record_body, session, auth)
        elif edit in ("apply", "apply link"):
            _apply_to_place(session, record_id, place_id, shared.project_id)
        elif edit == "adopt":
            assert adopt_saved_place_geometry(session, canon=record, place=place)
        elif edit in ("edit", "edit places"):
            places = edit == "edit places"
            item = EditApplyItem(
                item_id="a",
                canonical_id=record_id,
                changes={} if places else {"geometry": _OUTLINE},
                apply_geometry_to_saved_places=places,
            )
            [result] = apply_edit_items(
                session,
                cleanup_entity_models("locations"),
                stylebook_id=record.stylebook_id,
                organization_id=shared.organization_id,
                body=EditRequestBody(run_id=run_id, dry_run=False, items=[item]),
                caller=ActionCaller(credential_id=None, credential_label=None),
            ).items
            assert result.status == "applied", result.message
            if places:
                action = session.get(StylebookCleanupAction, result.action_id)
                assert action is not None
                [before] = action.before_state_json["saved_places"]
                assert (before["boundary_id"], before["geometry_json"]) == (
                    shared.boundary_id,
                    None,
                )
        elif edit == "merge":
            merge_location_canonical_into(
                session,
                stylebook_id=record.stylebook_id,
                organization_id=shared.organization_id,
                source_canonical_id=other_id,
                target_canonical_id=record_id,
                geometry_winner="source",
            )
        else:
            materialize_new_canonical_and_link(
                session, stylebook_id=record.stylebook_id, location=place
            )

    table = "substrate_location" if changes_place else "stylebook_location_canonical"
    with Session(shared.engine) as worker:
        worker.execute(
            text(
                f"UPDATE {table} SET boundary_id = :boundary_id, geometry = NULL, "
                "geometry_json = NULL, geometry_type = 'MultiPolygon', geometry_kind = 'boundary' "
                "WHERE id = :id"
            ),
            {"boundary_id": shared.boundary_id, "id": place_id if changes_place else record_id},
        )
        thread, pid, errors = shared.start(work)
        waited = shared.wait_until_blocked(thread, pid)
        worker.commit()
    thread.join(30)
    assert errors == [] and waited
    with Session(shared.engine) as session:
        place = session.get(SubstrateLocation, place_id)
        assert place is not None
        if edit == "create":
            made = session.get(StylebookLocationCanonical, place.stylebook_location_canonical_id)
            assert made is not None
            assert (made.boundary_id, made.geometry_json) == (shared.boundary_id, None)
            return
        if edit == "apply link":
            assert (place.boundary_id, place.geometry_json) == (shared.boundary_id, None)
            return
        row = place if changes_place else session.get(StylebookLocationCanonical, record_id)
        assert row is not None
        assert (row.boundary_id, row.geometry_json) == (None, _OUTLINE)
        assert row.geometry_type == "Polygon" and row.geometry is not None


@pytest.mark.parametrize("operation", ["merge", "decision", "edit", "retire", "delete"])
def test_a_record_of_the_state_before_a_cleanup_waits_for_a_load(
    shared: _Shared, operation: str
) -> None:
    place_id, record_id = shared.linked_record()
    rows: list[dict[str, Any]] = []
    if operation in ("edit", "retire", "delete"):
        with Session(shared.engine) as session:
            record = session.get(StylebookLocationCanonical, record_id)
            assert record is not None
            if operation == "edit":
                # The record has another shape and no link, so only the place depends on the load.
                assign_geojson_geometry(session, record, _OUTLINE)
            run = open_run(
                session,
                stylebook_id=record.stylebook_id,
                label=None,
                client_run_ref=None,
                credential_id=None,
                credential_label=None,
            )
            run_id = str(run.id)
            session.commit()

    def capture(session: Session) -> None:
        models = cleanup_entity_models("locations")
        if operation == "decision":
            candidate = session.get(SubstrateLocation, place_id)
            item = DecisionApplyItem(item_id="a", candidate_id=place_id, action="defer")
            rows.append(_before_state(session, models, item=item, candidate=candidate).candidate)
            return
        record = session.get(StylebookLocationCanonical, record_id)
        assert record is not None
        if operation == "edit":
            [result] = apply_edit_items(
                session,
                models,
                stylebook_id=record.stylebook_id,
                organization_id=shared.organization_id,
                body=EditRequestBody(
                    run_id=run_id,
                    dry_run=False,
                    items=[
                        EditApplyItem(
                            item_id="a",
                            canonical_id=record_id,
                            changes={},
                            apply_geometry_to_saved_places=True,
                        )
                    ],
                ),
                caller=ActionCaller(credential_id=None, credential_label=None),
            ).items
            assert result.status == "applied", result.message
            action = session.get(StylebookCleanupAction, result.action_id)
            assert action is not None
            [saved_place] = action.before_state_json["saved_places"]
            rows.append(saved_place)
            return
        if operation in ("retire", "delete"):
            retire = operation == "retire"
            body = {
                "run_id": run_id,
                "dry_run": False,
                "items": [
                    {
                        "item_id": "a",
                        "canonical_id": record_id,
                        "mention_disposition": "requeue",
                        **({"action": "retire"} if retire else {}),
                    }
                ],
            }
            apply_items = apply_retirement_items if retire else apply_deletion_items
            request = RetirementRequestBody if retire else DeletionRequestBody
            [removed] = apply_items(
                session,
                models,
                stylebook_id=record.stylebook_id,
                organization_id=shared.organization_id,
                body=request.model_validate(body),
                caller=ActionCaller(credential_id=None, credential_label=None),
                reindex=None,
            ).items
            assert removed.status == "applied", removed.message
            action = session.get(StylebookCleanupAction, removed.action_id)
            assert action is not None
            rows.append(action.before_state_json["canonical"]["canonical"])
            return
        other = StylebookLocationCanonical(
            stylebook_id=record.stylebook_id, label="Other", slug=uuid4().hex
        )
        session.add(other)
        session.flush()
        state = capture_merge_before_state(
            session,
            models,
            stylebook_id=record.stylebook_id,
            organization_id=shared.organization_id,
            source_canonical_id=record_id,
            target_canonical_id=str(other.id),
        )
        rows.append(state.source.canonical)

    with Session(shared.engine) as loader:
        lock_boundary_loads(loader)
        thread, pid, errors = shared.start(capture)
        assert shared.wait_until_blocked(thread, pid)
        shared.load(loader, None)
        loader.commit()
    thread.join(30)
    assert errors == []
    [row] = rows
    assert (row["boundary_id"], row["geometry_json"], row["h3_cell"]) == (None, None, None)


# --- the Stylebook -----------------------------------------------------------


def _issues(world: _World) -> dict[str, str]:
    rows, total = list_location_geography_issues(
        world.session,
        stylebook_id=world.stylebook_id,
        organization_id=world.organization_id,
        limit=50,
        offset=0,
    )
    assert total == len(rows)
    return {row.id: row.issue for row in rows}


def test_a_linked_city_makes_a_record_without_a_review(world: _World) -> None:
    ids = world.state_map()

    def create(place: SubstrateLocation) -> StylebookLocationCanonical | None:
        apply_canonical_persist_plan(
            world.session,
            stylebook_id=world.stylebook_id,
            location=place,
            plan=CanonicalPersistPlan(decision=CanonicalPersistDecision.MATERIALIZE_NEW),
            places_bucket="areas.cities",
            auto_apply_canonicalization=True,
        )
        record_id = place.stylebook_location_canonical_id
        return world.session.get(StylebookLocationCanonical, record_id) if record_id else None

    city = _city(world)
    assert city.status == "resolved"
    record = create(city)
    assert record is not None
    world.session.refresh(record)
    assert record.boundary_id == ids["place:Baltimore city"]
    assert (record.geometry, record.geometry_json) == (None, None)
    assert (record.geometry_type, record.geometry_kind) == ("MultiPolygon", "boundary")
    assert (record.h3_cell, record.h3_resolution) == (city.h3_cell, city.h3_resolution)
    # A place with no shape still waits for an editor.
    assert create(world.save(*world.geocode("region_state", "Eastern Shore, TL"))) is None


def test_the_geography_check_reads_the_outline(world: _World) -> None:
    world.state_map()
    record = _record_of(world, _city(world))
    near = _place(world, "Near", _point(-76.45, 39.05), "city")
    far = _place(world, "Far", _point(-100.0, 39.0), "city")
    for place in (near, far):
        place.stylebook_location_canonical_id = str(record.id)
        place.canonical_link_status = "linked"
    world.session.flush()
    assert _issues(world) == {str(record.id): "distant_linked_places"}
    far.stylebook_location_canonical_id = None
    far.canonical_link_status = "pending"
    world.session.flush()
    assert _issues(world) == {}
    # The other way: the saved place is the linked one, and the record is a point.
    remote = StylebookLocationCanonical(
        stylebook_id=world.stylebook_id, label="Remote", slug=uuid4().hex
    )
    assign_geojson_geometry(world.session, remote, _point(-100.0, 39.0))
    world.session.add(remote)
    world.session.flush()
    town = _city(world, "Bel Air")
    town.stylebook_location_canonical_id = str(remote.id)
    town.canonical_link_status = "linked"
    world.session.flush()
    assert _issues(world) == {str(remote.id): "distant_linked_places"}


def test_the_scores_of_a_linked_address_do_not_use_its_outline(world: _World) -> None:
    """The scores and the gates read only points, and an outline is always a MultiPolygon."""
    layer = _Layer(world)
    place, record = _town(world, layer)
    place.location_type = "address"
    point = _point(-76.5, 39.0)  # a corner of the town
    hall = StylebookLocationCanonical(
        stylebook_id=world.stylebook_id, label="Hall", slug=uuid4().hex, location_type="address"
    )
    assign_geojson_geometry(world.session, hall, point)
    world.session.add(hall)
    world.session.flush()
    recall = [(str(record.id), None), (str(hall.id), None)]

    def ranked() -> Any:
        return rank_scored_canonical_recall_matches(world.session, location=place, recall=recall)

    without = ranked()
    assert len(without) == 2 and place.geometry_json is None
    _put_copies_back(world)
    assert place.geometry_json is not None
    assert ranked() == without
    # Nor another shape next to the link. The same point without the link raises the score.
    place.geometry_json = point
    assert ranked() == without
    place.boundary_id = None
    assert ranked() != without


@pytest.mark.parametrize("has_point", [True, False])
def test_the_scores_read_only_the_outlines_that_can_change_them(
    world: _World, monkeypatch: pytest.MonkeyPatch, has_point: bool
) -> None:
    from backfield_entities.entities.location import policy

    layer = _Layer(world)
    place, town = _town(world, layer)
    area = StylebookLocationCanonical(
        stylebook_id=world.stylebook_id,
        label="Area",
        slug=uuid4().hex,
        location_type="neighborhood",
    )
    area.boundary_id = layer.boundary_id()
    world.session.add(area)
    address = _place(world, "1 Main St", _point(-76.2, 39.3), "address")
    if not has_point:
        address.geometry = address.geometry_json = None
    world.session.flush()
    recall = [(str(town.id), None), (str(area.id), None)]

    def ranked() -> Any:
        return rank_scored_canonical_recall_matches(world.session, location=address, recall=recall)

    read: list[str] = []

    def spy(session: Session, rows: Any) -> Any:
        read.extend(str(row.id) for row in rows)
        return place_shapes(session, rows)

    monkeypatch.setattr(policy, "place_shapes", spy)
    scores = ranked()
    assert read == ([str(area.id)] if has_point else [])
    # The gate itself still gets the outline.
    seen: list[Any] = []
    gate = policy._address_neighborhood_geometry_demotes_recall
    monkeypatch.setattr(
        policy,
        "_address_neighborhood_geometry_demotes_recall",
        lambda *args: seen.append(args[2].geometry_json) or gate(*args),
    )
    assert ranked() == scores and len(scores) == 2
    assert (place_shape(world.session, area) in seen) is has_point


def test_a_venue_far_from_its_linked_city_waits_for_review(world: _World) -> None:
    world.state_map()
    state = {"name": "Testland", "abbr": "MD"}
    comps = {"city": "Baltimore", "state": state, "country": _US}
    entry = world.geocode("city", "Baltimore, TL", city="Baltimore")[1]
    world.save("areas.cities", {**entry, "location": "Baltimore, MD, US"})

    def code(lng: float) -> str | None:
        venue = _place(world, f"Venue {lng}", _point(lng, 39.05))
        plan = _substrate_preflight_strict_gates(
            world.session, location=venue, entry={"components": comps}
        )
        return None if plan is None else plan.resolution_reasons[0]["code"]

    assert code(-76.45) is None
    assert code(-90.0) == "geocode_distance_anomaly"


def test_a_linked_place_is_checked_for_its_size(world: _World) -> None:
    ids = world.state_map()
    entry = {
        "id": "x",
        "location": "Canton",
        "type": "neighborhood",
        "geocode": {
            "geocode_type": "boundary_store",
            "result": {"id": "canton", "boundary_id": ids["state"]},
        },
    }
    plan = _substrate_preflight_strict_gates(
        world.session, location=world.save("areas.neighborhoods", entry), entry={}
    )
    assert plan is not None
    assert plan.resolution_reasons[0]["code"] == "geocode_bbox_scale_mismatch"


def test_an_address_outside_a_linked_neighborhood_does_not_match_it(world: _World) -> None:
    world.state_map()
    record = _record_of(world, _city(world))
    record.location_type = "neighborhood"
    record.label = "12 Main St, Baltimore, TL"
    world.session.flush()

    def score(lng: float) -> float:
        address = _place(world, f"12 Main St, Baltimore, TL {lng}", _point(lng, 39.05), "address")
        address.name = "12 Main St, Baltimore, TL"
        ranked = rank_scored_canonical_recall_matches(
            world.session, location=address, recall=[(str(record.id), 0.9)], entry={}
        )
        return ranked[0][2]

    from backfield_entities.entities.location import policy

    seen: list[bool] = []
    original = policy._address_neighborhood_geometry_demotes_recall

    def spy(*args: Any) -> bool:
        seen.append(original(*args))
        return seen[-1]

    policy._address_neighborhood_geometry_demotes_recall = spy
    try:
        score(-76.45)
        score(-76.8)
    finally:
        policy._address_neighborhood_geometry_demotes_recall = original
    assert seen == [False, True]


def test_a_cleanup_edit_sees_the_outline_of_a_linked_record(world: _World) -> None:
    world.state_map()
    place = _city(world)
    record = _record_of(world, place)
    outline = place_shape(world.session, record)
    organization = {"organization_id": world.organization_id, "locked_ids": [place.id]}
    # The saved place has the same link, so there is nothing to copy.
    assert _saved_places_to_update(world.session, record, **organization) == []
    assert not _set_geometry(world.session, record, outline)
    assert record.boundary_id == place.boundary_id

    other = _city(world, "Bel Air")
    other.stylebook_location_canonical_id = str(record.id)
    world.session.flush()
    # A place that is not locked yet is left out. A lock on it now could deadlock.
    assert _saved_places_to_update(world.session, record, **organization) == []
    organization["locked_ids"] = [place.id, other.id]
    updates = _saved_places_to_update(world.session, record, **organization)
    assert [row.id for row in updates] == [other.id]

    run = open_run(
        world.session,
        stylebook_id=world.stylebook_id,
        label=None,
        client_run_ref=None,
        credential_id=None,
        credential_label=None,
    )
    world.session.commit()  # An edit that changes nothing rolls back to here.

    def edit(**item: Any) -> EditApplyResult:
        body = EditRequestBody(
            run_id=str(run.id),
            dry_run=False,
            items=[EditApplyItem(item_id=uuid4().hex, canonical_id=str(record.id), **item)],
        )
        [result] = apply_edit_items(
            world.session,
            cleanup_entity_models("locations"),
            stylebook_id=world.stylebook_id,
            organization_id=world.organization_id,
            body=body,
            caller=ActionCaller(credential_id=None, credential_label=None),
        ).items
        return result

    assert edit(changes={"geometry": outline}).status == "noop"
    copied = edit(changes={}, apply_geometry_to_saved_places=True)
    assert copied.status == "applied", copied.message
    assert record.boundary_id is not None
    assert world.has_the_outline_of(other, record.boundary_id)
    # The answer has the outline from before the edit, and the row has no shape after it.
    cleared = edit(changes={"geometry": None})
    assert cleared.status == "applied" and cleared.summary is not None
    assert (cleared.summary.before, cleared.summary.after) == (
        {"geometry": outline},
        {"geometry": None},
    )
    assert (record.boundary_id, place_shape(world.session, record)) == (None, None)


def test_a_merge_of_linked_records_keeps_or_moves_the_outline(world: _World) -> None:
    world.state_map()
    session = world.session
    city, town = _record_of(world, _city(world)), _record_of(world, _city(world, "Bel Air"))
    city_id, town_id = city.boundary_id, town.boundary_id
    # A linked survivor is not empty, so it keeps its outline and reports the other one.
    unused = _merge_geography(session, source=town, target=city, geometry_winner="target")
    assert (city.boundary_id, unused) == (city_id, place_shape(session, town))
    _merge_geography(session, source=town, target=city, geometry_winner="source")
    assert city.boundary_id == town_id
    # A survivor with no shape takes the link.
    empty = StylebookLocationCanonical(
        stylebook_id=world.stylebook_id, label="Empty", slug=uuid4().hex
    )
    session.add(empty)
    assert _merge_geography(session, source=town, target=empty, geometry_winner="target") is None
    assert (empty.boundary_id, empty.geometry_json) == (town_id, None)


def test_a_bundle_has_the_outline(world: _World, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from backfield_entities.catalog import full_bundle

    world.state_map()
    record = _record_of(world, _city(world))
    rows: list[dict[str, Any]] = []
    original = full_bundle._write_jsonl_shards

    def spy(work: Any, name: str, items: Iterator[dict[str, Any]], **kwargs: Any) -> Any:
        items = list(items)
        if name == "canonicals/locations":
            rows.extend(items)
        return original(work, name, iter(items), **kwargs)

    monkeypatch.setattr(full_bundle, "_write_jsonl_shards", spy)
    full_bundle.export_stylebook_bundle(
        world.session,
        organization_id=world.organization_id,
        stylebook_id=world.stylebook_id,
        zip_path=tmp_path / "bundle.zip",
    )
    outline = place_shape(world.session, record)
    assert outline is not None
    assert rows == [location_canonical_to_export_dict(record, geometry_json=outline)]
    assert rows[0]["geometry_json"] == outline


# --- the editors -------------------------------------------------------------


@pytest.fixture
def client(world: _World) -> Iterator[TestClient]:
    user = BackfieldUser(email=f"{uuid4().hex}@example.com", password_hash="x")
    world.session.add(user)
    world.session.flush()
    app.dependency_overrides[get_session] = lambda: world.session
    app.dependency_overrides[get_auth] = lambda: {
        "type": "session",
        "user": user,
        "token_data": {},
        "organization_id": world.organization_id,
        "org_role": "org_admin",
        "is_admin": True,
    }
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_session, None)
        app.dependency_overrides.pop(get_auth, None)


def test_the_editor_maps_get_the_outline(world: _World, client: TestClient) -> None:
    world.state_map()
    place = _city(world)
    record = _record_of(world, place)
    article_id = world.article(place)
    outline = place_shape(world.session, place)
    project = world.session.get(BackfieldProject, world.project_id)
    stylebook = world.session.get(Stylebook, world.stylebook_id)
    assert outline is not None and project is not None and stylebook is not None
    records = f"/v1/stylebooks/{stylebook.slug}/canonical-locations"
    places, in_project = "/v1/locations", f"?project_slug={project.slug}"

    def get(url: str) -> dict[str, Any]:
        response = client.get(url)
        assert response.status_code == 200, response.text
        return response.json()

    assert get(f"{records}/{record.id}")["geometry_json"] == outline
    assert [r["geometry_json"] for r in get(records)["canonicals"]] == [outline]
    assert get(f"{places}/{place.id}{in_project}")["geometry_json"] == outline
    assert [r["geometry_json"] for r in get(f"{places}{in_project}")["locations"]] == [outline]
    for url in (f"{records}/{record.id}/mentions", f"{places}/{place.id}/mentions{in_project}"):
        [mention] = get(url)["mentions"]
        assert (mention["geometry_json"], mention["has_geometry"]) == (outline, True)

    # The review of a story, for a place that the model found and for one that a person added.
    found = {"anchor": "a", "location": {"location": place.name, "type": "city"}}
    for merged in ([found], []):
        [row] = enrich_merged_locations_for_review(
            world.session,
            project_id=world.project_id,
            run_id="run",
            article_id=article_id,
            merged_locations=merged,
        )
        assert row["persisted_location_id"] == place.id
        assert row["location"]["geocode"]["result"]["geometry"] == outline
        link = row["stylebook_link"]
        assert (link["geometry"], link["has_geometry"]) == (outline, True)
        assert link["geometry_differs"] is False


def test_the_review_shows_no_shape_that_the_saved_place_has_lost(world: _World) -> None:
    layer = _Layer(world)
    place, _record = _town(world, layer)
    article_id = world.article(place)
    result = {"id": "x", "formatted_address": "Town", "geometry": _BOX}
    row = {
        "anchor": "a",
        "location": {
            "location": place.name,
            "type": "city",
            "geocode": {"geocode_type": "pelias", "result": result},
        },
    }
    unsaved = {"anchor": "b", "location": {**row["location"], "location": "Not saved"}}
    given = deepcopy([row, unsaved])

    def review() -> list[Any]:
        merged = enrich_merged_locations_for_review(
            world.session,
            project_id=world.project_id,
            run_id="run",
            article_id=article_id,
            merged_locations=[row, unsaved],
        )
        assert [item.get("persisted_location_id") for item in merged] == [place.id, None]
        return [item["location"]["geocode"]["result"].get("geometry") for item in merged]

    assert review() == [place_shape(world.session, place), _BOX]
    layer.load()  # the boundary goes away
    assert place_shape(world.session, place) is None
    assert review() == [None, _BOX]
    # The review reads a shape at the top of the place before the one of the geocoder.
    for saved in (_OTHER, None):
        noted = _apply_persisted_geometry_to_place({**row["location"], "geometry": _BOX}, saved)
        assert "geometry" not in noted
        assert noted["geocode"]["result"].get("geometry") == saved
    shown = _apply_persisted_geometry_to_place(row["location"], None)
    assert "geometry" not in shown["geocode"]["result"]
    assert [row, unsaved] == given


@pytest.mark.parametrize("has_saved_places", [False, True])
def test_the_review_shows_the_outline_of_a_place_that_is_not_saved(
    world: _World, has_saved_places: bool
) -> None:
    """The output of a run names the boundary and has no outline."""
    ids = world.state_map()
    town, state = ids["place:Baltimore city"], ids["state"]
    hidden = world.layer(
        [("state", "Hidden", "hidden", (-77.0, 39.0, -76.0, 40.0))],
        organization_id=_organization(world.session),
        source=f"{world.source}-other",
    )["hidden"]
    article_id = world.article(_place(world, "Hall", _point(-76.6, 39.3)))

    def row(name: str, **result: Any) -> dict[str, Any]:
        geocode = {"geocode_type": "boundary_store", "result": {"id": name, **result}}
        return {"anchor": name, "location": {"location": name, "type": "city", "geocode": geocode}}

    # An overlay of an API client can clear the shape at the top of the place.
    overlay = {"version": 1, "locations": {"by_anchor": {"town": {"geometry": None}}}}
    validate_processed_item_overlay_geometry(overlay)
    place = {"id": "town", **row("Town", boundary_id=town)["location"]}
    output = {"geocode_agent": {"places": {"areas": {"cities": [place]}}}}
    [cleared], _stale = build_merged_locations_lane(output=output, overlay=overlay)
    assert cleared["location"]["geometry"] is None
    rows = [
        row("Town", boundary_id=town),
        row("Town again", boundary_id=town),
        row("State", boundary_id=state),
        row("Not visible", boundary_id=hidden),
        row("Gone", boundary_id=2_000_000_000),
        row("Deleted by the editor", boundary_id=town, geometry=None),
        cleared,
        row("Drawn", boundary_id=town, geometry=_BOX),
        row("No link"),
        {"anchor": "No place"},
    ]
    given = deepcopy(rows)
    read: list[str] = []

    def note(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if "ST_AsGeoJSON" in statement:
            read.append(statement)

    connection = world.session.connection()
    event.listen(connection, "before_cursor_execute", note)
    merged = enrich_merged_locations_for_review(
        world.session,
        project_id=world.project_id,
        run_id="run",
        article_id=article_id if has_saved_places else None,
        merged_locations=rows,
    )
    event.remove(connection, "before_cursor_execute", note)
    assert (rows, len(read)) == (given, 1)
    shown = {
        item["anchor"]: item["location"]["geocode"]["result"].get("geometry")
        for item in merged
        if item["anchor"] in {row["anchor"] for row in rows[:-1]}
    }
    outlines = boundary_outlines(world.session, [town, state])
    assert shown == {
        "Town": outlines[town],
        "Town again": outlines[town],
        "State": outlines[state],
        "Not visible": None,
        "Gone": None,
        "Deleted by the editor": None,
        cleared["anchor"]: None,
        "Drawn": _BOX,
        "No link": None,
    }


@pytest.mark.parametrize(
    ("place_link", "record_link", "differs"),
    [("town", "town", False), ("town", None, True), (None, None, True)],
)
def test_the_same_link_is_the_same_geography(
    world: _World, place_link: str | None, record_link: str | None, differs: bool
) -> None:
    """A load can change the outline between the read of the place and the read of the record."""
    layer = _Layer(world)
    place, record = _town(world, layer)
    place.boundary_id = layer.boundary_id() if place_link else None
    record.boundary_id = layer.boundary_id() if record_link else None
    out: dict[str, Any] = {}
    _attach_location_identity(
        out,
        location=place,
        canons={str(record.id): record},
        stylebook_slugs={},
        saved_geom=_OLD_TOWN,
        canon_geoms={str(record.id): _NEW_TOWN},
    )
    assert out["stylebook_link"]["geometry_differs"] is differs


@pytest.mark.parametrize("redrawn", [False, True])
def test_only_a_redrawn_outline_is_stored_on_the_row(
    world: _World,
    client: TestClient,
    redrawn: bool,
) -> None:
    world.state_map()
    place = _city(world)
    record = _record_of(world, place)
    boundary_id = place.boundary_id
    project = world.session.get(BackfieldProject, world.project_id)
    stylebook = world.session.get(Stylebook, world.stylebook_id)
    assert project is not None and stylebook is not None
    body = {"geometry_json": _OUTLINE if redrawn else place_shape(world.session, place)}
    for url in (
        f"/v1/locations/{place.id}/geometry?project_slug={project.slug}",
        f"/v1/stylebooks/{stylebook.slug}/canonical-locations/{record.id}/geometry",
    ):
        response = client.patch(url, json=body)
        assert response.status_code == 200, response.text
    for row in (place, record):
        world.session.refresh(row)
        assert row.geometry_json == (_OUTLINE if redrawn else None)
        assert row.boundary_id == (None if redrawn else boundary_id)


_POINT_WKT = "POINT(-76.2 39.3)"
_OTHER_COLUMNS = {
    "both": {"geometry_json": _point(-76.2, 39.3), "geometry": _POINT_WKT},
    "json only": {"geometry_json": _point(-76.2, 39.3), "geometry": None},
    "postgis only": {"geometry_json": None, "geometry": _POINT_WKT},
}


def _give_another_shape(session: Session, rows: Sequence[Any], columns: str) -> None:
    """A person wrote a point with SQL, next to the link."""
    values = _OTHER_COLUMNS[columns]
    for row in rows:
        wkt = values["geometry"]
        row.geometry = func.ST_GeomFromText(wkt, 4326) if wkt else None
        row.geometry_json = values["geometry_json"]
    session.flush()


@pytest.mark.parametrize("columns", _OTHER_COLUMNS)
@pytest.mark.parametrize(
    "step", ["patch place", "patch record", "edit record", "reload", "story", "cleanup", "kinds"]
)
def test_another_shape_stays_unless_a_writer_replaces_the_geography(
    world: _World, client: TestClient, columns: str, step: str
) -> None:
    """The state that ``remove-copies`` reports. A loss would be for good, and nobody would see it.

    A new link, "Apply", "Adopt", and a merge replace the geography on purpose.
    """
    session, layer = world.session, _Layer(world)
    place, record = _town(world, layer)
    boundary_id = place.boundary_id
    _give_another_shape(session, (place, record), columns)
    project = session.get(BackfieldProject, world.project_id)
    stylebook = session.get(Stylebook, world.stylebook_id)
    assert project is not None and stylebook is not None
    outline = place_shape(session, place)
    if step == "patch place":
        url = f"/v1/locations/{place.id}/geometry?project_slug={project.slug}"
        assert client.patch(url, json={"geometry_json": outline}).status_code == 200
    elif step == "patch record":
        url = f"/v1/stylebooks/{stylebook.slug}/canonical-locations/{record.id}/geometry"
        body = {"geometry_json": outline, "geometry_kind": "caller_box"}
        assert client.patch(url, json=body).status_code == 200
    elif step == "edit record":
        assert (
            _set_geometry(session, record, {**outline, "bbox": [-76.5, 39, -76.4, 39.1]}) is False
        )
    elif step == "reload":
        layer.load(("Town", _square(-76.4, 39.0)))
    elif step == "story":
        entry = _entry_for(place, None)
        entry["geocode_disposition"] = "abstained_no_boundary"
        world.save("areas.cities", entry)
    elif step == "cleanup":
        _run(world)
        refresh_all_map_cells(session, apply=True)
    else:
        place.geometry_kind = record.geometry_kind = None
        session.flush()
        backfill_geometry_kind(session, BackfillScope(stylebook_id=world.stylebook_id))
    session.expire_all()
    expected = _OTHER_COLUMNS[columns]
    cell = apply_h3_fields(geometry_json=place_shape(session, place))
    for row in (place, record):
        assert (row.boundary_id, row.geometry_json) == (boundary_id, expected["geometry_json"])
        assert _postgis(session, row) == (_point(-76.2, 39.3) if expected["geometry"] else None)
        # The other columns describe the outline, because the link decides.
        assert (row.geometry_type, row.geometry_kind) == ("MultiPolygon", "boundary")
        assert (row.h3_cell, row.h3_resolution) == cell


@pytest.mark.parametrize("columns", _OTHER_COLUMNS)
def test_no_reader_uses_another_shape_next_to_a_link(world: _World, columns: str) -> None:
    session, layer = world.session, _Layer(world)
    place, record = _town(world, layer)
    point = _point(-76.2, 39.3)
    other = StylebookLocationCanonical(
        stylebook_id=world.stylebook_id, label="Hall", slug=uuid4().hex, location_type="place"
    )
    assign_geojson_geometry(session, other, point)
    session.add(other)
    _give_another_shape(session, (place, record), columns)
    models = cleanup_entity_models("locations")

    near = nearby_point_location_canonical_ids(
        session, stylebook_id=world.stylebook_id, geometry_json=point
    )
    assert [record_id for record_id, _meters in near] == [str(other.id)]
    assert _postgres_point_pairs(session, stylebook_id=world.stylebook_id, radius_m=500) == []
    assert canonical_export_details(models, record).point is None  # type: ignore[union-attr]
    # A type that is not the type of the shape is a contradiction, and it would stop each link.
    veto = _location_link_blocked(
        session, location=place, canonical_id=str(record.id), stylebook_id=world.stylebook_id
    )
    assert veto is None
    assert _canonical_winner_passes_content_sanity(
        record, substrate_lt="city", location_text="Town", components=None
    )


def test_a_record_adopts_the_geography_that_its_place_has_now(
    world: _World, client: TestClient
) -> None:
    session = world.session
    layer = _Layer(world)
    place, record = _town(world, layer)
    boundary_id = layer.boundary_id()
    stylebook = session.get(Stylebook, world.stylebook_id)
    assert stylebook is not None
    url = (
        f"/v1/stylebooks/{stylebook.slug}/canonical-locations/{record.id}"
        "/geometry/adopt-from-substrate"
    )

    def adopt(saved_place: SubstrateLocation) -> int:
        session.flush()
        status = client.post(url, json={"substrate_location_id": saved_place.id}).status_code
        session.refresh(record)
        return status

    # The record has another shape, and the layer was loaded again after the editor saw the place.
    assign_geojson_geometry(session, record, _OUTLINE)
    layer.load(("Town", _NEW_TOWN))
    assert adopt(place) == 200
    assert (record.boundary_id, record.geometry_json) == (boundary_id, None)
    assert record.geometry_kind == "boundary"
    assert place_shape(session, record) == place_shape(session, place) is not None
    assert (record.h3_cell, record.h3_resolution) == apply_h3_fields(geometry_json=_NEW_TOWN)

    # The record gets the link of the place, or none, also when the shape is the same.
    copy = _place(world, "Copy", place_shape(session, place) or {})
    copy.stylebook_location_canonical_id = str(record.id)
    assert adopt(copy) == 200
    assert (record.boundary_id, record.geometry_json) == (None, place_shape(session, place))
    assert adopt(place) == 200
    assert (record.boundary_id, record.geometry_kind) == (boundary_id, "boundary")

    # A shape that an editor drew on the place replaces the link.
    assign_geojson_geometry(session, copy, _point(-76.4, 39.1))
    assert adopt(copy) == 200
    assert (record.boundary_id, record.geometry_json) == (None, _point(-76.4, 39.1))

    before = record.geometry_json
    assign_geojson_geometry(session, copy, None)
    assert adopt(copy) == 400
    assert adopt(_place(world, "Of no record", _point(-76.0, 39.0))) == 404
    elsewhere = _place(world, "Elsewhere", _point(-76.0, 39.0))
    elsewhere.stylebook_location_canonical_id = str(record.id)
    organization_id = _organization(session)
    other = BackfieldProject(
        **project_ownership_fields(session, organization_id),
        organization_id=organization_id,
        name="Other",
        slug=uuid4().hex,
    )
    session.add(other)
    session.flush()
    elsewhere.project_id = int(other.id)  # type: ignore[arg-type]
    assert adopt(elsewhere) == 404
    assert record.geometry_json == before


def test_a_record_adopts_only_the_shape_that_the_editor_saw(
    world: _World, client: TestClient
) -> None:
    session = world.session
    layer = _Layer(world)
    place, record = _town(world, layer)
    stylebook = session.get(Stylebook, world.stylebook_id)
    assert stylebook is not None
    url = (
        f"/v1/stylebooks/{stylebook.slug}/canonical-locations/{record.id}"
        "/geometry/adopt-from-substrate"
    )
    preview = f"/v1/locations/{place.id}"
    project = session.get(BackfieldProject, world.project_id)
    assert project is not None

    def look() -> dict[str, Any]:
        session.flush()
        shown = client.get(preview, params={"project_slug": project.slug}).json()["geometry_json"]
        assert isinstance(shown, dict)
        return shown

    def adopt(shown: dict[str, Any]) -> tuple[int, Any]:
        session.flush()
        body = {"substrate_location_id": place.id, "shown_geometry_json": shown}
        answer = client.post(url, json=body)
        session.refresh(record)
        return answer.status_code, answer.json().get("detail")

    refused = (409, "The shape changed. Look at it again.")
    assign_geojson_geometry(session, record, _point(-76.0, 39.0))
    before = (record.boundary_id, record.geometry_json)

    # The outline changed in a load after the editor looked.
    seen = look()
    layer.load(("Town", _NEW_TOWN))
    assert adopt(seen) == refused
    assert (record.boundary_id, record.geometry_json) == before
    seen = look()
    assert adopt(seen) == (200, None)
    assert record.boundary_id == place.boundary_id is not None

    # Another editor drew a shape on the place, and then deleted it.
    before = (record.boundary_id, record.geometry_json)
    assign_geojson_geometry(session, place, _point(-76.4, 39.1))
    assert adopt(seen) == refused
    seen = look()
    assign_geojson_geometry(session, place, None)
    assert adopt(seen) == refused
    assert (record.boundary_id, record.geometry_json) == before


def test_a_record_is_applied_only_with_the_shape_that_the_editor_saw(
    world: _World, client: TestClient
) -> None:
    session = world.session
    layer = _Layer(world)
    place, record = _town(world, layer)
    stylebook = session.get(Stylebook, world.stylebook_id)
    assert stylebook is not None
    drawn = _point(-76.4, 39.1)
    assign_geojson_geometry(session, place, drawn)
    base = f"/v1/stylebooks/{stylebook.slug}/canonical-locations/{record.id}"

    def look() -> dict[str, Any]:
        session.flush()
        shown = client.get(base).json()["geometry_json"]
        assert isinstance(shown, dict)
        return shown

    def apply(shown: dict[str, Any] | None) -> tuple[int, Any]:
        session.flush()
        body = {"substrate_location_ids": [place.id], "shown_geometry_json": shown}
        answer = client.post(f"{base}/geometry/apply-to-substrates", json=body)
        session.refresh(place)
        return answer.status_code, answer.json().get("detail")

    def cached() -> int:
        return int(
            session.scalar(
                select(func.count()).where(SubstrateLocationCache.project_id == world.project_id)
            )
            or 0
        )

    seen, rows = look(), cached()
    layer.load(("Town", _NEW_TOWN))
    assert apply(seen) == (409, "The shape changed. Look at it again.")
    assert (place.boundary_id, place.geometry_json) == (None, drawn)
    assert not substrate_has_editorial_geometry_override(place)
    assert cached() == rows > 0

    assert apply(look()) == (200, None)
    assert place.boundary_id == record.boundary_id is not None
    # A shape that the editor just drew and saved, as the page sends it.
    north = 39.123456789012345
    ring = [[-76.5, 39], [-76.4, 39], [-76.4, north], [-76.5, north], [-76.5, 39]]
    shape = {"type": "Polygon", "coordinates": [ring]}
    body = {"geometry_json": shape, "geometry_kind": "caller_box"}
    assert client.patch(f"{base}/geometry", json=body).status_code == 200
    assert apply(shape) == (200, None)
    assert (place.boundary_id, place.geometry_json) == (None, shape)
    # The field is optional.
    assert apply(None) == (200, None)


def test_a_record_with_no_shape_is_not_applied(world: _World, client: TestClient) -> None:
    session = world.session
    drawn = _point(-76.4, 39.1)
    place = _place(world, "Drawn", drawn)
    record = _record_of(world, place)
    assign_geojson_geometry(session, record, None)
    session.flush()
    stylebook = session.get(Stylebook, world.stylebook_id)
    assert stylebook is not None
    response = client.post(
        f"/v1/stylebooks/{stylebook.slug}/canonical-locations/{record.id}"
        "/geometry/apply-to-substrates",
        json={"substrate_location_ids": [place.id]},
    )
    assert response.status_code == 409, response.text
    session.refresh(place)
    assert place.geometry_json == drawn and place.geometry is not None
    assert not substrate_has_editorial_geometry_override(place)


@pytest.mark.parametrize("linked", ["record", "place"])
def test_the_same_shape_with_another_link_is_not_the_same_geography(
    world: _World, linked: str
) -> None:
    """It stops being the same when the boundary is loaded again."""
    session = world.session
    layer = _Layer(world)
    place, record = _town(world, layer)
    boundary_id = layer.boundary_id()
    outline = place_shape(session, place)
    article_id = world.article(place)

    def reset(source: Any, target: Any) -> None:
        """``source`` keeps the link only when it is the linked row of this case."""
        for row in (source, target):
            assign_geojson_geometry_exact_kind(session, row, outline, kind=None, boundary_id=None)
        row = record if linked == "record" else place
        assign_geojson_geometry_exact_kind(
            session, row, outline, kind="boundary", boundary_id=boundary_id
        )
        session.flush()

    def geography(row: Any) -> tuple[Any, ...]:
        return row.boundary_id, row.geometry_kind, place_shape(session, row)

    reset(record, place)
    [merged] = enrich_merged_locations_for_review(
        session,
        project_id=world.project_id,
        run_id="run",
        article_id=article_id,
        merged_locations=[],
    )
    assert merged["stylebook_link"]["geometry_differs"] is True
    ids = {"organization_id": world.organization_id, "locked_ids": [place.id]}
    assert _saved_places_to_update(session, record, **ids) == [place]
    apply_canonical_geometry_to_substrates(
        session,
        canon=record,
        substrate_ids=[int(place.id)],  # type: ignore[arg-type]
        visible_project_ids=[world.project_id],
    )
    assert geography(place) == geography(record)
    assert _saved_places_to_update(session, record, **ids) == []

    other = StylebookLocationCanonical(
        stylebook_id=world.stylebook_id, label="Other", slug=uuid4().hex
    )
    session.add(other)
    assign_geojson_geometry_exact_kind(
        session,
        other,
        outline,
        kind=None if linked == "record" else "boundary",
        boundary_id=None if linked == "record" else boundary_id,
    )
    reset(record, place)
    _merge_geography(session, source=other, target=record, geometry_winner="target")
    assert record.boundary_id == (boundary_id if linked == "record" else None)
    _merge_geography(session, source=other, target=record, geometry_winner="source")
    assert geography(record) == geography(other)


def test_an_outline_is_read_once_for_many_places(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = world.session
    layer = _Layer(world)
    town, record = _town(world, layer)
    places = [town] + [_place(world, f"Place {n}", _point(-76.0, 39.0)) for n in range(3)]
    for place in places[1:]:
        place.stylebook_location_canonical_id = str(record.id)
        place.boundary_id, place.geometry, place.geometry_json = layer.boundary_id(), None, None
    session.flush()
    reads: list[set[int]] = []

    def spy(session_: Session, ids: Any) -> Any:
        reads.append(set(ids))
        return boundary_outlines(session_, ids)

    monkeypatch.setattr("backfield_entities.geo.place_shape.boundary_outlines", spy)
    result = apply_canonical_geometry_to_substrates(
        session,
        canon=record,
        substrate_ids=[int(place.id) for place in places],  # type: ignore[arg-type]
        visible_project_ids=[world.project_id],
    )
    assert len(result.updated_ids) == len(places)
    assert [ids for ids in reads if ids] == [{layer.boundary_id()}] * 2  # the record, the places

    records = [record] + [
        StylebookLocationCanonical(
            stylebook_id=world.stylebook_id,
            label=f"Town {n}",
            slug=uuid4().hex,
            location_type="neighborhood",
            boundary_id=layer.boundary_id(),
        )
        for n in range(3)
    ]
    session.add_all(records)
    session.flush()
    address = _place(world, "1 Main St", _point(-76.45, 39.05), "address")
    reads.clear()
    rank_scored_canonical_recall_matches(
        session,
        location=address,
        recall=[(str(row.id), None) for row in records],
    )
    assert [ids for ids in reads if ids] == [{layer.boundary_id()}]


# --- the worker --------------------------------------------------------------


def test_a_linked_place_is_not_a_lost_shape(world: _World) -> None:
    world.state_map()
    city, town = _city(world), _city(world, "Bel Air")
    article_id = world.article(city, town)
    assert count_article_geometry(world.session, article_id=article_id) == 2
    assert_geography_retained(world.session, article_id=article_id, before=2)

    # A later story gives no boundary for the town. It keeps its link, so it has a shape, and it is
    # not counted a second time as a place with no shape.
    again = world.save("areas.cities", _abstained(town, "abstained_ambiguous_boundary"))
    assert again.boundary_id is not None
    assert count_article_geometry(world.session, article_id=article_id) == 2
    assert count_article_shapeless_by_decision(world.session, article_id=article_id) == 0

    world.session.execute(
        text("UPDATE substrate_location SET boundary_id = NULL WHERE id IN (:a, :b)"),
        {"a": city.id, "b": town.id},
    )
    world.session.execute(
        text("UPDATE substrate_location SET source_details_json = NULL WHERE id = :b"),
        {"b": town.id},
    )
    with pytest.raises(DestructiveGeographyReplaceBlocked):
        assert_geography_retained(world.session, article_id=article_id, before=2)


def test_a_linked_state_is_a_container_of_its_linked_city(world: _World) -> None:
    world.state_map()
    state, city = world.save(*world.geocode("state", "Testland")), _city(world)
    pier = _place(world, "Drawn", _square(-76.8, 39.8), "region_city")

    def extents(*places: SubstrateLocation) -> dict[int, str | None]:
        article_id = world.article(*places)
        mentions = world.session.exec(
            select(SubstrateLocationMention).where(
                SubstrateLocationMention.article_id == article_id
            )
        ).all()
        for mention in mentions:
            mention.extent = "coextensive"
        world.session.flush()
        demote_container_mentions_for_article(world.session, article_id=article_id)
        return {mention.location_id: mention.extent for mention in mentions}

    assert extents(state, city) == {state.id: "within_place", city.id: "coextensive"}
    # A linked container and an unlinked focus.
    assert extents(state, pier) == {state.id: "within_place", pier.id: "coextensive"}
    assert extents(city, pier) == {city.id: "coextensive", pier.id: "coextensive"}


def test_an_entry_with_the_same_outline_and_no_boundary_keeps_the_link(world: _World) -> None:
    world.state_map()
    place = _city(world)
    boundary_id = place.boundary_id
    assert boundary_id is not None
    outline = place_shape(world.session, place)
    again = world.save("areas.cities", _entry_for(place, outline))
    assert again.id == place.id
    assert world.has_the_outline_of(again, boundary_id)


@pytest.mark.parametrize("linked", [True, False])
def test_a_new_shape_that_postgis_cannot_store_leaves_no_older_one(
    world: _World, linked: bool
) -> None:
    """The searches read the PostGIS column, and would find the place where it no longer is."""
    session = world.session
    world.state_map()
    place = _city(world)
    cached = session.exec(
        select(SubstrateLocationCache).where(SubstrateLocationCache.project_id == world.project_id)
    ).one()
    for row in (place, cached):
        # An older outline that nobody reads while the row is linked.
        row.geometry_json, row.geometry = _BOX, geometry_bind_value(session, _BOX)
        if not linked:
            row.boundary_id = None
    session.flush()

    def shapes() -> list[tuple[Any, Any]]:
        session.expire_all()
        return [(row.geometry_json, _postgis(session, row)) for row in (place, cached)]

    # An entry with no shape changes neither column. A box around the world counts as none.
    before = shapes()
    assert before[0][1] is not None and before[1][1] is not None
    ring = [[-180.0, -80.0], [180.0, -80.0], [180.0, 80.0], [-180.0, 80.0], [-180.0, -80.0]]
    for nothing in (None, {"type": "Polygon", "coordinates": [ring]}):
        assert world.save("areas.cities", _entry_for(place, nothing)).id == place.id
        assert shapes() == before

    # A ring with two points is no polygon for PostGIS.
    thin = {"type": "Polygon", "coordinates": [[[-76.4, 39.2], [-76.3, 39.2]]]}
    assert world.save("areas.cities", _entry_for(place, thin)).id == place.id
    assert shapes() == [(thin, None), (thin, None)]
    assert (place.boundary_id, cached.boundary_id) == (None, None)


def test_a_cached_link_replaces_an_old_box_and_gives_way_to_a_new_one(world: _World) -> None:
    ids = world.state_map()

    def cached() -> SubstrateLocationCache:
        row = world.session.exec(
            select(SubstrateLocationCache).where(
                SubstrateLocationCache.project_id == world.project_id
            )
        ).one()
        world.session.refresh(row)
        return row

    _, entry = world.geocode("city", "Baltimore, TL", city="Baltimore")
    box = {**entry, "geocode": {"geocode_type": "pelias", "result": {"id": "b", "geometry": _BOX}}}
    world.save("areas.cities", box)
    assert (cached().geometry_json, cached().boundary_id) == (_BOX, None)
    world.save("areas.cities", entry)
    assert (cached().geometry, cached().geometry_json) == (None, None)
    assert (cached().boundary_id, cached().geometry_kind) == (
        ids["place:Baltimore city"],
        "boundary",
    )
    world.save("areas.cities", box)
    assert (cached().geometry_json, cached().boundary_id) == (_BOX, None)


def test_a_match_on_a_linked_record_saves_the_link_for_any_type(world: _World) -> None:
    """An editor can give a linked record a type that the agent does not look up."""
    world.state_map()
    record = _record_of(world, _city(world))
    record.location_type = "place"
    world.session.flush()
    bucket, entry = world.geocode("place", str(record.label), use_cache=True)
    assert entry["geocode"]["result"]["boundary_id"] == record.boundary_id
    # The location cache keeps the entry, so the outline must not be in it.
    assert "geometry" not in entry["geocode"]["result"]
    saved = world.save(bucket, entry)
    assert saved.location_type == "place"
    assert record.boundary_id is not None
    assert world.has_the_outline_of(saved, record.boundary_id)


def test_the_public_output_has_no_outline_when_a_row_still_has_a_copy(world: _World) -> None:
    world.state_map()
    place = _city(world)
    record = _record_of(world, place)
    article_id = world.article(place)
    mention_id = world.session.exec(
        select(SubstrateLocationMention.id).where(SubstrateLocationMention.article_id == article_id)
    ).one()
    for _ in range(2):
        [mention] = location_mentions_out_by_ids(world.session, [int(mention_id or 0)]).values()
        for out in (mention, _location_to_public_out(record)):
            assert (out.geometry_json, out.geometry_type) == (None, "MultiPolygon")
        _put_copies_back(world)
    assert record.geometry_json is not None


# --- the copies that older versions wrote ------------------------------------


def _legacy(world: _World) -> dict[str, Any]:
    """A linked place, its record, and its cache row, all with a copy, and no link on the cache."""
    world.state_map()
    place = _city(world)
    record = _record_of(world, place)
    _put_copies_back(world)
    world.session.execute(
        text("UPDATE substrate_location_cache SET boundary_id = NULL WHERE project_id = :id"),
        {"id": world.project_id},
    )
    world.session.expire_all()
    cached = world.session.exec(
        select(SubstrateLocationCache).where(SubstrateLocationCache.project_id == world.project_id)
    ).one()
    assert place.geometry_json == record.geometry_json == cached.geometry_json is not None
    return {"substrate_location": place, "stylebook_location_canonical": record} | {
        "substrate_location_cache": cached
    }


def _run(world: _World, *, apply: bool = True) -> dict[str, tuple[int, list[str]]]:
    world.session.flush()
    report = remove_outline_copies(world.session, apply=apply, batch_size=1)
    world.session.expire_all()
    return {table: (count.removed, count.different) for table, count in report.items()}


def _mine(rows: dict[str, Any], report: dict[str, tuple[int, list[str]]]) -> dict[str, bool]:
    """Whether each of the test's own rows is reported as different."""
    return {table: str(row.id) in report[table][1] for table, row in rows.items()}


def test_the_copies_are_removed_once_and_the_shape_stays(world: _World) -> None:
    rows = _legacy(world)
    place = rows["substrate_location"]
    outline, boundary_id = place.geometry_json, place.boundary_id
    old = datetime(2026, 1, 1, tzinfo=UTC)
    for row in rows.values():
        row.updated_at = old
    preview = _run(world, apply=False)
    assert place.geometry_json == outline
    assert _run(world) == preview
    assert all(count >= 1 for count, _ in preview.values())
    for row in rows.values():
        assert (row.geometry, row.geometry_json) == (None, None)
        assert row.boundary_id == boundary_id
        assert (row.geometry_type, row.geometry_kind) == ("MultiPolygon", "boundary")
        assert row.h3_cell is not None and row.updated_at == old
        assert place_shape(world.session, row) == outline
    assert all(count == 0 for count, _ in _run(world).values())


def test_a_map_cell_from_an_older_outline_is_corrected_once(world: _World) -> None:
    layer = _Layer(world)
    place, record = _town(world, layer)
    right = (place.h3_cell, place.h3_resolution)
    wrong = apply_h3_fields(geometry_json=_NEW_TOWN)
    assert wrong != right
    world.session.flush()
    before = refresh_all_map_cells(world.session, apply=False)
    for row in (place, record):
        row.h3_cell, row.h3_resolution = wrong
    world.session.flush()
    # The same file again does not correct it.
    layer.load(("Town", _square(-76.5, 39.0)))
    assert (place.h3_cell, place.h3_resolution) == wrong
    assert refresh_all_map_cells(world.session, apply=False) == before + 2
    world.session.expire_all()
    assert (place.h3_cell, place.h3_resolution) == wrong
    assert refresh_all_map_cells(world.session, apply=True) == before + 2
    world.session.expire_all()
    for row in (place, record):
        assert (row.h3_cell, row.h3_resolution) == right
    assert refresh_all_map_cells(world.session, apply=False) == 0


def test_the_way_back_gives_an_older_version_one_geography(world: _World) -> None:
    world.state_map()
    session = world.session
    first, second = _city(world), _city(world, "Bel Air")
    records = [_record_of(world, place) for place in (first, second)]
    old_shape = {"geometry_json": _NEW_TOWN, "geometry": None}
    for row in (second, records[1]):  # a copy from before a layer was loaded again
        row.geometry_json = old_shape["geometry_json"]
    only_binary = _city(world, "Mount Airy")
    only_binary.geometry = func.ST_GeomFromText("POINT(-76.6 39.3)", 4326)
    session.flush()
    outline = place_shape(session, first)
    _run(world)
    refresh_all_map_cells(session, apply=True)  # the cells of the outlines
    session.expire_all()
    right = (first.h3_cell, first.h3_resolution)
    before = (second.h3_cell, second.h3_resolution)

    preview = restore_outline_copies(session, apply=False)
    session.expire_all()
    assert (first.geometry_json, second.h3_cell) == (None, before[0])
    assert restore_outline_copies(session, apply=True, batch_size=1) == preview
    assert preview.cells >= 3
    session.expire_all()
    cached = session.exec(
        select(SubstrateLocationCache).where(
            SubstrateLocationCache.project_id == world.project_id,
            SubstrateLocationCache.location_name == first.name,
        )
    ).one()
    for row in (first, records[0], cached):
        assert row.geometry_json == outline and row.geometry is not None
        assert (row.h3_cell, row.h3_resolution) == right
    assert cached.boundary_id is None
    cell = apply_h3_fields(geometry_json=_NEW_TOWN)
    assert cell != before
    assert (preview.completed, preview.incomplete) == (3, {})
    assert only_binary.geometry_json == _point(-76.6, 39.3)
    for row in (second, records[1]):
        assert row.geometry_json == _NEW_TOWN and _postgis(session, row) == _NEW_TOWN
        assert (row.h3_cell, row.h3_resolution) == cell
    point = apply_h3_fields(geometry_json=_point(-76.6, 39.3))
    assert (only_binary.h3_cell, only_binary.h3_resolution) == point
    again = restore_outline_copies(session, apply=True)
    assert (sum(again.filled.values()), again.cells, again.cache_links) == (0, 0, 0)

    # The older worker finds another boundary for the same text. It does not know the link.
    second_id = second.boundary_id
    assert second_id not in (None, first.boundary_id)
    session.expire_all()
    cached.geometry_json = place_shape(session, second)
    cached.geometry = None
    cached.response_payload_json = {"geocode_result": {"boundary_id": second_id}}
    _run(world)
    assert (cached.boundary_id, cached.geometry_json) == (second_id, None)


def _postgis(session: Session, row: Any) -> dict[str, Any] | None:
    """The shape in the PostGIS column of a row."""
    stored = session.execute(
        text(f"SELECT ST_AsGeoJSON(geometry, 15) FROM {row.__tablename__} WHERE id = :id"),
        {"id": row.id},
    ).scalar_one()
    return json.loads(stored) if stored else None


@pytest.mark.parametrize("step", ["restore", "load"])
@pytest.mark.parametrize("column", ["geometry_json", "geometry"])
def test_a_shape_that_cannot_be_converted_stops_nothing(
    world: _World, column: str, step: str
) -> None:
    session, layer = world.session, _Layer(world)
    place, record = _town(world, layer)
    thin = {"type": "Polygon", "coordinates": [[[-76.2, 39.0], [-76.1, 39.0], [-76.2, 39.0]]]}
    for row in (place, record):
        if column == "geometry_json":
            row.geometry_json = thin
        else:
            row.geometry = func.ST_GeomFromText("GEOMETRYCOLLECTION(POINT(-76.6 39.3))", 4326)
    session.flush()
    ids = {
        "substrate_location": [str(place.id)],
        "stylebook_location_canonical": [str(record.id)],
    }
    if step == "load":
        assert layer.load().places_with_other_shape == ids
        assert place.boundary_id is record.boundary_id is None
    else:
        preview = restore_outline_copies(session, apply=False)
        assert (preview.completed, preview.incomplete) == (0, ids)
        assert restore_outline_copies(session, apply=True) == preview
        # It stays in the report until a person corrects it.
        assert restore_outline_copies(session, apply=False).incomplete == ids
    session.expire_all()
    for row in (place, record):
        if column == "geometry_json":
            assert (row.geometry_json, row.geometry) == (thin, None)
        else:
            assert row.geometry_json is None and row.geometry is not None


@pytest.mark.parametrize("own", ["geometry_json", "geometry", "neither"])
@pytest.mark.parametrize("other", ["copy", "empty"])
def test_the_way_back_gives_both_columns_the_same_shape(
    world: _World, own: str, other: str
) -> None:
    """The older version searches by one column and shows the other."""
    session, layer = world.session, _Layer(world)
    place, record = _town(world, layer)
    outline, point = place_shape(session, place), _point(-76.2, 39.3)
    assert outline is not None
    for row in (place, record):
        if other == "copy" or own == "neither":
            row.geometry_json, row.geometry = outline, geometry_bind_value(session, outline)
        if own == "geometry_json":
            row.geometry_json = point
        elif own == "geometry":
            row.geometry = geometry_bind_value(session, point)
        elif other == "empty":
            row.geometry = None
    session.flush()
    ids = {str(place.id), str(record.id)}
    report = _run(world, apply=False)
    different = {row_id for _count, found in report.values() for row_id in found}
    assert (different & ids == ids) is (own != "neither")
    preview = restore_outline_copies(session, apply=False)
    assert restore_outline_copies(session, apply=True) == preview
    assert preview.completed == (0 if (own, other) == ("neither", "copy") else 2)
    assert preview.incomplete == {}
    session.expire_all()
    expected = outline if own == "neither" else point
    for row in (place, record):
        assert row.geometry_json == _postgis(session, row) == expected
        assert row.geometry_type == expected["type"]
        assert (row.h3_cell, row.h3_resolution) == apply_h3_fields(geometry_json=expected)
    assert restore_outline_copies(session, apply=False).completed == 0


@pytest.mark.parametrize("columns", _OTHER_COLUMNS)
def test_the_way_back_describes_the_shape_that_the_older_version_reads(
    world: _World, columns: str
) -> None:
    session, layer = world.session, _Layer(world)
    place, record = _town(world, layer)
    point = _point(-76.2, 39.3)
    _give_another_shape(session, (place, record), columns)
    preview = restore_outline_copies(session, apply=False)
    assert restore_outline_copies(session, apply=True) == preview
    assert preview.types == 2
    session.expire_all()
    for row in (place, record):
        assert row.geometry_json == _postgis(session, row) == point
        assert (row.geometry_type, row.geometry_kind) == ("Point", None)
        assert (row.h3_cell, row.h3_resolution) == apply_h3_fields(geometry_json=point)
    again = restore_outline_copies(session, apply=False)
    assert (again.types, again.cells, again.completed) == (0, 0, 0)


@pytest.mark.parametrize("agree", [True, False])
def test_the_way_back_names_a_row_with_two_shapes(world: _World, agree: bool) -> None:
    """The older version had both shapes before the upgrade, so this is not a failure."""
    session, layer = world.session, _Layer(world)
    place, record = _town(world, layer)
    in_json, in_postgis = _point(1.1234567890123457, 39.3), _point(-76.0, 39.1)
    for row in (place, record):
        row.geometry_json = in_json
        # The digits that GeoJSON does not keep do not make it another shape.
        row.geometry = geometry_bind_value(session, in_json if agree else in_postgis)
    session.flush()
    ids = {
        "substrate_location": [str(place.id)],
        "stylebook_location_canonical": [str(record.id)],
    }
    preview = restore_outline_copies(session, apply=False)
    assert restore_outline_copies(session, apply=True) == preview
    assert (preview.two_shapes, preview.incomplete) == ({} if agree else ids, {})
    session.expire_all()
    for row in (place, record):
        assert row.geometry_json == in_json
        if not agree:
            assert _postgis(session, row) == in_postgis


def test_the_way_back_compares_a_copy_once(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    session = world.session
    rows = _legacy(world)
    other = _place(world, "Other", _OUTLINE)
    other.boundary_id = rows["substrate_location"].boundary_id
    session.flush()
    compared: list[str] = []
    real = linked_places._columns_agree

    def note(session: Session, table: str, row: Any, shape: Any) -> bool:
        compared.append(str(row.id))
        return real(session, table, row, shape)

    monkeypatch.setattr(linked_places, "_columns_agree", note)
    restore_outline_copies(session, apply=False)
    assert str(other.id) in compared
    assert not {str(row.id) for row in rows.values()} & set(compared)


def test_the_way_back_leaves_a_cache_row_without_a_link(world: _World) -> None:
    """Its answer names the boundary, and the older version never knew a link."""
    session = world.session
    cached = _legacy(world)["substrate_location_cache"]
    thin = {"type": "Polygon", "coordinates": [[[-76.2, 39.0], [-76.1, 39.0], [-76.2, 39.0]]]}
    cached.geometry_json, cached.geometry_type = thin, "Polygon"
    session.flush()
    assert cached.boundary_id is None and cached.geometry is not None
    shape, answer = _postgis(session, cached), cached.response_payload_json
    result = restore_outline_copies(session, apply=True)
    assert result.incomplete == {}
    session.expire_all()
    assert (cached.geometry_json, _postgis(session, cached)) == (thin, shape)
    assert (cached.geometry_type, cached.response_payload_json) == ("Polygon", answer)


def test_the_cleanup_reads_each_outline_once_for_a_page(world: _World) -> None:
    """Many places can have an old copy of one large outline."""
    session, layer = world.session, _Layer(world)
    place, _record = _town(world, layer)
    boundary_id = layer.boundary_id()
    for number in range(4):
        row = _place(world, f"Copy {number}", _NEW_TOWN)
        row.boundary_id = boundary_id
    session.flush()
    plans: list[str] = []

    def explain(_c: Any, cursor: Any, statement: str, parameters: Any, *_rest: Any) -> None:
        if "same_geometry" in statement:
            with cursor.connection.cursor() as other:
                other.execute("EXPLAIN (ANALYZE, TIMING OFF) " + statement, parameters)
                plans.append("\n".join(line[0] for line in other.fetchall()))

    connection = session.connection()
    event.listen(connection, "before_cursor_execute", explain)
    rows = linked_places._next_copies(
        session,
        "substrate_location",
        after_id=None,
        limit=50,
        compare=True,
        boundary_ids=[boundary_id],
    )
    event.remove(connection, "before_cursor_execute", explain)
    assert len(rows) == 4 and not any(row.same_geometry for row in rows)
    # One row of the outlines for the four places.
    outline = plans[0].split("CTE outline")[1].splitlines()[1]
    assert "rows=1 loops=1" in outline.split("actual")[1]


def test_the_way_back_does_not_change_a_row_that_it_cannot_convert(world: _World) -> None:
    """The copy in the other column still works for the searches of the older version."""
    session, layer = world.session, _Layer(world)
    place, record = _town(world, layer)
    outline = place_shape(session, place)
    assert outline is not None
    thin = {"type": "Polygon", "coordinates": [[[-76.2, 39.0], [-76.1, 39.0], [-76.2, 39.0]]]}
    cached = session.exec(
        select(SubstrateLocationCache).where(SubstrateLocationCache.project_id == world.project_id)
    ).one()
    assert cached.boundary_id is not None
    rows = (place, record, cached)
    for row in rows:
        row.geometry_json, row.geometry = thin, geometry_bind_value(session, outline)
    session.flush()

    def state() -> list[Any]:
        session.expire_all()
        return [
            (row.geometry_json, _postgis(session, row), row.boundary_id)
            + (row.geometry_type, row.geometry_kind, row.h3_cell, row.h3_resolution)
            for row in rows
        ] + [cached.response_payload_json]

    before = state()
    assert before[0][:2] == (thin, outline)
    preview = restore_outline_copies(session, apply=False)
    assert restore_outline_copies(session, apply=True) == preview
    assert {table: len(ids) for table, ids in preview.incomplete.items()} == {
        "substrate_location": 1,
        "stylebook_location_canonical": 1,
        "substrate_location_cache": 1,
    }
    assert (preview.completed, state()) == (0, before)


def test_the_cleanup_reports_the_kind_that_it_replaces(world: _World) -> None:
    """No column keeps the kind of a shape next to a link, so the report must have it."""
    session, layer = world.session, _Layer(world)
    place, record = _town(world, layer)
    for row in (place, record):
        row.geometry_json, row.geometry = _BOX, geometry_bind_value(session, _BOX)
    place.geometry_type, place.geometry_kind = "Polygon", "llm_box"
    session.flush()
    ids = {
        "substrate_location": str(place.id),
        "stylebook_location_canonical": str(record.id),
    }
    old = {"type": "Polygon", "kind": "llm_box"}
    for apply in (False, True):
        report = remove_outline_copies(session, apply=apply)
        assert all(row_id in report[table].different for table, row_id in ids.items())
        assert report["substrate_location"].replaced.get(ids["substrate_location"]) == old
        # The record already has the type and the kind of the outline.
        assert ids["stylebook_location_canonical"] not in (
            report["stylebook_location_canonical"].replaced
        )
    refresh_all_types(session, apply=True)
    session.expire_all()
    assert (place.geometry_type, place.geometry_kind) == ("MultiPolygon", "boundary")
    assert place.geometry_json == _BOX


@pytest.mark.parametrize("columns", ["none", "copy", *_OTHER_COLUMNS])
def test_the_cleanup_after_the_way_back_gives_the_same_state(world: _World, columns: str) -> None:
    session, rows = world.session, _legacy(world)
    if columns == "none":
        for row in rows.values():
            row.geometry = row.geometry_json = None
            row.boundary_id = rows["substrate_location"].boundary_id
    elif columns != "copy":
        _give_another_shape(session, tuple(rows.values()), columns)
    ids = {table: row.id for table, row in rows.items()}

    def cleanup() -> dict[str, Any]:
        assert drop_cache_rows_without_boundary(session, apply=True) == 0
        remove_outline_copies(session, apply=True)
        refresh_all_map_cells(session, apply=True)
        preview = refresh_all_types(session, apply=False)
        assert refresh_all_types(session, apply=True) == preview
        assert refresh_all_types(session, apply=False) == 0
        return {
            table: dict(
                session.execute(
                    text(f"SELECT *, ST_AsText(geometry) AS geometry FROM {table} WHERE id = :id"),
                    {"id": row_id},
                )
                .mappings()
                .one()
            )
            for table, row_id in ids.items()
        }

    first = cleanup()
    for state in first.values():
        assert (state["geometry_type"], state["geometry_kind"]) == ("MultiPolygon", "boundary")
        assert state["boundary_id"] is not None and state["h3_cell"] is not None
    restore_outline_copies(session, apply=True)
    second = cleanup()
    if columns in ("json only", "postgis only"):
        # The way back filled the empty column from the other one. Nobody reads it.
        for table in ("substrate_location", "stylebook_location_canonical"):
            for state in (first[table], second[table]):
                del state["geometry"], state["geometry_json"]
    # The answer of a cache row can get the id of the boundary, in the field for it.
    for state in (first["substrate_location_cache"], second["substrate_location_cache"]):
        state["response_payload_json"]["geocode_result"].pop("boundary_id", None)
    assert second == first


def test_the_way_back_after_a_cleanup_that_stopped_halfway(world: _World) -> None:
    """The copies were removed, and the cells of an older outline were not corrected yet."""
    rows = _legacy(world)
    session = world.session
    right = apply_h3_fields(geometry_json=place_shape(session, rows["substrate_location"]))
    old = apply_h3_fields(geometry_json=_NEW_TOWN)
    assert old != right
    for row in rows.values():
        row.h3_cell, row.h3_resolution = old
        row.geometry_type, row.geometry_kind = "Point", None  # of an earlier answer
    _run(world)  # and not refresh_all_map_cells or refresh_all_types
    assert all((row.h3_cell, row.geometry_json) == (old[0], None) for row in rows.values())
    preview = restore_outline_copies(session, apply=False)
    assert restore_outline_copies(session, apply=True) == preview
    session.expire_all()
    for row in rows.values():
        assert row.geometry_json is not None
        assert (row.h3_cell, row.h3_resolution) == right
        assert (row.geometry_type, row.geometry_kind) == ("MultiPolygon", "boundary")
    assert preview.types >= 3


@pytest.mark.parametrize("answer", ["no boundary", "null result", "null", "none"])
def test_a_cache_link_survives_the_way_back_and_forward(world: _World, answer: str) -> None:
    """A later answer had no boundary and no shape, so the row kept its link and lost the name."""
    world.state_map()
    session = world.session
    place = _city(world)
    cached = session.exec(
        select(SubstrateLocationCache).where(SubstrateLocationCache.project_id == world.project_id)
    ).one()
    boundary_id, outline = cached.boundary_id, place_shape(session, place)
    assert boundary_id is not None
    later: dict[str, Any] = {"places_entry": {"id": "x"}, "geocode_result": {"id": "x"}}
    if answer == "null result":
        later["geocode_result"] = None
    cached.response_payload_json = None if answer in ("null", "none") else later
    session.flush()
    if answer == "none":
        session.execute(
            text("UPDATE substrate_location_cache SET response_payload_json = NULL WHERE id = :id"),
            {"id": cached.id},
        )
    restore_outline_copies(session, apply=True)
    session.expire_all()
    assert (cached.boundary_id, cached.geometry_json) == (None, outline)
    payload = cached.response_payload_json
    assert payload is not None and payload["geocode_result"]["boundary_id"] == boundary_id
    if answer == "no boundary":
        assert payload == {**later, "geocode_result": {"id": "x", "boundary_id": boundary_id}}
    _run(world)
    assert (cached.boundary_id, cached.geometry_json) == (boundary_id, None)


def test_the_answer_of_a_cached_link_has_no_outline(world: _World) -> None:
    world.state_map()
    session = world.session
    bucket, entry = world.geocode("city", "Baltimore, TL", city="Baltimore")
    entry["geocode"]["result"]["geometry"] = _OUTLINE
    given = deepcopy(entry)
    world.save(bucket, entry)
    assert entry == given  # the output of the run keeps what the agent wrote
    cached = session.exec(
        select(SubstrateLocationCache).where(SubstrateLocationCache.project_id == world.project_id)
    ).one()

    def answers() -> list[dict[str, Any]]:
        payload = cached.response_payload_json
        assert payload is not None
        return [payload["geocode_result"], payload["places_entry"]["geocode"]["result"]]

    clean = {k: v for k, v in given["geocode"]["result"].items() if k != "geometry"}
    assert answers() == [clean, clean]

    # A row from before this change, with the outline in the answer and on the row.
    cached.response_payload_json = {
        "places_entry": given,
        "geocode_result": given["geocode"]["result"],
    }
    session.flush()
    _put_copies_back(world)
    _run(world)
    assert cached.geometry_json is None
    assert answers() == [clean, clean]

    # An answer that names no boundary keeps its shape.
    point = {**entry, "geocode": {"geocode_type": "pelias", "result": {"id": "p"}}}
    point["geocode"]["result"]["geometry"] = _point(-76.45, 39.05)
    world.save(bucket, point)
    session.refresh(cached)
    assert answers()[0]["geometry"] == _point(-76.45, 39.05)


def test_only_the_removal_of_place_copies_compares_the_binary_shapes(world: _World) -> None:
    _legacy(world)
    world.session.flush()
    compared: list[str] = []

    def note(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if "ST_AsEWKB" in statement:
            compared.append(statement.split("FROM ")[1].split()[0])

    connection = world.session.connection()
    event.listen(connection, "before_cursor_execute", note)
    preview = remove_outline_copies(world.session, apply=False)
    event.remove(connection, "before_cursor_execute", note)
    assert set(compared) == {"substrate_location", "stylebook_location_canonical"}
    assert preview["substrate_location_cache"].removed >= 1


def test_the_cleanup_does_not_read_the_outlines_of_the_cache(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _legacy(world)
    for table in ("substrate_location", "stylebook_location_canonical"):
        rows[table].geometry_json = rows[table].geometry = None
    world.session.flush()
    read: list[tuple[str, bool]] = []
    next_copies = linked_places._next_copies

    def spy(session: Session, table: str, **options: Any) -> Any:
        found = next_copies(session, table, **options)
        read.extend((table, bool(row.geometry_json)) for row in found)
        return found

    outlines: list[set[int]] = []
    monkeypatch.setattr(linked_places, "_next_copies", spy)
    monkeypatch.setattr(
        linked_places,
        "boundary_outlines",
        lambda session, ids: outlines.append(set(ids)) or boundary_outlines(session, ids),
    )
    preview, applied = (
        remove_outline_copies(world.session, apply=apply)["substrate_location_cache"]
        for apply in (False, True)
    )
    assert preview == applied and applied.removed >= 1 and applied.bytes_removed > 0
    cached = [has_shapes for table, has_shapes in read if table == "substrate_location_cache"]
    assert cached and not any(cached)
    linked = rows["substrate_location"].boundary_id
    assert not any(linked in ids for ids in outlines)
    world.session.expire_all()
    row = rows["substrate_location_cache"]
    assert (row.boundary_id, row.geometry, row.geometry_json) == (linked, None, None)


@pytest.mark.parametrize(
    ("named", "result"),
    [
        (1_000_000_007, "linked"),
        (2_147_483_647, "deleted"),  # valid, and no boundary has it
        (2_147_483_648, "kept"),  # not an id, so the answer names no boundary
        (99_999_999_999_999_999_999, "kept"),
        ("a name", "kept"),
    ],
)
def test_the_cleanup_reads_every_valid_boundary_id_of_an_answer(
    world: _World, named: Any, result: str
) -> None:
    session, rows = world.session, _legacy(world)
    cached = rows["substrate_location_cache"]
    if result == "linked":
        session.execute(
            text(
                "INSERT INTO backfield_boundary (id, layer_id, unit_type, external_id, name, "
                "geometry) SELECT :new, layer_id, unit_type, 'copy', name, geometry "
                "FROM backfield_boundary WHERE id = :id"
            ),
            {"new": named, "id": rows["substrate_location"].boundary_id},
        )
    cached.response_payload_json = {"geocode_result": {"id": "x", "boundary_id": named}}
    session.flush()
    row_id = cached.id
    refresh_all_map_cells(session, apply=False)
    drop_cache_rows_without_boundary(session, apply=True)
    remove_outline_copies(session, apply=True)
    session.expire_all()
    row = session.get(SubstrateLocationCache, row_id)
    if result == "deleted":
        assert row is None
        return
    assert row is not None
    assert row.boundary_id == (named if result == "linked" else None)
    assert (row.geometry_json is None) is (result == "linked")


@pytest.mark.parametrize("gone", ["deleted", "not visible"])
def test_a_cache_row_whose_boundary_is_gone_is_deleted(world: _World, gone: str) -> None:
    session = world.session
    rows = _legacy(world)
    cached, boundary_id = rows["substrate_location_cache"], rows["substrate_location"].boundary_id
    base = drop_cache_rows_without_boundary(session, apply=False)
    box = SubstrateLocationCache(
        **{
            name: getattr(cached, name)
            for name in ("project_id", "query_text", "normalized_query", "location_name")
        },
        query_fingerprint=uuid4().hex,
        geometry_json=_BOX,
        response_payload_json={"geocode_result": {"id": "a box, with no boundary"}},
    )
    session.add(box)
    if gone == "deleted":
        session.execute(text("DELETE FROM backfield_boundary WHERE id = :id"), {"id": boundary_id})
    else:
        boundary = session.get(BackfieldBoundary, boundary_id)
        assert boundary is not None
        layer = session.get(BackfieldBoundaryLayer, boundary.layer_id)
        assert layer is not None
        layer.organization_id = _organization(session)
    session.flush()
    cached_id, box_id = cached.id, box.id
    assert drop_cache_rows_without_boundary(session, apply=False) == base + 1
    assert drop_cache_rows_without_boundary(session, apply=True) == base + 1
    session.expire_all()
    left = session.exec(
        select(SubstrateLocationCache.id).where(
            SubstrateLocationCache.project_id == world.project_id
        )
    ).all()
    assert cached_id not in left and box_id in left
    assert drop_cache_rows_without_boundary(session, apply=False) == 0


@pytest.mark.parametrize("column", ["geometry_json", "geometry"])
@pytest.mark.parametrize(
    ("wkt", "kept"),
    [
        ("POINT(-76.6 39.3)", True),
        ("LINESTRING(-76.6 39.3, -76.5 39.3)", True),
        ("POLYGON((-77 39, -76 39, -76 40, -77 40, -77 39))", True),
        # It can be a copy, and one more lookup costs less than an old outline.
        ("MULTIPOLYGON(((-77 39, -76 39, -76 40, -77 40, -77 39)))", False),
    ],
)
def test_a_shape_that_is_no_outline_stays_in_the_cache_when_the_answer_names_a_lost_boundary(
    world: _World, wkt: str, kept: bool, column: str
) -> None:
    """The boundary went away before the later answer was saved, so the earlier shape stayed."""
    session, rows = world.session, _legacy(world)
    cached = rows["substrate_location_cache"]
    cached.response_payload_json = {"geocode_result": {"id": "x", "boundary_id": 2_000_000_000}}
    cached.geometry = cached.geometry_json = None
    session.flush()
    value = "ST_GeomFromText(:wkt, 4326)"
    if column == "geometry_json":
        value = f"ST_AsGeoJSON({value})::json"
    session.execute(
        text(f"UPDATE substrate_location_cache SET {column} = {value} WHERE id = :id"),
        {"wkt": wkt, "id": cached.id},
    )
    row_id = cached.id
    expected = 0 if kept else 1
    assert drop_cache_rows_without_boundary(session, apply=False) == expected
    assert drop_cache_rows_without_boundary(session, apply=True) == expected
    _run(world)
    row = session.get(SubstrateLocationCache, row_id)
    assert (row is not None) is kept
    assert row is None or (row.boundary_id is None and getattr(row, column) is not None)


def test_the_preview_reads_the_cache_once(world: _World) -> None:
    _legacy(world)
    _city(world, "Bel Air")
    world.session.flush()
    statements: list[str] = []

    def note(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if "response_payload_json" in statement:
            statements.append(statement)

    connection = world.session.connection()
    event.listen(connection, "before_cursor_execute", note)
    refresh_all_map_cells(world.session, apply=False)
    event.remove(connection, "before_cursor_execute", note)
    assert len(statements) == 1


def test_a_rejected_match_keeps_no_link(world: _World) -> None:
    """The review entry of a match that the checks refused has neither a shape nor a link."""
    world.state_map()
    _, entry = world.geocode("city", "Baltimore, TL", city="Baltimore")
    assert entry["geocode"]["result"]["boundary_id"] is not None
    rejected = _point_entry_without_geometry(entry)
    assert "boundary_id" not in json.dumps(rejected)
    place = world.save("needs_review", rejected)
    assert (place.boundary_id, place_shape(world.session, place)) == (None, None)


@pytest.mark.parametrize("column", ["geometry", "geometry_json", "both"])
def test_a_shape_that_is_not_the_outline_is_not_removed(world: _World, column: str) -> None:
    rows = _legacy(world)
    for row in rows.values():
        if column in ("geometry", "both"):
            row.geometry = func.ST_GeomFromText("POINT(-76.6 39.3)", 4326)
        if column in ("geometry_json", "both"):
            row.geometry_json = _OUTLINE
    preview = _run(world, apply=False)
    report = _run(world)
    assert preview == report
    cached = rows.pop("substrate_location_cache")
    assert _mine(rows, report) == dict.fromkeys(rows, True)
    for row in rows.values():
        assert row.geometry is not None and row.geometry_json is not None
    # No person edits the cache, so its old outline goes and the row gets its link.
    boundary_id = rows["substrate_location"].boundary_id
    assert report["substrate_location_cache"][1] == []
    assert (cached.geometry, cached.geometry_json, cached.boundary_id) == (None, None, boundary_id)
    assert place_shape(world.session, cached) == place_shape(
        world.session, rows["substrate_location"]
    )


def test_the_preview_counts_the_cells_of_cache_rows_without_a_link(world: _World) -> None:
    rows = _legacy(world)
    cached = rows["substrate_location_cache"]
    right = (cached.h3_cell, cached.h3_resolution)
    base = refresh_all_map_cells(world.session, apply=False)
    cached.h3_cell, cached.h3_resolution = apply_h3_fields(geometry_json=_NEW_TOWN)
    assert (cached.h3_cell, cached.h3_resolution) != right
    world.session.flush()
    preview = refresh_all_map_cells(world.session, apply=False)
    assert preview == base + 1
    _run(world)
    assert refresh_all_map_cells(world.session, apply=True) == preview
    world.session.expire_all()
    assert (cached.h3_cell, cached.h3_resolution) == right

    # A row that names the boundary and has no shape gets no link, so it is not counted.
    cached.boundary_id, cached.h3_cell = None, None
    world.session.flush()
    assert refresh_all_map_cells(world.session, apply=False) == 0


def test_a_place_with_no_boundary_is_not_touched(world: _World) -> None:
    """The boundary is gone, or another organization owns it, or an editor drew the shape."""
    rows = _legacy(world)
    place, record = rows["substrate_location"], rows["stylebook_location_canonical"]
    cached = rows["substrate_location_cache"]
    assign_geojson_geometry(world.session, record, _OUTLINE)  # an editor redraws the record
    outline = cached.geometry_json
    layer = world.session.get(
        BackfieldBoundaryLayer,
        world.session.get(BackfieldBoundary, place.boundary_id).layer_id,  # type: ignore[union-attr]
    )
    assert layer is not None
    layer.organization_id = _organization(world.session)
    _run(world)
    assert record.geometry_json == _OUTLINE
    assert (cached.geometry_json, cached.boundary_id) == (outline, None)

    world.session.execute(
        text(
            "UPDATE substrate_location SET geometry = b.geometry, "
            "geometry_json = ST_AsGeoJSON(b.geometry, 15)::json "
            "FROM backfield_boundary b WHERE b.id = substrate_location.boundary_id"
        )
    )
    world.session.execute(
        text("DELETE FROM backfield_boundary WHERE id = :id"), {"id": place.boundary_id}
    )
    _run(world)
    assert (place.geometry_json, place.boundary_id) == (outline, None)
    assert (cached.geometry_json, cached.boundary_id) == (outline, None)


def test_the_report_names_the_rows_that_stay() -> None:
    table = {
        "copies": 2,
        "bytes": 1_500_000,
        "different_ids": ["7", "9"],
        "replaced_types": {"9": {"type": "Polygon", "kind": None}},
    }
    report = format_copies_report(
        {
            "applied": False,
            "map_cells": 3,
            "types": 4,
            "cache_rows_without_boundary": 5,
            "tables": {"substrate_location": table},
        }
    )
    assert "substrate_location: 2 to remove (1.5 MB)" in report
    assert "The database does not keep the old ones: 9 (Polygon, no kind)" in report
    assert (
        "7, 9" in report
        and "--apply" in report
        and "3 to correct" in report
        and "do not match the outline: 4 to correct" in report
        and "5 to delete" in report
    )


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("applied", [False, True])
@pytest.mark.parametrize("incomplete", [{}, {"substrate_location": ["7", "9"]}])
def test_the_way_back_says_when_it_is_not_complete(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    incomplete: dict[str, list[str]],
    applied: bool,
    as_json: bool,
) -> None:
    result = {
        "applied": applied,
        "copies": {"substrate_location": 4},
        "completed": 2,
        "incomplete_ids": incomplete,
        "two_shapes_ids": {"substrate_location": ["11"]},
        "map_cells": 0,
        "types": 1,
        "cache_links": 0,
    }
    monkeypatch.setattr("backfield_cli.boundaries.restore_copies", lambda **_options: result)
    status = _run_restore_copies(Namespace(apply=applied, json=as_json))
    assert status == (1 if applied and incomplete else 0)
    report = capsys.readouterr().out
    if as_json:
        assert json.loads(report) == result
        return
    assert ("Start the older version now" in report) is (applied and not incomplete)
    assert ("The copies are not complete" in report) is (applied and bool(incomplete))
    assert ("--apply" in report) is not applied
    assert ("Correct these rows: 7, 9" in report) is bool(incomplete)
    assert "two different shapes" in report and "as it did then: 11" in report
