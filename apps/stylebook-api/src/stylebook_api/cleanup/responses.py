"""Cleanup check response builders, with evidence counts and empty pages."""

from __future__ import annotations

from typing import Any

from backfield_db import (
    StylebookLocationCanonical,
    StylebookOrganizationCanonical,
    StylebookPersonCanonical,
)
from backfield_entities.geo.place_shape import place_shapes
from backfield_entities.quality.types import (
    CleanupLocationGeographyIssueRow,
    CleanupNameMismatchIssueRow,
)
from sqlmodel import Session

from stylebook_api.cleanup.schemas import (
    CleanupLocationIssueOut,
    CleanupLocationMismatchIssueOut,
    CleanupOrganizationMismatchIssueOut,
    CleanupPersonMismatchIssueOut,
    CleanupQuestionableOrganizationIssueOut,
    CleanupQuestionablePersonIssueOut,
    PaginatedCleanupLocationMismatchResponse,
    PaginatedCleanupLocationsResponse,
    PaginatedCleanupOrganizationMismatchResponse,
    PaginatedCleanupPersonMismatchResponse,
    PaginatedCleanupQuestionableOrganizationsResponse,
    PaginatedCleanupQuestionablePeopleResponse,
    PaginatedDuplicateClustersResponse,
)
from stylebook_api.helpers.canonical_evidence_counts import (
    linked_substrate_counts_by_location_canonical,
    linked_substrate_counts_by_organization_canonical,
    linked_substrate_counts_by_person_canonical,
    mention_counts_by_location_canonical,
    mention_counts_by_organization_canonical,
    mention_counts_by_person_canonical,
)
from stylebook_api.routers.stylebook_canonicals import CanonicalLocationResponse
from stylebook_api.routers.stylebook_organization_canonicals import CanonicalOrganizationResponse
from stylebook_api.routers.stylebook_person_canonicals import CanonicalPersonResponse


def canonical_label_for_entity(
    session: Session,
    *,
    stylebook_id: int,
    entity_type: str,
    canonical_id: str,
) -> str | None:
    canonical_id = canonical_id.strip()
    if not canonical_id:
        return None
    if entity_type == "location":
        row = session.get(StylebookLocationCanonical, canonical_id)
    elif entity_type == "person":
        row = session.get(StylebookPersonCanonical, canonical_id)
    elif entity_type == "organization":
        row = session.get(StylebookOrganizationCanonical, canonical_id)
    else:
        return None
    if row is None or int(row.stylebook_id) != int(stylebook_id):
        return None
    return str(row.label).strip() or None


def canonical_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, Any],
    canonical_ids: list[str],
) -> list[CanonicalLocationResponse]:
    mc = mention_counts_by_location_canonical(
        session, project_ids=project_ids, canonical_ids=canonical_ids
    )
    lc = linked_substrate_counts_by_location_canonical(
        session, project_ids=project_ids, canonical_ids=canonical_ids
    )
    rows = [rows_by_id[cid] for cid in canonical_ids if cid in rows_by_id]
    shapes = dict(zip([str(row.id) for row in rows], place_shapes(session, rows), strict=True))
    out: list[CanonicalLocationResponse] = []
    for cid in canonical_ids:
        row = rows_by_id.get(cid)
        if row is None:
            continue
        out.append(
            CanonicalLocationResponse.from_row(
                row,
                linked_substrate_count=lc.get(cid, 0),
                mention_count=mc.get(cid, 0),
                geometry_json=shapes[cid],
            )
        )
    return out


def canonical_issue_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, StylebookLocationCanonical],
    items: list[CleanupLocationGeographyIssueRow],
) -> list[CleanupLocationIssueOut]:
    canonical_ids = [item.id for item in items]
    mc = mention_counts_by_location_canonical(
        session, project_ids=project_ids, canonical_ids=canonical_ids
    )
    lc = linked_substrate_counts_by_location_canonical(
        session, project_ids=project_ids, canonical_ids=canonical_ids
    )
    rows = [rows_by_id[cid] for cid in canonical_ids if cid in rows_by_id]
    shapes = dict(zip([str(row.id) for row in rows], place_shapes(session, rows), strict=True))
    out: list[CleanupLocationIssueOut] = []
    for item in items:
        row = rows_by_id.get(item.id)
        if row is None:
            continue
        base = CanonicalLocationResponse.from_row(
            row,
            linked_substrate_count=lc.get(item.id, 0),
            mention_count=mc.get(item.id, 0),
            geometry_json=shapes[item.id],
        )
        out.append(
            CleanupLocationIssueOut(
                **base.model_dump(),
                geography_issue=item.issue,
                distant_linked_count=int(item.distant_linked_count),
            )
        )
    return out


