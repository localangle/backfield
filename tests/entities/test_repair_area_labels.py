"""Repair of neighborhood and region rows saved with a city-level name."""

from __future__ import annotations

import itertools

from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    Stylebook,
    StylebookLocationAlias,
    StylebookLocationCanonical,
    SubstrateLocation,
)
from backfield_entities.entities.location.repair_area_labels import (
    area_label_from_components,
    repair_area_location_labels,
)
from sqlmodel import Session, SQLModel, create_engine, select

from tests.project_helpers import project_ownership_fields

_fingerprints = itertools.count(1)


def _seed(session: Session) -> tuple[int, int]:
    org = BackfieldOrganization(name="Org", slug="org-area-repair")
    session.add(org)
    session.commit()
    session.refresh(org)
    oid = int(org.id)  # type: ignore[arg-type]
    sb = Stylebook(organization_id=oid, slug="default", name="Default", is_default=True)
    session.add(sb)
    session.commit()
    session.refresh(sb)
    proj = BackfieldProject(
        **project_ownership_fields(session, oid),
        name="Demo",
        slug="demo-area-repair",
        organization_id=oid,
    )
    session.add(proj)
    session.commit()
    session.refresh(proj)
    return int(sb.id), int(proj.id)  # type: ignore[arg-type]


def _canonical(session: Session, sb_id: int, label: str, slug: str) -> StylebookLocationCanonical:
    canon = StylebookLocationCanonical(
        stylebook_id=sb_id, label=label, slug=slug, location_type="region_city"
    )
    session.add(canon)
    session.flush()
    session.add(
        StylebookLocationAlias(
            location_canonical_id=str(canon.id),
            alias_text=label,
            normalized_alias=label.lower(),
            provenance="substrate_ingest",
        )
    )
    session.flush()
    return canon


def _mislabeled_row(
    session: Session,
    project_id: int,
    *,
    area: str,
    canonical_id: str | None,
    external_id: str | None = None,
    location_type: str = "region_city",
) -> SubstrateLocation:
    row = SubstrateLocation(
        project_id=project_id,
        name="Chicago, IL",
        normalized_name="chicago, il",
        location_type=location_type,
        external_id=external_id,
        identity_fingerprint=f"fp-{next(_fingerprints)}",
        canonical_link_status="linked" if canonical_id else "pending",
        stylebook_location_canonical_id=canonical_id,
        source_details_json={
            "place_extract_components": {
                "neighborhood": area,
                "city": "Chicago",
                "state": {"name": "Illinois", "abbr": "IL"},
            }
        },
    )
    session.add(row)
    session.flush()
    return row


def _session() -> Session:
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def test_label_is_built_only_for_city_level_names_with_a_named_area() -> None:
    comps = {"neighborhood": "Pilsen", "city": "Chicago", "state": {"abbr": "il"}}
    city_named = SubstrateLocation(project_id=1, name="Chicago, IL", normalized_name="x")
    assert area_label_from_components(city_named, components=comps) == "Pilsen, Chicago, IL"

    correct = SubstrateLocation(project_id=1, name="Pilsen, Chicago, IL", normalized_name="x")
    assert area_label_from_components(correct, components=comps) is None
    assert area_label_from_components(city_named, components={**comps, "neighborhood": ""}) is None
    assert (
        area_label_from_components(city_named, components={**comps, "neighborhood": "Chicago"})
        is None
    )


