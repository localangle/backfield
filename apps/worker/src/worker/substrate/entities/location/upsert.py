"""Location geometry, cache rows, and durable location upserts for substrate persistence."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from backfield_db import BackfieldBoundary, SubstrateLocation, SubstrateLocationCache
from backfield_entities.entities.location.geometry_apply import (
    clear_geometry_editorial_override,
    substrate_has_editorial_geometry_override,
)
from backfield_entities.geo.area_disposition import (
    ABSTAINED_AMBIGUOUS_BOUNDARY,
    ABSTAINED_NO_BOUNDARY,
    DISPOSITION_KEY,
    OUTLINE_GONE_BEFORE_SAVE,
    STREET_ABSTENTIONS,
)
from backfield_entities.geo.boundary_lock import hold_boundary_shapes
from backfield_entities.geo.boundary_lookup import visible_boundary_geometry
from backfield_entities.geo.geometry_bind import (
    assign_geojson_geometry_exact_kind,
    geometry_bind_value,
    geometry_is_geography_safe,
)
from backfield_entities.geo.geometry_kind import (
    GEOMETRY_KIND_BOUNDARY,
    normalize_geometry_kind,
    resolve_stored_kind,
    same_geometry_shape,
)
from backfield_entities.geo.h3_index import derive_h3_index
from backfield_entities.geo.place_shape import place_shape
from backfield_entities.ingest.geocode_cache.fingerprint import (
    substrate_location_cache_query_fingerprint,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import object_session
from sqlmodel import Session, col, select

from worker.substrate.common import _normalize_name, _sha256_hex, _utcnow

logger = logging.getLogger(__name__)

# Consolidated place payload key from GeocodeAgent (ignored by geometry/canonical logic).
_AGATE_GEOCODE_ROUTER_AUDIT_KEY = "agate_geocode_router_audit"

# Fine-grained POIs sharing one Stylebook canonical still get distinct substrate rows.
_FINE_GRAINED_LOCATION_TYPES_DISAMBIGUATE_BY_NAME = frozenset(
    {
        "place",
        "point",
        "address",
        "intersection_road",
        "intersection_highway",
        "street_road",
    }
)
# Admin types: Stylebook candidate IDs must not collapse distinct names
# (Bucktown vs Uptown both carrying the same poisoned canonical UUID).
_ADMIN_LOCATION_TYPES_DISAMBIGUATE_BY_NAME = frozenset(
    {
        "neighborhood",
        "city",
        "town",
        "village",
        "county",
        "community_area",
        "borough",
        "suburb",
        "district",
        "ward",
        "region_city",
        "political_district",
    }
)
_STYLEBOOK_LOCATION_TYPES_DISAMBIGUATE_BY_NAME = (
    _FINE_GRAINED_LOCATION_TYPES_DISAMBIGUATE_BY_NAME | _ADMIN_LOCATION_TYPES_DISAMBIGUATE_BY_NAME
)


_LINE_GEOMETRY_TYPES = ("LineString", "MultiLineString")
_POLYGON_GEOMETRY_TYPES = ("Polygon", "MultiPolygon")


@dataclass(frozen=True)
class LocationUpsertResult:
    location: SubstrateLocation
    created: bool
    updated: bool


def _router_audit_from_place_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    raw = entry.get(_AGATE_GEOCODE_ROUTER_AUDIT_KEY)
    return raw if isinstance(raw, dict) else None


def _place_extract_persist_fields_from_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Fields from the geocode ``entry`` merged into ``SubstrateLocation.source_details_json``."""
    # Always written, so a later link or point replaces an earlier decision to store no shape.
    out: dict[str, Any] = {DISPOSITION_KEY: entry.get(DISPOSITION_KEY)}
    comps = entry.get("components")
    if isinstance(comps, dict):
        out["place_extract_components"] = comps
    kind = entry.get("address_place_kind")
    if isinstance(kind, str) and kind.strip():
        out["address_place_kind"] = kind.strip().lower()
    return out


