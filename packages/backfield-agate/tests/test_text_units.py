"""Numbered text units: segmentation, rendering, and unit-number parsing."""

from __future__ import annotations

import pytest
from agate_nodes.extraction.grounding import union_mentions
from agate_nodes.extraction.unit_mentions import parse_compact_mentions
from agate_utils.text_units import (
    MAX_UNIT_CHARS,
    UnitWindow,
    parse_unit_ref,
    render_numbered_units,
    segment_text,
)


def _unit_texts(text: str) -> list[str]:
    return [text[unit.start : unit.end] for unit in segment_text(text)]


def test_units_are_numbered_from_one_and_are_exact_trimmed_slices() -> None:
    text = "  First sentence here.  Second one follows.\n\nThird paragraph.  "
    units = segment_text(text)

    assert [unit.id for unit in units] == [1, 2, 3]
    assert [text[u.start : u.end] for u in units] == [
        "First sentence here.",
        "Second one follows.",
        "Third paragraph.",
    ]
    assert all(a.end <= b.start for a, b in zip(units, units[1:], strict=False))


def test_segmentation_is_deterministic() -> None:
    text = "One. Two.\nThree. Four?\n\nFive!"
    assert segment_text(text) == segment_text(text)


def test_blank_line_always_starts_a_new_unit() -> None:
    assert _unit_texts("No period here\n\nNor here") == ["No period here", "Nor here"]


def test_line_break_after_sentence_end_starts_a_new_unit() -> None:
    assert _unit_texts("First line.\nSecond line.") == ["First line.", "Second line."]


def test_stray_line_break_inside_a_sentence_does_not_split_it() -> None:
    text = "The report said Witzburg\nhas said she would welcome a change."
    units = _unit_texts(text)
    assert units == [text]
    rendered = render_numbered_units(text, segment_text(text))
    assert rendered == "[1] The report said Witzburg has said she would welcome a change."


def test_article_without_line_breaks_splits_into_sentences() -> None:
    text = "Gov. J.B. Pritzker spoke Monday. Ald. Smith agreed. It rained all day."
    assert _unit_texts(text) == [
        "Gov. J.B. Pritzker spoke Monday.",
        "Ald. Smith agreed.",
        "It rained all day.",
    ]


def test_sentences_ending_in_words_that_look_like_abbreviations_still_split() -> None:
    assert _unit_texts("He fought hard. Then he left.") == ["He fought hard.", "Then he left."]


def test_single_quote_opener_after_a_sentence_starts_a_new_unit() -> None:
    text = "He sat down, he said. ‘‘I need to get better,’’ he added."
    assert _unit_texts(text) == ["He sat down, he said.", "‘‘I need to get better,’’ he added."]


def test_quotation_spanning_sentences_stays_in_one_unit() -> None:
    text = (
        "Intro sentence. “We have got it wrong. Well done, everyone,” the commentator tweeted. "
        "Next sentence."
    )
    assert _unit_texts(text) == [
        "Intro sentence.",
        "“We have got it wrong. Well done, everyone,” the commentator tweeted.",
        "Next sentence.",
    ]


def test_unclosed_quotation_does_not_swallow_the_next_paragraph() -> None:
    text = "“The first paragraph of a long quote. It goes on.\n\nA new paragraph. Another one."
    assert _unit_texts(text) == [
        "“The first paragraph of a long quote. It goes on.",
        "A new paragraph.",
        "Another one.",
    ]


def test_long_text_without_punctuation_is_cut_into_capped_units() -> None:
    text = "word " * 1000
    units = segment_text(text)

    assert len(units) > 1
    assert all(unit.end - unit.start <= MAX_UNIT_CHARS for unit in units)
    assert "".join(text[u.start : u.end].replace(" ", "") for u in units) == "word" * 1000


def test_text_with_only_whitespace_has_no_units() -> None:
    assert segment_text(" \n\n  ") == []


def test_render_marks_line_breaks_with_a_blank_line() -> None:
    text = "One. Two.\n\nThree."
    assert render_numbered_units(text, segment_text(text)) == "[1] One.\n[2] Two.\n\n[3] Three."


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (12, (12, 12)),
        ("12", (12, 12)),
        (" 12 ", (12, 12)),
        ("12-14", (12, 14)),
        ("12–14", (12, 14)),
        ([12, 14], (12, 14)),
        (["12", "14"], (12, 14)),
        ([14, 12], None),
        (0, None),
        (-3, None),
        (True, None),
        (1.5, None),
        ("Mayor Smith spoke.", None),
        ("", None),
        ([1, 2, 3], None),
        (None, None),
    ],
)
def test_parse_unit_ref(value: object, expected: tuple[int, int] | None) -> None:
    assert parse_unit_ref(value) == expected


