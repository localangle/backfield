"""Numbered text units: the pieces of an article an extractor model points at.

Extractors that report where an entity is mentioned used to copy article sentences back
into their reply. Copying long passages can trip a provider's copyright filter and the
copy rarely matches the article exactly. Instead the article is cut into numbered units
once, the model sees ``[12] Some sentence.`` and answers with ``12``, and the code turns
that number back into exact article text and character offsets.

A unit is a sentence, or a whole line when the article has line structure. Cuts only need
to be consistent, not linguistically perfect: every unit is an exact slice of the article,
so a poor cut gives a slightly short or long snippet, never invented text.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from backfield_entities.text.sentences import split_sentence_spans

from agate_utils.text_chunking import DocumentChunk

# Units longer than this are cut at whitespace so one unit stays a readable snippet.
MAX_UNIT_CHARS = 1500
# A mention may span a few neighboring units (a quote split by attribution); more is clamped.
MAX_UNITS_PER_MENTION = 6

# A blank line always starts a new block. A single line break only does when the line before
# it ended a sentence; other single breaks are stray wraps inside a sentence.
_BLOCK_BREAK_RE = re.compile(r"\n[ \t\r]*\n[\s]*|(?<=[.!?\"”’)\]])[ \t\r]*\n")
_UNIT_NUMBER_RE = re.compile(r"^\s*(\d+)\s*(?:[-–]\s*(\d+))?\s*$")
_WHITESPACE_RUN_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class TextUnit:
    """One numbered slice ``text[start:end]`` of the article (ids start at 1)."""

    id: int
    start: int
    end: int


def segment_text(text: str) -> list[TextUnit]:
    """Cut ``text`` into numbered units. Deterministic: the same text gives the same units."""
    spans: list[tuple[int, int]] = []
    for block_start, block_end in _block_spans(text):
        # Line breaks inside a block are spaces for sentence splitting; same width keeps offsets.
        block = text[block_start:block_end].replace("\n", " ").replace("\r", " ")
        for sentence_start, sentence_end in _keep_quotations_whole(
            block, split_sentence_spans(block)
        ):
            spans.extend(
                _capped_trimmed_spans(
                    text,
                    block_start + sentence_start,
                    block_start + sentence_end,
                )
            )
    return [
        TextUnit(id=number, start=start, end=end) for number, (start, end) in enumerate(spans, 1)
    ]


def _keep_quotations_whole(
    block: str, sentence_spans: Sequence[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Join sentences while a quotation is still open, so a quote is never cut mid-quote.

    A quote like ``“One. Two,” she said.`` would otherwise become two units and a mention of
    the speaker could point at only the second half. The join stops at the end of the block,
    and the size cap in ``_capped_trimmed_spans`` still bounds a stray unmatched quote mark.
    """
    merged: list[tuple[int, int]] = []
    for start, end in sentence_spans:
        if merged and _has_open_quotation(block[merged[-1][0] : merged[-1][1]]):
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def _has_open_quotation(piece: str) -> bool:
    """True when ``piece`` opens a quotation it does not close."""
    return piece.count("“") > piece.count("”") or piece.count('"') % 2 == 1


def _block_spans(text: str) -> list[tuple[int, int]]:
    blocks: list[tuple[int, int]] = []
    cursor = 0
    for match in _BLOCK_BREAK_RE.finditer(text):
        if match.start() > cursor:
            blocks.append((cursor, match.start()))
        cursor = match.end()
    if cursor < len(text):
        blocks.append((cursor, len(text)))
    return blocks