def _upsert_location_cache(
    session: Session,
    *,
    project_id: int,
    query_text: str,
    location_type: str | None,
    entry: dict[str, Any],
    geocode_type: str | None,
    geocode_layer: str | None = None,
    geometry_kind: str | None = None,
    boundary_id: int | None = None,
    geocode_result: dict[str, Any] | None,
    geometry_json: dict[str, Any] | None,
    geometry_value: object | None,
    geometry_type_str: str | None,
    formatted_address: str | None,
    h3_cell: str | None,
    h3_resolution: int | None,
) -> None:
    normalized_query = _normalize_name(query_text)
    if not normalized_query:
        return

    if geometry_value is None and geometry_json is None and not geocode_result:
        # Nothing came back for this query at all, so there is nothing to cache.
        #
        # Writing the row anyway is how a provider outage becomes permanent.
        # The pilot carried cache rows for "Haiti" and "Syria" with no geometry
        # and no geocode block, written on 2026-12-09 while the geocoder was
        # returning HTTP 401. A cache hit skips the geocoder entirely, so for
        # those queries the row becomes the source of truth and the failure
        # outlives the outage.
        #
        # The test is the RESULT, not ``geocode_type`` and not geometry alone:
        #
        # - ``geocode_type`` is read off the entry, and nothing establishes
        #   that it cannot survive onto a lookup that failed. A guard resting
        #   on an unverified assumption is a guard with a hole in it.
        # - Geometry alone is too strict. Five existing tests in this repo
        #   (test_geocode_layer_persisted, test_persist_lock_order) write a
        #   cache row from a result that carries no geometry, so that shape is
        #   part of the expected contract even though the pilot's 243 rows
        #   happen to contain none of it.
        #
        # ``geocode_result`` is the payload the provider actually returned.
        # Present means something came back; absent with no geometry means
        # nothing did.
        #
        # Measured against the 243 cache rows in the pre-cleanup pilot dump:
        #
        #   no geometry, no result :   2   <- Haiti and Syria, exactly
        #   geometry, no result    :   3   <- identity-resolved, geometry present
        #   geometry and result    : 238
        #   no geometry, result    :   0
        #
        # So this skips those two rows and nothing else.
        return

    fingerprint = substrate_location_cache_query_fingerprint(
        project_id=project_id,
        normalized_query=normalized_query,
        location_type=location_type,
    )

    external_source, external_id = (
        _external_identity_from_geocode_result(
            geocode_result,
            display_name=query_text,
            location_type=location_type,
        )
        if geocode_result
        else (None, None)
    )

    now = _utcnow()
    payload = _cache_payload(entry, geocode_result)
    candidate = SubstrateLocationCache(
        project_id=project_id,
        query_text=query_text,
        normalized_query=normalized_query,
        query_fingerprint=fingerprint,
        request_components_json=None,
        external_source=external_source,
        external_id=external_id,
        location_name=query_text,
        location_type=location_type,
        geocode_type=geocode_type,
        geocode_layer=geocode_layer,
        geometry_kind=geometry_kind,
        boundary_id=boundary_id,
        formatted_address=formatted_address,
        geometry=geometry_value,
        geometry_type=geometry_type_str,
        geometry_json=geometry_json,
        h3_cell=h3_cell,
        h3_resolution=h3_resolution,
        response_payload_json=payload,
    )

    row = _select_location_cache_row_for_update(
        session, project_id=project_id, query_fingerprint=fingerprint
    )
    if row is None:
        # ``FOR UPDATE`` on a missing row locks nothing, so another item may insert the same
        # query between the select above and this insert. Insert inside a savepoint and fall
        # back to updating the winner's row instead of failing the whole persist.
        try:
            with session.begin_nested():
                session.add(candidate)
        except IntegrityError:
            row = _select_location_cache_row_for_update(
                session, project_id=project_id, query_fingerprint=fingerprint
            )
            if row is None:
                raise
    if row is not None:
        _merge_location_cache_row(row, candidate, now=now)
        session.add(row)

    session.flush()


def _cache_payload(entry: dict[str, Any], geocode_result: dict[str, Any] | None) -> dict[str, Any]:
    """The answer that the cache row keeps. An answer that names a boundary has no copy of it."""
    if geocode_result is not None and _boundary_id_from_entry(entry) is not None:
        geocode_result = {k: v for k, v in geocode_result.items() if k != "geometry"}
        entry = {**entry, "geocode": {**entry["geocode"], "result": geocode_result}}
    return {"places_entry": entry, "geocode_result": geocode_result}


