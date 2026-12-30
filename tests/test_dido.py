"""Tests of urbandata_fr.dido, against a small local copy of the service."""

import json

import pandas as pd
import pytest

from urbandata_fr import DiDo, validate_download

CSV = (
    '"COMMUNE_CODE";"COMMUNE_NOM";"PARC_2026"\n'
    '"01001";"L\'Abergement";3\n"13055";"Marseille";12\n'
)


def millesime(edition, rows=2):
    return {"millesime": edition, "rows": rows, "date_diffusion": f"{edition}-10"}


DATASET = {
    "id": "d1",
    "title": "Parc",
    "datafiles": [
        {
            "rid": "f1",
            "title": "Données sur le parc (communes)",
            "millesimes": [millesime("2026-06"), millesime("2025-05", rows=9)],
        },
        {"rid": "f2", "title": "Régions", "millesimes": [millesime("2025-05")]},
    ],
}


@pytest.fixture
def dido(server, monkeypatch):
    monkeypatch.setattr(DiDo, "API_URL", server.url)
    server.files["/datasets/d1"] = json.dumps(DATASET).encode()
    options = "withColumnName=true&withColumnDescription=false&withColumnUnit=false"
    for rid, edition in [("f1", "2026-06"), ("f1", "2025-05"), ("f2", "2025-05")]:
        path = f"/datafiles/{rid}/csv?millesime={edition}&{options}"
        server.files[path] = CSV.encode()
    return DiDo()


def test_search_datasets(dido, server):
    server.files["/datasets?page=1&pageSize=all&text=v%C3%A9lo"] = json.dumps(
        {"data": [{"id": "d1", "title": "Parc", "other": 1}]}
    ).encode()
    found = dido.search_datasets("vélo")
    assert found["id"].tolist() == ["d1"] and "other" not in found


def test_search(dido):
    found = dido.search("d1")
    assert found["resource_id"].tolist() == ["f1-2025-05", "f1-2026-06", "f2-2025-05"]
    assert found["rows"].tolist() == [9, 2, 2]
    assert dido.search("d1", title="RÉGIONS")["datafile"].tolist() == ["f2"]
    assert len(dido.search("d1", edition="2025")) == 2


def test_search_latest_is_by_file(dido):
    found = dido.search("d1", latest=True)
    assert found["resource_id"].tolist() == ["f1-2026-06", "f2-2025-05"]


def test_search_nothing(dido, caplog):
    assert dido.search("d1", edition="1999").empty
    assert "No data file" in caplog.text


def test_download_csv(dido, tmp_path):
    [path] = dido.download(tmp_path, dataset="d1", edition="2026", by_edition=True)
    assert path == tmp_path / "2026-06" / "donnees-sur-le-parc-communes_2026-06.csv"
    assert path.read_text(encoding="utf-8") == CSV


def test_download_parquet(dido, server, tmp_path):
    options = {"dataset": "d1", "edition": "2026", "parquet": True}
    [path] = dido.download(tmp_path, **options)
    assert [p.name for p in tmp_path.iterdir()] == [path.name]
    df = pd.read_parquet(path)
    assert df["COMMUNE_CODE"].tolist() == ["01001", "13055"]
    assert df["PARC_2026"].sum() == 15
    asked = len(server.requests)
    assert dido.download(tmp_path, **options) == [path]
    assert len(server.requests) == asked + 1  # the search only


def test_download_with_types(dido, tmp_path):
    [path] = dido.download(
        tmp_path,
        dataset="d1",
        edition="2026",
        parquet=True,
        types={"PARC_2026": "string"},
    )
    assert pd.read_parquet(path)["PARC_2026"].tolist() == ["3", "12"]
    with pytest.raises(ValueError, match="parquet=True"):
        dido.download(tmp_path, dataset="d1", types={"PARC_2026": "string"})


def test_download_refuses_a_truncated_file(dido, tmp_path):
    criteria = {"dataset": "d1", "title": "communes", "edition": "2025"}
    assert dido.download(tmp_path, **criteria) == []
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(OSError, match="downloads failed"):
        dido.download(tmp_path, strict=True, **criteria)


def test_configuration():
    config = {
        "provider": "dido",
        "search": {"dataset": "d1"},
        "options": {"parquet": True},
    }
    assert validate_download(config) == []


@pytest.mark.network
def test_real_service():
    dido = DiDo()
    assert "682c33e7d455a8571c7d00ff" in set(dido.search_datasets("véhicules")["id"])
    found = dido.search("682c33e7d455a8571c7d00ff", latest=True)
    assert len(found) == 1 and found["rows"].iloc[0] > 1_000_000
