"""Sync link commit gate and trusted-alias quarantine."""

from __future__ import annotations

import pytest
from backfield_db import (
    BackfieldOrganization,
    BackfieldProject,
    Stylebook,
    StylebookLocationAlias,
    StylebookLocationCanonical,
    StylebookOrganizationAlias,
    StylebookOrganizationCanonical,
    StylebookPersonAlias,
    StylebookPersonCanonical,
    SubstrateLocation,
    SubstrateOrganization,
    SubstratePerson,
)
from backfield_entities.canonical.link_commit_gate import (
    LINK_GATE_VETO_RETAINED_CODE,
    VETO_CANONICAL_INACTIVE,
    VETO_CANONICAL_MISSING,
    VETO_CANONICAL_SELF_INCONSISTENT,
    VETO_CONTENT_SANITY_BLOCKED,
    VETO_CONTENT_UNCONFIRMED,
    VETO_JURISDICTION_MISMATCH,
    VETO_OBVIOUS_NAME_MISMATCH,
    coerce_blocked_link_plan,
    retain_link_after_veto,
    sync_link_commit_blocked,
)
from backfield_entities.canonical.plan_types import (
    CanonicalPersistDecision,
    CanonicalPersistPlan,
    unconfirmed_link_canonical_id,
)
from backfield_entities.entities.location.persist import (
    apply_canonical_persist_plan as apply_location_plan,
)
from backfield_entities.entities.location.persist import (
    apply_canonical_persist_plan_review_only as apply_location_plan_review_only,
)
from backfield_entities.entities.location.persist import refresh_aliases_for_linked_location
from backfield_entities.entities.organization.persist import (
    apply_canonical_persist_plan as apply_organization_plan,
)
from backfield_entities.entities.organization.recall import (
    canonical_ids_from_organization_name_keys,
)
from backfield_entities.entities.person.persist import (
    apply_canonical_persist_plan as apply_person_plan,
)
from backfield_entities.entities.person.persist import (
    apply_canonical_persist_plan_review_only as apply_person_plan_review_only,
)
from backfield_entities.entities.person.recall import canonical_ids_from_person_name_keys
from backfield_entities.entities.person.types import normalize_person_text
from sqlmodel import Session, SQLModel, create_engine, select

from tests.project_helpers import project_ownership_fields


def _engine():
    engine = create_engine("sqlite://", echo=False)
    SQLModel.metadata.create_all(engine)
    return engine


def _seed_stylebook(session: Session) -> tuple[int, int]:
    org = BackfieldOrganization(name="Org", slug="org-link-commit-gate")
    session.add(org)
    session.commit()
    session.refresh(org)
    oid = int(org.id)  # type: ignore[arg-type]
    sb = Stylebook(
        organization_id=oid,
        slug="default",
        name="Default",
        is_default=True,
    )
    session.add(sb)
    session.commit()
    session.refresh(sb)
    proj = BackfieldProject(
        **project_ownership_fields(session, oid),
        name="Demo",
        slug="demo-link-commit-gate",
        organization_id=oid,
    )
    session.add(proj)
    session.commit()
    session.refresh(proj)
    return int(sb.id), int(proj.id)  # type: ignore[arg-type]


def test_sync_gate_blocks_kam_jones_to_tre_jones() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canon = StylebookPersonCanonical(
            stylebook_id=sb_id,
            label="Tre Jones",
            slug="tre-jones",
        )
        session.add(canon)
        session.flush()
        person = SubstratePerson(
            project_id=project_id,
            name="Kam Jones",
            normalized_name=normalize_person_text("Kam Jones"),
            canonical_link_status="pending",
        )
        session.add(person)
        session.commit()
        assert canon.id is not None

        veto = sync_link_commit_blocked(
            session,
            entity_type="person",
            substrate_row=person,
            canonical_id=str(canon.id),
            stylebook_id=sb_id,
        )
        assert veto == VETO_OBVIOUS_NAME_MISMATCH

        coerced = coerce_blocked_link_plan(
            CanonicalPersistPlan(
                decision=CanonicalPersistDecision.LINK_EXISTING,
                existing_canonical_id=str(canon.id),
            ),
            entity_type="person",
            substrate_row=person,
            veto_code=veto,
        )
        assert coerced.decision == CanonicalPersistDecision.MATERIALIZE_NEW
        assert any(
            isinstance(r, dict) and r.get("code") == "sync_link_commit_veto"
            for r in coerced.resolution_reasons
        )


