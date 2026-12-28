"""Keep the places that are linked to a stored boundary in step with the boundary store.

A linked place holds a link and no shape (``geo/place_shape.py``). Two things on its row still
depend on the outline:

- **The map cell.** It is computed from the outline and stored, because the cell counts read it.
  ``refresh_map_cells`` computes it again when a layer is loaded with a changed shape.
- **The shape type, the kind, and the map cell of a place whose boundary goes away.**
  ``clear_places_of_removed`` empties them, so that the row does not describe a shape that it
  does not have. The foreign key clears the link itself.

``remove_outline_copies`` is a one-time cleanup. Linked places used to hold a full copy of the
outline, and their map cells did not follow a layer that was loaded again.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from backfield_db import StylebookLocationCanonical, SubstrateLocation, SubstrateLocationCache
from backfield_entities.entities.location.geometry_apply import GEOMETRY_EDITORIAL_OVERRIDE_KEY
from backfield_entities.geo.boundary_lock import hold_boundary_shapes
from backfield_entities.geo.geometry_kind import same_geometry_shape
from backfield_entities.geo.h3_index import apply_h3_fields
from backfield_entities.geo.place_shape import boundary_outlines
from sqlalchemy import text
from sqlmodel import Session

PLACE_TABLES: tuple[str, ...] = (
    SubstrateLocation.__tablename__,
    StylebookLocationCanonical.__tablename__,
    SubstrateLocationCache.__tablename__,
)

#: The columns are JSON, and an empty one can hold SQL NULL or the JSON value ``null``.
_HAS_OWN_SHAPE = (
    "(p.geometry IS NOT NULL OR COALESCE(p.geometry_json::text, 'null') <> 'null')"
)


_UNMARK_EDITOR_CHOICE = f"""
    , source_details_json = CASE json_typeof(source_details_json)
        WHEN 'object'
            THEN (source_details_json::jsonb - '{GEOMETRY_EDITORIAL_OVERRIDE_KEY}')::json
        ELSE source_details_json
    END
"""


def refresh_map_cells(
    session: Session, boundary_ids: Sequence[int], *, apply: bool = True
) -> int:
    """Store the map cell of each boundary on its linked places again.

    Returns the rows changed, or with ``apply`` false the rows that have another cell.
    """
    wrong = "boundary_id = :boundary_id AND (h3_cell, h3_resolution) IS DISTINCT FROM " + (
        "(CAST(:cell AS text), CAST(:resolution AS integer))"
    )
    changed = 0
    for boundary_id in boundary_ids:
        # One outline at a time, because an outline can be hundreds of kilobytes.
        cell, resolution = apply_h3_fields(
            geometry_json=boundary_outlines(session, [boundary_id]).get(boundary_id)
        )
        params = {"cell": cell, "resolution": resolution, "boundary_id": boundary_id}
        for table in PLACE_TABLES:
            if not apply:
                count = session.execute(text(f"SELECT count(*) FROM {table} WHERE {wrong}"), params)
                changed += int(count.scalar_one())
                continue
            result = session.execute(
                text(
                    f"UPDATE {table} SET h3_cell = :cell, h3_resolution = :resolution WHERE {wrong}"
                ),
                params,
            )
            changed += int(result.rowcount or 0)
    return changed


def clear_places_of_removed(session: Session, boundary_ids: Sequence[int]) -> int:
    """Empty the shape fields of each place linked to a boundary that is about to be removed.

    Call it before the boundaries are deleted. Returns the number of places that lose their
    shape. A copy of the outline goes too. The shape on a linked row is never an editor's own:
    each writer that stores another shape clears the link. Without the link, the copy would look
    like a shape that an editor drew, and the searches would find the place by it.

    An editor can give a saved place the outline of its record, and the place is then marked so
    that a later story does not change its shape. The mark goes with the shape. Otherwise it would
    keep the place without a shape for good.
    """
    cleared = 0
    for table in PLACE_TABLES:
        unmark = _UNMARK_EDITOR_CHOICE if table == SubstrateLocation.__tablename__ else ""
        result = session.execute(
            text(
                f"""
                UPDATE {table} p
                SET geometry = NULL, geometry_json = NULL, geometry_type = NULL,
                    geometry_kind = NULL, h3_cell = NULL, h3_resolution = NULL {unmark}
                WHERE p.boundary_id = ANY(:ids)
                """
            ),
            {"ids": list(boundary_ids)},
        )
        cleared += int(result.rowcount or 0)
    return cleared


@dataclass
class CopyCleanup:
    """What the cleanup did, or would do, in one table."""

    removed: int = 0
    bytes_removed: int = 0
    #: Rows whose shape is not the stored outline. They are never changed.
    different: list[str] = field(default_factory=list)


# A cache row had no link before its table got the column. The geocoder's answer, which the row
# keeps, names the boundary. The boundary must exist and be visible to the row's project.
_CACHE_BOUNDARY = """
    LEFT JOIN LATERAL (
        SELECT p.response_payload_json -> 'geocode_result' ->> 'boundary_id' AS id
    ) answer ON true
    INNER JOIN backfield_project project ON project.id = p.project_id
    INNER JOIN backfield_boundary b
        ON b.id = COALESCE(
            p.boundary_id, CASE WHEN answer.id ~ '^[0-9]{1,9}$' THEN answer.id::integer END
        )
    INNER JOIN backfield_boundary_layer layer
        ON layer.id = b.layer_id
       AND (layer.organization_id IS NULL OR layer.organization_id = project.organization_id)
