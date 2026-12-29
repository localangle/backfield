"""Stylebook-scoped canonical locations (org Stylebooks; aggregate evidence)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from backfield_db import (
    BackfieldProject,
    StylebookLocationAlias,
    StylebookLocationCanonical,
    SubstrateArticle,
    SubstrateLocation,
    SubstrateLocationMention,
)
from backfield_entities.activity import (
    EVENT_CANONICAL_CREATED,
    EVENT_CANONICAL_UPDATED,
    log_stylebook_activity_safe,
)
from backfield_entities.catalog.search import catalog_label_alias_ilike_filter
from backfield_entities.cleanup.edit_ops import UI_RENAME_ALIAS_PROVENANCE, apply_field_edits
from backfield_entities.cleanup.entity_models import cleanup_entity_models
from backfield_entities.entities.location.geometry_apply import (
    NoGeographyToApplyError,
    ShapeChangedError,
    adopt_saved_place_geometry,
    apply_canonical_geometry_to_substrates,
    suggest_substrate_for_geometry_apply,
)
from backfield_entities.entities.location.persist import create_standalone_canonical
from backfield_entities.geo.boundary_lock import lock_shapes
from backfield_entities.geo.geometry_bind import (
    GeometryBindError,
    assign_geojson_geometry,
    assign_geojson_geometry_exact_kind,
)
from backfield_entities.geo.geometry_kind import same_geometry_shape
from backfield_entities.geo.place_shape import place_shape, place_shapes
from backfield_events import record_canonical_updated
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, false, literal
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import Session, col, func, select

from stylebook_api.deps import get_auth, get_session
from stylebook_api.entities.location.locations import _escape_ilike_metacharacters
from stylebook_api.helpers.canonical_evidence_counts import (
    linked_substrate_counts_by_location_canonical as _linked_substrate_counts,
)
from stylebook_api.helpers.canonical_evidence_counts import (
    mention_counts_by_location_canonical as _mention_counts_by_canonical,
)
from stylebook_api.helpers.location_mention_text import first_occurrence_mention_text_by_mention_id
from stylebook_api.mention_serialization import article_fields_for_linked_mention
from stylebook_api.stylebook_permissions import require_stylebook_edit_access
from stylebook_api.stylebook_scope import (
    optional_project_filter_to_ids,
    require_stylebook_by_slug_in_auth_org,
)

router = APIRouter(prefix="/v1/stylebooks", tags=["stylebook-canonicals"])


def _created_by_user_id(auth: dict[str, Any]) -> int | None:
    if auth.get("type") != "session" or auth.get("user") is None:
        return None
    return int(auth["user"].id)  # type: ignore[union-attr]


class CanonicalLocationResponse(BaseModel):
    id: str
    slug: str
    label: str
    location_type: str | None = None
    formatted_address: str | None = None
    geometry_json: dict[str, Any] | None = None
    geometry_type: str | None = None
    status: str
    linked_substrate_count: int = 0
    mention_count: int = 0
    created_at: str
    updated_at: str

    @classmethod
    def from_row(
        cls,
        row: StylebookLocationCanonical,
        *,
        linked_substrate_count: int,
        mention_count: int,
        geometry_json: dict[str, Any] | None,
    ) -> CanonicalLocationResponse:
        """``geometry_json`` is the outline of a linked record, or the record's own shape."""
        return cls(
            id=str(row.id),
            slug=str(row.slug),
            label=str(row.label),
            location_type=str(row.location_type) if row.location_type else None,
            formatted_address=row.formatted_address,
            geometry_json=geometry_json,
            geometry_type=row.geometry_type,
            status=str(row.status),
            linked_substrate_count=int(linked_substrate_count),
            mention_count=int(mention_count),
            created_at=row.created_at.isoformat(),
            updated_at=row.updated_at.isoformat(),
        )


class PaginatedCanonicalLocationResponse(BaseModel):
    canonicals: list[CanonicalLocationResponse]
    total: int
    page: int
    per_page: int
    has_next: bool
    has_prev: bool


class CreateCanonicalLocationBody(BaseModel):
    label: str = Field(min_length=1)
    location_type: str | None = None
    formatted_address: str | None = None
    geometry_json: dict[str, Any] | None = None


