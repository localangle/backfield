"""One lock between a load of boundaries and the writers of linked places.

A writer reads an outline, computes the map cell from it, and saves the cell on the place. When a
load changes the outline between the two steps, the place would keep the old cell, and no later
step would notice. So a writer holds the shapes from before it reads the outline until it commits,
and a load waits for it.

It is an advisory lock and not a lock on the boundary row. A worker holds locks on many places
while it reads outlines, and a load changes a boundary and then its places. With row locks the two
could wait for each other. Take this lock before any lock on a place, and they cannot.

Writers share the lock, so they do not wait for each other.

One rule: a transaction that can lock more than one place or record takes this lock first, also
when it reads no outline. A load locks the rows of several layers, one layer after the other. It
could hold a record and wait for a place, while the other transaction holds the place and waits for
the record. A transaction that changes only one of these rows cannot be part of such a circle.
"""

from __future__ import annotations

from collections.abc import Iterable

from backfield_db import StylebookLocationCanonical, SubstrateLocation
from sqlalchemy import inspect, text
from sqlmodel import Session, col, select

BOUNDARY_LOAD_LOCK_KEY = 0x6266626F756E6431  # "bfbound1"


class RowGoneError(LookupError):
    """Another request deleted a row after this session read it."""

    def __init__(self, model: type, ids: Iterable[int | str]) -> None:
        self.ids = frozenset(ids)
        noun = "saved place" if model is SubstrateLocation else "location"
        super().__init__(f"This {noun} no longer exists")


def _is_postgres(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def lock_boundary_loads(session: Session) -> None:
    """Wait for, then hold until the transaction ends, the lock that serializes loads."""
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": BOUNDARY_LOAD_LOCK_KEY})


def hold_boundary_shapes(session: Session) -> None:
    """Keep every stored outline as it is until this transaction ends. Waits for a running load."""
    if _is_postgres(session):
        session.execute(
            text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": BOUNDARY_LOAD_LOCK_KEY}
        )


def lock_shapes(
    session: Session,
    *,
    places: Iterable[SubstrateLocation] = (),
    records: Iterable[StylebookLocationCanonical] = (),
) -> None:
    """Call this before a shape is read or compared in order to write one of these rows.

    It holds the stored outlines, locks the rows, and reads them again. A row that looks unlinked
    needs this too, because a worker can link it after this session read it. The ORM writes only
    the fields that differ from the ones in memory. It would then keep the new link, and every
    reader would take the outline and not the shape that the editor drew.

    The rows are locked like the worker does it: ``FOR NO KEY UPDATE``, the saved places before
    the records, and each in ascending id order. A row that is gone raises ``RowGoneError``,
    because the object in memory still has its old shape.
    """
    hold_boundary_shapes(session)
    if not _is_postgres(session):
        return
    # Reading the rows again would drop a change that is not saved yet.
    session.flush()
    for model, rows in ((SubstrateLocation, places), (StylebookLocationCanonical, records)):
        ids = [row.id for row in rows if inspect(row).persistent]
        if ids:
            found = session.exec(
                select(model)
                .where(col(model.id).in_(ids))
                .order_by(col(model.id))
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            ).all()
            gone = set(ids) - {row.id for row in found}
            if gone:
                raise RowGoneError(model, gone)
