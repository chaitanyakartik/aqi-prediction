-- Warehouse schema. Idempotent: run by the init_db step on every pipeline run.
-- Layers: raw = JSON files in data/raw (not in the DB); staging -> clean -> gold; meta = pipeline bookkeeping.

CREATE SCHEMA IF NOT EXISTS meta;
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS clean;
CREATE SCHEMA IF NOT EXISTS gold;

-- ---------- meta ----------
-- One row per extraction request (per city, sensor or station), including failures.
CREATE TABLE IF NOT EXISTS meta.ingest_log (
    id            BIGSERIAL PRIMARY KEY,
    run_id        TEXT        NOT NULL,
    source        TEXT        NOT NULL,          -- openaq_locations | openaq_hours | openmeteo
    entity        TEXT        NOT NULL,          -- city name, sensor id or station id
    extracted_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    window_from   DATE,
    window_to     DATE,
    status        TEXT        NOT NULL,          -- ok | empty | failed
    http_status   INTEGER,
    row_count     INTEGER     NOT NULL DEFAULT 0,
    raw_path      TEXT,
    error         TEXT
);

-- ---------- staging: raw JSON flattened, typed, nothing removed ----------
CREATE TABLE IF NOT EXISTS staging.stations (
    station_id   BIGINT PRIMARY KEY,
    name         TEXT, city TEXT, latitude DOUBLE PRECISION, longitude DOUBLE PRECISION,
    timezone     TEXT, provider TEXT
);
CREATE TABLE IF NOT EXISTS staging.sensors (
    sensor_id    BIGINT PRIMARY KEY,
    station_id   BIGINT, parameter TEXT, units TEXT
);
CREATE TABLE IF NOT EXISTS staging.openaq_hours (
    run_id           TEXT NOT NULL,
    station_id       BIGINT,
    sensor_id        BIGINT,
    parameter        TEXT,
    units            TEXT,
    period_from_utc  TIMESTAMPTZ,
    value            DOUBLE PRECISION,
    percent_coverage DOUBLE PRECISION,
    raw_file         TEXT
);
CREATE TABLE IF NOT EXISTS staging.weather_hourly (
    run_id          TEXT NOT NULL,
    station_id      BIGINT,
    ts_utc          TIMESTAMPTZ,
    temperature_c   DOUBLE PRECISION,
    humidity_pct    DOUBLE PRECISION,
    precipitation_mm DOUBLE PRECISION,
    wind_speed_kmh  DOUBLE PRECISION,
    wind_dir_deg    DOUBLE PRECISION,
    pressure_hpa    DOUBLE PRECISION,
    raw_file        TEXT
);