def test_sync_gate_blocks_university_of_maryland_to_umn_duluth() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canon = StylebookOrganizationCanonical(
            stylebook_id=sb_id,
            label="University of Minnesota Duluth",
            slug="university-of-minnesota-duluth",
            organization_type="school",
        )
        session.add(canon)
        session.flush()
        org = SubstrateOrganization(
            project_id=project_id,
            name="University of Maryland",
            normalized_name="university of maryland",
            organization_type="school",
            canonical_link_status="pending",
        )
        session.add(org)
        session.commit()
        assert canon.id is not None

        veto = sync_link_commit_blocked(
            session,
            entity_type="organization",
            substrate_row=org,
            canonical_id=str(canon.id),
            stylebook_id=sb_id,
        )
        assert veto == VETO_OBVIOUS_NAME_MISMATCH


def test_inactive_people_and_organizations_are_not_recalled_or_linked() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        person_canonical = StylebookPersonCanonical(
            stylebook_id=sb_id,
            label="Jane Doe",
            slug="inactive-jane-doe",
            status="inactive",
        )
        organization_canonical = StylebookOrganizationCanonical(
            stylebook_id=sb_id,
            label="Example Foundation",
            slug="inactive-example-foundation",
            organization_type="nonprofit",
            status="inactive",
        )
        session.add_all((person_canonical, organization_canonical))
        session.flush()
        session.add_all(
            (
                StylebookPersonAlias(
                    person_canonical_id=str(person_canonical.id),
                    alias_text="Jane Doe",
                    normalized_alias=normalize_person_text("Jane Doe"),
                    provenance="stylebook_ui_accept",
                    suppressed=False,
                ),
                StylebookOrganizationAlias(
                    organization_canonical_id=str(organization_canonical.id),
                    alias_text="Example Foundation",
                    normalized_alias="example foundation",
                    provenance="stylebook_ui_accept",
                    suppressed=False,
                ),
            )
        )
        person = SubstratePerson(
            project_id=project_id,
            name="Jane Doe",
            normalized_name=normalize_person_text("Jane Doe"),
        )
        organization = SubstrateOrganization(
            project_id=project_id,
            name="Example Foundation",
            normalized_name="example foundation",
            organization_type="nonprofit",
        )
        session.add_all((person, organization))
        session.commit()

        assert (
            canonical_ids_from_person_name_keys(
                session,
                stylebook_id=sb_id,
                name_or_norm="Jane Doe",
            )
            == []
        )
        assert (
            canonical_ids_from_organization_name_keys(
                session,
                stylebook_id=sb_id,
                name_or_norm="Example Foundation",
            )
            == []
        )
        assert (
            sync_link_commit_blocked(
                session,
                entity_type="person",
                substrate_row=person,
                canonical_id=str(person_canonical.id),
                stylebook_id=sb_id,
            )
            == VETO_CANONICAL_INACTIVE
        )
        assert (
            sync_link_commit_blocked(
                session,
                entity_type="organization",
                substrate_row=organization,
                canonical_id=str(organization_canonical.id),
                stylebook_id=sb_id,
            )
            == VETO_CANONICAL_INACTIVE
        )


