"""Keep the places that are linked to a stored boundary in step with the boundary store.

A linked place holds a link and no shape (``geo/place_shape.py``). Two things on its row still
depend on the outline:

- **The map cell.** It is computed from the outline and stored, because the cell counts read it.
  ``refresh_map_cells`` computes it again when a layer is loaded with a changed shape.
- **The shape type, the kind, and the map cell of a place whose boundary goes away.**
  ``clear_places_of_removed`` empties them, so that the row does not describe a shape that it
  does not have. The foreign key clears the link itself. A row with another shape keeps it.

``remove_outline_copies`` is a one-time cleanup. Linked places used to hold a full copy of the
outline, and their map cells did not follow a layer that was loaded again.
``restore_outline_copies`` is the way back, for an older version.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from backfield_db import StylebookLocationCanonical, SubstrateLocation, SubstrateLocationCache
from backfield_entities.entities.location.geometry_apply import GEOMETRY_EDITORIAL_OVERRIDE_KEY
from backfield_entities.geo.area_disposition import DISPOSITION_KEY, OUTLINE_REMOVED
from backfield_entities.geo.boundary_lock import hold_boundary_shapes
from backfield_entities.geo.geometry_bind import (
    geojson_to_wkt,
    geometry_is_geography_safe,
    normalize_geojson_type,
)
from backfield_entities.geo.geometry_kind import (
    GEOMETRY_KIND_BOUNDARY,
    resolve_stored_kind,
    same_geometry_shape,
)
from backfield_entities.geo.h3_index import apply_h3_fields
from backfield_entities.geo.place_shape import OUTLINE_DIGITS, boundary_outlines
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session

PLACE_TABLES: tuple[str, ...] = (
    SubstrateLocation.__tablename__,
    StylebookLocationCanonical.__tablename__,
    SubstrateLocationCache.__tablename__,
)

#: The type of ``geometry_json`` in each table.
_JSON_TYPES = dict(zip(PLACE_TABLES, ("json", "jsonb", "json"), strict=True))

#: The columns are JSON, and an empty one can hold SQL NULL or the JSON value ``null``.
_HAS_OWN_SHAPE = "(p.geometry IS NOT NULL OR COALESCE(p.geometry_json::text, 'null') <> 'null')"


#: For a saved place whose outline goes away: end the protection of an editor's choice, and record
#: why the place has no shape, so that no check takes it for a failed geocoder.
_RECORD_REMOVAL = f"""
    , source_details_json = (
        CASE json_typeof(source_details_json)
            WHEN 'object' THEN source_details_json::jsonb - '{GEOMETRY_EDITORIAL_OVERRIDE_KEY}'
            ELSE '{{}}'::jsonb
        END || jsonb_build_object('{DISPOSITION_KEY}', '{OUTLINE_REMOVED}')
    )::json
