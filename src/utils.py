from __future__ import annotations

import logging
from pathlib import Path

API_BASE_URL = "https://transport.data.gouv.fr"
DATASETS_ENDPOINT = "/api/datasets"
AOMS_ENDPOINT = "/api/aoms"
DEFAULT_OUTPUT_DIR = Path("downloads")
DEFAULT_CONCURRENCY = 5
CHUNK_SIZE = 1024 * 64
LOGGER = logging.getLogger("pan")


def build_authorization_headers(token: str | None) -> dict[str, str]:
    """Construit les en-tetes HTTP d'authentification si un token est fourni."""
    if not token:
        return {}
    return {"Authorization": token}
