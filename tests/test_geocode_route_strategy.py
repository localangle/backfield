"""Unit tests for GeocodeAgent route_strategy node."""

from __future__ import annotations

import asyncio

from agate_nodes.geocode_agent.nodes.route_strategy import (
    fallback_strategy_for_location_type,
    route_strategy_node,
    strategy_for_location,
)


def test_fallback_strategy_place_vs_city() -> None:
    assert fallback_strategy_for_location_type("place") == "web_search"
    assert fallback_strategy_for_location_type("city") == "no_web_search"
    assert fallback_strategy_for_location_type("street_road") == "no_web_search"
    assert fallback_strategy_for_location_type("region_state") == "no_web_search"


def test_strategy_for_place_with_and_without_street() -> None:
    assert strategy_for_location("place", {}) == "web_search"
    assert strategy_for_location("place", {"address": "  "}) == "web_search"
    assert (
        strategy_for_location("place", {"address": "123 Main St"}) == "no_web_search"
    )
    assert strategy_for_location("city", {"address": "123 Main St"}) == "no_web_search"


def test_route_strategy_skips_audit_when_cache_hit() -> None:
    async def _run() -> None:
        state: dict = {
            "location_type": "city",
            "location_text": "Springfield",
            "geocoding_result": {"mock": True},
        }
        await route_strategy_node(state)
        assert state.get("router_audit") is None

    asyncio.run(_run())


def test_route_strategy_place_without_address_uses_web_search() -> None:
    async def _run() -> None:
        state: dict = {
            "location_type": "place",
            "location_text": "Joe's Coffee",
            "location_components": {},
            "original_text": "",
            "geocode_hints": "",
        }
        await route_strategy_node(state)
        assert state.get("geocode_strategy") == "web_search"
        assert state.get("allow_web_search") is True
        audit = state.get("router_audit")
        assert isinstance(audit, dict)
        assert audit.get("outcome") == "rule"
        assert audit.get("strategy_selected") == "web_search"
        assert audit.get("has_street_address") is False

    asyncio.run(_run())


def test_route_strategy_place_with_address_skips_upfront_web_search() -> None:
    async def _run() -> None:
        long_hint = "x" * 250
        state: dict = {
            "location_type": "place",
            "location_text": "Example Venue",
            "location_components": {"address": "100 W Randolph St"},
            "original_text": "",
            "geocode_hints": long_hint,
        }
        await route_strategy_node(state)
        assert state.get("allow_web_search") is False
        audit = state.get("router_audit")
        assert isinstance(audit, dict)
        assert audit.get("outcome") == "rule"
        assert audit.get("strategy_selected") == "no_web_search"
        assert audit.get("has_street_address") is True
        assert audit.get("geocode_hints_snippet") == long_hint[:200]

    asyncio.run(_run())


def test_route_strategy_city_never_uses_web_search() -> None:
    async def _run() -> None:
        state: dict = {
            "location_type": "city",
            "location_text": "Chicago",
            "location_components": {},
            "original_text": "",
        }
        await route_strategy_node(state)
        assert state.get("geocode_strategy") == "no_web_search"
        assert state.get("allow_web_search") is False
        audit = state.get("router_audit")
        assert isinstance(audit, dict)
        assert audit.get("outcome") == "rule"

    asyncio.run(_run())
