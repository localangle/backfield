"""DB-backed geocode cache: canonical (tier 1) then ``substrate_location_cache`` (tier 2)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from backfield_db import StylebookLocationAlias, StylebookLocationCanonical, SubstrateLocationCache
from sqlmodel import Session, col, select

from backfield_entities.canonical.editorial_aliases import location_has_trusted_alias
from backfield_entities.canonical.link_matrix import (
    autolink_container_to_fine_denied,
    link_pair_allowed,
)
from backfield_entities.canonical.retrieval import (
    load_canonical_match_features,
    retrieve_candidate_canonical_ids,
)
from backfield_entities.geo.place_shape import place_shape, row_has_shape
from backfield_entities.ingest.geocode_cache.fingerprint import (
    normalize_substrate_cache_query,
    substrate_location_cache_query_fingerprint,
)
from backfield_entities.ingest.geocode_cache.sanity import (
    cache_hit_sane_for_substrate,
    canonical_location_self_consistency_blocked,
    substrate_canonical_jurisdiction_compatible,
)
from backfield_entities.text.match_normalize import match_fold_key

_DEFAULT_ADJUDICATION_CANDIDATE_LIMIT: int = 18

_MUNICIPALITY_SUBSTRATE_TYPES: frozenset[str] = frozenset({"city", "town", "village"})
# Labels like "Ward 15, Chicago, IL" may still carry ``location_type=city`` in legacy rows.
_WARD_OR_PRECINCT_RE = re.compile(r"\b(ward|precinct)\b", re.IGNORECASE)


def _text_suggests_ward_or_precinct(text: str) -> bool:
    return bool(_WARD_OR_PRECINCT_RE.search(text or ""))


def _canonical_is_sub_municipal_slice_for_municipality_query(
    canon: StylebookLocationCanonical,
    substrate_lt: str | None,
) -> bool:
    """True when canonical is a ward/precinct-like admin slice unsuitable for a city-level query."""
    s = (substrate_lt or "").strip().lower()
    if s not in _MUNICIPALITY_SUBSTRATE_TYPES:
        return False
    clt = (canon.location_type or "").strip().lower()
    if clt == "political_district":
        return True
    blob = f"{canon.label} {canon.formatted_address or ''}"
    return _text_suggests_ward_or_precinct(blob)


def _substrate_cache_row_is_sub_municipal_for_municipality_query(
    row: SubstrateLocationCache,
    substrate_lt: str | None,
) -> bool:
    s = (substrate_lt or "").strip().lower()
    if s not in _MUNICIPALITY_SUBSTRATE_TYPES:
        return False
    blob = f"{row.location_name} {row.formatted_address or ''} {row.query_text or ''}"
    return _text_suggests_ward_or_precinct(blob)


def _canonical_to_stylebook_match_dict(
    session: Session, canon: StylebookLocationCanonical
) -> dict[str, Any]:
    """Match dict shape for ``stylebook_match_to_geocoding_result`` in agate_utils."""
    gj = place_shape(session, canon)
    boundaries: list[dict[str, Any]] = [dict(gj)] if gj else []
    gt = canon.geometry_type or (gj.get("type") if gj else None) or "Point"
    cid = str(canon.id)
    return {
        "id": cid,
        "label": str(canon.label),
        "name": str(canon.label),
        "boundaries": boundaries,
        "type": gt,
        "bbox": None,
        "canonical_location_type": canon.location_type,
        "formatted_address": canon.formatted_address,
        "confidence": {
            "source": "canonical_db",
            "canonical_id": cid,
            "geometry_kind": canon.geometry_kind,
            "boundary_id": canon.boundary_id,
        },
    }


def _substrate_cache_row_to_cache_match_dict(
    session: Session, row: SubstrateLocationCache
) -> dict[str, Any]:
    """Shape compatible with ``cache_match_to_geocoding_result``."""
    gj = place_shape(session, row)
    boundaries: list[dict[str, Any]] = [dict(gj)] if gj else []
    gt = str(row.geometry_type or (gj.get("type") if gj else "Polygon"))
    rid = int(row.id)  # type: ignore[arg-type]
    return {
        "id": rid,
        "label": row.location_name,
        "name": row.location_name,
        "boundaries": boundaries,
        "type": gt,
        "bbox": None,
        "canonical_location_type": row.location_type,
        "formatted_address": row.formatted_address,
        "confidence": {
            "source": "location_cache",
            "cache_id": rid,
            "boundary_id": row.boundary_id,
        },
    }


def _text_matches_query_keys(text: str, query_keys: set[str]) -> bool:
    """True when the normalized or match-folded form of ``text`` equals a query key."""
    return bool(query_keys & {normalize_substrate_cache_query(text), match_fold_key(text)})


def _tier1_matching_canonical_ids(
    session: Session,
    stylebook_id: int,
    normalized_query: str,
) -> list[str]:
    """Ids of active canonicals whose label or trusted alias equals the normalized query.

    Only ids, labels and alias strings are read here (a few MB even for a large stylebook).
    Loading every canonical row, with its geometry, for each lookup cost hundreds of MB per
    worker process; callers load full rows for the few matches only.
    """
    query_keys = {
        normalize_substrate_cache_query(normalized_query),
        match_fold_key(normalized_query),
    }
    active_in_stylebook = (
        col(StylebookLocationCanonical.stylebook_id) == stylebook_id,
        col(StylebookLocationCanonical.status) == "active",
    )
    matched: set[str] = set()

    label_rows = session.exec(
        select(StylebookLocationCanonical.id, StylebookLocationCanonical.label).where(
            *active_in_stylebook
        )
    ).all()
    for canonical_id, label in label_rows:
        if canonical_id is not None and _text_matches_query_keys(str(label), query_keys):
            matched.add(str(canonical_id))

    # Alias norms used for tier-1 exact hits exclude ``substrate_ingest`` provenance.
    alias_rows = session.exec(
        select(
            StylebookLocationAlias.location_canonical_id, StylebookLocationAlias.normalized_alias
        )
        .join(
            StylebookLocationCanonical,
            col(StylebookLocationCanonical.id) == col(StylebookLocationAlias.location_canonical_id),
        )
        .where(
            *active_in_stylebook,
            col(StylebookLocationAlias.suppressed).is_(False),
            StylebookLocationAlias.provenance != "substrate_ingest",
        )
    ).all()
    for canonical_id, normalized_alias in alias_rows:
        alias = (normalized_alias or "").strip().lower()
        if alias and _text_matches_query_keys(alias, query_keys):
            matched.add(str(canonical_id))
    return sorted(matched)


def _tier1_exact_winners(
    session: Session,
    stylebook_id: int,
    normalized_query: str,
) -> list[StylebookLocationCanonical]:
    matched_ids = _tier1_matching_canonical_ids(session, stylebook_id, normalized_query)
    if not matched_ids:
        return []
    winners = session.exec(
        select(StylebookLocationCanonical).where(
            col(StylebookLocationCanonical.id).in_(matched_ids)
        )
    ).all()
    return sorted(winners, key=lambda canonical: str(canonical.id))


def _strict_type_pair_allowed(substrate_lt: str | None, canonical_lt: str | None) -> bool:
    """Gate tier-1 singleton auto-hit using Stylebook link policy."""
    if not link_pair_allowed(substrate_lt, canonical_lt):
        return False
    if autolink_container_to_fine_denied(substrate_lt, canonical_lt):
        return False
    return True


def _canonical_winner_passes_content_sanity(
    winner: StylebookLocationCanonical,
    *,
    substrate_lt: str | None,
    location_text: str,
    components: dict[str, Any] | None,
    trusted_alias_match: bool = False,
) -> bool:
    geometry_json = winner.geometry_json if isinstance(winner.geometry_json, dict) else None
    if canonical_location_self_consistency_blocked(
        status=winner.status,
        location_type=winner.location_type,
        label=str(winner.label),
        formatted_address=winner.formatted_address,
        country_code=winner.country_code,
        subdivision_code=winner.subdivision_code,
        geometry_type=winner.geometry_type,
        geometry_json=geometry_json,
    ):
        return False
    if not substrate_canonical_jurisdiction_compatible(
        components=components,
        canonical_country_code=winner.country_code,
        canonical_subdivision_code=winner.subdivision_code,
    ):
        return False
    return cache_hit_sane_for_substrate(
        substrate_location_type=substrate_lt,
        location_text=location_text,
        components=components,
        match_label=str(winner.label),
        match_formatted_address=winner.formatted_address,
        match_location_type=winner.location_type,
        match_geometry_type=winner.geometry_type,
        trusted_alias_match=trusted_alias_match,
    )


def _substrate_cache_row_passes_content_sanity(
    row: SubstrateLocationCache,
    *,
    substrate_lt: str | None,
    location_text: str,
    components: dict[str, Any] | None,
) -> bool:
    return cache_hit_sane_for_substrate(
        substrate_location_type=substrate_lt,
        location_text=location_text,
        components=components,
        match_label=str(row.location_name or ""),
        match_formatted_address=row.formatted_address,
        match_location_type=row.location_type,
        match_geometry_type=row.geometry_type,
    )


def _substrate_cache_passes_component_sanity(
    row: SubstrateLocationCache,
    *,
    normalized_query: str,
    components: dict[str, Any],
) -> bool:
    """Cheap check: state abbreviation from PlaceExtract should appear in cache row strings."""
    state_info = components.get("state")
    if not isinstance(state_info, dict):
        return True
    abbr = state_info.get("abbr")
    if not isinstance(abbr, str) or not abbr.strip():
        return True
    needle = abbr.strip().lower()
    parts = [
        normalized_query,
        normalize_substrate_cache_query(str(row.location_name or "")),
        normalize_substrate_cache_query(str(row.formatted_address or "")),
        normalize_substrate_cache_query(str(row.query_text or "")),
    ]
    hay = " ".join(p for p in parts if p)
    return needle in hay


@dataclass(frozen=True)
class GeocodeCacheStrictOutcome:
    """Result of strict DB cache resolution (deterministic tiers only)."""

    match_dict: dict[str, Any] | None
    ambiguous_tier1: bool
    tier2_sanity_failed: bool


def resolve_geocode_cache_strict_with_outcome(
    session: Session,
    *,
    project_id: int,
    stylebook_id: int | None,
    location_text: str,
    location_type: str | None,
    components: dict[str, Any] | None = None,
) -> GeocodeCacheStrictOutcome:
    """Strict tiers only; no LLM. Tier 2 is skipped when tier 1 is ambiguous."""

    lt = (location_type or "").strip().lower() or None
    substrate_lt = lt
    normalized = normalize_substrate_cache_query(location_text)
    if not normalized:
        return GeocodeCacheStrictOutcome(None, False, False)

    winners = (
        _tier1_exact_winners(session, stylebook_id, normalized) if stylebook_id is not None else []
    )

    surviving_winners = [
        winner
        for winner in winners
        if row_has_shape(winner)
        and _strict_type_pair_allowed(substrate_lt, winner.location_type)
        and not _canonical_is_sub_municipal_slice_for_municipality_query(winner, substrate_lt)
        and _canonical_winner_passes_content_sanity(
            winner,
            substrate_lt=substrate_lt,
            location_text=location_text,
            components=components,
            trusted_alias_match=location_has_trusted_alias(
                session,
                canonical_id=str(winner.id),
                name_or_normalized_name=normalized,
            ),
        )
    ]

    if len(surviving_winners) > 1:
        return GeocodeCacheStrictOutcome(None, True, False)

    if len(surviving_winners) == 1:
        return GeocodeCacheStrictOutcome(
            _canonical_to_stylebook_match_dict(session, surviving_winners[0]),
            False,
            False,
        )

    if winners:
        return GeocodeCacheStrictOutcome(None, False, True)

    fingerprint = substrate_location_cache_query_fingerprint(
        project_id=project_id,
        normalized_query=normalized,
        location_type=lt,
    )
    row = session.exec(
        select(SubstrateLocationCache).where(
            col(SubstrateLocationCache.project_id) == project_id,
            col(SubstrateLocationCache.query_fingerprint) == fingerprint,
        )
    ).first()
    if row is None or not row_has_shape(row):
        return GeocodeCacheStrictOutcome(None, False, False)
    if isinstance(components, dict) and components:
        sane = _substrate_cache_passes_component_sanity(
            row,
            normalized_query=normalized,
            components=components,
        )
        if not sane:
            return GeocodeCacheStrictOutcome(None, False, True)
    if _substrate_cache_row_is_sub_municipal_for_municipality_query(row, substrate_lt):
        return GeocodeCacheStrictOutcome(None, False, True)
    if not _substrate_cache_row_passes_content_sanity(
        row,
        substrate_lt=substrate_lt,
        location_text=location_text,
        components=components,
    ):
        return GeocodeCacheStrictOutcome(None, False, True)
    return GeocodeCacheStrictOutcome(
        _substrate_cache_row_to_cache_match_dict(session, row), False, False
    )


def try_resolve_geocode_cache(
    session: Session,
    *,
    project_id: int,
    stylebook_id: int | None,
    location_text: str,
    location_type: str | None,
    components: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return a **match dict** for geocode converters, or ``None``.

    Same contract as historical callers; forwards to
    :func:`resolve_geocode_cache_strict_with_outcome`.

    Order: (1) **exact** normalized string match on canonical **label** or a non-suppressed
    **alias**; exactly one canonical must match and pass **type policy** gate; (2) ambiguous
    tier 1 → ``None`` (**no** tier 2); (3) ``substrate_location_cache`` by fingerprint with
    optional **component sanity** when ``components`` is provided; (4) miss.

    Match dicts work with ``stylebook_match_to_geocoding_result`` (tier 1) or
    ``cache_match_to_geocoding_result`` (tier 2); callers can distinguish via
    ``match["confidence"]["source"]`` (``canonical_db`` vs ``location_cache``).
    """
    return resolve_geocode_cache_strict_with_outcome(
        session,
        project_id=project_id,
        stylebook_id=stylebook_id,
        location_text=location_text,
        location_type=location_type,
        components=components,
    ).match_dict


