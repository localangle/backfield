from __future__ import annotations

import pytest
from agate_nodes.place_extract.article_context import extract_article_context
from agate_nodes.place_extract.components_build import build_components

_CHICAGO_ARTICLE = (
    "CHICAGO — Pope Leo XIV, who grew up in Dolton, Illinois, greeted pilgrims from "
    "Toledo, Ohio, and Chicago, Illinois, on Sunday."
)


def _state_and_country(location: str, location_type: str, text: str) -> tuple[str, str]:
    components = build_components(location, location_type, extract_article_context(text))
    return components["state"]["abbr"], components["country"]["abbr"]


@pytest.mark.parametrize(
    ("location", "country"),
    [
        ("St. Peter's Basilica, Vatican City", "VA"),
        ("Sistine Chapel, Holy See", "VA"),
        ("Rafah, Gaza", "PS"),
        ("Kinshasa, Democratic Republic of the Congo", "CD"),
        ("Yangon, Burma", "MM"),
        ("Dubai, UAE", "AE"),
        ("Amsterdam, The Netherlands", "NL"),
        ("Castries, St. Lucia", "LC"),
        ("Stanley, Falkland Islands", "FK"),
    ],
)
def test_everyday_country_names_are_not_read_as_us_places(location: str, country: str) -> None:
    assert _state_and_country(location, "place", _CHICAGO_ARTICLE) == ("", country)


def test_city_the_article_never_pairs_with_a_state_gets_no_guessed_state() -> None:
    assert _state_and_country("Jerusalem", "city", _CHICAGO_ARTICLE) == ("", "US")


def test_city_the_article_pairs_with_a_state_keeps_that_state() -> None:
    assert _state_and_country("Toledo", "city", _CHICAGO_ARTICLE) == ("OH", "US")
    assert _state_and_country("Dolton", "city", _CHICAGO_ARTICLE) == ("IL", "US")


@pytest.mark.parametrize(
    "district",
    [
        "Illinois' 9th Congressional District",
        "Illinois's 9th Congressional District",
        "Illinois 8th Congressional District",
    ],
)
def test_district_takes_the_state_named_in_it(district: str) -> None:
    assert _state_and_country(district, "political_district", "Voters in Toledo, Ohio.") == (
        "IL",
        "US",
    )


def test_west_virginia_district_is_not_read_as_virginia() -> None:
    district = "West Virginia's 2nd Congressional District"
    assert _state_and_country(district, "political_district", "")[0] == "WV"