class PatchCanonicalLocationBody(BaseModel):
    # Retiring a location is not an edit; it goes through the same retirement as people and
    # organizations, so a `status` here is refused instead of silently ignored.
    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    location_type: str | None = None
    formatted_address: str | None = None


class PatchCanonicalGeometryBody(BaseModel):
    geometry_json: dict[str, Any] | None = None
    # Only the drawing editor sends a label, and it can only say "caller_box". Any other
    # kind is derived from the shape, so a client cannot label an estimate as a boundary.
    geometry_kind: Literal["caller_box"] | None = None


class AdoptSavedPlaceGeometryBody(BaseModel):
    substrate_location_id: int
    shown_geometry_json: dict[str, Any] | None = Field(
        default=None,
        description=(
            "The shape of the saved place that the editor saw. It is never stored. When the "
            "saved place has another shape now, the answer is 409 and nothing changes."
        ),
    )


class ApplyCanonicalGeometryBody(BaseModel):
    substrate_location_ids: list[int] = Field(min_length=1)
    shown_geometry_json: dict[str, Any] | None = Field(
        default=None,
        description=(
            "The shape of the location that the editor saw. It is never stored. When the "
            "location has another shape now, the answer is 409 and nothing changes."
        ),
    )


class ApplyCanonicalGeometrySkipped(BaseModel):
    id: int
    reason: str


class ApplyCanonicalGeometryResponse(BaseModel):
    updated_ids: list[int]
    skipped: list[ApplyCanonicalGeometrySkipped] = Field(default_factory=list)
    cache_rows_purged: int = 0


def _canonical_filters(
    *,
    stylebook_id: int,
    status: Literal["active", "inactive", "all"],
    q: str | None,
    type_filter: str | None,
) -> list[ColumnElement[bool]]:
    filters: list[ColumnElement[bool]] = [StylebookLocationCanonical.stylebook_id == stylebook_id]
    if status != "all":
        filters.append(StylebookLocationCanonical.status == status)
    q_text = (q or "").strip()
    if q_text:
        filters.append(
            catalog_label_alias_ilike_filter(
                q_text,
                label_column=col(StylebookLocationCanonical.label),
                canonical_id_column=col(StylebookLocationCanonical.id),
                alias_model=StylebookLocationAlias,
                alias_canonical_id_column=col(StylebookLocationAlias.location_canonical_id),
                alias_normalized_column=col(StylebookLocationAlias.normalized_alias),
            )
        )
    if type_filter is not None:
        tf = type_filter.strip()
        if tf:
            filters.append(col(StylebookLocationCanonical.location_type) == tf)
    return filters


def _min_mentions_subquery(*, project_ids: list[int], min_mentions: int) -> Any:
    """Canonical ids with at least ``min_mentions`` non-deleted mentions in ``project_ids``."""
    return (
        select(SubstrateLocation.stylebook_location_canonical_id)
        .select_from(SubstrateLocationMention)
        .join(SubstrateLocation, SubstrateLocation.id == SubstrateLocationMention.location_id)
        .where(
            col(SubstrateLocation.project_id).in_(project_ids),
            col(SubstrateLocation.stylebook_location_canonical_id).is_not(None),
            SubstrateLocationMention.deleted == false(),
        )
        .group_by(SubstrateLocation.stylebook_location_canonical_id)
        .having(func.count(col(SubstrateLocationMention.id)) >= min_mentions)
    )


def _activity_order_columns(*, project_ids: list[int]) -> tuple[Any, ...]:
    """Order by latest catalog edit or latest linked substrate update in scope (desc)."""
    max_sub_updated = (
        select(func.max(col(SubstrateLocation.updated_at)))
        .where(
            col(SubstrateLocation.stylebook_location_canonical_id)
            == col(StylebookLocationCanonical.id),
            col(SubstrateLocation.project_id).in_(project_ids),
        )
        .scalar_subquery()
    )
    canon_updated = col(StylebookLocationCanonical.updated_at)
    # Portable across Postgres and SQLite (no ``greatest`` on SQLite).
    coalesced = func.coalesce(max_sub_updated, canon_updated)
    activity = case(
        (coalesced > canon_updated, coalesced),
        else_=canon_updated,
    )
    label_lower = func.lower(col(StylebookLocationCanonical.label))
    return (activity.desc(), label_lower.asc(), col(StylebookLocationCanonical.id).asc())


