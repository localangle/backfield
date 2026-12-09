"""Backfill subcommands for historical data maintenance."""

from __future__ import annotations

import argparse

from backfield_cli import backfill_connections as connections_cmd


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    backfill = subparsers.add_parser(
        "backfill",
        help="Backfill historical Stylebook data",
    )
    commands = backfill.add_subparsers(dest="backfill_command", required=True)
    connections_cmd.register_subcommand(commands)