"""


_WRONG_CELL = (
    "(p.h3_cell, p.h3_resolution) IS DISTINCT FROM "
    "(CAST(:cell AS text), CAST(:resolution AS integer))"
)


def _cell_params(session: Session, boundary_id: int) -> dict[str, Any]:
    """The map cell that every place of the boundary must have."""
    outline = boundary_outlines(session, [boundary_id]).get(boundary_id)
    cell, resolution = apply_h3_fields(geometry_json=outline)
    return {"cell": cell, "resolution": resolution, "boundary_id": boundary_id}


def lock_places_of(session: Session, boundary_ids: Sequence[int]) -> set[int]:
    """Lock every row that is linked to these boundaries. Returns the boundaries that have one.

    The order is the one of every other writer: the saved places, the records, and the cache rows,
    each by id. A statement that changes many rows locks them in any order.
    """
    linked: set[int] = set()
    for table in PLACE_TABLES:
        rows = session.execute(
            text(
                f"SELECT boundary_id FROM {table} WHERE boundary_id = ANY(:ids) "
                "ORDER BY id FOR NO KEY UPDATE"
            ),
            {"ids": list(boundary_ids)},
        )
        linked.update(int(row.boundary_id) for row in rows)
    return linked


def refresh_map_cells(session: Session, boundary_ids: Sequence[int]) -> int:
    """Store the map cell of each boundary on its linked places again. Returns the rows changed.

    Most boundaries of a layer have no place, so only the outlines of the others are read.
    """
    changed = 0
    for boundary_id in sorted(lock_places_of(session, boundary_ids)):
        # One outline at a time, because an outline can be hundreds of kilobytes.
        params = _cell_params(session, boundary_id)
        for table in PLACE_TABLES:
            result = session.execute(
                text(
                    f"""
                    UPDATE {table} p SET h3_cell = :cell, h3_resolution = :resolution
                    WHERE p.boundary_id = :boundary_id AND {_WRONG_CELL}
                    """
                ),
                params,
            )
            changed += int(result.rowcount or 0)
    return changed


@dataclass
class RemovedOutlines:
    """What happened to the linked places of the boundaries that a load removes."""

    #: Rows that have no shape now, in all three tables.
    cleared: int = 0
    #: Saved places and records that keep a shape of their own, by table.
    kept: dict[str, list[str]] = field(default_factory=dict)


def clear_places_of_removed(session: Session, boundary_ids: Sequence[int]) -> RemovedOutlines:
    """Empty the shape fields of each place linked to a boundary that is about to be removed.

    Call it before the boundaries are deleted, and after ``lock_places_of``. A copy of the outline
    goes too. Without the link it would look like a shape that an editor drew, and the searches
    would find the place by it.

    A saved place or a record can have another shape next to the link: one that a person wrote with
    SQL, or an older outline. ``remove_outline_copies`` leaves it, because nothing on the row tells
    the two apart. It stays here too, and only the link goes. The caller must report these rows.

    An editor can give a saved place the outline of its record, and the place is then marked so
    that a later story does not change its shape. The mark goes with the shape. Otherwise it would
    keep the place without a shape for good. The place also records that its outline was removed.
    """
    result = RemovedOutlines(kept=_keep_other_shapes(session, boundary_ids))
    for table in PLACE_TABLES:
        record = _RECORD_REMOVAL if table == SubstrateLocation.__tablename__ else ""
        cleared = session.execute(
            text(
                f"""
                UPDATE {table} p
                SET geometry = NULL, geometry_json = NULL, geometry_type = NULL,
                    geometry_kind = NULL, h3_cell = NULL, h3_resolution = NULL {record}
                WHERE p.boundary_id = ANY(:ids)
                """
            ),
            {"ids": list(boundary_ids)},
        )
        result.cleared += int(cleared.rowcount or 0)
    return result


def _differs(row: Any, outline: dict[str, Any]) -> tuple[bool, bool]:
    """Whether the GeoJSON and the PostGIS shape of a row from ``_next_copies`` are not a copy."""
    in_json = row.geometry_json is not None and not same_geometry_shape(
        json.loads(row.geometry_json), outline
    )
    return in_json, not row.same_geometry


def _postgis_text(session: Session, shape: Any) -> str | None:
    """The shape as WKT, or None when PostGIS cannot store it, such as a ring of two points."""
    if not isinstance(shape, dict) or not geometry_is_geography_safe(shape):
        return None
    wkt = geojson_to_wkt(shape)
    if wkt is None:
        return None
    try:
        # In a savepoint, because the error would end the transaction. The index needs geography.
        with session.begin_nested():
            session.execute(text("SELECT ST_GeomFromText(:wkt, 4326)::geography"), {"wkt": wkt})
    except DBAPIError:
        return None
    return wkt


def _other_column(
    session: Session, table: str, row: Any, *, from_json: bool
) -> tuple[Any, str, str | None]:
    """What the second shape column of a row must hold, taken from the first.

    Returns the shape as GeoJSON, the ``SET`` text with ``:shape``, and the value for it. The
    value is None when the shape cannot be converted.
    """
    if from_json:
        shape = json.loads(row.geometry_json)
        return shape, "geometry = ST_GeomFromText(:shape, 4326)", _postgis_text(session, shape)
    written = session.execute(
        text(f"SELECT ST_AsGeoJSON(geometry, {OUTLINE_DIGITS}) FROM {table} WHERE id = :id"),
        {"id": row.id},
    ).scalar_one()
    shape = json.loads(written)
    known = normalize_geojson_type(shape.get("type")) is not None
    column = f"geometry_json = CAST(:shape AS {_JSON_TYPES[table]})"
    return shape, column, written if known else None


def _columns_agree(session: Session, table: str, row: Any, shape: Any) -> bool:
    """Whether both columns of a row hold ``shape``, which is the GeoJSON of the row."""
    wkt = _postgis_text(session, shape)
    rounded = f"ST_SetSRID(ST_GeomFromGeoJSON(ST_AsGeoJSON(geometry, {OUTLINE_DIGITS})), 4326)"
    return wkt is not None and bool(
        session.execute(
            text(
                "SELECT ST_AsEWKB(ST_GeomFromText(:wkt, 4326)) "
                f"IN (ST_AsEWKB(geometry), ST_AsEWKB({rounded})) FROM {table} WHERE id = :id"
            ),
            {"wkt": wkt, "id": row.id},
        ).scalar_one()
    )


@dataclass(frozen=True)
class _OtherShape:
    """What stays on a row that has another shape than the outline of its boundary."""

    shape: Any
    #: ``SET`` text that writes the shape to the column without it, or an empty text.
    column: str = ""
    #: The value of ``:shape`` in ``column``. None when the shape cannot be converted.
    value: str | None = None


def _other_shape(
    session: Session, table: str, row: Any, outline: dict[str, Any]
) -> _OtherShape | None:
    """The shape of its own that a row from ``_next_copies`` has, or None for a copy.

    The cleanup, the load, and the way back all decide with this. The two columns can disagree,
    because a person wrote only one of them. A column that is empty or holds the outline then gets
    the shape of the other one. When both hold another shape, both stay as they are: nothing tells
    which one is right. The map cell follows the GeoJSON, as in every other writer.
    """
    in_json, in_postgis = _differs(row, outline)
    if not in_json and not in_postgis:
        return None
    if in_json and in_postgis:
        return _OtherShape(json.loads(row.geometry_json))
    return _OtherShape(*_other_column(session, table, row, from_json=in_json))


_SET_DESCRIPTION = (
    "geometry_type = :type, geometry_kind = :kind, h3_cell = :cell, h3_resolution = :resolution"
)


def _description(row: Any, shape: Any) -> dict[str, Any]:
    """What the other columns of the row must say about ``shape``. A kind stays when it fits."""
    cell, resolution = apply_h3_fields(geometry_json=shape)
    return {
        "type": normalize_geojson_type(shape.get("type") if isinstance(shape, dict) else None),
        "kind": row.geometry_kind and resolve_stored_kind(None, shape, row.geometry_kind),
        "cell": cell,
        "resolution": resolution,
    }


def _keep_other_shapes(session: Session, boundary_ids: Sequence[int]) -> dict[str, list[str]]:
    """Unlink the rows whose own shape is not the outline. Returns their ids by table."""
    kept: dict[str, list[str]] = {}
    for table in PLACE_TABLES[:2]:
        after_id: Any = None
        while rows := _next_copies(
            session, table, after_id=after_id, limit=50, compare=True, boundary_ids=boundary_ids
        ):
            outlines = boundary_outlines(session, {int(row.boundary_id) for row in rows})
            for row in rows:
                other = _other_shape(session, table, row, outlines[int(row.boundary_id)])
                if other is None:
                    continue
                kept.setdefault(table, []).append(str(row.id))
                column = f"{other.column}," if other.column else ""
                session.execute(
                    text(
                        f"UPDATE {table} SET {column} boundary_id = NULL, {_SET_DESCRIPTION} "
                        "WHERE id = :id"
                    ),
                    {"id": row.id, "shape": other.value} | _description(row, other.shape),
                )
            after_id = rows[-1].id
    return kept


@dataclass
class CopyCleanup:
    """What the cleanup did, or would do, in one table."""

    removed: int = 0
    bytes_removed: int = 0
    #: Saved places and records whose shape is not the stored outline. They are never changed.
    different: list[str] = field(default_factory=list)
    #: The type and the kind of the rows in ``different`` that ``refresh_all_types`` replaces, by
    #: id. The linked row must have those of the outline, and no column keeps the old ones.
    replaced: dict[str, dict[str, str | None]] = field(default_factory=dict)


# A cache row had no link before its table got the column. The geocoder's answer, which the row
# keeps, names the boundary. The boundary must exist and be visible to the row's project.
_CACHE_ANSWER = """
    LEFT JOIN LATERAL (
        -- A CASE tests the length first. A cast of a number that is too large is an error.
        SELECT CASE WHEN named.id ~ '^[0-9]{1,10}$' THEN
            CASE WHEN named.id::bigint <= 2147483647 THEN named.id::integer END
        END AS boundary_id
        FROM (
            SELECT p.response_payload_json -> 'geocode_result' ->> 'boundary_id' AS id
        ) named
    ) answer ON true
    INNER JOIN backfield_project project ON project.id = p.project_id
