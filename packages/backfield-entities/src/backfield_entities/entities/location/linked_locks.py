"""Lock the saved places linked to a canonical before the canonical is deleted or merged away.

Deleting a canonical sets the link on every saved place that points at it to NULL
(``ON DELETE SET NULL``). The database takes each place's row lock at that point, after it has
locked the canonical. The worker takes a place's lock first and the canonical's second. Locking
the linked places here first, with the same ``FOR NO KEY UPDATE`` statement the worker uses,
keeps both paths in the same order.
"""

from __future__ import annotations

from collections.abc import Iterable

from backfield_db import StylebookLocationCanonical, SubstrateLocation
from sqlalchemy import text
from sqlmodel import Session, col, select

from backfield_entities.geo.boundary_lock import (
    RowGoneError,
    hold_boundary_shapes,
    lock_shapes,
)


def lock_places_linked_to_canonicals(session: Session, canonical_ids: Iterable[str]) -> list[int]:
    """Lock every saved place linked to these canonicals, in ascending id order. Returns the ids."""
    ids = sorted({str(canonical_id) for canonical_id in canonical_ids})
    if not ids:
        return []
    rows = session.exec(
        select(col(SubstrateLocation.id))
        .where(col(SubstrateLocation.stylebook_location_canonical_id).in_(ids))
        .order_by(col(SubstrateLocation.id))
        .with_for_update(key_share=True)
    ).all()
    return [int(row) for row in rows if row is not None]


_MERGE_LOCK = 0x626D7267  # "bmrg"


def lock_for_merge(
    session: Session, *, source: StylebookLocationCanonical, target: StylebookLocationCanonical
) -> None:
    """Lock and read again what a merge of ``source`` into ``target`` reads and writes.

    The order is the stored outlines, the two records against another merge, the places of the
    source, and then the row of the target. Only merges take the lock on the two records. Without
    it, a merge of A into B and one of B into A each wait for the other at the delete.

    The row of the source is read again and not locked. The merge locks its places once more
    before it deletes the source, and another writer can then hold a place while it waits for the
    source.

    Raises ``ValueError`` when one of the records is gone.
    """
    hold_boundary_shapes(session)
    if session.get_bind().dialect.name == "postgresql":
        for record_id in sorted((str(source.id), str(target.id))):
            session.execute(
                text("SELECT pg_advisory_xact_lock(:kind, hashtext(:id))"),
                {"kind": _MERGE_LOCK, "id": record_id},
            )
    lock_places_linked_to_canonicals(session, [str(source.id)])
    try:
        lock_shapes(session, records=[target])
    except RowGoneError as exc:
        raise ValueError("target canonical not in this stylebook") from exc
    session.flush()
    fresh = session.exec(
        select(StylebookLocationCanonical)
        .where(col(StylebookLocationCanonical.id) == source.id)
        .execution_options(populate_existing=True)
    ).first()
    if fresh is None:
        raise ValueError("source canonical not in this stylebook")
