"""What the price archive says about each station: is it cheap today, which weekday is cheapest, how much it moves.

Everything starts from ``daily_prices``: one price per station and Spanish calendar day. Days with several
captures use their mean; backfilled days have a single price. Each station is compared only with its own history.
"""

from datetime import date, timedelta

import polars as pl

from road_trip_timmy.config import SOURCE_TIMEZONE

HISTORY_DAYS = 28
MIN_HISTORY_DAYS = 7  # fewer days than this and "cheap today" is not judged
WEEKDAY_WEEKS = 8
MIN_WEEKS = 3
MIN_SAVING_EUR_L = 0.0005  # below half a cent per 10 L, no weekday counts as cheapest


def daily_prices(prices: pl.LazyFrame, fuel: str, since: date | None = None) -> pl.LazyFrame:
    """One price per station and Spanish day for one fuel.

    Args:
        prices: The archive, as ``archive.scan_prices()`` returns it.
        fuel: Fuel name as in the archive, for example ``"Gasoleo A"``.
        since: First day to read. The filter is on the partition column, so older files are not opened.

    Returns:
        ``station_id``, ``day`` and ``price_eur_l`` (mean of the day's captures), sorted by station and day.
    """
    if since is not None:
        prices = prices.filter(pl.col("snapshot_date") >= since)
    return (
        prices.filter(pl.col("fuel") == fuel)
        .with_columns(day=pl.col("snapshot_ts").dt.convert_time_zone(SOURCE_TIMEZONE).dt.date())
        .group_by("station_id", "day")
        .agg(pl.col("price_eur_l").mean())
        .sort("station_id", "day")
    )


def _last_day(daily: pl.LazyFrame) -> date:
    day: date | None = daily.select(pl.col("day").max()).collect().item()
    if day is None:
        raise ValueError("There are no prices to analyse.")
    return day


def cheap_today(
    daily: pl.LazyFrame, history_days: int = HISTORY_DAYS, min_days: int = MIN_HISTORY_DAYS
) -> pl.DataFrame:
    """Stations priced low today against their own recent history.

    "Today" is the newest day in ``daily``. A station is cheap today when its price is at or below its own
    20th percentile of the previous ``history_days`` days and below its median. A price that never moves is never
    cheap.

    Returns:
        One row per station priced today: ``price_eur_l``, ``usual_eur_l`` (median of the history),
        ``low_eur_l``, ``history_days``, ``vs_usual_eur_l`` and ``cheap_today``.
    """
    today = _last_day(daily)
    history = (
        daily.filter(pl.col("day").is_between(today - timedelta(days=history_days), today, closed="left"))
        .group_by("station_id")
        .agg(
            history_days=pl.len(),
            usual_eur_l=pl.col("price_eur_l").median(),
            low_eur_l=pl.col("price_eur_l").min(),
            low_fifth=pl.col("price_eur_l").quantile(0.2, interpolation="lower"),
        )
    )
    price, usual = pl.col("price_eur_l"), pl.col("usual_eur_l")
    return (
        daily.filter(pl.col("day") == today)
        .select("station_id", "price_eur_l")
        .join(history, on="station_id", how="left")
        .with_columns(
            history_days=pl.col("history_days").fill_null(0),
            vs_usual_eur_l=price - usual,
            cheap_today=(
                (pl.col("history_days") >= min_days) & (price <= pl.col("low_fifth")) & (price < usual)
            ).fill_null(False),
        )
        .drop("low_fifth")
        .sort("station_id")
        .collect()
    )


def cheapest_weekday(daily: pl.LazyFrame, weeks: int = WEEKDAY_WEEKS, min_weeks: int = MIN_WEEKS) -> pl.DataFrame:
    """For each station, the day of the week its price sits furthest below that week's average.

    Comparing each day with its own week keeps a price trend (everything getting dearer for a month) from
    favouring the start or end of the week.

    Returns:
        One row per station with ``cheapest_weekday`` (``"Monday"`` ...), ``weekday_saving_eur_l`` (how far below
        the week's average that day is, on average) and ``weeks``. The weekday is null with fewer than
        ``min_weeks`` weeks of history or when no day is cheaper by at least ``MIN_SAVING_EUR_L``.
    """
    start = _last_day(daily) - timedelta(weeks=weeks)
    recent = daily.filter(pl.col("day") > start).with_columns(week=pl.col("day").dt.truncate("1w"))
    weekly = (
        recent.group_by_dynamic("day", every="1w", group_by="station_id", start_by="monday")
        .agg(week_eur_l=pl.col("price_eur_l").mean())
        .rename({"day": "week"})
    )
    by_weekday = (
        recent.join(weekly, on=["station_id", "week"])
        .group_by("station_id", pl.col("day").dt.weekday().alias("weekday"))
        .agg(
            below_week=(pl.col("week_eur_l") - pl.col("price_eur_l")).mean(),
            name=pl.col("day").first().dt.strftime("%A"),
        )
    )
    weeks_seen = recent.group_by("station_id").agg(weeks=pl.col("week").n_unique())
    best = by_weekday.sort("station_id", "below_week", "weekday", descending=[False, True, False]).unique(
        "station_id", keep="first"
    )
    known = (pl.col("weeks") >= min_weeks) & (pl.col("below_week") >= MIN_SAVING_EUR_L)
    return (
        weeks_seen.join(best, on="station_id")
        .select(
            "station_id",
            cheapest_weekday=pl.when(known).then(pl.col("name")),
            weekday_saving_eur_l=pl.when(known).then(pl.col("below_week")),
            weeks="weeks",
        )
        .sort("station_id")
        .collect()
    )


def volatility(daily: pl.LazyFrame, window_days: int = HISTORY_DAYS) -> pl.DataFrame:
    """How much each station's price moves: standard deviation of its daily price over the last ``window_days``.

    The window is in calendar days, so days without a price do not stretch it.

    Returns:
        One row per station with ``volatility_eur_l``, null with a single day of history.
    """
    return (
        daily.sort("station_id", "day")
        .with_columns(
            volatility_eur_l=pl.col("price_eur_l")
            .rolling_std_by("day", window_size=f"{window_days}d")
            .over("station_id")
        )
        .group_by("station_id")
        .agg(pl.col("volatility_eur_l").last())
        .sort("station_id")
        .collect()
    )


def station_insights(daily: pl.LazyFrame) -> pl.DataFrame:
    """``cheap_today``, ``cheapest_weekday`` and ``volatility`` in one row per station priced today.

    Join it to ``routing.stations_along`` on ``station_id`` to show the flags along a route.
    """
    daily = daily.cache()
    return (
        cheap_today(daily)
        .join(cheapest_weekday(daily), on="station_id", how="left")
        .join(volatility(daily), on="station_id", how="left")
    )
