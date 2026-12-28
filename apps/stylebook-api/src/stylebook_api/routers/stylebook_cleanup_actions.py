"""Stylebook cleanup actions: merge, delete empty canonicals, and dismiss issues."""

from __future__ import annotations

from typing import Any

from backfield_db import (
    StylebookLocationCanonical,
    StylebookOrganizationCanonical,
    StylebookPersonCanonical,
)
from backfield_entities.activity import (
    EVENT_CLEANUP_DELETE,
    EVENT_CLEANUP_KEEP,
    EVENT_CLEANUP_KEEP_SEPARATE,
    log_stylebook_activity_safe,
)
from backfield_entities.cleanup.apply_merge import MergeActivity, MergeRequest, apply_merge
from backfield_entities.connections.lifecycle import close_open_connections_for_canonical
from backfield_entities.entities.location.linked_locks import lock_places_linked_to_canonicals
from backfield_entities.entities.location.merge import (
    canonical_has_linked_evidence as location_has_linked_evidence,
)
from backfield_entities.entities.organization.merge import (
    canonical_has_linked_evidence as organization_has_linked_evidence,
)
from backfield_entities.entities.person.merge import (
    canonical_has_linked_evidence as person_has_linked_evidence,
)
from backfield_entities.geo.boundary_lock import hold_boundary_shapes
from backfield_entities.quality.checks import (
    cleanup_check_by_id,
)
from backfield_entities.quality.dismissals import (
    dismiss_canonical_issue,
    dismiss_cluster_members,
)
from backfield_events import record_canonical_deleted
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from stylebook_api.cleanup.responses import canonical_label_for_entity
from stylebook_api.cleanup.schemas import (
    CleanupDismissalResponse,
    CreateCleanupDismissalBody,
    DeleteCleanupCanonicalResponse,
    MergeCleanupCanonicalBody,
    MergeCleanupCanonicalResponse,
)
from stylebook_api.deps import get_auth, get_session
from stylebook_api.helpers.canonical_evidence_counts import (
    mention_counts_by_location_canonical,
    mention_counts_by_organization_canonical,
    mention_counts_by_person_canonical,
)
from stylebook_api.semantic_reindex import enqueue_semantic_reindex_for_entity
from stylebook_api.stylebook_permissions import require_stylebook_edit_access
from stylebook_api.stylebook_scope import (
    optional_project_filter_to_ids,
    require_stylebook_by_slug_in_auth_org,
)

router = APIRouter(prefix="/v1/stylebooks", tags=["stylebook-cleanup"])


def _created_by_user_id(auth: dict[str, Any]) -> int | None:
    if auth.get("type") != "session" or auth.get("user") is None:
        return None
    return int(auth["user"].id)  # type: ignore[union-attr]


