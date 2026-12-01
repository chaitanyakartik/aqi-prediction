"""raw JSON -> staging -> clean (+ rejected_records, missing_periods) -> gold."""
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from src import aqi, config, db

# ---------------------------------------------------------------- validation rules
# Plausible upper limits per pollutant (ug/m3; co in mg/m3). PM: CPCB monitors are calibrated to 999 ug/m3.
# The other limits are project choices: about 1.5x the start of CPCB's "Severe" bracket.
MAX_VALUE = {"pm25": 999, "pm10": 999, "no2": 1000, "so2": 2500, "co": 60, "o3": 1200, "nh3": 3000}
WEATHER_RANGES = {"temperature_c": (-30, 55), "humidity_pct": (0, 100), "precipitation_mm": (0, 300),
                  "wind_speed_kmh": (0, 250), "wind_dir_deg": (0, 360), "pressure_hpa": (600, 1100)}
# Molar masses for ppm/ppb -> ug/m3 at 25 C, 1 atm: ug/m3 = ppb * M / 24.45
MOLAR_MASS = {"no2": 46.01, "so2": 64.07, "o3": 48.00, "co": 28.01, "nh3": 17.03}
# Assumption (see docs/data_dictionary.md): CPCB stations publish in ug/m3 (CO in mg/m3). OpenAQ labels the
# sensors CPCB installed from 2025 as "ppb", but the values are on CPCB's own scale (e.g. CO median 1.72 at
# Vivek Vihar, Nov 2026: impossible as ppb, typical as mg/m3; NO2 median 41 vs 38 ug/m3 on the 2021 sensor).
# So for provider CPCB the native unit is used whatever the label says.
CPCB_NATIVE_UNIT = {"co": "mg/m3"}  # every other pollutant: ug/m3


# ---------------------------------------------------------------- staging
def load_staging(run_id: str, stations: list[dict]) -> dict:
    """Flatten this run's raw files into staging tables. Rerunning a run_id replaces its rows."""
    st = pd.DataFrame([{k: s[k] for k in ("station_id", "name", "city", "latitude", "longitude",
                                          "timezone", "provider")} for s in stations])
    sensors = pd.DataFrame([{"sensor_id": x["sensor_id"], "station_id": s["station_id"],
                             "parameter": x["parameter"], "units": x["units"]}
                            for s in stations for x in s["sensors"]],
                           columns=["sensor_id", "station_id", "parameter", "units"])
    db.copy_df(st, "staging.stations", truncate=True)
    db.copy_df(sensors, "staging.sensors", truncate=True)
    sensor_station = dict(zip(sensors.sensor_id, sensors.station_id))
    station_tz = dict(zip(st.station_id, st.timezone))

    rows = []
    for page in sorted((config.RAW_DIR / "openaq" / run_id).glob("sensor_*/page_*.json")):
        sensor_id = int(page.parent.name.split("_")[1])
        for r in json.loads(page.read_text()).get("results", []):
            rows.append({
                "run_id": run_id, "station_id": sensor_station.get(sensor_id), "sensor_id": sensor_id,
                "parameter": r["parameter"]["name"], "units": r["parameter"]["units"],
                "period_from_utc": r["period"]["datetimeFrom"]["utc"], "value": r.get("value"),
                "percent_coverage": (r.get("coverage") or {}).get("percentCoverage"),
                "raw_file": str(page.relative_to(config.DATA_DIR)),
            })
    hours = pd.DataFrame(rows, columns=["run_id", "station_id", "sensor_id", "parameter", "units",
                                        "period_from_utc", "value", "percent_coverage", "raw_file"])
    db.copy_df(hours, "staging.openaq_hours", delete_where="run_id = %s", params=(run_id,))

    frames = []
    for f in sorted((config.RAW_DIR / "openmeteo" / run_id).glob("station_*.json")):
        hourly = json.loads(f.read_text()).get("hourly", {})
        df = pd.DataFrame(hourly).rename(columns={"time": "ts_utc", **config.WEATHER_VARS})
        sid = int(f.stem.split("_")[1])
        # Open-Meteo returns naive station-local times; normalise to UTC.
        df["ts_utc"] = pd.to_datetime(df["ts_utc"]).dt.tz_localize(station_tz[sid]).dt.tz_convert("UTC")
        df["station_id"] = sid
        df["run_id"], df["raw_file"] = run_id, str(f.relative_to(config.DATA_DIR))
        frames.append(df)
    wcols = ["run_id", "station_id", "ts_utc", *config.WEATHER_VARS.values(), "raw_file"]
    weather = pd.concat(frames)[wcols] if frames else pd.DataFrame(columns=wcols)
    db.copy_df(weather, "staging.weather_hourly", delete_where="run_id = %s", params=(run_id,))
    return {"openaq_rows": len(hours), "weather_rows": len(weather)}


