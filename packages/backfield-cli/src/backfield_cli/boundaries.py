"""Boundary store commands: load Census TIGER/Line layers, and remove old copies of outlines.

``backfield boundaries load-tiger`` reads the TIGER/Line zip files from a directory, loads the
rows of one state into the boundary store, records the overlaps, and prints a review list. It
does not download the files; it prints their URLs when one is missing.

All layers load in one transaction, so a failed load writes nothing. A second run of the same
files writes nothing either. ``--dry-run`` rolls the transaction back after the review.

``backfield boundaries remove-copies`` empties the shape of each place that is linked to a stored
boundary, when that shape is a copy of the stored outline. It also corrects the map cells that are
older than the outline, and deletes the location cache rows whose boundary is gone. It changes
nothing without ``--apply``. Run it after the migration and before any service of the new version
starts. Save the preview to a file first, with every service and load stopped: it is the record of
the types and kinds that the command replaces. ``docs/operations/migrations.md`` has the full order.

``backfield boundaries restore-copies`` is the way back to a version from before the copies were
removed. It changes nothing without ``--apply``. Run it with every service stopped, before the older
version starts.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_STATE_FIPS = re.compile(r"^\d{2}$")


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    boundaries = subparsers.add_parser("boundaries", help="Load boundaries into the boundary store")
    commands = boundaries.add_subparsers(dest="boundaries_command", required=True)
    load = commands.add_parser(
        "load-tiger",
        help="Load TIGER/Line states, counties, and places for one state",
    )
    load.add_argument("--state", required=True, help="Two-digit state FIPS code, such as 24")
    load.add_argument("--vintage", required=True, type=int, help="TIGER/Line year, such as 2026")
    load.add_argument(
        "--dir",
        required=True,
        type=Path,
        help="Directory with tl_<year>_us_state.zip, tl_<year>_us_county.zip, and "
        "tl_<year>_<state>_place.zip",
    )
    load.add_argument(
        "--organization-id",
        type=int,
        default=None,
        help="Owner of the layers. Leave it out for shared reference layers (the normal case).",
    )
    load.add_argument(
        "--dry-run",
        action="store_true",
        help="Load and review, then roll back",
    )
    load.add_argument("--json", action="store_true", help="Print the result as JSON")
    load.set_defaults(handler=_run_load_tiger)

    copies = commands.add_parser(
        "remove-copies",
        help="Remove the copies before the new version starts (a preview by default)",
        description="Remove the copies before the new version starts. Stop every service and load "
        "of boundaries. Save the preview to a file (--json > FILE), and then use --apply. The file "
        "is the record of the types and kinds that the command replaces: an interrupted run "
        "prints no report.",
    )
    copies.add_argument("--apply", action="store_true", help="Remove the copies")
    copies.add_argument("--json", action="store_true", help="Print the result as JSON")
    copies.set_defaults(handler=_run_remove_copies)

    restore = commands.add_parser(
        "restore-copies",
        help="Put the copies back before an older version starts (a preview by default)",
    )
    restore.add_argument("--apply", action="store_true", help="Put the copies back")
    restore.add_argument("--json", action="store_true", help="Print the result as JSON")
    restore.set_defaults(handler=_run_restore_copies)


def read_tiger_records(path: Path, state_fips: str) -> Iterator[tuple[dict[str, Any], dict]]:
    """Yield ``(attributes, GeoJSON geometry)`` for each record of one state.

    The reader keeps holes: a shapefile marks an outer ring clockwise and a hole
    counterclockwise, and pyshp's GeoJSON puts each hole inside its outer ring.
    """
    import shapefile

    with shapefile.Reader(str(path)) as reader:
        if reader.shapeType not in (shapefile.POLYGON, shapefile.POLYGONZ, shapefile.POLYGONM):
            raise ValueError(f"{path.name}: shape type {reader.shapeTypeName}, not a polygon")
        for index, record in enumerate(reader.iterRecords()):
            attributes = record.as_dict()
            if str(attributes.get("STATEFP") or "") != state_fips:
                continue
            geometry = reader.shape(index).__geo_interface__
            yield attributes, _plain_geometry(geometry)


def _plain_geometry(geometry: Any) -> dict:
    """Turn pyshp's GeoJSON mapping (tuples) into plain dicts and lists, two dimensions."""

    def ring(points: Any) -> list[list[float]]:
        return [[float(point[0]), float(point[1])] for point in points]

    kind = geometry["type"]
    if kind == "Polygon":
        return {"type": "Polygon", "coordinates": [ring(r) for r in geometry["coordinates"]]}
    if kind == "MultiPolygon":
        return {
            "type": "MultiPolygon",
            "coordinates": [[ring(r) for r in polygon] for polygon in geometry["coordinates"]],
        }
    return {"type": kind}


