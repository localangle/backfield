"""Shared column types and defaults for ORM models."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from geoalchemy2 import Geometry
from sqlalchemy import JSON, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import TypeDecorator

#: JSONB on Postgres, plain JSON elsewhere (SQLite tests).
JSONB_ON_POSTGRES = JSON().with_variant(JSONB(), "postgresql")


_repeated_uuids: ContextVar[Iterator[str] | None] = ContextVar("repeated_uuids", default=None)


def _replay(issued: list[str]) -> Iterator[str]:
    position = 0
    while True:
        if position == len(issued):
            issued.append(str(uuid4()))
        yield issued[position]
        position += 1


@contextmanager
def repeat_uuids(issued: list[str]) -> Iterator[None]:
    """Give the row ids in ``issued`` again, in the same order, and add new ones after them.

    For work that is rolled back and done again from the start, so that a new row has the same id
    each time. Use one list only for attempts of which at most the last one is committed.
    """
    token = _repeated_uuids.set(_replay(issued))
    try:
        yield
    finally:
        _repeated_uuids.reset(token)


def new_uuid() -> str:
    repeated = _repeated_uuids.get()
    return next(repeated) if repeated is not None else str(uuid4())


class PostgresGeometry(TypeDecorator):
    """Render true PostGIS geometry on Postgres and plain text elsewhere."""

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(
                Geometry(geometry_type="GEOMETRY", srid=4326, spatial_index=False)
            )
        return dialect.type_descriptor(Text())


class PostgresMultiPolygon(TypeDecorator):
    """Render a PostGIS ``MultiPolygon`` (SRID 4326) on Postgres and plain text elsewhere."""

    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(
                Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=False)
            )
        return dialect.type_descriptor(Text())