-- ---------- clean: normalised, deduplicated, validated ----------
CREATE TABLE IF NOT EXISTS clean.stations (
    station_id   BIGINT PRIMARY KEY,
    station_name TEXT NOT NULL, city TEXT NOT NULL,
    latitude DOUBLE PRECISION, longitude DOUBLE PRECISION, timezone TEXT, provider TEXT
);
CREATE TABLE IF NOT EXISTS clean.measurements (
    station_id BIGINT NOT NULL,
    pollutant  TEXT   NOT NULL,           -- pm25 pm10 no2 so2 co o3 nh3
    ts_utc     TIMESTAMPTZ NOT NULL,      -- start of the hour, UTC
    value      DOUBLE PRECISION NOT NULL, -- ug/m3, except co in mg/m3
    unit       TEXT NOT NULL,
    PRIMARY KEY (station_id, pollutant, ts_utc)
);
CREATE TABLE IF NOT EXISTS clean.weather (
    station_id BIGINT NOT NULL,
    ts_utc     TIMESTAMPTZ NOT NULL,
    temperature_c DOUBLE PRECISION, humidity_pct DOUBLE PRECISION, precipitation_mm DOUBLE PRECISION,
    wind_speed_kmh DOUBLE PRECISION, wind_dir_deg DOUBLE PRECISION, pressure_hpa DOUBLE PRECISION,
    PRIMARY KEY (station_id, ts_utc)
);
-- Every row that failed a validation rule, with the rule name and the original record.
CREATE TABLE IF NOT EXISTS clean.rejected_records (
    source      TEXT NOT NULL,           -- openaq_hours | weather_hourly
    rule        TEXT NOT NULL,
    record      JSONB NOT NULL,
    run_id      TEXT,
    rejected_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Station-pollutant-days with fewer than 16 valid hours (CPCB minimum for a sub-index).
CREATE TABLE IF NOT EXISTS clean.missing_periods (
    station_id    BIGINT NOT NULL,
    pollutant     TEXT   NOT NULL,
    date_local    DATE   NOT NULL,
    hours_present INTEGER NOT NULL,
    PRIMARY KEY (station_id, pollutant, date_local)
);

-- ---------- gold: analysis-ready ----------
CREATE TABLE IF NOT EXISTS gold.station_hourly (
    station_id BIGINT NOT NULL, city TEXT, station_name TEXT,
    ts_utc TIMESTAMPTZ NOT NULL, date_local DATE, hour_local INTEGER, month INTEGER,
    pm25 DOUBLE PRECISION, pm10 DOUBLE PRECISION, no2 DOUBLE PRECISION, so2 DOUBLE PRECISION,
    co DOUBLE PRECISION, o3 DOUBLE PRECISION, nh3 DOUBLE PRECISION,
    temperature_c DOUBLE PRECISION, humidity_pct DOUBLE PRECISION, precipitation_mm DOUBLE PRECISION,
    wind_speed_kmh DOUBLE PRECISION, wind_dir_deg DOUBLE PRECISION, pressure_hpa DOUBLE PRECISION,
    PRIMARY KEY (station_id, ts_utc)
);
CREATE TABLE IF NOT EXISTS gold.station_daily (
    station_id BIGINT NOT NULL, city TEXT, station_name TEXT, date_local DATE NOT NULL,
    pm25 DOUBLE PRECISION, pm10 DOUBLE PRECISION, no2 DOUBLE PRECISION, so2 DOUBLE PRECISION,
    co DOUBLE PRECISION, o3 DOUBLE PRECISION, nh3 DOUBLE PRECISION,       -- 24h mean (co, o3: max 8h mean)
    si_pm25 DOUBLE PRECISION, si_pm10 DOUBLE PRECISION, si_no2 DOUBLE PRECISION, si_so2 DOUBLE PRECISION,
    si_co DOUBLE PRECISION, si_o3 DOUBLE PRECISION, si_nh3 DOUBLE PRECISION,  -- CPCB sub-indices
    n_pollutants INTEGER, aqi DOUBLE PRECISION, aqi_category TEXT, dominant_pollutant TEXT,
    temperature_c DOUBLE PRECISION, humidity_pct DOUBLE PRECISION, precipitation_mm DOUBLE PRECISION,
    wind_speed_kmh DOUBLE PRECISION, pressure_hpa DOUBLE PRECISION,
    PRIMARY KEY (station_id, date_local)
);
CREATE TABLE IF NOT EXISTS gold.city_daily (
    city TEXT NOT NULL, date_local DATE NOT NULL,
    stations_reporting INTEGER, aqi_mean DOUBLE PRECISION, aqi_max DOUBLE PRECISION,
    aqi_category TEXT, dominant_pollutant TEXT,
    temperature_c DOUBLE PRECISION, humidity_pct DOUBLE PRECISION, precipitation_mm DOUBLE PRECISION,
    wind_speed_kmh DOUBLE PRECISION,
    PRIMARY KEY (city, date_local)
);
CREATE TABLE IF NOT EXISTS gold.pollutant_contribution (
    station_id BIGINT NOT NULL, city TEXT, date_local DATE NOT NULL, pollutant TEXT NOT NULL,
    sub_index DOUBLE PRECISION, is_dominant BOOLEAN,
    PRIMARY KEY (station_id, date_local, pollutant)
);
