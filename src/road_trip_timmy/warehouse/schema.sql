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

-- A price is stored only when it changes. NULL means the station stopped listing that fuel.
CREATE TABLE IF NOT EXISTS price_changes (
    station_id  TEXT NOT NULL,
    fuel        TEXT NOT NULL,
    changed_at  TIMESTAMPTZ NOT NULL,
    price_eur_l NUMERIC(6, 3) CHECK (price_eur_l > 0),
    PRIMARY KEY (station_id, fuel, changed_at)
);

-- The price in effect after the newest loaded capture.
CREATE TABLE IF NOT EXISTS current_prices (
    station_id  TEXT NOT NULL,
    fuel        TEXT NOT NULL,
    price_eur_l NUMERIC(6, 3) NOT NULL CHECK (price_eur_l > 0),
    changed_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (station_id, fuel)
);

-- Which captures have been loaded.
CREATE TABLE IF NOT EXISTS captures (
    snapshot_ts   TIMESTAMPTZ PRIMARY KEY,
    snapshot_date DATE NOT NULL,
    stations      INTEGER NOT NULL,
    prices        INTEGER NOT NULL
);

-- Price history as periods; valid_to is NULL for the period still running.
CREATE OR REPLACE VIEW price_periods AS
SELECT station_id, fuel, price_eur_l, valid_from, valid_to
FROM (
    SELECT station_id, fuel, price_eur_l, changed_at AS valid_from,
           lead(changed_at) OVER (PARTITION BY station_id, fuel ORDER BY changed_at) AS valid_to
    FROM price_changes
) AS periods
WHERE price_eur_l IS NOT NULL;
