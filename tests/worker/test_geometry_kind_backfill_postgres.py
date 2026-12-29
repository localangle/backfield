"""PostGIS coverage for the geometry-kind backfill.

Every test scopes the backfill to rows it creates (one project and one stylebook), so
the shared dev database is not changed outside the test's own rows.

These tests need ``BACKFIELD_DATABASE_URL_DIRECT`` pointing at PostgreSQL with PostGIS.
"""

from __future__ import annotations

import os
import time
from typing import Any
from uuid import uuid4

import pytest
from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    StylebookLocationCanonical,
    SubstrateLocation,
    SubstrateLocationCache,
)
from backfield_entities.geo.geometry_bind import assign_geojson_geometry
from backfield_entities.geo.geometry_kind_backfill import (
    BackfillScope,
    backfill_geometry_kind,
)
from sqlalchemy import Text, cast, text
from sqlmodel import Session, select

from tests.project_helpers import (
    delete_test_project_tree,
    dispose_test_engines,  # noqa: F401 (autouse fixture)
    make_test_engine,
    project_ownership_fields,
)

_DATABASE_URL = os.getenv("BACKFIELD_DATABASE_URL_DIRECT", "")

requires_postgres = pytest.mark.skipif(
    not _DATABASE_URL.startswith("postgresql"),
    reason="requires BACKFIELD_DATABASE_URL_DIRECT for PostgreSQL",
)

_RECTANGLE = {
    "type": "Polygon",
    "coordinates": [[[-76.7, 39.2], [-76.5, 39.2], [-76.5, 39.4], [-76.7, 39.4], [-76.7, 39.2]]],
}
_TILTED = {
    "type": "Polygon",
    "coordinates": [[[-76.7, 39.2], [-76.5, 39.25], [-76.5, 39.4], [-76.7, 39.4], [-76.7, 39.2]]],
}
_LINE = {"type": "LineString", "coordinates": [[-76.7, 39.2], [-76.5, 39.4]]}
_POINT = {"type": "Point", "coordinates": [-76.6, 39.3]}


def _project(session: Session, suffix: str) -> tuple[int, int]:
    organization = BackfieldOrganization(name=f"Kind {suffix}", slug=f"kind-{suffix}")
    session.add(organization)
    session.flush()
    organization_id = int(organization.id)  # type: ignore[arg-type]
    # Register before the commit, so a failure in the commit or refresh still gets it removed.
    _CREATED_ORGS.append(organization_id)
    session.commit()
    session.refresh(organization)
    project = BackfieldProject(
        **project_ownership_fields(session, organization_id),
        organization_id=organization_id,
        name=f"Kind {suffix}",
        slug=f"kind-{suffix}",
    )
    session.add(project)
    session.flush()
    # Register before the commit and refresh, so a failure after the commit is still cleaned up.
    result = (int(project.id), int(project.stylebook_id))  # type: ignore[arg-type]
    _CREATED.append(result)
    session.commit()
    session.refresh(project)
    return result


def _location(
    session: Session, project_id: int, name: str, geometry: dict[str, Any], geocode_type: str
) -> int:
    location = SubstrateLocation(
        project_id=project_id,
        name=name,
        normalized_name=name.lower(),
        location_type="place",
        geocode_type=geocode_type,
    )
    assign_geojson_geometry(session, location, geometry)
    # Rows that exist before the migration have no kind. Clear the label the write set.
    location.geometry_kind = None
    session.add(location)
    session.commit()
    session.refresh(location)
    return int(location.id)  # type: ignore[arg-type]


def _cache(
    session: Session, project_id: int, name: str, geometry: dict[str, Any], geocode_type: str
) -> int:
    cache = SubstrateLocationCache(
        project_id=project_id,
        query_text=name,
        normalized_query=name.lower(),
        query_fingerprint=f"fp-{uuid4()}",
        location_name=name,
        geocode_type=geocode_type,
    )
    assign_geojson_geometry(session, cache, geometry)
    cache.geometry_kind = None
    session.add(cache)
    session.commit()
    session.refresh(cache)
    return int(cache.id)  # type: ignore[arg-type]


def _canonical(
    session: Session,
    stylebook_id: int,
    geometry: dict[str, Any],
    primary_id: int | None,
) -> str:
    canonical = StylebookLocationCanonical(
        stylebook_id=stylebook_id,
        label="Canon",
        slug=f"canon-{uuid4().hex[:8]}",
        location_type="neighborhood",
        primary_substrate_location_id=primary_id,
        status="active",
    )
    assign_geojson_geometry(session, canonical, geometry)
    canonical.geometry_kind = None
    session.add(canonical)
    session.commit()
    session.refresh(canonical)
    return str(canonical.id)


_CREATED: list[tuple[int, int]] = []
_CREATED_ORGS: list[int] = []


