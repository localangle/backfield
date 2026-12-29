"""End-to-end PlaceExtract node test for compact output mode."""

import json
from unittest.mock import patch

from agate_runtime import Edge, GraphSpec, NodeConfig, execute_graph


def _compact_llm_response() -> str:
    return json.dumps(
        {
            "locations": [
                [
                    "Chicago, IL",
                    "ci",
                    "c",
                    "",
                    "Anchor city for the story.",
                    "",
                ]
            ]
        }
    )


def test_place_extract_compact_output() -> None:
    spec = GraphSpec(
        name="compact-place",
        nodes=[
            NodeConfig(
                id="a",
                type="TextInput",
                params={"text": "CHICAGO — Officials met in Chicago, IL on Tuesday."},
            ),
            NodeConfig(
                id="b",
                type="PlaceExtract",
                params={},
            ),
        ],
        edges=[
            Edge(source="a", target="b", sourceHandle="text", targetHandle="text"),
        ],
    )
    with patch(
        "agate_nodes.place_extract.node_port.call_llm",
        return_value=_compact_llm_response(),
    ):
        out = execute_graph(spec)

    locations = out["place_extract"]["locations"]
    assert len(locations) == 1
    loc = locations[0]
    assert loc["location"]["full"] == "Chicago, IL"
    assert loc["location"]["type"] == "city"
    assert loc["nature"] == "context"
    assert loc["mentions"]
    assert set(loc["mentions"][0].keys()) == {"text"}


def test_a_stated_dc_is_not_replaced_by_the_state_the_article_names_most() -> None:
    text = (
        "Transit agencies in Trenton, New Jersey, and Newark, New Jersey, will share a fare card "
        "with riders from Washington, D.C., next year."
    )
    spec = GraphSpec(
        name="dc-among-other-states",
        nodes=[
            NodeConfig(id="a", type="TextInput", params={"text": text}),
            NodeConfig(id="b", type="PlaceExtract", params={}),
        ],
        edges=[Edge(source="a", target="b", sourceHandle="text", targetHandle="text")],
    )
    row = ["Washington, D.C.", "ci", "c", "", "Riders get the card.", "", "Washington, D.C.", ""]
    with patch(
        "agate_nodes.place_extract.node_port.call_llm",
        return_value=json.dumps({"locations": [row]}),
    ):
        out = execute_graph(spec)

    components = out["place_extract"]["locations"][0]["location"]["components"]
    assert components["city"] == "Washington"
    assert components["state"] == {"name": "District of Columbia", "abbr": "DC"}


def test_place_extract_after_gather_resolves_text() -> None:
    spec = GraphSpec(
        name="gather-then-place",
        nodes=[
            NodeConfig(
                id="in",
                type="TextInput",
                params={"text": "CHICAGO — Officials met in Chicago, IL on Tuesday."},
            ),
            NodeConfig(id="gather", type="Gather", params={}),
            NodeConfig(id="plc", type="PlaceExtract", params={}),
        ],
        edges=[
            Edge(source="in", target="gather", sourceHandle="text", targetHandle="text"),
            Edge(source="gather", target="plc", sourceHandle="gathered", targetHandle="text"),
        ],
    )
    with patch(
        "agate_nodes.place_extract.node_port.call_llm",
        return_value=_compact_llm_response(),
    ):
        out = execute_graph(spec)

    assert out["place_extract"]["locations"]


def test_place_extract_ignores_saved_output_mode() -> None:
    from agate_nodes.place_extract.node_port import PlaceExtractParams

    params = PlaceExtractParams.model_validate({"output_mode": "full"})
    assert not hasattr(params, "output_mode")


def test_place_extract_expands_short_codes_in_object_rows() -> None:
    """A model that answers with objects instead of arrays still gets ``ci`` read as city."""
    response = json.dumps(
        {
            "locations": [
                {
                    "location": "Chicago, IL",
                    "type": "ci",
                    "nature": "c",
                    "address_place_kind": "",
                    "description": "Anchor city for the story.",
                    "geocode_hints": "",
                    "evidence_anchor": "Chicago, IL",
                }
            ]
        }
    )
    spec = GraphSpec(
        name="object-rows-place",
        nodes=[
            NodeConfig(
                id="a",
                type="TextInput",
                params={"text": "CHICAGO — Officials met in Chicago, IL on Tuesday."},
            ),
            NodeConfig(id="b", type="PlaceExtract", params={}),
        ],
        edges=[Edge(source="a", target="b", sourceHandle="text", targetHandle="text")],
    )
    with patch("agate_nodes.place_extract.node_port.call_llm", return_value=response):
        out = execute_graph(spec)

    loc = out["place_extract"]["locations"][0]
    assert loc["location"]["type"] == "city"
    assert loc["nature"] == "context"
