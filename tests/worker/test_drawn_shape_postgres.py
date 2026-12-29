"""A shape that an editor draws on a saved place stays when a later story names the place.

The shape is saved through the Stylebook API, and the stories through the worker, because the two
must agree on the mark that protects the shape.

These tests need ``BACKFIELD_DATABASE_URL_DIRECT`` pointing at PostgreSQL with PostGIS, migrated
to head.
"""

# ruff: noqa: F811

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from backfield_db import BackfieldProject, SubstrateLocation
from backfield_entities.entities.location.geometry_apply import (
    GEOMETRY_EDITORIAL_OVERRIDE_KEY,
    apply_canonical_geometry_to_substrates,
    mark_geometry_editorial_override,
)
from backfield_entities.geo.geometry_bind import assign_geojson_geometry
from backfield_entities.geo.place_shape import place_shape
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlmodel import select

from tests.project_helpers import dispose_test_engines  # noqa: F401 (autouse fixture)
from tests.worker.test_boundary_link_postgres import (
    _BOX,
    _OUTLINE,
    _abstained,
    _entry_for,
    _linked,
    _World,
    requires_postgres,
    world,  # noqa: F401 (fixture)
)
from tests.worker.test_linked_place_shape_postgres import (
    _record_of,
    client,  # noqa: F401 (fixture)
)

pytestmark = requires_postgres

_DRAWN = {
    "type": "Polygon",
    "coordinates": [[[-76.6, 39.2], [-76.5, 39.2], [-76.55, 39.3], [-76.6, 39.2]]],
}
_POINT = {"type": "Point", "coordinates": [-76.55, 39.05]}


def _draw(
    world: _World,
    client: TestClient,
    place: SubstrateLocation,
    shape: dict[str, Any] | None,
) -> None:
    project = world.session.get(BackfieldProject, world.project_id)
    assert project is not None
    response = client.patch(
        f"/v1/locations/{place.id}/geometry?project_slug={project.slug}",
        json={"geometry_json": shape},
    )
    assert response.status_code == 200, response.text
    assert response.json()["geometry_json"] == shape
    world.session.refresh(place)


def _is_marked(place: SubstrateLocation) -> bool:
    value = (place.source_details_json or {}).get(GEOMETRY_EDITORIAL_OVERRIDE_KEY)
    assert value is True or value is None
    return value is True


def _stored(world: _World, place: SubstrateLocation) -> tuple[Any, ...]:
    """Every column that describes the shape. The searches read ``geometry`` and the map cell."""
    wkt = world.session.exec(
        select(func.ST_AsText(SubstrateLocation.geometry)).where(SubstrateLocation.id == place.id)
    ).one()
    return (
        wkt,
        place.geometry_json,
        place.geometry_type,
        place.geometry_kind,
        place.boundary_id,
        place.h3_cell,
        place.h3_resolution,
    )


def _with_a_link(world: _World, place: SubstrateLocation) -> tuple[str, dict[str, Any]]:
    bucket, entry = world.geocode("city", "Baltimore, TL", city="Baltimore")
    assert entry["geocode"]["result"]["boundary_id"] is not None
    return bucket, entry


def _with_a_shape(world: _World, place: SubstrateLocation) -> tuple[str, dict[str, Any]]:
    return "areas.cities", _entry_for(place, _BOX)


def _with_no_shape(world: _World, place: SubstrateLocation) -> tuple[str, dict[str, Any]]:
    return "areas.cities", _entry_for(place, None)


def _with_no_boundary(world: _World, place: SubstrateLocation) -> tuple[str, dict[str, Any]]:
    return "areas.cities", _abstained(place, "abstained_no_boundary")


def _rejected(name: str = "Old Mill Annex") -> dict[str, Any]:
    """The geocoder found nothing. The entry has only a name, so its identity is always the same."""
    return {
        "id": "x",
        "location": name,
        "type": "place",
        "geocoded": False,
        "reason": "no result",
    }


_Story = Callable[[_World, SubstrateLocation], tuple[str, dict[str, Any]]]


@pytest.mark.parametrize("story", [_with_a_link, _with_a_shape, _with_no_shape, _with_no_boundary])
def test_a_drawn_shape_stays(world: _World, client: TestClient, story: _Story) -> None:
    place = _linked(world)
    _draw(world, client, place, _DRAWN)
    before = _stored(world, place)
    assert before[1] == _DRAWN
    assert place.boundary_id is None
    for _ in range(2):
        assert world.save(*story(world, place)).id == place.id
        assert _stored(world, place) == before