@pytest.fixture(autouse=True)
def _delete_created_rows() -> Any:
    """Delete the organization, project, stylebook, workspace, and rows each test created."""
    yield
    if not _CREATED and not _CREATED_ORGS:
        return
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        for project_id, _stylebook_id in _CREATED:
            delete_test_project_tree(session, project_id)
        # An organization whose project never got created has no project to delete it.
        # For the others this matches no row, because the project tree already removed it.
        for organization_id in _CREATED_ORGS:
            session.execute(
                BackfieldOrganization.__table__.delete().where(
                    BackfieldOrganization.__table__.c.id == organization_id
                )
            )
        session.commit()
    _CREATED.clear()
    _CREATED_ORGS.clear()


def _kind(engine: Any, model: Any, row_id: Any) -> str | None:
    with Session(engine) as session:
        row = session.get(model, row_id)
        assert row is not None
        return row.geometry_kind


@requires_postgres
def test_backfill_labels_each_row_and_a_second_run_changes_nothing() -> None:
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        loc_llm = _location(session, project_id, "Llm Park", _TILTED, "natural_llm_estimate")
        loc_viewport = _location(session, project_id, "View Park", _RECTANGLE, "nominatim_natural")
        loc_boundary = _location(session, project_id, "Bound Town", _TILTED, "nominatim")
        loc_line = _location(session, project_id, "Main St", _LINE, "pelias_street_union")
        loc_point = _location(session, project_id, "Corner", _POINT, "pelias_structured")
        cache_llm = _cache(session, project_id, "Llm Cache", _RECTANGLE, "region_llm")
        cache_point = _cache(session, project_id, "Point Cache", _POINT, "pelias_structured")
        canon_llm = _canonical(session, stylebook_id, _TILTED, loc_llm)

    scope = BackfillScope(project_id=project_id, stylebook_id=stylebook_id)
    with Session(engine) as session:
        first = backfill_geometry_kind(session, scope)
    assert first.labeled_total == 6

    assert _kind(engine, SubstrateLocation, loc_llm) == "llm_box"
    assert _kind(engine, SubstrateLocation, loc_viewport) == "viewport_box"
    assert _kind(engine, SubstrateLocation, loc_boundary) == "boundary"
    assert _kind(engine, SubstrateLocation, loc_line) == "line"
    assert _kind(engine, SubstrateLocation, loc_point) is None
    assert _kind(engine, SubstrateLocationCache, cache_llm) == "llm_box"
    assert _kind(engine, SubstrateLocationCache, cache_point) is None
    assert _kind(engine, StylebookLocationCanonical, canon_llm) == "llm_box"

    with Session(engine) as session:
        second = backfill_geometry_kind(session, scope)
    assert second.labeled_total == 0
    assert _kind(engine, SubstrateLocation, loc_llm) == "llm_box"


@requires_postgres
def test_canonical_with_an_imported_boundary_is_not_labeled_from_an_llm_primary() -> None:
    """F4: the canonical's own shape decides. Its LLM primary does not."""
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        primary = _location(session, project_id, "Llm Primary", _TILTED, "natural_llm_estimate")
        imported = _canonical(session, stylebook_id, _RECTANGLE, primary)
        copied = _canonical(session, stylebook_id, _TILTED, primary)

    scope = BackfillScope(project_id=project_id, stylebook_id=stylebook_id)
    with Session(engine) as session:
        backfill_geometry_kind(session, scope)
    assert _kind(engine, StylebookLocationCanonical, imported) == "viewport_box"
    assert _kind(engine, StylebookLocationCanonical, copied) == "llm_box"


@requires_postgres
def test_stale_point_type_does_not_hide_a_polygon() -> None:
    """F5: a geometry_type that says Point must not stop a polygon from being labeled."""
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _ = _project(session, uuid4().hex[:8])
        stale = _location(session, project_id, "Stale Type", _TILTED, "nominatim")
        row = session.get(SubstrateLocation, stale)
        assert row is not None
        row.geometry_type = "Point"
        session.add(row)
        session.commit()

    with Session(engine) as session:
        report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))
    assert report.tables["substrate_location"].labeled == 1
    assert _kind(engine, SubstrateLocation, stale) == "boundary"


@requires_postgres
def test_json_null_geometry_stays_unlabeled_and_is_counted_as_no_kind() -> None:
    """F5: a JSON null is no geometry. It keeps NULL and is reported, not labeled."""
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _ = _project(session, uuid4().hex[:8])
        empty = _location(session, project_id, "Empty", _TILTED, "nominatim")
        row = session.get(SubstrateLocation, empty)
        assert row is not None
        row.geometry_json = None
        row.geometry = None
        row.geometry_type = None
        session.add(row)
        session.commit()

    # geometry_json is a JSON column, so a Python None stores the JSON literal null, not SQL NULL.
    with Session(engine) as session:
        stored_json = session.exec(
            select(cast(SubstrateLocation.__table__.c.geometry_json, Text)).where(
                SubstrateLocation.__table__.c.id == empty
            )
        ).one()
    assert stored_json == "null"

    with Session(engine) as session:
        report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))
    assert report.tables["substrate_location"].labeled == 0
    assert report.tables["substrate_location"].skipped_no_kind >= 1
    assert _kind(engine, SubstrateLocation, empty) is None


