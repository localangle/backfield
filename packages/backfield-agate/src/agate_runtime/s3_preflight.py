"""Run-create preflight for S3Input: refuse to create a run that would have nothing to process.

The worker's S3 intake skips objects that already succeeded, objects another run is processing
under a live lease, and objects that are not usable documents. If every object is skipped, the run
would finish with zero items. This check applies the same rules up front so the API can reject the
request before any run row exists.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from backfield_db import AgateS3IngestionLedger
from sqlmodel import Session

from agate_runtime.s3_batch import (
    S3ObjectListing,
    empty_s3_prefix_message,
    list_json_objects_under_prefix,
    logical_item_id,
    parse_s3_text_json_document,
    sha256_hex,
)
from agate_runtime.s3_ledger_lookup import (
    LEDGER_STATUS_SUCCEEDED,
    find_row_for_fingerprint,
    has_live_processing_lease,
    unchanged_object_keys,
)

# Listings checked against the ledger per query.
_LEDGER_LOOKUP_CHUNK_SIZE = 200
# Objects read from S3 while looking for one usable document. If none of this many new objects
# is usable, the run is allowed: the worker is the authority when the answer is not clear yet.
_MAX_OBJECTS_READ = 10


@dataclass
class _ScanTally:
    already_processed: int = 0
    in_progress: int = 0
    unusable: int = 0


def already_processed_s3_prefix_message(*, bucket: str, prefix: str, count: int) -> str:
    return (
        f"No new JSON files to process under s3://{bucket}/{prefix or ''}: "
        f"all {count} were already processed."
    )


def already_processed_or_in_progress_s3_prefix_message(
    *, bucket: str, prefix: str, count: int
) -> str:
    return (
        f"No new JSON files to process under s3://{bucket}/{prefix or ''}: "
        f"all {count} were already processed or are being processed by another run."
    )


def no_usable_s3_files_message(*, bucket: str, prefix: str) -> str:
    return f"No new JSON files with a non-empty text field under s3://{bucket}/{prefix or ''}."


def ensure_s3_prefix_has_new_usable_file(
    session: Session,
    s3_client: Any,
    *,
    project_id: int,
    bucket: str,
    prefix: str,
    source_id: str,
    reprocess_unchanged: bool,
) -> None:
    """Raise ``ValueError`` unless the worker would add at least one item for this prefix.

    Mirrors the worker's skip rules: objects whose current revision (or content) already
    succeeded are skipped unless ``reprocess_unchanged``, objects another run is processing under
    a live lease are skipped, and objects that are not JSON documents with article text are
    skipped. Stops at the first usable object.
    """
    listings = list_json_objects_under_prefix(s3_client, bucket=bucket, prefix=prefix)
    if not listings:
        raise ValueError(empty_s3_prefix_message(bucket=bucket, prefix=prefix))

    tally = _ScanTally()
    objects_read = 0
    for listing in _new_listings(
        session,
        listings,
        project_id=project_id,
        bucket=bucket,
        source_id=source_id,
        reprocess_unchanged=reprocess_unchanged,
        tally=tally,
    ):
        if objects_read >= _MAX_OBJECTS_READ:
            return
        objects_read += 1
        raw_bytes = _read_object_bytes(s3_client, bucket=bucket, key=listing.key)
        if raw_bytes is None or not _is_usable_document(raw_bytes):
            tally.unusable += 1
            continue
        ledger_row = _ledger_row_for_content(
            session,
            project_id=project_id,
            source_id=source_id,
            bucket=bucket,
            key=listing.key,
            raw_bytes=raw_bytes,
        )
        if not reprocess_unchanged and _is_already_succeeded(ledger_row):
            tally.already_processed += 1
            continue
        if _is_held_by_another_run(ledger_row):
            tally.in_progress += 1
            continue
        return

    if tally.unusable == 0:
        raise ValueError(_nothing_new_message(bucket=bucket, prefix=prefix, tally=tally))
    raise ValueError(no_usable_s3_files_message(bucket=bucket, prefix=prefix))


def _new_listings(
    session: Session,
    listings: Sequence[S3ObjectListing],
    *,
    project_id: int,
    bucket: str,
    source_id: str,
    reprocess_unchanged: bool,
    tally: _ScanTally,
) -> Iterator[S3ObjectListing]:
    """Yield listings not already succeeded by listing metadata, counting the ones skipped."""
    for start in range(0, len(listings), _LEDGER_LOOKUP_CHUNK_SIZE):
        chunk = listings[start : start + _LEDGER_LOOKUP_CHUNK_SIZE]
        unchanged: set[str] = set()
        if not reprocess_unchanged and source_id:
            unchanged = unchanged_object_keys(
                session,
                project_id=project_id,
                source_id=source_id,
                bucket=bucket,
                listings=chunk,
            )
        tally.already_processed += len(unchanged)
        for listing in chunk:
            if listing.key not in unchanged:
                yield listing


def _read_object_bytes(s3_client: Any, *, bucket: str, key: str) -> bytes | None:
    """Object body, or None when it cannot be read."""
    try:
        body: bytes = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
        return body
    except Exception:  # noqa: BLE001 — any read failure means the worker would skip it too
        return None


def _is_usable_document(raw_bytes: bytes) -> bool:
    """True for UTF-8 JSON objects with article text, the same rule the worker applies."""
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return parse_s3_text_json_document(raw)[0] is not None


def _ledger_row_for_content(
    session: Session,
    *,
    project_id: int,
    source_id: str,
    bucket: str,
    key: str,
    raw_bytes: bytes,
) -> AgateS3IngestionLedger | None:
    """Ledger row for this exact content (it may have only been re-uploaded)."""
    if not source_id:
        return None
    return find_row_for_fingerprint(
        session,
        project_id=project_id,
        source_id=source_id,
        item_id=logical_item_id(bucket=bucket, key=key),
        content_fingerprint=sha256_hex(raw_bytes),
    )


def _is_already_succeeded(row: AgateS3IngestionLedger | None) -> bool:
    return row is not None and row.status == LEDGER_STATUS_SUCCEEDED


def _is_held_by_another_run(row: AgateS3IngestionLedger | None) -> bool:
    """True when the worker would skip this file as a claim conflict."""
    return row is not None and has_live_processing_lease(row, now=datetime.now(UTC))


def _nothing_new_message(*, bucket: str, prefix: str, tally: _ScanTally) -> str:
    if tally.in_progress == 0:
        return already_processed_s3_prefix_message(
            bucket=bucket, prefix=prefix, count=tally.already_processed
        )
    return already_processed_or_in_progress_s3_prefix_message(
        bucket=bucket, prefix=prefix, count=tally.already_processed + tally.in_progress
    )
