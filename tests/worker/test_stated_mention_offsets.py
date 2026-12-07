"""Person and organization mentions use extractor-stated offsets when they match the article."""

from __future__ import annotations

from worker.substrate.entities.organization.mentions import (
    _spans_for_entry_mentions as organization_spans,
)
from worker.substrate.entities.person.mentions import (
    _spans_for_entry_mentions as person_spans,
)

ARTICLE = "Intro line. Jane Doe spoke. Later, Jane Doe left."


def _entry(mention: dict[str, object]) -> dict[str, object]:
    return {"name": "Jane Doe", "mentions": [mention]}


def test_stated_offsets_pick_the_exact_repeat_of_a_sentence() -> None:
    # The text appears twice; the stated offsets select the second occurrence.
    article = "Jane Doe left. Other news. Jane Doe left."
    mention = {"text": "Jane Doe left.", "quote": False, "start_char": 27, "end_char": 41}

    for spans in (person_spans, organization_spans):
        [(text, span, is_quote)] = spans(article_text=article, entry=_entry(mention))
        assert (text, span, is_quote) == ("Jane Doe left.", (27, 41), False)


def test_stated_offsets_that_do_not_match_fall_back_to_searching() -> None:
    mention = {"text": "Jane Doe spoke.", "quote": True, "start_char": 0, "end_char": 5}

    for spans in (person_spans, organization_spans):
        [(_, span, is_quote)] = spans(article_text=ARTICLE, entry=_entry(mention))
        assert span == (12, 27)
        assert is_quote is True


def test_mentions_without_offsets_are_still_searched_for() -> None:
    mention = {"text": "Jane Doe spoke.", "quote": False}

    for spans in (person_spans, organization_spans):
        [(_, span, _)] = spans(article_text=ARTICLE, entry=_entry(mention))
        assert span == (12, 27)
