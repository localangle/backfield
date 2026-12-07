"""Abbreviation-aware sentence splitting."""

from __future__ import annotations

from backfield_entities.text.sentences import (
    sentence_containing,
    split_sentence_spans,
    split_sentences,
)


def test_split_sentences_keeps_common_news_abbreviations() -> None:
    text = (
        "Dr. Smith met Ald. Jessie Fuentes in St. Paul at 10 a.m. "
        "U.S. officials left Monday."
    )
    assert split_sentences(text) == (
        "Dr. Smith met Ald. Jessie Fuentes in St. Paul at 10 a.m.",
        "U.S. officials left Monday.",
    )


def test_split_sentences_keeps_initials() -> None:
    text = "J.B. Pritzker spoke in Springfield. Lawmakers applauded."
    assert split_sentences(text) == (
        "J.B. Pritzker spoke in Springfield.",
        "Lawmakers applauded.",
    )


def test_split_sentences_cuts_after_words_that_end_like_abbreviations() -> None:
    text = (
        "He fought hard. Corrupt. Officials in America. Then it rained on the first. "
        "The record. Another sentence."
    )
    assert split_sentences(text) == (
        "He fought hard.",
        "Corrupt.",
        "Officials in America.",
        "Then it rained on the first.",
        "The record.",
        "Another sentence.",
    )


def test_split_sentences_still_protects_abbreviation_after_digit_or_punctuation() -> None:
    text = "Meet (Sen. Smith) at St. Louis. Done."
    assert split_sentences(text) == ("Meet (Sen. Smith) at St. Louis.", "Done.")


def test_sentence_containing_does_not_cut_on_st_paul() -> None:
    text = "Police responded in St. Paul after the call came in."
    start = text.index("St. Paul")
    end = start + len("St. Paul")
    assert sentence_containing(text, start, end) == text


def test_sentence_containing_ignores_earlier_title_abbreviation() -> None:
    text = "Dr. Smith spoke in St. Paul yesterday evening."
    start = text.index("St. Paul")
    end = start + len("St. Paul")
    assert sentence_containing(text, start, end) == text


def test_split_sentence_spans_cover_the_text_without_trimming() -> None:
    text = "Dr. Smith spoke.  Then he left. Done."
    spans = split_sentence_spans(text)

    assert "".join(text[start:end] for start, end in spans) == text
    assert [text[start:end].strip() for start, end in spans] == [
        "Dr. Smith spoke.",
        "Then he left.",
        "Done.",
    ]
    assert split_sentence_spans("") == []


def test_split_sentences_cuts_before_a_single_quote_opener() -> None:
    text = "He sat down, he said. ‘‘I need to get better,’’ he added."
    assert split_sentences(text) == (
        "He sat down, he said.",
        "‘‘I need to get better,’’ he added.",
    )