def _select_location_cache_row_for_update(
    session: Session, *, project_id: int, query_fingerprint: str
) -> SubstrateLocationCache | None:
    return session.exec(
        select(SubstrateLocationCache)
        .where(
            col(SubstrateLocationCache.project_id) == project_id,
            col(SubstrateLocationCache.query_fingerprint) == query_fingerprint,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def _merge_location_cache_row(
    row: SubstrateLocationCache, candidate: SubstrateLocationCache, *, now: datetime
) -> None:
    """Update an existing cache row with a newer lookup; empty new values keep the old ones."""
    row.query_text = candidate.query_text
    row.normalized_query = candidate.normalized_query
    row.external_source = candidate.external_source or row.external_source
    row.external_id = candidate.external_id or row.external_id
    row.location_name = candidate.location_name
    row.location_type = candidate.location_type or row.location_type
    row.geocode_type = candidate.geocode_type or row.geocode_type
    row.geocode_layer = candidate.geocode_layer or row.geocode_layer
    row.formatted_address = candidate.formatted_address or row.formatted_address
    row.geometry_type = candidate.geometry_type or row.geometry_type
    if candidate.boundary_id is not None:
        # The shape is in the boundary store, so an older shape on the row goes away.
        row.boundary_id = candidate.boundary_id
        row.geometry_kind = candidate.geometry_kind
        row.geometry = None
        row.geometry_json = None
    elif candidate.geometry_json:
        # The kind follows the geometry. An identical shape keeps its stored kind, NULL included:
        # only the backfill labels a legacy row. A bbox or other member does not change the shape.
        if not same_geometry_shape(candidate.geometry_json, row.geometry_json):
            row.geometry_kind = candidate.geometry_kind
        row.boundary_id = None
        # Also when it is empty: PostGIS cannot store each shape, and the old value is another one.
        row.geometry = candidate.geometry
        row.geometry_json = candidate.geometry_json
    row.h3_cell = candidate.h3_cell or row.h3_cell
    row.h3_resolution = (
        candidate.h3_resolution if candidate.h3_resolution is not None else row.h3_resolution
    )
    row.response_payload_json = candidate.response_payload_json
    row.updated_at = now


def _delete_location_cache(
    session: Session,
    *,
    project_id: int,
    query_text: str,
    location_type: str | None,
) -> None:
    """Remove a previously accepted cache row.

    This is for a review or rejection outcome, and for a street that has no line: the row can
    still hold the street's old box.
    """
    normalized_query = _normalize_name(query_text)
    if not normalized_query:
        return
    fingerprint = substrate_location_cache_query_fingerprint(
        project_id=project_id,
        normalized_query=normalized_query,
        location_type=location_type,
    )
    row = session.exec(
        select(SubstrateLocationCache).where(
            col(SubstrateLocationCache.project_id) == project_id,
            col(SubstrateLocationCache.query_fingerprint) == fingerprint,
        )
    ).first()
    if row is not None:
        session.delete(row)
        session.flush()


def _stylebook_prefixed_external_id(value: str) -> str:
    """Return ``stylebook:{canonical_uuid}`` for substrate ``external_id`` (no name suffix)."""
    s = _stylebook_canonical_uuid_only(str(value).strip())
    if not s:
        return ""
    return f"stylebook:{s}"


def _stylebook_canonical_uuid_only(canonical_or_prefixed: str) -> str:
    """Strip ``stylebook:`` and any prior POI name suffix from a canonical key."""
    s = str(canonical_or_prefixed).strip()
    if not s:
        return s
    if s.lower().startswith("stylebook:"):
        s = s.split(":", 1)[1].strip()
    if ":" in s:
        uuid_part, _suffix = s.split(":", 1)
        return uuid_part.strip() or s
    return s


def _stylebook_identity_disambiguates_by_name(location_type: str | None) -> bool:
    if not location_type:
        return False
    return location_type.lower() in _STYLEBOOK_LOCATION_TYPES_DISAMBIGUATE_BY_NAME


def _geocoder_identity_disambiguates_by_name(location_type: str | None) -> bool:
    """Geocoder provider ids only need POI-level disambiguation, not admin types."""
    if not location_type:
        return False
    return location_type.lower() in _FINE_GRAINED_LOCATION_TYPES_DISAMBIGUATE_BY_NAME


def _stylebook_place_name_identity_suffix(display_name: str) -> str:
    normalized = _normalize_name(display_name)
    if not normalized:
        return ""
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    if not slug:
        slug = _sha256_hex(normalized)[:16]
    return slug[:64]


def _stylebook_location_external_id(
    canonical_key: str,
    *,
    display_name: str,
    location_type: str | None,
) -> str:
    base = _stylebook_prefixed_external_id(canonical_key)
    if not base:
        return base
    if not _stylebook_identity_disambiguates_by_name(location_type):
        return base
    suffix = _stylebook_place_name_identity_suffix(display_name)
    if suffix:
        return f"{base}:{suffix}"
    return base


def _geocoder_location_external_id(
    raw_id: str,
    *,
    display_name: str,
    location_type: str | None,
) -> str:
    """Disambiguate shared geocoder address/building ids for fine-grained POIs."""
    base = str(raw_id).strip()
    if not base:
        return base
    if not _geocoder_identity_disambiguates_by_name(location_type):
        return base
    suffix = _stylebook_place_name_identity_suffix(display_name)
    if suffix:
        return f"{base}:{suffix}"
    return base


def _external_identity_from_geocode_result(
    result: dict[str, Any],
    *,
    display_name: str = "",
    location_type: str | None = None,
) -> tuple[str | None, str | None]:
    canonical_id = result.get("canonical_id")
    if canonical_id is not None:
        raw = str(canonical_id).strip()
        if raw:
            return (
                "stylebook_location",
                _stylebook_location_external_id(
                    raw,
                    display_name=display_name,
                    location_type=location_type,
                ),
            )

    rid = result.get("id")
    if rid is None:
        return None, None
    rid_str = str(rid).strip()
    if rid_str.startswith("stylebook:"):
        return (
            "stylebook_location",
            _stylebook_location_external_id(
                rid_str,
                display_name=display_name,
                location_type=location_type,
            ),
        )
    if rid_str.startswith("wof:"):
        return "wof", rid_str
    if rid_str.startswith("pelias:"):
        return "pelias", rid_str
    if rid_str.startswith("geocodio:"):
        return "geocodio", rid_str
    if rid_str.startswith("h3:"):
        # H3 cells are spatial buckets, not place identity. Distinct POIs in the same
        # building can share a cell and must remain separate substrate rows.
        return None, None
    return (
        "geocoder",
        _geocoder_location_external_id(
            rid_str,
            display_name=display_name,
            location_type=location_type,
        ),
    )


def _raw_entry_id_for_source_details(entry: dict[str, Any], *, display_name: str) -> Any:
    raw = entry.get("id")
    if not isinstance(raw, str):
        return raw
    value = raw.strip()
    if value.startswith("h3:"):
        suffix = _normalize_name(display_name)
        if suffix:
            return f"{value}:{suffix}"
    return raw


def _fingerprint_for_location(
    *,
    project_id: int,
    location_type: str | None,
    external_source: str | None,
    external_id: str | None,
    geometry_json: dict[str, Any] | None,
    formatted_address: str | None,
    display_name: str,
) -> str:
    payload = {
        "project_id": project_id,
        "location_type": location_type,
        "external_source": external_source,
        "external_id": external_id,
        "geometry_json": geometry_json,
        "formatted_address": formatted_address,
        "display_name": display_name,
    }
    return _sha256_hex(json.dumps(payload, sort_keys=True, default=str))


def location_identities_for_entries(
    *, project_id: int, entries: Iterable[tuple[str, dict[str, Any]]]
) -> tuple[set[str], set[tuple[str, str]]]:
    """Identity fingerprints and (source, id) pairs that the entries' upserts will look up."""
    fingerprints: set[str] = set()
    external_identities: set[tuple[str, str]] = set()
    for bucket, entry in entries:
        fields = _location_fields_for_entry(project_id=project_id, bucket=bucket, entry=entry)
        if fields is None:
            continue
        fingerprints.add(fields.fingerprint)
        if fields.external_source and fields.external_id:
            external_identities.add((fields.external_source, fields.external_id))
    return fingerprints, external_identities


def _replaces_street_box(bucket: str, entry: dict[str, Any]) -> bool:
    """True when the entry is a new answer for a street: a line, or the decision to have no shape.

    An entry in review is not an answer. The geocoder can be down, and then the older rows must
    stay as they are.
    """
    if bucket == "needs_review" or str(entry.get("type") or "").lower() != "street_road":
        return False
    if entry.get(DISPOSITION_KEY) in STREET_ABSTENTIONS:
        return True
    geometry_json = _geometry_json_from_entry(entry)
    return geometry_json is not None and geometry_json.get("type") in _LINE_GEOMETRY_TYPES


def replaced_street_names(entries: Iterable[tuple[str, dict[str, Any]]]) -> set[str]:
    """Normalized names of the streets whose older rows the entries' upserts can change."""
    return {
        _normalize_name(_display_name_for_place_entry(entry))
        for bucket, entry in entries
        if _replaces_street_box(bucket, entry)
    }


def _older_street_rows(
    session: Session, *, project_id: int, normalized: str
) -> list[SubstrateLocation]:
    """Rows of the same street that hold a box or an editor's shape, locked.

    A street used to be saved with the id of the box that a geocoder or a model made, so the
    identity of the new line does not find these rows. A row with a Stylebook identity is left to
    an entry with that identity. A row with an editor's shape comes first, so that the street
    keeps that shape.
    """
    rows = session.exec(
        select(SubstrateLocation)
        .where(
            col(SubstrateLocation.project_id) == project_id,
            col(SubstrateLocation.location_type) == "street_road",
            col(SubstrateLocation.normalized_name) == normalized,
            col(SubstrateLocation.external_source).is_distinct_from("stylebook_location"),
        )
        .order_by(col(SubstrateLocation.id))
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).all()
    edited = [row for row in rows if substrate_has_editorial_geometry_override(row)]
    boxed = [
        row
        for row in rows
        if row.geometry_type in _POLYGON_GEOMETRY_TYPES
        and not substrate_has_editorial_geometry_override(row)
    ]
    return [*edited, *boxed]


def _iter_place_entries(places: dict[str, Any]) -> Iterable[tuple[str, dict[str, Any]]]:
    areas = places.get("areas") if isinstance(places.get("areas"), dict) else {}
    for bucket in ("states", "counties", "cities", "neighborhoods", "regions", "other"):
        items = areas.get(bucket)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                yield f"areas.{bucket}", item

    points = places.get("points")
    if isinstance(points, list):
        for item in points:
            if isinstance(item, dict):
                yield "points", item

    needs = places.get("needs_review")
    if isinstance(needs, list):
        for item in needs:
            if isinstance(item, dict):
                yield "needs_review", item


def _display_name_for_place_entry(entry: dict[str, Any]) -> str:
    loc = entry.get("location")
    if isinstance(loc, str) and loc.strip():
        return loc.strip()
    if isinstance(loc, dict):
        full = loc.get("full")
        if isinstance(full, str) and full.strip():
            return full.strip()
    formatted = entry.get("formatted_address")
    if isinstance(formatted, str) and formatted.strip():
        return formatted.strip()
    original = entry.get("original_text")
    if isinstance(original, str) and original.strip():
        return original.strip()
    return "Unknown location"


def _h3_parts_from_geometry(
    geometry_json: dict[str, Any] | None,
) -> tuple[str | None, int | None]:
    derived = derive_h3_index(geometry_json)
    if derived is None:
        return None, None
    return derived.h3_cell, derived.h3_resolution


def _raw_geometry_json_from_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    geocode = entry.get("geocode") if isinstance(entry.get("geocode"), dict) else None
    result = geocode.get("result") if geocode and isinstance(geocode.get("result"), dict) else None
    if result and isinstance(result.get("geometry"), dict):
        return dict(result["geometry"])
    if isinstance(entry.get("geometry"), dict):
        return dict(entry["geometry"])
    return None


def _geometry_json_from_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Entry geometry, or None when it cannot be stored (e.g. a world-sized bounding box)."""
    geometry_json = _raw_geometry_json_from_entry(entry)
    if geometry_json is not None and not geometry_is_geography_safe(geometry_json):
        logger.warning(
            "Dropping geometry too wide to store for place %r",
            _display_name_for_place_entry(entry),
        )
        return None
    return geometry_json


def _formatted_address_from_entry(entry: dict[str, Any]) -> str | None:
    geocode = entry.get("geocode") if isinstance(entry.get("geocode"), dict) else None
    result = geocode.get("result") if geocode and isinstance(geocode.get("result"), dict) else None
    if result:
        formatted = result.get("formatted_address") or result.get("processed_str")
        if isinstance(formatted, str) and formatted.strip():
            return formatted.strip()
    formatted = entry.get("formatted_address")
    if isinstance(formatted, str) and formatted.strip():
        return formatted.strip()
    return None


def _geocode_layer_from_entry(entry: dict[str, Any]) -> str | None:
    """The granularity the geocoder reported, e.g. ``address``, ``locality``, ``county``.

    Pelias returns it as ``layer``; providers that do not report one leave this
    ``None``, which means "not reported" rather than "unknown granularity".
    """
    geocode = entry.get("geocode") if isinstance(entry.get("geocode"), dict) else None
    result = geocode.get("result") if geocode and isinstance(geocode.get("result"), dict) else None
    if not result:
        return None
    layer = result.get("geocode_layer")
    if isinstance(layer, str) and layer.strip():
        return layer.strip().lower()
    return None


def _geometry_kind_from_entry(entry: dict[str, Any]) -> str | None:
    """The kind the geocode agent labeled the result with, or None when absent or unknown."""
    geocode = entry.get("geocode") if isinstance(entry.get("geocode"), dict) else None
    result = geocode.get("result") if geocode and isinstance(geocode.get("result"), dict) else None
    if not result:
        return None
    return normalize_geometry_kind(result.get("geometry_kind"))


def _boundary_id_from_entry(entry: dict[str, Any]) -> int | None:
    """The stored boundary the geocode agent linked the place to, or None."""
    geocode = entry.get("geocode") if isinstance(entry.get("geocode"), dict) else None
    result = geocode.get("result") if geocode and isinstance(geocode.get("result"), dict) else None
    boundary_id = result.get("boundary_id") if result else None
    if isinstance(boundary_id, int) and not isinstance(boundary_id, bool):
        return boundary_id
    return None


def _geocode_meta_from_entry(entry: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    geocode = entry.get("geocode") if isinstance(entry.get("geocode"), dict) else None
    if not geocode:
        return None, None
    geocode_type = geocode.get("geocode_type")
    geocode_type_str = str(geocode_type) if geocode_type is not None else None
    result = geocode.get("result") if isinstance(geocode.get("result"), dict) else None
    return geocode_type_str, result


# Shared location rows are referenced by foreign keys from mentions and semantic documents, and
# every inserted child row takes ``FOR KEY SHARE`` on its parent.
# ``with_for_update(key_share=True)`` renders ``FOR NO KEY UPDATE``: it still excludes other
# writers but does not conflict with that check, so items that only insert child rows no longer
# wait on (and deadlock with) items that are updating the location. Use it for every explicit
# lock on ``substrate_location``.


def _lock_substrate_location_row(session: Session, location_id: int) -> SubstrateLocation:
    row = session.exec(
        select(SubstrateLocation)
        .where(col(SubstrateLocation.id) == int(location_id))
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise RuntimeError(f"substrate_location id={location_id} disappeared during upsert lock")
    return row


def _select_existing_substrate_location(
    session: Session,
    *,
    project_id: int,
    external_source: str | None,
    external_id: str | None,
    fingerprint: str,
) -> SubstrateLocation | None:
    """Load an existing durable location row with ``FOR UPDATE`` when found.

    ``populate_existing`` refreshes a copy this session loaded earlier, so the merge that
    follows compares against the committed row and not a stale copy.
    """
    if external_source and external_id:
        row = session.exec(
            select(SubstrateLocation)
            .where(
                col(SubstrateLocation.project_id) == project_id,
                col(SubstrateLocation.external_source) == external_source,
                col(SubstrateLocation.external_id) == external_id,
            )
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        ).first()
        if row is not None:
            return row
    return session.exec(
        select(SubstrateLocation)
        .where(
            col(SubstrateLocation.project_id) == project_id,
            col(SubstrateLocation.identity_fingerprint) == fingerprint,
        )
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).first()


def _fetch_substrate_location_after_unique_violation(
    session: Session,
    *,
    project_id: int,
    external_source: str | None,
    external_id: str | None,
    identity_fingerprint: str,
) -> SubstrateLocation | None:
    """Re-load row after concurrent insert hit ``uq_substrate_location_*``."""
    if external_source and external_id:
        row = session.exec(
            select(SubstrateLocation).where(
                col(SubstrateLocation.project_id) == project_id,
                col(SubstrateLocation.external_source) == external_source,
                col(SubstrateLocation.external_id) == external_id,
            )
        ).first()
        if row is not None:
            return row
    return session.exec(
        select(SubstrateLocation).where(
            col(SubstrateLocation.project_id) == project_id,
            col(SubstrateLocation.identity_fingerprint) == identity_fingerprint,
        )
    ).first()


def _current_shape(loc: SubstrateLocation) -> dict[str, Any] | None:
    """The shape that the place has now, before a merge."""
    session = object_session(loc)
    return loc.geometry_json if session is None else place_shape(session, loc)


def _apply_substrate_location_merge(
    loc: SubstrateLocation,
    *,
    display_name: str,
    normalized: str,
    location_type_str: str | None,
    status: str,
    external_source: str | None,
    external_id: str | None,
    fingerprint: str,
    geocode_type: str | None,
    geocode_layer: str | None = None,
    geometry_kind: str | None = None,
    boundary_id: int | None = None,
    formatted_address: str | None,
    details: dict[str, Any],
    geometry_value: object | None,
    geometry_type_str: str | None,
    geometry_json: dict[str, Any] | None,
    geocode_router_audit_json: dict[str, Any] | None,
    h3_cell: str | None,
    h3_resolution: int | None,
    clear_geocode_identity: bool = False,
    drop_unlinked_shape: bool = False,
) -> None:
    """Update an existing place from a new entry.

    ``boundary_id`` links the place, and the caller then gives no geometry: the shape is in the
    boundary store.
    """
    now = _utcnow()
    keep_editorial_geometry = substrate_has_editorial_geometry_override(loc)
    if keep_editorial_geometry:
        # A place that the geocoder could not find has the same identity each time. An editor then
        # gives it a shape, and the next story brings the same rejection. The rejection says
        # nothing about the shape of the editor, or about an address that the editor typed, so it
        # must not clear them.
        clear_geocode_identity = False
    else:
        # A mark with no shape protects nothing, and it must not protect the shape of this entry.
        clear_geometry_editorial_override(loc)
    loc.name = display_name
    loc.normalized_name = normalized
    loc.location_type = location_type_str or loc.location_type
    loc.status = status
    loc.identity_fingerprint = fingerprint
    loc.source_kind = "agate_geocode"
    prev_details = loc.source_details_json if isinstance(loc.source_details_json, dict) else {}
    loc.source_details_json = {**prev_details, **details}
    if clear_geocode_identity:
        loc.external_source = None
        loc.external_id = None
        loc.geocode_type = None
        loc.geocode_layer = None
        loc.geometry_kind = None
        loc.boundary_id = None
        loc.formatted_address = None
        loc.geometry = None
        loc.geometry_type = None
        loc.geometry_json = None
        loc.h3_cell = None
        loc.h3_resolution = None
    else:
        loc.external_source = external_source or loc.external_source
        loc.external_id = external_id or loc.external_id
        loc.geocode_type = geocode_type or loc.geocode_type
        loc.geocode_layer = geocode_layer or loc.geocode_layer
        loc.formatted_address = formatted_address or loc.formatted_address
        if not keep_editorial_geometry:
            loc.geometry_type = geometry_type_str or loc.geometry_type
            if boundary_id is not None:
                loc.boundary_id = boundary_id
                loc.geometry_kind = geometry_kind
                loc.geometry = None
                loc.geometry_json = None
            elif geometry_json:
                # The kind follows the geometry. An identical shape keeps its stored kind, NULL
                # included: only the backfill labels a legacy row. A changed shape takes the
                # incoming kind, and a point's kind is None. The entry also names no boundary, so
                # a link goes, unless the entry has the very outline that the place is linked to.
                if not same_geometry_shape(geometry_json, _current_shape(loc)):
                    loc.geometry_kind = geometry_kind
                    loc.boundary_id = None
                if loc.boundary_id is None:
                    # Also when it is empty: PostGIS cannot store each shape, and the searches
                    # must not find the place by an older one.
                    loc.geometry = geometry_value
                    loc.geometry_json = geometry_json
            elif drop_unlinked_shape and loc.boundary_id is None:
                # The place was found again by its Stylebook identity, and it still has an old
                # box, or the type of a deleted outline. A linked place keeps its link,
                # because another mention may have named it more exactly.
                loc.geometry = None
                loc.geometry_type = None
                loc.geometry_json = None
                loc.geometry_kind = None
                loc.h3_cell = None
                loc.h3_resolution = None
    has_new_shape = geometry_json is not None or boundary_id is not None
    if has_new_shape and not clear_geocode_identity and not keep_editorial_geometry:
        loc.h3_cell = h3_cell
        loc.h3_resolution = h3_resolution
    # Latest ingest wins when the payload carries an audit dict (Advanced path).
    if geocode_router_audit_json is not None:
        loc.geocode_router_audit_json = geocode_router_audit_json
    loc.updated_at = now


@dataclass(frozen=True)
class _LocationEntryFields:
    """What a place entry contributes to its ``substrate_location`` row (no session needed)."""

    display_name: str
    normalized: str
    location_type_str: str | None
    geometry_json: dict[str, Any] | None
    geometry_type_str: str | None
    h3_cell: str | None
    h3_resolution: int | None
    formatted_address: str | None
    geocode_type: str | None
    geocode_layer: str | None
    geometry_kind: str | None
    boundary_id: int | None
    geocode_result: dict[str, Any] | None
    authoritative_rejection: bool
    external_source: str | None
    external_id: str | None
    fingerprint: str


def _location_fields_for_entry(
    *, project_id: int, bucket: str, entry: dict[str, Any]
) -> _LocationEntryFields | None:
    """Derive the row identity and geocode fields for a place entry (None when it has no name).

    Pure in the entry, so the ordered row pre-lock and the upsert always agree on which
    ``substrate_location`` row an entry maps to.
    """
    display_name = _display_name_for_place_entry(entry)
    normalized = _normalize_name(display_name)
    if not normalized:
        return None

    location_type = entry.get("type")
    location_type_str = str(location_type).lower() if location_type is not None else None

    geocoded = entry.get("geocoded")
    geometry_json = _geometry_json_from_entry(entry)
    geometry_type = geometry_json.get("type") if geometry_json else None
    geometry_type_str = str(geometry_type) if geometry_type else None
    h3_cell, h3_resolution = _h3_parts_from_geometry(geometry_json)
    formatted_address = _formatted_address_from_entry(entry)
    geocode_layer = _geocode_layer_from_entry(entry)
    geocode_type, geocode_result = _geocode_meta_from_entry(entry)
    # A stored geometry always gets a kind. An LLM geocoder keeps its llm_box label; any
    # other label is used only when it fits the shape; otherwise the shape decides.
    geometry_kind = resolve_stored_kind(
        geocode_type, geometry_json, label=_geometry_kind_from_entry(entry)
    )
    boundary_id = _boundary_id_from_entry(entry)
    disposition = str(entry.get("geocode_disposition") or "").strip().lower()
    authoritative_rejection = bucket == "needs_review" and (
        geocoded is False
        or bool(entry.get("geocode_qa_code"))
        or bool(entry.get("reason"))
        or disposition in {"deferred", "rejected"}
    )
    if authoritative_rejection:
        geometry_json = None
        geometry_type_str = None
        h3_cell = None
        h3_resolution = None
        formatted_address = None
        geocode_layer = None
        geometry_kind = None
        boundary_id = None
        geocode_type = None
        geocode_result = None

    external_source: str | None = None
    external_id: str | None = None
    if isinstance(geocode_result, dict):
        external_source, external_id = _external_identity_from_geocode_result(
            geocode_result,
            display_name=display_name,
            location_type=location_type_str,
        )

    fingerprint = _fingerprint_for_location(
        project_id=project_id,
        location_type=location_type_str,
        external_source=external_source,
        external_id=external_id,
        geometry_json=geometry_json,
        formatted_address=formatted_address,
        display_name=display_name,
    )
    return _LocationEntryFields(
        display_name=display_name,
        normalized=normalized,
        location_type_str=location_type_str,
        geometry_json=geometry_json,
        geometry_type_str=geometry_type_str,
        h3_cell=h3_cell,
        h3_resolution=h3_resolution,
        formatted_address=formatted_address,
        geocode_type=geocode_type,
        geocode_layer=geocode_layer,
        geometry_kind=geometry_kind,
        boundary_id=boundary_id,
        geocode_result=geocode_result,
        authoritative_rejection=authoritative_rejection,
        external_source=external_source,
        external_id=external_id,
        fingerprint=fingerprint,
    )


def _upsert_location(
    session: Session,
    *,
    project_id: int,
    bucket: str,
    entry: dict[str, Any],
    run_id: str,
    graph_id: str,
    update_existing: bool = True,
) -> LocationUpsertResult | None:
    fields = _location_fields_for_entry(project_id=project_id, bucket=bucket, entry=entry)
    if fields is None:
        return None
    display_name = fields.display_name
    normalized = fields.normalized
    location_type_str = fields.location_type_str
    geometry_json = fields.geometry_json
    geometry_type_str = fields.geometry_type_str
    h3_cell = fields.h3_cell
    h3_resolution = fields.h3_resolution
    boundary_id = fields.boundary_id
    outline_removed = False
    drop_unlinked_shape = entry.get(DISPOSITION_KEY) in (
        ABSTAINED_NO_BOUNDARY,
        ABSTAINED_AMBIGUOUS_BOUNDARY,
    )
    if boundary_id is not None:
        # The place gets the link and not the outline, also when the entry has a copy of it. The
        # outline is only read here for its type and map cell. A persist already holds the shapes.
        hold_boundary_shapes(session)
        outline = visible_boundary_geometry(session, project_id=project_id, boundary_id=boundary_id)
        geometry_json = None
        geometry_type_str = str(outline["type"]) if outline is not None else None
        h3_cell, h3_resolution = _h3_parts_from_geometry(outline)
        if outline is None:
            # The boundary was removed after the agent found it. The place stays, with no shape.
            logger.warning("Boundary %s for place %r is gone", boundary_id, fields.display_name)
            # A boundary that exists, and that the project cannot see, is not a removed one.
            outline_removed = session.get(BackfieldBoundary, boundary_id) is None
            boundary_id = None
            drop_unlinked_shape = True
    geometry_value = geometry_bind_value(session, geometry_json) if geometry_json else None
    formatted_address = fields.formatted_address
    geocode_type = fields.geocode_type
    geocode_layer = fields.geocode_layer
    geometry_kind = GEOMETRY_KIND_BOUNDARY if boundary_id is not None else fields.geometry_kind
    geocode_result = fields.geocode_result
    authoritative_rejection = fields.authoritative_rejection
    external_source = fields.external_source
    external_id = fields.external_id
    fingerprint = fields.fingerprint
    geocoded = entry.get("geocoded")

    router_audit = _router_audit_from_place_entry(entry)

    # Status semantics (intentionally simple for now):
    # - provisional: extracted/geocoded-ish row but not editorially confirmed
    # - resolved: geocoder returned a usable identity/geometry payload
    # - needs_review: explicit review bucket / partial failures
    # - failed: explicitly not geocoded / hard failure entries
    status = "provisional"
    if bucket == "needs_review":
        status = "needs_review"
    elif geocoded is False:
        status = "failed"
    elif geocode_result and (geometry_json or boundary_id is not None):
        status = "resolved"

    loc = _select_existing_substrate_location(
        session,
        project_id=project_id,
        external_source=external_source,
        external_id=external_id,
        fingerprint=fingerprint,
    )
    street_abstained = entry.get(DISPOSITION_KEY) in STREET_ABSTENTIONS
    if update_existing and _replaces_street_box(bucket, entry):
        older = _older_street_rows(session, project_id=project_id, normalized=normalized)
        if loc is None and older:
            loc = older[0]
        for row in older:
            if row is loc or substrate_has_editorial_geometry_override(row):
                continue
            assign_geojson_geometry_exact_kind(
                session, row, geometry_json, kind=geometry_kind, boundary_id=None
            )
            row.geocode_type = geocode_type or row.geocode_type
            row.formatted_address = formatted_address or row.formatted_address
            row.source_details_json = {
                **(row.source_details_json or {}),
                DISPOSITION_KEY: entry.get(DISPOSITION_KEY),
            }
            row.updated_at = _utcnow()
            session.add(row)
    if street_abstained and loc is not None:
        # An earlier line is not an estimate, so only a box goes away.
        drop_unlinked_shape = loc.geometry_type in _POLYGON_GEOMETRY_TYPES

    details = {
        "graph_id": graph_id,
        "run_id": run_id,
        "places_bucket": bucket,
        "raw_entry_id": _raw_entry_id_for_source_details(entry, display_name=display_name),
        **_place_extract_persist_fields_from_entry(entry),
    }
    if outline_removed:
        # The load could not record it on the place, because the link was not saved yet.
        details[DISPOSITION_KEY] = OUTLINE_GONE_BEFORE_SAVE

    if loc is None:
        new_loc = SubstrateLocation(
            project_id=project_id,
            name=display_name,
            normalized_name=normalized,
            location_type=location_type_str,
            status=status,
            external_source=external_source,
            external_id=external_id,
            identity_fingerprint=fingerprint,
            geocode_type=geocode_type,
            geocode_layer=geocode_layer,
            geometry_kind=geometry_kind,
            boundary_id=boundary_id,
            formatted_address=formatted_address,
            source_kind="agate_geocode",
            source_details_json=details,
            geometry=geometry_value,
            geometry_type=geometry_type_str,
            geometry_json=geometry_json,
            h3_cell=h3_cell,
            h3_resolution=h3_resolution,
            geocode_router_audit_json=router_audit,
        )
        try:
            with session.begin_nested():
                session.add(new_loc)
                session.flush()
        except IntegrityError as exc:
            loc = _fetch_substrate_location_after_unique_violation(
                session,
                project_id=project_id,
                external_source=external_source,
                external_id=external_id,
                identity_fingerprint=fingerprint,
            )
            if loc is None:
                raise RuntimeError(
                    "substrate_location insert collided on unique key but concurrent row "
                    "was not visible; retry the persistence step"
                ) from exc
            loc = _lock_substrate_location_row(session, int(loc.id))  # type: ignore[arg-type]
            _apply_substrate_location_merge(
                loc,
                display_name=display_name,
                normalized=normalized,
                location_type_str=location_type_str,
                status=status,
                external_source=external_source,
                external_id=external_id,
                fingerprint=fingerprint,
                geocode_type=geocode_type,
                geocode_layer=geocode_layer,
                geometry_kind=geometry_kind,
                boundary_id=boundary_id,
                formatted_address=formatted_address,
                details=details,
                geometry_value=geometry_value,
                geometry_type_str=geometry_type_str,
                geometry_json=geometry_json,
                geocode_router_audit_json=router_audit,
                h3_cell=h3_cell,
                h3_resolution=h3_resolution,
                clear_geocode_identity=authoritative_rejection,
                drop_unlinked_shape=drop_unlinked_shape,
            )
            session.add(loc)
            session.flush()
        else:
            loc = new_loc
        if bucket != "needs_review" and not street_abstained:
            _upsert_location_cache(
                session,
                project_id=project_id,
                query_text=display_name,
                location_type=location_type_str,
                entry=entry,
                geocode_type=geocode_type,
                geocode_layer=geocode_layer,
                geometry_kind=geometry_kind,
                boundary_id=boundary_id,
                geocode_result=geocode_result if isinstance(geocode_result, dict) else None,
                geometry_json=geometry_json,
                geometry_value=geometry_value,
                geometry_type_str=geometry_type_str,
                formatted_address=formatted_address,
                h3_cell=h3_cell,
                h3_resolution=h3_resolution,
            )
        else:
            _delete_location_cache(
                session,
                project_id=project_id,
                query_text=display_name,
                location_type=location_type_str,
            )
        return LocationUpsertResult(location=loc, created=True, updated=False)

    if not update_existing:
        return LocationUpsertResult(location=loc, created=False, updated=False)

    _apply_substrate_location_merge(
        loc,
        display_name=display_name,
        normalized=normalized,
        location_type_str=location_type_str,
        status=status,
        external_source=external_source,
        external_id=external_id,
        fingerprint=fingerprint,
        geocode_type=geocode_type,
        geocode_layer=geocode_layer,
        geometry_kind=geometry_kind,
        boundary_id=boundary_id,
        formatted_address=formatted_address,
        details=details,
        geometry_value=geometry_value,
        geometry_type_str=geometry_type_str,
        geometry_json=geometry_json,
        geocode_router_audit_json=router_audit,
        h3_cell=h3_cell,
        h3_resolution=h3_resolution,
        clear_geocode_identity=authoritative_rejection,
        drop_unlinked_shape=drop_unlinked_shape,
    )
    session.add(loc)
    session.flush()
    if bucket != "needs_review" and not street_abstained:
        _upsert_location_cache(
            session,
            project_id=project_id,
            query_text=display_name,
            location_type=location_type_str,
            entry=entry,
            geocode_type=geocode_type,
            geocode_layer=geocode_layer,
            geometry_kind=geometry_kind,
            boundary_id=boundary_id,
            geocode_result=geocode_result if isinstance(geocode_result, dict) else None,
            geometry_json=geometry_json,
            geometry_value=geometry_value,
            geometry_type_str=geometry_type_str,
            formatted_address=formatted_address,
            h3_cell=h3_cell,
            h3_resolution=h3_resolution,
        )
    else:
        _delete_location_cache(
            session,
            project_id=project_id,
            query_text=display_name,
            location_type=location_type_str,
        )
    return LocationUpsertResult(location=loc, created=False, updated=True)