def materialize_canonical_match_dict(
    session: Session,
    *,
    stylebook_id: int,
    canonical_id: str,
    substrate_location_type: str | None = None,
    location_text: str | None = None,
    components: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Load active canonical geometry into converter match dict shape, or ``None``."""
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None:
        return None
    if int(canon.stylebook_id) != int(stylebook_id):
        return None
    if (canon.status or "").strip().lower() != "active":
        return None
    if not row_has_shape(canon):
        return None
    lt = (substrate_location_type or "").strip().lower() or None
    if _canonical_is_sub_municipal_slice_for_municipality_query(canon, lt):
        return None
    canon_lt = (canon.location_type or "").strip().lower() or None
    if not _strict_type_pair_allowed(lt, canon_lt):
        return None
    query_text = (location_text or "").strip() or str(canon.label)
    trusted_alias_match = location_has_trusted_alias(
        session,
        canonical_id=str(canon.id),
        name_or_normalized_name=query_text,
    )
    if not _canonical_winner_passes_content_sanity(
        canon,
        substrate_lt=lt,
        location_text=query_text,
        components=components,
        trusted_alias_match=trusted_alias_match,
    ):
        return None
    if not cache_hit_sane_for_substrate(
        substrate_location_type=lt,
        location_text=query_text,
        components=components if isinstance(components, dict) else None,
        match_label=str(canon.label),
        match_formatted_address=canon.formatted_address,
        match_location_type=canon.location_type,
        match_geometry_type=canon.geometry_type,
        trusted_alias_match=trusted_alias_match,
    ):
        return None
    return _canonical_to_stylebook_match_dict(session, canon)


def build_geocode_cache_adjudication_candidates(
    session: Session,
    *,
    stylebook_id: int | None,
    location_text: str,
    location_type: str | None,
    components: dict[str, Any] | None = None,
    limit: int = _DEFAULT_ADJUDICATION_CANDIDATE_LIMIT,
) -> list[dict[str, Any]]:
    """Canonical recall for LLM adjudication after strict cache miss or sanity failure.

    Prefers tier-1 ambiguous exact winners first, then merges trigram alias recall with
    ``substrate_location_type=None``. Candidates that fail type or content sanity for this
    extract row are dropped.
    """
    comps = components if isinstance(components, dict) else None
    normalized = normalize_substrate_cache_query(location_text)
    if not normalized or stylebook_id is None:
        return []

    winners = _tier1_exact_winners(session, stylebook_id, normalized)
    ordered_ids: list[str] = []
    seen: set[str] = set()

    if len(winners) > 1:
        for w in winners:
            if w.id is None:
                continue
            cid = str(w.id)
            if cid not in seen:
                seen.add(cid)
                ordered_ids.append(cid)

    recall = retrieve_candidate_canonical_ids(
        session,
        stylebook_id=stylebook_id,
        query_text=location_text,
        normalized_query=normalized,
        formatted_address=None,
        limit=max(limit, 24),
        substrate_location_type=None,
    )
    for cid, _hint in recall:
        if cid not in seen:
            seen.add(cid)
            ordered_ids.append(cid)
        if len(ordered_ids) >= limit:
            break

    ordered_ids = ordered_ids[:limit]
    if not ordered_ids:
        return []

    features = load_canonical_match_features(session, canonical_ids=ordered_ids)
    out: list[dict[str, Any]] = []
    substrate_lt = (location_type or "").strip().lower() or None
    for cid in ordered_ids:
        tup = features.get(cid)
        if tup is None:
            continue
        canon, alias_tuple = tup
        if _canonical_is_sub_municipal_slice_for_municipality_query(canon, substrate_lt):
            continue
        canon_lt = (canon.location_type or "").strip().lower() or None
        if not _strict_type_pair_allowed(substrate_lt, canon_lt):
            continue
        if not _canonical_winner_passes_content_sanity(
            canon,
            substrate_lt=substrate_lt,
            location_text=location_text,
            components=comps,
            trusted_alias_match=location_has_trusted_alias(
                session,
                canonical_id=cid,
                name_or_normalized_name=location_text,
            ),
        ):
            continue
        aliases = list(alias_tuple)[:8]
        out.append(
            {
                "id": str(canon.id),
                "label": str(canon.label),
                "location_type": canon.location_type,
                "formatted_address": canon.formatted_address,
                "aliases": aliases,
            }
        )
    return out


def try_resolve_substrate_location_cache_geometry(
    session: Session,
    *,
    project_id: int,
    location_text: str,
) -> dict[str, Any] | None:
    """Return GeoJSON geometry from tier-2 cache only (no canonical tier).

    Uses ``location_type="city"`` in the fingerprint so container admin strings share a stable
    bucket distinct from POI queries with the same free text.
    """
    normalized = normalize_substrate_cache_query(location_text)
    if not normalized:
        return None
    fingerprint = substrate_location_cache_query_fingerprint(
        project_id=project_id,
        normalized_query=normalized,
        location_type="city",
    )
    row = session.exec(
        select(SubstrateLocationCache).where(
            col(SubstrateLocationCache.project_id) == project_id,
            col(SubstrateLocationCache.query_fingerprint) == fingerprint,
        )
    ).first()
    return place_shape(session, row) if row is not None else None
