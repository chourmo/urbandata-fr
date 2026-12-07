from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from .aom import AomDatasetCollection
from .pan import PanDatasetCollection
from .utils import DEFAULT_CONCURRENCY, LOGGER


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Parse les datasets de transport.data.gouv.fr et telecharge leurs ressources."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("downloads"),
        help="Repertoire de sortie pour les fichiers telecharges.",
    )
    parser.add_argument(
        "--format",
        dest="resource_format",
        default=None,
        help="Filtre les ressources par format (ex: GTFS, NeTEx, GeoJSON).",
    )
    parser.add_argument(
        "--aom",
        action="append",
        default=None,
        help=(
            "Selectionne une ou plusieurs AOM (siren ou nom). "
            "Option repetable: --aom 200069193 --aom Ile-de-France Mobilites"
        ),
    )
    parser.add_argument(
        "--aom-departement",
        action="append",
        default=None,
        help=(
            "Selectionne les AOM d'un ou plusieurs departements. "
            "Option repetable: --aom-departement 75 --aom-departement 2A"
        ),
    )
    parser.add_argument(
        "--data-type",
        action="append",
        default=None,
        help=(
            "Selectionne un ou plusieurs types de donnees (champ resource.type). "
            "Option repetable: --data-type public-transit"
        ),
    )
    parser.add_argument(
        "--contains",
        default=None,
        help="Filtre les datasets dont le titre contient ce texte.",
    )
    parser.add_argument(
        "--dataset-limit",
        type=int,
        default=None,
        help="Limite le nombre de datasets a traiter.",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="Limite le nombre de fichiers a telecharger apres filtrage.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help="Nombre maximum de telechargements simultanes.",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Token API optionnel (envoye dans l'en-tete Authorization).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Affiche les ressources trouvees sans telechargement.",
    )
    parser.add_argument(
        "--list-filters",
        action="store_true",
        help=(
            "Affiche les AOM, types de donnees et formats disponibles "
            "dans les datasets charges, puis quitte."
        ),
    )
    parser.add_argument(
        "--list-aoms",
        action="store_true",
        help="Affiche uniquement les AOM disponibles, puis quitte.",
    )
    parser.add_argument(
        "--list-data-types",
        action="store_true",
        help="Affiche uniquement les types de donnees disponibles, puis quitte.",
    )
    parser.add_argument(
        "--list-formats",
        action="store_true",
        help="Affiche uniquement les formats disponibles, puis quitte.",
    )
    parser.add_argument(
        "--last",
        action="store_true",
        help=(
            "Pour chaque combinaison (dataset, type, format), conserve uniquement "
            "la ressource la plus recente."
        ),
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Niveau de verbosité des logs (defaut: INFO).",
    )
    return parser.parse_args()


async def run(args: argparse.Namespace) -> int:
    output_dir: Path = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    collection = await PanDatasetCollection.from_api(token=args.token)
    LOGGER.info("Datasets recus: %s", len(collection.datasets))

    should_list_any = (
        args.list_filters or args.list_aoms or args.list_data_types or args.list_formats
    )
    if should_list_any:
        aoms, data_types, formats = collection.available_filters(
            contains=args.contains,
            dataset_limit=args.dataset_limit,
        )
        show_all = args.list_filters or not (
            args.list_aoms or args.list_data_types or args.list_formats
        )

        if show_all or args.list_aoms:
            LOGGER.info("AOM disponibles: %s", len(aoms))
            for value in aoms:
                LOGGER.info("- %s", value)

        if show_all or args.list_data_types:
            LOGGER.info("Types de donnees disponibles: %s", len(data_types))
            for value in data_types:
                LOGGER.info("- %s", value)

        if show_all or args.list_formats:
            LOGGER.info("Formats disponibles: %s", len(formats))
            for value in formats:
                LOGGER.info("- %s", value)

        return 0

    selected_aoms = list(args.aom) if args.aom else []
    if args.aom_departement:
        client = AomDatasetCollection(token=args.token)
        aoms_from_departements = await client.by_departement_list(
            departements=args.aom_departement,
            include_geometry=False,
        )
        for aom in aoms_from_departements:
            if aom.siren:
                selected_aoms.append(aom.siren)
            elif aom.nom:
                selected_aoms.append(aom.nom)

    if selected_aoms:
        seen: set[str] = set()
        deduped: list[str] = []
        for value in selected_aoms:
            key = value.strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(value)
        selected_aoms = deduped
    else:
        selected_aoms = None

    resources = collection.select_resources(
        aoms=selected_aoms,
        data_types=args.data_type,
        resource_formats=[args.resource_format] if args.resource_format else None,
        contains=args.contains,
        dataset_limit=args.dataset_limit,
        last_only=args.last,
    )

    if args.max_files is not None:
        resources = resources[: args.max_files]

    LOGGER.info("Ressources retenues: %s", len(resources))

    if not resources:
        LOGGER.info("Aucune ressource a traiter.")
        return 0

    if args.dry_run:
        for item in resources:
            LOGGER.info(
                "- %s | type=%s | format=%s | available=%s | %s",
                item.dataset_title,
                item.resource_type,
                item.resource_format,
                item.is_available,
                item.url,
            )
        return 0

    results = await collection.download_resources(
        resources=resources,
        output_dir=output_dir,
        concurrency=args.concurrency,
        token=args.token,
    )

    success_count = sum(1 for ok, _ in results if ok)
    fail_count = len(results) - success_count
    for ok, message in results:
        if ok:
            LOGGER.info(message)
        else:
            LOGGER.error(message)

    LOGGER.info("Telechargements termines. Succes=%s, Echecs=%s", success_count, fail_count)
    return 0 if fail_count == 0 else 1


def main() -> None:
    args = parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(message)s")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
