"""Stylebook cleanup checks — surface data-quality issues for human review."""

from __future__ import annotations

from typing import Any

from backfield_db import (
    StylebookCleanupCheckRun,
    StylebookLocationCanonical,
    StylebookOrganizationCanonical,
    StylebookPersonCanonical,
)
from backfield_entities.cleanup.check_reads import (
    review_fields_by_item_key,
)
from backfield_entities.quality.check_runs import (
    cleanup_scope_hash,
    get_latest_cleanup_check_run,
    get_latest_succeeded_cleanup_check_run,
    query_cached_check_results,
)
from backfield_entities.quality.checks import (
    STYLEBOOK_CLEANUP_CHECKS,
    cleanup_check_by_id,
)
from backfield_entities.quality.finders.duplicate_locations import (
    cluster_display_label as location_cluster_display_label,
)
from backfield_entities.quality.finders.duplicate_organizations import (
    organization_cluster_display_label,
)
from backfield_entities.quality.finders.duplicate_people import (
    person_cluster_display_label,
)
from backfield_entities.quality.types import (
    CleanupLocationGeographyIssueRow,
)
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session

from stylebook_api.cleanup.check_runs import (
    check_out_from_run,
    cleanup_run_scope,
    latest_succeeded_run_for_scope,
    mismatch_items_from_cached_rows,
)
from stylebook_api.cleanup.responses import (
    canonical_issue_responses_with_counts,
    canonical_responses_with_counts,
    empty_cluster_response,
    empty_location_issues_response,
    empty_location_mismatch_response,
    empty_organization_mismatch_response,
    empty_person_mismatch_response,
    empty_questionable_organization_response,
    empty_questionable_person_response,
    location_mismatch_responses_with_counts,
    organization_mismatch_responses_with_counts,
    organization_responses_with_counts,
    paginated_cluster_page,
    person_mismatch_responses_with_counts,
    person_responses_with_counts,
    questionable_organization_responses_with_counts,
    questionable_person_responses_with_counts,
)
from stylebook_api.cleanup.schemas import (
    CleanupCheckOut,
    CleanupChecksResponse,
    DuplicateLocationClusterOut,
    DuplicateOrganizationClusterOut,
    DuplicatePersonClusterOut,
    PaginatedCleanupLocationMismatchResponse,
    PaginatedCleanupLocationsResponse,
    PaginatedCleanupOrganizationMismatchResponse,
    PaginatedCleanupPersonMismatchResponse,
    PaginatedCleanupQuestionableOrganizationsResponse,
    PaginatedCleanupQuestionablePeopleResponse,
    PaginatedDuplicateClustersResponse,
)
from stylebook_api.deps import get_auth, get_session
from stylebook_api.stylebook_scope import (
    optional_project_filter_to_ids,
    require_stylebook_by_slug_in_auth_org,
)

router = APIRouter(prefix="/v1/stylebooks", tags=["stylebook-cleanup"])