def _run_load_tiger(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not _STATE_FIPS.match(args.state):
        logger.error("--state must be a two-digit FIPS code, such as 24")
        return 2
    try:
        result = load_tiger(
            directory=args.dir,
            state_fips=args.state,
            vintage_year=args.vintage,
            organization_id=args.organization_id,
            dry_run=args.dry_run,
        )
    except (FileNotFoundError, ValueError) as exc:
        logger.error("%s", exc)
        return 1
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(format_report(result))
    return 0


def _run_remove_copies(args: argparse.Namespace) -> int:
    result = remove_copies(apply=args.apply)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(format_copies_report(result))
    return 0


def _run_restore_copies(args: argparse.Namespace) -> int:
    result = restore_copies(apply=args.apply)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(format_restore_report(result))
    # A script must not start the older version when some places would be missing.
    return 1 if result["applied"] and result["incomplete_ids"] else 0


def restore_copies(*, apply: bool, engine: Any = None) -> dict[str, Any]:
    """Put the copies back for an older version, or count them. ``engine`` exists for tests."""
    from backfield_db.session import create_direct_engine
    from backfield_entities.geo.linked_places import restore_outline_copies
    from sqlmodel import Session

    owned_engine = engine is None
    engine = engine or create_direct_engine()
    try:
        with Session(engine) as session:
            result = restore_outline_copies(session, apply=apply)
    finally:
        if owned_engine:
            engine.dispose()
    return {
        "applied": apply,
        "copies": result.filled,
        "completed": result.completed,
        "incomplete_ids": result.incomplete,
        "two_shapes_ids": result.two_shapes,
        "map_cells": result.cells,
        "types": result.types,
        "cache_links": result.cache_links,
    }


def format_restore_report(result: dict[str, Any]) -> str:
    """The way back as text for the operator."""
    done = result["applied"]
    lines = ["Copies of stored outlines for an older version", ""]
    lines += [
        f"  {table}: {count} {'written' if done else 'to write'}"
        for table, count in result["copies"].items()
    ]
    lines.append(
        f"  rows with their shape in one column: {result['completed']} "
        f"{'completed' if done else 'to complete'}"
    )
    lines += [
        f"    {table}: not changed, the shape cannot be converted. The older version can miss the "
        f"place or show a wrong shape. Correct these rows: {', '.join(ids)}"
        for table, ids in result["incomplete_ids"].items()
    ]
    lines += [
        f"    {table}: two different shapes on the row, from before the copies were removed. The "
        f"older version searches by one and shows the other, as it did then: {', '.join(ids)}"
        for table, ids in result["two_shapes_ids"].items()
    ]
    lines += [
        f"  map cells that do not match the shape: {result['map_cells']} "
        f"{'corrected' if done else 'to correct'}",
        f"  types and kinds that do not match the shape: {result['types']} "
        f"{'corrected' if done else 'to correct'}",
        f"  links of location cache rows: {result['cache_links']} "
        f"{'removed' if done else 'to remove'}",
        "",
    ]
    if not done:
        lines.append("Nothing was changed. Run the command again with --apply.")
    elif result["incomplete_ids"]:
        lines.append(
            "The copies are not complete. Correct the rows above and run the command again. Or "
            "accept that the older version can miss these places or show a wrong shape, and start "
            "it."
        )
    else:
        lines.append("Start the older version now.")
    return "\n".join(lines)


def remove_copies(*, apply: bool, engine: Any = None) -> dict[str, Any]:
    """Remove the copies and correct old map cells, or count them. ``engine`` exists for tests."""
    from backfield_db.session import create_direct_engine
    from backfield_entities.geo.linked_places import (
        drop_cache_rows_without_boundary,
        refresh_all_map_cells,
        refresh_all_types,
        remove_outline_copies,
    )
    from sqlmodel import Session

    owned_engine = engine is None
    engine = engine or create_direct_engine()
    try:
        with Session(engine) as session:
            dropped = drop_cache_rows_without_boundary(session, apply=apply)
            tables = remove_outline_copies(session, apply=apply)
            map_cells = refresh_all_map_cells(session, apply=apply)
            types = refresh_all_types(session, apply=apply)
    finally:
        if owned_engine:
            engine.dispose()
    return {
        "applied": apply,
        "map_cells": map_cells,
        "types": types,
        "cache_rows_without_boundary": dropped,
        "tables": {
            table: {
                "copies": count.removed,
                "bytes": count.bytes_removed,
                "different_ids": count.different,
                "replaced_types": count.replaced,
            }
            for table, count in tables.items()
        },
    }


def format_copies_report(result: dict[str, Any]) -> str:
    """The cleanup result as text for the operator."""
    verb = "removed" if result["applied"] else "to remove"
    lines = ["Copies of stored outlines on linked places", ""]
    for table, count in result["tables"].items():
        lines.append(f"  {table}: {count['copies']} {verb} ({count['bytes'] / 1e6:.1f} MB)")
        if count["different_ids"]:
            lines.append(
                f"    not changed, the shape is not the stored outline: "
                f"{', '.join(count['different_ids'])}"
            )
        if count["replaced_types"]:
            old = (
                f"{row_id} ({values['type'] or 'no type'}, {values['kind'] or 'no kind'})"
                for row_id, values in count["replaced_types"].items()
            )
            lines.append(
                "    their type and kind become those of the outline. The database does not "
                f"keep the old ones: {', '.join(old)}"
            )
    lines.append(
        f"  location cache rows whose boundary is gone: {result['cache_rows_without_boundary']} "
        f"{'deleted' if result['applied'] else 'to delete'}"
    )
    cells = "corrected" if result["applied"] else "to correct"
    lines.append(f"  map cells that do not match the outline: {result['map_cells']} {cells}")
    lines.append(f"  types and kinds that do not match the outline: {result['types']} {cells}")
    if not result["applied"]:
        lines += ["", "Nothing was changed. Save this preview to a file, and then use --apply."]
    return "\n".join(lines)


def load_tiger(
    *,
    directory: Path,
    state_fips: str,
    vintage_year: int,
    organization_id: int | None = None,
    dry_run: bool = False,
    source: str | None = None,
    engine: Any = None,
) -> dict[str, Any]:
    """Load the three layers of one state and return the load counts and the review.

    ``source`` and ``engine`` exist for tests. Keep the default source for real data.
    """
    from backfield_db.session import create_direct_engine
    from backfield_entities.geo.boundary_load import load_boundary_layer
    from backfield_entities.geo.tiger import (
        TIGER_KINDS,
        TIGER_SOURCE,
        tiger_feature,
        tiger_file_name,
        tiger_file_url,
        tiger_layer_spec,
        tiger_review,
    )
    from sqlmodel import Session

    paths = {
        kind: directory / tiger_file_name(kind, vintage_year, state_fips) for kind in TIGER_KINDS
    }
    missing = [kind for kind, path in paths.items() if not path.is_file()]
    if missing:
        urls = "\n".join(
            f"  {paths[kind]}  <-  {tiger_file_url(kind, vintage_year, state_fips)}"
            for kind in missing
        )
        raise FileNotFoundError(f"TIGER/Line file(s) not found. Download them first:\n{urls}")

    features: dict[str, list] = {}
    census_areas: dict[str, dict[str, float]] = {}
    for kind in TIGER_KINDS:
        mapped = [
            tiger_feature(kind, attributes, geometry)
            for attributes, geometry in read_tiger_records(paths[kind], state_fips)
        ]
        if not mapped:
            raise ValueError(f"{paths[kind].name} has no record for state FIPS {state_fips}")
        features[kind] = [m.feature for m in mapped]
        census_areas[kind] = {m.feature.external_id: m.census_area_m2 for m in mapped}

    owned_engine = engine is None
    engine = engine or create_direct_engine()
    try:
        with Session(engine) as session:
            transaction = session.begin()
            try:
                loads = {}
                layer_ids = {}
                for kind in TIGER_KINDS:
                    spec = tiger_layer_spec(
                        kind,
                        vintage_year,
                        state_fips,
                        organization_id=organization_id,
                        source=source or TIGER_SOURCE,
                    )
                    load = load_boundary_layer(session, spec, features[kind])
                    loads[kind] = load
                    layer_ids[kind] = load.layer_id
                review = tiger_review(session, layer_ids=layer_ids, census_areas=census_areas)
                if dry_run:
                    transaction.rollback()
                else:
                    transaction.commit()
            except BaseException:
                if transaction.is_active:
                    transaction.rollback()
                raise
    finally:
        if owned_engine:
            engine.dispose()

    largest = review.largest_area_difference
    return {
        "state_fips": state_fips,
        "vintage_year": vintage_year,
        "organization_id": organization_id,
        "dry_run": dry_run,
        "layers": {
            kind: {
                "layer_id": load.layer_id,
                "layer_key": load.layer_key,
                "changed": load.changed,
                "license_created": load.license_created,
                "layer_created": load.layer_created,
                "inserted": load.inserted,
                "updated": load.updated,
                "deleted": load.deleted,
                "unchanged": load.unchanged,
                "map_cells_moved": load.map_cells_moved,
                "places_without_shape": load.places_without_shape,
                "places_with_other_shape": load.places_with_other_shape,
                "overlaps_recorded": load.overlaps is not None,
                "same_source_pairs": (
                    load.overlaps.same_source.pairs_recorded if load.overlaps else None
                ),
            }
            for kind, load in loads.items()
        },
        "review": {
            "places_inside_one_county": review.places_inside_one_county,
            "places_split": [split.model_dump() for split in review.places_split],
            "places_in_no_county": review.places_in_no_county,
            "suspect_shares": [row.model_dump() for row in review.suspect_shares],
            "counties_without_state_parent": review.counties_without_state_parent,
            "area_tolerance": review.area_tolerance,
            "largest_area_difference": (
                {**largest.model_dump(), "relative_difference": largest.relative_difference}
                if largest
                else None
            ),
            "area_outside_tolerance": [
                {**check.model_dump(), "relative_difference": check.relative_difference}
                for check in review.area_outside_tolerance
            ],
            "needs_attention": review.needs_attention,
        },
    }


def format_report(result: dict[str, Any]) -> str:
    """The review as text for the operator."""
    from backfield_entities.geo.tiger import suspect_band_text

    lines = [
        f"TIGER/Line {result['vintage_year']}, state FIPS {result['state_fips']}, owner "
        f"{result['organization_id'] if result['organization_id'] is not None else 'shared'}"
        + (" (dry run, rolled back)" if result["dry_run"] else ""),
        "",
    ]
    for kind, load in result["layers"].items():
        overlaps = (
            f"{load['same_source_pairs']} same-source pairs recorded"
            if load["overlaps_recorded"]
            else "overlaps not recorded again (no shape changed)"
        )
        lines.append(
            f"  {kind:<7} {load['layer_key']}: {load['inserted']} inserted, {load['updated']} "
            f"updated, {load['deleted']} removed, {load['unchanged']} unchanged; {overlaps}"
        )
        if load["map_cells_moved"]:
            lines.append(f"    map cell stored again for {load['map_cells_moved']} linked places")
        if load["places_without_shape"]:
            lines.append(
                f"    {load['places_without_shape']} linked places have no shape now, because "
                "their boundary was removed"
            )
        for table, ids in load["places_with_other_shape"].items():
            lines.append(
                f"    {table}: {len(ids)} lost the link and kept another shape, which can be an "
                f"older outline. Check: {', '.join(ids)}"
            )
    review = result["review"]
    lines += ["", f"Places inside one county: {review['places_inside_one_county']}"]
    lines.append(f"Places split across counties: {len(review['places_split'])}")
    for split in review["places_split"]:
        shares = ", ".join(f"{c['name']} {c['share']:.1%}" for c in split["counties"])
        lines.append(
            f"  {split['name']} ({split['external_id']}): {shares}; parent {split['parent_name']}"
        )
    if review["places_in_no_county"]:
        lines.append(f"Places in no county: {', '.join(review['places_in_no_county'])}")
    if review["suspect_shares"]:
        lines.append(f"Shares in a suspect band ({suspect_band_text()}):")
        for row in review["suspect_shares"]:
            lines.append(
                f"  {row['name']} ({row['external_id']}) in {row['other_name']} "
                f"({row['other_external_id']}): {row['share']:.4%}"
            )
    else:
        lines.append(f"Shares in a suspect band ({suspect_band_text()}): none")
    if review["counties_without_state_parent"]:
        lines.append(
            "Counties whose parent is not the state: "
            + ", ".join(review["counties_without_state_parent"])
        )
    largest = review["largest_area_difference"]
    if largest:
        lines.append(
            f"Largest area difference from ALAND + AWATER: {largest['name']} "
            f"({largest['external_id']}) {largest['relative_difference']:.4%} "
            f"(tolerance {review['area_tolerance']:.2%})"
        )
    for check in review["area_outside_tolerance"]:
        lines.append(
            f"  outside tolerance: {check['name']} ({check['external_id']}) "
            f"{check['relative_difference']:.4%}"
        )
    lines.append("")
    lines.append("Review needed." if review["needs_attention"] else "Nothing to review.")
    return "\n".join(lines)
