"""Label stored geometries that have no kind yet.

Run it after the ``banner_010_cache_boundary`` migration. It stops before the first write when the
database is older:

    BACKFIELD_DATABASE_URL_DIRECT=... python -m backfield_entities.geo.geometry_kind_backfill

Rules:

- Only rows whose ``geometry_kind`` is NULL are candidates. A rerun never changes a
  label that is already set. A wrong label is corrected by a reviewed, targeted change,
  not by rerunning this job. The write path and the editor set labels too, and a
  rerun must not overwrite them.
- The shape comes from ``geometry_json`` only. ``geometry_type`` is not trusted, because
  it can be stale. A row whose JSON is missing, JSON null, or a point keeps NULL.
- A row that is linked to a stored boundary is a ``boundary``, whatever shape the row holds.
- A saved place or cache row takes its geocoder from its stored ``geocode_type``.
- A stylebook canonical has no geocoder column. It copies the kind of its primary saved
  place only when both geometries have the same type and coordinates. Otherwise its kind
  comes from its shape.
- Scope. A project scope reaches the project's saved places and cache, and the canonicals
  whose primary place is in the project. A stylebook scope reaches the saved places and
  cache of the stylebook's projects, and the stylebook's canonicals.
- Each write is a guarded UPDATE. It applies only while ``geometry_kind`` is still NULL
  and every input read for the label is unchanged: the row's geometry, geocoder, and link, and,
  for a canonical, its primary place's geometry, geocoder, and kind. A concurrent write
  wins, and the row is counted as ``raced``.

Limit: a rectangle that a person drew in the editor before the write path existed has
no stored record of who drew it. The backfill labels it ``viewport_box``.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from backfield_db import (
    BackfieldProject,
    StylebookLocationCanonical,
    SubstrateLocation,
    SubstrateLocationCache,
)
from backfield_db.session import create_direct_engine
from backfield_entities.entities.location.linked_locks import take_merge_turn
from backfield_entities.geo.boundary_lock import hold_boundary_shapes
from backfield_entities.geo.geometry_kind import (
    GEOMETRY_KIND_BOUNDARY,
    resolve_stored_kind,
    same_geometry_shape,
)
from sqlalchemy import Text, and_, cast, inspect, update
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

BACKFILL_BATCH_SIZE = 500


@dataclass(frozen=True)
class BackfillScope:
    """Limit a run to one project, one stylebook, or both (both must agree)."""

    project_id: int | None = None
    stylebook_id: int | None = None


@dataclass
class TableBackfillCount:
    labeled: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)
    skipped_no_kind: int = 0
    raced: int = 0


@dataclass
class GeometryKindBackfillReport:
    tables: dict[str, TableBackfillCount] = field(default_factory=dict)

    @property
    def labeled_total(self) -> int:
        return sum(count.labeled for count in self.tables.values())


def _parse_json(text: str | None) -> Any:
    if text is None:
        return None
    return json.loads(text)


def _guarded_update(
    session: Session,
    table: Any,
    row_id: Any,
    expected_text: str | None,
    kind: str,
    extra_guard: Any = None,
) -> int:
    """Set the kind only while the row is unlabeled and every input read for it is unchanged.

    ``extra_guard`` carries the provenance inputs that are not on the row itself.
    """
    guard = table.c.geometry_kind.is_(None)
    if expected_text is None:
        guard = guard & table.c.geometry_json.is_(None)
    else:
        guard = guard & (cast(table.c.geometry_json, Text) == expected_text)
    if extra_guard is not None:
        guard = guard & extra_guard
    result = session.execute(
        update(table).where(table.c.id == row_id).where(guard).values(geometry_kind=kind)
    )
    return int(result.rowcount or 0)


def _record(count: TableBackfillCount, kind: str | None, rowcount: int) -> None:
    if kind is None:
        count.skipped_no_kind += 1
        return
    if rowcount == 0:
        count.raced += 1
        return
    count.labeled += rowcount
    count.by_kind[kind] = count.by_kind.get(kind, 0) + rowcount


def _saved_scope_filter(table: Any, scope: BackfillScope) -> list[Any]:
    """Filters that keep a saved-place or cache row inside the scope."""
    conditions: list[Any] = []
    if scope.project_id is not None:
        conditions.append(table.c.project_id == scope.project_id)
    if scope.stylebook_id is not None:
        in_stylebook = select(BackfieldProject.__table__.c.id).where(
            BackfieldProject.__table__.c.stylebook_id == scope.stylebook_id
        )
        conditions.append(table.c.project_id.in_(in_stylebook))
    return conditions


def _saved_candidates(
    session: Session, table: Any, scope: BackfillScope, after_id: Any
) -> list[Any]:
    """Next batch of unlabeled saved-place or cache rows, filtered before the limit."""
    statement = select(
        table.c.id, cast(table.c.geometry_json, Text), table.c.geocode_type, table.c.boundary_id
    ).where(table.c.geometry_kind.is_(None))
    for condition in _saved_scope_filter(table, scope):
        statement = statement.where(condition)
    if after_id is not None:
        statement = statement.where(table.c.id > after_id)
    return list(session.execute(statement.order_by(table.c.id).limit(BACKFILL_BATCH_SIZE)).all())


def _backfill_saved_table(
    session: Session,
    model: Any,
    *,
    name: str,
    scope: BackfillScope,
) -> TableBackfillCount:
    """Label a table whose rows carry their own ``geocode_type`` (saved places and cache)."""
    table = model.__table__
    count = TableBackfillCount()
    after_id: Any = None
    while True:
        hold_boundary_shapes(session)  # before many rows are locked: see boundary_lock
        rows = _saved_candidates(session, table, scope, after_id)
        if not rows:
            break
        for row_id, text, geocode_type, boundary_id in rows:
            # The kind of a linked row is the one of its outline, whatever shape the row holds.
            kind = (
                resolve_stored_kind(geocode_type, _parse_json(text))
                if boundary_id is None
                else GEOMETRY_KIND_BOUNDARY
            )
            extra = and_(
                table.c.geocode_type.is_not_distinct_from(geocode_type),
                table.c.boundary_id.is_not_distinct_from(boundary_id),
            )
            rowcount = _guarded_update(session, table, row_id, text, kind, extra) if kind else 0
            _record(count, kind, rowcount)
        session.commit()
        after_id = rows[-1][0]
    logger.info("geometry_kind backfill %s: %s", name, count)
    return count


def _load_primaries(
    session: Session, primary_ids: set[int]
) -> dict[int, tuple[str | None, Any, str | None, str | None]]:
    """Return primary id -> (geometry text, parsed geometry, stored kind, geocoder).

    Not for a linked primary: its kind is the one of its outline, and not of the shape on its row.
    """
    if not primary_ids:
        return {}
    table = SubstrateLocation.__table__
    rows = session.execute(
        select(
            table.c.id,
            cast(table.c.geometry_json, Text),
            table.c.geometry_kind,
            table.c.geocode_type,
        ).where(table.c.id.in_(primary_ids), table.c.boundary_id.is_(None))
    ).all()
    return {int(r[0]): (r[1], _parse_json(r[1]), r[2], r[3]) for r in rows}


def _kind_for_canonical(
    canonical_json: Any,
    primary: tuple[str | None, Any, str | None, str | None] | None,
) -> str | None:
    """A canonical copies its primary's kind only when its geometry is the same shape."""
    if primary is not None and same_geometry_shape(canonical_json, primary[1]):
        primary_kind = primary[2]
        if primary_kind is None:
            primary_kind = resolve_stored_kind(primary[3], primary[1])
        return primary_kind
    return resolve_stored_kind(None, canonical_json)


