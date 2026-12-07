"""Person and Organization Extract read unit numbers instead of copied article text."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from unittest.mock import patch

from agate_runtime import Edge, GraphSpec, NodeConfig, execute_graph

ARTICLE = (
    "Mayor John Smith announced a new park initiative Monday.\n"
    "“We are thrilled,” Smith said.\n\n"
    "Council members applauded."
)


def _graph(
    node_type: str, *, chunker: dict[str, int] | None = None, text: str = ARTICLE
) -> GraphSpec:
    nodes = [NodeConfig(id="a", type="TextInput", params={"text": text})]
    edges: list[Edge] = []
    source = "a"
    if chunker is not None:
        nodes.append(NodeConfig(id="c", type="DocumentChunker", params=chunker))
        edges.append(Edge(source="a", target="c", sourceHandle="text", targetHandle="text"))
        source = "c"
    nodes.append(NodeConfig(id="b", type=node_type, params={"output_mode": "compact"}))
    edges.append(Edge(source=source, target="b", sourceHandle="text", targetHandle="text"))
    return GraphSpec(name="numbered-units", nodes=nodes, edges=edges)


def _person_row(mentions: list[object]) -> list[object]:
    return [
        "John Smith",
        "Mayor",
        "City of Chicago",
        1,
        "eo",
        "Announced a park plan",
        "of",
        mentions,
    ]


def _org_row(mentions: list[object]) -> list[object]:
    return ["Chicago City Council", "leg", "Applauded the plan", "ac", mentions]


def test_person_extract_sends_numbered_units_and_reads_unit_numbers() -> None:
    prompts: list[str] = []

    def fake_llm(*, prompt: str, **_kwargs: object) -> str:
        prompts.append(prompt)
        return json.dumps({"people": [_person_row([[1, 0], [2, 1]])]})

    with patch("agate_nodes.person_extract.node_port.call_llm", side_effect=fake_llm):
        out = execute_graph(_graph("PersonExtract"))

    assert "[1] Mayor John Smith announced a new park initiative Monday." in prompts[0]
    assert "[2] “We are thrilled,” Smith said.\n\n[3] Council members applauded." in prompts[0]
    people = out["person_extract"]["people"]
    assert len(people) == 1
    mentions = people[0]["mentions"]
    assert [(m["text"], m["quote"]) for m in mentions] == [
        ("Mayor John Smith announced a new park initiative Monday.", False),
        ("“We are thrilled,” Smith said.", True),
    ]
    for mention in mentions:
        assert ARTICLE[mention["start_char"] : mention["end_char"]] == mention["text"]


def test_person_extract_skips_a_person_whose_unit_numbers_are_all_invalid() -> None:
    with patch(
        "agate_nodes.person_extract.node_port.call_llm",
        return_value=json.dumps({"people": [_person_row([[40, 0], [99, 1]])]}),
    ):
        out = execute_graph(_graph("PersonExtract"))

    assert out["person_extract"]["people"] == []


def test_person_extract_keeps_copied_text_mentions_working() -> None:
    copied = [["Mayor John Smith announced a new park initiative Monday.", 0]]
    with patch(
        "agate_nodes.person_extract.node_port.call_llm",
        return_value=json.dumps({"people": [_person_row(copied)]}),
    ):
        out = execute_graph(_graph("PersonExtract"))

    mention = out["person_extract"]["people"][0]["mentions"][0]
    assert mention == {
        "text": "Mayor John Smith announced a new park initiative Monday.",
        "quote": False,
    }


def test_organization_extract_reads_unit_numbers() -> None:
    prompts: list[str] = []

    def fake_llm(*, prompt: str, **_kwargs: object) -> str:
        prompts.append(prompt)
        return json.dumps({"organizations": [_org_row([[3, 0]])]})

    with patch("agate_nodes.organization_extract.node_port.call_llm", side_effect=fake_llm):
        out = execute_graph(_graph("OrganizationExtract"))

    assert "[3] Council members applauded." in prompts[0]
    mention = out["organization_extract"]["organizations"][0]["mentions"][0]
    assert mention["text"] == "Council members applauded."
    assert ARTICLE[mention["start_char"] : mention["end_char"]] == mention["text"]


def test_extract_prompts_ask_for_unit_numbers_not_copied_text() -> None:
    from agate_nodes.organization_extract.compact_prompt import (
        COMPACT_OUTPUT_INSTRUCTIONS as ORG_INSTRUCTIONS,
    )
    from agate_nodes.person_extract.compact_prompt import (
        COMPACT_OUTPUT_INSTRUCTIONS as PERSON_INSTRUCTIONS,
    )

    for instructions in (PERSON_INSTRUCTIONS, ORG_INSTRUCTIONS):
        assert "[unit, quote]" in instructions
        assert "never contain article text" in instructions
        assert "extras.ea" not in instructions


SECTION_COUNT = 6


def _long_article() -> tuple[str, list[str]]:
    sentences = [f"Section {i}: Jane Doe said hello number {i}." for i in range(SECTION_COUNT)]
    text = "\n\n".join(f"{sentence} {'Word ' * 120}".strip() for sentence in sentences)
    return text, sentences


def _owned_unit_numbers(prompt: str, needle: str) -> list[int]:
    """Unit numbers in the prompt's owned section whose line mentions ``needle``."""
    owned = prompt.split("## Text to analyze", 1)[1].split("## Following context", 1)[0]
    return [
        int(match.group(1))
        for match in re.finditer(r"^\[(\d+)\] (.*)$", owned, flags=re.MULTILINE)
        if needle in match.group(2)
    ]


