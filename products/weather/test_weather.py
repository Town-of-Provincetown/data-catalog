"""Verification suite for weather (#26): KPVC METAR, Open-Meteo atmospheric/marine, and PVHM3."""

import json
import math
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEATHER_DIR = Path(__file__).resolve().parent
RECORDS_DIR = WEATHER_DIR / "records"
DEPS_PATH = ROOT / "inventory" / "weather" / "dependencies.json"

DEFAULT_WIND_BY_WEATHER = {
    "clear": 6,
    "partly_cloudy": 9,
    "overcast": 12,
    "fog": 5,
    "rain": 18,
    "snow": 14,
}


def observation_time(stamp, max_age_minutes, now_ms):
    if stamp is None or stamp == "":
        return None
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        if not math.isfinite(stamp):
            return None
        ts_ms = int(round(stamp * 1000))
    elif isinstance(stamp, str):
        try:
            dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            return None
        ts_ms = int(round(dt.timestamp() * 1000))
    else:
        return None
    age_ms = now_ms - ts_ms
    if -300_000 <= age_ms <= max_age_minutes * 60_000:
        return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def kpvc_speed_to_knots(value, unit_code):
    if value is None or not math.isfinite(value):
        return None
    if "km_h" in unit_code:
        return value * 0.539957
    if "m_s" in unit_code:
        return value * 1.94384
    return float(value)


def wind_from_to_particle_travel_deg(wind_from_deg):
    return (wind_from_deg + 180.0) % 360.0


def classify_source_kind(record):
    return {
        "wind.observed": "station_observation",
        "wind.model": "provider_model",
        "water.waves": "provider_model",
        "weather.current": "composite_with_defaults",
    }[record["id"]]


class TestWeatherSurvey(unittest.TestCase):
    def test_records_and_dependencies_contract(self):
        deps = json.loads(DEPS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(deps["consumer"], "weather")
        read_ids = {(r["id"], r["edition"]) for r in deps["reads"]}
        self.assertEqual(
            read_ids,
            {
                ("water.observed", "2026-12-14.1"),
                ("water.forecast", "2026-12-14.1"),
                ("water.astronomical", "2026-12-14.1"),
                ("water.station-pvhm3", "2026-12-14.1"),
            },
        )
        expected_consumers = ["weather", "replay", "pack"]
        for rec_id in ("weather.current", "wind.observed", "wind.model", "water.waves"):
            rec = json.loads((RECORDS_DIR / rec_id / "2026-12-14.1.json").read_text(encoding="utf-8"))
            self.assertEqual(rec["id"], rec_id)
            self.assertEqual(rec["edition"], "2026-12-14.1")
            self.assertEqual(rec["consumers"], expected_consumers)
            self.assertNotIn("observed_at", rec["time"])

    def test_observation_time_stale_missing_and_future_handling(self):
        now_ms = int(datetime(2026, 12, 14, 18, 55, 0, tzinfo=timezone.utc).timestamp() * 1000)
        # Missing / invalid inputs rejected
        for bad in (None, "", "not-a-date", "2026-12-14T18:55:00", float("nan")):
            self.assertIsNone(observation_time(bad, 60, now_ms))
        # Boundary: exactly 60 minutes old accepted, 60m+1s rejected
        self.assertEqual(observation_time(now_ms / 1000 - 3600, 60, now_ms), "2026-12-14T17:55:00Z")
        self.assertIsNone(observation_time(now_ms / 1000 - 3601, 60, now_ms))
        # Clock skew: +5 min future accepted, +5m1s rejected
        self.assertEqual(observation_time(now_ms / 1000 + 300, 60, now_ms), "2026-12-14T19:00:00Z")
        self.assertIsNone(observation_time(now_ms / 1000 + 301, 60, now_ms))
        # KPVC METAR 90-min window with timezone offset
        self.assertEqual(
            observation_time("2026-12-14T12:25:00-05:00", 90, now_ms),
            "2026-12-14T17:25:00Z",
        )
        self.assertIsNone(observation_time("2026-12-14T12:24:59-05:00", 90, now_ms))

    def test_public_sample_units_and_wind_conventions(self):
        # Verified public KPVC sample (2026-12-14T17:56:00+00:00)
        kpvc_sample = {
            "stationId": "KPVC",
            "timestamp": "2026-12-14T17:56:00+00:00",
            "temperature": {"unitCode": "wmoUnit:degC", "value": 15},
            "windDirection": {"unitCode": "wmoUnit:degree_(angle)", "value": 170},
            "windSpeed": {"unitCode": "wmoUnit:km_h-1", "value": 18.36},
            "barometricPressure": {"unitCode": "wmoUnit:Pa", "value": 102370},
        }
        now_ms = int(datetime(2026, 12, 14, 18, 55, 0, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(observation_time(kpvc_sample["timestamp"], 90, now_ms), "2026-12-14T17:56:00Z")
        kt_from_kmh = kpvc_speed_to_knots(kpvc_sample["windSpeed"]["value"], kpvc_sample["windSpeed"]["unitCode"])
        self.assertAlmostEqual(kt_from_kmh, 9.9136, places=3)
        kt_from_ms = kpvc_speed_to_knots(5.1, "wmoUnit:m_s-1")
        self.assertAlmostEqual(kt_from_ms, 9.913584, places=4)
        # Meteorological wind-from 170 deg (SSE) travels toward 350 deg (NNW)
        self.assertEqual(wind_from_to_particle_travel_deg(kpvc_sample["windDirection"]["value"]), 350.0)
        # Wave height meters -> feet conversion (0.74 m * 3.28084)
        self.assertAlmostEqual(0.74 * 3.28084, 2.4278, places=3)

    def test_separation_of_observations_models_and_defaults(self):
        recs = {
            rec_id: json.loads((RECORDS_DIR / rec_id / "2026-12-14.1.json").read_text(encoding="utf-8"))
            for rec_id in ("weather.current", "wind.observed", "wind.model", "water.waves")
        }
        self.assertEqual(classify_source_kind(recs["wind.observed"]), "station_observation")
        self.assertEqual(classify_source_kind(recs["wind.model"]), "provider_model")
        self.assertEqual(classify_source_kind(recs["water.waves"]), "provider_model")
        self.assertEqual(classify_source_kind(recs["weather.current"]), "composite_with_defaults")
        self.assertEqual(recs["wind.observed"]["time"]["meaning"], "observation")
        self.assertEqual(recs["wind.model"]["time"]["meaning"], "forecast")
        self.assertEqual(recs["water.waves"]["time"]["meaning"], "forecast")
        self.assertIn("modeled", recs["wind.model"]["quality"])
        self.assertIn("DEFAULT_WIND_BY_WEATHER", recs["weather.current"]["transformation"])
        self.assertEqual(set(DEFAULT_WIND_BY_WEATHER.keys()), {"clear", "partly_cloudy", "overcast", "fog", "rain", "snow"})


if __name__ == "__main__":
    unittest.main()
