"""Convert GeoJSON to a dialect-appropriate bind value for location PostGIS columns."""

from __future__ import annotations

from itertools import pairwise
from typing import Any, Protocol

from backfield_entities.geo.geometry_kind import (
    geometry_kind_for_stored,
    kind_fits_shape,
    normalize_geometry_kind,
)
from backfield_entities.geo.h3_index import apply_h3_fields
from sqlmodel import Session

# ``str.title()`` mangles camelCase GeoJSON types (``MultiPolygon`` → ``Multipolygon``).
_GEOJSON_TYPE_BY_KEY: dict[str, str] = {
    "point": "Point",
    "multipoint": "MultiPoint",
    "linestring": "LineString",
    "multilinestring": "MultiLineString",
    "polygon": "Polygon",
    "multipolygon": "MultiPolygon",
}


class HasLocationGeometry(Protocol):
    geometry: object | None
    geometry_json: dict | None
    geometry_type: str | None
    h3_cell: str | None
    h3_resolution: int | None


class GeometryBindError(ValueError):
    """GeoJSON was provided but could not be converted to a PostGIS bind value."""


def normalize_geojson_type(raw: object | None) -> str | None:
    """Return the canonical GeoJSON geometry type, or ``None`` when unrecognized."""
    if not isinstance(raw, str):
        return None
    key = raw.strip().lower().replace("_", "").replace(" ", "")
    return _GEOJSON_TYPE_BY_KEY.get(key)


def _coord_pair_wkt(pair: Any) -> str | None:
    if not isinstance(pair, (list, tuple)) or len(pair) < 2:
        return None
    lon, lat = float(pair[0]), float(pair[1])
    return f"{lon} {lat}"


def _ring_coords_wkt(ring: Any) -> str | None:
    if not isinstance(ring, list) or not ring:
        return None
    pts: list[str] = []
    for pair in ring:
        wkt_pair = _coord_pair_wkt(pair)
        if not wkt_pair:
            return None
        pts.append(wkt_pair)
    if len(pts) < 3:
        return None
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    return ", ".join(pts)


def geojson_to_wkt(geometry_json: dict[str, Any]) -> str | None:
    """Return WKT for a GeoJSON geometry, or ``None`` when the shape is invalid."""
    gtype = normalize_geojson_type(geometry_json.get("type"))
    if gtype is None:
        return None
    coords = geometry_json.get("coordinates")

    try:
        if gtype == "Point":
            pair = _coord_pair_wkt(coords)
            if not pair:
                return None
            return f"POINT ({pair})"

        if gtype == "MultiPoint":
            if not isinstance(coords, list) or not coords:
                return None
            parts: list[str] = []
            for pair in coords:
                wkt_pair = _coord_pair_wkt(pair)
                if not wkt_pair:
                    return None
                parts.append(f"({wkt_pair})")
            return "MULTIPOINT (" + ", ".join(parts) + ")"

        if gtype == "LineString":
            if not isinstance(coords, list) or len(coords) < 2:
                return None
            pts: list[str] = []
            for pair in coords:
                wkt_pair = _coord_pair_wkt(pair)
                if not wkt_pair:
                    return None
                pts.append(wkt_pair)
            return "LINESTRING (" + ", ".join(pts) + ")"

        if gtype == "MultiLineString":
            if not isinstance(coords, list) or not coords:
                return None
            lines: list[str] = []
            for line in coords:
                if not isinstance(line, list) or len(line) < 2:
                    return None
                pts = []
                for pair in line:
                    wkt_pair = _coord_pair_wkt(pair)
                    if not wkt_pair:
                        return None
                    pts.append(wkt_pair)
                lines.append("(" + ", ".join(pts) + ")")
            return "MULTILINESTRING (" + ", ".join(lines) + ")"

        if gtype == "Polygon":
            if not isinstance(coords, list) or not coords:
                return None
            rings_wkt: list[str] = []
            for ring in coords:
                ring_wkt = _ring_coords_wkt(ring)
                if not ring_wkt:
                    return None
                rings_wkt.append(f"({ring_wkt})")
            return "POLYGON (" + ", ".join(rings_wkt) + ")"

        if gtype == "MultiPolygon":
            if not isinstance(coords, list) or not coords:
                return None
            polys: list[str] = []
            for poly in coords:
                if not isinstance(poly, list) or not poly:
                    return None
                rings_wkt = []
                for ring in poly:
                    ring_wkt = _ring_coords_wkt(ring)
                    if not ring_wkt:
                        return None
                    rings_wkt.append(f"({ring_wkt})")
                polys.append("(" + ", ".join(rings_wkt) + ")")
            return "MULTIPOLYGON (" + ", ".join(polys) + ")"
    except Exception:
        return None

    return None


# PostGIS geography edges are great-circle arcs, so an edge spanning half the globe (for example
# a whole-world bounding box) is ambiguous and makes the geography index reject the insert.
_MAX_GEOGRAPHY_EDGE_DEGREES = 180.0


def _is_position(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) >= 2
        and all(isinstance(n, (int, float)) for n in value[:2])
    )


def _has_antipodal_edge(coords: Any) -> bool:
    """True when any consecutive vertex pair spans 180 degrees or more of longitude."""
    if not isinstance(coords, (list, tuple)):
        return False
    if coords and all(_is_position(item) for item in coords):
        return any(
            abs(float(a[0]) - float(b[0])) >= _MAX_GEOGRAPHY_EDGE_DEGREES
            or abs(float(a[1]) - float(b[1])) >= _MAX_GEOGRAPHY_EDGE_DEGREES
            for a, b in pairwise(coords)
        )
    return any(_has_antipodal_edge(item) for item in coords)


