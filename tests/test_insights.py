from datetime import date, timedelta

import polars as pl
import pytest

from road_trip_timmy.prices.archive import scan_prices, write_snapshot
from road_trip_timmy.prices.insights import (
    cheap_today,
    cheapest_weekday,
    daily_prices,
    station_insights,
    volatility,
)
from road_trip_timmy.prices.transform import parse_snapshot

TODAY = date(2026, 12, 20)  # a Sunday


def daily(series):
    """A daily price frame from {station_id: [price, ...]}; each list ends on TODAY, None means no price that day."""
    rows = [
        (station, TODAY - timedelta(days=len(prices) - 1 - i), price)
        for station, prices in series.items()
        for i, price in enumerate(prices)
        if price is not None
    ]
    return pl.LazyFrame(rows, schema={"station_id": pl.String, "day": pl.Date, "price_eur_l": pl.Float64}, orient="row")


def by_station(frame):
    return {row["station_id"]: row for row in frame.iter_rows(named=True)}


def test_daily_prices_average_the_captures_of_each_spanish_day(miteco_payload, tmp_path):
    first = write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    original = pl.read_parquet(first["prices"]).filter(station_id="1001", fuel="Gasoleo A")["price_eur_l"].item()
    miteco_payload["ListaEESSPrecio"][0]["Precio Gasoleo A"] = "1,111"
    for moment in ("14/12/2026 20:35:22", "15/12/2026 00:35:22"):  # the second is still 14 Dec in UTC
        miteco_payload["Fecha"] = moment
        write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    days = by_station(
        daily_prices(scan_prices(tmp_path), "Gasoleo A")
        .filter(pl.col("station_id") == "1001")
        .collect()
        .pivot("day", index="station_id", values="price_eur_l")
    )["1001"]
    assert days["2026-12-14"] == pytest.approx((original + 1.111) / 2)
    assert days["2026-12-15"] == pytest.approx(1.111)


def test_daily_prices_since_skips_older_days(miteco_payload, tmp_path):
    write_snapshot(*parse_snapshot(miteco_payload), tmp_path)
    assert daily_prices(scan_prices(tmp_path), "Gasoleo A", since=date(2026, 12, 15)).collect().is_empty()
    assert daily_prices(scan_prices(tmp_path), "Gasoleo A", since=date(2026, 12, 14)).collect().height == 2


def test_cheap_today_compares_each_station_with_its_own_history():
    out = by_station(
        cheap_today(
            daily(
                {
                    "dropped": [1.50] * 10 + [1.40],
                    "flat": [1.45] * 11,
                    "new": [1.50] * 3 + [1.30],
                    "dearer": [1.50] * 10 + [1.60],
                    "closed": [1.20] * 10 + [None],
                }
            )
        )
    )
    assert set(out) == {"dropped", "flat", "new", "dearer"}  # no price today, no row
    assert out["dropped"]["cheap_today"]
    assert out["dropped"]["vs_usual_eur_l"] == pytest.approx(-0.10)
    assert out["dropped"]["history_days"] == 10
    assert not out["flat"]["cheap_today"]  # a price that never moves is never cheap
    assert not out["new"]["cheap_today"]  # 3 days is not enough history
    assert not out["dearer"]["cheap_today"]
    assert out["dearer"]["usual_eur_l"] == pytest.approx(1.50)


def test_cheap_today_only_looks_back_over_the_history_window():
    out = by_station(cheap_today(daily({"a": [1.00] * 20 + [1.50] * 28 + [1.40]}), history_days=28))
    assert out["a"]["low_eur_l"] == pytest.approx(1.50)  # the old 1.00 days are outside the window
    assert out["a"]["cheap_today"]


def weeks_of(n, price_on):
    """n weeks of daily prices ending on TODAY (a Sunday), from price_on(week_number, weekday 1..7)."""
    days = [TODAY - timedelta(days=d) for d in range(7 * n - 1, -1, -1)]
    first = days[0]
    return [price_on((day - first).days // 7, day.isoweekday()) for day in days]


def test_cheapest_weekday_ignores_a_rising_trend():
    # Dearer by 2 cents each week, and 5 cents off every Tuesday.
    tuesdays = weeks_of(6, lambda week, weekday: 1.50 + 0.02 * week - (0.05 if weekday == 2 else 0))
    out = by_station(
        cheapest_weekday(daily({"tuesday": tuesdays, "flat": [1.45] * 42, "short": tuesdays[-14:]}), weeks=8)
    )
    assert out["tuesday"]["cheapest_weekday"] == "Tuesday"
    assert out["tuesday"]["weekday_saving_eur_l"] == pytest.approx(0.05 * 6 / 7)
    assert out["tuesday"]["weeks"] == 6
    assert out["flat"]["cheapest_weekday"] is None  # no day is cheaper
    assert out["short"]["cheapest_weekday"] is None  # 2 weeks is not enough
    assert out["short"]["weeks"] == 2


def test_volatility_is_the_spread_over_the_last_window():
    out = by_station(
        volatility(
            daily(
                {
                    "steady": [1.45] * 30,
                    "jumpy": [1.40, 1.50] * 14,
                    "once": [1.45],
                    "calmed_down": [2.00, 1.00] * 6 + [1.50] * 28,
                }
            ),
            window_days=28,
        )
    )
    assert out["steady"]["volatility_eur_l"] == pytest.approx(0.0)
    assert out["jumpy"]["volatility_eur_l"] == pytest.approx(pl.Series([1.40, 1.50] * 14).std())
    assert out["once"]["volatility_eur_l"] is None
    assert out["calmed_down"]["volatility_eur_l"] == pytest.approx(0.0)  # the wild days are older than 28 days


def test_station_insights_puts_everything_in_one_row_per_station():
    out = station_insights(daily({"a": weeks_of(4, lambda w, d: 1.50 - (0.04 if d == 7 else 0)), "b": [1.45]}))
    assert out.columns == [
        "station_id",
        "price_eur_l",
        "history_days",
        "usual_eur_l",
        "low_eur_l",
        "vs_usual_eur_l",
        "cheap_today",
        "cheapest_weekday",
        "weekday_saving_eur_l",
        "weeks",
        "volatility_eur_l",
    ]
    rows = by_station(out)
    assert rows["a"]["cheap_today"]  # today is a Sunday, the cheap day
    assert rows["a"]["cheapest_weekday"] == "Sunday"
    assert rows["b"]["history_days"] == 0
    assert not rows["b"]["cheap_today"]


def test_an_empty_archive_is_an_error():
    with pytest.raises(ValueError, match="no prices"):
        cheap_today(daily({}))
