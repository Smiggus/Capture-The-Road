# Road Trip Timmy - Business case

Dec 14, 2026

## Executive summary

Road Trip Timmy is a hosted web app that tells a driver in Spain where to refuel, how many litres to buy at each stop, and what the weather will be when they get there. It is the next milestone after our earlier Weather Boy project: it reuses Weather Boy's weather client and app patterns, and runs all its data work on a Polars engine.

- **What it does:** takes an origin, a destination, a fuel type and the car's details (tank size, consumption, current fuel level), then returns the cheapest refuelling plan for that trip.
- **Why it matters:** Spain publishes live official prices for about 11,500 stations, but drivers have no simple way to turn that into a plan for one specific trip and one specific car.
- **What sets it apart:** it plans how much to fill, not just where, compares the plan with simpler strategies, and gives the probability of reaching each stop with a safe reserve, adjusted for weather.
- **How it is delivered:** one public GitHub repo, Dockerized, hosted at a public link anyone can open.

## Problem and opportunity

Fuel is one of the largest variable costs of a road trip, and prices for the same fuel vary from station to station along the same motorway. Drivers usually refuel wherever the tank runs low, which is rarely the cheapest option.

The data to do better already exists and is free:

- The Ministry for Ecological Transition (MITECO) publishes the price of every fuel at every station in Spain, refreshed about every 30 minutes.
- Weather forecasts and road routes are available from free public services.

What is missing is the step that combines them for one trip: a plan that knows your car, your route, your departure time and the weather on the way. That combination is a data problem, which is exactly what this course asks us to solve with Polars.

## Target users and use cases

The app is for anyone driving a petrol or diesel car on a long trip in mainland Spain. It is free and needs no account.

| User | Situation | What they get |
| --- | --- | --- |
| Holiday driver | Madrid to the coast in August, family car, full tank | Where to stop, how much to fill, total saving vs filling anywhere |
| Commuter or sales rep | Same long route every week | Cheapest stations on the route and the cheapest day of the week to fill |
| Student or budget traveller | Old car, small tank, tight budget | A plan that never runs below a safe reserve, with the risk shown |
| Van or camper driver | Mountain routes in winter | Weather at each stop at arrival time, and consumption adjusted for cold and wind |

The users are outside our group and outside IE, which meets the course requirement that the product is useful to someone else.

## Proposed solution

