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


def lock_places_of_record(
    session: Session, canonical_id: str, place_ids: Iterable[int]
) -> set[int]:
    """Lock and read again those of the places that are linked to the record. Returns their ids.

    For a transaction that then locks the record too. While it waits for a place or for the
    record, it must not hold a place of another record: a merge of that record can want it, and
    hold the one that this transaction waits for. So the query asks for the link, and a place that
    another record has already is never waited for.

    The link can also change while the query waits. PostgreSQL then returns no row, but it keeps
    the lock. So each place has a savepoint of its own, which gives that lock back before the next
    wait. One query for all places would keep it.

    A merge of the record locks a place that was linked late out of the id order, so this waits
    for its turn first.
    """
    hold_boundary_shapes(session)
    take_merge_turn(session, [str(canonical_id)])
    session.flush()  # reading the rows again would drop a change that is not saved yet
    locked: set[int] = set()
    for place_id in sorted(set(place_ids)):
        savepoint = session.begin_nested()
        found = session.exec(
            select(SubstrateLocation)
            .where(
                SubstrateLocation.id == place_id,
                SubstrateLocation.stylebook_location_canonical_id == str(canonical_id),
            )
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        ).first()
        if found is None:
            savepoint.rollback()
        else:
            savepoint.commit()
            locked.add(place_id)
    return locked


def _read_again(session: Session, record: StylebookLocationCanonical) -> None:
    session.flush()  # a change that is not saved yet would be lost
    record_id = str(record.id)
    fresh = session.exec(
        select(StylebookLocationCanonical)
        .where(col(StylebookLocationCanonical.id) == record_id)
        .execution_options(populate_existing=True)
    ).first()
    if fresh is None:
        raise RowGoneError(StylebookLocationCanonical, [record_id])


def lock_for_removal(session: Session, record: StylebookLocationCanonical) -> None:
    """Hold the stored outlines, lock the places of a record, and read the record again.

    Call it before the state of the record is written down and the record is retired or deleted.
    The record is not locked, for the reason in ``lock_for_merge``. Raises ``RowGoneError``.
    """
    hold_boundary_shapes(session)
    lock_places_linked_to_canonicals(session, [str(record.id)])
    _read_again(session, record)


_MERGE_LOCK = 0x626D7267  # "bmrg"


def take_merge_turn(session: Session, record_ids: Iterable[str]) -> None:
    """Wait for each merge of these records, and keep the next one waiting. Not a lock on a row.

    A merge locks a place that was linked to its source late, after it locked its target. So a
    transaction that locks a place and then its record calls this before it locks the place.
    """
    if session.get_bind().dialect.name == "postgresql":
        for record_id in sorted(set(record_ids)):
            session.execute(
                text("SELECT pg_advisory_xact_lock(:kind, hashtext(:id))"),
                {"kind": _MERGE_LOCK, "id": record_id},
            )


def lock_for_merge(
    session: Session, *, source: StylebookLocationCanonical, target: StylebookLocationCanonical
) -> None:
    """Lock and read again what a merge of ``source`` into ``target`` reads and writes.

    The order is the stored outlines, the two records against another merge, the places of the
    source, and then the row of the target. Without the lock on the two records, a merge of A into B
    and one of B into A each wait for the other at the delete.

    The row of the source is read again and not locked. The merge locks its places once more
    before it deletes the source, and another writer can then hold a place while it waits for the
    source.

    Raises ``ValueError`` when one of the records is gone.
    """
    hold_boundary_shapes(session)
    take_merge_turn(session, (str(source.id), str(target.id)))
    lock_places_linked_to_canonicals(session, [str(source.id)])
    try:
        lock_shapes(session, records=[target])
    except RowGoneError as exc:
        raise ValueError("target canonical not in this stylebook") from exc
    try:
        _read_again(session, source)
    except RowGoneError as exc:
        raise ValueError("source canonical not in this stylebook") from exc
