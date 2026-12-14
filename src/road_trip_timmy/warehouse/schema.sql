-- Applied by ensure_schema(); every statement is safe to run again.

CREATE TABLE IF NOT EXISTS stations (
    station_id     TEXT PRIMARY KEY,
    brand          TEXT,
    address        TEXT,
    locality       TEXT,
    municipality   TEXT,
    province       TEXT,
    province_id    TEXT,
    region_id      TEXT,
    postcode       TEXT,
    opening_hours  TEXT,
    road_side      TEXT,
    sale_type      TEXT,
    lat            DOUBLE PRECISION,
    lon            DOUBLE PRECISION,
    last_seen_date DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS fuel_prices (
    snapshot_date DATE NOT NULL,
    snapshot_ts   TIMESTAMPTZ NOT NULL,
    station_id    TEXT NOT NULL,
    fuel          TEXT NOT NULL,
    price_eur_l   NUMERIC(6, 3) NOT NULL CHECK (price_eur_l > 0),
    PRIMARY KEY (snapshot_date, station_id, fuel)
);

-- Price history of one station and fuel, newest first.
CREATE INDEX IF NOT EXISTS fuel_prices_station_fuel_date_idx
    ON fuel_prices (station_id, fuel, snapshot_date DESC);
