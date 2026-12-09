"""One entry point to the shared matcher for any substrate row."""

from __future__ import annotations

from backfield_db import SubstrateLocation, SubstrateOrganization, SubstratePerson
from sqlmodel import Session

from backfield_entities.entities.location.policy import location_match_shortlist
from backfield_entities.entities.organization.recall import organization_match_shortlist
from backfield_entities.entities.person.recall import person_match_shortlist
from backfield_entities.matching.contract import MatchShortlist

SubstrateMatchRow = SubstrateLocation | SubstratePerson | SubstrateOrganization


def substrate_match_shortlist(
    session: Session,
    *,
    stylebook_id: int,
    row: SubstrateMatchRow,
    limit: int,
    include_semantic: bool = False,
) -> MatchShortlist:
    """Ranked canonical candidates for one mention, identical for ingest, UI, and review."""
    if isinstance(row, SubstrateLocation):
        return location_match_shortlist(
            session,
            stylebook_id=stylebook_id,
            location=row,
            limit=limit,
            include_semantic=include_semantic,
        )
    if isinstance(row, SubstratePerson):
        return person_match_shortlist(
            session,
            stylebook_id=stylebook_id,
            person=row,
            limit=limit,
            include_semantic=include_semantic,
        )
    return organization_match_shortlist(
        session,
        stylebook_id=stylebook_id,
        organization=row,
        limit=limit,
        include_semantic=include_semantic,
    )
