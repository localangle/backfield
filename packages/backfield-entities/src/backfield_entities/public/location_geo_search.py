"""Geographic canonical location search via Stylebook geometry."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from backfield_db import StylebookLocationCanonical, StylebookLocationMeta
from sqlalchemy import text
from sqlmodel import Session, col, select

from backfield_entities.catalog.canonical_meta import AttrClause
from backfield_entities.geo.boundary_match import (
    BOUNDARY_MATCH_COLUMNS,
    BOUNDARY_MATCH_FILTER,
    SEARCH_BOUNDARY_CTE,
    BoundaryMatch,
    boundary_match_from_row,
    boundary_match_join,
    require_search_boundary,
)
from backfield_entities.geo.radius_match import SEARCH_CIRCLE_SQL, near_place_ctes
from backfield_entities.public.article_geo_search import (
    MILES_TO_METERS,
    _haversine_miles,
    _point_coordinates,
    _sqlite_geometry_matches,
)
from backfield_entities.public.canonical_metadata import load_meta_by_canonical_ids
from backfield_entities.public.locations import (
    PublicLocationOut,
    PublicLocationSearchParams,
    _location_to_public_out,
    _mention_counts_by_canonical,
    _story_counts_by_canonical,
    location_filters,
)
from backfield_entities.public.stylebook_scope import stylebook_slugs_by_id


class PublicLocationGeoSearchMode(StrEnum):
    point = "point"
    bbox = "bbox"


@dataclass(frozen=True)
class PublicLocationGeoSearchParams:
    mode: PublicLocationGeoSearchMode
    center_lng: float | None = None
    center_lat: float | None = None
    radius_miles: float | None = None
    min_lng: float | None = None
    min_lat: float | None = None
    max_lng: float | None = None
    max_lat: float | None = None
    q: str | None = None
    location_type: str | None = None
    natures: tuple[str, ...] = ()
    min_mentions: int = 0
    attr_clauses: tuple[AttrClause, ...] = ()
    include_metadata: bool = False
    limit: int = 25
    offset: int = 0


def _keyword_params_from_geo(params: PublicLocationGeoSearchParams) -> PublicLocationSearchParams:
    return PublicLocationSearchParams(
        q=params.q,
        location_type=params.location_type,
        natures=params.natures,
        min_mentions=params.min_mentions,
        attr_clauses=params.attr_clauses,
        include_metadata=params.include_metadata,
        limit=params.limit,
        offset=params.offset,
    )


def _sqlite_geo_rows(
    session: Session,
    *,
    stylebook_id: int,
    project_id: int,
    params: PublicLocationGeoSearchParams,
) -> list[StylebookLocationCanonical]:
    keyword_params = _keyword_params_from_geo(params)
    filters = location_filters(
        stylebook_id=stylebook_id,
        project_id=project_id,
        params=keyword_params,
    )
    rows = list(session.exec(select(StylebookLocationCanonical).where(*filters)).all())
    article_geo_params = _article_geo_params_from_location_geo(params)
    matching = [
        row
        for row in rows
        if _sqlite_geometry_matches(row.geometry_json, params=article_geo_params)
    ]
    if params.mode is PublicLocationGeoSearchMode.point:
        assert params.center_lng is not None
        assert params.center_lat is not None
        matching.sort(
            key=lambda row: _sqlite_point_distance_miles(
                row.geometry_json,
                center_lng=params.center_lng,
                center_lat=params.center_lat,
            )
        )
    else:
        matching.sort(key=lambda row: (row.label.lower(), str(row.id)))
    return matching


def _article_geo_params_from_location_geo(params: PublicLocationGeoSearchParams):
    from backfield_entities.public.article_geo_search import (
        PublicArticleGeoSearchMode,
        PublicArticleGeoSearchParams,
    )

    mode = (
        PublicArticleGeoSearchMode.point
        if params.mode is PublicLocationGeoSearchMode.point
        else PublicArticleGeoSearchMode.bbox
    )
    if params.mode is PublicLocationGeoSearchMode.point:
        return PublicArticleGeoSearchParams(
            mode=mode,
            center_lng=params.center_lng,
            center_lat=params.center_lat,
            radius_miles=params.radius_miles,
        )
    return PublicArticleGeoSearchParams(
        mode=mode,
        min_lng=params.min_lng,
        min_lat=params.min_lat,
        max_lng=params.max_lng,
        max_lat=params.max_lat,
    )


def _sqlite_point_distance_miles(
    geometry_json: dict | None,
    *,
    center_lng: float,
    center_lat: float,
) -> float:
    point = _point_coordinates(geometry_json)
    if point is None:
        return float("inf")
    lng, lat = point
    return _haversine_miles(center_lng, center_lat, lng, lat)


def _postgres_geo_ids(
    session: Session,
    *,
    stylebook_id: int,
    params: PublicLocationGeoSearchParams,
) -> list[str]:
    bind: dict[str, object] = {"stylebook_id": stylebook_id}
    if params.mode is PublicLocationGeoSearchMode.point:
        assert params.center_lng is not None
        assert params.center_lat is not None
        assert params.radius_miles is not None
        bind["center_lng"] = params.center_lng
        bind["center_lat"] = params.center_lat
        bind["radius_meters"] = params.radius_miles * MILES_TO_METERS
        # Measure geodesic distance from the center, the same way the ORDER BY
        # below already does. Filtering through an ST_Buffer polygon could leave
        # out a row that the ordering would have ranked, so the two are now
        # consistent.
        distance_sql = ":radius_meters"
        area_cte = (
            """
        WITH search_area AS (
            SELECT ST_SetSRID(
                ST_MakePoint(:center_lng, :center_lat), 4326
            )::geography AS geom,
            """
            + SEARCH_CIRCLE_SQL
            + """ AS area
        )
        """
        )
        order_sql = "ORDER BY np.meters, lower(slc.label), slc.id"
    else:
        assert params.min_lng is not None
        assert params.min_lat is not None
        assert params.max_lng is not None
        assert params.max_lat is not None
        bind.update(
            {
                "min_lng": params.min_lng,
                "min_lat": params.min_lat,
                "max_lng": params.max_lng,
                "max_lat": params.max_lat,
            }
        )
        distance_sql = "0"
        area_cte = """
        WITH search_area AS (
            SELECT ST_SetSRID(
                ST_MakeEnvelope(:min_lng, :min_lat, :max_lng, :max_lat, 4326),
                4326
            )::geography AS geom,
            ST_MakeEnvelope(:min_lng, :min_lat, :max_lng, :max_lat, 4326) AS area
        )
        """
        order_sql = "ORDER BY lower(slc.label), slc.id"

    location_type_filter = ""
    if (params.location_type or "").strip():
        bind["location_type"] = params.location_type.strip()
        location_type_filter = "AND slc.location_type = :location_type"

    q_filter = ""
    if (params.q or "").strip():
        bind["q"] = f"%{(params.q or '').strip()}%"
        q_filter = """
        AND (
            slc.label ILIKE :q
            OR slc.formatted_address ILIKE :q
        )
        """

    is_point = params.mode is PublicLocationGeoSearchMode.point
    stmt = text(
        area_cte
        + ","
        + near_place_ctes(
            "stylebook_location_canonical",
            "slc",
            where=(
                "slc.stylebook_id = :stylebook_id AND slc.status = 'active' "
                f"{location_type_filter} {q_filter}"
            ),
            distance_sql=distance_sql,
            units_must_fit=is_point,
            measure=is_point,
            contain=is_point,
        )
        + """
        SELECT slc.id
        FROM near_place np
        INNER JOIN stylebook_location_canonical slc ON slc.id = np.id
        WHERE np.by_distance OR np.is_contained
        """
        + order_sql
    )
    rows = session.exec(stmt.bindparams(**bind)).all()
    return [str(row.id) for row in rows]


def match_locations_in_boundary(
    session: Session,
    *,
    stylebook_id: int,
    project_id: int,
    boundary_id: int,
    params: PublicLocationSearchParams,
) -> list[tuple[str, BoundaryMatch]]:
    """Find the active canonical locations inside, or partly inside, one stored boundary.

    ``params`` gives the keyword filters. Its paging is not applied: the result has every match,
    in label order, and the caller keeps contained and partial matches apart.
    """
    require_search_boundary(session, project_id=project_id, boundary_id=boundary_id)
    stmt = text(
        f"""
        WITH {SEARCH_BOUNDARY_CTE}
        SELECT slc.id, {BOUNDARY_MATCH_COLUMNS}
        FROM stylebook_location_canonical slc
        {boundary_match_join("slc")}
        WHERE slc.stylebook_id = :stylebook_id
          AND slc.status = 'active'
          AND {BOUNDARY_MATCH_FILTER}
        """
    )
    matches = {
        str(row.id): boundary_match_from_row(row.match_class, row.match_share)
        for row in session.exec(
            stmt.bindparams(search_boundary_id=boundary_id, stylebook_id=stylebook_id)
        ).all()
    }
    if not matches:
        return []
    filters = location_filters(stylebook_id=stylebook_id, project_id=project_id, params=params)
    rows = session.exec(
        select(StylebookLocationCanonical.id, StylebookLocationCanonical.label).where(
            *filters, col(StylebookLocationCanonical.id).in_(matches)
        )
    ).all()
    ordered = sorted(rows, key=lambda row: (row.label.lower(), str(row.id)))
    return [(str(row.id), matches[str(row.id)]) for row in ordered]


def search_public_locations_by_geo(
    session: Session,
    *,
    stylebook_id: int,
    project_id: int,
    params: PublicLocationGeoSearchParams,
) -> tuple[list[PublicLocationOut], int]:
    bind = session.get_bind()
    if bind.dialect.name == "postgresql":
        geo_ids = _postgres_geo_ids(session, stylebook_id=stylebook_id, params=params)
        if not geo_ids:
            return [], 0
        filters = location_filters(
            stylebook_id=stylebook_id,
            project_id=project_id,
            params=PublicLocationSearchParams(
                q=params.q,
                location_type=params.location_type,
                natures=params.natures,
                min_mentions=params.min_mentions,
                attr_clauses=params.attr_clauses,
                include_metadata=False,
                limit=10_000,
                offset=0,
            ),
        )
        filters.append(col(StylebookLocationCanonical.id).in_(geo_ids))
        rows = list(session.exec(select(StylebookLocationCanonical).where(*filters)).all())
        order_index = {cid: idx for idx, cid in enumerate(geo_ids)}
        rows.sort(key=lambda row: order_index.get(str(row.id), 10_000_000))
    else:
        rows = _sqlite_geo_rows(
            session,
            stylebook_id=stylebook_id,
            project_id=project_id,
            params=params,
        )

    total = len(rows)
    page_rows = rows[params.offset : params.offset + params.limit]
    canonical_ids = [str(row.id) for row in page_rows if row.id is not None]
    mention_counts = _mention_counts_by_canonical(
        session,
        project_id=project_id,
        canonical_ids=canonical_ids,
    )
    story_counts = _story_counts_by_canonical(
        session,
        project_id=project_id,
        canonical_ids=canonical_ids,
    )
    stylebook_slug = stylebook_slugs_by_id(session, {stylebook_id}).get(stylebook_id)
    meta_by_id = {}
    if params.include_metadata:
        meta_by_id = load_meta_by_canonical_ids(
            session,
            meta_model=StylebookLocationMeta,
            canonical_fk_attr="stylebook_location_canonical_id",
            canonical_ids=canonical_ids,
        )
    items = [
        _location_to_public_out(
            row,
            mention_count=mention_counts.get(str(row.id), 0),
            story_count=story_counts.get(str(row.id), 0),
            stylebook_slug=stylebook_slug,
            metadata=meta_by_id.get(str(row.id), []),
        )
        for row in page_rows
    ]
    return items, total