@router.post(
    "/{stylebook_slug}/cleanup/canonical-locations/{source_canonical_id}/merge-into",
    response_model=MergeCleanupCanonicalResponse,
)
def merge_cleanup_canonical_location(
    stylebook_slug: str,
    source_canonical_id: str,
    body: MergeCleanupCanonicalBody,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> MergeCleanupCanonicalResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    try:
        result = apply_merge(
            session,
            MergeRequest(
                entity_type="location",
                stylebook_id=int(sb.id),
                organization_id=int(sb.organization_id),
                source_canonical_id=source_canonical_id,
                target_canonical_id=body.target_canonical_id,
            ),
            reindex=enqueue_semantic_reindex_for_entity,
            activity=MergeActivity(
                actor_type="user",
                actor_user_id=_created_by_user_id(auth),
                payload={"check_id": "duplicate-locations"},
            ),
        )
    except ValueError as exc:
        msg = str(exc)
        if "not in this stylebook" in msg:
            raise HTTPException(status_code=404, detail=msg) from exc
        raise HTTPException(status_code=400, detail=msg) from exc

    session.commit()
    return MergeCleanupCanonicalResponse(
        source_id=result.source_id,
        target_id=result.target_id,
        relinked_substrate_count=result.relinked_substrate_count,
        source_deleted=result.source_deleted,
    )


@router.delete(
    "/{stylebook_slug}/cleanup/canonical-locations/{canonical_id}",
    response_model=DeleteCleanupCanonicalResponse,
)
def delete_empty_cleanup_canonical_location(
    stylebook_slug: str,
    canonical_id: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> DeleteCleanupCanonicalResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookLocationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical location not found")
    # Lock order: the stored outlines, the linked saved places, and then the record.
    hold_boundary_shapes(session)
    lock_places_linked_to_canonicals(session, [canonical_id])

    org_id = int(sb.organization_id)
    if location_has_linked_evidence(
        session,
        organization_id=org_id,
        canonical_id=str(canon.id),
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot delete a location that still has linked places. "
                "Merge it into another record first."
            ),
        )

    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=None,
        organization_id=org_id,
    )
    mention_count = mention_counts_by_location_canonical(
        session,
        project_ids=project_ids,
        canonical_ids=[str(canon.id)],
    ).get(str(canon.id), 0)
    if mention_count > 0:
        raise HTTPException(
            status_code=409,
            detail="Cannot delete a location that still has mentions.",
        )

    deleted_id = str(canon.id)
    log_stylebook_activity_safe(
        session,
        stylebook_id=int(sb.id),
        actor_type="user",
        actor_user_id=_created_by_user_id(auth),
        source="cleanup_check",
        event_type=EVENT_CLEANUP_DELETE,
        entity_type="location",
        entity_id=deleted_id,
        entity_label=str(canon.label),
        payload_json={"check_id": "questionable-location-canonicals"},
    )
    record_canonical_deleted(
        session,
        stylebook_id=int(sb.id),
        entity_type="location",
        canonical_id=deleted_id,
        label=str(canon.label),
    )
    close_open_connections_for_canonical(
        session,
        entity_type="location",
        canonical_id=deleted_id,
    )
    session.delete(canon)
    session.commit()
    return DeleteCleanupCanonicalResponse(id=deleted_id, message="deleted")


@router.post(
    "/{stylebook_slug}/cleanup/canonical-people/{source_canonical_id}/merge-into",
    response_model=MergeCleanupCanonicalResponse,
)
def merge_cleanup_canonical_person(
    stylebook_slug: str,
    source_canonical_id: str,
    body: MergeCleanupCanonicalBody,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> MergeCleanupCanonicalResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    try:
        result = apply_merge(
            session,
            MergeRequest(
                entity_type="person",
                stylebook_id=int(sb.id),
                organization_id=int(sb.organization_id),
                source_canonical_id=source_canonical_id,
                target_canonical_id=body.target_canonical_id,
            ),
            reindex=enqueue_semantic_reindex_for_entity,
            activity=MergeActivity(
                actor_type="user",
                actor_user_id=_created_by_user_id(auth),
                payload={"check_id": "duplicate-people"},
            ),
        )
    except ValueError as exc:
        msg = str(exc)
        if "not in this stylebook" in msg:
            raise HTTPException(status_code=404, detail=msg) from exc
        raise HTTPException(status_code=400, detail=msg) from exc

    session.commit()
    return MergeCleanupCanonicalResponse(
        source_id=result.source_id,
        target_id=result.target_id,
        relinked_substrate_count=result.relinked_substrate_count,
        source_deleted=result.source_deleted,
    )


@router.delete(
    "/{stylebook_slug}/cleanup/canonical-people/{canonical_id}",
    response_model=DeleteCleanupCanonicalResponse,
)
def delete_empty_cleanup_canonical_person(
    stylebook_slug: str,
    canonical_id: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> DeleteCleanupCanonicalResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookPersonCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical person not found")

    org_id = int(sb.organization_id)
    if person_has_linked_evidence(
        session,
        organization_id=org_id,
        canonical_id=str(canon.id),
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot delete a person that still has linked story people. "
                "Merge into another record first."
            ),
        )

    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=None,
        organization_id=org_id,
    )
    mention_count = mention_counts_by_person_canonical(
        session,
        project_ids=project_ids,
        canonical_ids=[str(canon.id)],
    ).get(str(canon.id), 0)
    if mention_count > 0:
        raise HTTPException(
            status_code=409,
            detail="Cannot delete a person that still has mentions.",
        )

    deleted_id = str(canon.id)
    log_stylebook_activity_safe(
        session,
        stylebook_id=int(sb.id),
        actor_type="user",
        actor_user_id=_created_by_user_id(auth),
        source="cleanup_check",
        event_type=EVENT_CLEANUP_DELETE,
        entity_type="person",
        entity_id=deleted_id,
        entity_label=str(canon.label),
        payload_json={"check_id": "questionable-person-canonicals"},
    )
    record_canonical_deleted(
        session,
        stylebook_id=int(sb.id),
        entity_type="person",
        canonical_id=deleted_id,
        label=str(canon.label),
    )
    close_open_connections_for_canonical(
        session,
        entity_type="person",
        canonical_id=deleted_id,
    )
    session.delete(canon)
    session.commit()
    return DeleteCleanupCanonicalResponse(id=deleted_id, message="deleted")


