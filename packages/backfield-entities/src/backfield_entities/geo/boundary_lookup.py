"""Find the stored boundary that a place name stands for.

The geocode agent asks this module before it asks any geocoder. The answer is one boundary or
none. A name that fits several boundaries gives none, because a wrong link gives a wrong search
result: search reads the link and not the shape (``geo/boundary_match.py``).

``docs/architecture/boundary-containment.md`` describes the rules.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from backfield_db import BackfieldProject
from backfield_db.boundary_models import (
    BackfieldBoundary,
    BackfieldBoundaryLayer,
    BackfieldBoundaryOverlap,
)
from backfield_entities.geo.boundary_layers import layer_visible_to
from pydantic import BaseModel
from sqlalchemy import and_, func, or_
from sqlmodel import Session, col, select

UNIT_STATE = "state"
UNIT_COUNTY = "county"
UNIT_CITY = "city"
UNIT_CDP = "cdp"
UNIT_NEIGHBORHOOD = "neighborhood"

#: The stored boundaries are all in the United States, and the store has no country column. A
#: place in another country never matches, so Maryland County in Liberia is not Maryland.
_STORE_COUNTRY = "US"

#: What a county-level unit is called. The stored name has the word ("Carroll County").
_COUNTY_WORDS = ("county", "parish", "borough", "census area", "municipality", "municipio")
#: Legal descriptions at the end of a stored place name ("Mount Airy town", "Towson CDP").
_PLACE_DESCRIPTION = re.compile(r" (?:city|town|village|borough|municipality|cdp)$", re.IGNORECASE)
_ABBREVIATIONS = {"st": "saint", "ste": "sainte", "mt": "mount", "ft": "fort"}


class BoundaryLookupStatus(StrEnum):
    linked = "linked"
    not_found = "not_found"
    ambiguous = "ambiguous"


class BoundaryLink(BaseModel):
    """The boundary that a place stands for.

    ``reference`` identifies the unit by source, type, and source id. It stays the same when a
    new vintage is loaded, and ``boundary_id`` does not.
    """

    boundary_id: int
    reference: str
    name: str
    label: str


@dataclass(frozen=True)
class BoundaryLookup:
    status: BoundaryLookupStatus
    link: BoundaryLink | None = None


_NOT_FOUND = BoundaryLookup(BoundaryLookupStatus.not_found)
_AMBIGUOUS = BoundaryLookup(BoundaryLookupStatus.ambiguous)


@dataclass(frozen=True)
class _Unit:
    id: int
    unit_type: str
    external_id: str
    name: str
    source: str


def fold_place_name(name: str) -> str:
    """A comparable form: no case, accents, or punctuation, and ``St.`` as ``saint``."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    # An apostrophe joins ("Mary's" and "Marys"), and a curly one is already gone here. Other
    # punctuation separates.
    words = re.sub(r"[^a-z0-9]+", " ", plain.replace("'", "").lower()).split()
    return " ".join(_ABBREVIATIONS.get(word, word) for word in words)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _component_name(components: Mapping[str, Any], key: str) -> str:
    value = components.get(key)
    if isinstance(value, Mapping):
        return _text(value.get("name"))
    return _text(value)


def _component_abbr(components: Mapping[str, Any], key: str) -> str:
    value = components.get(key)
    return _text(value.get("abbr")).upper() if isinstance(value, Mapping) else ""