@requires_postgres
def test_a_rerun_does_not_overwrite_an_existing_label() -> None:
    """F5 decision: a label that is already set is never changed by a rerun."""
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _ = _project(session, uuid4().hex[:8])
        labeled = _location(session, project_id, "Labeled", _TILTED, "nominatim")
        row = session.get(SubstrateLocation, labeled)
        assert row is not None
        row.geometry_kind = "caller_box"
        session.add(row)
        session.commit()

    with Session(engine) as session:
        report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))
    assert report.tables["substrate_location"].labeled == 0
    assert _kind(engine, SubstrateLocation, labeled) == "caller_box"


@requires_postgres
def test_guarded_update_loses_to_a_concurrent_label() -> None:
    """F6: the backfill must not overwrite a label a writer set after it read the row."""
    from backfield_entities.geo.geometry_kind_backfill import _guarded_update

    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _ = _project(session, uuid4().hex[:8])
        target = _location(session, project_id, "Raced", _TILTED, "nominatim")
        # The text the backfill read before the concurrent write.
        expected_text = session.execute(
            select(cast(SubstrateLocation.__table__.c.geometry_json, Text)).where(
                SubstrateLocation.__table__.c.id == target
            )
        ).scalar_one()

    # A writer labels the row after the backfill read it and before it updates.
    with Session(engine) as session:
        row = session.get(SubstrateLocation, target)
        assert row is not None
        row.geometry_kind = "caller_box"
        session.add(row)
        session.commit()

    with Session(engine) as session:
        rowcount = _guarded_update(
            session, SubstrateLocation.__table__, target, expected_text, "viewport_box"
        )
        session.commit()
    assert rowcount == 0
    assert _kind(engine, SubstrateLocation, target) == "caller_box"


@requires_postgres
def test_a_project_only_run_leaves_other_stylebooks_and_orphan_canonicals_unlabeled() -> None:
    """A project-only run touches only canonicals whose primary place is in that project."""
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        in_project = _location(session, project_id, "In Project", _TILTED, "nominatim")
        labeled_canon = _canonical(session, stylebook_id, _TILTED, in_project)
        orphan_canon = _canonical(session, stylebook_id, _TILTED, None)
        other_project, other_stylebook = _project(session, uuid4().hex[:8])
        other_loc = _location(session, other_project, "Other Place", _TILTED, "nominatim")
        other_canon = _canonical(session, other_stylebook, _TILTED, other_loc)

    with Session(engine) as session:
        backfill_geometry_kind(session, BackfillScope(project_id=project_id))

    assert _kind(engine, StylebookLocationCanonical, labeled_canon) == "boundary"
    assert _kind(engine, StylebookLocationCanonical, orphan_canon) is None
    assert _kind(engine, StylebookLocationCanonical, other_canon) is None


@requires_postgres
def test_a_sql_null_geometry_json_is_counted_as_no_kind_and_stays_unlabeled() -> None:
    from sqlalchemy import null

    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _ = _project(session, uuid4().hex[:8])
        target = _location(session, project_id, "Sql Null", _TILTED, "nominatim")
        session.execute(
            SubstrateLocation.__table__.update()
            .where(SubstrateLocation.__table__.c.id == target)
            .values(geometry_json=null(), geometry=null(), geometry_type=null())
        )
        session.commit()
    with Session(engine) as session:
        report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))
    assert report.tables["substrate_location"].labeled == 0
    assert report.tables["substrate_location"].skipped_no_kind >= 1
    assert _kind(engine, SubstrateLocation, target) is None


@requires_postgres
def test_pagination_labels_every_row_across_small_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    from backfield_entities.geo import geometry_kind_backfill as backfill_module

    monkeypatch.setattr(backfill_module, "BACKFILL_BATCH_SIZE", 2)
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _ = _project(session, uuid4().hex[:8])
        ids = [_location(session, project_id, f"Batch {n}", _TILTED, "nominatim") for n in range(5)]
    with Session(engine) as session:
        report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))
    assert report.tables["substrate_location"].labeled == 5
    assert all(_kind(engine, SubstrateLocation, row_id) == "boundary" for row_id in ids)


@requires_postgres
def test_guarded_update_loses_to_a_concurrent_geometry_change() -> None:
    """Two sessions: the backfill reads the shape, another writer changes only the geometry."""
    from backfield_entities.geo.geometry_kind_backfill import _guarded_update
    from sqlalchemy import Text, cast

    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _ = _project(session, uuid4().hex[:8])
        target = _location(session, project_id, "Geometry Race", _TILTED, "nominatim")
        expected_text = session.execute(
            select(cast(SubstrateLocation.__table__.c.geometry_json, Text)).where(
                SubstrateLocation.__table__.c.id == target
            )
        ).scalar_one()

    with Session(engine) as session:
        row = session.get(SubstrateLocation, target)
        assert row is not None
        row.geometry_json = _RECTANGLE
        session.add(row)
        session.commit()

    with Session(engine) as session:
        rowcount = _guarded_update(
            session, SubstrateLocation.__table__, target, expected_text, "boundary"
        )
        session.commit()
    assert rowcount == 0
    with Session(engine) as session:
        row = session.get(SubstrateLocation, target)
        assert row is not None
        assert row.geometry_json == _RECTANGLE
        assert row.geometry_kind is None


