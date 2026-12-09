"""Candidate rows carry the other names the article gives."""

from __future__ import annotations

from backfield_db import SubstrateOrganization, SubstratePerson
from stylebook_api.entities.organization.candidates import (
    serialize_candidate as serialize_organization_candidate,
)
from stylebook_api.entities.person.candidates import (
    serialize_candidate as serialize_person_candidate,
)


def test_person_candidate_lists_other_names() -> None:
    person = SubstratePerson(
        id=1,
        project_id=1,
        name="Blaxican",
        normalized_name="blaxican",
        status="provisional",
        source_details_json={"also_known_as": ["Eric Jaglicic", "Blaxican"]},
    )
    assert serialize_person_candidate(person)["other_names"] == ["Eric Jaglicic"]


def test_organization_candidate_without_other_names_has_an_empty_list() -> None:
    organization = SubstrateOrganization(
        id=2,
        project_id=1,
        name="Chicago Public Schools",
        normalized_name="chicago public schools",
        status="provisional",
    )
    assert serialize_organization_candidate(organization)["other_names"] == []
