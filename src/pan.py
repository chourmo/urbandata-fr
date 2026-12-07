from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import aiohttp

try:
    from .aom import AomInfo
    from .utils import (
        API_BASE_URL,
        CHUNK_SIZE,
        DATASETS_ENDPOINT,
        DEFAULT_CONCURRENCY,
        LOGGER,
        build_authorization_headers,
    )
except ImportError:
    from aom import AomInfo
    from utils import (
        API_BASE_URL,
        CHUNK_SIZE,
        DATASETS_ENDPOINT,
        DEFAULT_CONCURRENCY,
        LOGGER,
        build_authorization_headers,
    )


@dataclass(slots=True)
class PanRessourceItem:
    """Une ressource telechargeable associee a un dataset.

    Attributes:
        dataset_id: Identifiant datagouv du dataset parent.
        dataset_title: Titre lisible du dataset parent.
        resource_id: Identifiant transport.data.gouv.fr de la ressource.
        resource_title: Titre lisible de la ressource.
        resource_type: Categorie fonctionnelle (ex: ``main``, ``documentation``,
            ``api``, ``other``).
        resource_format: Format du fichier (ex: ``GTFS``, ``NeTEx``, ``GeoJSON``).
        url: URL stable de telechargement du fichier.
        is_available: ``True`` si la ressource est accessible au moment
            de la collecte.
        aoms: Noms et numeros SIREN des AOM propriétaires du dataset.
        updated: Horodatage ISO 8601 de la derniere mise a jour (chaine vide
            si inconnu). Utilise pour la deduplication ``last_only``.
    """

    dataset_id: str
    dataset_title: str
    resource_id: int | str
    resource_title: str
    resource_type: str
    resource_format: str
    url: str
    is_available: bool
    aoms: tuple[str, ...]
    updated: str = ""


@dataclass(slots=True)
class PanDatasetItem:
    """Un dataset tel que retourne par ``/api/datasets``, sous forme normalisee.

    Attributes:
        dataset_id: Identifiant datagouv (egal au champ ``id`` de l'API).
        dataset_title: Titre du dataset.
        legal_aoms: Noms et SIREN de toutes les AOM proprietaires, tels
            qu'extraits de ``legal_owners`` (type ``aom`` uniquement).
        resources: Tuple de :class:`PanRessourceItem` valides (URL presente).
    """

    dataset_id: str
    dataset_title: str
    legal_aoms: tuple[str, ...]
    resources: tuple[PanRessourceItem, ...]


# ---------------------------------------------------------------------------
# Helpers internes
# ---------------------------------------------------------------------------