def test_rows_move_off_the_city_canonical_to_their_own_areas_and_dry_run_changes_nothing() -> None:
    with _session() as session:
        sb_id, project_id = _seed(session)
        mega = _canonical(session, sb_id, "Chicago, IL", "chicago-il")
        west = _canonical(session, sb_id, "West Side, Chicago, IL", "west-side-chicago-il")
        resolved = _mislabeled_row(
            session,
            project_id,
            area="West Side",
            canonical_id=str(mega.id),
            external_id=f"stylebook:{west.id}:chicago-il",
        )
        same_label = _mislabeled_row(
            session, project_id, area="West Side", canonical_id=str(mega.id)
        )
        brand_new = _mislabeled_row(session, project_id, area="Pilsen", canonical_id=str(mega.id))
        pending = _mislabeled_row(session, project_id, area="Uptown", canonical_id=None)
        mega_id, west_id = str(mega.id), str(west.id)
        session.commit()

        dry = repair_area_location_labels(session, dry_run=True)
        assert dry.action_counts() == {
            "move_to_stylebook_match": 1,
            "move_to_matching_label": 1,
            "create_canonical": 1,
            "rename_only": 1,
        }
        session.expire_all()
        assert session.get(SubstrateLocation, resolved.id).name == "Chicago, IL"  # type: ignore[union-attr]
        assert len(session.exec(select(StylebookLocationCanonical)).all()) == 2

        applied = repair_area_location_labels(session, dry_run=False)
        session.commit()
        assert applied.action_counts() == dry.action_counts()
        session.expire_all()

        assert (
            session.get(SubstrateLocation, resolved.id).stylebook_location_canonical_id == west_id
        )  # type: ignore[union-attr]
        assert (
            session.get(SubstrateLocation, same_label.id).stylebook_location_canonical_id == west_id
        )  # type: ignore[union-attr]
        assert session.get(SubstrateLocation, resolved.id).name == "West Side, Chicago, IL"  # type: ignore[union-attr]

        pilsen = session.get(SubstrateLocation, brand_new.id)
        assert pilsen.name == "Pilsen, Chicago, IL"  # type: ignore[union-attr]
        new_canonical = session.get(
            StylebookLocationCanonical,
            pilsen.stylebook_location_canonical_id,  # type: ignore[union-attr]
        )
        assert new_canonical.label == "Pilsen, Chicago, IL"  # type: ignore[union-attr]

        uptown = session.get(SubstrateLocation, pending.id)
        assert uptown.name == "Uptown, Chicago, IL"  # type: ignore[union-attr]
        assert uptown.stylebook_location_canonical_id is None  # type: ignore[union-attr]

        # Nothing is left on the city canonical, so the empty one is removed.
        assert session.get(StylebookLocationCanonical, mega_id) is None
        assert applied.pruned_canonical_count == 1


def test_city_canonical_with_other_rows_is_kept_and_second_run_is_a_no_op() -> None:
    with _session() as session:
        sb_id, project_id = _seed(session)
        city = _canonical(session, sb_id, "Chicago, IL", "chicago-il")
        _mislabeled_row(session, project_id, area="Pilsen", canonical_id=str(city.id))
        genuine_city_row = SubstrateLocation(
            project_id=project_id,
            name="Chicago, IL",
            normalized_name="chicago, il",
            location_type="region_city",
            identity_fingerprint="fp-city",
            canonical_link_status="linked",
            stylebook_location_canonical_id=str(city.id),
        )
        session.add(genuine_city_row)
        session.commit()
        city_id = str(city.id)

        repair_area_location_labels(session, dry_run=False)
        session.commit()
        assert session.get(StylebookLocationCanonical, city_id) is not None
        assert session.get(SubstrateLocation, genuine_city_row.id).name == "Chicago, IL"  # type: ignore[union-attr]

        again = repair_area_location_labels(session, dry_run=False)
        assert again.repairs == []


def test_duplicate_label_matches_send_the_row_to_the_busier_canonical() -> None:
    with _session() as session:
        sb_id, project_id = _seed(session)
        city = _canonical(session, sb_id, "Chicago, IL", "chicago-il")
        quiet = _canonical(session, sb_id, "Pilsen, Chicago, IL", "pilsen-1")
        busy = _canonical(session, sb_id, "Pilsen, Chicago, IL", "pilsen-2")
        existing = SubstrateLocation(
            project_id=project_id,
            name="Pilsen, Chicago, IL",
            normalized_name="pilsen, chicago, il",
            location_type="region_city",
            identity_fingerprint="fp-existing",
            canonical_link_status="linked",
            stylebook_location_canonical_id=str(busy.id),
        )
        session.add(existing)
        row = _mislabeled_row(session, project_id, area="Pilsen", canonical_id=str(city.id))
        session.commit()
        assert quiet.id != busy.id

        result = repair_area_location_labels(session, dry_run=False)
        session.commit()
        assert result.action_counts() == {"move_to_matching_label": 1}
        session.expire_all()
        assert session.get(SubstrateLocation, row.id).stylebook_location_canonical_id == str(  # type: ignore[union-attr]
            busy.id
        )
