"""Enrich processed-item ``merged_locations`` with persisted place and Stylebook link metadata."""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from api.processed_item.entities.review_identity import (
    add_unique_index,
    is_safe_legacy_raw_entry_id,
    ordered_row_keys,
    source_raw_entry_id,
)
from api.processed_item.mention_occurrences import (
    build_mention_occurrences_for_row,
    sync_original_text_from_occurrences,
)
from backfield_db import (
    Stylebook,
    StylebookLocationCanonical,
    SubstrateLocation,
    SubstrateLocationMention,
    SubstrateLocationMentionOccurrence,
)
from backfield_entities.canonical.link import CANONICAL_LINK_LINKED
from backfield_entities.geo.boundary_lookup import visible_boundary_geometries
from backfield_entities.geo.place_shape import place_shapes
from sqlmodel import Session, col, select

_WS_RE = re.compile(r"\s+")


def _normalize_geometry_json(value: Any) -> Any:
    """Lightweight normalized JSON for equality (sorted keys, recursive)."""
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [_normalize_geometry_json(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _normalize_geometry_json(v) for k, v in sorted(value.items(), key=str)}
    return value


def geometries_json_equal(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    return json.dumps(_normalize_geometry_json(a), sort_keys=True) == json.dumps(
        _normalize_geometry_json(b), sort_keys=True
    )


def geometry_differs_from_canonical(
    saved_geometry: dict[str, Any] | None,
    canonical_geometry: dict[str, Any] | None,
) -> bool:
    return not geometries_json_equal(saved_geometry, canonical_geometry)


def _location_row_keys(location: Any, anchor: Any) -> list[str]:
    keys: list[str] = []
    for value in ordered_row_keys(location, anchor):
        if value.startswith("h3:") and isinstance(location, dict):
            suffix = _location_display_key(location)
            if suffix:
                value = f"{value}:{suffix}"
            else:
                continue
        if value not in keys:
            keys.append(value)
    return keys


def _location_display_key(location: dict[str, Any]) -> str:
    loc = location.get("location")
    if isinstance(loc, str) and loc.strip():
        return _normalize_display_key(loc)
    if isinstance(loc, dict):
        full = loc.get("full")
        if isinstance(full, str) and full.strip():
            return _normalize_display_key(full)
    for field in ("formatted_address", "original_text"):
        raw = location.get(field)
        if isinstance(raw, str) and raw.strip():
            return _normalize_display_key(raw)
    return ""


def _normalize_display_key(value: str) -> str:
    return _WS_RE.sub(" ", value.strip().lower())


def _apply_mention_editorial_to_place(
    place: dict[str, Any],
    mention: SubstrateLocationMention,
) -> dict[str, Any]:
    """Merge substrate mention editorial fields onto the review place payload."""
    out = copy.deepcopy(place)
    role = mention.role_in_story
    if isinstance(role, str) and role.strip():
        out["role_in_story"] = role.strip()
    nature = mention.nature
    if isinstance(nature, str) and nature.strip():
        out["nature"] = nature.strip()
    tags = mention.nature_secondary_tags_json
    if isinstance(tags, list) and tags:
        out["nature_secondary_tags"] = copy.deepcopy(tags)
    return out


def _load_occurrences_by_mention_id(
    session: Session,
    *,
    mention_ids: list[int],
) -> dict[int, list[SubstrateLocationMentionOccurrence]]:
    if not mention_ids:
        return {}
    rows = session.exec(
        select(SubstrateLocationMentionOccurrence)
        .where(col(SubstrateLocationMentionOccurrence.location_mention_id).in_(mention_ids))
        .order_by(
            col(SubstrateLocationMentionOccurrence.location_mention_id),
            col(SubstrateLocationMentionOccurrence.occurrence_order).asc().nulls_last(),
            col(SubstrateLocationMentionOccurrence.id),
        )
    ).all()
    out: dict[int, list[SubstrateLocationMentionOccurrence]] = {}
    for row in rows:
        mid = int(row.location_mention_id)
        out.setdefault(mid, []).append(row)
    return out


def _load_mentions_by_location_for_article(
    session: Session,
    *,
    article_id: int | None,
) -> dict[int, SubstrateLocationMention]:
    if article_id is None:
        return {}
    rows = session.exec(
        select(SubstrateLocationMention).where(
            SubstrateLocationMention.article_id == article_id,
            col(SubstrateLocationMention.deleted).is_(False),
        )
    ).all()
    return {int(m.location_id): m for m in rows}


def _apply_persisted_geometry_to_place(
    place: dict[str, Any], geometry: dict[str, Any] | None
) -> dict[str, Any]:
    """Show the shape that the saved place has now. The output of the run is not changed.

    None removes the shape of the run. The saved place can have lost its shape since, for example
    because its boundary was removed, and no search finds it by the old one.
    """
    out = copy.deepcopy(place)
    # The review reads this one first, so a shape of the run or of the notes would hide the other.
    out.pop("geometry", None)
    if geometry is None:
        shown = out.get("geocode")
        if isinstance(shown, dict) and isinstance(shown.get("result"), dict):
            shown["result"].pop("geometry", None)
        return out
    prev_geocode = out.get("geocode")
    geocode: dict[str, Any]
    if isinstance(prev_geocode, dict):
        geocode = copy.deepcopy(prev_geocode)
    else:
        geocode = {"geocode_type": "manual", "result": {}}
    result = geocode.get("result")
    if not isinstance(result, dict):
        result = {}
        geocode["result"] = result
    else:
        result = copy.deepcopy(result)
        geocode["result"] = result
    result["geometry"] = copy.deepcopy(geometry)
    out["geocode"] = geocode
    return out


def _boundary_to_show(row: dict[str, Any]) -> int | None:
    """The boundary of a row that has no saved place and no shape, or None.

    An editor who deletes the shape leaves an empty ``geometry`` in the notes, and that stays. The
    notes can have it in the geocode or at the top of the place. The output of a run has neither.
    """
    place = row.get("location")
    geocode = place.get("geocode") if isinstance(place, dict) else None
    result = geocode.get("result") if isinstance(geocode, dict) else None
    if row.get("persisted_location_id") is not None or not isinstance(result, dict):
        return None
    if "geometry" in result or "geometry" in place:
        return None
    boundary_id = result.get("boundary_id")
    return boundary_id if type(boundary_id) is int else None


def _show_outlines_of_unsaved_rows(
    session: Session, rows: list[dict[str, Any]], *, project_id: int
) -> list[dict[str, Any]]:
    """Add the outline to each row that names a stored boundary and has no saved place.

    The output of a run has the link only. The rows that are given do not change, because they can
    be a part of that output.
    """
    named = [_boundary_to_show(row) for row in rows]
    outlines = visible_boundary_geometries(
        session,
        project_id=project_id,
        boundary_ids=[boundary_id for boundary_id in named if boundary_id is not None],
    )
    return [
        {**row, "location": _apply_persisted_geometry_to_place(row["location"], outlines[named_id])}
        if named_id in outlines
        else row
        for row, named_id in zip(rows, named, strict=True)
    ]


def _place_payload_from_substrate(
    location: SubstrateLocation, geometry: dict[str, Any] | None
) -> dict[str, Any]:
    """Build a review-compatible place payload for a saved place with no model row."""
    out: dict[str, Any] = {
        "id": f"user_place:{int(location.id)}" if location.id is not None else None,
        "location": {"full": str(location.name)},
        "type": str(location.location_type or ""),
    }
    result: dict[str, Any] = {}
    if isinstance(location.formatted_address, str) and location.formatted_address.strip():
        result["formatted_address"] = location.formatted_address.strip()
        result["processed_str"] = location.formatted_address.strip()
    if geometry is not None:
        result["geometry"] = copy.deepcopy(geometry)
    if result:
        out["geocode"] = {"geocode_type": location.geocode_type or "manual", "result": result}
    return out


def _load_substrate_locations_for_review(
    session: Session,
    *,
    project_id: int,
    article_id: int | None,
) -> list[SubstrateLocation]:
    if project_id <= 0:
        return []
    location_ids: list[int] = []
    if article_id is not None:
        mentions = session.exec(
            select(SubstrateLocationMention).where(
                SubstrateLocationMention.article_id == article_id,
                col(SubstrateLocationMention.deleted).is_(False),
            )
        ).all()
        location_ids = [int(m.location_id) for m in mentions]
        if not location_ids:
            return []
        rows = session.exec(
            select(SubstrateLocation).where(
                col(SubstrateLocation.id).in_(location_ids),
                SubstrateLocation.project_id == project_id,
            )
        ).all()
        return list(rows)

    # Without a persisted article scope, do not fan in run-wide substrate rows (batch runs
    # would otherwise bleed entities from sibling items onto failed or in-flight items).
    return []


def _load_canonicals_by_id(
    session: Session, canonical_ids: set[str]
) -> dict[str, StylebookLocationCanonical]:
    if not canonical_ids:
        return {}
    rows = session.exec(
        select(StylebookLocationCanonical).where(
            col(StylebookLocationCanonical.id).in_(list(canonical_ids))
        )
    ).all()
    return {str(row.id): row for row in rows}


def _load_stylebook_slugs_by_id(
    session: Session, stylebook_ids: set[int]
) -> dict[int, str]:
    if not stylebook_ids:
        return {}
    rows = session.exec(
        select(Stylebook).where(col(Stylebook.id).in_(list(stylebook_ids)))
    ).all()
    out: dict[int, str] = {}
    for row in rows:
        if row.id is not None:
            out[int(row.id)] = str(row.slug)
    return out


def _pick_unclaimed_location(
    index: dict[str, SubstrateLocation | None],
    keys: list[str],
    claimed_ids: set[int],
) -> SubstrateLocation | None:
    for key in keys:
        hit = index.get(key)
        if hit is not None and hit.id is not None and int(hit.id) not in claimed_ids:
            return hit
    return None


def _build_location_indexes(
    locations: list[SubstrateLocation],
    *,
    mentions_by_location: dict[int, SubstrateLocationMention],
    run_id: str,
) -> tuple[
    dict[str, SubstrateLocation | None],
    dict[str, SubstrateLocation | None],
    dict[str, SubstrateLocation | None],
]:
    article_anchor_index: dict[str, SubstrateLocation | None] = {}
    display_name_index: dict[str, SubstrateLocation | None] = {}
    legacy_anchor_index: dict[str, SubstrateLocation | None] = {}
    for location in locations:
        if location.id is None:
            continue
        mention = mentions_by_location.get(int(location.id))
        article_anchor = source_raw_entry_id(
            mention.source_details_json if mention is not None else None,
            run_id=run_id,
        )
        add_unique_index(article_anchor_index, key=article_anchor, entity=location)
        normalized_name = _normalize_display_key(str(location.name))
        add_unique_index(display_name_index, key=normalized_name, entity=location)
        legacy_anchor = source_raw_entry_id(location.source_details_json, run_id=run_id)
        if legacy_anchor and is_safe_legacy_raw_entry_id(legacy_anchor):
            add_unique_index(legacy_anchor_index, key=legacy_anchor, entity=location)
    return article_anchor_index, display_name_index, legacy_anchor_index


def _attach_location_identity(
    out: dict[str, Any],
    *,
    location: SubstrateLocation,
    canons: dict[str, StylebookLocationCanonical],
    stylebook_slugs: dict[int, str],
    saved_geom: dict[str, Any] | None,
    canon_geoms: dict[str, dict[str, Any] | None],
) -> None:
    if location.id is None:
        return
    out["persisted_location_id"] = int(location.id)
    cid = location.stylebook_location_canonical_id
    if cid and str(location.canonical_link_status) == CANONICAL_LINK_LINKED:
        canon = canons.get(str(cid))
        out["stylebook_location_canonical_id"] = str(cid)
        if canon is not None:
            sb_slug = stylebook_slugs.get(int(canon.stylebook_id))
            if sb_slug:
                out["stylebook_slug"] = sb_slug
            canon_geom = canon_geoms.get(str(cid))
            out["stylebook_link"] = {
                "label": str(canon.label),
                "has_geometry": canon_geom is not None,
                # The same shape with another link stops being the same when the boundary is loaded
                # again, so the editor can adopt it too. The same link is the same shape. The two
                # outlines can still differ here, when a load came between the two reads.
                "geometry_differs": location.boundary_id != canon.boundary_id
                or (
                    location.boundary_id is None
                    and geometry_differs_from_canonical(saved_geom, canon_geom)
                ),
                "geometry": copy.deepcopy(canon_geom),
            }
    link_status = str(location.canonical_link_status or "")
    if link_status:
        out["canonical_link_status"] = link_status


def _appended_location_anchor(
    location: SubstrateLocation,
    mention: SubstrateLocationMention | None,
) -> str:
    article_anchor = source_raw_entry_id(
        mention.source_details_json if mention is not None else None
    )
    if article_anchor:
        return article_anchor
    legacy_anchor = source_raw_entry_id(location.source_details_json)
    if legacy_anchor and is_safe_legacy_raw_entry_id(legacy_anchor):
        return legacy_anchor
    return f"user_place:{int(location.id)}"


def enrich_merged_locations_for_review(
    session: Session,
    *,
    project_id: int,
    run_id: str,
    article_id: int | None,
    merged_locations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach persisted place identity and Stylebook link summary to merged location rows."""
    locations = _load_substrate_locations_for_review(
        session, project_id=project_id, article_id=article_id
    )
    mentions_by_location = _load_mentions_by_location_for_article(
        session, article_id=article_id
    )
    mention_ids = [
        int(m.id) for m in mentions_by_location.values() if m.id is not None
    ]
    occurrences_by_mention_id = _load_occurrences_by_mention_id(
        session, mention_ids=mention_ids
    )
    if not locations:
        return _show_outlines_of_unsaved_rows(session, merged_locations, project_id=project_id)

    canonical_ids: set[str] = set()
    for loc in locations:
        cid = loc.stylebook_location_canonical_id
        if cid and str(loc.canonical_link_status) == CANONICAL_LINK_LINKED:
            canonical_ids.add(str(cid))
    canons = _load_canonicals_by_id(session, canonical_ids)
    # A linked place has its outline in the boundary store and not on its row.
    saved_geoms = {
        int(loc.id): shape
        for loc, shape in zip(locations, place_shapes(session, locations), strict=True)
        if loc.id is not None
    }
    canon_geoms = dict(zip(canons, place_shapes(session, list(canons.values())), strict=True))
    stylebook_ids = {int(c.stylebook_id) for c in canons.values()}
    stylebook_slugs = _load_stylebook_slugs_by_id(session, stylebook_ids)
    article_anchor_index, display_name_index, legacy_anchor_index = _build_location_indexes(
        locations,
        mentions_by_location=mentions_by_location,
        run_id=run_id,
    )

    enriched: list[dict[str, Any]] = []
    matched_location_ids: set[int] = set()
    for row in merged_locations:
        out = copy.deepcopy(row)
        loc_payload = out.get("location")
        keys = _location_row_keys(loc_payload, out.get("anchor"))
        substrate = _pick_unclaimed_location(
            article_anchor_index,
            keys,
            matched_location_ids,
        )
        if substrate is None and isinstance(loc_payload, dict):
            display_key = _location_display_key(loc_payload)
            substrate = _pick_unclaimed_location(
                display_name_index,
                [display_key] if display_key else [],
                matched_location_ids,
            )
        if substrate is None:
            safe_legacy_keys = [key for key in keys if is_safe_legacy_raw_entry_id(key)]
            substrate = _pick_unclaimed_location(
                legacy_anchor_index,
                safe_legacy_keys,
                matched_location_ids,
            )
        if substrate is None or substrate.id is None:
            enriched.append(out)
            continue

        mention = mentions_by_location.get(int(substrate.id))
        matched_location_ids.add(int(substrate.id))
        _attach_location_identity(
            out,
            location=substrate,
            canons=canons,
            stylebook_slugs=stylebook_slugs,
            saved_geom=saved_geoms.get(int(substrate.id)),
            canon_geoms=canon_geoms,
        )

        if isinstance(loc_payload, dict):
            if mention is not None:
                loc_payload = _apply_mention_editorial_to_place(loc_payload, mention)
            loc_payload = _apply_persisted_geometry_to_place(
                loc_payload, saved_geoms.get(int(substrate.id))
            )
            db_rows: list[SubstrateLocationMentionOccurrence] | None = None
            if mention is not None and mention.id is not None:
                db_rows = occurrences_by_mention_id.get(int(mention.id))
            mention_occurrences = build_mention_occurrences_for_row(
                place=loc_payload,
                overlay_patch=None,
                db_rows=db_rows,
            )
            sync_original_text_from_occurrences(loc_payload, mention_occurrences)
            out["location"] = loc_payload
            out["mention_occurrences"] = mention_occurrences
        enriched.append(out)
    for substrate in locations:
        if substrate.id is None or int(substrate.id) in matched_location_ids:
            continue
        mention = mentions_by_location.get(int(substrate.id))
        if article_id is not None and mention is None:
            continue
        saved_geom = saved_geoms.get(int(substrate.id))
        loc_payload = _place_payload_from_substrate(substrate, saved_geom)
        if mention is not None:
            loc_payload = _apply_mention_editorial_to_place(loc_payload, mention)
        db_rows: list[SubstrateLocationMentionOccurrence] | None = None
        if mention is not None and mention.id is not None:
            db_rows = occurrences_by_mention_id.get(int(mention.id))
        mention_occurrences = build_mention_occurrences_for_row(
            place=loc_payload,
            overlay_patch=None,
            db_rows=db_rows,
        )
        sync_original_text_from_occurrences(loc_payload, mention_occurrences)
        appended = {
            "anchor": _appended_location_anchor(substrate, mention),
            "source": "user",
            "node_id": None,
            "index_in_node": None,
            "stale": False,
            "location": loc_payload,
            "mention_occurrences": mention_occurrences,
        }
        _attach_location_identity(
            appended,
            location=substrate,
            canons=canons,
            stylebook_slugs=stylebook_slugs,
            saved_geom=saved_geom,
            canon_geoms=canon_geoms,
        )
        enriched.append(appended)
    return _show_outlines_of_unsaved_rows(session, enriched, project_id=project_id)
