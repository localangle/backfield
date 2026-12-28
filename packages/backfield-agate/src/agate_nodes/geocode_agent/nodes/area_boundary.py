"""Link an area to a stored boundary, or leave it without a shape.

An area is a state, a county, a city, a region, and so on. A geocoder answers for an area with a
bounding box, and a language model with an estimated one. A box around a county also covers its
neighbors, so a box is not stored for an area. This step runs after the cache lookup and before
any geocoder call, in both graphs:

- A stored boundary exists: the place is linked to it. The entry carries the link and not the
  shape. The worker saves the link, and the shape stays in the boundary store.
- No stored boundary exists: the agent abstains. The place keeps its name, type, and Stylebook
  identity, and has no geometry.

Two shapes are kept without a link, because they are not estimates of an outline: a shape that a
person drew in the Stylebook, and a point for a natural feature that is too small for a box.

A street is a line, not an area, so ``street_road`` is not linked. This step only drops a box that
the cache still has for the street, so that the street search runs again and finds the line.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from backfield_entities.geo.area_disposition import (
    ABSTAINED_AMBIGUOUS_BOUNDARY,
    ABSTAINED_NO_BOUNDARY,
    ABSTAINED_NO_LOOKUP,
    LINKED_BOUNDARY,
)
from backfield_entities.geo.geometry_kind import (
    GEOMETRY_KIND_BOUNDARY,
    GEOMETRY_KIND_CALLER_BOX,
    is_axis_aligned_rectangle,
    normalize_geometry_kind,
)

from ..types import AgentState, AreaBoundaryOutcome

logger = logging.getLogger(__name__)

_AREA_TYPES = frozenset(
    {
        "country",
        "state",
        "county",
        "city",
        "neighborhood",
        "natural",
        "span",
        "political_district",
        "area",
    }
)


def is_area_location_type(location_type: str) -> bool:
    kind = location_type.strip().lower()
    return kind in _AREA_TYPES or kind.startswith("region")


def _confidence(result: Any) -> dict[str, Any]:
    confidence = getattr(getattr(result, "result", None), "confidence", None)
    return confidence if isinstance(confidence, dict) else {}


def _geometry(result: Any) -> dict[str, Any] | None:
    geometry = getattr(getattr(result, "result", None), "geometry", None)
    if geometry is None:
        return None
    return {"type": geometry.type, "coordinates": geometry.coordinates}


def _canonical_id(result: Any) -> str | None:
    return str(_confidence(result).get("canonical_id") or "").strip() or None


def _is_editor_shape(result: Any) -> bool:
    """A Stylebook shape that a link must not replace.

    A record that already names a stored boundary has the outline of that boundary, not an
    editor's shape.
    """
    confidence = _confidence(result)
    if _canonical_id(result) is None or confidence.get("boundary_id") is not None:
        return False
    kind = normalize_geometry_kind(confidence.get("geometry_kind"))
    return kind in (GEOMETRY_KIND_CALLER_BOX, GEOMETRY_KIND_BOUNDARY)


def _may_stay_unlinked(result: Any, location_type: str) -> bool:
    """Whether a cached shape can stay when no boundary exists."""
    geometry = _geometry(result)
    if geometry is None:
        return False
    is_point = geometry["type"] == "Point"
    if _canonical_id(result) is None:
        return is_point and location_type == "natural"
    if is_point:
        return True
    # A Stylebook record from before kinds were stored has none. Its outline is still an
    # outline, and its rectangle is still a box.
    unlabeled = normalize_geometry_kind(_confidence(result).get("geometry_kind")) is None
    return unlabeled and not is_axis_aligned_rectangle(geometry)


def _drop_street_box(state: AgentState) -> None:
    """Ignore a cached box of a street. A line, a point, and an editor's shape stay."""
    cached = state.get("geocoding_result")
    geometry = _geometry(cached)
    if geometry is None or geometry["type"] not in ("Polygon", "MultiPolygon"):
        return
    if _is_editor_shape(cached) or _may_stay_unlinked(cached, "street_road"):
        return
    state["geocoding_result"] = None
    state["geocoding_model"] = None
    state["street_canonical_id"] = _canonical_id(cached)


async def _look_up(state: AgentState, location_type: str) -> tuple[str, dict[str, Any] | None]:
    """The disposition and the link. An error in the lookup is raised, not read as "none"."""
    lookup = state.get("boundary_lookup")
    if not callable(lookup):
        return ABSTAINED_NO_LOOKUP, None
    components = state.get("location_components")
    answer = await asyncio.to_thread(
        lookup,
        state.get("location_text") or "",
        location_type,
        components if isinstance(components, dict) else {},
    )
    if answer["status"] == "linked":
        return LINKED_BOUNDARY, dict(answer["link"])
    if answer["status"] == "ambiguous":
        return ABSTAINED_AMBIGUOUS_BOUNDARY, None
    return ABSTAINED_NO_BOUNDARY, None


async def link_area_boundary_node(state: AgentState) -> AgentState:
    """Decide the shape of an area before any geocoder is asked. Other types pass through."""
    location_type = (state.get("location_type") or "").strip().lower()
    if location_type == "street_road":
        _drop_street_box(state)
        return state
    if not is_area_location_type(location_type):
        return state
    if state.get("geocoding_failure_reason") == "country_identity_unresolved":
        return state

    cached = state.get("geocoding_result")
    if cached is not None and _is_editor_shape(cached):
        return state

    disposition, link = await _look_up(state, location_type)
    if link is None and cached is not None:
        known = _confidence(cached).get("boundary_id")
        if known is not None and _canonical_id(cached) is not None:
            # The name alone was not enough, and the Stylebook record already has the answer.
            disposition = LINKED_BOUNDARY
            link = {"boundary_id": int(known), "label": cached.result.processed_str}
        elif _may_stay_unlinked(cached, location_type):
            return state

    state["geocoding_result"] = None
    state["geocoding_model"] = None
    state["geocoding_failure_reason"] = None
    canonical_id = _canonical_id(cached)
    if location_type == "natural" and link is None and canonical_id is None:
        # A geocoder can still give a point. ``orchestrate_external_geocode`` refuses a box.
        return state

    state["skip_external_geocode"] = True
    if location_type != "country":
        # A country already has an entry of its own that needs no geometry.
        state["area_boundary"] = AreaBoundaryOutcome(
            disposition=disposition, link=link, canonical_id=canonical_id
        )
    logger.debug("Area %r (%s): %s", state.get("location_text"), location_type, disposition)
    return state


def abstain_without_shape(state: AgentState) -> None:
    """Record that a natural place got no point, so it is stored without geometry."""
    state["area_boundary"] = AreaBoundaryOutcome(
        disposition=ABSTAINED_NO_BOUNDARY, link=None, canonical_id=None
    )
