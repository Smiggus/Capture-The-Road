FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    DAGSTER_HOME=/opt/dagster/dagster_home \
    TIMMY_DATA_DIR=/data

WORKDIR /app

# Dependencies first, so code changes do not reinstall them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
# A small price snapshot and the demo route: the app falls back to them when the archive is empty.
COPY data/sample ./data/sample
RUN uv sync --locked --no-dev

# Non-root user. The data and Dagster folders are created here so Docker volumes inherit the owner.
RUN useradd --create-home --uid 1000 timmy \
    && mkdir -p /data "$DAGSTER_HOME" \
    && chown -R timmy:timmy /data /opt/dagster
USER timmy

EXPOSE 3000 8501
CMD ["dagster-webserver", "-h", "0.0.0.0", "-p", "3000", "-m", "road_trip_timmy.orchestration.definitions"]
