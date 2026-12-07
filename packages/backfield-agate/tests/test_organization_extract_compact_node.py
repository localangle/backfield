"""End-to-end OrganizationExtract node tests for compact output mode."""

from __future__ import annotations

import json
from unittest.mock import patch

from agate_runtime import Edge, GraphSpec, NodeConfig, execute_graph


def _compact_llm_response() -> str:
    return json.dumps(
        {
            "organizations": [
                [
                    "Chicago City Hall",
                    "gov",
                    "Announced a new park initiative",
                    "ac",
                    [["Chicago City Hall announced a new park initiative Monday.", 0]],
                ]
            ]
        }
    )


def _full_llm_response() -> str:
    return json.dumps(
        {
            "organizations": [
                {
                    "name": "Chicago City Hall",
                    "type": "government",
                    "role_in_story": "Announced a new park initiative",
                    "nature": "actor",
                    "mentions": [
                        {
                            "text": "Chicago City Hall announced a new park initiative Monday.",
                            "quote": False,
                        }
                    ],
                }
            ]
        }
    )


def test_organization_extract_compact_output() -> None:
    spec = GraphSpec(
        name="compact-organization",
        nodes=[
            NodeConfig(
                id="a",
                type="TextInput",
                params={"text": "Chicago City Hall announced a new park initiative Monday."},
            ),
            NodeConfig(
                id="b",
                type="OrganizationExtract",
                params={},
            ),
        ],
        edges=[
            Edge(source="a", target="b", sourceHandle="text", targetHandle="text"),
        ],
    )
    with patch(
        "agate_nodes.organization_extract.node_port.call_llm",
        return_value=_compact_llm_response(),
    ):
        out = execute_graph(spec)

    organizations = out["organization_extract"]["organizations"]
    assert len(organizations) == 1
    org = organizations[0]
    assert org["name"] == "Chicago City Hall"
    assert org["type"] == "government"
    assert org["mentions"]


def test_organization_extract_compact_accepts_full_object_fallback() -> None:
    spec = GraphSpec(
        name="compact-organization-object-fallback",
        nodes=[
            NodeConfig(
                id="a",
                type="TextInput",
                params={"text": "Chicago City Hall announced a new park initiative Monday."},
            ),
            NodeConfig(
                id="b",
                type="OrganizationExtract",
                params={},
            ),
        ],
        edges=[
            Edge(source="a", target="b", sourceHandle="text", targetHandle="text"),
        ],
    )
    with patch(
        "agate_nodes.organization_extract.node_port.call_llm",
        return_value=_full_llm_response(),
    ):
        out = execute_graph(spec)

    organizations = out["organization_extract"]["organizations"]
    assert len(organizations) == 1
    assert organizations[0]["name"] == "Chicago City Hall"


def test_organization_extract_ignores_saved_output_mode() -> None:
    from agate_nodes.organization_extract.node_port import OrganizationExtractParams

    params = OrganizationExtractParams.model_validate({"output_mode": "full"})
    assert not hasattr(params, "output_mode")