"""
#: The two places where the answer can hold an outline. The worker leaves both out for a link.
_ANSWER_WITHOUT_SHAPE = """
    , response_payload_json = CASE json_typeof(response_payload_json)
        WHEN 'object' THEN (
            response_payload_json::jsonb
                #- '{geocode_result,geometry}' #- '{places_entry,geocode,result,geometry}'
        )::json
        ELSE response_payload_json
    END
"""
#: The answer with the link of the row in the field that ``_CACHE_ANSWER`` reads.
_ANSWER_WITH_LINK = """
    (
        CASE json_typeof(response_payload_json)
            WHEN 'object' THEN response_payload_json::jsonb ELSE '{}'::jsonb
        END || jsonb_build_object(
            'geocode_result',
            CASE json_typeof(response_payload_json -> 'geocode_result')
                WHEN 'object' THEN (response_payload_json -> 'geocode_result')::jsonb
                ELSE '{}'::jsonb
            END || jsonb_build_object('boundary_id', boundary_id)
        )
    )::json
"""
_CACHE_BOUNDARY = f"""
    {_CACHE_ANSWER}
    INNER JOIN backfield_boundary b ON b.id = COALESCE(p.boundary_id, answer.boundary_id)
    INNER JOIN backfield_boundary_layer layer
        ON layer.id = b.layer_id
       AND (layer.organization_id IS NULL OR layer.organization_id = project.organization_id)
