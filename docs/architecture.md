# Architecture

```mermaid
flowchart LR
  subgraph S[Source layer]
    OAQ[OpenAQ v3 API<br/>hourly pollutants]
    OM[Open-Meteo API<br/>hourly weather]
  end
  subgraph I[Ingestion layer: Airflow DAG aqi_daily]
    EX[src/extract.py<br/>requests + retries + rate limit]
    LOG[(meta.ingest_log<br/>source, status, HTTP code, rows, error)]
  end
  subgraph R[Raw layer]
    RAW[data/raw/&lt;source&gt;/&lt;run_id&gt;/*.json<br/>untouched API responses]
  end
  subgraph T[Transformation layer: src/transform.py]
    STG[(staging.*<br/>flattened, typed)]
    CL[(clean.*<br/>UTC, units, dedupe, rules)]
    REJ[(clean.rejected_records<br/>clean.missing_periods)]
  end
  subgraph G[Storage / analytics layer: PostgreSQL]
    GOLD[(gold.station_hourly · station_daily<br/>city_daily · pollutant_contribution)]
  end
  subgraph A[Presentation layer]
    ST[Streamlit dashboard]
  end
  subgraph M[MLOps layer: Part 2]
    FE[lag + rolling features] --> ML[MLflow tracking + registry] --> API[FastAPI in Docker]
  end
  OAQ --> EX
  OM --> EX
  EX --> RAW
  EX --> LOG
  RAW --> STG --> CL --> GOLD --> ST
  CL --> REJ
  GOLD -.-> FE
  API -.-> ST
```

**Runtime:** `docker compose up` starts three containers: Postgres 16 (warehouse database `aqi` plus Airflow's metadata database `airflow`), Airflow 3.1 in standalone mode, and Streamlit.

**Increments:** the first run backfills 365 days. Each later run starts at the last successful `window_to` in `meta.ingest_log` minus 2 days, to catch late-arriving data. Overlapping rows are removed as duplicates in the clean layer (the latest run wins).

**Rebuilds:** `clean` and `gold` are rebuilt in full from `staging` on every run, which takes seconds at this data size. Any run can therefore be repeated with the same result, and nothing in the analytical layer is edited by hand.