@router.get("/{stylebook_slug}/cleanup/checks", response_model=CleanupChecksResponse)
def list_cleanup_checks(
    stylebook_slug: str,
    check_id: str | None = Query(
        None,
        description="When set, return only this cleanup check.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> CleanupChecksResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    checks_to_list = STYLEBOOK_CLEANUP_CHECKS
    if check_id is not None:
        selected = cleanup_check_by_id(check_id.strip())
        if selected is None:
            raise HTTPException(status_code=404, detail=f"Unknown cleanup check: {check_id}")
        checks_to_list = (selected,)
    checks_out: list[CleanupCheckOut] = []
    total_open = 0
    for check in checks_to_list:
        scope = cleanup_run_scope(
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            check_id=check.id,
        )
        scope_hash = cleanup_scope_hash(scope)
        latest_run = get_latest_cleanup_check_run(
            session,
            stylebook_id=stylebook_id,
            check_id=check.id,
            scope_hash=scope_hash,
        )
        latest_succeeded: StylebookCleanupCheckRun | None = None
        if latest_run is not None and latest_run.status in ("queued", "running"):
            latest_succeeded = get_latest_succeeded_cleanup_check_run(
                session,
                stylebook_id=stylebook_id,
                check_id=check.id,
                scope_hash=scope_hash,
            )
        check_out = check_out_from_run(
            session,
            check=check,
            latest_run=latest_run,
            latest_succeeded=latest_succeeded,
        )
        total_open += check_out.count
        checks_out.append(check_out)
    return CleanupChecksResponse(checks=checks_out, total_open=total_open)








@router.get(
    "/{stylebook_slug}/cleanup/checks/duplicate-locations",
    response_model=PaginatedDuplicateClustersResponse,
)
def list_duplicate_location_clusters(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    q: str | None = Query(
        None,
        description="Optional label filter; returns clusters where any member label matches.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedDuplicateClustersResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "duplicate-locations"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_cluster_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
        query=q,
    )
    all_ids = sorted({cid for row in cached_rows for cid in (row.canonical_ids_json or [])})
    rows_by_id = {
        cid: row
        for cid in all_ids
        if (row := session.get(StylebookLocationCanonical, cid)) is not None
    }
    clusters_out: list[DuplicateLocationClusterOut] = []
    for row in cached_rows:
        member_ids = [cid for cid in (row.canonical_ids_json or []) if cid in rows_by_id]
        if len(member_ids) < 2:
            continue
        canonicals = canonical_responses_with_counts(
            session,
            project_ids=project_ids,
            rows_by_id=rows_by_id,
            canonical_ids=member_ids,
        )
        cluster_label = row.label or location_cluster_display_label(
            [canonical.label for canonical in canonicals]
        )
        clusters_out.append(
            DuplicateLocationClusterOut(
                cluster_id=row.item_key,
                label=cluster_label,
                canonicals=canonicals,
            )
        )
    page = paginated_cluster_page(limit, offset)
    return PaginatedDuplicateClustersResponse(
        reviews=review_fields_by_item_key(
            session, check_id="duplicate-locations", run=run, rows=cached_rows
        ),
        clusters=clusters_out,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(clusters_out) < total,
        has_prev=offset > 0,
    )


@router.get(
    "/{stylebook_slug}/cleanup/checks/duplicate-people",
    response_model=PaginatedDuplicateClustersResponse,
)
def list_duplicate_person_clusters(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    q: str | None = Query(
        None,
        description="Optional label filter; returns clusters where any member label matches.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedDuplicateClustersResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "duplicate-people"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_cluster_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
        query=q,
    )
    all_ids = sorted({cid for row in cached_rows for cid in (row.canonical_ids_json or [])})
    rows_by_id = {
        cid: row
        for cid in all_ids
        if (row := session.get(StylebookPersonCanonical, cid)) is not None
    }
    clusters_out: list[DuplicatePersonClusterOut] = []
    for row in cached_rows:
        member_ids = [cid for cid in (row.canonical_ids_json or []) if cid in rows_by_id]
        if len(member_ids) < 2:
            continue
        canonicals = person_responses_with_counts(
            session,
            project_ids=project_ids,
            rows_by_id=rows_by_id,
            canonical_ids=member_ids,
        )
        cluster_label = row.label or person_cluster_display_label(
            [canonical.label for canonical in canonicals]
        )
        clusters_out.append(
            DuplicatePersonClusterOut(
                cluster_id=row.item_key,
                label=cluster_label,
                canonicals=canonicals,
            )
        )
    page = paginated_cluster_page(limit, offset)
    return PaginatedDuplicateClustersResponse(
        reviews=review_fields_by_item_key(
            session, check_id="duplicate-people", run=run, rows=cached_rows
        ),
        clusters=clusters_out,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(clusters_out) < total,
        has_prev=offset > 0,
    )


@router.get(
    "/{stylebook_slug}/cleanup/checks/duplicate-organizations",
    response_model=PaginatedDuplicateClustersResponse,
)
def list_duplicate_organization_clusters(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    q: str | None = Query(
        None,
        description="Optional label filter; returns clusters where any member label matches.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedDuplicateClustersResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "duplicate-organizations"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_cluster_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
        query=q,
    )
    all_ids = sorted({cid for row in cached_rows for cid in (row.canonical_ids_json or [])})
    rows_by_id = {
        cid: row
        for cid in all_ids
        if (row := session.get(StylebookOrganizationCanonical, cid)) is not None
    }
    clusters_out: list[DuplicateOrganizationClusterOut] = []
    for row in cached_rows:
        member_ids = [cid for cid in (row.canonical_ids_json or []) if cid in rows_by_id]
        if len(member_ids) < 2:
            continue
        canonicals = organization_responses_with_counts(
            session,
            project_ids=project_ids,
            rows_by_id=rows_by_id,
            canonical_ids=member_ids,
        )
        cluster_label = row.label or organization_cluster_display_label(
            [canonical.label for canonical in canonicals]
        )
        clusters_out.append(
            DuplicateOrganizationClusterOut(
                cluster_id=row.item_key,
                label=cluster_label,
                canonicals=canonicals,
            )
        )
    page = paginated_cluster_page(limit, offset)
    return PaginatedDuplicateClustersResponse(
        reviews=review_fields_by_item_key(
            session, check_id="duplicate-organizations", run=run, rows=cached_rows
        ),
        clusters=clusters_out,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(clusters_out) < total,
        has_prev=offset > 0,
    )


@router.get(
    "/{stylebook_slug}/cleanup/checks/missing-geometry-locations",
    response_model=PaginatedCleanupLocationsResponse,
)
def list_missing_geometry_location_check(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedCleanupLocationsResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "missing-geometry-locations"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_location_issues_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
    )
    items: list[CleanupLocationGeographyIssueRow] = []
    for row in cached_rows:
        payload = row.payload_json if isinstance(row.payload_json, dict) else {}
        canonical_ids = row.canonical_ids_json or []
        if not canonical_ids:
            continue
        canonical_id = str(canonical_ids[0])
        canon = session.get(StylebookLocationCanonical, canonical_id)
        if canon is None:
            continue
        issue = payload.get("geography_issue", "missing_geometry")
        if issue not in ("missing_geometry", "distant_linked_places"):
            issue = "missing_geometry"
        items.append(
            CleanupLocationGeographyIssueRow(
                id=canonical_id,
                slug=str(canon.slug),
                label=str(row.label or canon.label),
                location_type=canon.location_type,
                status=str(canon.status),
                issue=issue,  # type: ignore[arg-type]
                distant_linked_count=int(payload.get("distant_linked_count", 0)),
            )
        )
    cids = [item.id for item in items]
    rows_by_id = {
        cid: row
        for cid in cids
        if (row := session.get(StylebookLocationCanonical, cid)) is not None
    }
    canonicals = canonical_issue_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        items=items,
    )
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupLocationsResponse(
        reviews=review_fields_by_item_key(
            session, check_id="missing-geometry-locations", run=run, rows=cached_rows
        ),
        canonicals=canonicals,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(canonicals) < total,
        has_prev=offset > 0,
    )


@router.get(
    "/{stylebook_slug}/cleanup/checks/mismatched-people",
    response_model=PaginatedCleanupPersonMismatchResponse,
)
def list_mismatched_people_check(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedCleanupPersonMismatchResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "mismatched-people"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_person_mismatch_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
    )
    items = mismatch_items_from_cached_rows(
        session,
        cached_rows=cached_rows,
        entity_type="person",
    )
    cids = [item.id for item in items]
    rows_by_id = {
        cid: row
        for cid in cids
        if (row := session.get(StylebookPersonCanonical, cid)) is not None
    }
    canonicals = person_mismatch_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        items=items,
    )
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupPersonMismatchResponse(
        reviews=review_fields_by_item_key(
            session, check_id="mismatched-people", run=run, rows=cached_rows
        ),
        canonicals=canonicals,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(canonicals) < total,
        has_prev=offset > 0,
    )


@router.get(
    "/{stylebook_slug}/cleanup/checks/mismatched-organizations",
    response_model=PaginatedCleanupOrganizationMismatchResponse,
)
def list_mismatched_organizations_check(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedCleanupOrganizationMismatchResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "mismatched-organizations"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_organization_mismatch_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
    )
    items = mismatch_items_from_cached_rows(
        session,
        cached_rows=cached_rows,
        entity_type="organization",
    )
    cids = [item.id for item in items]
    rows_by_id = {
        cid: row
        for cid in cids
        if (row := session.get(StylebookOrganizationCanonical, cid)) is not None
    }
    canonicals = organization_mismatch_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        items=items,
    )
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupOrganizationMismatchResponse(
        reviews=review_fields_by_item_key(
            session, check_id="mismatched-organizations", run=run, rows=cached_rows
        ),
        canonicals=canonicals,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(canonicals) < total,
        has_prev=offset > 0,
    )


@router.get(
    "/{stylebook_slug}/cleanup/checks/questionable-person-canonicals",
    response_model=PaginatedCleanupQuestionablePeopleResponse,
)
def list_questionable_person_canonicals_check(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    q: str | None = Query(
        None,
        description="Optional label filter for questionable person canonicals.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedCleanupQuestionablePeopleResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "questionable-person-canonicals"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_questionable_person_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
        query=q,
    )
    cids = sorted(
        {
            str(cid)
            for row in cached_rows
            for cid in (row.canonical_ids_json or [])
        }
    )
    rows_by_id = {
        cid: row
        for cid in cids
        if (row := session.get(StylebookPersonCanonical, cid)) is not None
    }
    canonicals = questionable_person_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        cached_rows=cached_rows,
    )
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupQuestionablePeopleResponse(
        reviews=review_fields_by_item_key(
            session, check_id="questionable-person-canonicals", run=run, rows=cached_rows
        ),
        canonicals=canonicals,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(canonicals) < total,
        has_prev=offset > 0,
    )


@router.get(
    "/{stylebook_slug}/cleanup/checks/questionable-organization-canonicals",
    response_model=PaginatedCleanupQuestionableOrganizationsResponse,
)
def list_questionable_organization_canonicals_check(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    q: str | None = Query(
        None,
        description="Optional label filter for questionable organization canonicals.",
    ),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedCleanupQuestionableOrganizationsResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "questionable-organization-canonicals"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_questionable_organization_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
        query=q,
    )
    cids = sorted(
        {
            str(cid)
            for row in cached_rows
            for cid in (row.canonical_ids_json or [])
        }
    )
    rows_by_id = {
        cid: row
        for cid in cids
        if (row := session.get(StylebookOrganizationCanonical, cid)) is not None
    }
    canonicals = questionable_organization_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        cached_rows=cached_rows,
    )
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupQuestionableOrganizationsResponse(
        reviews=review_fields_by_item_key(
            session, check_id="questionable-organization-canonicals", run=run, rows=cached_rows
        ),
        canonicals=canonicals,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(canonicals) < total,
        has_prev=offset > 0,
    )


@router.get(
    "/{stylebook_slug}/cleanup/checks/mismatched-locations",
    response_model=PaginatedCleanupLocationMismatchResponse,
)
def list_mismatched_locations_check(
    stylebook_slug: str,
    project: str | None = Query(
        None,
        description="Optional project slug to scope linked/mention counts.",
    ),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> PaginatedCleanupLocationMismatchResponse:
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=project,
        organization_id=int(sb.organization_id),
    )
    stylebook_id = int(sb.id)
    organization_id = int(sb.organization_id)
    check_id = "mismatched-locations"
    scope = cleanup_run_scope(
        stylebook_id=stylebook_id,
        organization_id=organization_id,
        check_id=check_id,
    )
    run = latest_succeeded_run_for_scope(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope=scope,
    )
    if run is None:
        return empty_location_mismatch_response(limit, offset)
    cached_rows, total = query_cached_check_results(
        session,
        run_id=str(run.id),
        stylebook_id=stylebook_id,
        check_id=check_id,
        limit=limit,
        offset=offset,
    )
    items = mismatch_items_from_cached_rows(
        session,
        cached_rows=cached_rows,
        entity_type="location",
    )
    cids = [item.id for item in items]
    rows_by_id = {
        cid: row
        for cid in cids
        if (row := session.get(StylebookLocationCanonical, cid)) is not None
    }
    canonicals = location_mismatch_responses_with_counts(
        session,
        project_ids=project_ids,
        rows_by_id=rows_by_id,
        items=items,
    )
    page = offset // limit + 1 if limit else 1
    return PaginatedCleanupLocationMismatchResponse(
        reviews=review_fields_by_item_key(
            session, check_id="mismatched-locations", run=run, rows=cached_rows
        ),
        canonicals=canonicals,
        total=total,
        page=page,
        per_page=limit,
        has_next=offset + len(canonicals) < total,
        has_prev=offset > 0,
    )