def _chunked_fake(
    row_for_units: Callable[[list[int]], list[object]], key: str
) -> Callable[..., str]:
    def fake_llm(*, prompt: str, **_kwargs: object) -> str:
        units = _owned_unit_numbers(prompt, "Jane Doe")
        return json.dumps({key: [row_for_units(units)] if units else []})

    return fake_llm


def test_person_extract_over_chunks_merges_unit_mentions_by_position() -> None:
    text, sentences = _long_article()

    def row(units: list[int]) -> list[object]:
        return ["Jane Doe", "", "", 0, "un", "Spoke", "ot", [[unit, 1] for unit in units]]

    with patch(
        "agate_nodes.extraction.chunked_entity_extract.call_llm",
        side_effect=_chunked_fake(row, "people"),
    ):
        out = execute_graph(
            _graph("PersonExtract", chunker={"target_tokens": 120, "overlap_tokens": 20}, text=text)
        )

    assert out["document_chunker"]["chunking_summary"]["chunk_count"] >= 2
    people = out["person_extract"]["people"]
    assert [p["name"] for p in people] == ["Jane Doe"]
    mentions = people[0]["mentions"]
    assert [m["text"] for m in mentions] == sentences
    assert all(m["quote"] is True for m in mentions)
    assert [m["start_char"] for m in mentions] == sorted(m["start_char"] for m in mentions)
    for mention in mentions:
        assert text[mention["start_char"] : mention["end_char"]] == mention["text"]


def test_organization_extract_over_chunks_merges_unit_mentions() -> None:
    text, sentences = _long_article()

    def row(units: list[int]) -> list[object]:
        return ["Doe Foundation", "np", "Funded the work", "ac", [[unit, 0] for unit in units]]

    with patch(
        "agate_nodes.extraction.chunked_entity_extract.call_llm",
        side_effect=_chunked_fake(row, "organizations"),
    ):
        out = execute_graph(
            _graph(
                "OrganizationExtract",
                chunker={"target_tokens": 120, "overlap_tokens": 20},
                text=text,
            )
        )

    organizations = out["organization_extract"]["organizations"]
    assert [o["name"] for o in organizations] == ["Doe Foundation"]
    assert [m["text"] for m in organizations[0]["mentions"]] == sentences


def test_evidence_is_owned_only_when_a_mention_starts_in_the_chunks_own_range() -> None:
    from agate_nodes.extraction.chunked_entity_extract import evidence_from_person_or_org
    from agate_utils.text_chunking import DocumentChunk

    source = "x" * 300
    chunk = DocumentChunk(
        index=1,
        text=source[100:300],
        context_start=100,
        context_end=300,
        ownership_start=150,
        ownership_end=300,
        approximate_tokens=50,
    )
    in_context = {"text": "a", "quote": False, "start_char": 110, "end_char": 120}
    in_range = {"text": "b", "quote": False, "start_char": 200, "end_char": 210}

    only_context = evidence_from_person_or_org(
        {"name": "Jane Doe", "mentions": [in_context]}, source_text=source, chunk=chunk
    )
    assert only_context.owned is False

    mixed = evidence_from_person_or_org(
        {"name": "Jane Doe", "mentions": [in_context, in_range]}, source_text=source, chunk=chunk
    )
    assert mixed.owned is True
    assert mixed.evidence is not None
    assert (mixed.evidence.start, mixed.evidence.end) == (200, 210)