"""
_LINKED_BOUNDARY = "INNER JOIN backfield_boundary b ON b.id = p.boundary_id"


#: The linked rows ``p`` of each table with their boundary ``b``, and the cache rows that
#: ``remove_outline_copies`` would link.
_LINKED_ROWS = (
    *(f"{table} p {_LINKED_BOUNDARY} WHERE true" for table in PLACE_TABLES),
    f"{SubstrateLocationCache.__tablename__} p {_CACHE_BOUNDARY} "
    f"WHERE p.boundary_id IS NULL AND {_HAS_OWN_SHAPE}",
)


#: The cache rows with a shape whose answer names a boundary that is gone, or that the project
#: cannot see. The shape is an outline that no layer has any more.
#: Only a MultiPolygon can be a copy. The store has no other type, and the answer can be newer than
#: the shape: an answer whose boundary was already gone left the shape of the lookup before it.
_CACHE_WITHOUT_BOUNDARY = f"""
    SELECT p.id FROM {SubstrateLocationCache.__tablename__} p
    {_CACHE_ANSWER}
    WHERE p.boundary_id IS NULL AND answer.boundary_id IS NOT NULL
      AND (p.geometry_json ->> 'type' = 'MultiPolygon'
           OR GeometryType(p.geometry) = 'MULTIPOLYGON')
      AND NOT EXISTS (
          SELECT 1 FROM backfield_boundary b
          INNER JOIN backfield_boundary_layer layer ON layer.id = b.layer_id
          WHERE b.id = answer.boundary_id
            AND (layer.organization_id IS NULL
                 OR layer.organization_id = project.organization_id)
      )
