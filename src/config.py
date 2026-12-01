"""All settings in one place. Secrets come from environment variables (.env), never from code."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_dotenv(path: Path) -> None:
    """Tiny .env reader for running outside Docker (compose already injects these)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


_load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
RAW_DIR = DATA_DIR / "raw"
STATIONS_FILE = DATA_DIR / "reference" / "stations.json"
SCHEMA_FILE = ROOT / "sql" / "schema.sql"

OPENAQ_API_KEY = os.getenv("OPENAQ_API_KEY", "")
OPENAQ_BASE = "https://api.openaq.org/v3"
# Open-Meteo "historical forecast" covers 2022 -> today with no delay, so one endpoint serves backfill and daily runs.
OPENMETEO_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"

# Cities to monitor: name -> (latitude, longitude) of the city centre. Stations are searched within 25 km.
CITIES = {
    "Delhi": (28.6139, 77.2090),
    "Mumbai": (19.0760, 72.8777),
    "Bengaluru": (12.9716, 77.5946),
    "Kolkata": (22.5726, 88.3639),
    "Chennai": (13.0827, 80.2707),
}
STATIONS_PER_CITY = 2
POLLUTANTS = ["pm25", "pm10", "no2", "so2", "co", "o3", "nh3"]

BACKFILL_DAYS = int(os.getenv("BACKFILL_DAYS", "365"))  # first run
OVERLAP_DAYS = 2                                         # later runs re-fetch 2 days to catch late data
REQUEST_PAUSE_S = 1.1                                    # OpenAQ free tier: 60 requests / minute

# Open-Meteo hourly variable -> our column name
WEATHER_VARS = {
    "temperature_2m": "temperature_c",
    "relative_humidity_2m": "humidity_pct",
    "precipitation": "precipitation_mm",
    "wind_speed_10m": "wind_speed_kmh",
    "wind_direction_10m": "wind_dir_deg",
    "surface_pressure": "pressure_hpa",
}


def pg_params() -> dict:
    return dict(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        dbname=os.getenv("POSTGRES_DB", "aqi"),
        user=os.getenv("POSTGRES_USER", "aqi"),
        password=os.getenv("POSTGRES_PASSWORD", ""),
    )
