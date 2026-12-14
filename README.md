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

## Workflow

- `main` is the release branch, `dev` is the integration branch. Both are protected: changes go in through a pull request with one approval and a green `lint-and-test` check.
- Branch from `dev` (`feature/<topic>`), open the PR into `dev`, and release `dev` into `main`.
- Polars only: pandas is banned by the lint config.

Developed with LLM assistance; every change is reviewed by the team.
