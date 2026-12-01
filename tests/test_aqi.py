"""Checks the AQI maths against the CPCB table and the worked examples printed on the Arthapedia page."""
import math

from src.aqi import BREAKPOINTS, INDEX, category, overall, sub_index


def test_worked_examples_from_source():
    assert round(sub_index("pm25", 45)) == 75      # 30 + (45-30)*50/30
    assert round(sub_index("pm25", 150)) == 323    # 300 + (150-120)*100/130


def test_every_bracket_boundary_maps_to_its_index():
    for pollutant, bp in BREAKPOINTS.items():
        for conc, idx in zip(bp, INDEX):
            assert math.isclose(sub_index(pollutant, conc), idx), (pollutant, conc)


def test_severe_is_capped_at_500():
    assert sub_index("pm25", 5000) == 500


def test_categories():
    assert category(50) == "Good" and category(51) == "Satisfactory" and category(401) == "Severe"


def test_overall_needs_three_pollutants_including_pm():
    assert math.isnan(overall({"pm25": 80, "no2": 40})[0])                 # only 2 pollutants
    assert math.isnan(overall({"no2": 40, "so2": 10, "o3": 30})[0])        # no PM
    assert overall({"pm25": 80, "no2": 40, "o3": 120}) == (120, "o3")
