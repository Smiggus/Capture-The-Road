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

The fuel price capture is a Dagster asset, `fuel_price_snapshot`. It fetches every station from the MITECO API, cleans the data in Polars and writes one Parquet file per capture, partitioned by date. A schedule runs it every 30 minutes, which is how often the source refreshes.

```bash
docker compose up --build        # Dagster UI on http://localhost:3000
```

Or without Docker:

```bash
uv run dagster dev -m road_trip_timmy.orchestration.definitions
```

Set `TIMMY_DATA_DIR` to change where the archive is written (default `data/`).

## Postgres

The Parquet archive is the source of truth. The loader copies it into PostgreSQL so the app can query prices with SQL:

- `stations`: one row per station, updated on each load.
- `price_changes`: a row only when a price changes (NULL when a station stops selling a fuel), so capturing every 30 minutes stays small.
- `price_periods`: a view of the same history with `valid_from` and `valid_to`.
- `current_prices`: the price now. `captures`: what has been loaded.

The Dagster asset `fuel_prices_postgres` runs right after each capture and loads everything newer than the database has, so it catches up after an outage. To load by hand:

```bash
export TIMMY_DATABASE_URL=postgresql://timmy:timmy@localhost:5432/timmy   # this is also the default
uv run python -m road_trip_timmy.warehouse              # new captures
uv run python -m road_trip_timmy.warehouse --rebuild    # replay the whole archive
```

### History

The ministry also serves past days. This fills the archive with the last 12 months (about 4.5 GB of downloads, an hour or two), then puts it into PostgreSQL:

Run both where the live archive is. With Docker Compose that is the `price_archive` volume:

```bash
docker compose run --rm dagster-daemon python -m road_trip_timmy.prices.backfill   # or --start / --end
docker compose run --rm dagster-daemon python -m road_trip_timmy.warehouse --rebuild
```

Without Docker, use `uv run python -m ...` with the same `TIMMY_DATA_DIR` as the capture. `--rebuild` refuses to run if the database holds captures the archive does not have.

The backfill skips days already archived, so it can be stopped and run again, and it never overwrites a live capture. Historical days have one price per station, stamped 00:00 Spanish time.

Each live capture adds about 0.6 MB of Parquet, so plan for roughly 10 GB a year. Databases created before price history was added still have a `fuel_prices` table; nothing writes to it any more and it can be dropped.

`docker compose up --build` also starts a `postgres` service (PostgreSQL 16) and points Dagster at it. Copy `.env.example` to `.env` to change the user, password or database name.

## Routes and stations along them