"""


def drop_cache_rows_without_boundary(session: Session, *, apply: bool) -> int:
    """Delete each cache row whose shape is the outline of a boundary that is gone.

    The next lookup of the same text asks the geocoder again. A point, a line, or a box stays: it
    is the shape of an earlier answer. A MultiPolygon can be one too, and nothing on the row tells.
    It goes, because one more lookup costs less than an outline that no layer has any more.

    Without ``apply`` it only counts. With it, it commits.
    """
    if not apply:
        count = session.execute(text(f"SELECT count(*) FROM ({_CACHE_WITHOUT_BOUNDARY}) gone"))
        return int(count.scalar_one())
    hold_boundary_shapes(session)
    result = session.execute(
        text(
            f"DELETE FROM {SubstrateLocationCache.__tablename__} "
            f"WHERE id IN ({_CACHE_WITHOUT_BOUNDARY} ORDER BY p.id FOR UPDATE OF p)"
        )
    )
    session.commit()
    return int(result.rowcount or 0)


def _next_copies(
    session: Session,
    table: str,
    *,
    after_id: Any,
    limit: int,
    lock: bool = False,
    shapes: bool = True,
    compare: bool = False,
    boundary_ids: Sequence[int] | None = None,
    linked_only: bool = False,
) -> Sequence[Any]:
    """Linked rows that have a shape of their own, by id, or only those of ``boundary_ids``.

    A cache row counts as linked when its answer names a boundary, unless ``linked_only``.

    ``compare`` adds ``same_geometry``. It is false when nothing reads it, because the comparison
    reads both outlines in full. ``shapes`` is false when nothing reads the shapes.
    """
    is_cache = table == SubstrateLocationCache.__tablename__
    after = "AND p.id > :after_id" if after_id is not None else ""
    locking = "FOR NO KEY UPDATE OF p" if lock else ""
    # The old worker made the copy from the GeoJSON of the outline. A coordinate between -10 and 10
    # can have more digits than the GeoJSON keeps, and the copy then differs in its last bits. So
    # the outline is also compared after the same step. That is exact too, and has no tolerance.
    #
    # Many rows of a page can have the same boundary, and an outline can have tens of thousands of
    # points. So both forms of it are computed once for each page.
    copied = f"ST_SetSRID(ST_GeomFromGeoJSON(ST_AsGeoJSON(geometry, {OUTLINE_DIGITS})), 4326)"
    outlines = f"""
        , outline AS MATERIALIZED (
            SELECT id, ST_AsEWKB(geometry) AS stored, ST_AsEWKB({copied}) AS copied
            FROM backfield_boundary WHERE id IN (SELECT boundary_id FROM p)
        )
    """
    same_geometry = "(p.geometry IS NULL OR ST_AsEWKB(p.geometry) IN (o.stored, o.copied))"
    geometry_json = "NULLIF(p.geometry_json::text, 'null')" if shapes else "NULL::text"
    only_linked = "AND p.boundary_id IS NOT NULL" if linked_only else ""
    of_boundaries = "AND p.boundary_id = ANY(:boundary_ids)" if boundary_ids is not None else ""
    params: dict[str, Any] = {"limit": limit}
    if after_id is not None:
        params["after_id"] = after_id
    if boundary_ids is not None:
        params["boundary_ids"] = list(boundary_ids)
    return session.execute(
        text(
            f"""
            WITH p AS MATERIALIZED (
                SELECT p.id, b.id AS boundary_id, p.geometry, p.geometry_json,
                       p.geometry_type, p.geometry_kind, p.h3_cell, p.h3_resolution
                FROM {table} p
                {_CACHE_BOUNDARY if is_cache else _LINKED_BOUNDARY}
                WHERE {_HAS_OWN_SHAPE} {only_linked} {of_boundaries} {after}
                ORDER BY p.id
                LIMIT :limit
                {locking}
            )
            {outlines if compare else ""}
            SELECT p.id, p.boundary_id,
                   {geometry_json} AS geometry_json,
                   p.geometry IS NULL AS no_postgis,
                   p.geometry_type, p.geometry_kind, p.h3_cell, p.h3_resolution,
                   {same_geometry if compare else "NULL::boolean"} AS same_geometry,
                   COALESCE(pg_column_size(p.geometry), 0)
                       + COALESCE(pg_column_size(p.geometry_json), 0) AS bytes
            FROM p {"INNER JOIN outline o ON o.id = p.boundary_id" if compare else ""}
            ORDER BY p.id
            """
        ),
        params,
    ).all()


def remove_outline_copies(
    session: Session, *, apply: bool, batch_size: int = 50
) -> dict[str, CopyCleanup]:
    """Empty the shape of each linked place when that shape is the stored outline.

    A saved place or a record is changed only when its shape is exactly the outline of its
    boundary. Any other shape stays, and its id is in ``different``. It is a copy from before a
    layer was loaded again, or a shape that a person wrote with SQL, and nothing on the row tells
    the two apart. No search reads it, because the link decides.

    A cache row is always changed, and gets its link. No person edits the cache, so its shape can
    only be an outline of the boundary that it names, and an older one is wrong. The geocoder's
    answer that the row keeps loses its outline too.

    It is safe to repeat. With ``apply`` it commits after each batch, so it can also be stopped.
    ``updated_at`` does not change, because the place has the same shape as before.
    """
    report: dict[str, CopyCleanup] = {}
    for table in PLACE_TABLES:
        is_cache = table == SubstrateLocationCache.__tablename__
        count = report[table] = CopyCleanup()
        after_id: Any = None
        while True:
            if apply:
                hold_boundary_shapes(session)
            rows = _next_copies(
                session,
                table,
                after_id=after_id,
                limit=batch_size,
                lock=apply,
                shapes=not is_cache,
                compare=not is_cache,
            )
            if not rows:
                break
            outlines = (
                {}
                if is_cache
                else boundary_outlines(session, {int(row.boundary_id) for row in rows})
            )
            for row in rows:
                if not is_cache:
                    outline = outlines.get(int(row.boundary_id))
                    if outline is None:
                        # Only a preview, which does not wait for a load: the load just removed
                        # the boundary, and the copy with it.
                        continue
                    if any(_differs(row, outline)):
                        count.different.append(str(row.id))
                        if (row.geometry_type, row.geometry_kind) != _OUTLINE_TYPE:
                            count.replaced[str(row.id)] = {
                                "type": row.geometry_type,
                                "kind": row.geometry_kind,
                            }
                        continue
                count.removed += 1
                count.bytes_removed += int(row.bytes)
                if apply:
                    session.execute(
                        text(
                            f"""
                            UPDATE {table}
                            SET geometry = NULL, geometry_json = NULL, boundary_id = :boundary_id
                                {_ANSWER_WITHOUT_SHAPE if is_cache else ""}
                            WHERE id = :id
                            """
                        ),
                        {"id": row.id, "boundary_id": row.boundary_id},
                    )
            after_id = rows[-1].id
            if apply:
                session.commit()
    return report


def refresh_all_map_cells(session: Session, *, apply: bool) -> int:
    """``refresh_map_cells`` for every boundary that a place is linked to.

    A cell can be older than its outline when a layer was loaded again before the load refreshed
    the cells. Run it after ``remove_outline_copies``. With ``apply`` it commits after each
    boundary. Without it, the result is the number of rows to correct, and that includes the cache
    rows that ``remove_outline_copies`` would link.
    """
    # Each source is read once. The cache rows have no index on the boundary that they name.
    cells: dict[int, dict[tuple[str | None, int | None], int]] = {}
    for rows in _LINKED_ROWS:
        found = session.execute(
            text(
                f"SELECT b.id, p.h3_cell, p.h3_resolution, count(*) AS places FROM {rows} "
                "GROUP BY b.id, p.h3_cell, p.h3_resolution"
            )
        )
        for row in found:
            of_boundary = cells.setdefault(int(row.id), {})
            cell = (row.h3_cell, row.h3_resolution)
            of_boundary[cell] = of_boundary.get(cell, 0) + int(row.places)
    changed = 0
    for boundary_id, stored in sorted(cells.items()):
        if apply:
            hold_boundary_shapes(session)
            changed += refresh_map_cells(session, [boundary_id])
            session.commit()
            continue
        params = _cell_params(session, boundary_id)
        right = (params["cell"], params["resolution"])
        changed += sum(places for cell, places in stored.items() if cell != right)
    return changed


#: The type and the kind of each linked row.
_OUTLINE_TYPE = ("MultiPolygon", GEOMETRY_KIND_BOUNDARY)
_SET_TYPE = f"geometry_type = 'MultiPolygon', geometry_kind = '{GEOMETRY_KIND_BOUNDARY}'"
_WRONG_TYPE = (
    "(p.geometry_type, p.geometry_kind) IS DISTINCT FROM "
    f"('MultiPolygon'::text, '{GEOMETRY_KIND_BOUNDARY}'::text)"
)


def refresh_all_types(session: Session, *, apply: bool) -> int:
    """Store the type and the kind of the outline on each linked row that has others.

    ``restore_outline_copies`` gives a row with another shape the type and the kind of that shape,
    and the link decides again now. A cache row can also have them from an earlier answer. Run it
    after ``remove_outline_copies``. Without ``apply``, the result also counts the cache rows that
    ``remove_outline_copies`` would link.
    """
    if not apply:
        counts = (
            session.execute(text(f"SELECT count(*) FROM {rows} AND {_WRONG_TYPE}"))
            for rows in _LINKED_ROWS
        )
        return sum(int(count.scalar_one()) for count in counts)
    changed = 0
    for table in PLACE_TABLES:
        hold_boundary_shapes(session)
        result = session.execute(
            text(
                f"""
                WITH wrong AS MATERIALIZED (
                    SELECT p.id FROM {table} p
                    WHERE p.boundary_id IS NOT NULL AND {_WRONG_TYPE}
                    ORDER BY p.id FOR NO KEY UPDATE
                )
                UPDATE {table} p
                SET {_SET_TYPE}
                FROM wrong WHERE p.id = wrong.id
                """
            )
        )
        changed += int(result.rowcount or 0)
        session.commit()
    return changed


#: ``SET`` text that writes the outline of ``:boundary_id`` to both columns, by table.
_COPY = {
    table: "(geometry, geometry_json) = ("
    f"SELECT b.geometry, ST_AsGeoJSON(b.geometry, {OUTLINE_DIGITS})::{json_type} "
    "FROM backfield_boundary b WHERE b.id = :boundary_id)"
    for table, json_type in _JSON_TYPES.items()
}


@dataclass
class CopyRestore:
    """What the step back to an older version did, or would do."""

    #: Rows that get a copy of the outline, by table.
    filled: dict[str, int] = field(default_factory=dict)
    #: Rows that had only one column with their shape, and get the other one. The other one was
    #: empty, or it was a copy of the outline next to a shape of their own.
    completed: int = 0
    #: Ids by table of the rows whose shape cannot be converted for the other column. They do not
    #: change. An older version can miss such a place, or show another shape than it searches.
    incomplete: dict[str, list[str]] = field(default_factory=dict)
    #: Ids by table of the rows with two different shapes, and neither is the outline. The older
    #: version searches by one and shows the other, as it did before the copies were removed.
    two_shapes: dict[str, list[str]] = field(default_factory=dict)
    #: Rows whose map cell does not match the shape that they have after this step.
    cells: int = 0
    #: Rows whose type or kind is not the one of the shape that they have.
    types: int = 0
    #: Cache rows that lose their link.
    cache_links: int = 0


def restore_outline_copies(session: Session, *, apply: bool, batch_size: int = 50) -> CopyRestore:
    """Give each linked row what an older version reads: a shape on the row and its map cell.

    A row with no shape gets a copy of the outline and its map cell. A row that
    ``remove_outline_copies`` left alone keeps its own shape. Its map cell is the one of the outline
    by now, and the older version would find the place by the shape and count it somewhere else, so
    the cell is computed from the shape. The type and the kind follow the shape too, as when a load
    removes the boundary.

    The older version searches by one shape column and shows the other. When only one of them holds
    the shape of the row, the other one gets it too.

    The cache rows lose their link. The older worker does not know it, and would store the shape of
    another boundary next to it. The link goes into the geocoder's answer that the row keeps, so
    that ``remove_outline_copies`` finds it again. A later answer without a boundary can have
    replaced the one that made the link.

    It is safe to repeat. With ``apply`` it commits after each step.
    """
    result = CopyRestore()
    # The own shapes first. After the next step, every linked row has a shape.
    for table in PLACE_TABLES:
        after_id: Any = None
        while True:
            if apply:
                hold_boundary_shapes(session)
            rows = _next_copies(
                session,
                table,
                after_id=after_id,
                limit=batch_size,
                lock=apply,
                compare=True,
                linked_only=True,
            )
            outlines = boundary_outlines(session, {int(row.boundary_id) for row in rows})
            for row in rows:
                outline = outlines.get(int(row.boundary_id))
                if outline is None:
                    continue  # only a preview: a load just removed the boundary
                other = _other_shape(session, table, row, outline)
                is_copy = other is None
                if other is None:
                    copied = not row.no_postgis and row.geometry_json is not None
                    other = _OtherShape(outline, "" if copied else _COPY[table], "")
                if other.value is None and other.column:
                    # Nothing changes, because the other column can hold a copy that still works.
                    result.incomplete.setdefault(table, []).append(str(row.id))
                    continue
                # The columns of a copy were both compared with the outline already.
                if not (
                    is_copy or other.column or _columns_agree(session, table, row, other.shape)
                ):
                    result.two_shapes.setdefault(table, []).append(str(row.id))
                result.completed += bool(other.column)
                right = _description(row, other.shape)
                old_cell = (row.h3_cell, row.h3_resolution) != (right["cell"], right["resolution"])
                old_type = (row.geometry_type, row.geometry_kind) != (right["type"], right["kind"])
                result.cells += old_cell
                result.types += old_type
                if apply and (other.column or old_cell or old_type):
                    column = f"{other.column}," if other.column else ""
                    session.execute(
                        text(f"UPDATE {table} SET {column} {_SET_DESCRIPTION} WHERE id = :id"),
                        right
                        | {"id": row.id, "shape": other.value, "boundary_id": row.boundary_id},
                    )
            if apply:
                session.commit()
            if not rows:
                break
            after_id = rows[-1].id
    for table in PLACE_TABLES:
        empty = f"p.boundary_id IS NOT NULL AND NOT {_HAS_OWN_SHAPE}"
        if apply:
            hold_boundary_shapes(session)
        boundary_ids = session.execute(
            text(f"SELECT DISTINCT p.boundary_id FROM {table} p WHERE {empty} ORDER BY 1")
        ).scalars()
        filled = 0
        for boundary_id in boundary_ids.all():
            # The cell, the type, and the kind too. ``remove-copies`` can have stopped before it
            # corrected them, and then a row still has those of an older shape.
            params = _cell_params(session, int(boundary_id))
            count = session.execute(
                text(
                    f"SELECT count(*) AS places, count(*) FILTER (WHERE {_WRONG_CELL}) AS cells, "
                    f"count(*) FILTER (WHERE {_WRONG_TYPE}) AS types "
                    f"FROM {table} p WHERE p.boundary_id = :boundary_id AND {empty}"
                ),
                params,
            ).one()
            filled += int(count.places)
            result.cells += int(count.cells)
            result.types += int(count.types)
            if apply:
                session.execute(
                    text(
                        f"UPDATE {table} p SET {_COPY[table]}, {_SET_TYPE}, "
                        "h3_cell = :cell, h3_resolution = :resolution "
                        f"WHERE p.boundary_id = :boundary_id AND {empty}"
                    ),
                    params,
                )
        result.filled[table] = filled
        if apply:
            session.commit()
    cache = SubstrateLocationCache.__tablename__
    # A row that could not be converted does not change at all, so it keeps its link too.
    unlink = "boundary_id IS NOT NULL AND NOT id = ANY(CAST(:incomplete AS integer[]))"
    incomplete = {"incomplete": [int(row_id) for row_id in result.incomplete.get(cache, [])]}
    if apply:
        hold_boundary_shapes(session)
        unlinked = session.execute(
            text(
                f"UPDATE {cache} SET response_payload_json = {_ANSWER_WITH_LINK}, "
                f"boundary_id = NULL WHERE {unlink}"
            ),
            incomplete,
        )
        result.cache_links = int(unlinked.rowcount or 0)
        session.commit()
    else:
        count = session.execute(text(f"SELECT count(*) FROM {cache} WHERE {unlink}"), incomplete)
        result.cache_links = int(count.scalar_one())
    return result