Road Trip Timmy lives in its own repo and lifts what it can from [Weather Boy](https://github.com/Smiggus/Weather-Boy), our earlier Streamlit app built on OpenWeatherMap. What we lift is the plumbing; Weather Boy's pandas analysis stays behind, and every data step in Timmy is written in Polars.

**What we lift from Weather Boy**

- The OpenWeatherMap client: current weather and a 3-hourly, 5-day forecast with temperature, wind speed and direction, rain and snow
- The generic JSON API client, rate limiter and clear user-facing errors
- The Streamlit app shell, map styling and Plotly charts
- The pytest setup that runs on fake API responses, with no network access

**What Timmy adds**

1. **Fuel stop plan.** The cheapest set of stops for the trip, the litres to buy at each, the cost per stop and the total, compared with two baselines: "fill at the cheapest station on the route" and "fill when the tank hits 25%".
2. **Weather at each stop, at arrival time.** Each stop is matched to the forecast for the hour you will actually be there, with flags for rain, snow, strong wind and extreme temperatures (for example, "rain near Zaragoza around 14:00, when you arrive").
3. **Range and cost risk.** A Monte Carlo simulation varies consumption (speed, temperature, headwind) and price drift to give a cost range (P5, P50, P95) and the probability of dropping below a safe reserve before each stop.
4. **Price intelligence (stretch).** Stations that are cheap today compared with their own history, and the cheapest weekday per station, from our own daily price archive.

## Weather Boy port plan

We port Weather Boy's API plumbing almost as it is, rewrite its pandas data steps in Polars, and leave its city and attraction features behind. Of its roughly 2,600 source lines, the API clients, config and core models carry over.

| Weather Boy code | Decision | What happens in Timmy |
| --- | --- | --- |
| `extract.py`: `JSONAPIClient`, `RateLimiter`, error classes, coordinate validation | Lift as is | Base for the OSRM and MITECO clients too |
| `extract.py`: `OpenWeatherClient` (geocode, current, forecast) | Lift as is | Weather at each stop; geocoding of origin and destination |
| `config.py`: API key loading, paths, constants | Lift and trim | Key read from `.env` locally and from host secrets when deployed |
| `models.py`: `Location`, `WeatherSnapshot`, `condition_group` | Lift and trim | Typed records at the API boundary, turned into Polars frames straight away |
| `transform.py`: `snapshots_to_frame`, `haversine_km` | Port to Polars | Forecast frame for `join_asof`; haversine as Polars expressions |
| `transform.py`: attraction verdict rules (wind, rain, heat thresholds) | Port to Polars | Weather warnings at each stop, as `when/then` expressions |
| `load.py`: CSV weather log | Port to Polars | Parquet archive with `scan_parquet`, shared with the price archive |
| `ui.py`, `charts.py`: Streamlit shell, Plotly figures | Reuse the pattern | New pages for the trip plan; Plotly reads Polars frames directly |
| `tests/conftest.py` and client tests | Lift as is | Fake HTTP responses, no network in CI |
| Attractions, Nominatim place search, opening hours, world colour field, analytics tabs | Leave behind | Not needed for the trip planner |

The shared API client is ported with the scaffold on day 1, since the price and routing clients build on it; the weather client follows on day 3. The rule for every ported file: no pandas import survives, and its tests come with it.

## Data sources

Every source is free and public. External services supply raw data only; all analysis is our own Polars code.

| Data | Source | Key needed | Notes |
| --- | --- | --- | --- |
| Fuel prices, every station in Spain | [MITECO fuel price REST API](https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/PreciosCarburantes/EstacionesTerrestres/) | No | About 11,500 stations, 15+ fuel types, refreshed about every 30 minutes. Spanish field names, comma decimals, empty strings for missing prices. We capture every 30 minutes and backfill past days from the API's history endpoint. |
| Road route A to B | OSRM public server on OpenStreetMap data (OpenRouteService as fallback) | No (OSRM) | Route polyline, distance and duration. Fair-use rate limits, so routes are cached. |
| Weather forecast | OpenWeatherMap, through Weather Boy's client | Yes, free tier | 3-hourly forecast for 5 days: temperature, wind speed and direction, rain, snow. |
| Vehicle consumption | [EEA CO2 emissions from new passenger cars](https://www.eea.europa.eu/en/datahub) | No | Official CO2 in g/km, converted to L/100 km by fuel type. Fallback: the user types tank size and consumption, or picks a preset. |

## Where Polars does the work

Polars is the core engine, not a side import. Every data step uses Polars, including the weather forecasts returned by the client lifted from Weather Boy. No pandas anywhere in the repo.

| Step | Polars technique |
| --- | --- |
| Price ingestion | Unpivot wide station JSON to long (station, fuel, price, timestamp); fix comma decimals with `str.replace` and `cast`; write Parquet partitioned by date |
| Price archive | `scan_parquet` lazy queries with predicate pushdown on date and fuel |
| Distance along the route | Haversine written as Polars expressions between consecutive route points, then `cum_sum` |
| Stations near the route | Bounding-box pre-filter, cross join with route points, haversine, keep stations within a set distance, closest route point per station via `group_by` |
| Weather at arrival time | `join_asof` of each stop's estimated arrival time to the nearest forecast hour, by location |
| Monte Carlo risk | One long frame of simulation x route segment (for example 10,000 x 500 = 5M rows); `cum_sum().over("sim_id")` for fuel left; `group_by` for cost percentiles and reserve-breach probability |
| Price analytics (stretch) | `group_by_dynamic` for daily and weekly curves; `rolling_std().over("station_id")` for each station's volatility, which feeds price drift in the simulation |
| Vehicles | `scan_csv` on the large EEA files, cleaned and aggregated by make and model |

All logic uses expressions: no `map_elements` or `apply`. The stop optimizer itself (a dynamic program over a short candidate list) can be plain Python; everything that feeds it and evaluates it is Polars.

## Architecture and hosting

One repo holds one Python package with a module per job, so each teammate can own one: `prices`, `routing`, `weather`, `vehicles`, `optimizer` and `app`.

```mermaid
flowchart TD
    A[MITECO prices] -->|Dagster daily job| B[Price archive<br/>Parquet, lazy scans]
    C[OSRM routing] --> D[Route corridor<br/>haversine, cross join]
    E[OpenWeatherMap] --> F[Weather at arrival<br/>join_asof by stop]
    G[Driver inputs] --> H
    B --> H[Stop optimizer and Monte Carlo]
    D --> H
    F --> H
    H --> I[Streamlit app<br/>Docker image on a public host]
```

The four sources feed the Polars engine; the optimizer is the showpiece and the Streamlit app only displays its results.

- **Docker:** a slim Python 3.12 image built with uv, run as a non-root user, Streamlit on port 8501. `docker-compose.yml` runs the app and a Dagster service that orchestrates price ingestion, with the Parquet archive on a shared volume.
- **Hosting:** a public link on a host that runs Docker images, such as Hugging Face Spaces, so anyone can use the app with no install.
- **Automation:** GitHub Actions runs lint and tests on every push, and a Dagster schedule saves the daily price snapshot, with each run visible in the Dagster UI.
- **Stack:** Python 3.12, uv, Polars, Dagster, Streamlit, pydeck or folium for maps, NumPy, pytest, ruff.

## Differentiation

Free "cheapest station near me" apps and paid route-cheapest-stop APIs already exist in Spain. They answer where the cheap fuel is; Timmy answers what this driver should do on this trip.

| Capability | Station finder apps | Road Trip Timmy |
| --- | --- | --- |
| Cheapest stations near a point | Yes | Yes, along the whole route |
| How many litres to buy at each stop | No | Yes |
| Uses your car's tank and consumption | No | Yes |
| Saving vs simple strategies | No | Yes, two baselines |
| Weather at each stop at arrival time | No | Yes |
| Consumption adjusted for wind and temperature | No | Yes |
| Probability of reaching the next stop with a safe reserve | No | Yes |

## Scope

The MVP covers petrol and diesel trips within mainland Spain. Everything else is a stretch goal, added only once the MVP is hosted and tested.

**MVP**

- Origin to destination in mainland Spain, with the route on a map
- Stations within the route corridor for the chosen fuel
- Fuel stop plan: stops, litres, cost per stop, total cost, saving vs two baselines
- Weather at each stop at the estimated arrival time, with warnings
- Monte Carlo cost range and reserve-breach probability
- Daily price archive running from week one
- Docker image, hosted at a public link, sample data in the repo

**Stretch goals**

- Price history: cheap-today flags and cheapest weekday per station
- Departure time suggestions ("leave at 9 instead of 7 to avoid rain")
- Make and model lookup from the EEA dataset instead of typed consumption
- EV charging stations along the route
- Portugal coverage

**Out of scope:** islands (Balearics, Canaries), live navigation, user accounts and payments.

## Success metrics

The project succeeds if a stranger can open a link, plan a real trip and see a saving they trust.

| Metric | Target |
| --- | --- |
| Public access | App reachable at a public URL with no login |
| Time to a plan | A plan for a 600 km trip in under 10 seconds, using cached routes and prices |
| Corridor matching speed | Under 1 second for about 600 route points x 3,000 stations (about 1.8M rows) |
| Saving shown | Every plan reports its cost against both baselines |
| Reproducibility | A stranger runs it locally in two commands (`docker compose up`, or `uv sync` then run) |
| Price archive | At least one snapshot per day from the first week to the deadline |
| Tests | pytest covers haversine, the corridor filter, the optimizer and price parsing; CI passes on every push |

## Risks and mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| MITECO API outage or messy JSON | No prices, broken demo | Daily Parquet snapshots; app falls back to the latest snapshot; parsing covered by tests |
| OSRM public server rate limits | Slow or failed routes | Cache every route; sample routes stored in the repo; OpenRouteService as fallback |
| OpenWeatherMap free tier limits (60 calls a minute, 5-day horizon) | Missing weather for long or far-off trips | Reuse Weather Boy's rate limiter and 10-minute cache; sample stops instead of every route point; warn when the trip is beyond the forecast range |
| Straight-line vs driving distance | Detour cost underestimated | Detour factor for the MVP; precise routing only for the top 5 to 10 candidates |
| Spain-only fuel data | Cross-border trips incomplete | Scope to mainland Spain; flag cross-border routes |
| Little price history by the deadline | Weak price analytics | Start the ingestion job in week one; keep price intelligence a stretch goal |
| Hosting memory limits | App crashes under the Monte Carlo | Cap simulations on the hosted version; use the lazy API and streaming collection |
| Code lifted from Weather Boy brings pandas with it | Polars ends up a side import, which fails the course requirement | Polars-only rule checked in code review; a ruff rule bans pandas imports |

## Plan and team split

This business case is due on Dec 14, 2026, and a hosted demo of one real trip (Madrid to Valencia) is due on Dec 17, 2026. The price archive starts on day one so history builds up while everything else is built.

1. **Mon 14 Dec - Foundations:** business case submitted; repo scaffold, `pyproject.toml` with uv, Dockerfile, CI; price ingestion as Dagster assets with a daily schedule, shipped in Docker Compose.
2. **Tue 15 Dec - Route and corridor:** OSRM client, route to Polars frame, distance along the route, stations within the corridor.
3. **Wed 16 Dec - Plan and weather:** stop optimizer with both baselines; OpenWeatherMap client lifted from Weather Boy and `join_asof` weather at arrival time; first Streamlit screen.
4. **Thu 17 Dec - Demo:** hosted app plans Madrid to Valencia end to end: map, stops, litres, cost, saving and weather at each stop.
5. **After the demo:** Monte Carlo risk, price analytics, README polish and stretch goals.

Each of the four teammates owns one area end to end, including its tests:

| Area | Covers | Owner |
| --- | --- | --- |
| Prices | Ingestion, cleaning, Parquet archive, daily job, price analytics |  |
| Routing and vehicles | OSRM client, route geometry, corridor matching, consumption presets and EEA data |  |
| Weather and app | OpenWeatherMap client lifted from Weather Boy, arrival-time matching, Streamlit interface |  |
| Optimizer and ops | Stop plan, baselines, Monte Carlo, Docker, hosting, CI |  |

Open questions: the final submission date, which sets the post-demo phase, and who takes each area.

## Course requirements

| Requirement | How Road Trip Timmy meets it |
| --- | --- |
| Polars is the core engine | Every data step is Polars: ingestion, archive, corridor matching, weather matching, Monte Carlo. No pandas in the repo. |
| Useful to someone outside the group | Free public tool for any driver in mainland Spain |
| One product, one GitHub repo | One public repo, Road-Trip-Timmy |
| Hosted and usable by outsiders | Public link on a Docker host (Hugging Face Spaces or similar) |
| Dockerized | Dockerfile and docker-compose for the app and the ingestion job |
| LLM-assisted development | Described generically in the README |