@pytest.mark.parametrize(
    ("case", "expected_veto"),
    [
        ("inactive", VETO_CANONICAL_INACTIVE),
        ("geometry_mismatch", VETO_CANONICAL_SELF_INCONSISTENT),
        ("jurisdiction_mismatch", VETO_CANONICAL_SELF_INCONSISTENT),
        ("named_poi_contradiction", VETO_CANONICAL_SELF_INCONSISTENT),
        ("consistent", None),
    ],
)
def test_location_commit_gate_revalidates_canonical_self_consistency(
    case: str,
    expected_veto: str | None,
) -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canonical = StylebookLocationCanonical(
            stylebook_id=sb_id,
            label="Harbor Arts Center, Chicago, IL",
            slug=f"harbor-arts-{case}",
            location_type="place",
            country_code="US",
            subdivision_code="IL",
            status="inactive" if case == "inactive" else "active",
            formatted_address=(
                "Harbor Arts Center, Chicago, IN, USA"
                if case == "jurisdiction_mismatch"
                else "Other Pavilion, Chicago, IL, USA"
                if case == "named_poi_contradiction"
                else "Harbor Arts Center, Chicago, IL, USA"
            ),
            geometry_type="Polygon" if case == "geometry_mismatch" else "Point",
            geometry_json={"type": "Point", "coordinates": [-87.6, 41.9]},
        )
        session.add(canonical)
        session.flush()
        location = SubstrateLocation(
            project_id=project_id,
            name="Harbor Arts Center, Chicago, IL",
            normalized_name="harbor arts center, chicago, il",
            location_type="place",
            status="resolved",
            canonical_link_status="pending",
            formatted_address="Harbor Arts Center, Chicago, IL, USA",
            geometry_type="Point",
            geometry_json={"type": "Point", "coordinates": [-87.6, 41.9]},
            source_details_json={
                "place_extract_components": {
                    "place": {"name": "Harbor Arts Center"},
                    "city": "Chicago",
                    "state": {"abbr": "IL"},
                    "country": {"abbr": "US"},
                }
            },
        )
        session.add(location)
        session.commit()

        veto = sync_link_commit_blocked(
            session,
            entity_type="location",
            substrate_row=location,
            canonical_id=str(canonical.id),
            stylebook_id=sb_id,
            entry={"components": location.source_details_json["place_extract_components"]},
        )
        assert veto == expected_veto


@pytest.mark.parametrize(
    ("alias_provenance", "include_corroborating_evidence"),
    [
        ("stylebook_cleanup_merge", False),
        ("substrate_ingest", True),
    ],
)
def test_location_commit_gate_accepts_confirmed_identity_with_different_name_head(
    alias_provenance: str,
    include_corroborating_evidence: bool,
) -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canonical = StylebookLocationCanonical(
            stylebook_id=sb_id,
            label="Adlai E. Stevenson High School, Lincolnshire, IL",
            slug="adlai-e-stevenson-high-school",
            location_type="place",
            country_code="US",
            subdivision_code="IL",
            status="active",
            formatted_address="1 Stevenson Dr, Lincolnshire, IL 60069, USA",
            geometry_type="Point",
            geometry_json={"type": "Point", "coordinates": [-87.91, 42.19]},
        )
        session.add(canonical)
        session.flush()
        session.add(
            StylebookLocationAlias(
                location_canonical_id=str(canonical.id),
                alias_text="Stevenson High School, Lincolnshire, IL",
                normalized_alias="stevenson high school, lincolnshire, il",
                provenance=alias_provenance,
                suppressed=False,
            )
        )
        location = SubstrateLocation(
            project_id=project_id,
            name="Stevenson High School, Lincolnshire, IL",
            normalized_name="stevenson high school, lincolnshire, il",
            location_type="place",
            canonical_link_status="pending",
            formatted_address=(
                "1 Stevenson Dr, Lincolnshire, IL 60069, USA"
                if include_corroborating_evidence
                else None
            ),
            geometry_type="Point" if include_corroborating_evidence else None,
            geometry_json=(
                {"type": "Point", "coordinates": [-87.91, 42.19]}
                if include_corroborating_evidence
                else None
            ),
            source_details_json={
                "place_extract_components": {
                    "place": {"name": "Stevenson High School"},
                    "city": "Lincolnshire",
                    "state": {"abbr": "IL"},
                    "country": {"abbr": "US"},
                }
            },
        )
        session.add(location)
        session.commit()

        assert (
            sync_link_commit_blocked(
                session,
                entity_type="location",
                substrate_row=location,
                canonical_id=str(canonical.id),
                stylebook_id=sb_id,
                entry={"components": location.source_details_json["place_extract_components"]},
            )
            is None
        )


def test_linked_location_refresh_revalidates_parent_child_identity() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        parent = StylebookLocationCanonical(
            stylebook_id=sb_id,
            label="Harbor Arts Center, Chicago, IL",
            slug="harbor-arts-parent",
            location_type="place",
            country_code="US",
            subdivision_code="IL",
            status="active",
            formatted_address="Harbor Arts Center, Chicago, IL, USA",
            geometry_type="Point",
            geometry_json={"type": "Point", "coordinates": [-87.6, 41.9]},
        )
        session.add(parent)
        session.flush()
        child = SubstrateLocation(
            project_id=project_id,
            name="Harbor Arts Center Annex, Chicago, IL",
            normalized_name="harbor arts center annex, chicago, il",
            location_type="place",
            status="resolved",
            canonical_link_status="linked",
            stylebook_location_canonical_id=str(parent.id),
            formatted_address="Harbor Arts Center Annex, Chicago, IL, USA",
            geometry_type="Point",
            geometry_json={"type": "Point", "coordinates": [-87.6, 41.9]},
            source_details_json={
                "place_extract_components": {
                    "place": {"name": "Harbor Arts Center Annex"},
                    "city": "Chicago",
                    "state": {"abbr": "IL"},
                    "country": {"abbr": "US"},
                }
            },
        )
        session.add(child)
        session.commit()

        refresh_aliases_for_linked_location(
            session,
            stylebook_id=sb_id,
            location=child,
        )
        session.flush()
        aliases = session.exec(
            select(StylebookLocationAlias).where(
                StylebookLocationAlias.location_canonical_id == str(parent.id)
            )
        ).all()
        assert aliases == []


