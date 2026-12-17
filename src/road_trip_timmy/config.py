"""Settings read from the environment, with defaults that work locally."""

import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("TIMMY_DATA_DIR", "data"))
PRICE_ARCHIVE_DIR = DATA_DIR / "prices"

MITECO_BASE_URL = os.environ.get(
    "MITECO_BASE_URL",
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/PreciosCarburantes",
)
REQUEST_TIMEOUT_S = float(os.environ.get("TIMMY_REQUEST_TIMEOUT_S", "120"))

# The ministry publishes timestamps in Spanish local time.
SOURCE_TIMEZONE = "Europe/Madrid"

# PostgreSQL warehouse the price archive is loaded into.
DATABASE_URL = os.environ.get("TIMMY_DATABASE_URL", "postgresql://timmy:timmy@localhost:5432/timmy")
