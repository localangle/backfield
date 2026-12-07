"""Read-only lookups against the S3 Input ingestion ledger.

Shared by the run-create preflight (API) and the worker's S3 intake so both agree on which
objects are already processed.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from backfield_db import AgateS3IngestionLedger
from sqlmodel import Session, col, select

from agate_runtime.s3_batch import (
    S3ObjectListing,
    listing_metadata_matches_succeeded,
    logical_item_id,
)

LEDGER_STATUS_SUCCEEDED = "succeeded"
LEDGER_STATUS_PROCESSING = "processing"


def has_live_processing_lease(row: AgateS3IngestionLedger, *, now: datetime) -> bool:
    """True when another run is processing this revision and its lease has not expired."""
    lease = row.lease_expires_at
    if row.status != LEDGER_STATUS_PROCESSING or lease is None:
        return False
    if lease.tzinfo is None:
        lease = lease.replace(tzinfo=UTC)  # SQLite returns naive timestamps
    return lease > now


def unchanged_object_keys(
    session: Session,
    *,
    project_id: int,
    source_id: str,
    bucket: str,
    listings: Sequence[S3ObjectListing],
) -> set[str]:
    """Keys whose current revision already succeeded (same check as one-by-one, in one query)."""
    listings_by_logical_id = {
        logical_item_id(bucket=bucket, key=listing.key): listing for listing in listings
    }
    if not listings_by_logical_id:
        return set()
    rows = session.exec(
        select(AgateS3IngestionLedger).where(
            AgateS3IngestionLedger.project_id == project_id,
            AgateS3IngestionLedger.source_id == source_id,
            col(AgateS3IngestionLedger.logical_item_id).in_(list(listings_by_logical_id)),
            AgateS3IngestionLedger.status == LEDGER_STATUS_SUCCEEDED,
        )
    ).all()
    unchanged: set[str] = set()
    for row in rows:
        listing = listings_by_logical_id.get(row.logical_item_id)
        if listing is not None and listing_metadata_matches_succeeded(
            listing=listing,
            stored_etag=row.etag,
            stored_size_bytes=row.size_bytes,
            stored_last_modified=row.last_modified,
        ):
            unchanged.add(listing.key)
    return unchanged


def find_row_for_fingerprint(
    session: Session,
    *,
    project_id: int,
    source_id: str,
    item_id: str,
    content_fingerprint: str,
) -> AgateS3IngestionLedger | None:
    return session.exec(
        select(AgateS3IngestionLedger).where(
            AgateS3IngestionLedger.project_id == project_id,
            AgateS3IngestionLedger.source_id == source_id,
            AgateS3IngestionLedger.logical_item_id == item_id,
            AgateS3IngestionLedger.content_fingerprint == content_fingerprint,
        )
    ).first()
