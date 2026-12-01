# AQI Analysis and Prediction

This is an individual academic project for the Data Engineering and MLOps course. The full brief is in [`docs/brief.pdf`](docs/brief.pdf).

- **Part 1 (50 marks):** ingest air-quality and weather data, then move it through raw, staging, cleaned and analytical layers with quality checks. Load it into PostgreSQL under Airflow orchestration, and build a dashboard with five or more views.
- **Part 2 (50 marks):** predict next-day AQI (regression) or the AQI category (classification). Track runs with MLflow, serve the model with FastAPI in Docker, and monitor drift.

**Chosen design:** Option A in [`docs/IDEAS.md`](docs/IDEAS.md): OpenAQ v3 and Open-Meteo, collected by Python, orchestrated by Airflow, stored in PostgreSQL and shown in Streamlit.

## How it works
One Airflow DAG, `aqi_daily`, runs these steps in order. Each step is a function in `src/pipeline.py`, so it can also be run without Airflow (`python -m src.pipeline <step>`).

| # | Step | What it does | Output |
|---|---|---|---|
| 1 | `init_db` | Creates the schemas and tables (idempotent) | `meta`, `staging`, `clean`, `gold` |
| 2 | `discover_stations` | On first run only, finds the 2 best OpenAQ stations per city (3+ pollutants, including PM2.5 or PM10) | `data/reference/stations.json` |
| 3 | `extract_openaq` | Hourly values for every station sensor, from the last loaded day (minus 2 days of overlap) up to today. The first run backfills 365 days. | raw JSON in `data/raw/openaq/<run>/`, one `meta.ingest_log` row per sensor |
| 4 | `extract_weather` | Hourly Open-Meteo weather at each station's coordinates, for the same window | raw JSON in `data/raw/openmeteo/<run>/` |
| 5 | `load_staging` | Flattens this run's raw files into typed tables | `staging.*` |
| 6 | `clean_validate` | Normalises timestamps, names and units; removes duplicates; applies validation rules; finds missing periods | `clean.*`, `clean.rejected_records`, `clean.missing_periods` |
| 7 | `build_gold` | Computes hourly and daily averages, the CPCB AQI and category, the dominant pollutant and the weather join | `gold.*` |

The Streamlit dashboard reads only from `gold`, `meta` and `clean.rejected_records`.

## Part 1 checklist (required implementation)
- [x] Dataset(s) acquired and documented (source name and access instructions)
- [x] Automated or reproducible ingestion scripts
- [x] Airflow DAG (or an approved equivalent)
- [x] Raw, staging, cleaned and analytical layers
- [x] Data-quality checks, plus a rejected-record or error log
- [x] Transformed data loaded into PostgreSQL
- [x] At least one analytical table or data mart
- [x] Streamlit or Tableau dashboard with five or more views
- [x] Architecture diagram and data dictionary
- [x] One end-to-end run demonstrated

## Part 1 submission package
1. Source code and ETL scripts
2. Airflow DAG or orchestration workflow
3. Database schema and sample populated tables
4. Dataset source information and access instructions
5. Architecture diagram and pipeline flow
6. Data dictionary and validation rules
7. Tableau Public link or Streamlit app
8. Report (8-10 pages)
9. Screenshots or execution evidence
10. This README, with setup and run instructions

Screenshots from the first end-to-end run (1 Dec 2026, 365-day backfill) are in `docs/screenshots/`. The 8-10 page report is still to be written.

## Setup and run
Requirements: Docker Desktop and a free OpenAQ API key (https://explore.openaq.org/register).

```bash
cp .env.example .env          # then set OPENAQ_API_KEY and a POSTGRES_PASSWORD
docker compose up -d --build  # Postgres :43021, Airflow :43046, dashboard :43081 (all on localhost)
```
1. Open Airflow at http://localhost:43046, unpause **aqi_daily** and trigger it. The first run backfills 365 days; at OpenAQ's 60 requests per minute this should take roughly 15 minutes (an estimate, not yet measured). After that it runs daily.
2. Open the dashboard at http://localhost:43081.

To run the pipeline without Airflow (same code):
```bash
docker compose exec airflow bash -c "cd /opt/aqi && python -m src.pipeline all"
```
To run the tests: `uv venv -p 3.12 .venv && uv pip install -p .venv -r requirements.txt && .venv/bin/python -m pytest -q tests`

To start from an empty warehouse: `docker compose down -v && rm -rf data/raw data/reference`

## Repository layout
```
docker-compose.yml     postgres + airflow + dashboard
dags/aqi_daily.py      the Airflow DAG (one task per pipeline step)
src/config.py          cities, pollutants, endpoints, env vars
src/extract.py         OpenAQ + Open-Meteo collectors -> data/raw + meta.ingest_log
src/transform.py       staging -> clean (validation, rejects, missing periods) -> gold
src/aqi.py             CPCB AQI breakpoints, sub-index, category
src/pipeline.py        the steps, also runnable from the command line
sql/schema.sql         all tables (meta, staging, clean, gold)
app/dashboard.py       Streamlit dashboard (7 views)
tests/test_aqi.py      AQI maths against the CPCB table
docs/                  brief, architecture, data dictionary, options considered
```