@router.post(
    "/{stylebook_slug}/cleanup/canonical-organizations/{source_canonical_id}/merge-into",
    response_model=MergeCleanupCanonicalResponse,
)
def merge_cleanup_canonical_organization(
    stylebook_slug: str,
    source_canonical_id: str,
    body: MergeCleanupCanonicalBody,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> MergeCleanupCanonicalResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    try:
        result = apply_merge(
            session,
            MergeRequest(
                entity_type="organization",
                stylebook_id=int(sb.id),
                organization_id=int(sb.organization_id),
                source_canonical_id=source_canonical_id,
                target_canonical_id=body.target_canonical_id,
            ),
            reindex=enqueue_semantic_reindex_for_entity,
            activity=MergeActivity(
                actor_type="user",
                actor_user_id=_created_by_user_id(auth),
                payload={"check_id": "duplicate-organizations"},
            ),
        )
    except ValueError as exc:
        msg = str(exc)
        if "not in this stylebook" in msg:
            raise HTTPException(status_code=404, detail=msg) from exc
        raise HTTPException(status_code=400, detail=msg) from exc

    session.commit()
    return MergeCleanupCanonicalResponse(
        source_id=result.source_id,
        target_id=result.target_id,
        relinked_substrate_count=result.relinked_substrate_count,
        source_deleted=result.source_deleted,
    )


@router.delete(
    "/{stylebook_slug}/cleanup/canonical-organizations/{canonical_id}",
    response_model=DeleteCleanupCanonicalResponse,
)
def delete_empty_cleanup_canonical_organization(
    stylebook_slug: str,
    canonical_id: str,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> DeleteCleanupCanonicalResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    canon = session.get(StylebookOrganizationCanonical, canonical_id)
    if canon is None or int(canon.stylebook_id) != int(sb.id):
        raise HTTPException(status_code=404, detail="Canonical organization not found")

    org_id = int(sb.organization_id)
    if organization_has_linked_evidence(
        session,
        organization_id=org_id,
        canonical_id=str(canon.id),
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot delete an organization that still has linked story records. "
                "Merge into another record first."
            ),
        )

    project_ids = optional_project_filter_to_ids(
        session,
        auth=auth,
        project_slug=None,
        organization_id=org_id,
    )
    mention_count = mention_counts_by_organization_canonical(
        session,
        project_ids=project_ids,
        canonical_ids=[str(canon.id)],
    ).get(str(canon.id), 0)
    if mention_count > 0:
        raise HTTPException(
            status_code=409,
            detail="Cannot delete an organization that still has mentions.",
        )

    deleted_id = str(canon.id)
    log_stylebook_activity_safe(
        session,
        stylebook_id=int(sb.id),
        actor_type="user",
        actor_user_id=_created_by_user_id(auth),
        source="cleanup_check",
        event_type=EVENT_CLEANUP_DELETE,
        entity_type="organization",
        entity_id=deleted_id,
        entity_label=str(canon.label),
        payload_json={"check_id": "questionable-organization-canonicals"},
    )
    record_canonical_deleted(
        session,
        stylebook_id=int(sb.id),
        entity_type="organization",
        canonical_id=deleted_id,
        label=str(canon.label),
    )
    close_open_connections_for_canonical(
        session,
        entity_type="organization",
        canonical_id=deleted_id,
    )
    session.delete(canon)
    session.commit()
    return DeleteCleanupCanonicalResponse(id=deleted_id, message="deleted")


@router.post(
    "/{stylebook_slug}/cleanup/dismissals",
    response_model=CleanupDismissalResponse,
)
def create_cleanup_dismissal(
    stylebook_slug: str,
    body: CreateCleanupDismissalBody,
    session: Session = Depends(get_session),
    auth: dict[str, Any] = Depends(get_auth),
) -> CleanupDismissalResponse:
    require_stylebook_edit_access(session, auth=auth, stylebook_slug=stylebook_slug)
    sb = require_stylebook_by_slug_in_auth_org(session, auth=auth, stylebook_slug=stylebook_slug)
    if sb.id is None:
        raise HTTPException(status_code=404, detail="Stylebook not found")
    check = cleanup_check_by_id(body.check_id)
    if check is None:
        raise HTTPException(status_code=400, detail=f"Unknown cleanup check: {body.check_id}")

    stylebook_id = int(sb.id)
    user_id = _created_by_user_id(auth)
    if check.kind == "cluster":
        member_ids = sorted(
            {member_id.strip() for member_id in body.member_ids if member_id.strip()}
        )
        if len(member_ids) < 2:
            raise HTTPException(
                status_code=400,
                detail="member_ids must include at least two canonical ids for cluster checks",
            )
        inserted = dismiss_cluster_members(
            session,
            stylebook_id=stylebook_id,
            check_id=body.check_id,
            member_ids=member_ids,
            created_by_user_id=user_id,
        )
        log_stylebook_activity_safe(
            session,
            stylebook_id=stylebook_id,
            actor_type="user",
            actor_user_id=user_id,
            source="cleanup_check",
            event_type=EVENT_CLEANUP_KEEP_SEPARATE,
            entity_type="check",
            entity_id=body.check_id,
            payload_json={
                "check_id": body.check_id,
                "member_ids": member_ids,
                "dismissed_pair_count": inserted,
            },
        )
        session.commit()
        return CleanupDismissalResponse(
            check_id=body.check_id,
            dismissed_pair_count=inserted,
            message="Cluster marked as not a duplicate",
        )

    canonical_id = (body.canonical_id or "").strip()
    if not canonical_id:
        raise HTTPException(status_code=400, detail="canonical_id is required for list checks")
    dismiss_canonical_issue(
        session,
        stylebook_id=stylebook_id,
        check_id=body.check_id,
        canonical_id=canonical_id,
        created_by_user_id=user_id,
    )
    log_stylebook_activity_safe(
        session,
        stylebook_id=stylebook_id,
        actor_type="user",
        actor_user_id=user_id,
        source="cleanup_check",
        event_type=EVENT_CLEANUP_KEEP,
        entity_type="check",
        entity_id=body.check_id,
        related_entity_type=check.entity_type,
        related_entity_id=canonical_id,
        related_entity_label=canonical_label_for_entity(
            session,
            stylebook_id=stylebook_id,
            entity_type=check.entity_type,
            canonical_id=canonical_id,
        ),
        payload_json={"check_id": body.check_id, "canonical_id": canonical_id},
    )
    session.commit()
    return CleanupDismissalResponse(
        check_id=body.check_id,
        dismissed_canonical_id=canonical_id,
        message="Issue marked as reviewed",
    )