def _capped_trimmed_spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Trim whitespace from ``text[start:end]`` and cut anything over the size cap."""
    spans: list[tuple[int, int]] = []
    while True:
        piece = text[start:end]
        start += len(piece) - len(piece.lstrip())
        end -= len(piece) - len(piece.rstrip())
        if end <= start:
            return spans
        if end - start <= MAX_UNIT_CHARS:
            spans.append((start, end))
            return spans
        cut = _last_whitespace_before(
            text, start + MAX_UNIT_CHARS, minimum=start + MAX_UNIT_CHARS // 2
        )
        spans.append((start, cut))
        start = cut


def _last_whitespace_before(text: str, limit: int, *, minimum: int) -> int:
    for index in range(limit, minimum, -1):
        if text[index].isspace():
            return index
    return limit


def visible_units_for_chunk(chunk: DocumentChunk, units: Sequence[TextUnit]) -> list[TextUnit]:
    """Units the model is shown for ``chunk``: every unit touching its context window."""
    return [
        unit for unit in units if unit.start < chunk.context_end and unit.end > chunk.context_start
    ]


def is_owned_by_chunk(chunk: DocumentChunk, unit: TextUnit) -> bool:
    """A unit belongs to the chunk where it starts."""
    return chunk.ownership_start <= unit.start < chunk.ownership_end


def render_numbered_units(text: str, units: Sequence[TextUnit]) -> str:
    """Format units as ``[id] text`` lines; a blank line marks a line break in the article."""
    lines: list[str] = []
    previous_end: int | None = None
    for unit in units:
        if previous_end is not None and lines:
            has_break = "\n" in text[previous_end : unit.start]
            lines.append("\n\n" if has_break else "\n")
        lines.append(f"[{unit.id}] {_WHITESPACE_RUN_RE.sub(' ', text[unit.start : unit.end])}")
        previous_end = unit.end
    return "".join(lines)


@dataclass(frozen=True)
class UnitWindow:
    """The units a model was shown, used to turn its unit numbers back into article text."""

    text: str
    units: Sequence[TextUnit]
    first_id: int
    last_id: int

    @classmethod
    def for_whole_text(cls, text: str, units: Sequence[TextUnit]) -> UnitWindow:
        return cls(
            text=text,
            units=units,
            first_id=units[0].id if units else 1,
            last_id=units[-1].id if units else 0,
        )

    @classmethod
    def for_chunk(cls, text: str, units: Sequence[TextUnit], chunk: DocumentChunk) -> UnitWindow:
        visible = visible_units_for_chunk(chunk, units)
        return cls(
            text=text,
            units=units,
            first_id=visible[0].id if visible else 1,
            last_id=visible[-1].id if visible else 0,
        )

    def mention_for_ref(self, ref: Any, *, quote: bool) -> dict[str, Any] | None:
        """Build ``{text, quote, start_char, end_char}`` for a unit number or range, or None."""
        bounds = parse_unit_ref(ref)
        if bounds is None:
            return None
        first, last = bounds
        last = min(last, first + MAX_UNITS_PER_MENTION - 1)
        if first < self.first_id or last > self.last_id or last < first:
            return None
        start = self.units[first - 1].start
        end = self.units[last - 1].end
        return {
            "text": self.text[start:end],
            "quote": quote,
            "start_char": start,
            "end_char": end,
        }


def is_unit_ref(value: Any) -> bool:
    """True when ``value`` looks like a unit number or range rather than copied text."""
    return parse_unit_ref(value) is not None


def parse_unit_ref(value: Any) -> tuple[int, int] | None:
    """Read ``12``, ``"12"``, ``"12-14"``, or ``[12, 14]`` into an inclusive ``(first, last)``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return (value, value) if value >= 1 else None
    if isinstance(value, str):
        match = _UNIT_NUMBER_RE.match(value)
        if match is None:
            return None
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else first
        return (first, last) if first >= 1 and last >= first else None
    if isinstance(value, list) and len(value) == 2:
        ends = [parse_unit_ref(item) for item in value]
        if all(end is not None and end[0] == end[1] for end in ends):
            first, last = ends[0][0], ends[1][0]  # type: ignore[index]
            return (first, last) if first >= 1 and last >= first else None
    return None
