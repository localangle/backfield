"""Why an area or a street has a shape or none.

The agent writes one of these values on a place entry as ``geocode_disposition``, and the worker
keeps it in ``substrate_location.source_details_json``. Without it, a place that has no shape on
purpose looks the same as a place whose geocoder failed.

A load of boundaries writes one value itself, on each place whose outline it removes. The next story
that names the place writes its own decision over it.
"""

from __future__ import annotations

from backfield_db import SubstrateLocation
from backfield_entities.geo.place_shape import has_shape
from sqlalchemy import ColumnElement, and_, not_
from sqlmodel import col

DISPOSITION_KEY = "geocode_disposition"

LINKED_BOUNDARY = "linked_boundary"
ABSTAINED_NO_BOUNDARY = "abstained_no_boundary"
ABSTAINED_AMBIGUOUS_BOUNDARY = "abstained_ambiguous_boundary"
#: No database was attached to the run, so nobody looked. This is not a decision.
ABSTAINED_NO_LOOKUP = "abstained_no_boundary_lookup"
#: A country is known by its ISO code. No boundary layer has countries yet.
COUNTRY_IDENTITY = "accepted_authoritative_identity"

#: A load removed the boundary that the place was linked to. The geocoder had found it.
OUTLINE_REMOVED = "outline_removed"
#: The boundary was already gone when the place was saved, so the save stored no link.
OUTLINE_GONE_BEFORE_SAVE = "outline_gone_before_save"

#: The street service answered, and it has no line for the street.
ABSTAINED_NO_LINE = "abstained_no_line"
#: Several different streets have the name, and nothing says which one the story means.
ABSTAINED_AMBIGUOUS_LINE = "abstained_ambiguous_line"
#: The street has more pieces than one lookup reads. Part of it would look like all of it.
ABSTAINED_INCOMPLETE_LINE = "abstained_incomplete_line"

STREET_ABSTENTIONS: frozenset[str] = frozenset(
    {ABSTAINED_NO_LINE, ABSTAINED_AMBIGUOUS_LINE, ABSTAINED_INCOMPLETE_LINE}
)

SHAPELESS_BY_DECISION: frozenset[str] = (
    frozenset(
        {
            ABSTAINED_NO_BOUNDARY,
            ABSTAINED_AMBIGUOUS_BOUNDARY,
            COUNTRY_IDENTITY,
            OUTLINE_REMOVED,
            OUTLINE_GONE_BEFORE_SAVE,
        }
    )
    | STREET_ABSTENTIONS
)

#: The decisions that also explain why an article has fewer shapes after a replace. A boundary that
#: was gone before the save says nothing about the older shapes of the article, and at that moment
#: a rollback can still keep them. A load can only remove an outline after the save was committed.
EXCUSES_A_LOST_SHAPE: frozenset[str] = SHAPELESS_BY_DECISION - {OUTLINE_GONE_BEFORE_SAVE}


def shapeless_by_decision(
    decisions: frozenset[str] = SHAPELESS_BY_DECISION,
) -> ColumnElement[bool]:
    """A filter on ``substrate_location``: no shape, by a decision and not by a failed geocoder.

    A linked place has a shape. It keeps its link when a later story gives no boundary for the
    same place, and then its recorded decision is that later one.
    """
    disposition = col(SubstrateLocation.source_details_json)[DISPOSITION_KEY].as_string()
    return and_(
        not_(has_shape(SubstrateLocation)),
        disposition.in_(sorted(decisions)),
    )
