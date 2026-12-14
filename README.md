# Road Trip Timmy

Plans the cheapest refuelling stops for a road trip in Spain, for your car and fuel type, and shows the weather at each stop for the time you will be there. Built on Polars, using official Spanish fuel prices (MITECO), OpenStreetMap routing (OSRM) and OpenWeatherMap.

Next milestone after [Weather Boy](https://github.com/Smiggus/Weather-Boy). See the [business case](docs/business-case.md).

## Run

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12.

```bash
uv sync
uv run pytest
```

## Workflow

- `main` is the release branch, `dev` is the integration branch. Both are protected: changes go in through a pull request with one approval and a green `lint-and-test` check.
- Branch from `dev` (`feature/<topic>`), open the PR into `dev`, and release `dev` into `main`.
- Polars only: pandas is banned by the lint config.

Developed with LLM assistance; every change is reviewed by the team.
