"""The pipeline steps, callable from Airflow (dags/aqi_daily.py) or from the command line:

    python -m src.pipeline all              # every step in order
    python -m src.pipeline <step> [run_id]  # one step: init_db discover_stations extract_openaq extract_weather
                                            #           load_staging clean_validate build_gold
"""
import json
import sys
from datetime import datetime, timezone

from src import config, db, extract, transform


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _stations() -> list[dict]:
    return json.loads(config.STATIONS_FILE.read_text())


def init_db(run_id=None):
    db.init_schema()
    return "schema ready"


def discover_stations(run_id):
    return f"{len(extract.discover_stations(run_id))} stations"


def extract_openaq(run_id):
    return extract.extract_openaq(run_id, _stations())


def extract_weather(run_id):
    return extract.extract_weather(run_id, _stations())


def load_staging(run_id):
    return transform.load_staging(run_id, _stations())


def clean_validate(run_id=None):
    return transform.clean_validate()


def build_gold(run_id=None):
    return transform.build_gold()


STEPS = [init_db, discover_stations, extract_openaq, extract_weather, load_staging, clean_validate, build_gold]

if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "all"
    run_id = sys.argv[2] if len(sys.argv) > 2 else new_run_id()
    steps = STEPS if name == "all" else [s for s in STEPS if s.__name__ == name]
    if not steps:
        sys.exit(f"unknown step {name!r}; choose from: all {' '.join(s.__name__ for s in STEPS)}")
    for step in steps:
        print(f"[{run_id}] {step.__name__}: {step(run_id)}", flush=True)
