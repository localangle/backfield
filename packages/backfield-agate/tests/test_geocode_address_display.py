"""Address display identity guards for GeocodeAgent output."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from agate_nodes.geocode_agent.nodes.consolidate import consolidate_node
from agate_nodes.geocode_agent.nodes.emit_location_line import compute_emit_location_line


def _address_state() -> dict:
    return {
        "location_type": "address",
        "location_text": "125 North Main Street",
        "location_components": {
            "address": "125 North Main Street",
            "city": "Springfield",
            "state": {"name": "Illinois", "abbr": "IL"},
            "country": {"name": "United States", "abbr": "US"},
        },
        "original_text": "The hearing was held at 125 North Main Street.",
        "geocode_hints": "Springfield, Illinois",
        "openai_api_key": "test-key",
        "evaluation_llm_model": "test-model",
    }


@pytest.mark.parametrize(
    "emitted,polished",
    [
        ("Springfield, IL", "Springfield, IL"),
        ("Civic Center, Springfield, IL", "Downtown, Springfield, IL"),
        ("126 North Main Street, Springfield, IL", "126 N Main St, Springfield, IL"),
        ("125 Oak Street, Springfield, IL", "125 Oak St, Springfield, IL"),
    ],
)
def test_address_display_falls_back_when_llm_substitutes_broader_place(
    emitted: str,
    polished: str,
) -> None:
    state = _address_state()

    async def run() -> str:
        with patch(
            "agate_nodes.geocode_agent.nodes.emit_location_line.call_llm",
            side_effect=[
                f'{{"location": "{emitted}"}}',
                f'{{"location": "{polished}"}}',
            ],
        ):
            return await compute_emit_location_line(
                state,
                formatted_address="125 N Main St, Springfield, IL 62701",
            )

    assert asyncio.run(run()) == "125 North Main Street, Springfield, IL"


def test_address_display_accepts_normalized_street_spelling_with_exact_number() -> None:
    state = _address_state()

    async def run() -> str:
        with patch(
            "agate_nodes.geocode_agent.nodes.emit_location_line.call_llm",
            side_effect=[
                '{"location": "125 N Main St, Springfield, IL"}',
                '{"location": "125 North Main Street, Springfield, IL"}',
            ],
        ):
            return await compute_emit_location_line(
                state,
                formatted_address="125 N Main St, Springfield, IL 62701",
            )

    assert asyncio.run(run()) == "125 North Main Street, Springfield, IL"


def test_consolidation_retains_address_extraction_type_after_named_display_upgrade() -> None:
    state = {
        **_address_state(),
        "geocoding_result": SimpleNamespace(
            geocoder="pelias_search",
            result=SimpleNamespace(
                id="pelias:address:125-main",
                processed_str="125 N Main St, Springfield, IL",
                geometry=SimpleNamespace(type="Point", coordinates=[-89.6436, 39.8017]),
                confidence={
                    "pelias_layer": "address",
                    "pelias_region_a": "IL",
                    "pelias_country_code": "US",
                },
            ),
        ),
        "extra_fields": {},
        "advanced_quiet_logs": True,
    }

    async def run() -> dict:
        with (
            patch(
                "agate_nodes.geocode_agent.nodes.consolidate.compute_emit_location_line",
                new=AsyncMock(return_value="125 North Main Street, Springfield, IL"),
            ),
            patch(
                "agate_nodes.geocode_agent.nodes.consolidate.maybe_upgrade_address_to_named_place",
                new=AsyncMock(return_value=("125 North Main Street, Springfield, IL", True)),
            ),
        ):
            return await consolidate_node(state)

    output = asyncio.run(run())
    points = output["final_output"]["places"]["points"]
    assert len(points) == 1
    assert points[0]["type"] == "address"


def _area_state(location_type: str, location_text: str, city: str = "Chicago") -> dict:
    return {
        "location_type": location_type,
        "location_text": location_text,
        "location_components": {
            "neighborhood": location_text.split(",")[0],
            "city": city,
            "state": {"name": "Illinois", "abbr": "IL"},
            "country": {"name": "United States", "abbr": "US"},
        },
        "original_text": "She grew up in the area.",
        "geocode_hints": "",
        "openai_api_key": "test-key",
        "evaluation_llm_model": "test-model",
    }


@pytest.mark.parametrize(
    "location_type,location_text,emitted,expected",
    [
        ("region_city", "South Chicago, Chicago, IL", "Chicago, IL", "South Chicago, Chicago, IL"),
        ("neighborhood", "Pilsen, Chicago, IL", "Chicago, IL", "Pilsen, Chicago, IL"),
        ("region_city", "the Loop, Chicago, IL", "Chicago, IL", "the Loop, Chicago, IL"),
        (
            "region_city",
            "South Chicago, Chicago, IL",
            "South Chicago, Chicago, IL",
            "South Chicago, Chicago, IL",
        ),
        ("region_city", "the Loop, Chicago, IL", "Loop, Chicago, IL", "Loop, Chicago, IL"),
    ],
)
def test_area_display_keeps_the_named_neighborhood_or_region(
    location_type: str,
    location_text: str,
    emitted: str,
    expected: str,
) -> None:
    state = _area_state(location_type, location_text)

    async def run() -> str:
        with patch(
            "agate_nodes.geocode_agent.nodes.emit_location_line.call_llm",
            side_effect=[f'{{"location": "{emitted}"}}', f'{{"location": "{emitted}"}}'],
        ):
            return await compute_emit_location_line(state, formatted_address=location_text)

    assert asyncio.run(run()) == expected


def test_city_row_is_not_given_an_area_name() -> None:
    state = _area_state("city", "Chicago, IL")

    async def run() -> str:
        with patch(
            "agate_nodes.geocode_agent.nodes.emit_location_line.call_llm",
            side_effect=['{"location": "Chicago, IL"}', '{"location": "Chicago, IL"}'],
        ):
            return await compute_emit_location_line(state, formatted_address="Chicago, IL")

    assert asyncio.run(run()) == "Chicago, IL"


def _chain_state(address: str = "5807 S. Western Ave.") -> dict:
    return {
        "location_type": "place",
        "location_text": f"Starbucks, {address}, Chicago, IL",
        "location_components": {
            "place": {"name": "Starbucks", "natural": False, "addressable": True},
            "address": address,
            "neighborhood": "",
            "city": "Chicago",
            "state": {"name": "Illinois", "abbr": "IL"},
            "country": {"name": "United States", "abbr": "US"},
        },
        "original_text": "He was arrested outside the Starbucks at 5807 S. Western Ave.",
        "geocode_hints": "",
        "openai_api_key": "test-key",
        "evaluation_llm_model": "test-model",
    }


def _emit(state: dict, replies: list[str], formatted_address: str) -> str:
    async def run() -> str:
        with patch(
            "agate_nodes.geocode_agent.nodes.emit_location_line.call_llm",
            side_effect=replies,
        ):
            return await compute_emit_location_line(state, formatted_address=formatted_address)

    return asyncio.run(run())


@pytest.mark.parametrize(
    "emitted",
    [
        "Starbucks, Chicago, IL",
        "Starbucks, Chicago Lawn, Chicago, IL",
        "Starbucks, 5807 S. Western Ave., Chicago, IL",
    ],
)
def test_chain_venue_label_carries_its_street_address(emitted: str) -> None:
    line = _emit(
        _chain_state(),
        [f'{{"location": "{emitted}", "chain_venue": true}}'],
        "5807 South Western Avenue, Chicago, IL, USA",
    )
    assert line == "Starbucks, 5807 S. Western Ave., Chicago, IL"


def test_one_of_a_kind_venue_keeps_its_plain_label() -> None:
    state = _chain_state("1060 W. Addison St.")
    state["location_text"] = "Wrigley Field, 1060 W. Addison St., Chicago, IL"
    state["location_components"]["place"]["name"] = "Wrigley Field"
    line = _emit(
        state,
        [
            '{"location": "Wrigley Field, Chicago, IL", "chain_venue": false}',
            '{"location": "Wrigley Field, Chicago, IL"}',
        ],
        "Wrigley Field, Chicago, IL",
    )
    assert line == "Wrigley Field, Chicago, IL"


def test_chain_venue_without_a_street_number_keeps_its_label() -> None:
    state = _chain_state("Western Ave.")
    line = _emit(
        state,
        [
            '{"location": "Starbucks, Chicago, IL", "chain_venue": true}',
            '{"location": "Starbucks, Chicago, IL"}',
        ],
        "Starbucks, Chicago, IL",
    )
    assert line == "Starbucks, Chicago, IL"