def test_a_drawn_rectangle_is_not_taken_for_a_box_of_a_provider(
    world: _World, client: TestClient
) -> None:
    place = _linked(world)
    _draw(world, client, place, _BOX)
    assert place.geometry_kind == "caller_box"
    for shape in (_BOX, _OUTLINE):
        assert world.save("areas.cities", _entry_for(place, shape)).id == place.id
        assert (place.geometry_json, place.geometry_kind) == (_BOX, "caller_box")


@pytest.mark.parametrize("story", [_with_a_link, _with_a_shape])
def test_a_place_that_no_editor_changed_gets_the_new_result(
    world: _World, client: TestClient, story: _Story
) -> None:
    place = _linked(world)
    world.save("areas.cities", _entry_for(place, _OUTLINE))
    assert place.geometry_json == _OUTLINE
    bucket, entry = story(world, place)
    assert world.save(bucket, entry).id == place.id
    if story is _with_a_link:
        assert place.boundary_id == entry["geocode"]["result"]["boundary_id"]
        assert place.geometry_json is None
    else:
        assert place.geometry_json == _BOX


@pytest.mark.parametrize("linked", [True, False])
def test_a_save_of_the_same_shape_does_not_protect_it(
    world: _World, client: TestClient, linked: bool
) -> None:
    place = _linked(world)
    if not linked:
        world.save("areas.cities", _entry_for(place, _OUTLINE))
    assert (place.boundary_id is not None) is linked
    _draw(world, client, place, place_shape(world.session, place))
    assert not _is_marked(place)
    world.save("areas.cities", _entry_for(place, _BOX))
    assert place.geometry_json == _BOX


def test_a_save_of_the_same_shape_does_not_end_the_protection(
    world: _World, client: TestClient
) -> None:
    place = _linked(world)
    _draw(world, client, place, _DRAWN)
    _draw(world, client, place, _DRAWN)
    assert world.save("areas.cities", _entry_for(place, _BOX)).id == place.id
    assert place.geometry_json == _DRAWN


def test_a_cleared_shape_gives_the_place_back_to_the_geocoder(
    world: _World, client: TestClient
) -> None:
    place = _linked(world)
    _draw(world, client, place, _DRAWN)
    _draw(world, client, place, None)
    assert not _is_marked(place)
    world.save("areas.cities", _entry_for(place, _BOX))
    assert place.geometry_json == _BOX
    # The geocoder's shape is not protected either.
    world.save("areas.cities", _entry_for(place, _OUTLINE))
    assert place.geometry_json == _OUTLINE


def test_a_cleared_shape_of_the_record_gives_the_place_back(
    world: _World, client: TestClient
) -> None:
    """The other way to protect a place is to apply the shape of its Stylebook record."""
    place = _linked(world)
    record = _record_of(world, place)
    apply_canonical_geometry_to_substrates(
        world.session,
        canon=record,
        substrate_ids=[int(place.id)],  # type: ignore[arg-type]
        visible_project_ids=[world.project_id],
    )
    assert _is_marked(place)
    _draw(world, client, place, None)
    assert not _is_marked(place)
    assert world.save("areas.cities", _entry_for(place, _BOX)).id == place.id
    assert place.geometry_json == _BOX


def test_a_mark_with_no_shape_protects_nothing(world: _World) -> None:
    """An older version kept the mark when an editor cleared an applied shape."""
    place = _linked(world)
    mark_geometry_editorial_override(place)
    place.boundary_id = place.geometry_type = place.geometry_kind = None
    world.session.flush()
    world.save("areas.cities", _entry_for(place, _BOX))
    assert place.geometry_json == _BOX
    assert not _is_marked(place)


def test_a_rejection_does_not_remove_a_drawn_shape(world: _World, client: TestClient) -> None:
    """The editor draws the place because the geocoder cannot find it, and it fails again."""
    place = world.save("needs_review", _rejected())
    assert place_shape(world.session, place) is None
    _draw(world, client, place, _POINT)
    place.formatted_address = "1 Old Mill Road"  # the editor's form saves it with the shape
    world.session.flush()
    before = _stored(world, place)
    for _ in range(2):
        assert world.save("needs_review", _rejected()).id == place.id
        assert _stored(world, place) == before
        assert _is_marked(place)
    assert place.formatted_address == "1 Old Mill Road"
    assert place.status == "needs_review"


def test_a_rejection_removes_a_shape_that_no_editor_chose(world: _World) -> None:
    place = world.save("needs_review", _rejected())
    assign_geojson_geometry(world.session, place, _POINT)
    world.session.flush()
    assert None not in (_stored(world, place)[0], place.h3_cell)
    assert world.save("needs_review", _rejected()).id == place.id
    assert set(_stored(world, place)) == {None}
