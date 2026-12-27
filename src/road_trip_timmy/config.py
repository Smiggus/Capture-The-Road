"""Settings read from the environment, with defaults that work locally."""

import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("TIMMY_DATA_DIR", "data"))
PRICE_ARCHIVE_DIR = DATA_DIR / "prices"
# Small data kept in the repo so the app works with nothing else set up (relative to where it is started).
SAMPLE_DIR = Path(os.environ.get("TIMMY_SAMPLE_DIR", "data/sample"))

MITECO_BASE_URL = os.environ.get(
    "MITECO_BASE_URL",
    "https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/PreciosCarburantes",
)
REQUEST_TIMEOUT_S = float(os.environ.get("TIMMY_REQUEST_TIMEOUT_S", "120"))

# Public OSRM demo server: light use only, so every route is cached.
OSRM_BASE_URL = os.environ.get("OSRM_BASE_URL", "https://router.project-osrm.org")
ROUTE_CACHE_DIR = Path(os.environ.get("TIMMY_ROUTE_CACHE_DIR", DATA_DIR / "routes"))

OPENWEATHER_BASE_URL = os.environ.get("OPENWEATHER_BASE_URL", "https://api.openweathermap.org/data/2.5")
OPENWEATHER_API_KEY = os.environ.get("OPENWEATHER_API_KEY", "")  # weather is skipped when empty

# Simulated drives behind "How sure is this plan?" in the app. Lower it on a small hosted machine.
MAX_SIMULATIONS = int(os.environ.get("TIMMY_MAX_SIMULATIONS", "10000"))

# The ministry publishes timestamps in Spanish local time.
SOURCE_TIMEZONE = "Europe/Madrid"

# PostgreSQL warehouse the price archive is loaded into.
DATABASE_URL = os.environ.get("TIMMY_DATABASE_URL", "postgresql://timmy:timmy@localhost:5432/timmy")
