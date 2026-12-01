"""Collectors: OpenAQ v3 (pollutants) and Open-Meteo (weather).

Every API response is written untouched to data/raw/<source>/<run_id>/ BEFORE any transformation,
and every request gets one row in meta.ingest_log (status ok / empty / failed, HTTP code, row count, error).
"""
import json
import time
from datetime import date, datetime, timedelta, timezone

import requests

from src import config, db

SESSION = requests.Session()


def _get(url: str, params: dict, headers: dict | None = None, tries: int = 7):
    """GET with retries. Returns (http_status, json_or_None, error_or_None). Never raises on HTTP errors."""
    error = None
    for attempt in range(tries):
        try:
            r = SESSION.get(url, params=params, headers=headers or {}, timeout=60)
        except requests.RequestException as exc:          # network/DNS error: back off (1+2+...+32 s ~ 1 min) and retry
            error = f"{type(exc).__name__}: {exc}"
            time.sleep(min(2 ** attempt, 60))
            continue
        if r.status_code == 429:                            # rate limited: wait for the window to reset
            wait = int(r.headers.get("x-ratelimit-reset", "60") or 60)
            time.sleep(min(max(wait, 5), 120))
            error = "429 Too Many Requests"
            continue
        if r.status_code >= 500:
            error = f"{r.status_code}: {r.text[:200]}"
            time.sleep(2 ** attempt)
            continue
        if r.status_code != 200:                            # 4xx other than 429: not retryable
            return r.status_code, None, f"{r.status_code}: {r.text[:300]}"
        return 200, r.json(), None
    return None, None, error


def _save(path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))


def _openaq_headers() -> dict:
    return {"X-API-Key": config.OPENAQ_API_KEY}


# ---------------------------------------------------------------- stations
def _is_recent(utc: str | None, since: datetime) -> bool:
    return utc is not None and datetime.fromisoformat(utc.replace("Z", "+00:00")) >= since


def _active_sensors(run_id: str, location_id: int, recent: datetime) -> list[dict]:
    """One sensor per pollutant: the one still reporting. CPCB stations on OpenAQ list an old sensor
    (stopped 2022, ug/m3) next to its replacement (from 2025, often ppb) for the same pollutant."""
    status, body, err = _get(f"{config.OPENAQ_BASE}/locations/{location_id}/sensors", {}, _openaq_headers())
    time.sleep(config.REQUEST_PAUSE_S)
    if body is None:
        db.log_ingest(run_id, "openaq_sensors", location_id, "failed", http_status=status, error=err)
        return []
    raw = config.RAW_DIR / "openaq_sensors" / run_id / f"location_{location_id}.json"
    _save(raw, body)
    db.log_ingest(run_id, "openaq_sensors", location_id, "ok", http_status=status,
                  row_count=len(body.get("results", [])), raw_path=raw)
    best = {}
    for s in body.get("results", []):
        p, last = s["parameter"]["name"], (s.get("datetimeLast") or {}).get("utc")
        if p in config.POLLUTANTS and _is_recent(last, recent) and (p not in best or last > best[p][0]):
            best[p] = (last, {"sensor_id": s["id"], "parameter": p, "units": s["parameter"]["units"]})
    return [v[1] for v in best.values()]


def discover_stations(run_id: str, force: bool = False) -> list[dict]:
    """Pick STATIONS_PER_CITY stations per city and save them to data/reference/stations.json.
    Done once; later runs reuse the file so the station set stays fixed (reproducible)."""
    if config.STATIONS_FILE.exists() and not force:
        return json.loads(config.STATIONS_FILE.read_text())

    chosen = []
    recent = datetime.now(timezone.utc) - timedelta(days=30)
    for city, (lat, lon) in config.CITIES.items():
        params = {"coordinates": f"{lat:.4f},{lon:.4f}", "radius": 25000, "iso": "IN", "limit": 1000}
        status, body, err = _get(f"{config.OPENAQ_BASE}/locations", params, _openaq_headers())
        raw = config.RAW_DIR / "openaq_locations" / run_id / f"{city}.json"
        if body is None:
            db.log_ingest(run_id, "openaq_locations", city, "failed", http_status=status, error=err)
            continue
        _save(raw, body)
        candidates = []
        for loc in body.get("results", []):
            names = {s["parameter"]["name"] for s in loc.get("sensors", [])} & set(config.POLLUTANTS)
            last = (loc.get("datetimeLast") or {}).get("utc")
            if _is_recent(last, recent) and len(names) >= 3 and names & {"pm25", "pm10"}:
                in_city = city.lower() in loc["name"].lower()       # e.g. prefer "Vivek Vihar, Delhi" over Ghaziabad
                candidates.append((in_city, len(names), last, loc))
        candidates.sort(key=lambda c: c[:3], reverse=True)         # in the city, most pollutants, most recent
        picked = 0
        for *_, loc in candidates:
            if picked == config.STATIONS_PER_CITY:
                break
            sensors = _active_sensors(run_id, loc["id"], recent)
            if len(sensors) < 3 or not ({"pm25", "pm10"} & {s["parameter"] for s in sensors}):
                continue
            picked += 1
            chosen.append({
                "station_id": loc["id"], "name": loc["name"], "city": city,
                "latitude": loc["coordinates"]["latitude"], "longitude": loc["coordinates"]["longitude"],
                "timezone": loc.get("timezone") or "Asia/Kolkata",
                "provider": (loc.get("provider") or {}).get("name"),
                "sensors": sensors,
            })
        db.log_ingest(run_id, "openaq_locations", city, "ok" if candidates else "empty", http_status=status,
                      row_count=len(body.get("results", [])), raw_path=raw)
        time.sleep(config.REQUEST_PAUSE_S)

    if not chosen:
        raise RuntimeError("No OpenAQ stations found (check OPENAQ_API_KEY and meta.ingest_log).")
    _save(config.STATIONS_FILE, chosen)
    return chosen