# ---------------------------------------------------------------- clean
def _normalise_units(df: pd.DataFrame) -> pd.DataFrame:
    """All pollutants to ug/m3, except CO to mg/m3 (the unit CPCB's AQI table uses). Unknown units -> NaN."""
    u = df["units"].str.strip().str.lower().str.replace("³", "3").str.replace("µ", "u").str.replace("μ", "u")
    cpcb = df["provider"].eq("CPCB")
    native = df["parameter"].map(CPCB_NATIVE_UNIT).fillna("ug/m3")
    df = df.assign(unit_relabelled=cpcb & (u != native))
    u = u.where(~cpcb, native)
    mm = df["parameter"].map(MOLAR_MASS)
    ugm3 = np.select(
        [u == "ug/m3", u == "mg/m3", u == "ppb", u == "ppm"],
        [df["value"], df["value"] * 1000, df["value"] * mm / 24.45, df["value"] * 1000 * mm / 24.45],
        default=np.nan,
    )
    df = df.assign(known_unit=u.isin(["ug/m3", "mg/m3", "ppb", "ppm"]), value_ugm3=ugm3)
    df["value_clean"] = np.where(df["parameter"] == "co", df["value_ugm3"] / 1000, df["value_ugm3"])
    df["unit"] = np.where(df["parameter"] == "co", "mg/m3", "ug/m3")
    return df


def _reject(df: pd.DataFrame, mask: pd.Series, rule: str, source: str, rejects: list) -> pd.DataFrame:
    """Move rows matching mask into the rejects list (with the rule name), return the remaining rows."""
    bad = df[mask]
    if len(bad):
        rejects.append(pd.DataFrame({
            "source": source, "rule": rule, "run_id": bad["run_id"].values,
            "record": bad.drop(columns=["run_id"]).astype(str).to_dict("records"),
        }))
    return df[~mask]


