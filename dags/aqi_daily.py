"""Daily AQI pipeline: OpenAQ + Open-Meteo -> raw JSON -> staging -> clean -> gold (PostgreSQL).

The first run backfills BACKFILL_DAYS (365); every later run fetches from the last loaded day minus 2 days.
Each task calls one function in src/pipeline.py, so the same steps can be run by hand without Airflow.
"""
from datetime import timedelta

import pendulum
from airflow.sdk import dag, task

from src import pipeline


@dag(
    dag_id="aqi_daily",
    schedule="@daily",
    start_date=pendulum.datetime(2026, 12, 1, tz="UTC"),
    catchup=False,                 # the pipeline does its own backfill, so Airflow need not replay past days
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
    tags=["aqi", "etl"],
)
def aqi_daily():
    @task
    def init_db() -> str:
        pipeline.init_db()
        return pipeline.new_run_id()      # one run_id names this run's raw folders and log rows

    @task
    def discover_stations(pipeline_run: str):
        return pipeline.discover_stations(pipeline_run)

    @task
    def extract_openaq(pipeline_run: str):
        return pipeline.extract_openaq(pipeline_run)

    @task
    def extract_weather(pipeline_run: str):
        return pipeline.extract_weather(pipeline_run)

    @task
    def load_staging(pipeline_run: str):
        return pipeline.load_staging(pipeline_run)

    @task
    def clean_validate():
        return pipeline.clean_validate()

    @task
    def build_gold():
        return pipeline.build_gold()

    # (named pipeline_run because Airflow reserves "run_id" for its own context)
    pipeline_run = init_db()
    stations = discover_stations(pipeline_run)
    staged = load_staging(pipeline_run)
    stations >> [extract_openaq(pipeline_run), extract_weather(pipeline_run)] >> staged
    staged >> clean_validate() >> build_gold()


aqi_daily()
