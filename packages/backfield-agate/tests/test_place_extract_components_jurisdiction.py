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


@pytest.mark.parametrize(
    ("location", "location_type", "state"),
    [
        ("Washington D.C. Ward 2", "political_district", "DC"),
        ("Washington DC Council Ward 1", "political_district", "DC"),
        ("Washington, D.C. Ward 2", "political_district", "DC"),
        ("Washington (D.C.) Ward 2", "political_district", "DC"),
        ("Washington D.  C. Ward 2", "political_district", "DC"),
        ("Washington, D.C. Ward 2, Washington", "political_district", "DC"),
        ("Washington D.C. Ward 2, United States", "political_district", "DC"),
        ("Washington, D.C. (downtown)", "city", "DC"),
        ("Washington 7th Congressional District", "political_district", "WA"),
        ("Washington's 7th Congressional District", "political_district", "WA"),
        ("Washington D.C. Temple", "place", ""),
    ],
)
def test_a_name_that_starts_with_washington_dc_is_not_in_washington_state(
    location: str, location_type: str, state: str
) -> None:
    assert _state_and_country(location, location_type, "Voters in Toledo, Ohio.") == (state, "US")


def test_west_virginia_district_is_not_read_as_virginia() -> None:
    district = "West Virginia's 2nd Congressional District"
    assert _state_and_country(district, "political_district", "")[0] == "WV"


@pytest.mark.parametrize(
    ("location", "city", "state", "country"),
    [
        ("Washington, D.C.", "Washington", "DC", "US"),
        ("Washington D.C.", "Washington", "DC", "US"),
        ("Washington DC", "Washington", "DC", "US"),
        ("Washington, DC", "Washington", "DC", "US"),
        ("Washington, D. C.", "Washington", "DC", "US"),
        ("Washington D.C., USA", "Washington", "DC", "US"),
        ("Annapolis, Md.", "Annapolis", "MD", "US"),
        ("Buffalo, N.Y.", "Buffalo", "NY", "US"),
        ("Buffalo, N. Y.", "Buffalo", "NY", "US"),
        ("Buffalo, N. Y", "Buffalo", "NY", "US"),
        ("Fairfax, Va.", "Fairfax", "VA", "US"),
        ("Newark, N.J.", "Newark", "NJ", "US"),
        ("Charlotte, N.C.", "Charlotte", "NC", "US"),
        ("Columbia, S.C.", "Columbia", "SC", "US"),
        ("Orlando, Fla.", "Orlando", "FL", "US"),
        ("Orlando, Fla", "Orlando", "FL", "US"),
        ("Orlando, Fla., USA", "Orlando", "FL", "US"),
        ("Orlando, Fla., US", "Orlando", "FL", "US"),
        ("Little Rock, Ark.", "Little Rock", "AR", "US"),
        ("Little Rock, Ark", "Little Rock", "AR", "US"),
        ("Portland, Ore.", "Portland", "OR", "US"),
        ("Portland, Ore", "Portland", "OR", "US"),
        ("Winnipeg, Man.", "Winnipeg", "MB", "CA"),
        ("Winnipeg, Man., Canada", "Winnipeg", "MB", "CA"),
        ("Sydney, N.S.W.", "Sydney", "NSW", "AU"),
        ("Manchester, Man", "Manchester", "MAN", "GB"),
        ("Manchester, Man., UK", "Manchester", "MAN", "GB"),
    ],
)
def test_short_state_names_with_periods(location: str, city: str, state: str, country: str) -> None:
    components = build_components(location, "city", extract_article_context(""))
    assert components["city"] == city
    assert (components["state"]["abbr"], components["country"]["abbr"]) == (state, country)


def test_place_in_washington_without_a_comma() -> None:
    components = build_components(
        "Sibley Memorial Hospital, Washington D.C. 20016", "place", extract_article_context("")
    )
    assert components["place"]["name"] == "Sibley Memorial Hospital"
    assert (components["city"], components["state"]["abbr"]) == ("Washington", "DC")
    assert components["postal_code"] == "20016"


@pytest.mark.parametrize(
    ("location", "name", "city", "state"),
    [
        ("Washington D.C. Temple, Kensington, MD", "Washington D.C. Temple", "Kensington", "MD"),
        (
            "Marriott Marquis Washington DC, Washington, DC",
            "Marriott Marquis Washington DC",
            "Washington",
            "DC",
        ),
        (
            "Marriott Marquis Washington DC, Washington D.C.",
            "Marriott Marquis Washington DC",
            "Washington",
            "DC",
        ),
    ],
)
def test_a_name_that_contains_washington_dc_is_not_split(
    location: str, name: str, city: str, state: str
) -> None:
    components = build_components(location, "place", extract_article_context(""))
    assert components["place"]["name"] == name
    assert (components["city"], components["state"]["abbr"]) == (city, state)


@pytest.mark.parametrize(
    ("location", "country"),
    [("Akureyri, Fla, Iceland", "IS"), ("London, U.K.", "GB")],
)
def test_a_stated_country_is_still_read(location: str, country: str) -> None:
    components = build_components(location, "city", extract_article_context(""))
    assert components["country"]["abbr"] == country


@pytest.mark.parametrize(
    ("location", "county", "state"),
    [
        ("Baltimore City, MD", "Baltimore City", "MD"),
        ("Baltimore City, Md.", "Baltimore City", "MD"),
        ("Baltimore City", "Baltimore City", "MD"),
        ("Baltimore City 21202", "Baltimore City", "MD"),
        ("City of Baltimore, MD", "Baltimore City", "MD"),
        ("City of Baltimore", "Baltimore City", "MD"),
        ("City of Carson City, NV", "Carson City", "NV"),
        ("Baltimore County, MD", "Baltimore County", "MD"),
        ("Baltimore, MD", "Baltimore County", "MD"),
        ("Fairfax City, VA", "Fairfax City", "VA"),
        ("James City, VA", "James City County", "VA"),
        ("Carroll, MD", "Carroll County", "MD"),
    ],
)
def test_a_county_level_city_is_not_named_a_county(location: str, county: str, state: str) -> None:
    components = build_components(location, "county", extract_article_context(""))
    assert (components["county"], components["state"]["abbr"]) == (county, state)


@pytest.mark.parametrize(
    "article",
    [
        _CHICAGO_ARTICLE,
        "BALTIMORE CITY — Officials from Richmond, Virginia, met on Monday.",
        "Crews from Baltimore City, Virginia, helped.",
    ],
)
def test_baltimore_city_is_in_maryland_whatever_the_story_is_about(article: str) -> None:
    components = build_components("Baltimore City", "county", extract_article_context(article))
    assert components["state"]["abbr"] == "MD"


def test_a_stated_country_decides_a_short_name() -> None:
    components = build_components("Akureyri, Fla, Iceland", "city", extract_article_context(""))
    assert components["state"]["abbr"] == "FLA"


def test_a_country_name_keeps_its_periods() -> None:
    # Without periods, "N.C." would be NC, the code of New Caledonia.
    context = extract_article_context("")
    assert build_components("N.C.", "country", context)["country"]["abbr"] == ""
    assert build_components("NC", "country", context)["country"]["abbr"] == "NC"


def test_initials_with_spaces_are_a_state() -> None:
    components = build_components("Georgetown, D. C.", "neighborhood", extract_article_context(""))
    assert components["state"]["abbr"] == "DC"
