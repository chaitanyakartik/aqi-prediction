# Implementation options

There are three ways to build this; pick one. All three share the same layers and gold tables (listed at the bottom), so the choice only changes **where the data comes from** and **how heavy the tooling is**.

Marks to keep in view for Part 1: ETL, validation and storage are worth **20 of the 50**, so whichever option you pick, put the effort there.

---

## Option A: live APIs on Airflow, Postgres and Streamlit *(recommended)*

This is exactly the architecture the brief suggests, so no approval is needed.

- **Data:** OpenAQ v3 for hourly pollutants at 3-5 Indian cities (about 2-3 stations each), plus Open-Meteo for hourly weather at each station's latitude and longitude.
  - OpenAQ: v1 and v2 now return 410, so use v3. It needs a free API key sent in the `X-API-Key` header, and you query measurements per sensor (`/v3/sensors/{id}/hours`).
  - Open-Meteo: no key. Use `archive-api.open-meteo.com/v1/archive` for history and `api.open-meteo.com/v1/forecast` for recent days.
- **Run:** a single `docker-compose.yml` starts Postgres and Airflow. One DAG runs daily:
  `extract_openaq → extract_weather → load_staging → clean_validate → build_gold`.
  The first run backfills about 12 months, and each later run fetches only the previous day.
- **Storage:** raw JSON lands in `data/raw/<source>/<date>/`. The `staging`, `clean` and `gold` layers are Postgres schemas, and every extraction writes one row to an `ingest_log` table.
- **Dashboard:** Streamlit, because Part 2 needs model predictions inside the app and Tableau handles that poorly.
- **Part 2:** add MLflow and a FastAPI container to the same compose file. Features are read from `gold`.
- **Effort:** medium. Setting up Airflow in Docker takes half a day; the rest is ordinary pandas and SQL.
- **Risk:** OpenAQ coverage in India is patchy. Check stations in the OpenAQ explorer before picking cities, and keep only stations that report 3 or more pollutants including PM2.5 or PM10; otherwise no valid AQI can be computed. Twelve months of data gives about 365 daily rows per station, so a chronological test split covers a season the model has seen at most once. Option B avoids this.

```
aqi-prediction/
├── docker-compose.yml        # postgres + airflow (later: mlflow, api)
├── dags/aqi_daily.py         # the one DAG
├── src/
│   ├── extract.py            # openaq + open-meteo collectors → data/raw
│   ├── transform.py          # normalize, dedupe, validate, join, AQI calc
│   └── db.py                 # connection from .env
├── sql/schema.sql            # staging / clean / gold tables
├── app/dashboard.py          # streamlit
└── docs/                     # diagram, data dictionary, report
```

---

## Option B: Kaggle CPCB history plus a daily API top-up

Use this option if you want **years** of data for Part 2.

- **Data:** the Kaggle dataset "Air Quality Data in India (2015 - 2020)" by rohanrao (CPCB data for 26 cities, with daily and hourly files per city and per station) is the historical bulk. Check its licence on the Kaggle page and cite it in the report. Open-Meteo archive weather is joined to it, and a small daily OpenAQ extract keeps it live and satisfies the "scheduled ingestion" requirement.
- **Run:** the same Airflow and Postgres compose setup as Option A, with two DAGs: a one-off `backfill_csv` and a daily `openaq_daily`.
- **Bonus check:** the CSV already has CPCB's AQI. Recompute AQI yourself and log any mismatch as a validation rule. This makes a strong report section.
- **Effort:** medium, about the same as Option A plus one CSV loader.
- **Risk:** a gap appears between 2020 (where the CSV ends) and the live data. Call it out as a "missing period" finding, which the brief asks you to identify, and train Part 2 on the CSV years only.

The tree is the same as Option A, plus `src/load_csv.py` and `dags/backfill_csv.py`.

---

## Option C: lightweight, with no Airflow and no Docker *(needs instructor approval)*

- **Data:** either source.
- **Run:** a Prefect flow (or a plain `python -m pipeline run` on cron) replaces Airflow. Postgres can be a local install, or DuckDB can replace it.
- **Effort:** low. Everything runs with `pip install` and nothing else.
- **Risk:** the brief says "Airflow DAG, **or an approved equivalent**" and "PostgreSQL **or another approved** database". Without written approval you could lose orchestration and storage marks, and Part 2 still requires Docker anyway.

---

## Shared across all options

**Layers**
| Layer | Where | What happens |
|---|---|---|
| raw | `data/raw/` JSON/CSV, untouched | Exactly what the API or file returned |
| staging | `staging.*` | Typed columns, with source and extraction timestamp attached |
| clean | `clean.*` | UTC timestamps, normalized station names, consistent units (µg/m³; CO in mg/m³), duplicates removed |
| gold | `gold.*` | Hourly and daily averages, AQI and category, joined with weather |
| rejects | `clean.rejected_records` | Each failing row and the name of the rule it failed |

**Validation rules (starting set)**
- A pollutant value must be non-negative and below a plausible maximum (for example PM2.5 < 1000 µg/m³).
- `(station, pollutant, timestamp)` must be unique.
- The timestamp must not be in the future.
- A station-day is flagged as a **missing period** when it has fewer than 16 of 24 hours. This is CPCB's minimum for computing a sub-index.
- An overall AQI is computed only when at least 3 pollutants are available, and one of them must be PM2.5 or PM10. This is also a CPCB rule; days that miss it are written to the rejects table as "insufficient for AQI".
- Weather values must fall in physical ranges (humidity 0-100, and so on).

**AQI:** use India's National AQI (CPCB breakpoints). Compute a sub-index per pollutant (24-hour average for PM2.5, PM10, NO2, SO2 and NH3; 8-hour maximum for CO and O3), and the AQI is the maximum sub-index. The categories are Good, Satisfactory, Moderate, Poor, Very Poor and Severe.

**Gold tables:** `station_hourly`, `station_daily` (AQI and category plus weather), `city_daily`, and `pollutant_contribution` (which pollutant drove the AQI each day).

**Five dashboard views:** AQI trend by date and station; the dominant-pollutant share; a city comparison; an hour × month heatmap; and AQI against humidity, wind and rain.