def _visible_units(
    session: Session,
    organization_id: int,
    unit_types: Sequence[str],
    *,
    inside_id: int | None = None,
) -> list[_Unit]:
    """Visible boundaries of the types, newest vintage first, without their shapes."""
    boundary_id = col(BackfieldBoundary.id)
    statement = (
        select(
            BackfieldBoundary.id,
            BackfieldBoundary.unit_type,
            BackfieldBoundary.external_id,
            BackfieldBoundary.name,
            BackfieldBoundaryLayer.source,
        )
        .join(BackfieldBoundaryLayer, col(BackfieldBoundaryLayer.id) == BackfieldBoundary.layer_id)
        .where(col(BackfieldBoundary.unit_type).in_(unit_types), layer_visible_to(organization_id))
        .order_by(col(BackfieldBoundaryLayer.vintage_year).desc(), boundary_id)
    )
    if inside_id is not None:
        first = col(BackfieldBoundaryOverlap.boundary_a_id)
        second = col(BackfieldBoundaryOverlap.boundary_b_id)
        statement = statement.join(
            BackfieldBoundaryOverlap,
            or_(
                and_(
                    first == boundary_id,
                    second == inside_id,
                    col(BackfieldBoundaryOverlap.a_inside_b),
                ),
                and_(
                    second == boundary_id,
                    first == inside_id,
                    col(BackfieldBoundaryOverlap.b_inside_a),
                ),
            ),
        )
    return [_Unit(int(row[0]), *map(str, row[1:])) for row in session.execute(statement).all()]


def _overlaps(session: Session, unit: _Unit, other_id: int) -> bool:
    low, high = sorted((unit.id, other_id))
    return session.get(BackfieldBoundaryOverlap, (low, high)) is not None


def _find_state(session: Session, organization_id: int, name: str) -> _Unit | None:
    """The newest state with this name.

    Every other unit is looked up inside it. Overlaps never join two vintages, so one lookup
    uses one vintage.
    """
    wanted = fold_place_name(name)
    if not wanted:
        return None
    for unit in _visible_units(session, organization_id, (UNIT_STATE,)):
        if fold_place_name(unit.name) == wanted:
            return unit
    return None


def _match_counties(units: Sequence[_Unit], name: str) -> list[_Unit]:
    """Counties with this full name, else with this name and a county word after it.

    "Baltimore" gives Baltimore County. It never gives Baltimore city, which the Census Bureau
    also lists as a county, unless the text says "Baltimore city".
    """
    wanted = fold_place_name(name)
    if not wanted:
        return []
    exact = [unit for unit in units if fold_place_name(unit.name) == wanted]
    if exact:
        return exact
    with_word = {f"{wanted} {word}" for word in _COUNTY_WORDS}
    return [unit for unit in units if fold_place_name(unit.name) in with_word]


def _match_places(units: Sequence[_Unit], name: str) -> list[_Unit]:
    """Cities, towns, and Census designated places with this name, with or without its suffix."""
    wanted = fold_place_name(name)
    if not wanted:
        return []
    return [
        unit
        for unit in units
        if wanted in (full := fold_place_name(unit.name), _PLACE_DESCRIPTION.sub("", full))
    ]


def _narrow_places(session: Session, places: list[_Unit], county: _Unit | None) -> list[_Unit]:
    """Choose among places that share a name: by county, then a city before a CDP.

    The county only breaks a tie. An extracted county is often wrong, so it never rejects a
    single match.
    """
    if len(places) > 1 and county is not None:
        places = [p for p in places if _overlaps(session, p, county.id)] or places
    if len(places) > 1:
        places = [p for p in places if p.unit_type == UNIT_CITY] or places
    return places


def _short_name(unit: _Unit) -> str:
    if unit.unit_type in (UNIT_CITY, UNIT_CDP):
        return _PLACE_DESCRIPTION.sub("", unit.name)
    return unit.name


def _answer(units: Sequence[_Unit], *containers: str) -> BoundaryLookup:
    if not units:
        return _NOT_FOUND
    if len(units) > 1:
        return _AMBIGUOUS
    unit = units[0]
    label = ", ".join([_short_name(unit), *(c for c in containers if c), "USA"])
    return BoundaryLookup(
        BoundaryLookupStatus.linked,
        BoundaryLink(
            boundary_id=unit.id,
            reference=f"boundary:{unit.source}:{unit.unit_type}:{unit.external_id}",
            name=unit.name,
            label=label,
        ),
    )