def clean_validate() -> dict:
    """Rebuild the clean layer from all of staging (small data, so a full rebuild keeps it simple and idempotent)."""
    now = pd.Timestamp(datetime.now(timezone.utc))
    rejects, stats = [], {}

    # Stations: normalised names, one row per station.
    st = db.read("SELECT * FROM staging.stations")
    st["station_name"] = st["name"].str.strip().str.replace(r"\s+", " ", regex=True)
    st["city"] = st["city"].str.strip().str.title()
    db.copy_df(st[["station_id", "station_name", "city", "latitude", "longitude", "timezone", "provider"]],
               "clean.stations", truncate=True)
    tz = dict(zip(st.station_id, st.timezone))

    # Measurements
    m = db.read("""SELECT h.*, s.provider FROM staging.openaq_hours h
                   LEFT JOIN staging.stations s USING (station_id)""")
    m["ts_utc"] = pd.to_datetime(m["period_from_utc"], utc=True)
    m["parameter"] = m["parameter"].str.strip().str.lower()
    before = len(m)
    m = m.sort_values("run_id").drop_duplicates(["station_id", "parameter", "ts_utc"], keep="last")
    stats["duplicates_removed"] = before - len(m)
    m = _normalise_units(m)
    stats["unit_label_relabelled_cpcb"] = int(m["unit_relabelled"].sum())
    src = "openaq_hours"
    m = _reject(m, m["value"].isna(), "missing_value", src, rejects)
    m = _reject(m, ~m["parameter"].isin(config.POLLUTANTS), "unsupported_pollutant", src, rejects)
    m = _reject(m, ~m["known_unit"], "unknown_unit", src, rejects)
    m = _reject(m, m["value_clean"] < 0, "negative_value", src, rejects)
    m = _reject(m, m["value_clean"] > m["parameter"].map(MAX_VALUE), "above_plausible_max", src, rejects)
    m = _reject(m, m["ts_utc"] > now, "future_timestamp", src, rejects)
    clean_m = m.rename(columns={"parameter": "pollutant"})[["station_id", "pollutant", "ts_utc", "value_clean", "unit"]]
    clean_m = clean_m.rename(columns={"value_clean": "value"})
    db.copy_df(clean_m, "clean.measurements", truncate=True)
    stats["measurements"] = len(clean_m)

    # Weather
    w = db.read("SELECT * FROM staging.weather_hourly")
    before = len(w)
    w = w.sort_values("run_id").drop_duplicates(["station_id", "ts_utc"], keep="last")
    stats["weather_duplicates_removed"] = before - len(w)
    wcols = list(config.WEATHER_VARS.values())
    w = _reject(w, w[wcols].isna().all(axis=1), "missing_value", "weather_hourly", rejects)
    for col, (lo, hi) in WEATHER_RANGES.items():
        w = _reject(w, (w[col] < lo) | (w[col] > hi), f"out_of_range_{col}", "weather_hourly", rejects)
    db.copy_df(w[["station_id", "ts_utc", *wcols]], "clean.weather", truncate=True)
    stats["weather"] = len(w)

    # Rejected records (rebuilt with the clean layer)
    rej = pd.concat(rejects) if rejects else pd.DataFrame(columns=["source", "rule", "run_id", "record"])
    db.copy_df(rej[["source", "rule", "record", "run_id"]], "clean.rejected_records", truncate=True)
    stats["rejected"] = rej.groupby("rule").size().to_dict() if len(rej) else {}

    # Missing periods: station-pollutant-days (local date) with < 16 hours, including days with no data at all.
    if len(clean_m):
        cm = clean_m.copy()
        cm["date_local"] = [t.tz_convert(tz.get(s, "Asia/Kolkata")).date() for t, s in zip(cm.ts_utc, cm.station_id)]
        counts = cm.groupby(["station_id", "pollutant", "date_local"]).size().rename("hours_present").reset_index()
        full = []
        for (s, p), g in counts.groupby(["station_id", "pollutant"]):
            days = pd.date_range(g.date_local.min(), g.date_local.max(), freq="D").date
            full.append(pd.DataFrame({"station_id": s, "pollutant": p, "date_local": days}))
        counts = pd.concat(full).merge(counts, how="left").fillna({"hours_present": 0})
        # The newest local day is still in progress (runs happen at 00:00 UTC = 05:30 IST), so it is not judged yet.
        today_local = pd.Timestamp.now(tz="Asia/Kolkata").date()
        counts = counts[counts.date_local < today_local]
        missing = counts[counts.hours_present < aqi.MIN_HOURS].astype({"hours_present": int})
    else:
        missing = pd.DataFrame(columns=["station_id", "pollutant", "date_local", "hours_present"])
    db.copy_df(missing, "clean.missing_periods", truncate=True)
    stats["missing_station_pollutant_days"] = len(missing)
    return stats


# ---------------------------------------------------------------- gold
def _daily_pollutant(g: pd.DataFrame, pollutant: str) -> tuple[float, int]:
    """(daily concentration, hours) for one station-pollutant-day.
    24h mean for most pollutants; for CO and O3 the max of 8-hour rolling means (>= 6 hours in each window)."""
    s = g.set_index("ts_utc")["value"].sort_index()
    if pollutant in ("co", "o3"):
        return s.rolling("8h", min_periods=6).mean().max(), len(s)
    return s.mean(), len(s)


