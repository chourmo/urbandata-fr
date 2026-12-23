"""The code of the tutorials runs as written.

The ```python blocks of each page of ``docs/tutorials`` run one after the
other, in an empty folder: offline, against a fake data.gouv.fr (API answers
and small files shaped like the real ones, served by the local server), and
against the real data.gouv.fr with the ``network`` marker.
"""

import hashlib
import re
from pathlib import Path

import pytest

from urbandata_fr import DataGouv

TUTORIALS = Path(__file__).parents[1] / "docs" / "tutorials"
BLOCK = re.compile(r"^```python\n(.*?)^```", re.MULTILINE | re.DOTALL)
PAGES = sorted(p for p in TUTORIALS.glob("*.md") if p.name != "index.md")

BAAC = "53698f4ca3a729239d2036df"
HEADER = "Num_Acc;jour;mois;an;hrmn;lum;dep;com;agg;int;atm;col;adr;lat;long"


def caract(year: int, atm: str = "1", col: str = "3") -> bytes:
    """A small file of characteristics, with the quotes of the real ones."""
    rows = [
        [f"{year}00000001", "5", "05", str(year), "15:35", "1", "02", "02363", "1", "1",
         atm, "7", "N/A", "49,51853600", "3,24798300"],
        [f"{year}00000002", "3", "05", str(year), "17:15", "1", "13", "13055", "2", "1",
         "1", col, "Route du Fay", "43,30000000", "5,37000000"],
    ]  # fmt: skip
    lines = [";".join(f'"{v}"' for v in HEADER.split(";"))]
    lines += [";".join(f'"{v}"' for v in row) for row in rows]
    return ("\n".join(lines) + "\n").encode()


FILES = {
    "Caract_2025.csv": caract(2025, atm=" -1"),
    "Caract_2024.csv": caract(2024, col=" -1"),
    "caract-2023.csv": caract(2023),
    "carcteristiques-2022.csv": caract(2022),
    "Usagers_2025.csv": b"Num_Acc;id_usager\n202500000001;1\n",
    "Base de données agrégée des accidents corporels de 2006 à 2011": b"x\n",
}


@pytest.fixture
def fake_datagouv(server, monkeypatch):
    """DataGouv answering with a fake BAAC dataset whose files the server serves."""
    resources = []
    for i, (title, data) in enumerate(FILES.items()):
        name = f"file{i}.csv"
        server.files[f"/{name}"] = data
        resources.append(
            {
                "id": f"r{i}",
                "title": title,
                "type": "main",
                "format": "csv",
                "url": f"{server.url}/{name}",
                "filesize": len(data),
                "checksum": {"type": "sha1", "value": hashlib.sha1(data).hexdigest()},
                "last_modified": "2026-10-30T14:15:00+00:00",
            }
        )
    dataset = {
        "id": BAAC,
        "slug": "bases-de-donnees-annuelles-des-accidents-corporels",
        "title": "Bases de données annuelles des accidents corporels",
        "organization": {"name": "Ministère de l'intérieur"},
        "license": "fr-lo",
        "frequency": "annual",
        "last_update": "2026-12-01",
        "resources": resources,
    }

    def fake_get_json(self, path, **params):
        if path == "datasets/":
            return {"data": [dataset], "next_page": None}
        if path == f"datasets/{BAAC}/":
            return dataset
        raise AssertionError(path)

    monkeypatch.setattr(DataGouv, "_get_json", fake_get_json)


def run_page(page: Path) -> None:
    blocks = BLOCK.findall(page.read_text(encoding="utf-8"))
    assert blocks
    namespace = {"__name__": f"tutorial_{page.stem}"}
    for i, code in enumerate(blocks, 1):
        exec(compile(code, f"{page.name}, block {i}", "exec"), namespace)


def test_pages_found():
    assert [p.stem for p in PAGES] == ["catalog", "datagouv"]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem)
def test_tutorial(page, fake_datagouv, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run_page(page)


@pytest.mark.network
@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem)
def test_tutorial_network(page, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run_page(page)