@requires_postgres
def test_a_stylebook_only_run_leaves_other_stylebooks_saved_places_and_cache_unlabeled() -> None:
    """Finding 1: a stylebook scope reaches only that stylebook's projects and canonicals."""
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_a, stylebook_a = _project(session, uuid4().hex[:8])
        project_b, stylebook_b = _project(session, uuid4().hex[:8])
        loc_a = _location(session, project_a, "Stylebook A", _TILTED, "nominatim")
        loc_b = _location(session, project_b, "Stylebook B", _TILTED, "nominatim")
        cache_b = _cache(session, project_b, "Stylebook B Cache", _TILTED, "nominatim")
        canon_a = _canonical(session, stylebook_a, _TILTED, None)
        canon_b = _canonical(session, stylebook_b, _TILTED, None)

    with Session(engine) as session:
        backfill_geometry_kind(session, BackfillScope(stylebook_id=stylebook_a))

    assert _kind(engine, SubstrateLocation, loc_a) == "boundary"
    assert _kind(engine, SubstrateLocation, loc_b) is None
    assert _kind(engine, SubstrateLocationCache, cache_b) is None
    assert _kind(engine, StylebookLocationCanonical, canon_a) == "boundary"
    assert _kind(engine, StylebookLocationCanonical, canon_b) is None


def _snapshot_primary(session: Session, primary_id: int) -> tuple[Any, ...]:
    from backfield_entities.geo.geometry_kind_backfill import _load_primaries

    return _load_primaries(session, {primary_id})[primary_id]


def _canonical_text(session: Session, canon_id: str) -> str:
    from sqlalchemy import Text, cast

    return session.execute(
        select(cast(StylebookLocationCanonical.__table__.c.geometry_json, Text)).where(
            StylebookLocationCanonical.__table__.c.id == canon_id
        )
    ).scalar_one()


@requires_postgres
@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda row: setattr(row, "geocode_type", "nominatim"), id="geocoder"),
        pytest.param(lambda row: setattr(row, "geometry_kind", "caller_box"), id="kind"),
        pytest.param(lambda row: setattr(row, "geometry_json", _RECTANGLE), id="geometry"),
    ],
)
def test_a_primary_change_between_read_and_update_blocks_the_copied_label(mutate: Any) -> None:
    """Finding 4: the canonical's label depends on its primary. A change to the primary after
    the read must stop the update, so a stale kind is never copied."""
    from backfield_entities.geo.geometry_kind_backfill import _canonical_guard, _guarded_update

    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        primary = _location(session, project_id, "Race Primary", _TILTED, "natural_llm_estimate")
        canon = _canonical(session, stylebook_id, _TILTED, primary)
        canon_text = _canonical_text(session, canon)
        snapshot = _snapshot_primary(session, primary)

    with Session(engine) as session:
        row = session.get(SubstrateLocation, primary)
        assert row is not None
        mutate(row)
        session.add(row)
        session.commit()

    with Session(engine) as session:
        rowcount = _guarded_update(
            session,
            StylebookLocationCanonical.__table__,
            canon,
            canon_text,
            "llm_box",
            _canonical_guard(StylebookLocationCanonical.__table__, primary, snapshot),
        )
        session.commit()
    assert rowcount == 0
    assert _kind(engine, StylebookLocationCanonical, canon) is None


@requires_postgres
def test_the_primary_guard_allows_an_update_when_the_primary_is_unchanged() -> None:
    """The guard must not block a legitimate update."""
    from backfield_entities.geo.geometry_kind_backfill import _canonical_guard, _guarded_update

    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        primary = _location(session, project_id, "Steady Primary", _TILTED, "natural_llm_estimate")
        canon = _canonical(session, stylebook_id, _TILTED, primary)
        canon_text = _canonical_text(session, canon)
        snapshot = _snapshot_primary(session, primary)
    with Session(engine) as session:
        rowcount = _guarded_update(
            session,
            StylebookLocationCanonical.__table__,
            canon,
            canon_text,
            "llm_box",
            _canonical_guard(StylebookLocationCanonical.__table__, primary, snapshot),
        )
        session.commit()
    assert rowcount == 1
    assert _kind(engine, StylebookLocationCanonical, canon) == "llm_box"


