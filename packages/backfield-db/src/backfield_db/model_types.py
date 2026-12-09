"""Shared column types and defaults for ORM models."""

from __future__ import annotations

from uuid import uuid4

from geoalchemy2 import Geometry
from sqlalchemy import (
    Text,
)
from sqlalchemy.types import TypeDecorator


def new_uuid() -> str:
    return str(uuid4())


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
