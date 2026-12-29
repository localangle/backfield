"""Load one boundary layer into the store, then record its overlaps.

A load is idempotent. The shapes go into a staging table first and are compared with the
stored rows by ``external_id``. Only a new, changed, or removed shape is written, and the
overlaps are recorded again only when the layer changed. So a second run of the same file
writes no row at all: not the license, not the layer, not a boundary, not an overlap.

Loads run one at a time. Each load takes a transaction-level advisory lock, so two loads that
share a source cannot compare their shapes against a half-written peer. The lock is released
when the caller's transaction ends.

A shape must be a valid, non-empty Polygon or MultiPolygon in longitude and latitude. The load
refuses an invalid shape and names it; it does not repair it. The functions here write in the
caller's transaction and never commit.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from backfield_db.boundary_models import BackfieldBoundaryLayer, BackfieldBoundaryLicense
from backfield_entities.geo.boundary_lock import lock_boundary_loads
from backfield_entities.geo.boundary_overlap import (
    LayerOverlapReport,
    assign_parents,
    record_layer_overlaps,
)
from backfield_entities.geo.linked_places import (
    RemovedOutlines,
    clear_places_of_removed,
    lock_places_of,
    refresh_map_cells,
)
from sqlalchemy import text
from sqlmodel import Session, select

_GEOMETRY_TYPES = frozenset({"Polygon", "MultiPolygon"})


class BoundaryLoadError(ValueError):
    """The input cannot be loaded as given. Nothing was written."""


class InvalidBoundaryShapeError(BoundaryLoadError):
    """One or more shapes are empty or not valid. Nothing was written."""

    def __init__(self, layer_key: str, problems: Sequence[tuple[str, str]]) -> None:
        self.layer_key = layer_key
        self.problems = list(problems)
        listed = "; ".join(f"{external_id}: {reason}" for external_id, reason in self.problems[:10])
        super().__init__(f"Layer {layer_key!r}: {len(self.problems)} invalid shape(s): {listed}")


@dataclass(frozen=True)
class LicenseSpec:
    """The license row a layer cites. ``key`` identifies it; the other fields must match."""

    key: str
    name: str
    url: str | None = None
    attribution: str | None = None


@dataclass(frozen=True)
class LayerSpec:
    """The layer row. ``organization_id`` is the owner: ``None`` for a shared layer.

    ``source``, ``vintage_year``, and the owner decide which shapes are compared by share of
    area, so the files of one release must use the same three values.
    """

    key: str
    name: str
    source: str
    vintage_year: int
    license: LicenseSpec
    source_url: str | None = None
    organization_id: int | None = None


@dataclass(frozen=True)
class BoundaryFeature:
    """One shape to load. ``geometry`` is a GeoJSON Polygon or MultiPolygon, lon/lat."""

    external_id: str
    name: str
    unit_type: str
    geometry: dict[str, Any]
    nesting_level: int | None = None


@dataclass
class LayerLoadResult:
    layer_id: int
    layer_key: str
    license_created: bool
    layer_created: bool
    layer_updated: bool
    inserted: int
    updated: int
    deleted: int
    unchanged: int
    overlaps: LayerOverlapReport | None = None
    parents_reassigned: int = 0
    #: Rows of linked places, records, and cache rows whose map cell moved with the outline.
    map_cells_moved: int = 0
    #: Rows of the same tables that lost their shape, because their boundary was removed.
    places_without_shape: int = 0
    #: Ids by table of the saved places and records that lost only their link, because their own
    #: shape is not the removed outline. It can be an older outline, so a person must look at it.
    places_with_other_shape: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(
            self.license_created
            or self.layer_created
            or self.layer_updated
            or self.inserted
            or self.updated
            or self.deleted
        )


def _license(session: Session, spec: LicenseSpec) -> tuple[BackfieldBoundaryLicense, bool]:
    row = session.exec(
        select(BackfieldBoundaryLicense).where(BackfieldBoundaryLicense.key == spec.key)
    ).first()
    if row is None:
        row = BackfieldBoundaryLicense(
            key=spec.key, name=spec.name, url=spec.url, attribution=spec.attribution
        )
        session.add(row)
        session.flush()
        return row, True
    stored = (row.name, row.url, row.attribution)
    wanted = (spec.name, spec.url, spec.attribution)
    if stored != wanted:
        raise BoundaryLoadError(
            f"License {spec.key!r} is stored with different terms {stored!r}; the load gives "
            f"{wanted!r}. Use a new license key, or correct the stored row on purpose."
        )
    return row, False


def _layer(
    session: Session, spec: LayerSpec, license_id: int
) -> tuple[BackfieldBoundaryLayer, bool, bool]:
    owner = BackfieldBoundaryLayer.organization_id
    statement = select(BackfieldBoundaryLayer).where(BackfieldBoundaryLayer.key == spec.key)
    statement = statement.where(
        owner.is_(None) if spec.organization_id is None else owner == spec.organization_id
    )
    row = session.exec(statement).first()
    if row is None:
        row = BackfieldBoundaryLayer(
            organization_id=spec.organization_id,
            key=spec.key,
            name=spec.name,
            source=spec.source,
            source_url=spec.source_url,
            vintage_year=spec.vintage_year,
            license_id=license_id,
        )
        session.add(row)
        session.flush()
        return row, True, False
    stored = (row.source, row.vintage_year, row.license_id)
    wanted = (spec.source, spec.vintage_year, license_id)
    if stored != wanted:
        raise BoundaryLoadError(
            f"Layer {spec.key!r} is stored with source, vintage, and license {stored!r}; the "
            f"load gives {wanted!r}. These decide the overlap rule, so a load never changes "
            "them. Use a new layer key."
        )
    updated = False
    if (row.name, row.source_url) != (spec.name, spec.source_url):
        row.name = spec.name
        row.source_url = spec.source_url
        session.add(row)
        session.flush()
        updated = True
    return row, False, updated


def _check_features(layer_key: str, features: Sequence[BoundaryFeature]) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for feature in features:
        if feature.external_id in seen:
            duplicates.add(feature.external_id)
        seen.add(feature.external_id)
        kind = feature.geometry.get("type") if isinstance(feature.geometry, dict) else None
        if kind not in _GEOMETRY_TYPES:
            raise BoundaryLoadError(
                f"Layer {layer_key!r}: shape {feature.external_id!r} is {kind!r}, not a Polygon "
                "or MultiPolygon"
            )
    if duplicates:
        raise BoundaryLoadError(
            f"Layer {layer_key!r}: external IDs appear more than once: {sorted(duplicates)[:10]}"
        )


_CREATE_STAGE_SQL = text(
    """
    CREATE TEMP TABLE IF NOT EXISTS _boundary_load_stage (
        external_id text PRIMARY KEY,
        name text NOT NULL,
        unit_type text NOT NULL,
        nesting_level integer,
        geometry geometry NOT NULL
    ) ON COMMIT DROP
    """
)

# GeoJSON has no CRS member here: the coordinates are longitude and latitude, stored as 4326.
_STAGE_INSERT_SQL = text(
    """
    INSERT INTO _boundary_load_stage (external_id, name, unit_type, nesting_level, geometry)
    VALUES (
        :external_id, :name, :unit_type, :nesting_level,
        ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(:geometry), 4326))
    )
    """
)

_STAGE_PROBLEMS_SQL = text(
    """
    SELECT external_id,
           CASE WHEN ST_IsEmpty(geometry) THEN 'empty' ELSE ST_IsValidReason(geometry) END
               AS reason
    FROM _boundary_load_stage
    WHERE ST_IsEmpty(geometry) OR NOT ST_IsValid(geometry)
    ORDER BY external_id
    """
)

# A stored shape is unchanged when its attributes and the exact bytes of its geometry match.
_CHANGED_SQL = text(
    """
    SELECT b.id
    FROM backfield_boundary b
    JOIN _boundary_load_stage s ON s.external_id = b.external_id
    WHERE b.layer_id = :layer_id
      AND (
        b.name IS DISTINCT FROM s.name
        OR b.unit_type IS DISTINCT FROM s.unit_type
        OR b.nesting_level IS DISTINCT FROM s.nesting_level
        OR ST_AsEWKB(b.geometry) IS DISTINCT FROM ST_AsEWKB(s.geometry)
      )
    """
)

_UPDATE_SQL = text(
    """
    UPDATE backfield_boundary b
    SET name = s.name, unit_type = s.unit_type, nesting_level = s.nesting_level,
        geometry = s.geometry
    FROM _boundary_load_stage s
    WHERE b.layer_id = :layer_id
      AND s.external_id = b.external_id
      AND (
        b.name IS DISTINCT FROM s.name
        OR b.unit_type IS DISTINCT FROM s.unit_type
        OR b.nesting_level IS DISTINCT FROM s.nesting_level
        OR ST_AsEWKB(b.geometry) IS DISTINCT FROM ST_AsEWKB(s.geometry)
      )
    """
)

_INSERT_SQL = text(
    """
    INSERT INTO backfield_boundary (layer_id, unit_type, external_id, name, nesting_level,
                                    geometry)
    SELECT :layer_id, s.unit_type, s.external_id, s.name, s.nesting_level, s.geometry
    FROM _boundary_load_stage s
    WHERE NOT EXISTS (
        SELECT 1 FROM backfield_boundary b
        WHERE b.layer_id = :layer_id AND b.external_id = s.external_id
    )
    """
)

# Boundaries of other layers that share an overlap row with a shape about to be removed. Their
# parent can be the removed shape, so it is assigned again after the removal.
_NEIGHBORS_OF_REMOVED_SQL = text(
    """
    WITH removed AS (
        SELECT b.id FROM backfield_boundary b
        WHERE b.layer_id = :layer_id
          AND NOT EXISTS (SELECT 1 FROM _boundary_load_stage s WHERE s.external_id = b.external_id)
    )
    SELECT o.boundary_b_id AS id FROM backfield_boundary_overlap o
    WHERE o.boundary_a_id IN (SELECT id FROM removed)
    UNION
    SELECT o.boundary_a_id FROM backfield_boundary_overlap o
    WHERE o.boundary_b_id IN (SELECT id FROM removed)
    """
)

_REMOVED_SQL = text(
    """
    SELECT b.id FROM backfield_boundary b
    WHERE b.layer_id = :layer_id
      AND NOT EXISTS (SELECT 1 FROM _boundary_load_stage s WHERE s.external_id = b.external_id)
    """
)

_DELETE_SQL = text("DELETE FROM backfield_boundary WHERE id = ANY(:ids)")

_COUNT_SQL = text("SELECT count(*) FROM backfield_boundary WHERE layer_id = :layer_id")


def load_boundary_layer(
    session: Session, spec: LayerSpec, features: Sequence[BoundaryFeature]
) -> LayerLoadResult:
    """Make the stored layer match ``features``, then record its overlaps if anything changed.

    The layer then holds exactly these shapes: a stored shape that is not in ``features`` is
    removed. A place that is linked to a changed shape has the new shape at once, and its map
    cell is stored again. A place that is linked to a removed shape has no shape any more,
    unless its row has another shape of its own.

    Raises ``BoundaryLoadError`` (or ``InvalidBoundaryShapeError``) before any write to the store
    when the input cannot be loaded. The overlap step can raise the errors of
    ``record_layer_overlaps``; roll the transaction back then.
    """
    _check_features(spec.key, features)
    lock_boundary_loads(session)

    session.execute(_CREATE_STAGE_SQL)
    session.execute(text("TRUNCATE _boundary_load_stage"))
    if features:
        session.execute(
            _STAGE_INSERT_SQL,
            [
                {
                    "external_id": feature.external_id,
                    "name": feature.name,
                    "unit_type": feature.unit_type,
                    "nesting_level": feature.nesting_level,
                    "geometry": json.dumps(feature.geometry),
                }
                for feature in features
            ],
        )
    problems = [(row.external_id, row.reason) for row in session.execute(_STAGE_PROBLEMS_SQL)]
    if problems:
        raise InvalidBoundaryShapeError(spec.key, problems)

    license_row, license_created = _license(session, spec.license)
    assert license_row.id is not None
    layer, layer_created, layer_updated = _layer(session, spec, license_row.id)
    assert layer.id is not None
    params = {"layer_id": layer.id}

    stored_before = int(session.execute(_COUNT_SQL, params).scalar_one())
    changed_ids = list(session.execute(_CHANGED_SQL, params).scalars())
    neighbors_of_removed = [
        int(row.id) for row in session.execute(_NEIGHBORS_OF_REMOVED_SQL, params)
    ]
    removed_ids = list(session.execute(_REMOVED_SQL, params).scalars())
    # The places read their shape through the link. Their stored map cell has to follow it.
    lock_places_of(session, [*removed_ids, *changed_ids])
    unlinked = clear_places_of_removed(session, removed_ids) if removed_ids else RemovedOutlines()
    deleted = int(session.execute(_DELETE_SQL, {"ids": removed_ids}).rowcount or 0)
    updated = int(session.execute(_UPDATE_SQL, params).rowcount or 0)
    map_cells_moved = refresh_map_cells(session, changed_ids)
    inserted = int(session.execute(_INSERT_SQL, params).rowcount or 0)
    assert updated == len(changed_ids)
    unchanged = stored_before - deleted - updated

    result = LayerLoadResult(
        layer_id=layer.id,
        layer_key=layer.key,
        license_created=license_created,
        layer_created=layer_created,
        layer_updated=layer_updated,
        inserted=inserted,
        updated=updated,
        deleted=deleted,
        unchanged=unchanged,
        map_cells_moved=map_cells_moved,
        places_without_shape=unlinked.cleared,
        places_with_other_shape=unlinked.kept,
    )
    if inserted or updated or deleted:
        result.overlaps = record_layer_overlaps(session, layer.id)
        if neighbors_of_removed:
            surviving = [
                int(boundary_id)
                for boundary_id in session.execute(
                    text("SELECT id FROM backfield_boundary WHERE id = ANY(:ids)"),
                    {"ids": neighbors_of_removed},
                ).scalars()
            ]
            result.parents_reassigned = assign_parents(session, surviving)
    else:
        result.notes.append("No shape changed, so the overlaps were not recorded again.")
    return result
