"""Repair subcommands for ongoing data maintenance."""

from __future__ import annotations

import argparse

from backfield_cli import repair_orphan_connections as orphan_connections_cmd
from backfield_cli import repair_s3_article_sources as s3_article_sources_cmd


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    repair = subparsers.add_parser(
        "repair",
        help="Repair Stylebook and ingest data issues",
    )
    commands = repair.add_subparsers(dest="repair_command", required=True)
    orphan_connections_cmd.register_subcommand(commands)
    s3_article_sources_cmd.register_subcommand(commands)