class LinkedSubstrateItem(BaseModel):
    id: int
    name: str
    normalized_name: str
    mention_count: int = 0
    location_type: str
    canonical_link_status: str
    formatted_address: str | None = None
    geometry_type: str | None = None
    suggested_for_geometry: bool = False
    project_id: int
    project_slug: str
    project_name: str


class LinkedSubstratesResponse(BaseModel):
    substrates: list[LinkedSubstrateItem]


class LinkedMention(BaseModel):
    substrate_location_id: int
    mention_id: int
    article_id: int
    article_headline: str | None = None
    article_url: str | None = None
    original_text: str | None = None
    mention_nature: str | None = None
    description: str | None = None
    location_name: str
    location_type: str | None = None
    formatted_address: str | None = None
    geometry_type: str | None = None
    geometry_json: dict[str, Any] | None = None
    has_geometry: bool = False
    cache_id: str | None = None
    created_at: str | None = None
    link_location_cache_id: str | None = None
    link_location_mention_id: int | None = None


class LocationMentionsResponse(BaseModel):
    canonical_location_id: str
    canonical_name: str
    mentions: list[LinkedMention]
    total: int
    limit: int
    offset: int


@router.get(
    "/{stylebook_slug}/canonical-locations",
    response_model=PaginatedCanonicalLocationResponse,
)
def list_canonical_locations(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description=(
            "Optional project slug to filter evidence/counts (canonicals remain stylebook-scoped)."
        ),
    ),
    q: str | None = None,
    status: Literal["active", "inactive", "all"] = Query(
        "active",
        description="Canonical status to list. Active records are shown by default.",
    ),
    type_filter: str | None = Query(None),
    min_mentions: int = Query(
        0,
        ge=0,
        le=1_000_000,
        description="Only canonicals with at least this many mentions in the project scope.",
    ),
    sort: Literal["label", "recent"] = Query(
        "label",
        description=(
            "``label``: alphabetical (default; search uses relevance rank first). "
            "``recent``: most recently edited canonical or linked substrate in scope, newest first."
        ),
    ),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedCanonicalLocationResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")

    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )

    filters = list(
        _canonical_filters(stylebook_id=int(sb.id), status=status, q=q, type_filter=type_filter)
    )
    if min_mentions > 0:
        filters.append(
            col(StylebookLocationCanonical.id).in_(
                _min_mentions_subquery(
                    project_ids=project_ids,
                    min_mentions=min_mentions,
                )
            )
        )
    total = int(
        session.scalar(select(func.count()).select_from(StylebookLocationCanonical).where(*filters))
        or 0
    )

    label_lower = func.lower(col(StylebookLocationCanonical.label))
    label_col = col(StylebookLocationCanonical.label)
    q_text = (q or "").strip()
    if sort == "recent":
        order_by = _activity_order_columns(project_ids=project_ids)
    elif q_text:
        q_lower = q_text.lower()
        esc = _escape_ilike_metacharacters(q_text)
        prefix_pat = f"{esc}%"
        rank = case(
            (label_lower == literal(q_lower), 0),
            (label_col.ilike(prefix_pat, escape="\\"), 1),
            else_=2,
        )
        order_by = (
            rank.asc(),
            func.length(label_col).asc(),
            label_lower.asc(),
            col(StylebookLocationCanonical.id).asc(),
        )
    else:
        order_by = (label_lower.asc(), col(StylebookLocationCanonical.id).asc())

    rows = list(
        session.exec(
            select(StylebookLocationCanonical)
            .where(*filters)
            .order_by(*order_by)
            .offset(offset)
            .limit(limit)
        ).all()
    )
    cids = [str(r.id) for r in rows if r.id is not None]
    mc = _mention_counts_by_canonical(session, project_ids=project_ids, canonical_ids=cids)
    lc = _linked_substrate_counts(session, project_ids=project_ids, canonical_ids=cids)
    out = [
        CanonicalLocationResponse.from_row(
            r,
            linked_substrate_count=lc.get(str(r.id), 0),
            mention_count=mc.get(str(r.id), 0),
            geometry_json=shape,
        )
        for r, shape in zip(rows, place_shapes(session, rows), strict=True)
    ]
    page = offset // limit + 1 if limit else 1
    return PaginatedCanonicalLocationResponse(
        canonicals=out,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(out) < total,
        has_prev=offset > 0,
    )


