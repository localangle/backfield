"""Apply Stylebook catalog geometry onto linked saved-place (substrate) rows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from backfield_db import (
    StylebookLocationAlias,
    StylebookLocationCanonical,
    SubstrateLocation,
    SubstrateLocationCache,
)
from sqlalchemy import delete, inspect
from sqlmodel import Session, col, select

from backfield_entities.canonical.link_matrix import types_are_comparable
from backfield_entities.entities.location.linked_locks import (
    lock_places_of_record,
    take_merge_turn,
)
from backfield_entities.entities.location.types import is_address_like_location_type
from backfield_entities.geo.boundary_lock import hold_boundary_shapes, lock_shapes
from backfield_entities.geo.geometry_bind import (
    assign_geojson_geometry,
    assign_geojson_geometry_exact_kind,
)
from backfield_entities.geo.geometry_kind import (
    GEOMETRY_KIND_CALLER_BOX,
    is_axis_aligned_rectangle,
    same_geometry_shape,
)
from backfield_entities.geo.h3_index import apply_h3_fields
from backfield_entities.geo.place_shape import place_shape, place_shapes, row_has_shape
from backfield_entities.ingest.geocode_cache.fingerprint import normalize_substrate_cache_query

GEOMETRY_EDITORIAL_OVERRIDE_KEY = "geometry_editorial_override"

SKIP_NOT_FOUND = "not_found"
SKIP_NOT_VISIBLE = "not_visible"
SKIP_NOT_LINKED = "not_linked"


@dataclass(frozen=True)
class GeometryApplySkip:
    id: int
    reason: str


@dataclass(frozen=True)
class GeometryApplyResult:
    updated_ids: tuple[int, ...]
    skipped: tuple[GeometryApplySkip, ...]
    cache_rows_purged: int


def suggest_substrate_for_geometry_apply(
    *,
    substrate_location_type: str | None,
    canonical_location_type: str | None,
) -> bool:
    """True when a linked saved place should be pre-checked for catalog geography apply."""
    if is_address_like_location_type(substrate_location_type):
        return False
    return types_are_comparable(substrate_location_type, canonical_location_type)


def substrate_has_editorial_geometry_override(location: SubstrateLocation) -> bool:
    """True when an editor chose the shape of this saved place, so that no story may replace it.

    The editor drew it on the place, or applied the geography of the Stylebook record. A mark with
    no shape protects nothing: older versions left one when an editor cleared an applied shape.
    """
    details = location.source_details_json if isinstance(location.source_details_json, dict) else {}
    return details.get(GEOMETRY_EDITORIAL_OVERRIDE_KEY) is True and row_has_shape(location)


def mark_geometry_editorial_override(location: SubstrateLocation) -> None:
    details = (
        dict(location.source_details_json) if isinstance(location.source_details_json, dict) else {}
    )
    details[GEOMETRY_EDITORIAL_OVERRIDE_KEY] = True
    location.source_details_json = details


class NoGeographyToApplyError(ValueError):
    """The record has no shape. Applying it would clear the shapes of its saved places."""


class ShapeChangedError(ValueError):
    """The saved place or the record no longer has the shape that the editor saw."""

    def __init__(self) -> None:
        super().__init__("The shape changed. Look at it again.")


def clear_geometry_editorial_override(location: SubstrateLocation) -> None:
    details = (
        location.source_details_json if isinstance(location.source_details_json, dict) else None
    )
    if not isinstance(details, dict) or GEOMETRY_EDITORIAL_OVERRIDE_KEY not in details:
        return
    updated = dict(details)
    updated.pop(GEOMETRY_EDITORIAL_OVERRIDE_KEY, None)
    location.source_details_json = updated or None


def save_edited_place_geometry(
    session: Session, place: SubstrateLocation, geometry_json: dict[str, Any] | None
) -> None:
    """Save the shape that an editor sent for a saved place. Call ``lock_shapes`` first.

    - A new shape is protected: a later story that names the place does not replace it.
    - None clears the shape and ends the protection. So this is also how an editor gives the
      place back to the geocoder: a later story that finds the place can bring a new shape.
    - The shape that the place has already changes nothing, and neither sets nor ends the
      protection.
    """
    if not same_geometry_shape(geometry_json, place_shape(session, place)):
        drawn_box = is_axis_aligned_rectangle(geometry_json)
        assign_geojson_geometry(
            session,
            place,
            geometry_json,
            geometry_kind=GEOMETRY_KIND_CALLER_BOX if drawn_box else None,
        )
        if geometry_json is None:
            clear_geometry_editorial_override(place)
        else:
            mark_geometry_editorial_override(place)
    elif place.boundary_id is None:
        # Saving an unchanged shape keeps its kind. A linked place keeps everything, also a
        # shape of its own that nobody sees now.
        assign_geojson_geometry_exact_kind(
            session, place, geometry_json, kind=place.geometry_kind, boundary_id=None
        )


def apply_canonical_geometry_to_substrates(
    session: Session,
    *,
    canon: StylebookLocationCanonical,
    substrate_ids: list[int],
    visible_project_ids: list[int],
    shown: Mapping[str, Any] | None = None,
) -> GeometryApplyResult:
    """Give selected linked saved places the catalog geography and purge matching cache rows.

    When the record is linked to a stored boundary, the saved place gets the link. Otherwise it
    gets a copy of the record's own shape. A record with no shape raises
    ``NoGeographyToApplyError`` before any write, because a load can have removed its outline
    after the editor saw it, and the saved places may have shapes that an editor drew. For the same
    reason, ``ShapeChangedError`` is raised when the record has another shape than ``shown``, the
    shape that the editor saw.
    """
    requested = list(dict.fromkeys(int(sid) for sid in substrate_ids))
    visible = {int(pid) for pid in visible_project_ids}
    canonical_id = str(canon.id)
    now = datetime.now(UTC)

    skipped: list[GeometryApplySkip] = []
    found: list[SubstrateLocation] = []

    for sid in requested:
        loc = session.get(SubstrateLocation, sid)
        if loc is None or loc.id is None:
            skipped.append(GeometryApplySkip(id=sid, reason=SKIP_NOT_FOUND))
            continue
        if int(loc.project_id) not in visible:
            skipped.append(GeometryApplySkip(id=sid, reason=SKIP_NOT_VISIBLE))
            continue
        if str(loc.stylebook_location_canonical_id or "") != canonical_id:
            skipped.append(GeometryApplySkip(id=sid, reason=SKIP_NOT_LINKED))
            continue
        found.append(loc)

    places, dropped = _lock_places_of_record(session, found, canonical_id=canonical_id)
    skipped.extend(dropped)
    lock_shapes(session, records=[canon])
    gj = place_shape(session, canon)
    if gj is None:
        raise NoGeographyToApplyError("This location has no geography to apply")
    if shown is not None and not same_geometry_shape(shown, gj):
        raise ShapeChangedError

    cell = apply_h3_fields(geometry_json=gj)  # once: it is slow for a large outline
    for loc, saved_shape in zip(places, place_shapes(session, places), strict=True):
        # Provenance policy: an identical shape with the same link keeps the place's own kind. Any
        # other shape or link takes the canonical's kind, which may be None. The kind is never
        # derived from the shape here. The link to a stored boundary always comes from the
        # canonical, because the editor chose the canonical's geography.
        if loc.boundary_id == canon.boundary_id and same_geometry_shape(gj, saved_shape):
            kind = loc.geometry_kind
        else:
            kind = canon.geometry_kind
        assign_geojson_geometry_exact_kind(
            session, loc, gj, kind=kind, boundary_id=canon.boundary_id, cell=cell
        )
        mark_geometry_editorial_override(loc)
        loc.updated_at = now
        session.add(loc)

    cache_rows_purged = 0
    if places:
        cache_rows_purged = _purge_matching_location_cache_rows(
            session,
            canon=canon,
            updated=places,
        )

    return GeometryApplyResult(
        updated_ids=tuple(int(loc.id) for loc in places if loc.id is not None),
        skipped=tuple(skipped),
        cache_rows_purged=cache_rows_purged,
    )


def _lock_places_of_record(
    session: Session, places: list[SubstrateLocation], *, canonical_id: str
) -> tuple[list[SubstrateLocation], list[GeometryApplySkip]]:
    """Lock and read again the places that are linked to the record. Returns them, and the others.

    Another request can delete a place, or link it to another record, until the lock is there.
    """
    ids = [int(loc.id) for loc in places if loc.id is not None]
    locked = lock_places_of_record(session, canonical_id, ids)
    left = [place_id for place_id in ids if place_id not in locked]
    exist = set(
        session.exec(select(SubstrateLocation.id).where(col(SubstrateLocation.id).in_(left))).all()
    )
    skipped = [
        GeometryApplySkip(
            id=place_id, reason=SKIP_NOT_LINKED if place_id in exist else SKIP_NOT_FOUND
        )
        for place_id in left
    ]
    return [loc for loc in places if inspect(loc).identity[0] in locked], skipped


def adopt_saved_place_geometry(
    session: Session,
    *,
    canon: StylebookLocationCanonical,
    place: SubstrateLocation,
    shown: Mapping[str, Any] | None = None,
) -> bool:
    """Give a record the geography of one of its saved places. False when the place has none.

    A place that is linked to a stored boundary gives the link. The shape never comes from the
    caller, because a shape that an editor saw on a map can be older than the outline. ``shown`` is
    that shape. It is only compared, and ``ShapeChangedError`` says that the place has another one
    now, or none.

    The record gets all of the geography, also when it has the same shape already. So a place with
    a shape of its own ends the link of the record.

    Raises ``LookupError`` when one of the rows is gone or the place is not linked to the record.
    """
    hold_boundary_shapes(session)
    take_merge_turn(session, [str(canon.id)])
    lock_shapes(session, places=[place])
    if str(place.stylebook_location_canonical_id or "") != str(canon.id):
        # Before the lock on the record: see ``lock_places_of_record``.
        raise LookupError("saved place not linked to this record")
    lock_shapes(session, records=[canon])
    shape = place_shape(session, place)
    if shown is not None and not same_geometry_shape(shown, shape):
        raise ShapeChangedError
    if shape is None:
        return False
    assign_geojson_geometry_exact_kind(
        session, canon, shape, kind=place.geometry_kind, boundary_id=place.boundary_id
    )
    canon.updated_at = datetime.now(UTC)
    session.add(canon)
    return True


def _purge_matching_location_cache_rows(
    session: Session,
    *,
    canon: StylebookLocationCanonical,
    updated: list[SubstrateLocation],
) -> int:
    project_ids = sorted({int(loc.project_id) for loc in updated})
    keys: set[str] = set()
    label_key = normalize_substrate_cache_query(str(canon.label or ""))
    if label_key:
        keys.add(label_key)
    alias_rows = session.exec(
        select(StylebookLocationAlias.normalized_alias).where(
            StylebookLocationAlias.location_canonical_id == str(canon.id),
            StylebookLocationAlias.suppressed.is_(False),
        )
    ).all()
    for alias in alias_rows:
        key = str(alias or "").strip()
        if key:
            keys.add(key)
    for loc in updated:
        for raw in (loc.name, loc.normalized_name):
            key = normalize_substrate_cache_query(str(raw or ""))
            if key:
                keys.add(key)
    if not project_ids or not keys:
        return 0
    cache_ids = [
        int(row)
        for row in session.exec(
            select(SubstrateLocationCache.id).where(
                col(SubstrateLocationCache.project_id).in_(project_ids),
                col(SubstrateLocationCache.normalized_query).in_(sorted(keys)),
            )
        ).all()
        if row is not None
    ]
    if not cache_ids:
        return 0
    session.exec(
        delete(SubstrateLocationCache).where(col(SubstrateLocationCache.id).in_(cache_ids))
    )
    return len(cache_ids)