def _canonical_guard(
    canonical: Any,
    primary_id: int | None,
    primary: tuple[str | None, Any, str | None, str | None] | None,
) -> Any:
    """Guard the canonical's primary link and, when it has one, the primary's inputs.

    The primary's geometry text, geocoder, and stored kind are the inputs of the copied
    label. A change to any of them between the read and the update leaves the row
    unlabeled, so the next run decides it again.
    """
    conditions = [canonical.c.primary_substrate_location_id.is_not_distinct_from(primary_id)]
    if primary_id is not None and primary is not None:
        saved = SubstrateLocation.__table__
        still_same = (
            select(saved.c.id)
            .where(
                and_(
                    saved.c.id == primary_id,
                    cast(saved.c.geometry_json, Text).is_not_distinct_from(primary[0]),
                    saved.c.geocode_type.is_not_distinct_from(primary[3]),
                    saved.c.geometry_kind.is_not_distinct_from(primary[2]),
                )
            )
            .exists()
        )
        conditions.append(still_same)
    return and_(*conditions)


def _primary_unchanged_under_lock(
    session: Session,
    primary_id: int,
    primary: tuple[str | None, Any, str | None, str | None],
) -> bool:
    """Lock the primary row for share, then compare its label inputs with the batch read.

    ``FOR SHARE`` returns the latest committed version, and it blocks a writer of the primary
    until this transaction ends. The EXISTS in the canonical UPDATE cannot do this: under READ
    COMMITTED it uses the snapshot taken when the UPDATE started, so a primary change that
    commits while the UPDATE waits on the canonical row is not seen.
    """
    table = SubstrateLocation.__table__
    current = session.execute(
        select(cast(table.c.geometry_json, Text), table.c.geocode_type, table.c.geometry_kind)
        .where(table.c.id == primary_id)
        .with_for_update(read=True)
    ).first()
    return current is not None and tuple(current) == (primary[0], primary[3], primary[2])


def _lock_canonical_row(session: Session, table: Any, row_id: Any) -> None:
    """Lock the canonical row FOR UPDATE."""
    session.execute(select(table.c.id).where(table.c.id == row_id).with_for_update()).first()


