"""GeoJSON → WKT / PostGIS bind helpers."""

from __future__ import annotations

import pytest
from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    BackfieldWorkspace,
    Stylebook,
    StylebookLocationCanonical,
    SubstrateLocation,
)
from backfield_entities.geo.geometry_bind import (
    GeometryBindError,
    assign_geojson_geometry,
    geojson_to_wkt,
    geometry_is_geography_safe,
    normalize_geojson_type,
)
from sqlmodel import Session, SQLModel, create_engine

ROUTE_W_MULTIPOLYGON: dict = {
    "type": "MultiPolygon",
    "coordinates": [
        [
            [
                [-92.1805, 38.5943],
                [-92.1708, 38.5943],
                [-92.1708, 38.5977],
                [-92.1805, 38.5977],
                [-92.1805, 38.5943],
            ]
        ]
    ],
}


def _seed_project(session: Session, *, slug_suffix: str) -> tuple[int, int]:
    org = BackfieldOrganization(name="Org", slug=f"org-{slug_suffix}")
    session.add(org)
    session.commit()
    session.refresh(org)
    org_id = int(org.id)  # type: ignore[arg-type]
    sb = Stylebook(
        organization_id=org_id,
        slug="default",
        name="Default",
        is_default=True,
    )
    session.add(sb)
    session.commit()
    session.refresh(sb)
    sb_id = int(sb.id)  # type: ignore[arg-type]
    ws = BackfieldWorkspace(
        organization_id=org_id,
        stylebook_id=sb_id,
        name="WS",
        slug="ws",
    )
    session.add(ws)
    session.commit()
    session.refresh(ws)
    proj = BackfieldProject(
        organization_id=org_id,
        workspace_id=int(ws.id),  # type: ignore[arg-type]
        stylebook_id=sb_id,
        name="P",
        slug="p",
    )
    session.add(proj)
    session.commit()
    session.refresh(proj)
    return sb_id, int(proj.id)  # type: ignore[arg-type]


def test_normalize_geojson_type_preserves_multipolygon() -> None:
    # ``str.title()`` turns MultiPolygon into Multipolygon — that must never gate WKT.
    assert normalize_geojson_type("MultiPolygon") == "MultiPolygon"
    assert normalize_geojson_type("multipolygon") == "MultiPolygon"
    assert normalize_geojson_type("LineString") == "LineString"
    assert normalize_geojson_type("linestring") == "LineString"


def test_geojson_to_wkt_multipolygon() -> None:
    wkt = geojson_to_wkt(ROUTE_W_MULTIPOLYGON)
    assert wkt is not None
    assert wkt.startswith("MULTIPOLYGON ((")
    assert "-92.1805 38.5943" in wkt


def test_geojson_to_wkt_linestring() -> None:
    wkt = geojson_to_wkt(
        {
            "type": "LineString",
            "coordinates": [[-92.18, 38.59], [-92.17, 38.60]],
        }
    )
    assert wkt is not None
    assert wkt.startswith("LINESTRING (")
    assert "-92.18 38.59" in wkt
    assert "-92.17 38.6" in wkt


def test_assign_geojson_geometry_writes_postgis_for_multipolygon() -> None:
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        _sb_id, project_id = _seed_project(session, slug_suffix="mp")
        loc = SubstrateLocation(
            project_id=project_id,
            name="Route W",
            normalized_name="route w",
            location_type="street_road",
            identity_fingerprint="fp-route-w",
            geometry_json={"type": "Point", "coordinates": [-92.0, 38.0]},
            geometry="POINT (-92.0 38.0)",
            geometry_type="Point",
        )
        session.add(loc)
        session.commit()
        session.refresh(loc)

        assign_geojson_geometry(session, loc, ROUTE_W_MULTIPOLYGON)
        session.add(loc)
        session.commit()
        session.refresh(loc)

        assert loc.geometry_json == ROUTE_W_MULTIPOLYGON
        assert loc.geometry_type == "MultiPolygon"
        assert loc.geometry is not None
        assert str(loc.geometry).startswith("MULTIPOLYGON")
        assert loc.h3_cell is not None
        assert loc.h3_resolution == 8


def test_assign_geojson_geometry_rejects_unconvertible_shape() -> None:
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        sb_id, _project_id = _seed_project(session, slug_suffix="bad")
        row = StylebookLocationCanonical(
            stylebook_id=sb_id,
            label="Bad",
            slug="bad",
            location_type="street_road",
            primary_substrate_location_id=None,
            status="active",
            geometry="POINT (0 0)",
            geometry_json={"type": "Point", "coordinates": [0, 0]},
            geometry_type="Point",
        )
        session.add(row)
        session.commit()
        with pytest.raises(GeometryBindError):
            assign_geojson_geometry(
                session,
                row,
                {"type": "MultiPolygon", "coordinates": []},
            )
        # Prior PostGIS must remain — never half-update GeoJSON while clearing geometry.
        session.refresh(row)
        assert row.geometry is not None
        assert row.geometry_json == {"type": "Point", "coordinates": [0, 0]}


WORLD_BOX_POLYGON: dict = {
    "type": "Polygon",
    "coordinates": [
        [[-180.0, -90.0], [180.0, -90.0], [180.0, 90.0], [-180.0, 90.0], [-180.0, -90.0]]
    ],
}


def test_world_sized_polygon_is_not_geography_safe() -> None:
    assert geometry_is_geography_safe(WORLD_BOX_POLYGON) is False


def test_world_sized_polygon_inside_multipolygon_is_not_geography_safe() -> None:
    multi = {"type": "MultiPolygon", "coordinates": [WORLD_BOX_POLYGON["coordinates"]]}
    assert geometry_is_geography_safe(multi) is False


def test_ordinary_geometries_are_geography_safe() -> None:
    assert geometry_is_geography_safe(ROUTE_W_MULTIPOLYGON) is True
    assert geometry_is_geography_safe({"type": "Point", "coordinates": [-92.1, 38.6]}) is True


def test_assign_geojson_geometry_rejects_world_sized_polygon() -> None:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        row = SubstrateLocation(project_id=1, name="Moon", normalized_name="moon")
        with pytest.raises(GeometryBindError):
            assign_geojson_geometry(session, row, WORLD_BOX_POLYGON)
