"""End-to-end PersonExtract node tests for compact output mode."""

from __future__ import annotations

import json
from unittest.mock import patch

from agate_runtime import Edge, GraphSpec, NodeConfig, execute_graph


def _compact_llm_response() -> str:
    return json.dumps(
        {
            "people": [
                [
                    "John Smith",
                    "Mayor",
                    "City of Chicago",
                    1,
                    "eo",
                    "Announced a new park initiative",
                    "of",
                    [["Mayor John Smith announced a new park initiative Monday.", 0]],
                ]
            ]
        }
    )


def _full_llm_response() -> str:
    return json.dumps(
        {
            "people": [
                {
                    "name": "John Smith",
                    "title": "Mayor",
                    "affiliation": "City of Chicago",
                    "public_figure": True,
                    "type": "elected_official",
                    "role_in_story": "Announced a new park initiative",
                    "nature": "official",
                    "mentions": [
                        {
                            "text": "Mayor John Smith announced a new park initiative Monday.",
                            "quote": False,
                        }
                    ],
                }
            ]
        }
    )


def test_person_extract_compact_output() -> None:
    spec = GraphSpec(
        name="compact-person",
        nodes=[
            NodeConfig(
                id="a",
                type="TextInput",
                params={"text": "Mayor John Smith announced a new park initiative Monday."},
            ),
            NodeConfig(
                id="b",
                type="PersonExtract",
                params={},
            ),
        ],
        edges=[
            Edge(source="a", target="b", sourceHandle="text", targetHandle="text"),
        ],
    )
    with patch(
        "agate_nodes.person_extract.node_port.call_llm",
        return_value=_compact_llm_response(),
    ):
        out = execute_graph(spec)

    people = out["person_extract"]["people"]
    assert len(people) == 1
    person = people[0]
    assert person["name"] == "John Smith"
    assert person["type"] == "elected_official"
    assert person["sort_key"] == "smith"
    assert person["mentions"]


def test_person_extract_compact_accepts_full_object_fallback() -> None:
    spec = GraphSpec(
        name="compact-person-object-fallback",
        nodes=[
            NodeConfig(
                id="a",
                type="TextInput",
                params={"text": "Mayor John Smith announced a new park initiative Monday."},
            ),
            NodeConfig(
                id="b",
                type="PersonExtract",
                params={},
            ),
        ],
        edges=[
            Edge(source="a", target="b", sourceHandle="text", targetHandle="text"),
        ],
    )
    with patch(
        "agate_nodes.person_extract.node_port.call_llm",
        return_value=_full_llm_response(),
    ):
        out = execute_graph(spec)

    people = out["person_extract"]["people"]
    assert len(people) == 1
    assert people[0]["name"] == "John Smith"


def test_person_extract_compact_empty_row_returns_empty_people() -> None:
    spec = GraphSpec(
        name="compact-person-empty-row",
        nodes=[
            NodeConfig(id="a", type="TextInput", params={"text": "No names here."}),
            NodeConfig(
                id="b",
                type="PersonExtract",
                params={},
            ),
        ],
        edges=[Edge(source="a", target="b", sourceHandle="text", targetHandle="text")],
    )
    with patch(
        "agate_nodes.person_extract.node_port.call_llm",
        return_value=json.dumps({"people": [[]]}),
    ):
        out = execute_graph(spec)

    assert out["person_extract"]["people"] == []


def test_person_extract_compact_skips_structurally_malformed_row() -> None:
    spec = GraphSpec(
        name="compact-person-bad-row",
        nodes=[
            NodeConfig(id="a", type="TextInput", params={"text": "Jane Doe spoke."}),
            NodeConfig(
                id="b",
                type="PersonExtract",
                params={},
            ),
        ],
        edges=[Edge(source="a", target="b", sourceHandle="text", targetHandle="text")],
    )
    with patch(
        "agate_nodes.person_extract.node_port.call_llm",
        return_value=json.dumps(
            {
                "people": [
                    [
                        "Jane Doe",
                        "",
                        "",
                        0,
                        "un",
                        "Quoted briefly",
                        "ot",
                        "not-a-mentions-list",
                    ]
                ]
            }
        ),
    ):
        out = execute_graph(spec)

    assert out["person_extract"]["people"] == []


def test_person_extract_ignores_saved_output_mode() -> None:
    from agate_nodes.person_extract.node_port import PersonExtractParams

    params = PersonExtractParams.model_validate({"output_mode": "full"})
    assert not hasattr(params, "output_mode")
