"""One lock between a load of boundaries and the writers of linked places.

A writer reads an outline, computes the map cell from it, and saves the cell on the place. When a
load changes the outline between the two steps, the place would keep the old cell, and no later
step would notice. So a writer holds the shapes from before it reads the outline until it commits,
and a load waits for it.

It is an advisory lock and not a lock on the boundary row. A worker holds locks on many places
while it reads outlines, and a load changes a boundary and then its places. With row locks the two
could wait for each other. Take this lock before any lock on a place, and they cannot.

Writers share the lock, so they do not wait for each other.
"""

from __future__ import annotations

from backfield_db import StylebookLocationCanonical, SubstrateLocation
from sqlalchemy import inspect, text
from sqlmodel import Session

BOUNDARY_LOAD_LOCK_KEY = 0x6266626F756E6431  # "bfbound1"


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


def hold_linked_outline(
    session: Session, row: SubstrateLocation | StylebookLocationCanonical
) -> None:
    """Call this before a linked row's outline is read in order to write a place.

    The link is read again under the lock, because a load can have removed the boundary. A row with
    no link needs no lock.
    """
    if row.boundary_id is None or not _is_postgres(session):
        return
    hold_boundary_shapes(session)
    state = inspect(row)
    # A refresh would drop a link that this transaction has set and not saved yet.
    if state.persistent and not state.attrs.boundary_id.history.has_changes():
        session.refresh(row, ["boundary_id"])