@requires_postgres
def test_a_saved_place_geocoder_change_between_read_and_update_blocks_the_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The production backfill guards a saved place on its geocoder it read.

    The hook changes the place's geocoder in another session after the backfill reads the row
    and before it writes the label. The production guard must then refuse the label. The test
    does not supply the guard itself, so removing the guard from the backfill fails it.
    """
    from backfield_entities.geo import geometry_kind_backfill as backfill_module

    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _ = _project(session, uuid4().hex[:8])
        target = _location(session, project_id, "Geocoder Race", _TILTED, "natural_llm_estimate")

    real_resolve = backfill_module.resolve_stored_kind
    changed: list[bool] = []

    def change_geocoder_after_the_read(geocode_type: Any, geometry: Any) -> Any:
        if not changed:
            changed.append(True)
            with Session(engine) as other:
                row = other.get(SubstrateLocation, target)
                assert row is not None
                row.geocode_type = "nominatim"
                other.add(row)
                other.commit()
        return real_resolve(geocode_type, geometry)

    monkeypatch.setattr(backfill_module, "resolve_stored_kind", change_geocoder_after_the_read)
    with Session(engine) as session:
        backfill_geometry_kind(session, BackfillScope(project_id=project_id))

    assert changed == [True], "the hook never ran, so no change happened between read and write"
    assert _kind(engine, SubstrateLocation, target) is None


_BBOX_RECTANGLE = {**_RECTANGLE, "bbox": [-76.7, 39.2, -76.5, 39.4]}


def _set_primary_kind(engine: Any, primary_id: int, kind: str) -> None:
    with Session(engine) as session:
        row = session.get(SubstrateLocation, primary_id)
        assert row is not None
        row.geometry_kind = kind
        session.add(row)
        session.commit()


@requires_postgres
def test_a_canonical_with_a_bbox_added_to_its_llm_primary_copies_llm_box() -> None:
    """F3: the same coordinates plus a bbox are the same shape, so the primary's llm_box is kept.

    Before the fix the whole geometry dict was compared, the bbox made the shapes differ, and
    the canonical was labeled viewport_box from its rectangle.
    """
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        primary = _location(session, project_id, "Bbox Primary", _RECTANGLE, "natural_llm_estimate")
        canon = _canonical(session, stylebook_id, _BBOX_RECTANGLE, primary)
    _set_primary_kind(engine, primary, "llm_box")

    with Session(engine) as session:
        backfill_geometry_kind(session, BackfillScope(project_id=project_id))

    assert _kind(engine, StylebookLocationCanonical, canon) == "llm_box"


def _wait_for_lock_waiter(engine: Any, marker: str, timeout: float = 10.0) -> bool:
    """True once a backend on this database waits on a lock in a statement that contains marker."""
    statement = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND pid <> pg_backend_pid() "
        "AND wait_event_type = 'Lock' AND query ILIKE :marker"
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as connection:
            if connection.execute(statement, {"marker": f"%{marker}%"}).scalar_one() > 0:
                return True
        time.sleep(0.05)
    return False


@requires_postgres
def test_a_primary_change_that_commits_during_the_canonical_update_is_raced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F2: the primary changes after the backfill read it and before its UPDATE commits.

    Schedule. The backfill reads the primary (an llm_box from an LLM geocoder). Writer C
    then holds the canonical row and changes the primary's geocoder, without committing. The
    backfill's FOR SHARE on the primary waits on C. C commits. The backfill then reads the
    changed primary, so the canonical must stay unlabeled and the row must be counted as raced.
    Under READ COMMITTED the old EXISTS guard used the statement's start snapshot, so it still
    saw the old primary and labeled the row.
    """
    import threading

    from backfield_entities.geo import geometry_kind_backfill as backfill_module

    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        primary = _location(session, project_id, "Race Guard", _TILTED, "natural_llm_estimate")
        canon = _canonical(session, stylebook_id, _TILTED, primary)
    _set_primary_kind(engine, primary, "llm_box")

    changed = threading.Event()
    waited: list[bool] = []
    errors: list[BaseException] = []

    def writer_c() -> None:
        try:
            with engine.connect() as connection:
                transaction = connection.begin()
                connection.execute(
                    StylebookLocationCanonical.__table__.update()
                    .where(StylebookLocationCanonical.__table__.c.id == canon)
                    .values(label="Held by writer C")
                )
                connection.execute(
                    SubstrateLocation.__table__.update()
                    .where(SubstrateLocation.__table__.c.id == primary)
                    .values(geocode_type="nominatim")
                )
                changed.set()
                # The backfill takes FOR SHARE on the primary before the canonical, so its
                # waiting statement is the primary read, not the canonical UPDATE.
                waited.append(_wait_for_lock_waiter(engine, "WHERE substrate_location.id"))
                transaction.commit()
        except BaseException as exc:  # surfaced by the test below
            errors.append(exc)
            changed.set()

    real_load = backfill_module._load_primaries
    writers: list[threading.Thread] = []

    def load_then_let_writer_change_the_primary(session: Any, primary_ids: set[int]) -> Any:
        loaded = real_load(session, primary_ids)
        if not writers and primary_ids:
            writer = threading.Thread(target=writer_c)
            writers.append(writer)
            writer.start()
            changed.wait(timeout=10)
        return loaded

    monkeypatch.setattr(backfill_module, "_load_primaries", load_then_let_writer_change_the_primary)
    try:
        with Session(engine) as session:
            report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))
    finally:
        # Join on every path, so a backfill failure cannot leave writer C holding its lock.
        for writer in writers:
            writer.join(timeout=15)
    assert not any(writer.is_alive() for writer in writers), "writer C did not finish"

    assert not errors, errors
    assert waited == [True], "the backfill never waited on writer C for the canonical row"
    counts = report.tables["stylebook_location_canonical"]
    assert counts.raced == 1
    assert counts.labeled == 0
    assert _kind(engine, StylebookLocationCanonical, canon) is None


