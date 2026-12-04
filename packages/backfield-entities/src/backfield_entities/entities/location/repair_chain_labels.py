"""Repair chain venues saved without a street address in their name.

``Starbucks, Chicago, IL`` for ten different stores gives ten canonicals that look like
duplicates. A venue is treated as a chain when rows with the same name in the same city sit at
four or more places at least 500 meters apart. Fewer than that is usually one venue found by
several addresses (a campus, a hospital), so those are left alone. Each branch that has a street
address with a house number is renamed ``Starbucks, 5807 S. Western Ave., Chicago, IL`` and
moved to the canonical for that name.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict

from backfield_db import SubstrateLocation
from sqlmodel import Session, col, select

from backfield_entities.canonical.jurisdiction import place_extract_components_from_entry
from backfield_entities.entities.location.repair_area_labels import (
    AreaLabelRepairResult,
    apply_row_renames,
)
from backfield_entities.text.match_normalize import match_fold_key

CHAIN_LOCATION_TYPES: tuple[str, ...] = ("place", "point")
MIN_SEPARATE_BRANCH_LOCATIONS = 4
SAME_BRANCH_RADIUS_METERS = 500.0
_EARTH_RADIUS_METERS = 6_371_000.0

_HOUSE_NUMBER_RE = re.compile(r"^\s*(\d+(?:[-\u2013]\d+)?)\b")

# (venue key, city key, state) identifies the same venue name within one project and city.
_ChainKey = tuple[int, str, str, str]


def _house_number(address: str) -> str:
    match = _HOUSE_NUMBER_RE.match(address)
    return match.group(1) if match else ""


def _branch_parts(location: SubstrateLocation) -> tuple[str, str, str, str] | None:
    """Return ``(venue, street, city, state)`` for a row with a numbered street address."""
    components = place_extract_components_from_entry(location, None)
    address = components.get("address")
    street = address.strip() if isinstance(address, str) else ""
    venue = str(location.name or "").split(",")[0].strip()
    city = str(components.get("city") or "").strip()
    state = components.get("state")
    abbr = str(state.get("abbr") or "").strip().upper() if isinstance(state, dict) else ""
    if not (_house_number(street) and venue and city and abbr) or _house_number(venue):
        return None
    return venue, street, city, abbr


def _point(location: SubstrateLocation) -> tuple[float, float] | None:
    geometry = location.geometry_json
    if not isinstance(geometry, dict) or geometry.get("type") != "Point":
        return None
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list) or len(coordinates) < 2:
        return None
    return float(coordinates[0]), float(coordinates[1])


def _distance_meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    half_chord = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * _EARTH_RADIUS_METERS * math.asin(math.sqrt(half_chord))


def _separate_location_count(points: list[tuple[float, float]]) -> int:
    """Count places that are more than ``SAME_BRANCH_RADIUS_METERS`` from each other."""
    clusters: list[tuple[float, float]] = []
    for point in points:
        if all(_distance_meters(center, point) > SAME_BRANCH_RADIUS_METERS for center in clusters):
            clusters.append(point)
    return len(clusters)


def chain_branch_label(venue: str, street: str, city: str, state: str) -> str:
    return f"{venue}, {street}, {city}, {state}"


def _chain_rename_candidates(
    session: Session, *, project_id: int | None, exclude_venues: frozenset[str]
) -> list[tuple[SubstrateLocation, str]]:
    query = select(SubstrateLocation).where(
        col(SubstrateLocation.location_type).in_(CHAIN_LOCATION_TYPES)
    )
    if project_id is not None:
        query = query.where(col(SubstrateLocation.project_id) == project_id)
    branches: dict[_ChainKey, list[tuple[SubstrateLocation, str]]] = defaultdict(list)
    for location in session.exec(query.order_by(col(SubstrateLocation.id))).all():
        parts = _branch_parts(location)
        if parts is None:
            continue
        venue, street, city, state = parts
        if match_fold_key(venue) in exclude_venues:
            continue
        key = (int(location.project_id), match_fold_key(venue), match_fold_key(city), state)
        branches[key].append((location, chain_branch_label(venue, street, city, state)))

    renames: list[tuple[SubstrateLocation, str]] = []
    for rows in branches.values():
        points = [point for row, _label in rows if (point := _point(row)) is not None]
        if _separate_location_count(points) < MIN_SEPARATE_BRANCH_LOCATIONS:
            continue
        renames.extend((row, label) for row, label in rows if row.name != label)
    return renames


def repair_chain_venue_labels(
    session: Session,
    *,
    project_id: int | None = None,
    exclude_venues: tuple[str, ...] = (),
    dry_run: bool = True,
) -> AreaLabelRepairResult:
    """Give each chain branch a name with its street address, and its own canonical.

    ``exclude_venues`` names large single venues (a campus, a convention center) that the
    spread of their addresses makes look like a chain.
    """
    excluded = frozenset(match_fold_key(name) for name in exclude_venues)
    return apply_row_renames(
        session,
        _chain_rename_candidates(session, project_id=project_id, exclude_venues=excluded),
        dry_run=dry_run,
        # The geocoder's match for a chain is often one generic canonical for every branch.
        trust_stylebook_match=False,
    )
