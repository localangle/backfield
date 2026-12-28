"""The TIGER/Line reader, the record mapping, and the ``boundaries load-tiger`` command.

The shapefiles are tiny synthetic files written in the test. No real TIGER/Line file is kept in
this repository. The last test also needs PostgreSQL with PostGIS, and runs as a dry run.
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from uuid import uuid4

import pytest
import shapefile
from backfield_cli import boundaries
from backfield_cli.main import main
from backfield_entities.geo.tiger import (
    TigerRecordError,
    place_unit_type,
    tiger_feature,
    tiger_file_name,
    tiger_layer_spec,
)

_DATABASE_URL = os.getenv("BACKFIELD_DATABASE_URL_DIRECT", "")

# Shapefile rings: an outer ring runs clockwise and a hole counterclockwise.
_OUTER_CW = [(-77.0, 39.0), (-77.0, 40.0), (-76.0, 40.0), (-76.0, 39.0), (-77.0, 39.0)]
_HOLE_CCW = [(-76.6, 39.4), (-76.4, 39.4), (-76.4, 39.6), (-76.6, 39.6), (-76.6, 39.4)]
_ISLAND_CW = [(-75.9, 39.0), (-75.9, 39.1), (-75.8, 39.1), (-75.8, 39.0), (-75.9, 39.0)]

_FIELDS = ("STATEFP", "GEOID", "NAME", "NAMELSAD", "CLASSFP", "ALAND", "AWATER")


def _write_zip(directory: Path, name: str, rows: list[tuple[dict, list]]) -> Path:
    """Write a polygon shapefile and zip it the way the Census Bureau does."""
    base = directory / name.removesuffix(".zip")
    with shapefile.Writer(str(base), shapeType=shapefile.POLYGON) as writer:
        for field in _FIELDS:
            if field in ("ALAND", "AWATER"):
                writer.field(field, "N", 14, 0)
            else:
                writer.field(field, "C", 100)
        for attributes, rings in rows:
            writer.poly(rings)
            writer.record(*[attributes.get(field, "") for field in _FIELDS])
    path = directory / name
    with zipfile.ZipFile(path, "w") as archive:
        for suffix in (".shp", ".shx", ".dbf"):
            archive.write(f"{base}{suffix}", arcname=f"{base.name}{suffix}")
    return path


def test_the_reader_keeps_holes_and_separate_parts(tmp_path: Path) -> None:
    path = _write_zip(
        tmp_path,
        "tl_2026_24_place.zip",
        [
            ({"STATEFP": "24", "GEOID": "2400001"}, [_OUTER_CW, _HOLE_CCW]),
            ({"STATEFP": "24", "GEOID": "2400002"}, [_OUTER_CW, _ISLAND_CW]),
        ],
    )

    records = {
        attributes["GEOID"]: geometry
        for attributes, geometry in boundaries.read_tiger_records(path, "24")
    }

    holed = records["2400001"]
    assert holed["type"] == "Polygon"
    assert len(holed["coordinates"]) == 2  # one outer ring and its hole
    assert holed["coordinates"][1][0] == [-76.6, 39.4]
    two_parts = records["2400002"]
    assert two_parts["type"] == "MultiPolygon"
    assert [len(polygon) for polygon in two_parts["coordinates"]] == [1, 1]


def test_the_reader_keeps_only_the_requested_state(tmp_path: Path) -> None:
    path = _write_zip(
        tmp_path,
        "tl_2026_us_county.zip",
        [
            ({"STATEFP": "24", "GEOID": "24001"}, [_OUTER_CW]),
            ({"STATEFP": "51", "GEOID": "51001"}, [_ISLAND_CW]),
        ],
    )

    geoids = [attributes["GEOID"] for attributes, _ in boundaries.read_tiger_records(path, "24")]

    assert geoids == ["24001"]


@pytest.mark.parametrize(
    ("class_code", "unit_type"),
    [("C1", "city"), ("C7", "city"), ("U1", "cdp"), ("U2", "cdp"), ("M2", "cdp")],
)
def test_a_place_class_maps_to_a_unit_type(class_code: str, unit_type: str) -> None:
    assert place_unit_type(class_code) == unit_type


def test_an_unknown_place_class_is_refused() -> None:
    with pytest.raises(TigerRecordError):
        place_unit_type("Z9")


def test_a_feature_takes_the_name_with_its_legal_description() -> None:
    geometry = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}
    mapped = tiger_feature(
        "county",
        {
            "GEOID": "24510",
            "NAME": "Baltimore",
            "NAMELSAD": "Baltimore city",
            "ALAND": 10,
            "AWATER": 5,
        },
        geometry,
    )

    assert mapped.feature.name == "Baltimore city"
    assert mapped.feature.unit_type == "county"
    assert mapped.feature.nesting_level == 1
    assert mapped.census_area_m2 == 15.0


def test_the_three_layers_share_one_source_vintage_and_owner() -> None:
    specs = [tiger_layer_spec(kind, 2026, "24") for kind in ("state", "county", "place")]

    assert {(s.source, s.vintage_year, s.organization_id) for s in specs} == {
        ("census-tiger-line", 2026, None)
    }
    assert {s.license.key for s in specs} == {"census-tiger-line-public-domain"}
    assert [s.key for s in specs] == [
        "tiger-2026-state-24",
        "tiger-2026-county-24",
        "tiger-2026-place-24",
    ]


def test_a_missing_file_names_its_census_url(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    code = main(
        ["boundaries", "load-tiger", "--state", "24", "--vintage", "2026", "--dir", str(tmp_path)]
    )

    assert code == 1
    assert tiger_file_name("county", 2026, "24") == "tl_2026_us_county.zip"
    for url in (
        "https://www2.census.gov/geo/tiger/TIGER2026/STATE/tl_2026_us_state.zip",
        "https://www2.census.gov/geo/tiger/TIGER2026/COUNTY/tl_2026_us_county.zip",
        "https://www2.census.gov/geo/tiger/TIGER2026/PLACE/tl_2026_24_place.zip",
    ):
        assert url in caplog.text


def test_the_state_must_be_a_two_digit_code(tmp_path: Path) -> None:
    code = main(
        ["boundaries", "load-tiger", "--state", "MD", "--vintage", "2026", "--dir", str(tmp_path)]
    )

    assert code == 2


@pytest.mark.skipif(
    not _DATABASE_URL.startswith("postgresql"),
    reason="requires BACKFIELD_DATABASE_URL_DIRECT for PostgreSQL",
)
def test_a_dry_run_loads_the_three_files_and_reviews_them(tmp_path: Path) -> None:
    state = [(-77.0, 39.0), (-77.0, 40.0), (-76.0, 40.0), (-76.0, 39.0), (-77.0, 39.0)]
    west = [(-77.0, 39.0), (-77.0, 40.0), (-76.5, 40.0), (-76.5, 39.0), (-77.0, 39.0)]
    east = [(-76.5, 39.0), (-76.5, 40.0), (-76.0, 40.0), (-76.0, 39.0), (-76.5, 39.0)]
    town = [(-76.8, 39.5), (-76.8, 39.6), (-76.6, 39.6), (-76.6, 39.5), (-76.8, 39.5)]
    town_hole = [(-76.75, 39.52), (-76.7, 39.52), (-76.7, 39.55), (-76.75, 39.55), (-76.75, 39.52)]
    spanning = [(-76.6, 39.4), (-76.6, 39.5), (-76.4, 39.5), (-76.4, 39.4), (-76.6, 39.4)]
    _write_zip(
        tmp_path,
        "tl_2026_us_state.zip",
        [
            ({"STATEFP": "98", "GEOID": "98", "NAME": "Test State"}, [state]),
            ({"STATEFP": "97", "GEOID": "97", "NAME": "Other State"}, [_ISLAND_CW]),
        ],
    )
    _write_zip(
        tmp_path,
        "tl_2026_us_county.zip",
        [
            ({"STATEFP": "98", "GEOID": "98001", "NAMELSAD": "West County"}, [west]),
            ({"STATEFP": "98", "GEOID": "98003", "NAMELSAD": "East County"}, [east]),
        ],
    )
    _write_zip(
        tmp_path,
        "tl_2026_98_place.zip",
        [
            (
                {"STATEFP": "98", "GEOID": "9800001", "NAMELSAD": "Town", "CLASSFP": "C1"},
                [town, town_hole],
            ),
            (
                {"STATEFP": "98", "GEOID": "9800002", "NAMELSAD": "Spanning CDP", "CLASSFP": "U1"},
                [spanning],
            ),
        ],
    )

    result = boundaries.load_tiger(
        directory=tmp_path,
        state_fips="98",
        vintage_year=2026,
        dry_run=True,
        source=f"test-tiger-{uuid4().hex[:8]}",
    )

    assert {kind: layer["inserted"] for kind, layer in result["layers"].items()} == {
        "state": 1,
        "county": 2,
        "place": 2,
    }
    review = result["review"]
    assert review["places_inside_one_county"] == 1
    assert [split["external_id"] for split in review["places_split"]] == ["9800002"]
    assert review["places_split"][0]["parent_external_id"] == "98"
    assert review["suspect_shares"] == []
    assert review["counties_without_state_parent"] == []
    assert result["dry_run"] is True
    report = boundaries.format_report(result)
    assert "Spanning CDP (9800002)" in report
    assert "(dry run, rolled back)" in report
    assert "kept another shape" not in report

    # A kept shape can be an old outline, so the operator must see which rows to check.
    result["layers"]["place"]["places_with_other_shape"] = {"substrate_location": ["7", "9"]}
    report = boundaries.format_report(result)
    assert "substrate_location: 2 lost the link and kept another shape" in report
    assert "Check: 7, 9" in report