def build_gold() -> dict:
    """Rebuild gold tables from clean."""
    st = db.read("SELECT station_id, station_name, city, timezone FROM clean.stations")
    m = db.read("SELECT station_id, pollutant, ts_utc, value FROM clean.measurements")
    w = db.read("SELECT * FROM clean.weather")
    if m.empty:
        return {"station_daily": 0}
    m["ts_utc"] = pd.to_datetime(m["ts_utc"], utc=True)
    w["ts_utc"] = pd.to_datetime(w["ts_utc"], utc=True)
    tz = dict(zip(st.station_id, st.timezone))

    # station_hourly: pollutants wide + weather joined on station and hour
    hourly = m.pivot_table(index=["station_id", "ts_utc"], columns="pollutant", values="value").reset_index()
    for p in config.POLLUTANTS:
        if p not in hourly:
            hourly[p] = np.nan
    hourly = hourly.merge(w, on=["station_id", "ts_utc"], how="left").merge(
        st[["station_id", "station_name", "city"]], on="station_id", how="left")
    local = [t.tz_convert(tz.get(s, "Asia/Kolkata")) for t, s in zip(hourly.ts_utc, hourly.station_id)]
    hourly["date_local"] = [t.date() for t in local]
    hourly["hour_local"] = [t.hour for t in local]
    hourly["month"] = [t.month for t in local]
    wcols = list(config.WEATHER_VARS.values())
    hcols = ["station_id", "city", "station_name", "ts_utc", "date_local", "hour_local", "month",
             *config.POLLUTANTS, *wcols]
    db.copy_df(hourly[hcols], "gold.station_hourly", truncate=True)

    # station_daily: per-pollutant daily concentration -> CPCB sub-index -> AQI
    m = m.merge(hourly[["station_id", "ts_utc", "date_local"]], on=["station_id", "ts_utc"])
    recs = []
    for (sid, day), g in m.groupby(["station_id", "date_local"]):
        rec = {"station_id": sid, "date_local": day}
        subs = {}
        for p in config.POLLUTANTS:
            gp = g[g.pollutant == p]
            conc, hours = _daily_pollutant(gp, p) if len(gp) else (np.nan, 0)
            rec[p] = conc
            subs[p] = aqi.sub_index(p, conc) if hours >= aqi.MIN_HOURS else np.nan
            rec[f"si_{p}"] = subs[p]
        rec["n_pollutants"] = int(sum(not np.isnan(v) for v in subs.values()))
        rec["aqi"], rec["dominant_pollutant"] = aqi.overall(subs)
        rec["aqi_category"] = aqi.category(rec["aqi"])
        recs.append(rec)
    daily = pd.DataFrame(recs)
    wd = hourly.groupby(["station_id", "date_local"]).agg(
        temperature_c=("temperature_c", "mean"), humidity_pct=("humidity_pct", "mean"),
        precipitation_mm=("precipitation_mm", "sum"), wind_speed_kmh=("wind_speed_kmh", "mean"),
        pressure_hpa=("pressure_hpa", "mean")).reset_index()
    daily = daily.merge(wd, on=["station_id", "date_local"], how="left").merge(
        st[["station_id", "station_name", "city"]], on="station_id", how="left")
    dcols = ["station_id", "city", "station_name", "date_local", *config.POLLUTANTS,
             *[f"si_{p}" for p in config.POLLUTANTS], "n_pollutants", "aqi", "aqi_category",
             "dominant_pollutant", "temperature_c", "humidity_pct", "precipitation_mm", "wind_speed_kmh", "pressure_hpa"]
    db.copy_df(daily[dcols], "gold.station_daily", truncate=True)

    # city_daily: average over stations with a valid AQI that day
    valid = daily.dropna(subset=["aqi"])
    city = valid.groupby(["city", "date_local"]).agg(
        stations_reporting=("station_id", "nunique"), aqi_mean=("aqi", "mean"), aqi_max=("aqi", "max"),
        dominant_pollutant=("dominant_pollutant", lambda s: s.mode().iat[0]),
        temperature_c=("temperature_c", "mean"), humidity_pct=("humidity_pct", "mean"),
        precipitation_mm=("precipitation_mm", "mean"), wind_speed_kmh=("wind_speed_kmh", "mean")).reset_index()
    city["aqi_category"] = city["aqi_mean"].map(aqi.category)
    db.copy_df(city, "gold.city_daily", truncate=True)

    # pollutant_contribution: long format, one row per station-day-pollutant with a sub-index
    contrib = valid.melt(id_vars=["station_id", "city", "date_local", "dominant_pollutant"],
                         value_vars=[f"si_{p}" for p in config.POLLUTANTS], var_name="pollutant",
                         value_name="sub_index").dropna(subset=["sub_index"])
    contrib["pollutant"] = contrib["pollutant"].str.removeprefix("si_")
    contrib["is_dominant"] = contrib["pollutant"] == contrib["dominant_pollutant"]
    db.copy_df(contrib[["station_id", "city", "date_local", "pollutant", "sub_index", "is_dominant"]],
               "gold.pollutant_contribution", truncate=True)
    return {"station_hourly": len(hourly), "station_daily": len(daily),
            "station_days_with_aqi": len(valid), "city_daily": len(city)}