def find_place_boundary(
    session: Session,
    *,
    organization_id: int,
    location_type: str,
    location_text: str,
    components: Mapping[str, Any] | None,
) -> BoundaryLookup:
    """The boundary that an extracted place stands for, chosen by its ``location_type``.

    A county, city, or neighborhood needs a state, because the same name is in many states. A
    neighborhood also needs its city. The type decides the unit: the city of Baltimore and
    Baltimore County share a name, and the shapes are never compared to tell them apart.
    """
    comps = components if isinstance(components, Mapping) else {}
    kind = location_type.strip().lower()
    if kind not in (UNIT_STATE, UNIT_COUNTY, UNIT_CITY, UNIT_NEIGHBORHOOD):
        return _NOT_FOUND
    if _component_abbr(comps, "country") not in ("", _STORE_COUNTRY):
        return _NOT_FOUND

    text = location_text.strip()
    state_name = _component_name(comps, "state") or (text if kind == UNIT_STATE else "")
    state = _find_state(session, organization_id, state_name)
    if state is None:
        return _NOT_FOUND
    if kind == UNIT_STATE:
        return _answer([state])
    state_label = _component_abbr(comps, "state") or state.name

    head = text.split(",")[0]
    counties = _visible_units(session, organization_id, (UNIT_COUNTY,), inside_id=state.id)
    if kind == UNIT_COUNTY:
        return _answer(
            _match_counties(counties, _component_name(comps, "county") or head), state_label
        )

    in_county = _match_counties(counties, _component_name(comps, "county"))
    county = in_county[0] if len(in_county) == 1 else None
    city_name = _component_name(comps, "city") or (head if kind == UNIT_CITY else "")
    places = _narrow_places(
        session,
        _match_places(
            _visible_units(session, organization_id, (UNIT_CITY, UNIT_CDP), inside_id=state.id),
            city_name,
        ),
        county,
    )
    if kind == UNIT_CITY:
        return _answer(places, state_label)

    if len(places) != 1:
        return _AMBIGUOUS if places else _NOT_FOUND
    city = places[0]
    wanted = fold_place_name(_component_name(comps, "neighborhood") or head)
    neighborhoods = _visible_units(
        session, organization_id, (UNIT_NEIGHBORHOOD,), inside_id=city.id
    )
    return _answer(
        [unit for unit in neighborhoods if wanted and fold_place_name(unit.name) == wanted],
        _short_name(city),
        state_label,
    )


def find_project_place_boundary(
    session: Session,
    *,
    project_id: int,
    location_type: str,
    location_text: str,
    components: Mapping[str, Any] | None,
) -> BoundaryLookup:
    """``find_place_boundary`` with the layers that the project's organization can see."""
    organization_id = session.exec(
        select(BackfieldProject.organization_id).where(BackfieldProject.id == project_id)
    ).one()
    return find_place_boundary(
        session,
        organization_id=int(organization_id),
        location_type=location_type,
        location_text=location_text,
        components=components,
    )


def visible_boundary_geometry(
    session: Session, *, project_id: int, boundary_id: int
) -> dict[str, Any] | None:
    """The boundary's shape as GeoJSON, or None when the project cannot use the boundary.

    A boundary can be deleted, or its layer reloaded, between the lookup and the write.
    """
    found = visible_boundary_geometries(
        session, project_id=project_id, boundary_ids=[boundary_id]
    )
    return found.get(boundary_id)


def visible_boundary_geometries(
    session: Session, *, project_id: int, boundary_ids: Iterable[int]
) -> dict[int, dict[str, Any]]:
    """``visible_boundary_geometry`` for several boundaries, by id."""
    ids = sorted(set(boundary_ids))
    if not ids or session.get_bind().dialect.name != "postgresql":
        return {}
    organization_id = session.exec(
        select(BackfieldProject.organization_id).where(BackfieldProject.id == project_id)
    ).one()
    rows = session.execute(
        select(BackfieldBoundary.id, func.ST_AsGeoJSON(BackfieldBoundary.geometry, 15))
        .join(BackfieldBoundaryLayer, col(BackfieldBoundaryLayer.id) == BackfieldBoundary.layer_id)
        .where(col(BackfieldBoundary.id).in_(ids), layer_visible_to(int(organization_id)))
    ).all()
    return {int(row[0]): json.loads(row[1]) for row in rows}