def test_trusted_alias_only_excludes_substrate_ingest_person_alias() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, _project_id = _seed_stylebook(session)
        canon = StylebookPersonCanonical(
            stylebook_id=sb_id,
            label="Tre Jones",
            slug="tre-jones-alias",
        )
        session.add(canon)
        session.flush()
        assert canon.id is not None
        session.add(
            StylebookPersonAlias(
                person_canonical_id=str(canon.id),
                alias_text="Kam Jones",
                normalized_alias=normalize_person_text("Kam Jones"),
                provenance="substrate_ingest",
                suppressed=False,
            )
        )
        session.commit()

        untrusted = canonical_ids_from_person_name_keys(
            session,
            stylebook_id=sb_id,
            name_or_norm="Kam Jones",
            trusted_alias_only=False,
        )
        trusted = canonical_ids_from_person_name_keys(
            session,
            stylebook_id=sb_id,
            name_or_norm="Kam Jones",
            trusted_alias_only=True,
        )
        assert untrusted == [str(canon.id)]
        assert trusted == []


def test_trusted_alias_only_keeps_editorial_organization_alias() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, _project_id = _seed_stylebook(session)
        canon = StylebookOrganizationCanonical(
            stylebook_id=sb_id,
            label="University of Minnesota Duluth",
            slug="umd-editorial",
            organization_type="school",
        )
        session.add(canon)
        session.flush()
        assert canon.id is not None
        session.add(
            StylebookOrganizationAlias(
                organization_canonical_id=str(canon.id),
                alias_text="UMD",
                normalized_alias="umd",
                provenance="stylebook_ui_accept",
                suppressed=False,
            )
        )
        session.commit()

        trusted = canonical_ids_from_organization_name_keys(
            session,
            stylebook_id=sb_id,
            name_or_norm="UMD",
            trusted_alias_only=True,
        )
        assert trusted == [str(canon.id)]


def _venue_with_street_number_in_article(
    session: Session,
    *,
    stylebook_id: int,
    project_id: int,
) -> tuple[StylebookLocationCanonical, SubstrateLocation]:
    """A venue the geocoder found by name, while the article also gave a street number."""
    canonical = StylebookLocationCanonical(
        stylebook_id=stylebook_id,
        label="Bottom Lounge, Chicago, IL",
        slug="bottom-lounge",
        location_type="place",
        country_code="US",
        subdivision_code="IL",
        status="active",
        formatted_address="Bottom Lounge, West Side, Chicago, IL, USA",
        geometry_type="Point",
        geometry_json={"type": "Point", "coordinates": [-87.66, 41.88]},
    )
    session.add(canonical)
    session.flush()
    location = SubstrateLocation(
        project_id=project_id,
        name="Bottom Lounge, Chicago, IL",
        normalized_name="bottom lounge, chicago, il",
        location_type="place",
        status="resolved",
        canonical_link_status="linked",
        stylebook_location_canonical_id=str(canonical.id),
        formatted_address="Bottom Lounge, West Side, Chicago, IL, USA",
        geometry_type="Point",
        geometry_json={"type": "Point", "coordinates": [-87.66, 41.88]},
        source_details_json={
            "place_extract_components": {
                "place": {"name": "Bottom Lounge"},
                "address": "1375 W. Lake St.",
                "city": "Chicago",
                "state": {"abbr": "IL"},
                "country": {"abbr": "US"},
            }
        },
    )
    session.add(location)
    session.commit()
    return canonical, location