def _lock_primary_then_canonical(
    session: Session,
    table: Any,
    row_id: Any,
    primary_id: int | None,
    primary: tuple[str | None, Any, str | None, str | None] | None,
    *,
    between: Callable[[], None] | None = None,
) -> bool:
    """Lock the primary, then the canonical. Return True when the primary is unchanged.

    Lock order, the same as the worker link and the canonical delete, after the stored outlines
    and the turn of a merge of the canonical:
    1. The primary saved place, FOR SHARE. Its label inputs are compared with the batch read.
    2. The canonical row, FOR UPDATE. The guarded UPDATE runs after this lock.
    ``between`` runs after step 1 and before step 2. Tests use it to start a writer.
    """
    hold_boundary_shapes(session)
    take_merge_turn(session, [str(row_id)])
    still_current = True
    if primary_id is not None and primary is not None:
        still_current = _primary_unchanged_under_lock(session, primary_id, primary)
    if between is not None:
        between()
    _lock_canonical_row(session, table, row_id)
    return still_current


def _backfill_canonicals(session: Session, *, scope: BackfillScope) -> TableBackfillCount:
    """Label canonicals in scope.

    A canonical has no project column. It belongs to a project through its primary saved
    place, so a project scope keeps only canonicals whose primary place is in that
    project. A stylebook scope keeps the stylebook's canonicals.
    """
    table = StylebookLocationCanonical.__table__
    count = TableBackfillCount()
    after_id: Any = None
    while True:
        statement = select(
            table.c.id,
            cast(table.c.geometry_json, Text),
            table.c.primary_substrate_location_id,
            table.c.boundary_id,
        ).where(table.c.geometry_kind.is_(None))
        if scope.project_id is not None:
            in_project = select(SubstrateLocation.__table__.c.id).where(
                SubstrateLocation.__table__.c.project_id == scope.project_id
            )
            statement = statement.where(table.c.primary_substrate_location_id.in_(in_project))
        if scope.stylebook_id is not None:
            statement = statement.where(table.c.stylebook_id == scope.stylebook_id)
        if after_id is not None:
            statement = statement.where(table.c.id > after_id)
        rows = session.execute(statement.order_by(table.c.id).limit(BACKFILL_BATCH_SIZE)).all()
        if not rows:
            break
        primaries = _load_primaries(session, {int(r[2]) for r in rows if r[2] is not None})
        for row_id, text, primary_id, boundary_id in rows:
            primary_key = int(primary_id) if primary_id is not None else None
            primary = primaries.get(primary_key) if primary_key is not None else None
            kind = (
                _kind_for_canonical(_parse_json(text), primary)
                if boundary_id is None
                else GEOMETRY_KIND_BOUNDARY
            )
            extra = and_(
                _canonical_guard(table, primary_key, primary),
                table.c.boundary_id.is_not_distinct_from(boundary_id),
            )
            # Lock order for each canonical: (1) its primary saved place, FOR SHARE;
            # (2) the canonical row, FOR UPDATE. The worker link and the canonical delete use
            # the same order.
            still_current = _lock_primary_then_canonical(
                session, table, row_id, primary_key, primary
            )
            rowcount = (
                _guarded_update(session, table, row_id, text, kind, extra)
                if kind and still_current
                else 0
            )
            _record(count, kind, rowcount)
            # Commit each row on its own. The row's locks end here, so a row never holds the
            # locks of an earlier row while it waits for a lock of its own.
            session.commit()
        after_id = rows[-1][0]
    logger.info("geometry_kind backfill stylebook_location_canonical: %s", count)
    return count


class MigrationMissingError(RuntimeError):
    """The database does not have the columns that the backfill reads."""


def _require_boundary_links(session: Session) -> None:
    """Each batch commits, so an error in a later table would leave a half-finished run."""
    inspector = inspect(session.connection())
    for model in (SubstrateLocation, StylebookLocationCanonical, SubstrateLocationCache):
        name = model.__table__.name
        if "boundary_id" not in {column["name"] for column in inspector.get_columns(name)}:
            raise MigrationMissingError(
                f"{name} has no boundary_id. Run the migrations up to banner_010_cache_boundary "
                "first. Nothing was changed."
            )


def backfill_geometry_kind(
    session: Session,
    scope: BackfillScope | None = None,
) -> GeometryKindBackfillReport:
    """Label unlabeled geometries in the three geometry tables, optionally within a scope."""
    scope = scope or BackfillScope()
    _require_boundary_links(session)
    report = GeometryKindBackfillReport()
    report.tables["substrate_location"] = _backfill_saved_table(
        session, SubstrateLocation, name="substrate_location", scope=scope
    )
    report.tables["substrate_location_cache"] = _backfill_saved_table(
        session, SubstrateLocationCache, name="substrate_location_cache", scope=scope
    )
    report.tables["stylebook_location_canonical"] = _backfill_canonicals(session, scope=scope)
    return report


def main() -> int:
    engine = create_direct_engine()
    with Session(engine) as session:
        try:
            report = backfill_geometry_kind(session)
        except MigrationMissingError as exc:
            print(exc, file=sys.stderr)
            return 1
    for name, count in report.tables.items():
        print(
            f"{name}: labeled={count.labeled} by_kind={count.by_kind} "
            f"skipped_no_kind={count.skipped_no_kind} raced={count.raced}"
        )
    print(f"total labeled={report.labeled_total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
