"""Repair neighborhood and region locations saved with a city-level name."""

from __future__ import annotations

import argparse
import json
import logging

from backfield_db.session import get_engine
from backfield_entities.entities.location.repair_area_labels import repair_area_location_labels
from sqlmodel import Session

from backfield_cli.console import CONSOLE

logger = logging.getLogger(__name__)

_SAMPLE_LIMIT = 15


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "repair-area-location-labels",
        help=(
            "Rename neighborhoods and regions saved as 'City, ST' and move them to the "
            "canonical for their real name (dry-run by default)"
        ),
    )
    parser.add_argument(
        "--project-id",
        type=int,
        default=None,
        help="Limit repair to one project id",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Commit the renames and moves (default is dry-run)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print every repair as JSON",
    )
    parser.set_defaults(handler=_run)


def _run(args: argparse.Namespace) -> int:
    try:
        with Session(get_engine()) as session:
            result = repair_area_location_labels(
                session,
                project_id=args.project_id,
                dry_run=not bool(args.apply),
            )
            if args.apply:
                session.commit()
    except Exception as error:
        logger.error("Area label repair failed: %s", error)
        CONSOLE.print(f"[red]Area label repair failed: {error}[/red]")
        return 2

    mode = "apply" if args.apply else "dry-run"
    if args.json:
        payload = {
            "mode": mode,
            "project_id": args.project_id,
            "action_counts": result.action_counts(),
            "pruned_canonical_count": result.pruned_canonical_count,
            "repairs": [vars(repair) for repair in result.repairs],
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    CONSOLE.print(f"[bold]Area label repair ({mode})[/bold]")
    CONSOLE.print(f"  rows inspected: {len(result.repairs)}")
    for action, count in sorted(result.action_counts().items()):
        CONSOLE.print(f"  {action}: {count}")
    CONSOLE.print(f"  empty canonicals removed: {result.pruned_canonical_count}")
    for repair in result.repairs[:_SAMPLE_LIMIT]:
        CONSOLE.print(f"    {repair.old_name!r} -> {repair.new_name!r} ({repair.action})")
    return 0