def test_existing_venue_link_does_not_require_the_article_street_number() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canonical, location = _venue_with_street_number_in_article(
            session, stylebook_id=sb_id, project_id=project_id
        )
        common = {
            "entity_type": "location",
            "substrate_row": location,
            "canonical_id": str(canonical.id),
            "stylebook_id": sb_id,
        }

        # A new link still needs the street number, so same-name branches stay apart.
        assert sync_link_commit_blocked(session, **common) == VETO_CONTENT_UNCONFIRMED
        # A link ingest already made is only re-checked for the venue name.
        assert sync_link_commit_blocked(session, **common, existing_link=True) is None


def test_existing_venue_link_still_blocked_when_names_differ() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canonical, location = _venue_with_street_number_in_article(
            session, stylebook_id=sb_id, project_id=project_id
        )
        location.name = "Empty Bottle, Chicago, IL"
        location.normalized_name = "empty bottle, chicago, il"
        session.add(location)
        session.commit()

        assert (
            sync_link_commit_blocked(
                session,
                entity_type="location",
                substrate_row=location,
                canonical_id=str(canonical.id),
                stylebook_id=sb_id,
                existing_link=True,
            )
            is not None
        )


def test_retain_link_after_veto_keeps_same_name_link_and_records_reason_once() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canonical, location = _venue_with_street_number_in_article(
            session, stylebook_id=sb_id, project_id=project_id
        )
        location.canonical_review_reasons_json = [{"code": "linked_exact_identity"}]
        kwargs = {
            "entity_type": "location",
            "substrate_row": location,
            "canonical_id": str(canonical.id),
            "veto_code": VETO_CONTENT_SANITY_BLOCKED,
        }

        assert retain_link_after_veto(session, **kwargs)
        assert retain_link_after_veto(session, **kwargs)

        assert location.canonical_review_reasons_json == [
            {"code": "linked_exact_identity"},
            {"code": LINK_GATE_VETO_RETAINED_CODE, "veto_code": VETO_CONTENT_SANITY_BLOCKED},
        ]


def test_retain_link_after_veto_refuses_broken_or_mismatched_links() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canonical, location = _venue_with_street_number_in_article(
            session, stylebook_id=sb_id, project_id=project_id
        )
        common = {
            "entity_type": "location",
            "substrate_row": location,
            "canonical_id": str(canonical.id),
        }

        # A link to a missing or inactive canonical is broken and must be re-planned.
        assert not retain_link_after_veto(session, **common, veto_code=VETO_CANONICAL_MISSING)
        assert not retain_link_after_veto(session, **common, veto_code=VETO_CANONICAL_INACTIVE)
        # A link whose names differ is a corrupted link, not the row's own canonical.
        location.name = "Empty Bottle, Chicago, IL"
        assert not retain_link_after_veto(session, **common, veto_code=VETO_CONTENT_SANITY_BLOCKED)
        assert location.canonical_review_reasons_json is None


def test_persist_plans_never_overwrite_an_existing_link() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        location_canonical, location = _venue_with_street_number_in_article(
            session, stylebook_id=sb_id, project_id=project_id
        )
        person_canonical = StylebookPersonCanonical(
            stylebook_id=sb_id, label="Jane Doe", slug="jane-doe"
        )
        organization_canonical = StylebookOrganizationCanonical(
            stylebook_id=sb_id,
            label="Example Foundation",
            slug="example-foundation",
            organization_type="nonprofit",
        )
        session.add_all((person_canonical, organization_canonical))
        session.flush()
        person = SubstratePerson(
            project_id=project_id,
            name="Jane Doe",
            normalized_name="jane doe",
            canonical_link_status="linked",
            stylebook_person_canonical_id=str(person_canonical.id),
        )
        organization = SubstrateOrganization(
            project_id=project_id,
            name="Example Foundation",
            normalized_name="example foundation",
            organization_type="nonprofit",
            canonical_link_status="linked",
            stylebook_organization_canonical_id=str(organization_canonical.id),
        )
        session.add_all((person, organization))
        session.commit()
        materialize = CanonicalPersistPlan(decision=CanonicalPersistDecision.MATERIALIZE_NEW)
        defer = CanonicalPersistPlan(decision=CanonicalPersistDecision.DEFER)

        apply_location_plan(
            session,
            stylebook_id=sb_id,
            location=location,
            plan=materialize,
            places_bucket="resolved",
            auto_apply_canonicalization=True,
        )
        apply_location_plan_review_only(
            session, stylebook_id=sb_id, location=location, plan=defer, places_bucket="resolved"
        )
        apply_person_plan(
            session, stylebook_id=sb_id, person=person, plan=materialize, people_bucket="resolved"
        )
        apply_organization_plan(
            session,
            stylebook_id=sb_id,
            organization=organization,
            plan=materialize,
            organizations_bucket="resolved",
        )
        session.commit()

        assert location.stylebook_location_canonical_id == str(location_canonical.id)
        assert location.canonical_link_status == "linked"
        assert person.stylebook_person_canonical_id == str(person_canonical.id)
        assert organization.stylebook_organization_canonical_id == str(organization_canonical.id)
        assert len(session.exec(select(StylebookLocationCanonical)).all()) == 1
        assert len(session.exec(select(StylebookPersonCanonical)).all()) == 1
        assert len(session.exec(select(StylebookOrganizationCanonical)).all()) == 1