@requires_postgres
def test_a_place_first_writer_does_not_deadlock_the_backfill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R1: the backfill and a place-first writer must not deadlock.

    Schedule. Writer B updates the primary and holds it, before the backfill takes its share
    lock. The backfill then takes FOR SHARE on the primary, which waits for B. B then updates the
    canonical row. The backfill has not locked the canonical yet, so B proceeds, commits, and
    the backfill follows.

    This is the order the worker link and the canonical delete use. If the backfill locked the
    canonical first, B would wait on the canonical while the backfill waited on B, and the two
    would deadlock. The hook starts B before the backfill's share lock, so a reversed order
    in the backfill helper makes this test fail.

    ``lock_timeout`` bounds every wait, so the test cannot hang. The backfill must finish
    without an error, and writer B must commit.
    """
    import threading

    from backfield_entities.geo import geometry_kind_backfill as backfill_module

    engine = make_test_engine(_DATABASE_URL, connect_args={"options": "-c lock_timeout=10s"})
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        primary = _location(session, project_id, "Deadlock Guard", _TILTED, "natural_llm_estimate")
        canon = _canonical(session, stylebook_id, _TILTED, primary)
    _set_primary_kind(engine, primary, "llm_box")

    outcome: dict[str, Any] = {}
    writers: list[threading.Thread] = []
    writer_b_has_primary = threading.Event()

    def writer_b() -> None:
        try:
            with engine.connect() as connection:
                transaction = connection.begin()
                # A column that is not a label input, so the backfill's guard still matches.
                connection.execute(
                    text(
                        "/* geometry_kind_writer_b */ UPDATE substrate_location "
                        "SET name = 'Deadlock Guard B' WHERE id = :id"
                    ),
                    {"id": primary},
                )
                writer_b_has_primary.set()
                connection.execute(
                    text(
                        "/* geometry_kind_writer_b */ UPDATE stylebook_location_canonical "
                        "SET label = 'Writer B' WHERE id = :id"
                    ),
                    {"id": canon},
                )
                transaction.commit()
                outcome["writer_b"] = "committed"
        except Exception as exc:
            outcome["writer_b"] = f"{type(exc).__name__}: {exc}"

    real_unchanged = backfill_module._primary_unchanged_under_lock

    def start_writer_then_lock_primary(session: Any, primary_id: int, primary_row: Any) -> bool:
        # Writer B takes the primary before the backfill's share lock. The backfill's lock then
        # waits on B. B's canonical update waits only if the backfill already holds the canonical.
        if not writers:
            thread = threading.Thread(target=writer_b)
            writers.append(thread)
            thread.start()
            outcome["writer_b_has_primary"] = writer_b_has_primary.wait(timeout=10)
        return real_unchanged(session, primary_id, primary_row)

    monkeypatch.setattr(
        backfill_module, "_primary_unchanged_under_lock", start_writer_then_lock_primary
    )
    errors: list[str] = []
    report = None
    try:
        with Session(engine) as session:
            report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    writers[0].join(timeout=20)

    assert not errors, errors
    assert outcome.get("writer_b") == "committed", outcome
    assert outcome.get("writer_b_has_primary") is True, outcome
    assert report is not None
    assert report.tables["stylebook_location_canonical"].labeled == 1


@requires_postgres
def test_a_writer_that_locks_two_places_between_canonical_rows_does_not_deadlock_the_backfill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lock span: each canonical's locks are released before the next canonical starts.

    Canonical 1 uses place 1, and canonical 2 uses place 2. The backfill labels canonical 1 and
    takes FOR SHARE on place 1 and FOR UPDATE on canonical 1. Before the backfill reaches
    canonical 2, writer W updates place 2, then place 1, in one transaction. That is the
    opposite order of the backfill, which takes place 1 before place 2.

    Old code (one commit per batch). The backfill still holds place 1 when W asks for it, so W
    waits. The backfill then asks for place 2, which W holds. Postgres reports a deadlock, and
    one side fails.

    New code (one commit per canonical). The backfill commits canonical 1 and releases place 1
    before W starts, so W finishes, and the backfill then labels canonical 2.

    ``lock_timeout`` bounds every wait, so the test cannot hang.
    """
    import threading

    from backfield_entities.geo import geometry_kind_backfill as backfill_module

    engine = make_test_engine(_DATABASE_URL, connect_args={"options": "-c lock_timeout=10s"})
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        place_1 = _location(session, project_id, "Span Place One", _TILTED, "natural_llm_estimate")
        place_2 = _location(session, project_id, "Span Place Two", _TILTED, "natural_llm_estimate")
        canon_1 = _canonical(session, stylebook_id, _TILTED, place_1)
        canon_2 = _canonical(session, stylebook_id, _TILTED, place_2)
    _set_primary_kind(engine, place_1, "llm_box")
    _set_primary_kind(engine, place_2, "llm_box")
    # The backfill reads canonicals in id order. Canonical ids are UUIDs, and a UUID sorts the
    # same way as its lowercase text form. The first canonical in that order is "row 1" here.
    if str(canon_1) < str(canon_2):
        first_place, second_place = place_1, place_2
    else:
        first_place, second_place = place_2, place_1

    outcome: dict[str, Any] = {}
    second_place_held = threading.Event()
    writers: list[threading.Thread] = []

    def writer_w() -> None:
        # Only the name changes. The name is not a label input, so the guard does not race.
        try:
            with engine.connect() as connection:
                transaction = connection.begin()
                connection.execute(
                    text(
                        "/* geometry_kind_span_writer */ UPDATE substrate_location "
                        "SET name = 'Span writer second' WHERE id = :id"
                    ),
                    {"id": second_place},
                )
                second_place_held.set()
                connection.execute(
                    text(
                        "/* geometry_kind_span_writer */ UPDATE substrate_location "
                        "SET name = 'Span writer first' WHERE id = :id"
                    ),
                    {"id": first_place},
                )
                transaction.commit()
                outcome["writer"] = "committed"
        except Exception as exc:
            outcome["writer"] = f"{type(exc).__name__}: {exc}"
        finally:
            second_place_held.set()

    real_unchanged = backfill_module._primary_unchanged_under_lock
    calls: list[int] = []

    def unchanged_then_start_writer_before_row_2(
        session: Any, primary_id: int, primary_row: Any
    ) -> bool:
        calls.append(primary_id)
        if len(calls) == 2:
            # The second call is the second canonical's primary lock. The backfill has already
            # locked the first place (and, on old code, still holds it).
            thread = threading.Thread(target=writer_w)
            writers.append(thread)
            thread.start()
            second_place_held.wait(timeout=10)
            outcome["writer_waited_on_first_place"] = _wait_for_lock_waiter(
                engine, "geometry_kind_span_writer", timeout=5
            )
        return real_unchanged(session, primary_id, primary_row)

    monkeypatch.setattr(
        backfill_module, "_primary_unchanged_under_lock", unchanged_then_start_writer_before_row_2
    )
    errors: list[str] = []
    report = None
    try:
        with Session(engine) as session:
            report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    writers[0].join(timeout=20)

    assert not writers[0].is_alive(), outcome
    assert not errors, (errors, outcome)
    assert outcome.get("writer") == "committed", outcome
    assert report is not None
    assert report.tables["stylebook_location_canonical"].labeled == 2
    assert _kind(engine, StylebookLocationCanonical, canon_1) == "llm_box"
    assert _kind(engine, StylebookLocationCanonical, canon_2) == "llm_box"