def _window(text: str) -> UnitWindow:
    return UnitWindow.for_whole_text(text, segment_text(text))


def test_window_turns_unit_numbers_into_exact_text_and_offsets() -> None:
    text = "Alpha spoke. Beta replied.\n\nGamma left."
    window = _window(text)

    mention = window.mention_for_ref(2, quote=True)

    assert mention == {
        "text": "Beta replied.",
        "quote": True,
        "start_char": 13,
        "end_char": 26,
    }
    assert text[mention["start_char"] : mention["end_char"]] == mention["text"]


def test_window_joins_a_range_into_one_mention() -> None:
    text = "Alpha spoke. Beta replied. Gamma left."
    mention = _window(text).mention_for_ref([1, 2], quote=False)
    assert mention is not None
    assert mention["text"] == "Alpha spoke. Beta replied."


def test_window_rejects_numbers_it_was_not_shown() -> None:
    text = "Alpha spoke. Beta replied. Gamma left."
    window = _window(text)
    assert window.mention_for_ref(4, quote=False) is None
    assert window.mention_for_ref(0, quote=False) is None
    assert window.mention_for_ref("not a unit", quote=False) is None


def test_window_clamps_a_runaway_range() -> None:
    text = " ".join(f"Sentence number {i}." for i in range(30))
    mention = _window(text).mention_for_ref([1, 30], quote=False)
    assert mention is not None
    assert mention["text"].count("Sentence") == 6


def test_compact_mentions_resolve_units_and_ranges() -> None:
    text = "Alpha spoke. Beta replied. Gamma left."
    window = _window(text)

    mentions = parse_compact_mentions([[1, 0], [[2, 3], 1], [1, 1], 3], window)

    assert [(m["text"], m["quote"]) for m in mentions] == [
        ("Alpha spoke.", True),
        ("Beta replied. Gamma left.", True),
        ("Gamma left.", False),
    ]


def test_compact_mentions_accept_a_flat_range_with_quote() -> None:
    text = "Alpha spoke. Beta replied. Gamma left."
    mentions = parse_compact_mentions([[1, 2, 1]], _window(text))
    assert [(m["text"], m["quote"]) for m in mentions] == [("Alpha spoke. Beta replied.", True)]


def test_compact_mentions_drop_unit_numbers_outside_the_window() -> None:
    text = "Alpha spoke. Beta replied."
    assert parse_compact_mentions([[7, 0], [99, 1]], _window(text)) == []


def test_compact_mentions_still_read_copied_text() -> None:
    text = "Alpha spoke."
    mentions = parse_compact_mentions([["Alpha spoke.", 1]], _window(text))
    assert mentions == [{"text": "Alpha spoke.", "quote": True}]
    assert parse_compact_mentions([["Alpha spoke.", 0]], None) == [
        {"text": "Alpha spoke.", "quote": False}
    ]


def test_compact_mentions_require_a_list() -> None:
    with pytest.raises(ValueError, match="must be a list"):
        parse_compact_mentions("not-a-list", None)


def test_union_mentions_dedupes_by_span_keeps_quote_flag_and_orders_by_position() -> None:
    later = {"text": "Later.", "quote": False, "start_char": 40, "end_char": 46}
    earlier = {"text": "Earlier.", "quote": False, "start_char": 5, "end_char": 13}
    earlier_quoted = {"text": "Earlier.", "quote": True, "start_char": 5, "end_char": 13}

    merged = union_mentions([later, earlier], [earlier_quoted])

    assert merged == [
        {"text": "Earlier.", "quote": True, "start_char": 5, "end_char": 13},
        {"text": "Later.", "quote": False, "start_char": 40, "end_char": 46},
    ]


def test_union_mentions_dedupes_plain_text_mentions() -> None:
    merged = union_mentions(
        [{"text": "Same sentence.", "quote": False}],
        [{"text": " Same sentence. ", "quote": True}, {"text": "Other.", "quote": False}],
    )
    assert merged == [
        {"text": "Same sentence.", "quote": True},
        {"text": "Other.", "quote": False},
    ]
