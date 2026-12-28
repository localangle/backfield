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
from sqlmodel import Session, col, select

from backfield_entities.geo.boundary_lock import hold_boundary_shapes, lock_shapes


def lock_places_linked_to_canonicals(session: Session, canonical_ids: Iterable[str]) -> None:
    """Lock every saved place linked to these canonicals, in ascending id order."""
    ids = sorted({str(canonical_id) for canonical_id in canonical_ids})
    if not ids:
        return
    session.exec(
        select(col(SubstrateLocation.id))
        .where(col(SubstrateLocation.stylebook_location_canonical_id).in_(ids))
        .order_by(col(SubstrateLocation.id))
        .with_for_update(key_share=True)
    ).all()


def lock_for_merge(
    session: Session, *, source: StylebookLocationCanonical, target: StylebookLocationCanonical
) -> None:
    """Lock and read again what a merge of ``source`` into ``target`` reads and writes.

    The order is the stored outlines, the places of the source, and then the target. The source is
    read again and not locked. The merge locks its places once more before it deletes the source,
    and a worker can then hold a place while it waits for the source.
    """
    hold_boundary_shapes(session)
    lock_places_linked_to_canonicals(session, [str(source.id)])
    lock_shapes(session, records=[target])
    session.flush()
    session.refresh(source)
