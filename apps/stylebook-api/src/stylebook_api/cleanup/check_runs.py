"""Cached cleanup check run lookup and check summaries."""

from __future__ import annotations

from typing import Any, Literal

from backfield_db import (
    StylebookCleanupCheckRun,
    StylebookLocationCanonical,
    StylebookOrganizationCanonical,
    StylebookPersonCanonical,
)
from backfield_entities.cleanup.check_reads import (
    build_run_scope,
    check_queue_counts,
)
from backfield_entities.quality.check_runs import (
    CleanupRunScope,
    cleanup_scope_hash,
    get_latest_succeeded_cleanup_check_run,
)
from backfield_entities.quality.checks import (
    CleanupCheckDef,
)
from backfield_entities.quality.types import (
    CleanupNameMismatchIssueRow,
)
from backfield_entities.review.recommendation import QueueCounts
from sqlmodel import Session

from stylebook_api.cleanup.schemas import CleanupCheckOut


def cleanup_run_scope(
    *,
    stylebook_id: int,
    organization_id: int,
    check_id: str,
) -> CleanupRunScope:
    """Checks always run over the whole Stylebook; a project only narrows counts on read."""
    return build_run_scope(
        check_id=check_id, stylebook_id=stylebook_id, organization_id=organization_id
    )


def check_out_from_run(
    session: Session,
    *,
    check: CleanupCheckDef,
    latest_run: StylebookCleanupCheckRun | None,
    latest_succeeded: StylebookCleanupCheckRun | None = None,
) -> CleanupCheckOut:
    """Build a hub row from the latest run.

    When the latest run is still queued/running, preserve the last succeeded
    completion timestamp and open-item count so the hub does not flash
    "Not run yet" while a new pass is in flight.
    """
    if latest_run is None:
        return CleanupCheckOut(
            id=check.id,
            title=check.title,
            description=check.description,
            entity_type=check.entity_type,
            kind=check.kind,
            status="never_run",
        )
    counts = QueueCounts()
    completed_at = latest_run.completed_at
    if latest_run.status == "succeeded":
        counts = check_queue_counts(session, check, run=latest_run, project_id=None)
    elif latest_run.status in ("queued", "running") and latest_succeeded is not None:
        counts = check_queue_counts(session, check, run=latest_succeeded, project_id=None)
        completed_at = latest_succeeded.completed_at
    return CleanupCheckOut(
        id=check.id,
        title=check.title,
        description=check.description,
        entity_type=check.entity_type,
        kind=check.kind,
        count=counts.open,
        changed_count=counts.changed,
        tiers=counts.tiers,
        status=str(latest_run.status),
        run_id=str(latest_run.id),
        started_at=latest_run.started_at,
        completed_at=completed_at,
        ran_at=completed_at,
        error_message=latest_run.error_message,
    )


def latest_succeeded_run_for_scope(
    session: Session,
    *,
    stylebook_id: int,
    check_id: str,
    scope: CleanupRunScope,
) -> StylebookCleanupCheckRun | None:
    scope_hash = cleanup_scope_hash(scope)
    return get_latest_succeeded_cleanup_check_run(
        session,
        stylebook_id=stylebook_id,
        check_id=check_id,
        scope_hash=scope_hash,
    )


def mismatch_items_from_cached_rows(
    session: Session,
    *,
    cached_rows: list[Any],
    entity_type: Literal["person", "organization", "location"],
) -> list[CleanupNameMismatchIssueRow]:
    items: list[CleanupNameMismatchIssueRow] = []
    for row in cached_rows:
        payload = row.payload_json if isinstance(row.payload_json, dict) else {}
        canonical_ids = row.canonical_ids_json or []
        if not canonical_ids:
            continue
        canonical_id = str(canonical_ids[0])
        if entity_type == "person":
            canon = session.get(StylebookPersonCanonical, canonical_id)
        elif entity_type == "organization":
            canon = session.get(StylebookOrganizationCanonical, canonical_id)
        else:
            canon = session.get(StylebookLocationCanonical, canonical_id)
        if canon is None:
            continue
        examples_raw = payload.get("mismatched_examples", [])
        if isinstance(examples_raw, list):
            examples = [str(example) for example in examples_raw]
        else:
            examples = []
        items.append(
            CleanupNameMismatchIssueRow(
                id=canonical_id,
                slug=str(canon.slug),
                label=str(row.label or canon.label),
                entity_type=entity_type,
                status=str(canon.status),
                mismatched_linked_count=int(payload.get("mismatched_linked_count", 0)),
                mismatched_examples=examples,
                location_type=getattr(canon, "location_type", None),
            )
        )
    return items
