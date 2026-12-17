"""Turn a raw MITECO payload into two tidy Polars frames.

The payload is wide: one record per station, one ``"Precio <fuel>"`` string field per fuel,
with comma decimals and empty strings for fuels the station does not sell. We keep every
``Precio`` field we find, so a fuel the ministry adds later is picked up without code changes.
"""

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl

from road_trip_timmy.config import SOURCE_TIMEZONE

PRICE_PREFIX = "Precio "

# Source field -> our column. Fields missing from a payload become nulls.
STATION_FIELDS = {
    "IDEESS": "station_id",
    "Rótulo": "brand",
    "Dirección": "address",
    "Localidad": "locality",
    "Municipio": "municipality",
    "Provincia": "province",
    "IDProvincia": "province_id",
    "IDCCAA": "region_id",
    "C.P.": "postcode",
    "Horario": "opening_hours",
    "Margen": "road_side",
    "Tipo Venta": "sale_type",
    "Latitud": "lat",
    "Longitud (WGS84)": "lon",
}


def spanish_decimal(col: str | pl.Expr) -> pl.Expr:
    """'1,459' -> 1.459; '' or missing -> null."""
    expr = pl.col(col) if isinstance(col, str) else col
    return expr.str.strip_chars().str.replace(",", ".", literal=True).replace("", None).cast(pl.Float64, strict=False)


def snapshot_time(payload: dict[str, Any], now: datetime | None = None) -> datetime:
    """The publication time in the payload ('14/12/2026 13:05:22', Spanish local time), as UTC.

    When the clocks go back, one local hour happens twice; the reading closer to ``now`` is taken,
    which is right for a live capture.
    """
    local = datetime.strptime(payload["Fecha"], "%d/%m/%Y %H:%M:%S").replace(tzinfo=ZoneInfo(SOURCE_TIMEZONE))
    now = now or datetime.now(UTC)
    readings = [local.replace(fold=fold).astimezone(UTC) for fold in (0, 1)]
    return min(readings, key=lambda moment: abs(moment - now))


def raw_frame(payload: dict[str, Any]) -> pl.DataFrame:
    """One row per station, every field kept as the source string."""
    rows = payload["ListaEESSPrecio"]
    if not rows:
        return pl.DataFrame()
    return pl.from_dicts(rows, infer_schema_length=None).cast(pl.String)


def parse_stations(raw: pl.DataFrame, snapshot_ts: datetime) -> pl.DataFrame:
    """Station attributes: id, brand, address, location. Coordinates as floats."""
    present = {src: dst for src, dst in STATION_FIELDS.items() if src in raw.columns}
    missing = [pl.lit(None, pl.String).alias(dst) for src, dst in STATION_FIELDS.items() if src not in raw.columns]
    return (
        raw.select([pl.col(src).alias(dst) for src, dst in present.items()] + missing)
        .with_columns(
            spanish_decimal("lat").alias("lat"),
            spanish_decimal("lon").alias("lon"),
            pl.col("brand").str.strip_chars(),
            pl.lit(snapshot_ts).alias("snapshot_ts"),
        )
        .filter(pl.col("station_id").is_not_null())
        .unique("station_id", keep="first")
        .sort("station_id")
    )


def parse_prices(raw: pl.DataFrame, snapshot_ts: datetime) -> pl.DataFrame:
    """Long format: one row per station and fuel it sells, price in EUR per litre."""
    price_cols = [c for c in raw.columns if c.startswith(PRICE_PREFIX)]
    if not price_cols:
        return pl.DataFrame(
            schema={"station_id": pl.String, "fuel": pl.String, "price_eur_l": pl.Float64, "snapshot_ts": pl.Datetime}
        )
    return (
        raw.select(pl.col("IDEESS").alias("station_id"), *price_cols)
        .unpivot(index="station_id", on=price_cols, variable_name="fuel", value_name="price_raw")
        .with_columns(
            pl.col("fuel").str.strip_prefix(PRICE_PREFIX),
            spanish_decimal("price_raw").alias("price_eur_l"),
            pl.lit(snapshot_ts).alias("snapshot_ts"),
        )
        .filter(pl.col("price_eur_l").is_not_null() & (pl.col("price_eur_l") > 0))
        .drop("price_raw")
        .sort("station_id", "fuel")
    )


def parse_snapshot(payload: dict[str, Any]) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(stations, prices) from one MITECO payload."""
    ts = snapshot_time(payload)
    raw = raw_frame(payload)
    return parse_stations(raw, ts), parse_prices(raw, ts)
