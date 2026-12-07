from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import aiohttp

try:
    from .utils import API_BASE_URL, AOMS_ENDPOINT, build_authorization_headers
except ImportError:
    from utils import API_BASE_URL, AOMS_ENDPOINT, build_authorization_headers


@dataclass(slots=True)
class AomInfo:
    """Une Autorite Organisatrice de la Mobilite (AOM), telle que retournee par l'API.

    Attributes:
        nom: Nom officiel de l'AOM.
        insee_commune_principale: Code INSEE de la commune principale.
        siren: Numero SIREN (``None`` si absent dans la reponse de l'API).
        forme_juridique: Forme juridique de la structure (ex: ``CA``, ``CU``).
        departement: Numero du departement.
        geometry: Geometrie GeoJSON (``Polygon`` ou ``MultiPolygon``) du territoire
            de l'AOM, ou ``None`` si non chargee (endpoint ``/api/aoms/geojson``
            requis via :meth:`AomDatasetCollection.fetch_all`).
    """

    nom: str
    insee_commune_principale: str
    siren: str | None
    forme_juridique: str
    departement: str
    geometry: dict[str, Any] | None = None


def _aom_from_raw(data: dict[str, Any], geometry: dict[str, Any] | None = None) -> AomInfo:
    """Convertit un dictionnaire brut ``AOMResponse`` en :class:`AomInfo`."""
    return AomInfo(
        nom=str(data.get("nom", "")),
        insee_commune_principale=str(data.get("insee_commune_principale", "")),
        siren=data.get("siren"),
        forme_juridique=str(data.get("forme_juridique", "")),
        departement=str(data.get("departement", "")),
        geometry=geometry,
    )


class AomDatasetCollection:
    """Client pour les endpoints AOM de transport.data.gouv.fr."""

    def __init__(
        self,
        token: str | None = None,
        base_url: str = API_BASE_URL,
        timeout_seconds: int = 30,
    ) -> None:
        self.token = token
        self.base_url = base_url
        self.timeout_seconds = timeout_seconds

    def _make_session(self) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(
            headers=build_authorization_headers(self.token),
            timeout=aiohttp.ClientTimeout(total=self.timeout_seconds),
        )

    async def by_coordinates(self, lon: float, lat: float) -> AomInfo | None:
        url = f"{self.base_url}{AOMS_ENDPOINT}"
        async with self._make_session() as session:
            async with session.get(url, params={"lon": lon, "lat": lat}) as response:
                if response.status == 404:
                    return None
                response.raise_for_status()
                return _aom_from_raw(await response.json())

    async def by_insee(self, insee: str) -> AomInfo | None:
        url = f"{self.base_url}{AOMS_ENDPOINT}/{insee}"
        async with self._make_session() as session:
            async with session.get(url) as response:
                if response.status == 404:
                    return None
                response.raise_for_status()
                return _aom_from_raw(await response.json())

    def by_coordinates_sync(self, lon: float, lat: float) -> AomInfo | None:
        return asyncio.run(self.by_coordinates(lon, lat))

    def by_insee_sync(self, insee: str) -> AomInfo | None:
        return asyncio.run(self.by_insee(insee))

    async def fetch_all(self, include_geometry: bool = True) -> list[AomInfo]:
        url = f"{self.base_url}{AOMS_ENDPOINT}/geojson"
        async with self._make_session() as session:
            async with session.get(url) as response:
                response.raise_for_status()
                data = await response.json()
        if data.get("type") != "FeatureCollection":
            raise ValueError(
                "Format inattendu: /api/aoms/geojson doit retourner une FeatureCollection."
            )
        result: list[AomInfo] = []
        for feature in data.get("features", []):
            if not isinstance(feature, dict):
                continue
            props = feature.get("properties") or {}
            geometry = feature.get("geometry") if include_geometry else None
            result.append(_aom_from_raw(props, geometry=geometry))
        return result

    def fetch_all_sync(self, include_geometry: bool = True) -> list[AomInfo]:
        return asyncio.run(self.fetch_all(include_geometry=include_geometry))

    async def by_insee_list(self, insee_codes: Iterable[str]) -> list[AomInfo]:
        codes = list(insee_codes)
        results = await asyncio.gather(*(self.by_insee(code) for code in codes))

        seen: set[str] = set()
        unique: list[AomInfo] = []
        for aom in results:
            if aom is None:
                continue
            key = aom.siren if aom.siren else aom.insee_commune_principale
            if key not in seen:
                seen.add(key)
                unique.append(aom)
        return unique

    def by_insee_list_sync(self, insee_codes: Iterable[str]) -> list[AomInfo]:
        return asyncio.run(self.by_insee_list(insee_codes))

    async def by_departement(
        self,
        departement: str,
        include_geometry: bool = False,
    ) -> list[AomInfo]:
        target = departement.strip().upper()
        if not target:
            return []
        aoms = await self.fetch_all(include_geometry=include_geometry)
        return [aom for aom in aoms if aom.departement.strip().upper() == target]

    def by_departement_sync(
        self,
        departement: str,
        include_geometry: bool = False,
    ) -> list[AomInfo]:
        return asyncio.run(self.by_departement(departement, include_geometry=include_geometry))

    async def by_departement_list(
        self,
        departements: Iterable[str],
        include_geometry: bool = False,
    ) -> list[AomInfo]:
        targets = {
            departement.strip().upper()
            for departement in departements
            if departement and departement.strip()
        }
        if not targets:
            return []

        aoms = await self.fetch_all(include_geometry=include_geometry)
        unique: list[AomInfo] = []
        seen: set[str] = set()

        for aom in aoms:
            if aom.departement.strip().upper() not in targets:
                continue
            key = aom.siren if aom.siren else aom.insee_commune_principale
            if key in seen:
                continue
            seen.add(key)
            unique.append(aom)
        return unique

    def by_departement_list_sync(
        self,
        departements: Iterable[str],
        include_geometry: bool = False,
    ) -> list[AomInfo]:
        return asyncio.run(
            self.by_departement_list(departements, include_geometry=include_geometry)
        )