def sanitize_filename(raw: str) -> str:
    """Remplace les caracteres non-ASCII/speciaux par ``_`` pour un nom de fichier sur."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._")
    return cleaned or "resource"


def extension_from_url(url: str) -> str:
    """Extrait l'extension du chemin d'une URL (ex: ``.zip``, ``.json``).

    Retourne une chaine vide si aucune extension valide n'est trouvee
    (longueur hors du range 1-10 caracteres).
    """
    path = unquote(urlparse(url).path)
    suffix = Path(path).suffix
    if suffix and 1 <= len(suffix) <= 10:
        return suffix.lower()
    return ""


def build_filename(item: PanRessourceItem) -> str:
    """Construit un nom de fichier local unique et lisible pour une ressource.

    Format: ``<dataset_title>__<resource_id>__<resource_title><ext>``
    Les composantes sont tronquees et assainies pour etre compatibles
    avec tous les systemes de fichiers.
    """
    dataset = sanitize_filename(item.dataset_title)[:60]
    title = sanitize_filename(item.resource_title)[:80]
    fmt = sanitize_filename(item.resource_format.lower())
    ext = extension_from_url(item.url)
    if not ext and fmt:
        ext = f".{fmt}"
    return f"{dataset}__{item.resource_id}__{title}{ext}"


def _normalize_set(values: Iterable[str] | None) -> set[str] | None:
    if values is None:
        return None
    normalized = {value.strip().lower() for value in values if value and value.strip()}
    return normalized or None


def _extract_legal_aoms(dataset: dict[str, Any]) -> tuple[str, ...]:
    out: list[str] = []
    for owner in dataset.get("legal_owners", []):
        if not isinstance(owner, dict):
            continue
        if owner.get("type") != "aom":
            continue
        name = str(owner.get("name", "")).strip()
        siren = str(owner.get("siren", "")).strip()
        if name:
            out.append(name)
        if siren:
            out.append(siren)
    return tuple(out)


def _resource_from_raw(
    dataset_id: str,
    dataset_title: str,
    legal_aoms: tuple[str, ...],
    resource: dict[str, Any],
) -> PanRessourceItem | None:
    url = str(resource.get("url", "")).strip()
    if not url:
        return None
    fmt = str(resource.get("format", "")).strip()
    return PanRessourceItem(
        dataset_id=dataset_id,
        dataset_title=dataset_title,
        resource_id=resource.get("id", "unknown"),
        resource_title=str(resource.get("title", "resource")),
        resource_type=str(resource.get("type", "unknown")),
        resource_format=fmt or "unknown",
        url=url,
        is_available=bool(resource.get("is_available", False)),
        aoms=legal_aoms,
        updated=str(resource.get("updated", "") or ""),
    )


# ---------------------------------------------------------------------------
# Réseau
# ---------------------------------------------------------------------------


async def fetch_datasets(
    session: aiohttp.ClientSession, base_url: str = API_BASE_URL
) -> list[dict[str, Any]]:
    """Appelle ``GET /api/datasets`` et retourne la liste brute des datasets.

    Args:
        session: Session aiohttp active a reutiliser.
        base_url: Racine de l'API (defaut: ``https://transport.data.gouv.fr``).

    Returns:
        Liste de dictionnaires JSON correspondant au schema ``DatasetsResponse``
        de l'API OpenAPI.

    Raises:
        aiohttp.ClientResponseError: Si le serveur repond avec un code HTTP >= 400.
        ValueError: Si la reponse n'est pas une liste JSON.
    """
    url = f"{base_url}{DATASETS_ENDPOINT}"
    async with session.get(url) as response:
        response.raise_for_status()
        payload = await response.json()
        if not isinstance(payload, list):
            raise ValueError("Format inattendu: /api/datasets doit retourner une liste.")
        return payload


async def download_one(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    item: PanRessourceItem,
    output_dir: Path,
) -> tuple[bool, str]:
    """Telecharge une ressource en streaming vers ``output_dir``.

    Le telechargement est protege par un ``semaphore`` pour limiter
    la concurrence globale. Le fichier de destination est construit
    par :func:`build_filename`.

    Args:
        session: Session aiohttp partagee.
        semaphore: Semaphore controlant le nombre de telechargements simultanes.
        item: Ressource a telecharger.
        output_dir: Dossier de destination (doit exister).

    Returns:
        Tuple ``(succes, message)`` ou ``succes`` est ``True`` en cas de
        reussite et ``message`` decrit le resultat ou l'erreur.
    """
    filename = build_filename(item)
    destination = output_dir / filename

    async with semaphore:
        try:
            async with session.get(item.url) as response:
                response.raise_for_status()
                with destination.open("wb") as file_handle:
                    async for chunk in response.content.iter_chunked(CHUNK_SIZE):
                        file_handle.write(chunk)
            return True, f"OK   {destination.name}"
        except Exception as exc:  # noqa: BLE001
            return False, f"FAIL {destination.name} -> {exc}"


# ---------------------------------------------------------------------------
# Classe principale
# ---------------------------------------------------------------------------


class PanDatasetCollection:
    """Collection de datasets du Point d'Acces National (PAN) transport.data.gouv.fr.

    Charge l'integralite des datasets via l'API REST puis expose des methodes
    de filtrage et de telechargement utilisables en librairie ou depuis le CLI.

    Attributes:
        datasets: Liste des datasets normalises sous forme de :class:`PanDatasetItem`.
        raw_datasets: Donnees JSON brutes telles que retournees par l'API
            (utile pour acceder aux champs non normalises).

    Example::

        collection = await PanDatasetCollection.from_api()
        resources = collection.select_resources(
            aoms=["200069193"],
            resource_formats=["GTFS"],
            last_only=True,
        )
        await collection.download_resources(resources, output_dir=Path("data"))
    """

    def __init__(self, datasets: list[PanDatasetItem], raw_datasets: list[dict[str, Any]]) -> None:
        self.datasets = datasets
        self.raw_datasets = raw_datasets

    @classmethod
    async def from_api(
        cls,
        token: str | None = None,
        base_url: str = API_BASE_URL,
        timeout_seconds: int = 300,
    ) -> "PanDatasetCollection":
        """Cree une collection en chargeant tous les datasets depuis l'API.

        Args:
            token: Token d'authentification optionnel (header ``Authorization``).
                Obtenable depuis https://transport.data.gouv.fr/espace_reutilisateur.
            base_url: URL de base de l'API (defaut: ``https://transport.data.gouv.fr``).
            timeout_seconds: Timeout total de la requete HTTP en secondes.

        Returns:
            Une nouvelle instance :class:`PanDatasetCollection` avec tous les
            datasets disponibles.
        """
        headers = build_authorization_headers(token)

        timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            datasets = await fetch_datasets(session, base_url=base_url)
        return cls.from_raw(datasets)

    @classmethod
    def from_raw(cls, datasets: list[dict[str, Any]]) -> "PanDatasetCollection":
        """Cree une collection a partir de donnees JSON brutes deja chargees.

        Utile pour les tests ou pour travailler sur un cache local sans
        rappeler l'API.

        Args:
            datasets: Liste de dictionnaires au format ``DatasetsResponse``
                (schema OpenAPI de l'API transport).

        Returns:
            Une nouvelle instance :class:`PanDatasetCollection`.
        """
        parsed: list[PanDatasetItem] = []
        for dataset in datasets:
            dataset_title = str(dataset.get("title", ""))
            dataset_id = str(dataset.get("id") or dataset.get("datagouv_id") or "unknown")
            legal_aoms = _extract_legal_aoms(dataset)

            resources: list[PanRessourceItem] = []
            for resource in dataset.get("resources", []):
                if not isinstance(resource, dict):
                    continue
                item = _resource_from_raw(dataset_id, dataset_title, legal_aoms, resource)
                if item is not None:
                    resources.append(item)

            parsed.append(
                PanDatasetItem(
                    dataset_id=dataset_id,
                    dataset_title=dataset_title,
                    legal_aoms=legal_aoms,
                    resources=tuple(resources),
                )
            )

        return cls(datasets=parsed, raw_datasets=datasets)

    def _normalize_aom_filter_values(
        self,
        aoms: str | "AomInfo" | Iterable[str | "AomInfo"] | None,
    ) -> set[str] | None:
        values: list[str] = []

        def add_info(info: "AomInfo") -> None:
            if info.siren:
                values.append(info.siren)
            if info.nom:
                values.append(info.nom)

        if aoms is None:
            return None

        if isinstance(aoms, str):
            values.append(aoms)
            return _normalize_set(values)

        if isinstance(aoms, AomInfo):
            add_info(aoms)
            return _normalize_set(values)

        for value in aoms:
            if isinstance(value, str):
                values.append(value)
                continue
            if isinstance(value, AomInfo):
                add_info(value)
                continue
            raise TypeError("aoms doit contenir des str ou AomInfo.")

        return _normalize_set(values)

    def select_resources(
        self,
        aoms: str | "AomInfo" | Iterable[str | "AomInfo"] | None = None,
        data_types: Iterable[str] | None = None,
        resource_formats: Iterable[str] | None = None,
        contains: str | None = None,
        dataset_limit: int | None = None,
        only_available: bool = False,
        last_only: bool = False,
    ) -> list[PanRessourceItem]:
        """Filtre et retourne les ressources selon les criteres fournis.

        Tous les filtres sont cumulatifs (AND). Les comparaisons de chaines
        sont insensibles a la casse.

        Args:
            aoms: Restriction aux datasets dont au moins une AOM correspond
                a l'un des noms ou SIREN donnes. Accepte:
                - un ``str`` (SIREN ou nom),
                - un :class:`AomInfo`,
                - ou un iterable melangeant ces types.
            data_types: Restriction aux ressources dont ``resource_type``
                est dans cette liste (ex: ``["main", "api"]``).
            resource_formats: Restriction aux ressources dont ``resource_format``
                est dans cette liste (ex: ``["GTFS", "NeTEx"]``).
            contains: Sous-chaine recherchee dans le titre du dataset
                (insensible a la casse).
            dataset_limit: Nombre maximum de datasets a parcourir.
            only_available: Si ``True``, exclut les ressources dont
                ``is_available`` est ``False``.
            last_only: Si ``True``, deduplique par ``(dataset_id, type, format)``
                et ne conserve que la ressource dont ``updated`` est le plus recent.
                La comparaison est lexicographique, valide pour les dates ISO 8601.

        Returns:
            Liste de :class:`PanRessourceItem` correspondant aux criteres.
        """
        selected_datasets = self.datasets[:dataset_limit] if dataset_limit else self.datasets

        target_aoms = self._normalize_aom_filter_values(aoms)
        target_types = _normalize_set(data_types)
        target_formats = _normalize_set(resource_formats)
        contains_lower = contains.lower() if contains else None

        out: list[PanRessourceItem] = []
        for dataset in selected_datasets:
            if contains_lower and contains_lower not in dataset.dataset_title.lower():
                continue

            dataset_aoms = _normalize_set(dataset.legal_aoms)
            if target_aoms and (not dataset_aoms or target_aoms.isdisjoint(dataset_aoms)):
                continue

            for resource in dataset.resources:
                if target_types and resource.resource_type.lower() not in target_types:
                    continue
                if target_formats and resource.resource_format.lower() not in target_formats:
                    continue
                if only_available and not resource.is_available:
                    continue
                out.append(resource)

        if not last_only:
            return out

        # Déduplique par (dataset_id, type, format), garde le plus récent
        best: dict[tuple[str, str, str], PanRessourceItem] = {}
        for resource in out:
            key = (resource.dataset_id, resource.resource_type, resource.resource_format)
            existing = best.get(key)
            if existing is None or resource.updated > existing.updated:
                best[key] = resource
        return list(best.values())

    def available_filters(
        self,
        contains: str | None = None,
        dataset_limit: int | None = None,
    ) -> tuple[list[str], list[str], list[str]]:
        """Retourne les valeurs distinctes utilisables comme filtres dans la collection.

        Permet de decouvrir les filtres pertinents avant d'appeler
        :meth:`select_resources`.

        Args:
            contains: Limite l'exploration aux datasets dont le titre
                contient cette sous-chaine.
            dataset_limit: Nombre maximum de datasets a parcourir.

        Returns:
            Triplet ``(aoms, data_types, formats)`` de listes triees:

            - ``aoms``: Noms et SIREN de toutes les AOM presentes.
            - ``data_types``: Valeurs distinctes de ``resource_type``.
            - ``formats``: Valeurs distinctes de ``resource_format``.
        """
        selected_datasets = self.datasets[:dataset_limit] if dataset_limit else self.datasets
        contains_lower = contains.lower() if contains else None

        aoms: set[str] = set()
        data_types: set[str] = set()
        formats: set[str] = set()

        for dataset in selected_datasets:
            if contains_lower and contains_lower not in dataset.dataset_title.lower():
                continue
            aoms.update(value for value in dataset.legal_aoms if value)
            for resource in dataset.resources:
                if resource.resource_type:
                    data_types.add(resource.resource_type)
                if resource.resource_format:
                    formats.add(resource.resource_format)

        return sorted(aoms), sorted(data_types), sorted(formats)

    async def download_resources(
        self,
        resources: list[PanRessourceItem],
        output_dir: Path,
        concurrency: int = DEFAULT_CONCURRENCY,
        token: str | None = None,
    ) -> list[tuple[bool, str]]:
        """Telecharge en parallele une liste de ressources vers ``output_dir``.

        Les fichiers sont ecrits en streaming par blocs de :data:`CHUNK_SIZE`
        octets. La concurrence est limitee par ``concurrency``.

        Args:
            resources: Liste de ressources a telecharger, typiquement issue
                de :meth:`select_resources`.
            output_dir: Dossier de destination. Cree automatiquement si absent.
            concurrency: Nombre maximum de telechargements simultanes.
            token: Token API optionnel transmis dans ``Authorization``.

        Returns:
            Liste de tuples ``(succes, message)`` dans le meme ordre que
            ``resources``. ``succes`` est ``True`` si le fichier a ete ecrit
            sans erreur.
        """
        output_dir.mkdir(parents=True, exist_ok=True)
        headers = build_authorization_headers(token)

        connector = aiohttp.TCPConnector(limit=max(concurrency * 2, 10))
        timeout = aiohttp.ClientTimeout(total=300)
        semaphore = asyncio.Semaphore(max(1, concurrency))

        async with aiohttp.ClientSession(
            headers=headers, timeout=timeout, connector=connector
        ) as session:
            tasks = [download_one(session, semaphore, item, output_dir) for item in resources]
            return await asyncio.gather(*tasks)


# ---------------------------------------------------------------------------
# Helpers publics synchrones
# ---------------------------------------------------------------------------


def parse_resources(
    datasets: list[dict[str, Any]],
    resource_format: str | None,
    contains: str | None,
    dataset_limit: int | None,
) -> list[PanRessourceItem]:
    collection = PanDatasetCollection.from_raw(datasets)
    formats = [resource_format] if resource_format else None
    return collection.select_resources(
        resource_formats=formats,
        contains=contains,
        dataset_limit=dataset_limit,
    )


def load_collection_sync(token: str | None = None) -> PanDatasetCollection:
    """Charge la collection depuis l'API de facon synchrone.

    Wrapper bloquant autour de :meth:`PanDatasetCollection.from_api`,
    adapte aux scripts non-async et aux notebooks.

    Args:
        token: Token d'authentification optionnel.

    Returns:
        Instance :class:`PanDatasetCollection` prete a l'emploi.
    """
    return asyncio.run(PanDatasetCollection.from_api(token=token))


def select_resources_sync(
    token: str | None = None,
    aoms: str | "AomInfo" | Iterable[str | "AomInfo"] | None = None,
    data_types: Iterable[str] | None = None,
    resource_formats: Iterable[str] | None = None,
    contains: str | None = None,
    dataset_limit: int | None = None,
    only_available: bool = False,
    last_only: bool = False,
) -> list[PanRessourceItem]:
    """Charge la collection et filtre les ressources en une seule etape synchrone.

    Raccourci combine de :func:`load_collection_sync` et
    :meth:`PanDatasetCollection.select_resources`. Tous les arguments de filtrage
    sont identiques a ceux de :meth:`~PanDatasetCollection.select_resources`.

    Args:
        token: Token d'authentification optionnel.
        aoms: Filtrer par AOM. Accepte ``str``, :class:`AomInfo`,
            ou un iterable de ces types.
        data_types: Filtrer par type de ressource.
        resource_formats: Filtrer par format de fichier.
        contains: Sous-chaine dans le titre du dataset.
        dataset_limit: Nombre maximum de datasets a parcourir.
        only_available: Exclure les ressources non disponibles.
        last_only: Ne garder que la ressource la plus recente par
            ``(dataset, type, format)``.

    Returns:
        Liste de :class:`PanRessourceItem` correspondant aux criteres.
    """
    collection = load_collection_sync(token=token)
    return collection.select_resources(
        aoms=aoms,
        data_types=data_types,
        resource_formats=resource_formats,
        contains=contains,
        dataset_limit=dataset_limit,
        only_available=only_available,
        last_only=last_only,
    )