@router.get("/{stylebook_slug}/canonical-locations/types")
def list_canonical_location_types(
    stylebook_slug: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> dict[str, list[str]]:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    rows = session.exec(
        select(StylebookLocationCanonical.location_type).where(
            StylebookLocationCanonical.stylebook_id == int(sb.id),
            col(StylebookLocationCanonical.location_type).is_not(None),
            func.length(func.trim(col(StylebookLocationCanonical.location_type))) > 0,
        )
    ).all()
    types = sorted({str(r).strip() for r in rows if r is not None and str(r).strip()})
    return {"types": types}


@router.get(
    "/{stylebook_slug}/canonical-locations/{canonical_id}",
    response_model=CanonicalLocationResponse,
)
def get_canonical_location(
    stylebook_slug: str,
    canonical_id: str,
    project: str | None = Query(
        None,
        description=(
            "Optional project slug to filter evidence/counts (default: all visible projects)."
        ),
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> CanonicalLocationResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical location not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    cid = str(canon.id)
    mc = _mention_counts_by_canonical(session, project_ids=project_ids, canonical_ids=[cid])
    lc = _linked_substrate_counts(session, project_ids=project_ids, canonical_ids=[cid])
    return CanonicalLocationResponse.from_row(
        canon,
        linked_substrate_count=lc.get(cid, 0),
        mention_count=mc.get(cid, 0),
        geometry_json=place_shape(session, canon),
    )


@router.post(
    "/{stylebook_slug}/canonical-locations",
    response_model=CanonicalLocationResponse,
)
def create_canonical_location(
    stylebook_slug: str,
    body: CreateCanonicalLocationBody,
    project: str | None = Query(
        None,
        description="Optional project slug to filter evidence/counts in the response.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> CanonicalLocationResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    label = body.label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="label is required")

    canon = create_standalone_canonical(
        session,
        stylebook_id=int(sb.id),
        label=label,
        location_type=body.location_type,
        formatted_address=body.formatted_address,
        geometry_json=body.geometry_json,
        provenance="stylebook_ui_manual",
    )
    log_stylebook_activity_safe(
        session,
        stylebook_id=int(sb.id),
        actor_type="user",
        actor_user_id=_created_by_user_id(auth),
        source="manual_ui",
        event_type=EVENT_CANONICAL_CREATED,
        entity_type="location",
        entity_id=str(canon.id),
        entity_label=str(canon.label),
        payload_json={"location_type": canon.location_type},
    )
    session.commit()
    session.refresh(canon)

    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    cid = str(canon.id)
    mc = _mention_counts_by_canonical(session, project_ids=project_ids, canonical_ids=[cid])
    lc = _linked_substrate_counts(session, project_ids=project_ids, canonical_ids=[cid])
    return CanonicalLocationResponse.from_row(
        canon,
        linked_substrate_count=lc.get(cid, 0),
        mention_count=mc.get(cid, 0),
        geometry_json=place_shape(session, canon),
    )


@router.patch(
    "/{stylebook_slug}/canonical-locations/{canonical_id}",
    response_model=CanonicalLocationResponse,
)
def patch_canonical_location(
    stylebook_slug: str,
    canonical_id: str,
    body: PatchCanonicalLocationBody,
    project: str | None = Query(
        None,
        description="Optional project slug to filter evidence/counts in the response.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> CanonicalLocationResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical location not found")

    updates = body.model_dump(exclude_unset=True)
    try:
        apply_field_edits(
            session,
            cleanup_entity_models("locations"),
            canon,
            updates,
            old_label_alias_provenance=UI_RENAME_ALIAS_PROVENANCE,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    log_stylebook_activity_safe(
        session,
        stylebook_id=int(sb.id),
        actor_type="user",
        actor_user_id=_created_by_user_id(auth),
        source="manual_ui",
        event_type=EVENT_CANONICAL_UPDATED,
        entity_type="location",
        entity_id=str(canon.id),
        entity_label=str(canon.label),
        payload_json=updates,
    )
    record_canonical_updated(
        session,
        stylebook_id=int(sb.id),
        entity_type="location",
        canonical_id=str(canon.id),
        label=str(canon.label),
    )
    session.add(canon)
    session.commit()
    session.refresh(canon)

    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    cid = str(canon.id)
    mc = _mention_counts_by_canonical(session, project_ids=project_ids, canonical_ids=[cid])
    lc = _linked_substrate_counts(session, project_ids=project_ids, canonical_ids=[cid])
    return CanonicalLocationResponse.from_row(
        canon,
        linked_substrate_count=lc.get(cid, 0),
        mention_count=mc.get(cid, 0),
        geometry_json=place_shape(session, canon),
    )


def _record_geometry_update(
    session: Session, *, stylebook_id: int, auth: dict[str, Any], canon: StylebookLocationCanonical
) -> None:
    log_stylebook_activity_safe(
        session,
        stylebook_id=stylebook_id,
        actor_type="user",
        actor_user_id=_created_by_user_id(auth),
        source="manual_ui",
        event_type=EVENT_CANONICAL_UPDATED,
        entity_type="location",
        entity_id=str(canon.id),
        entity_label=str(canon.label),
        payload_json={"geometry_updated": True},
    )
    record_canonical_updated(
        session,
        stylebook_id=stylebook_id,
        entity_type="location",
        canonical_id=str(canon.id),
        label=str(canon.label),
    )


@router.patch(
    "/{stylebook_slug}/canonical-locations/{canonical_id}/geometry",
    response_model=dict[str, str],
)
def patch_canonical_location_geometry(
    stylebook_slug: str,
    canonical_id: str,
    body: PatchCanonicalGeometryBody,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> dict[str, str]:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical location not found")
    lock_shapes(session, records=[canon])
    try:
        # An unchanged shape keeps the kind it already has, whatever label the caller sends.
        # Dict equality ignores key order, so a reordered copy of the same shape counts as
        # unchanged. A changed shape takes the caller's label, or the shape's own kind.
        # An unchanged shape keeps its stored kind, NULL included. A derived kind would label a
        # legacy row, and only the backfill labels those.
        # A linked record keeps everything, also a shape of its own that nobody sees now.
        if not same_geometry_shape(body.geometry_json, place_shape(session, canon)):
            assign_geojson_geometry(
                session, canon, body.geometry_json, geometry_kind=body.geometry_kind
            )
        elif canon.boundary_id is None:
            assign_geojson_geometry_exact_kind(
                session, canon, body.geometry_json, kind=canon.geometry_kind, boundary_id=None
            )
    except GeometryBindError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    canon.updated_at = datetime.now(UTC)
    _record_geometry_update(session, stylebook_id=int(sb.id), auth=auth, canon=canon)
    session.add(canon)
    session.commit()
    return {"message": "ok", "id": str(canon.id)}


@router.post(
    "/{stylebook_slug}/canonical-locations/{canonical_id}/geometry/adopt-from-substrate",
    response_model=dict[str, str],
)
def adopt_canonical_location_geometry_from_substrate(
    stylebook_slug: str,
    canonical_id: str,
    body: AdoptSavedPlaceGeometryBody,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> dict[str, str]:
    """Give the record the geography that one of its saved places has now."""
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical location not found")
    project_ids = optional_project_filter_to_ids(
        session, auth=auth, project_slug=None, organization_id=int(sb.organization_id)
    )
    place = session.get(SubstrateLocation, body.substrate_location_id)
    not_found = HTTPException(status_code=404, detail="Saved place not found for this location")
    if place is None or int(place.project_id) not in project_ids:
        raise not_found
    try:
        adopted = adopt_saved_place_geometry(
            session, canon=canon, place=place, shown=body.shown_geometry_json
        )
    except LookupError as exc:
        raise not_found from exc
    except ShapeChangedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GeometryBindError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not adopted:
        raise HTTPException(status_code=400, detail="This saved place has no geography")
    _record_geometry_update(session, stylebook_id=int(sb.id), auth=auth, canon=canon)
    session.commit()
    return {"message": "ok", "id": str(canon.id)}


@router.post(
    "/{stylebook_slug}/canonical-locations/{canonical_id}/geometry/apply-to-substrates",
    response_model=ApplyCanonicalGeometryResponse,
)
def apply_canonical_location_geometry_to_substrates(
    stylebook_slug: str,
    canonical_id: str,
    body: ApplyCanonicalGeometryBody,
    project: str | None = Query(
        None,
        description=(
            "Optional project slug to limit visible saved places (default: all visible projects)."
        ),
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> ApplyCanonicalGeometryResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical location not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    try:
        result = apply_canonical_geometry_to_substrates(
            session,
            canon=canon,
            substrate_ids=body.substrate_location_ids,
            visible_project_ids=project_ids,
            shown=body.shown_geometry_json,
        )
    except (NoGeographyToApplyError, ShapeChangedError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GeometryBindError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_stylebook_activity_safe(
        session,
        stylebook_id=int(sb.id),
        actor_type="user",
        actor_user_id=_created_by_user_id(auth),
        source="manual_ui",
        event_type=EVENT_CANONICAL_UPDATED,
        entity_type="location",
        entity_id=str(canon.id),
        entity_label=str(canon.label),
        payload_json={
            "applied_geometry_to_saved_places": True,
            "updated_ids": list(result.updated_ids),
            "skipped": [{"id": item.id, "reason": item.reason} for item in result.skipped],
            "cache_rows_purged": result.cache_rows_purged,
        },
    )
    record_canonical_updated(
        session,
        stylebook_id=int(sb.id),
        entity_type="location",
        canonical_id=str(canon.id),
        label=str(canon.label),
    )
    session.commit()
    return ApplyCanonicalGeometryResponse(
        updated_ids=list(result.updated_ids),
        skipped=[
            ApplyCanonicalGeometrySkipped(id=item.id, reason=item.reason) for item in result.skipped
        ],
        cache_rows_purged=result.cache_rows_purged,
    )


@router.delete("/{stylebook_slug}/canonical-locations/{canonical_id}")
def delete_canonical_location(
    stylebook_slug: str,
    canonical_id: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> dict[str, Any]:
    # NOTE: deletion affects all projects referencing this canonical; keep admin-only for now.
    from backfield_auth.gate import require_org_admin
    from backfield_entities.entities.location.delete import (
        delete_location_canonical_and_requeue,
    )

    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    require_org_admin(session, auth, int(sb.organization_id))

    try:
        result = delete_location_canonical_and_requeue(
            session,
            stylebook_id=int(sb.id),
            organization_id=int(sb.organization_id),
            canonical_id=canonical_id,
            actor_user_id=_created_by_user_id(auth),
            source="manual_ui",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    session.commit()
    return {
        "message": "deleted",
        "id": result.canonical_id,
        "unlinked_substrate_count": result.unlinked_substrate_count,
    }


@router.get(
    "/{stylebook_slug}/canonical-locations/{canonical_id}/linked-substrates",
    response_model=LinkedSubstratesResponse,
)
def list_canonical_linked_substrates(
    stylebook_slug: str,
    canonical_id: str,
    project: str | None = Query(
        None,
        description="Optional project slug to filter substrates (default: all visible projects).",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> LinkedSubstratesResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical location not found")

    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    rows = list(
        session.exec(
            select(SubstrateLocation, BackfieldProject)
            .join(BackfieldProject, BackfieldProject.id == SubstrateLocation.project_id)
            .where(
                col(SubstrateLocation.project_id).in_(project_ids),
                SubstrateLocation.stylebook_location_canonical_id == str(canon.id),
            )
            .order_by(
                func.lower(col(BackfieldProject.name)).asc(),
                func.lower(col(SubstrateLocation.name)).asc(),
                col(SubstrateLocation.id).asc(),
            )
        ).all()
    )
    location_ids = [int(loc.id) for loc, _ in rows if loc.id is not None]  # type: ignore[arg-type]
    mention_counts: dict[int, int] = {}
    if location_ids:
        mention_counts = {
            int(location_id): int(count or 0)
            for location_id, count in session.exec(
                select(
                    col(SubstrateLocationMention.location_id),
                    func.count(col(SubstrateLocationMention.id)),
                )
                .join(SubstrateArticle, SubstrateArticle.id == SubstrateLocationMention.article_id)
                .where(
                    col(SubstrateLocationMention.location_id).in_(location_ids),
                    SubstrateLocationMention.deleted == false(),
                    col(SubstrateArticle.project_id).in_(project_ids),
                    SubstrateArticle.deleted == false(),
                )
                .group_by(col(SubstrateLocationMention.location_id))
            ).all()
        }
    return LinkedSubstratesResponse(
        substrates=[
            LinkedSubstrateItem(
                id=int(loc.id),  # type: ignore[arg-type]
                name=str(loc.name),
                normalized_name=str(loc.normalized_name or ""),
                mention_count=mention_counts.get(int(loc.id), 0),  # type: ignore[arg-type]
                location_type=str(loc.location_type or ""),
                canonical_link_status=str(loc.canonical_link_status or ""),
                formatted_address=(loc.formatted_address or "").strip() or None,
                geometry_type=(str(loc.geometry_type) if loc.geometry_type else None),
                suggested_for_geometry=suggest_substrate_for_geometry_apply(
                    substrate_location_type=loc.location_type,
                    canonical_location_type=canon.location_type,
                ),
                project_id=int(project_row.id),  # type: ignore[arg-type]
                project_slug=str(project_row.slug),
                project_name=str(project_row.name),
            )
            for loc, project_row in rows
        ]
    )


@router.get(
    "/{stylebook_slug}/canonical-locations/{canonical_id}/mentions",
    response_model=LocationMentionsResponse,
)
def list_canonical_location_mentions(
    stylebook_slug: str,
    canonical_id: str,
    project: str | None = Query(
        None,
        description="Optional project slug to filter mentions (default: all visible projects).",
    ),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    sort: str | None = Query(None, description="article | created_at (default)"),
    sort_direction: str = Query("desc", description="asc or desc"),
    substrate_location_id: int | None = Query(
        None,
        description="Optional linked substrate id to scope mentions to one substrate location.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> LocationMentionsResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical location not found")

    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )

    base_where: list[ColumnElement[bool]] = [
        SubstrateLocation.stylebook_location_canonical_id == str(canon.id),
        col(SubstrateLocation.project_id).in_(project_ids),
        SubstrateLocationMention.deleted == false(),
        col(SubstrateArticle.project_id).in_(project_ids),
        SubstrateArticle.deleted == false(),
    ]
    if substrate_location_id is not None:
        base_where.append(col(SubstrateLocation.id) == int(substrate_location_id))

    total = int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocationMention)
            .join(SubstrateArticle, SubstrateArticle.id == SubstrateLocationMention.article_id)
            .join(SubstrateLocation, SubstrateLocation.id == SubstrateLocationMention.location_id)
            .where(*base_where)
        )
        or 0
    )

    descending = sort_direction.strip().lower() != "asc"
    if sort == "article":
        headline_sort = col(SubstrateArticle.headline)
        order_by = headline_sort.desc() if descending else headline_sort.asc()
    else:
        ts = col(SubstrateLocationMention.updated_at)
        order_by = ts.desc() if descending else ts.asc()

    triples = list(
        session.exec(
            select(SubstrateLocationMention, SubstrateArticle, SubstrateLocation)
            .join(SubstrateArticle, SubstrateArticle.id == SubstrateLocationMention.article_id)
            .join(SubstrateLocation, SubstrateLocation.id == SubstrateLocationMention.location_id)
            .where(*base_where)
            .order_by(order_by)
            .offset(offset)
            .limit(limit)
        ).all()
    )
    mention_ids = [int(m.id) for m, _, _ in triples if m.id is not None]  # type: ignore[union-attr]
    texts = first_occurrence_mention_text_by_mention_id(session, mention_ids)

    shapes = place_shapes(session, [loc for _, _, loc in triples])
    mentions_out: list[LinkedMention] = []
    for (mention, article, loc), shape in zip(triples, shapes, strict=True):
        mid = int(mention.id)  # type: ignore[arg-type]
        aid = int(article.id)  # type: ignore[arg-type]
        created = mention.created_at
        lid_sub = int(loc.id)  # type: ignore[arg-type]
        ah, au = article_fields_for_linked_mention(article)
        mentions_out.append(
            LinkedMention(
                substrate_location_id=lid_sub,
                mention_id=mid,
                article_id=aid,
                article_headline=ah,
                article_url=au,
                original_text=texts.get(mid),
                mention_nature=mention.nature,
                description=mention.role_in_story,
                location_name=str(loc.name),
                location_type=loc.location_type,
                formatted_address=loc.formatted_address,
                geometry_type=loc.geometry_type,
                geometry_json=shape,
                has_geometry=bool(shape),
                cache_id=None,
                created_at=created.isoformat() if created else None,
                link_location_cache_id=None,
                link_location_mention_id=mid,
            )
        )

    return LocationMentionsResponse(
        canonical_location_id=str(canon.id),
        canonical_name=str(canon.label),
        mentions=mentions_out,
        total=total,
        limit=limit,
        offset=offset,
    )