"""
_LINKED_BOUNDARY = "INNER JOIN backfield_boundary b ON b.id = p.boundary_id"


def _next_copies(
    session: Session, table: str, *, after_id: Any, limit: int, lock: bool
) -> Sequence[Any]:
    """Linked rows that have a shape of their own, by id."""
    is_cache = table == SubstrateLocationCache.__tablename__
    after = "AND p.id > :after_id" if after_id is not None else ""
    locking = "FOR NO KEY UPDATE OF p" if lock else ""
    params = {"limit": limit} | ({"after_id": after_id} if after_id is not None else {})
    return session.execute(
        text(
            f"""
            SELECT p.id, b.id AS boundary_id, p.geometry_json::text AS geometry_json,
                   p.geometry IS NULL OR ST_AsEWKB(p.geometry) = ST_AsEWKB(b.geometry)
                       AS same_geometry,
                   COALESCE(pg_column_size(p.geometry), 0)
                       + COALESCE(pg_column_size(p.geometry_json), 0) AS bytes
            FROM {table} p
            {_CACHE_BOUNDARY if is_cache else _LINKED_BOUNDARY}
            WHERE {_HAS_OWN_SHAPE} {after}
            ORDER BY p.id
            LIMIT :limit
            {locking}
            """
        ),
        params,
    ).all()


def remove_outline_copies(
    session: Session, *, apply: bool, batch_size: int = 50
) -> dict[str, CopyCleanup]:
    """Empty the shape of each linked place when that shape is the stored outline.

    A row is changed only when its shape is exactly the outline of its boundary. Any other shape
    stays, and its id is in ``different``. It is a copy from before a layer was loaded again, or
    a shape that a person wrote with SQL, and nothing on the row tells the two apart. No search
    reads it, because the link decides.

    It is safe to repeat. With ``apply`` it commits after each batch, so it can also be stopped.
    ``updated_at`` does not change, because the place has the same shape as before.
    """
    report: dict[str, CopyCleanup] = {}
    for table in PLACE_TABLES:
        count = report[table] = CopyCleanup()
        after_id: Any = None
        while True:
            if apply:
                hold_boundary_shapes(session)
            rows = _next_copies(session, table, after_id=after_id, limit=batch_size, lock=apply)
            if not rows:
                break
            outlines = boundary_outlines(session, {int(row.boundary_id) for row in rows})
            for row in rows:
                shape = json.loads(row.geometry_json) if row.geometry_json else None
                same_json = shape is None or same_geometry_shape(
                    shape, outlines[int(row.boundary_id)]
                )
                if not (row.same_geometry and same_json):
                    count.different.append(str(row.id))
                    continue
                count.removed += 1
                count.bytes_removed += int(row.bytes)
                if apply:
                    session.execute(
                        text(
                            f"""
                            UPDATE {table}
                            SET geometry = NULL, geometry_json = NULL, boundary_id = :boundary_id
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
    the cells. With ``apply`` it commits after each boundary.
    """
    linked = " UNION ".join(
        f"SELECT boundary_id FROM {table} WHERE boundary_id IS NOT NULL" for table in PLACE_TABLES
    )
    changed = 0
    for boundary_id in session.execute(text(f"{linked} ORDER BY boundary_id")).scalars().all():
        if apply:
            hold_boundary_shapes(session)
        changed += refresh_map_cells(session, [int(boundary_id)], apply=apply)
        if apply:
            session.commit()
    return changed
