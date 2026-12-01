# Data dictionary and validation rules

## Sources
| Source | Access | Used for |
|---|---|---|
| OpenAQ v3 (https://api.openaq.org/v3) | Free key from https://explore.openaq.org/register, sent in the `X-API-Key` header. Limits: 60 requests/min, 2,000/hour. | `/locations` (station search within 25 km of each city centre), `/sensors/{id}/hours` (hourly averages) |
| Open-Meteo historical forecast (https://historical-forecast-api.open-meteo.com/v1/forecast) | No key | Hourly weather at each station's coordinates, in UTC |
| CPCB National AQI (2014) breakpoints | https://ies.gov.in/arthapedia/concept/national-air-quality-index | AQI computation, in `src/aqi.py` |

## Tables
Units: pollutants are in µg/m³, except `co`, which is in mg/m³. Timestamps are UTC and mark the start of the hour. For Indian stations, hours start at :30 UTC (:00 IST). Weather is requested in station-local hours, so the two line up. `date_local` is the station's local date (Asia/Kolkata).

### meta.ingest_log: one row per extraction request
`run_id` · `source` (openaq_locations, openaq_hours or openmeteo) · `entity` (city, sensor or station id) · `extracted_at` · `window_from`/`window_to` · `status` (ok, empty or failed) · `http_status` · `row_count` · `raw_path` · `error`

### staging.*: raw JSON flattened, nothing removed
- `stations`, `sensors`: the stations chosen by `discover_stations`, as saved in `data/reference/stations.json`.
- `openaq_hours`: `run_id`, `station_id`, `sensor_id`, `parameter`, `units` (as reported by the API), `period_from_utc`, `value`, `percent_coverage`, `raw_file`.
- `weather_hourly`: `run_id`, `station_id`, `ts_utc`, then `temperature_c`, `humidity_pct`, `precipitation_mm`, `wind_speed_kmh`, `wind_dir_deg` and `pressure_hpa`, and `raw_file`.

### clean.*
- `stations`: `station_id`, `station_name` (whitespace normalised), `city` (title case), `latitude`, `longitude`, `timezone`, `provider`.
- `measurements` (PK `station_id, pollutant, ts_utc`): `value` in the normalised `unit`.
- `weather` (PK `station_id, ts_utc`): the six weather variables.
- `rejected_records`: `source`, `rule`, `record` (the original row as JSON), `run_id`, `rejected_at`.
- `missing_periods`: `station_id`, `pollutant`, `date_local`, `hours_present`, for days with fewer than 16 hours, including days with none.

### gold.*
- `station_hourly` (PK `station_id, ts_utc`): one column per pollutant plus the weather variables, with `date_local`, `hour_local` and `month`.
- `station_daily` (PK `station_id, date_local`):
  - Daily concentration per pollutant: the 24-hour mean, except CO and O3, which use the maximum 8-hour rolling mean.
  - The CPCB sub-index per pollutant (`si_*`), `n_pollutants`, `aqi`, `aqi_category` and `dominant_pollutant`.
  - Daily weather: mean temperature, humidity, wind and pressure, and the precipitation sum.
- `city_daily` (PK `city, date_local`): `stations_reporting`, `aqi_mean`, `aqi_max`, `aqi_category` (of the mean), `dominant_pollutant` (the most common one across stations), and the weather means.
- `pollutant_contribution` (PK `station_id, date_local, pollutant`): `sub_index`, `is_dominant`. This is the long format used for contribution charts.

## Validation rules (in `src/transform.py`)
| Rule | Applies to | Action |
|---|---|---|
| Duplicate `(station, pollutant, hour)` or `(station, hour)` | measurements, weather | Keep the row from the latest run; count the rest in the run stats |
| `missing_value` | value is null (measurements), or all weather variables are null | Reject |
| `unsupported_pollutant` | a parameter not in pm25, pm10, no2, so2, co, o3 or nh3 | Reject |
| `unknown_unit` | units other than µg/m³, mg/m³, ppb or ppm | Reject; the unit is never guessed |
| CPCB unit labels | Provider CPCB: values are taken in CPCB's own units (µg/m³; CO in mg/m³) whatever OpenAQ's label says. Evidence: the sensors installed from 2025 are labelled "ppb", but Vivek Vihar's CO median for 20–30 Nov 2026 is 1.72, which is impossible in ppb and typical in mg/m³, and its NO₂ median is 41 against 38 µg/m³ on the same station's 2021 sensor. SO₂ (19.5 against 5.6) does not settle it either way. **This is an assumption; state it in the report.** | Relabel, and count the rows in the run stats |
| Unit normalisation | ppb → µg/m³ = ppb × M / 24.45 (25 °C, 1 atm); ppm = 1000 ppb; CO converted to mg/m³ | Convert |
| `negative_value` | value < 0 | Reject |
| `above_plausible_max` | PM2.5 or PM10 > 999 (the monitors' calibrated range). Project choices: NO2 > 1000, SO2 > 2500, O3 > 1200, NH3 > 3000, CO > 60 mg/m³ | Reject |
| `future_timestamp` | timestamp later than the run time | Reject |
| `out_of_range_<var>` | temperature outside −30 to 55 °C, humidity outside 0–100 %, precipitation outside 0–300 mm/h, wind outside 0–250 km/h, direction outside 0–360°, pressure outside 600–1100 hPa | Reject |
| Missing period | fewer than 16 hours in a station-pollutant-day (CPCB minimum); the current, still-incomplete local day is not judged | Write to `missing_periods`; no sub-index that day |
| AQI sufficiency | fewer than 3 sub-indices, or neither PM2.5 nor PM10 among them (CPCB rule) | `aqi` is null for that station-day |

**AQI:** each sub-index is a linear interpolation within the CPCB bracket, and the AQI is the highest sub-index. CPCB leaves the "Severe" bracket open-ended. As a project choice, this pipeline extends it with the slope of the "Very Poor" bracket and caps the AQI at 500.