@requires_postgres
def test_canonical_counts_for_labeled_raced_and_skipped_rows_across_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Counts: labeled, raced, and skipped_no_kind keep their meaning across batch boundaries.

    Three canonicals, batch size 2, so the run crosses a batch boundary. One canonical is
    labeled. One has its primary's guard fail (raced). One has no geometry (skipped_no_kind).
    """
    from backfield_entities.geo import geometry_kind_backfill as backfill_module

    monkeypatch.setattr(backfill_module, "BACKFILL_BATCH_SIZE", 2)
    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        place_ok = _location(session, project_id, "Count Ok", _TILTED, "natural_llm_estimate")
        place_raced = _location(session, project_id, "Count Raced", _TILTED, "natural_llm_estimate")
        place_none = _location(session, project_id, "Count None", _TILTED, "natural_llm_estimate")
        canon_ok = _canonical(session, stylebook_id, _TILTED, place_ok)
        canon_raced = _canonical(session, stylebook_id, _TILTED, place_raced)
        canon_none = _canonical(session, stylebook_id, _TILTED, place_none)
        row = session.get(StylebookLocationCanonical, canon_none)
        assert row is not None
        row.geometry_json = None
        row.geometry = None
        row.geometry_type = None
        session.add(row)
        session.commit()
    for primary in (place_ok, place_raced, place_none):
        _set_primary_kind(engine, primary, "llm_box")

    real_unchanged = backfill_module._primary_unchanged_under_lock

    def unchanged_except_raced(session: Any, primary_id: int, primary_row: Any) -> bool:
        if primary_id == place_raced:
            return False
        return real_unchanged(session, primary_id, primary_row)

    monkeypatch.setattr(backfill_module, "_primary_unchanged_under_lock", unchanged_except_raced)
    with Session(engine) as session:
        report = backfill_geometry_kind(session, BackfillScope(project_id=project_id))

    counts = report.tables["stylebook_location_canonical"]
    assert counts.labeled == 1
    assert counts.by_kind == {"llm_box": 1}
    assert counts.raced == 1
    assert counts.skipped_no_kind == 1
    assert _kind(engine, StylebookLocationCanonical, canon_ok) == "llm_box"
    assert _kind(engine, StylebookLocationCanonical, canon_raced) is None
    assert _kind(engine, StylebookLocationCanonical, canon_none) is None


@requires_postgres
def test_a_merge_that_gets_a_late_place_does_not_deadlock_the_backfill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The primary place of the surviving record is linked to the other record during the merge.

    The merge has the surviving record by then, and it still has to lock the place. The backfill
    must not hold the place while it waits for the record.
    """
    import threading

    from backfield_entities.entities.location import merge as merge_module
    from backfield_entities.entities.location.persist import create_standalone_canonical

    engine = make_test_engine(_DATABASE_URL, connect_args={"options": "-c lock_timeout=10s"})
    with Session(engine) as session:
        project_id, stylebook_id = _project(session, uuid4().hex[:8])
        place = _location(session, project_id, "Late Place", _TILTED, "nominatim")
        target = _canonical(session, stylebook_id, _TILTED, place)
        other_record = create_standalone_canonical(session, stylebook_id=stylebook_id, label="S")
        assign_geojson_geometry(session, other_record, _RECTANGLE)
        source = str(other_record.id)
        project = session.get(BackfieldProject, project_id)
        assert project is not None
        organization_id = int(project.organization_id)
        session.commit()

    outcome: list[str] = []

    def backfill() -> None:
        try:
            with Session(engine) as session:
                session.execute(text("SET application_name = 'late_place_backfill'"))
                backfill_geometry_kind(session, BackfillScope(stylebook_id=stylebook_id))
            outcome.append("done")
        except Exception as exc:
            outcome.append(f"{type(exc).__name__}: {exc}")

    thread = threading.Thread(target=backfill)
    real = merge_module.rewire_connections_for_canonical_merge

    def link_the_place_and_start_the_backfill(*args: Any, **kwargs: Any) -> Any:
        with Session(engine) as other:
            late = other.get(SubstrateLocation, place)
            assert late is not None
            late.stylebook_location_canonical_id = source
            late.geometry_kind = "boundary"
            late.canonical_link_status = "linked"
            other.add(late)
            other.commit()
        thread.start()
        blocked = text(
            "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'late_place_backfill' "
            "AND wait_event_type = 'Lock'"
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with engine.connect() as connection:
                if connection.execute(blocked).scalar_one():
                    return real(*args, **kwargs)
            time.sleep(0.02)
        raise AssertionError("the backfill did not wait")

    monkeypatch.setattr(
        merge_module,
        "rewire_connections_for_canonical_merge",
        link_the_place_and_start_the_backfill,
    )
    with Session(engine) as session:
        result = merge_module.merge_location_canonical_into(
            session,
            stylebook_id=stylebook_id,
            organization_id=organization_id,
            source_canonical_id=source,
            target_canonical_id=target,
            geometry_winner="source",  # so the merge has written the surviving record
        )
        session.commit()
    thread.join(timeout=20)
    assert (outcome, result.relinked_substrate_count) == (["done"], 1)
    assert _kind(engine, StylebookLocationCanonical, target) == "viewport_box"  # of the source


@requires_postgres
def test_an_older_database_stops_the_backfill_before_the_first_write(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from backfield_entities.geo import geometry_kind_backfill as backfill_module

    engine = make_test_engine(_DATABASE_URL)
    with Session(engine) as session:
        project_id, _stylebook_id = _project(session, uuid4().hex[:8])
        place = _location(session, project_id, "Old Database", _TILTED, "nominatim")

    with engine.connect() as connection:
        transaction = connection.begin()
        # As before the migration. The cache is the second table, and each batch commits.
        connection.execute(text("ALTER TABLE substrate_location_cache DROP COLUMN boundary_id"))
        monkeypatch.setattr(backfill_module, "create_direct_engine", lambda: connection)
        monkeypatch.setattr(
            backfill_module,
            "Session",
            lambda bind: Session(bind, join_transaction_mode="create_savepoint"),
        )
        status = backfill_module.main()
        kind = connection.execute(
            text("SELECT geometry_kind FROM substrate_location WHERE id = :id"), {"id": place}
        ).scalar_one()
        transaction.rollback()
    assert (status, kind) == (1, None)
    assert "banner_010_cache_boundary" in capsys.readouterr().err
