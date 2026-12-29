"""Spatial retrieval channel for locations: nearby point canonicals only.

Both sides must be points. Polygons and containment never count, so a city or
neighborhood never matches every point inside it.
"""

from __future__ import annotations

import math
from typing import Any

from backfield_db import StylebookLocationCanonical
from sqlalchemy import text
from sqlmodel import Session, select

from backfield_entities.geo.place_shape import unlinked_shape

PROXIMITY_RADIUS_METERS = 50.0
PROXIMITY_DEFAULT_LIMIT = 10

_EARTH_RADIUS_METERS = 6_371_008.8


def point_lon_lat(geometry_json: Any) -> tuple[float, float] | None:
    """``(lon, lat)`` for a GeoJSON Point; ``None`` for every other shape."""
    if not isinstance(geometry_json, dict):
        return None
    if str(geometry_json.get("type") or "") != "Point":
        return None
    coords = geometry_json.get("coordinates")
    if not isinstance(coords, (list, tuple)) or len(coords) < 2:
        return None
    try:
        lon, lat = float(coords[0]), float(coords[1])
    except (TypeError, ValueError):
        return None
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        return None
    return lon, lat


def haversine_meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1 = map(math.radians, a)
    lon2, lat2 = map(math.radians, b)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * _EARTH_RADIUS_METERS * math.asin(math.sqrt(h))


def _postgres_nearby(
    session: Session,
    *,
    stylebook_id: int,
    point: tuple[float, float],
    radius_m: float,
    limit: int,
    exclude_canonical_id: str | None,
) -> list[tuple[str, float]]:
    stmt = text(
        """
        WITH probe AS (
            SELECT ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography AS g
        )
        SELECT slc.id, ST_Distance(slc.geometry::geography, probe.g) AS meters
        FROM stylebook_location_canonical AS slc, probe
        WHERE slc.stylebook_id = :sid
          AND slc.status = 'active'
          AND slc.boundary_id IS NULL
          AND slc.geometry IS NOT NULL
          AND GeometryType(slc.geometry) = 'POINT'
          AND ST_DWithin(slc.geometry::geography, probe.g, :radius)
          AND (CAST(:exclude AS text) IS NULL OR slc.id <> CAST(:exclude AS text))
        ORDER BY meters, slc.id
        LIMIT :lim
        """
    )
    rows = session.execute(
        stmt,
        {
            "lon": point[0],
            "lat": point[1],
            "sid": stylebook_id,
            "radius": radius_m,
            "lim": limit,
            "exclude": exclude_canonical_id,
        },
    ).all()
    return [(str(row[0]), float(row[1] or 0.0)) for row in rows]


def _python_nearby(
    session: Session,
    *,
    stylebook_id: int,
    point: tuple[float, float],
    radius_m: float,
    limit: int,
    exclude_canonical_id: str | None,
) -> list[tuple[str, float]]:
    rows = session.exec(
        select(StylebookLocationCanonical).where(
            StylebookLocationCanonical.stylebook_id == stylebook_id,
            StylebookLocationCanonical.status == "active",
        )
    ).all()
    found: list[tuple[str, float]] = []
    for row in rows:
        if row.id is None or str(row.id) == exclude_canonical_id:
            continue
        other = point_lon_lat(unlinked_shape(row))
        if other is None:
            continue
        meters = haversine_meters(point, other)
        if meters <= radius_m:
            found.append((str(row.id), meters))
    found.sort(key=lambda item: (item[1], item[0]))
    return found[:limit]


def nearby_point_location_canonical_ids(
    session: Session,
    *,
    stylebook_id: int,
    geometry_json: Any,
    radius_m: float = PROXIMITY_RADIUS_METERS,
    limit: int = PROXIMITY_DEFAULT_LIMIT,
    exclude_canonical_id: str | None = None,
) -> list[tuple[str, float]]:
    """``(canonical_id, meters)`` for point canonicals within ``radius_m`` of a point."""
    point = point_lon_lat(geometry_json)
    if point is None:
        return []
    finder = _postgres_nearby if session.get_bind().dialect.name == "postgresql" else _python_nearby
    return finder(
        session,
        stylebook_id=stylebook_id,
        point=point,
        radius_m=radius_m,
        limit=limit,
        exclude_canonical_id=exclude_canonical_id,
    )


def _postgres_point_pairs(
    session: Session, *, stylebook_id: int, radius_m: float
) -> list[tuple[str, str, float]]:
    stmt = text(
        """
        SELECT a.id, b.id, ST_Distance(a.geometry::geography, b.geometry::geography)
        FROM stylebook_location_canonical AS a
        JOIN stylebook_location_canonical AS b
          ON a.stylebook_id = b.stylebook_id
         AND a.id < b.id
         AND ST_DWithin(a.geometry::geography, b.geometry::geography, :radius)
        WHERE a.stylebook_id = :sid
          AND a.status = 'active' AND b.status = 'active'
          AND a.boundary_id IS NULL AND b.boundary_id IS NULL
          AND a.geometry IS NOT NULL AND b.geometry IS NOT NULL
          AND GeometryType(a.geometry) = 'POINT' AND GeometryType(b.geometry) = 'POINT'
        """
    )
    rows = session.execute(stmt, {"sid": stylebook_id, "radius": radius_m}).all()
    return [(str(row[0]), str(row[1]), float(row[2] or 0.0)) for row in rows]


def _python_point_pairs(
    session: Session, *, stylebook_id: int, radius_m: float
) -> list[tuple[str, str, float]]:
    rows = session.exec(
        select(StylebookLocationCanonical).where(
            StylebookLocationCanonical.stylebook_id == stylebook_id,
            StylebookLocationCanonical.status == "active",
        )
    ).all()
    points = [
        (str(row.id), point)
        for row in rows
        if row.id is not None and (point := point_lon_lat(unlinked_shape(row))) is not None
    ]
    pairs: list[tuple[str, str, float]] = []
    for index, (left_id, left) in enumerate(points):
        for right_id, right in points[index + 1 :]:
            meters = haversine_meters(left, right)
            if meters <= radius_m:
                low, high = sorted((left_id, right_id))
                pairs.append((low, high, meters))
    return pairs


def isolated_point_pairs(
    session: Session,
    *,
    stylebook_id: int,
    radius_m: float = PROXIMITY_RADIUS_METERS,
) -> list[tuple[str, str, float]]:
    """Point canonical pairs within ``radius_m`` where neither point has any other neighbor.

    Dense spots (a mall, a downtown block, a geocoder's fallback point) hold many different
    places, so only lone pairs are worth asking about.
    """
    finder = (
        _postgres_point_pairs
        if session.get_bind().dialect.name == "postgresql"
        else _python_point_pairs
    )
    pairs = finder(session, stylebook_id=stylebook_id, radius_m=radius_m)
    neighbor_counts: dict[str, int] = {}
    for left_id, right_id, _meters in pairs:
        neighbor_counts[left_id] = neighbor_counts.get(left_id, 0) + 1
        neighbor_counts[right_id] = neighbor_counts.get(right_id, 0) + 1
    return sorted(
        (left_id, right_id, meters)
        for left_id, right_id, meters in pairs
        if neighbor_counts[left_id] == 1 and neighbor_counts[right_id] == 1
    )
