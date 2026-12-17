# Road Trip Timmy

Plans the cheapest refuelling stops for a road trip in Spain, for your car and fuel type, and shows the weather at each stop for the time you will be there. Built on Polars, using official Spanish fuel prices (MITECO), OpenStreetMap routing (OSRM) and OpenWeatherMap.

Next milestone after [Weather Boy](https://github.com/Smiggus/Weather-Boy). See the [business case](docs/business-case.md).

## Run

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12.

```bash
uv sync
uv run pytest
```

## Price ingestion (Dagster)

The daily fuel price snapshot is a Dagster asset, `fuel_price_snapshot`. It fetches every station from the MITECO API, cleans the data in Polars and writes Parquet partitioned by date. A schedule runs it every day at 07:17 Spanish time.

```bash
docker compose up --build        # Dagster UI on http://localhost:3000
```

Or without Docker:

```bash
uv run dagster dev -m road_trip_timmy.orchestration.definitions
```

Set `TIMMY_DATA_DIR` to change where the archive is written (default `data/`).

## Postgres

The Parquet archive is the source of truth. The loader copies it into PostgreSQL so the app can query prices with SQL: a `stations` table (one row per station, updated on each load) and a `fuel_prices` table (one row per day, station and fuel, with an index for price history).

Each day is loaded in its own transaction: the stations are upserted and that day's prices are deleted and inserted again. This matches the archive, which overwrites one file per day, so loading the same day twice gives the same rows. Loading an older day never overwrites newer station data.

The Dagster asset `fuel_prices_postgres` runs right after `fuel_price_snapshot` and loads the day it just wrote. To load (or backfill) by hand:

```bash
export TIMMY_DATABASE_URL=postgresql://timmy:timmy@localhost:5432/timmy   # this is also the default
uv run python -m road_trip_timmy.warehouse                  # every day in the archive
uv run python -m road_trip_timmy.warehouse --day 2026-12-14 # one day
```

`docker compose up --build` also starts a `postgres` service (PostgreSQL 16) and points Dagster at it. Copy `.env.example` to `.env` to change the user, password or database name.

## Quality checks

CI runs these and so should you before opening a PR:

```bash
uvx ruff check .          # lint: also complexity (max 10), docstrings, naming, security, no pandas
uvx ruff format --check .
uv run mypy               # strict function typing on src/
uv run pytest             # coverage must stay at 85% or more
```

The integration tests need a real PostgreSQL and are skipped unless `TIMMY_DATABASE_URL` is set. Start one with `docker compose up -d postgres` and run `TIMMY_DATABASE_URL=postgresql://timmy:timmy@localhost:5432/timmy uv run pytest`. They drop and recreate the `stations` and `fuel_prices` tables, so do not point them at data you want to keep.

## Workflow

- `main` is the release branch, `dev` is the integration branch. Both are protected: changes go in through a pull request with one approval and a green `lint-and-test` check.
- Branch from `dev` (`feature/<topic>`), open the PR into `dev`, and release `dev` into `main`.
- Polars only: pandas is banned by the lint config.

Developed with LLM assistance; every change is reviewed by the team.
