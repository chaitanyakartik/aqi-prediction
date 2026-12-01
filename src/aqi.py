"""India National AQI (CPCB, 2014).

Breakpoints are the CPCB table as printed on the Indian Economic Service's Arthapedia page:
https://ies.gov.in/arthapedia/concept/national-air-quality-index
Sub-index = linear interpolation inside the bracket; AQI = max sub-index; needs >= 3 pollutants incl. PM2.5 or PM10.

Project choice (not CPCB): CPCB leaves the "Severe" bracket open-ended (e.g. PM2.5 250+). We extend it with the
slope of the "Very Poor" bracket and cap the AQI at 500.
"""
import numpy as np

INDEX = [0, 50, 100, 200, 300, 400]
# Concentration at the top of each bracket boundary (ug/m3; CO in mg/m3). 24h means; O3 and CO use 8h means.
BREAKPOINTS = {
    "pm10": [0, 50, 100, 250, 350, 430],
    "pm25": [0, 30, 60, 90, 120, 250],
    "no2": [0, 40, 80, 180, 280, 400],
    "o3": [0, 50, 100, 168, 208, 748],
    "co": [0, 1.0, 2.0, 10, 17, 34],
    "so2": [0, 40, 80, 380, 800, 1600],
    "nh3": [0, 200, 400, 800, 1200, 1800],
}
CATEGORIES = [(50, "Good"), (100, "Satisfactory"), (200, "Moderate"),
              (300, "Poor"), (400, "Very Poor"), (500, "Severe")]
MIN_HOURS = 16          # CPCB: minimum hours of data in the averaging day for a sub-index
MIN_POLLUTANTS = 3      # CPCB: minimum sub-indices for an overall AQI


def sub_index(pollutant: str, conc: float) -> float:
    """CPCB sub-index for one pollutant concentration; NaN if concentration is missing."""
    if conc is None or np.isnan(conc):
        return np.nan
    bp = BREAKPOINTS[pollutant]
    # Severe bracket: continue with the Very Poor slope until AQI 500 (project choice, see module docstring).
    top = bp[-1] + (bp[-1] - bp[-2])
    return float(np.interp(conc, bp + [top], INDEX + [500]))


def category(aqi: float) -> str | None:
    if aqi is None or np.isnan(aqi):
        return None
    for upper, name in CATEGORIES:
        if aqi <= upper:
            return name
    return "Severe"


def overall(sub_indices: dict) -> tuple[float, str | None]:
    """(AQI, dominant pollutant) from {pollutant: sub_index}; NaN AQI if CPCB's minimum-data rule is not met."""
    valid = {p: v for p, v in sub_indices.items() if v is not None and not np.isnan(v)}
    if len(valid) < MIN_POLLUTANTS or not ({"pm25", "pm10"} & valid.keys()):
        return np.nan, None
    dominant = max(valid, key=valid.get)
    return valid[dominant], dominant
