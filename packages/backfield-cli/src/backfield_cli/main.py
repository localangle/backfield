"""Backfield CLI entrypoint."""

from __future__ import annotations

import argparse
import sys

from backfield_cli import backfill_connections as backfill_connections_cmd
from backfield_cli import backfill_merge_redirects as backfill_merge_redirects_cmd
from backfield_cli import doctor as doctor_cmd
from backfield_cli import init as init_cmd
from backfield_cli import migrate as migrate_cmd
from backfield_cli import migrate_connection_kg as migrate_connection_kg_cmd
from backfield_cli import organization as organization_cmd
from backfield_cli import repair_area_location_labels as repair_area_location_labels_cmd
from backfield_cli import repair_chain_venue_labels as repair_chain_venue_labels_cmd
from backfield_cli import repair_orphan_connections as repair_orphan_connections_cmd
from backfield_cli import repair_s3_article_sources as repair_s3_article_sources_cmd
from backfield_cli import seed as seed_cmd
from backfield_cli import stack_cmd
from backfield_cli import tenancy_audit as tenancy_audit_cmd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backfield", description="Backfield operator CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)
    migrate_cmd.register_subcommand(subparsers)
    seed_cmd.register_subcommand(subparsers)
    init_cmd.register_subcommand(subparsers)
    doctor_cmd.register_subcommand(subparsers)
    backfill_connections_cmd.register_subcommand(subparsers)
    backfill_merge_redirects_cmd.register_subcommand(subparsers)
    tenancy_audit_cmd.register_subcommand(subparsers)
    repair_area_location_labels_cmd.register_subcommand(subparsers)
    repair_chain_venue_labels_cmd.register_subcommand(subparsers)
    repair_orphan_connections_cmd.register_subcommand(subparsers)
    repair_s3_article_sources_cmd.register_subcommand(subparsers)
    migrate_connection_kg_cmd.register_subcommand(subparsers)
    organization_cmd.register_subcommand(subparsers)
    stack_cmd.register_subcommands(subparsers)
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.error("command required")
    return int(handler(args))


if __name__ == "__main__":
    sys.exit(main())