def test_unconfirmed_link_defers_and_keeps_the_match_as_a_suggestion() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canonical, location = _venue_with_street_number_in_article(
            session, stylebook_id=sb_id, project_id=project_id
        )
        location.canonical_link_status = "pending"
        location.stylebook_location_canonical_id = None
        session.add(location)
        session.commit()

        coerced = coerce_blocked_link_plan(
            CanonicalPersistPlan(
                decision=CanonicalPersistDecision.LINK_EXISTING,
                existing_canonical_id=str(canonical.id),
            ),
            entity_type="location",
            substrate_row=location,
            veto_code=VETO_CONTENT_UNCONFIRMED,
        )

        assert coerced.decision == CanonicalPersistDecision.DEFER
        assert unconfirmed_link_canonical_id(coerced) == str(canonical.id)
        apply_location_plan_review_only(
            session,
            stylebook_id=sb_id,
            location=location,
            plan=coerced,
            places_bucket="resolved",
        )
        suggestion = next(
            r
            for r in location.canonical_review_reasons_json or []
            if r.get("code") == "canonical_suggestion"
        )
        assert suggestion["suggested_action"] == "link_existing"
        assert suggestion["stylebook_location_canonical_id"] == str(canonical.id)


def test_structural_veto_does_not_suggest_the_blocked_canonical() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canonical, location = _venue_with_street_number_in_article(
            session, stylebook_id=sb_id, project_id=project_id
        )
        location.name = "Empty Bottle, Chicago, IL"
        location.normalized_name = "empty bottle, chicago, il"
        session.add(location)
        session.commit()

        coerced = coerce_blocked_link_plan(
            CanonicalPersistPlan(
                decision=CanonicalPersistDecision.LINK_EXISTING,
                existing_canonical_id=str(canonical.id),
            ),
            entity_type="location",
            substrate_row=location,
            veto_code=VETO_JURISDICTION_MISMATCH,
        )

        assert unconfirmed_link_canonical_id(coerced) is None


def test_model_link_refused_by_the_gate_is_not_suggested_as_a_link() -> None:
    engine = _engine()
    with Session(engine) as session:
        sb_id, project_id = _seed_stylebook(session)
        canon = StylebookPersonCanonical(stylebook_id=sb_id, label="Tre Jones", slug="tre-jones")
        session.add(canon)
        session.flush()
        person = SubstratePerson(
            project_id=project_id,
            name="Kam Jones",
            normalized_name=normalize_person_text("Kam Jones"),
            canonical_link_status="pending",
        )
        session.add(person)
        session.commit()
        model_link = CanonicalPersistPlan(
            decision=CanonicalPersistDecision.LINK_EXISTING,
            existing_canonical_id=str(canon.id),
            resolution_reasons=(
                {
                    "code": "canonical_adjudication",
                    "outcome": "link_existing",
                    "canonical_id": str(canon.id),
                    "confidence": 0.99,
                },
            ),
        )

        coerced = coerce_blocked_link_plan(
            model_link,
            entity_type="person",
            substrate_row=person,
            veto_code=VETO_OBVIOUS_NAME_MISMATCH,
        )
        apply_person_plan_review_only(
            session,
            stylebook_id=sb_id,
            person=person,
            plan=coerced,
            people_bucket="resolved",
        )

        suggestions = [
            r
            for r in person.canonical_review_reasons_json or []
            if r.get("code") == "canonical_suggestion"
        ]
        assert all(r.get("suggested_action") != "link_existing" for r in suggestions)