`road_trip_timmy.routing` asks [OSRM](https://project-osrm.org/) for the driving route and keeps the stations near it. Places are (latitude, longitude) pairs in mainland Spain.

```python
from road_trip_timmy.prices.archive import latest_prices
from road_trip_timmy.routing import get_route, stations_along

route = get_route((40.4168, -3.7038), (39.4699, -0.3763))  # Madrid to Valencia
stations = stations_along(route.points, latest_prices("Gasoleo A"), max_off_km=5)
```

`route.points` has one row per kilometre with `km_from_start` and `min_from_start`. `stations` adds `km_along`, `min_along`, `off_route_km` and `detour_km` (straight-line distance times 1.3, there and back), in driving order.

Each route is cached as JSON in `TIMMY_ROUTE_CACHE_DIR` (default `data/routes/`), because the public OSRM server is for light use. `data/sample/routes/` holds Madrid to Valencia, so that trip works offline with `TIMMY_ROUTE_CACHE_DIR=data/sample/routes`. Set `OSRM_BASE_URL` to use your own server. Routing by [OSRM](https://project-osrm.org/), map data (c) OpenStreetMap contributors, [ODbL](https://opendatacommons.org/licenses/odbl/).

## Where to stop and how much to buy

`road_trip_timmy.optimizer` takes the stations along the route with their prices and plans the stops.

```python
from road_trip_timmy.optimizer import Trip, compare
from road_trip_timmy.vehicles import preset

car = preset("Compact diesel (Golf TDI class)")
trip = Trip(car, distance_km=route.distance_km, start_fuel_l=12, reserve_l=5)
result = compare(trip, stations)
result.cheapest.stops  # stop_no, station columns, litres, cost_eur, tank_arrival_l, tank_after_l
result.summary  # one row per strategy: spent_eur, fuel_left_l, trip_cost_eur, saving_eur
```

- `plan_cheapest` finds the plan that spends least and still reaches the destination with the reserve. It is exact: at each stop it either fills the tank (when the next stop is no cheaper) or buys just enough to reach a cheaper one, and it searches every combination of stops that way. The fuel burned on each station's detour comes out of the tank and is part of the litres bought. On Madrid to Valencia (415 stations) the whole comparison takes about 0.1 s.
- The two baselines are `plan_cheapest_in_range` (whenever the destination is out of reach, fill up at the cheapest station within reach) and `plan_fill_at_quarter` (fill up at the first station once the gauge reads a quarter tank).
- Plans end with different amounts in the tank, so `compare` credits fuel left above the reserve at the cheapest price on the route. `saving_eur` is what the cheapest plan saves against each strategy. A baseline that cannot finish the trip has an empty row; when no plan can, `compare` raises `InfeasibleTripError`.

## Trip planner (Streamlit)

```
docker compose up --build app        # http://localhost:8501
uv run streamlit run src/road_trip_timmy/app/main.py   # without Docker
```

Pick a start and end (city list or a place search), a car preset and how full the tank is. The page draws the
route, the stations near it (green cheap, red dear) and the planned stops on one map, with litres, cost and the saving
against two simple habits (cheapest station within reach, fill up at a quarter tank).

Prices come from the latest capture in the price archive; when the archive is empty the app falls back to the
snapshot in `data/sample/`, and says which one it used. Set `OPENWEATHER_API_KEY` (in `.env`, never in git) to add the
forecast at each stop for the time you arrive; without it the page works and skips the weather. Routes are cached under `TIMMY_DATA_DIR`. For public use
put an HTTPS reverse proxy in front of port 8501 that passes websockets through.

## How sure is the plan

`road_trip_timmy.risk.simulate` drives a plan thousands of times and reports the spread. The app shows it under
"How sure is this plan?".

```python
from road_trip_timmy.risk import simulate

risk = simulate(trip, result.cheapest.stops, conditions=weather, price_sd=volatility, sims=10_000)
risk.cost_p5_eur, risk.cost_p95_eur, risk.breach_probability
risk.stops  # per stop and the destination: fuel on arrival (P5, P50), chance of arriving below the reserve
risk.fuel_band  # fuel in the tank per km: P5, P50, P95
```

- Each drive refuels at the planned stops up to the planned level. What varies: driving style (one factor per
  drive), the temperature forecast (colder than 15 °C uses more), the wind (forecast speed, random direction
  against the road), traffic per km, and each stop's price by the station's volatility.
- It is one long Polars frame of drive x km (10,000 x 500 = 5 million rows, about 0.4 s). Fuel left is
  `cum_sum().over("sim_id", "leg")`, and the random draws are Polars hashes, so a seed repeats a result.
- The cheapest plan arrives at stops with exactly the reserve, so expect about a 50% chance of dipping into it.
  That is what the reserve is for; a larger reserve lowers the chance.
- `TIMMY_MAX_SIMULATIONS` (default 10,000) caps the drives per page view. Lower it on a small hosted machine.

## Quality checks

CI runs these and so should you before opening a PR:

```bash
uvx ruff check .          # lint: also complexity (max 10), docstrings, naming, security, no pandas
uvx ruff format --check .
uv run mypy               # strict function typing on src/
uv run pytest             # coverage must stay at 85% or more
```

The integration tests need a real PostgreSQL and are skipped unless `TIMMY_DATABASE_URL` is set. Start one with `docker compose up -d postgres` and run `TIMMY_DATABASE_URL=postgresql://timmy:timmy@localhost:5432/timmy uv run pytest`. They drop and recreate the warehouse tables, so never point them at data you want to keep. A server's own database is also on `localhost`: create a separate one for tests. They refuse to run against any other host.

## Workflow

- `main` is the release branch, `dev` is the integration branch. Both are protected: changes go in through a pull request with one approval and a green `lint-and-test` check.
- Branch from `dev` (`feature/<topic>`), open the PR into `dev`, and release `dev` into `main`.
- Polars only: pandas is banned by the lint config.

Developed with LLM assistance; every change is reviewed by the team.
