"""Advanced-only geocode router: closed strategy enum after cache miss.

Chooses whether Place geocoding should run *upfront* web search. The choice is a
fixed rule (no LLM): only ``place`` rows without a street line in
``components.address`` use ``web_search``. Every other type uses ``no_web_search``.
``allow_web_search`` is only read by the Place model; Place may still run web
search as a fallback after inconclusive Pelias.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from ..types import AgentState

logger = logging.getLogger(__name__)

STRATEGY_WEB_SEARCH = "web_search"
STRATEGY_NO_WEB_SEARCH = "no_web_search"

GeocodeStrategyLiteral = Literal["web_search", "no_web_search"]

# Types that never use Brave/DuckDuckGo for resolution (structured geocoding only).
_STRUCTURAL_LOCATION_TYPES: frozenset[str] = frozenset(
    {
        "state",
        "county",
        "city",
        "neighborhood",
        "address",
        "natural",
        "street_road",
        "span",
        "intersection_road",
        "intersection_highway",
        "country",
    }
)


def _component_street_address(components: dict[str, Any] | None) -> str:
    if not isinstance(components, dict):
        return ""
    raw = components.get("address")
    if isinstance(raw, str):
        return raw.strip()
    return ""


def strategy_for_location(
    location_type: str,
    components: dict[str, Any] | None = None,
) -> GeocodeStrategyLiteral:
    """Deterministic strategy: web search only for places missing a street line."""
    lt = (location_type or "").lower()
    if lt != "place":
        return STRATEGY_NO_WEB_SEARCH
    if _component_street_address(components):
        return STRATEGY_NO_WEB_SEARCH
    return STRATEGY_WEB_SEARCH


def fallback_strategy_for_location_type(location_type: str) -> GeocodeStrategyLiteral:
    """Per-type default without components (place → web_search; everything else → no)."""
    return strategy_for_location(location_type, components=None)


def _apply_strategy(state: AgentState, strategy: GeocodeStrategyLiteral) -> None:
    state["geocode_strategy"] = strategy
    state["allow_web_search"] = strategy == STRATEGY_WEB_SEARCH


def _router_audit_log(payload: dict) -> None:
    logger.info("geocode_router_audit %s", json.dumps(payload, default=str))


async def route_strategy_node(state: AgentState) -> AgentState:
    """After ``resolve_cache_or_miss``: apply the fixed strategy, or skip on cache hit."""
    # Unresolved countries, or countries that already have geometry / skipped external.
    country_dispatch_complete = state.get(
        "geocoding_failure_reason"
    ) == "country_identity_unresolved" or (
        state.get("country_terminal_identity") is not None
        and (state.get("geocoding_result") is not None or bool(state.get("skip_external_geocode")))
    )
    if state.get("geocoding_result") is not None or country_dispatch_complete:
        state["router_audit"] = None
        state.pop("allow_web_search", None)
        return state

    location_type = (state.get("location_type") or "").lower()
    location_text = state.get("location_text") or ""
    components = state.get("location_components") or {}
    if not isinstance(components, dict):
        components = {}

    hints_raw = (state.get("geocode_hints") or "").strip()
    strategy = strategy_for_location(location_type, components)
    _apply_strategy(state, strategy)

    audit = {
        "node": "route_strategy",
        "location_type": location_type,
        "location_text_snippet": location_text[:200],
        "geocode_hints_snippet": hints_raw[:200] if hints_raw else "",
        "outcome": "rule",
        "strategy_selected": strategy,
        "has_street_address": bool(_component_street_address(components)),
        "structural_type": location_type in _STRUCTURAL_LOCATION_TYPES
        or location_type.startswith("region"),
    }
    state["router_audit"] = audit
    _router_audit_log(audit)
    return state