def person_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, StylebookPersonCanonical],
    canonical_ids: list[str],
) -> list[CanonicalPersonResponse]:
    mc = mention_counts_by_person_canonical(
        session, project_ids=project_ids, canonical_ids=canonical_ids
    )
    lc = linked_substrate_counts_by_person_canonical(
        session, project_ids=project_ids, canonical_ids=canonical_ids
    )
    out: list[CanonicalPersonResponse] = []
    for cid in canonical_ids:
        row = rows_by_id.get(cid)
        if row is None:
            continue
        out.append(
            CanonicalPersonResponse.from_canonical(
                row,
                linked_substrate_count=lc.get(cid, 0),
                mention_count=mc.get(cid, 0),
            )
        )
    return out


def organization_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, StylebookOrganizationCanonical],
    canonical_ids: list[str],
) -> list[CanonicalOrganizationResponse]:
    mc = mention_counts_by_organization_canonical(
        session, project_ids=project_ids, canonical_ids=canonical_ids
    )
    lc = linked_substrate_counts_by_organization_canonical(
        session, project_ids=project_ids, canonical_ids=canonical_ids
    )
    out: list[CanonicalOrganizationResponse] = []
    for cid in canonical_ids:
        row = rows_by_id.get(cid)
        if row is None:
            continue
        out.append(
            CanonicalOrganizationResponse.from_canonical(
                row,
                linked_substrate_count=lc.get(cid, 0),
                mention_count=mc.get(cid, 0),
            )
        )
    return out


def person_mismatch_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, StylebookPersonCanonical],
    items: list[CleanupNameMismatchIssueRow],
) -> list[CleanupPersonMismatchIssueOut]:
    canonical_ids = [item.id for item in items]
    base_rows = person_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        canonical_ids=canonical_ids,
    )
    by_id = {row.id: row for row in base_rows}
    out: list[CleanupPersonMismatchIssueOut] = []
    for item in items:
        base = by_id.get(item.id)
        if base is None:
            continue
        out.append(
            CleanupPersonMismatchIssueOut(
                **base.model_dump(),
                mismatched_linked_count=int(item.mismatched_linked_count),
                mismatched_examples=list(item.mismatched_examples),
            )
        )
    return out


def organization_mismatch_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, StylebookOrganizationCanonical],
    items: list[CleanupNameMismatchIssueRow],
) -> list[CleanupOrganizationMismatchIssueOut]:
    canonical_ids = [item.id for item in items]
    base_rows = organization_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        canonical_ids=canonical_ids,
    )
    by_id = {row.id: row for row in base_rows}
    out: list[CleanupOrganizationMismatchIssueOut] = []
    for item in items:
        base = by_id.get(item.id)
        if base is None:
            continue
        out.append(
            CleanupOrganizationMismatchIssueOut(
                **base.model_dump(),
                mismatched_linked_count=int(item.mismatched_linked_count),
                mismatched_examples=list(item.mismatched_examples),
            )
        )
    return out


def questionable_organization_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, StylebookOrganizationCanonical],
    cached_rows: list[Any],
) -> list[CleanupQuestionableOrganizationIssueOut]:
    canonical_ids = [
        str((row.canonical_ids_json or [None])[0]) for row in cached_rows if row.canonical_ids_json
    ]
    base_rows = organization_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        canonical_ids=canonical_ids,
    )
    by_id = {row.id: row for row in base_rows}
    out: list[CleanupQuestionableOrganizationIssueOut] = []
    for cached in cached_rows:
        canonical_ids_json = cached.canonical_ids_json or []
        if not canonical_ids_json:
            continue
        canonical_id = str(canonical_ids_json[0])
        base = by_id.get(canonical_id)
        if base is None:
            continue
        payload = cached.payload_json if isinstance(cached.payload_json, dict) else {}
        out.append(
            CleanupQuestionableOrganizationIssueOut(
                **base.model_dump(),
                prefilter_score=int(payload.get("prefilter_score", 0)),
                prefilter_signals=[
                    str(signal)
                    for signal in (payload.get("prefilter_signals") or [])
                    if str(signal).strip()
                ],
                llm_decision=str(payload.get("llm_decision") or "flag"),
                category=str(payload.get("category") or "other_non_organization"),
                confidence=str(payload.get("confidence") or "medium"),
                explanation=str(payload.get("explanation") or ""),
                suggested_entity_type=str(payload.get("suggested_entity_type") or "unknown"),
                sample_mentions=[
                    str(sample)
                    for sample in (payload.get("sample_mentions") or [])
                    if str(sample).strip()
                ],
            )
        )
    return out


