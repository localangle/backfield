"""The shape of a place, from the one table that holds it.

A place is a saved place, a Stylebook record, or a location cache row. Its shape is in one of two
tables:

- **Linked** (``boundary_id`` is set): the shape is the outline in ``backfield_boundary``. The
  row's own ``geometry`` and ``geometry_json`` are empty. A row from before the outline moved can
  still have a copy, and the copy is not read.
- **Not linked**: a point, a street, or a shape that an editor drew. The shape is on the row.

So an empty ``geometry`` does not mean that a place has no shape. Read the shape with
``place_shape`` or ``place_shapes``, and test for one with ``has_shape`` or ``row_has_shape``. The
radius and box searches use ``geo/radius_match.py``, which keeps the spatial indexes in use.

The foreign key and the NOT NULL outline make the link enough to prove that a shape exists.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any, Protocol

from backfield_db import StylebookLocationCanonical, SubstrateLocation, SubstrateLocationCache
from backfield_db.boundary_models import BackfieldBoundary
from sqlalchemy import ColumnElement, func, or_
from sqlmodel import Session, col, select

#: Digits after the decimal point. A stored coordinate comes back as the same number.
OUTLINE_DIGITS = 15

PlaceModel = (
    type[SubstrateLocation] | type[StylebookLocationCanonical] | type[SubstrateLocationCache]
)


class PlaceRow(Protocol):
    boundary_id: int | None
    geometry_json: dict | None


def has_shape(model: PlaceModel) -> ColumnElement[bool]:
    """A filter that keeps the rows of ``model`` that have a shape, linked or their own."""
    return or_(col(model.boundary_id).is_not(None), col(model.geometry).is_not(None))


def has_shape_sql(alias: str) -> str:
    """SQL that is true for a place with a shape: linked, or its own in one of the two columns.

    PostGIS cannot store each GeoJSON shape, such as a box around the whole world. ``geometry`` is
    then empty, and the place still has its shape and its map cell. For the saved places and the
    cache; the record has ``jsonb``.
    """
    return (
        f"({alias}.boundary_id IS NOT NULL OR {alias}.geometry IS NOT NULL "
        f"OR json_typeof({alias}.geometry_json) = 'object')"
    )


def row_has_shape(row: PlaceRow) -> bool:
    """``has_shape`` for a loaded row. It does not read the outline."""
    return row.boundary_id is not None or isinstance(row.geometry_json, dict)


def _own_shape(row: PlaceRow) -> dict[str, Any] | None:
    return row.geometry_json if isinstance(row.geometry_json, dict) else None


def unlinked_shape(row: PlaceRow) -> dict[str, Any] | None:
    """The shape of a row that has no link, and None for a linked row.

    For a caller that uses only points, or that compares the shape with the other columns of the
    row. It does not read the outline. A linked row can still hold a shape, and nobody may use it.
    """
    return None if row.boundary_id is not None else _own_shape(row)


def boundary_outlines(session: Session, boundary_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """The stored outline of each boundary as GeoJSON, by id. Needs PostGIS."""
    rows = session.execute(
        select(
            BackfieldBoundary.id, func.ST_AsGeoJSON(BackfieldBoundary.geometry, OUTLINE_DIGITS)
        ).where(col(BackfieldBoundary.id).in_(sorted(set(boundary_ids))))
    ).all()
    return {int(row[0]): json.loads(row[1]) for row in rows}


def place_shapes(session: Session, rows: Sequence[PlaceRow]) -> list[dict[str, Any] | None]:
    """The GeoJSON shape of each row, in order, or None for a row that has none.

    Each outline is read once, so rows with the same link share one object. Do not change it.
    Call it before you read other fields of the rows: when a load just removed the boundary of a
    row, the row is read again.
    The boundary store needs PostGIS. On another database the answer is the row's own shape.
    """
    linked = {int(row.boundary_id) for row in rows if row.boundary_id is not None}
    if not linked or session.get_bind().dialect.name != "postgresql":
        return [_own_shape(row) for row in rows]
    outlines = boundary_outlines(session, linked)
    if gone := linked - outlines.keys():
        # A load removed the boundary after the caller read the row. The row can have its own shape
        # now, with another type, or a new link. So the row is read again, and not only its shape.
        # A row that was deleted too stays as it is, without a shape.
        for model in (SubstrateLocation, StylebookLocationCanonical, SubstrateLocationCache):
            stale = [row.id for row in rows if isinstance(row, model) and row.boundary_id in gone]
            if stale:
                session.exec(
                    select(model)
                    .where(col(model.id).in_(stale))
                    .execution_options(populate_existing=True)
                ).all()
        linked = {int(row.boundary_id) for row in rows if row.boundary_id is not None}
        outlines |= boundary_outlines(session, linked - outlines.keys())
    return [
        _own_shape(row) if row.boundary_id is None else outlines.get(int(row.boundary_id))
        for row in rows
    ]


def place_shape(session: Session, row: PlaceRow) -> dict[str, Any] | None:
    """The GeoJSON shape of one row, or None when it has none."""
    return place_shapes(session, [row])[0]