# ---------------------------------------------------------------- window
def plan_window(source: str, entity, run_id: str) -> tuple[date, date]:
    """Incremental window for one sensor/station: from its last successful window end (minus overlap),
    or BACKFILL_DAYS if it has never succeeded. Rows from the current run are ignored, so an Airflow retry
    re-plans the same window and a sensor that failed last time still gets its full backfill."""
    today = datetime.now(timezone.utc).date()
    last = db.read("""SELECT max(window_to) AS d FROM meta.ingest_log
                      WHERE source = %s AND entity = %s AND status = 'ok' AND run_id <> %s""",
                   (source, str(entity), run_id))["d"].iloc[0]
    start = today - timedelta(days=config.BACKFILL_DAYS) if last is None else last - timedelta(days=config.OVERLAP_DAYS)
    return start, today


# ---------------------------------------------------------------- OpenAQ hourly values
def extract_openaq(run_id: str, stations: list[dict]) -> dict:
    """Hourly averages per sensor, paginated (1000 rows/page). One ingest_log row per sensor."""
    ok = failed = 0
    windows = []
    # Resume: if Airflow retries this task, sensors that already succeeded in this run are not fetched again.
    done = set(db.read("""SELECT entity FROM meta.ingest_log WHERE source = 'openaq_hours'
                          AND run_id = %s AND status IN ('ok', 'empty')""", (run_id,))["entity"])
    for st in stations:
        for s in st["sensors"]:
            if str(s["sensor_id"]) in done:
                ok += 1
                continue
            start, end = plan_window("openaq_hours", s["sensor_id"], run_id)
            windows.append((start, end))
            sensor_dir = config.RAW_DIR / "openaq" / run_id / f"sensor_{s['sensor_id']}"
            rows, page, err, status = 0, 1, None, None
            while True:
                params = {"datetime_from": f"{start}T00:00:00Z", "datetime_to": f"{end}T00:00:00Z",
                          "limit": 1000, "page": page}
                status, body, err = _get(f"{config.OPENAQ_BASE}/sensors/{s['sensor_id']}/hours",
                                         params, _openaq_headers())
                time.sleep(config.REQUEST_PAUSE_S)
                if body is None:
                    break
                results = body.get("results", [])
                _save(sensor_dir / f"page_{page:03d}.json", body)
                rows += len(results)
                if len(results) < 1000:
                    break
                page += 1
            if err:
                failed += 1
                db.log_ingest(run_id, "openaq_hours", s["sensor_id"], "failed", (start, end), status, rows,
                              sensor_dir, err)
            else:
                ok += 1
                db.log_ingest(run_id, "openaq_hours", s["sensor_id"], "ok" if rows else "empty", (start, end),
                              status, rows, sensor_dir)
    if ok == 0:
        raise RuntimeError(f"All {failed} OpenAQ sensor requests failed; see meta.ingest_log run_id={run_id}")
    return {"window": [str(min(windows)[0]), str(max(windows)[1])], "sensors_ok": ok, "sensors_failed": failed}


# ---------------------------------------------------------------- Open-Meteo weather
def extract_weather(run_id: str, stations: list[dict]) -> dict:
    """Hourly weather at each station's coordinates, in station-local time. One ingest_log row per station."""
    ok = failed = 0
    windows = []
    for st in stations:
        start, end = plan_window("openmeteo", st["station_id"], run_id)
        windows.append((start, end))
        params = {"latitude": st["latitude"], "longitude": st["longitude"],
                  "start_date": str(start), "end_date": str(end - timedelta(days=1)),
                  "hourly": ",".join(config.WEATHER_VARS),
                  # local hours, so they line up with OpenAQ's CPCB hours (which start at :30 UTC = :00 IST)
                  "timezone": st["timezone"]}
        status, body, err = _get(config.OPENMETEO_URL, params)
        raw = config.RAW_DIR / "openmeteo" / run_id / f"station_{st['station_id']}.json"
        if body is None:
            failed += 1
            db.log_ingest(run_id, "openmeteo", st["station_id"], "failed", (start, end), status, error=err)
            continue
        _save(raw, body)
        ok += 1
        n = len(body.get("hourly", {}).get("time", []))
        db.log_ingest(run_id, "openmeteo", st["station_id"], "ok" if n else "empty", (start, end), status, n, raw)
    if ok == 0:
        raise RuntimeError(f"All {failed} Open-Meteo requests failed; see meta.ingest_log run_id={run_id}")
    return {"window": [str(min(windows)[0]), str(max(windows)[1])], "stations_ok": ok, "stations_failed": failed}
