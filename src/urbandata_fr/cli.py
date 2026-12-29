"""Command line interface: search and download transport.data.gouv.fr resources."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .transport import TransportDataGouv, log


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="urbandata-fr",
        description="Search and download resources from transport.data.gouv.fr.",
    )
    select = parser.add_argument_group("selection")
    select.add_argument(
        "--aom",
        action="append",
        help="AOM SIREN, main commune INSEE code or name (repeatable).",
    )
    select.add_argument(
        "--aom-departement",
        action="append",
        help="AOMs of a departement, e.g. 13 or 2A (repeatable).",
    )
    select.add_argument("--region", help='Region INSEE code or name, e.g. "Bretagne".')
    select.add_argument(
        "--type",
        default="public-transit",
        help='Dataset type (default: public-transit; "all" for every type).',
    )
    select.add_argument("--format", help="Resource format, e.g. GTFS, NeTEx, GeoJSON.")
    select.add_argument(
        "--resource-type", help="Resource type, e.g. main, documentation."
    )
    select.add_argument("--dataset", help="Dataset id, slug or text in its title.")
    select.add_argument("--title", help="Text in the resource title.")
    select.add_argument(
        "--last",
        action="store_true",
        help="Keep the most recent resource of each dataset, type and format.",
    )
    select.add_argument(
        "--realtime",
        action="store_true",
        help="Keep real-time feeds (GTFS-RT, GBFS, SIRI) when no format is given.",
    )
    select.add_argument(
        "--unavailable",
        action="store_true",
        help="Keep resources flagged as unavailable.",
    )
    select.add_argument(
        "--max-files", type=int, help="Download at most this many files."
    )

    out = parser.add_argument_group("download")
    out.add_argument(
        "--output-dir",
        type=Path,
        default=Path("downloads"),
        help="Destination folder (default: downloads).",
    )
    out.add_argument(
        "--overwrite", action="store_true", help="Download again files already present."
    )
    out.add_argument(
        "--concurrency",
        type=int,
        default=5,
        help="Simultaneous downloads (default: 5).",
    )
    out.add_argument(
        "--timeout",
        type=float,
        default=60,
        help="Network timeout in seconds (default: 60).",
    )
    out.add_argument("--token", help="API token, optional.")
    out.add_argument(
        "--dry-run", action="store_true", help="List the resources without downloading."
    )

    lists = parser.add_argument_group("listing")
    lists.add_argument(
        "--list-filters",
        action="store_true",
        help="List dataset types, resource types and formats, then exit.",
    )
    lists.add_argument(
        "--list-aoms", action="store_true", help="List the AOMs, then exit."
    )
    lists.add_argument(
        "--list-types", action="store_true", help="List dataset types, then exit."
    )
    lists.add_argument(
        "--list-formats", action="store_true", help="List formats, then exit."
    )

    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Logging level (default: INFO).",
    )
    return parser.parse_args(argv)


def _print_list(name: str, values) -> None:
    print(f"{name} ({len(values)}):")
    for value in values:
        print(f"- {value}")


def run(args: argparse.Namespace) -> int:
    api = TransportDataGouv(timeout=args.timeout, token=args.token)
    dataset_type = None if args.type == "all" else args.type

    if args.list_aoms:
        aoms = api.aoms().sort_values("nom")
        _print_list("AOMs", [f"{a.nom} ({a.siren})" for a in aoms.itertuples()])
        return 0
    if args.list_filters or args.list_types or args.list_formats:
        filters = api.filters(type=dataset_type)
        if args.list_filters or args.list_types:
            _print_list("Dataset types", api.filters()["types"])
        if args.list_filters:
            _print_list("Resource types", filters["resource_types"])
        if args.list_filters or args.list_formats:
            _print_list("Formats", filters["formats"])
        return 0

    resources = api.search(
        aom=args.aom,
        departement=args.aom_departement,
        region=args.region,
        type=dataset_type,
        format=args.format,
        title=args.title,
        dataset=args.dataset,
        resource_type=args.resource_type,
        available_only=not args.unavailable,
        realtime=args.realtime,
        latest=args.last,
    )
    if args.max_files is not None:
        resources = resources.head(args.max_files)
    log.info("%d resources selected", len(resources))

    if args.dry_run:
        for r in resources.itertuples():
            print(f"{r.dataset_title} | {r.type} | {r.format} | {r.updated} | {r.url}")
        return 0
    if resources.empty:
        return 0

    paths = api.download(
        args.output_dir,
        resources=resources,
        overwrite=args.overwrite,
        max_concurrent=args.concurrency,
    )
    n = resources["resource_id"].nunique()
    log.info("%d of %d files in %s", len(paths), n, args.output_dir)
    return 0 if len(paths) == n else 1


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(message)s")
    try:
        raise SystemExit(run(args))
    except ValueError as e:  # unknown or ambiguous AOM / region
        log.error("%s", e)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