def geometry_is_geography_safe(geometry_json: dict[str, Any]) -> bool:
    """False for shapes with an edge too long for PostGIS geography (e.g. a world-sized box)."""
    return not _has_antipodal_edge(geometry_json.get("coordinates"))


def geometry_bind_value(session: Session, geometry_json: dict[str, Any]) -> object | None:
    """Return a dialect-appropriate bind value for a location ``geometry`` column.

    SQLite tests store ``geometry`` as plain text and cannot bind GeoAlchemy elements.
    Postgres uses true PostGIS geometry via GeoAlchemy's ``WKTElement``.
    """
    if not geometry_is_geography_safe(geometry_json):
        return None
    wkt = geojson_to_wkt(geometry_json)
    if not wkt:
        return None

    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        from geoalchemy2.elements import WKTElement

        return WKTElement(wkt, srid=4326)

    return wkt


def assign_geojson_geometry(
    session: Session,
    row: HasLocationGeometry,
    geometry_json: dict[str, Any] | None,
    *,
    geometry_kind: str | None = None,
) -> None:
    """Write a new shape (GeoJSON, PostGIS, type, H3) onto a canonical or saved-place row.

    When ``geometry_json`` is provided it must convert to a PostGIS bind value; otherwise
    this raises :class:`GeometryBindError` so callers never leave GeoJSON/H3 updated while
    ``geometry`` is cleared (article geo-search keys off PostGIS).

    ``geometry_kind`` is the caller's label (for example ``caller_box`` on the editor
    path). It must fit the shape, or this raises :class:`GeometryBindError`. When the
    caller passes None, the kind is derived from the shape alone.

    The row's link to a stored boundary is cleared, because a search reads the link and not the
    shape. A caller that keeps or copies a linked shape uses
    :func:`assign_geojson_geometry_exact_kind`.
    """
    _assign_geometry(session, row, geometry_json, geometry_kind=geometry_kind, derive_kind=True)


def assign_geojson_geometry_exact_kind(
    session: Session,
    row: HasLocationGeometry,
    geometry_json: dict[str, Any] | None,
    *,
    kind: str | None,
    boundary_id: int | None,
    cell: tuple[str | None, int | None] | None = None,
) -> None:
    """Write GeoJSON and PostGIS like :func:`assign_geojson_geometry`, but write ``kind`` as given.

    Use this when the caller already decided the kind by provenance policy. A None ``kind``
    is written as NULL. It is never derived from the shape. A non-None ``kind`` must fit the
    shape, or this raises :class:`GeometryBindError` before any field is written.

    ``boundary_id`` is the stored boundary whose outline this shape is, or None. It has no
    default, so each caller decides it. A linked row gets the link, the type, the kind, and the
    map cell. It does not get the shape, which stays in the boundary store (``geo/place_shape.py``).

    ``cell`` is the map cell of the shape and its resolution, from ``apply_h3_fields``. A caller
    that gives one shape to many rows computes it once.
    """
    if geometry_json is None and kind is not None:
        # A kind with no geometry would be dropped by the clearing branch. Refuse it instead.
        raise GeometryBindError("a geometry kind needs a geometry")
    _assign_geometry(
        session,
        row,
        geometry_json,
        geometry_kind=kind,
        derive_kind=False,
        boundary_id=boundary_id,
        cell=cell,
    )


def _set_boundary_link(row: HasLocationGeometry, boundary_id: int | None) -> None:
    """Set the link. Some callers clear the shape of an object that has no link field."""
    if boundary_id is not None or hasattr(row, "boundary_id"):
        setattr(row, "boundary_id", boundary_id)  # noqa: B010 (not part of the protocol)


def _assign_geometry(
    session: Session,
    row: HasLocationGeometry,
    geometry_json: dict[str, Any] | None,
    *,
    geometry_kind: str | None,
    derive_kind: bool,
    boundary_id: int | None = None,
    cell: tuple[str | None, int | None] | None = None,
) -> None:
    if geometry_json is None:
        row.geometry_json = None
        row.geometry = None
        row.geometry_type = None
        row.geometry_kind = None
        _set_boundary_link(row, None)
        row.h3_cell = None
        row.h3_resolution = None
        return

    copied = dict(geometry_json)
    # The outline of a stored boundary comes from PostGIS, and the row does not get it.
    bind = geometry_bind_value(session, copied) if boundary_id is None else None
    if boundary_id is None and bind is None:
        raise GeometryBindError(
            f"Could not convert GeoJSON to PostGIS geometry (type={copied.get('type')!r})."
        )

    # Validate everything before the first write, so a rejected call leaves the row as it was.
    kind = geometry_kind_for_stored(None, copied) if derive_kind else None
    if geometry_kind is not None:
        explicit = normalize_geometry_kind(geometry_kind)
        if explicit is None or not kind_fits_shape(explicit, copied):
            raise GeometryBindError(
                f"Geometry kind {geometry_kind!r} does not fit a {copied.get('type')!r} shape."
            )
        kind = explicit

    row.geometry_json = copied if boundary_id is None else None
    gt = normalize_geojson_type(copied.get("type")) or copied.get("type")
    row.geometry_type = str(gt) if gt else None
    row.geometry = bind
    row.geometry_kind = kind
    _set_boundary_link(row, boundary_id)
    row.h3_cell, row.h3_resolution = cell or apply_h3_fields(geometry_json=copied)
