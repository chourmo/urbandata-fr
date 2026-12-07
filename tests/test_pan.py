from __future__ import annotations

from urbandata_fr.aom import AomInfo
from urbandata_fr.pan import PanDatasetCollection


def _sample_datasets() -> list[dict]:
    return [
        {
            "id": "ds-1",
            "title": "Dataset A",
            "legal_owners": [{"type": "aom", "name": "AOM Test", "siren": "123456789"}],
            "resources": [
                {
                    "id": 1,
                    "title": "R1 old",
                    "type": "public-transit",
                    "format": "GTFS",
                    "url": "https://example.org/r1-old.zip",
                    "is_available": True,
                    "updated": "2024-01-01T00:00:00",
                },
                {
                    "id": 2,
                    "title": "R1 new",
                    "type": "public-transit",
                    "format": "GTFS",
                    "url": "https://example.org/r1-new.zip",
                    "is_available": True,
                    "updated": "2024-02-01T00:00:00",
                },
            ],
        },
        {
            "id": "ds-2",
            "title": "Dataset B",
            "legal_owners": [{"type": "aom", "name": "Other AOM", "siren": "987654321"}],
            "resources": [
                {
                    "id": 3,
                    "title": "R2",
                    "type": "bike-sharing",
                    "format": "GBFS",
                    "url": "https://example.org/r2.json",
                    "is_available": False,
                    "updated": "2024-01-15T00:00:00",
                }
            ],
        },
    ]


def test_from_raw_parses_datasets_and_resources() -> None:
    collection = PanDatasetCollection.from_raw(_sample_datasets())

    assert len(collection.datasets) == 2
    assert collection.datasets[0].dataset_id == "ds-1"
    assert len(collection.datasets[0].resources) == 2


def test_select_resources_with_aominfo() -> None:
    collection = PanDatasetCollection.from_raw(_sample_datasets())
    aom = AomInfo(
        nom="AOM Test",
        insee_commune_principale="75056",
        siren="123456789",
        forme_juridique="EP",
        departement="75",
    )

    resources = collection.select_resources(aoms=aom)

    assert len(resources) == 2
    assert all(item.dataset_id == "ds-1" for item in resources)


def test_select_resources_last_only_keeps_most_recent() -> None:
    collection = PanDatasetCollection.from_raw(_sample_datasets())

    resources = collection.select_resources(
        aoms=["123456789"],
        data_types=["public-transit"],
        resource_formats=["gtfs"],
        last_only=True,
    )

    assert len(resources) == 1
    assert resources[0].resource_title == "R1 new"
    assert resources[0].updated == "2024-02-01T00:00:00"


def test_select_resources_only_available_filters_unavailable() -> None:
    collection = PanDatasetCollection.from_raw(_sample_datasets())

    resources = collection.select_resources(only_available=True)

    assert len(resources) == 2
    assert all(item.is_available for item in resources)