def questionable_person_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, StylebookPersonCanonical],
    cached_rows: list[Any],
) -> list[CleanupQuestionablePersonIssueOut]:
    canonical_ids = [
        str((row.canonical_ids_json or [None])[0]) for row in cached_rows if row.canonical_ids_json
    ]
    base_rows = person_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        canonical_ids=canonical_ids,
    )
    by_id = {row.id: row for row in base_rows}
    out: list[CleanupQuestionablePersonIssueOut] = []
    for cached in cached_rows:
        canonical_ids_json = cached.canonical_ids_json or []
        if not canonical_ids_json:
            continue
        canonical_id = str(canonical_ids_json[0])
        base = by_id.get(canonical_id)
        if base is None:
            continue
        payload = cached.payload_json if isinstance(cached.payload_json, dict) else {}
        out.append(
            CleanupQuestionablePersonIssueOut(
                **base.model_dump(),
                prefilter_score=int(payload.get("prefilter_score", 0)),
                prefilter_signals=[
                    str(signal)
                    for signal in (payload.get("prefilter_signals") or [])
                    if str(signal).strip()
                ],
                category=str(payload.get("category") or "organization_like"),
                confidence=str(payload.get("confidence") or "medium"),
                explanation=str(payload.get("explanation") or ""),
                suggested_entity_type=str(payload.get("suggested_entity_type") or "unknown"),
                matching_organization_type=(
                    str(payload.get("matching_organization_type"))
                    if payload.get("matching_organization_type")
                    else None
                ),
                sample_mentions=[
                    str(sample)
                    for sample in (payload.get("sample_mentions") or [])
                    if str(sample).strip()
                ],
            )
        )
    return out


def location_mismatch_responses_with_counts(
    session: Session,
    *,
    project_ids: list[int],
    rows_by_id: dict[str, StylebookLocationCanonical],
    items: list[CleanupNameMismatchIssueRow],
) -> list[CleanupLocationMismatchIssueOut]:
    canonical_ids = [item.id for item in items]
    base_rows = canonical_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        canonical_ids=canonical_ids,
    )
    by_id = {row.id: row for row in base_rows}
    out: list[CleanupLocationMismatchIssueOut] = []
    for item in items:
        base = by_id.get(item.id)
        if base is None:
            continue
        out.append(
            CleanupLocationMismatchIssueOut(
                **base.model_dump(),
                mismatched_linked_count=int(item.mismatched_linked_count),
                mismatched_examples=list(item.mismatched_examples),
            )
        )
    return out


def paginated_cluster_page(limit: int, offset: int) -> int:
    return offset // limit + 1 if limit else 1


def empty_cluster_response(limit: int, offset: int) -> PaginatedDuplicateClustersResponse:
    page = paginated_cluster_page(limit, offset)
    return PaginatedDuplicateClustersResponse(
        clusters=[],
        total=0,
        page=page,
        per_page=limit,
        has_next=False,
        has_prev=offset > 0,
    )


def empty_location_issues_response(limit: int, offset: int) -> PaginatedCleanupLocationsResponse:
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupLocationsResponse(
        canonicals=[],
        total=0,
        page=page,
        per_page=limit,
        has_next=False,
        has_prev=offset > 0,
    )


def empty_person_mismatch_response(
    limit: int,
    offset: int,
) -> PaginatedCleanupPersonMismatchResponse:
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupPersonMismatchResponse(
        canonicals=[],
        total=0,
        page=page,
        per_page=limit,
        has_next=False,
        has_prev=offset > 0,
    )


def empty_organization_mismatch_response(
    limit: int,
    offset: int,
) -> PaginatedCleanupOrganizationMismatchResponse:
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupOrganizationMismatchResponse(
        canonicals=[],
        total=0,
        page=page,
        per_page=limit,
        has_next=False,
        has_prev=offset > 0,
    )


def empty_questionable_organization_response(
    limit: int,
    offset: int,
) -> PaginatedCleanupQuestionableOrganizationsResponse:
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupQuestionableOrganizationsResponse(
        canonicals=[],
        total=0,
        page=page,
        per_page=limit,
        has_next=False,
        has_prev=offset > 0,
    )


def empty_questionable_person_response(
    limit: int,
    offset: int,
) -> PaginatedCleanupQuestionablePeopleResponse:
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupQuestionablePeopleResponse(
        canonicals=[],
        total=0,
        page=page,
        per_page=limit,
        has_next=False,
        has_prev=offset > 0,
    )


def empty_location_mismatch_response(
    limit: int,
    offset: int,
) -> PaginatedCleanupLocationMismatchResponse:
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupLocationMismatchResponse(
        canonicals=[],
        total=0,
        page=page,
        per_page=limit,
        has_next=False,
        has_prev=offset > 0,
    )
