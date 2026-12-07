from __future__ import annotations

from urbandata_fr.aom import AomDatasetCollection, AomInfo


def test_by_departement_list_returns_unique_aoms(monkeypatch) -> None:
    async def fake_fetch_all(self, include_geometry: bool = True):
        return [
            AomInfo(
                nom="AOM One",
                insee_commune_principale="75056",
                siren="111",
                forme_juridique="EP",
                departement="75",
            ),
            AomInfo(
                nom="AOM One duplicate",
                insee_commune_principale="75001",
                siren="111",
                forme_juridique="EP",
                departement="75",
            ),
            AomInfo(
                nom="AOM Corse",
                insee_commune_principale="2A004",
                siren="222",
                forme_juridique="EP",
                departement="2A",
            ),
        ]

    monkeypatch.setattr(AomDatasetCollection, "fetch_all", fake_fetch_all)

    client = AomDatasetCollection()
    items = client.by_departement_list_sync(["75", "2A"], include_geometry=False)

    assert len(items) == 2
    assert {item.siren for item in items} == {"111", "222"}


def test_by_departement_empty_code_returns_empty_list(monkeypatch) -> None:
    async def fake_fetch_all(self, include_geometry: bool = True):
        return [
            AomInfo(
                nom="AOM One",
                insee_commune_principale="75056",
                siren="111",
                forme_juridique="EP",
                departement="75",
            )
        ]

    monkeypatch.setattr(AomDatasetCollection, "fetch_all", fake_fetch_all)

    client = AomDatasetCollection()
    items = client.by_departement_sync("   ", include_geometry=False)

    assert items == []
