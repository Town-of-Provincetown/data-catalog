"""Forecast run storage, scoring and routes (#272). Set OBS_TEST_DSN to a disposable database for the storage tests."""

from __future__ import annotations

import json
import math
import os
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from observations.api import ObservationAPI
from observations.storage import apply_migrations
from observations.water_forecast import model, sources, worker
from observations.water_forecast.api import WaterForecastAPI
from observations.water_forecast.store import ForecastRunStore
from products.water.usgs import USGS_SERIES_ID

HOUR = timedelta(hours=1)
TIDE_HOURS = 12.4
FIRST_HIGH = datetime(2026, 1, 1, 6, tzinfo=timezone.utc)


def tide(at: datetime, surge: float = 0.0) -> float:
    return 5 + surge + 5 * math.cos(2 * math.pi * ((at - FIRST_HIGH) / HOUR) / TIDE_HOURS)


def high(n: int) -> datetime:
    return FIRST_HIGH + n * TIDE_HOURS * HOUR


def forecast(issued: datetime, surge: float = 0.0, hours: int = 72) -> list[model.Point]:
    start = issued.replace(minute=0)
    return [(start + i * HOUR, round(tide(start + i * HOUR, surge), 1)) for i in range(hours)]


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeAgencies:
    """Synthetic agency responses. The real surge is 1 ft above every forecast."""

    def __init__(self) -> None:
        self.issued: datetime | None = None
        self.archive: list[datetime] = []
        self.calls: list[str] = []
        self.gauge_down = False

    def get(self, url: str) -> bytes:
        host, query = urlparse(url).netloc, {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        self.calls.append(host)
        if host == "api.water.noaa.gov":
            data = [{"validTime": stamp(t), "primary": v} for t, v in forecast(self.issued)] + [{"validTime": stamp(self.issued), "primary": -999}]
            return json.dumps({"forecast": {"issuedTime": stamp(self.issued), "primaryName": "Tide Height", "primaryUnits": "ft", "data": data}}).encode()
        if host == "mesonet.agron.iastate.edu":
            lines = ["station,issued[UTC],primaryname,primaryunits,secondaryname,secondaryunits,forecast_valid[UTC],primary_value,secondary_value"]
            for issued in self.archive:
                if query["sts"] <= issued.strftime("%Y-%m-%dT%H:%MZ") < query["ets"]:
                    lines += [f"PVHM3,{issued:%Y-%m-%d %H:%M},Tide Height,ft,Flow,kcfs,{t:%Y-%m-%d %H:%M},{v}," for t, v in forecast(issued)]
            return "\n".join(lines).encode()
        if host == "api.tidesandcurrents.noaa.gov":
            rows = [{"t": f"{high(n):%Y-%m-%d %H:%M}", "v": "10.0", "type": "H"} for n in range(-20, 80)]
            return json.dumps({"predictions": rows + [{"t": "2026-01-01 00:00", "v": "0.0", "type": "L"}]}).encode()
        start, end = (datetime.fromisoformat(t.replace("Z", "+00:00")) for t in query["datetime"].split("/"))
        features = []
        while start <= end and not self.gauge_down:
            features.append({"properties": {
                "time": start.isoformat(), "value": str(tide(start, 1.0) - model.NAVD88_TO_MLLW_FT),
                "time_series_id": USGS_SERIES_ID, "approval_status": "Provisional",
            }})
            start += timedelta(minutes=6)
        return json.dumps({"features": features}).encode()


class ModelTests(unittest.TestCase):
    def test_forecast_high_finds_the_peak_between_hours(self) -> None:
        at = FIRST_HIGH + timedelta(minutes=30)
        points = [(FIRST_HIGH + i * HOUR, 5 + 5 * math.cos(2 * math.pi * (i - 0.5) / TIDE_HOURS)) for i in range(-6, 7)]
        self.assertAlmostEqual(model.forecast_high(points, at), 10.0, delta=0.02)
        self.assertLess(max(v for _, v in points), 9.9)

    def test_forecast_high_needs_the_hours_on_both_sides(self) -> None:
        points = forecast(FIRST_HIGH - 10 * HOUR)
        self.assertIsNotNone(model.forecast_high(points, FIRST_HIGH))
        self.assertIsNone(model.forecast_high([p for p in points if p[0] <= FIRST_HIGH], FIRST_HIGH))
        self.assertIsNone(model.forecast_high([p for p in points if p[0] >= FIRST_HIGH], FIRST_HIGH))

    def test_observed_high_converts_to_mllw_and_refuses_a_gap(self) -> None:
        readings = [(FIRST_HIGH + timedelta(minutes=6 * i), tide(FIRST_HIGH + timedelta(minutes=6 * i)) - 5.462) for i in range(-30, 31)]
        peak = model.observed_high(readings, FIRST_HIGH)
        self.assertEqual(peak.at, FIRST_HIGH)
        self.assertAlmostEqual(peak.ft, 10.0)
        gap = [r for r in readings if not timedelta(0) < r[0] - FIRST_HIGH < timedelta(minutes=40)]
        self.assertIsNone(model.observed_high(gap, FIRST_HIGH))
        self.assertIsNone(model.observed_high([r for r in readings if r[0] < FIRST_HIGH + HOUR], FIRST_HIGH))

    def test_recent_miss_uses_only_what_was_known_at_issue_time(self) -> None:
        misses = [model.Miss(high(n), high(n) - 8 * HOUR, float(n)) for n in range(6)]
        self.assertEqual(model.recent_miss(misses, high(4) + 2 * HOUR), (1 + 2 + 3 + 4) / 4)
        self.assertEqual(model.recent_miss(misses, high(4) + HOUR), (0 + 1 + 2 + 3) / 4)
        self.assertIsNone(model.recent_miss(misses, high(1) + 3 * HOUR))
        self.assertIsNone(model.recent_miss(misses, high(5) + timedelta(days=15)))

    def test_recent_miss_counts_each_high_once_through_its_newest_run(self) -> None:
        misses = [model.Miss(high(n), high(n) - lead * HOUR, ft) for n in range(4) for lead, ft in ((20, 9.0), (8, 1.0), (30, 5.0))]
        self.assertEqual(model.recent_miss(misses, high(3) + 3 * HOUR), 1.0)

    def test_tuned_removes_less_of_the_miss_further_ahead(self) -> None:
        at = lambda h: model.tuned(10.0, FIRST_HIGH + h * HOUR, FIRST_HIGH, -1.0)  # noqa: E731
        for hours, expected in ((1, 10.6), (12, 10.6), (24, 10.5), (36, 10.4), (48, 10.35), (60, 10.3), (72, 10.3)):
            self.assertAlmostEqual(at(hours), expected)
        self.assertIsNone(model.tuned(10.0, FIRST_HIGH, FIRST_HIGH, None))


class SourceTests(unittest.TestCase):
    def test_a_provider_error_is_never_read_as_an_empty_result(self) -> None:
        saved, sources.PAGE_ATTEMPTS = sources.PAGE_ATTEMPTS, 1
        self.addCleanup(setattr, sources, "PAGE_ATTEMPTS", saved)
        start, end = FIRST_HIGH, FIRST_HIGH + HOUR
        with self.assertRaises(ValueError):
            sources.predicted_highs(start, end, lambda url: b'{"error": {"message": "try later"}}')
        with self.assertRaises(ValueError):
            sources.gauge_readings(start, end, lambda url: b"<html>504</html>")
        with self.assertRaises(ValueError):
            sources.archived_runs(start, end, lambda url: b"Service unavailable")

    def test_faulty_levels_are_dropped(self) -> None:
        for raw in ("-999", "60.98", "", None, "nan"):
            self.assertIsNone(sources._level(raw))
        self.assertEqual(sources._level("12.98"), 12.98)


@unittest.skipUnless(os.environ.get("OBS_TEST_DSN"), "OBS_TEST_DSN not configured")
class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        import psycopg

        dsn = os.environ["OBS_TEST_DSN"]
        apply_migrations(dsn)
        with psycopg.connect(dsn) as conn:
            conn.execute("TRUNCATE water_forecast_scores, water_forecast_highs, water_forecast_runs")
        self.store, self.agencies = ForecastRunStore(dsn), FakeAgencies()

    def _follow(self, highs: int) -> datetime:
        """Publish one run 8 hours before each high tide, and run the worker every hour."""
        now = high(0) - 9 * HOUR
        while now < high(highs) + 3 * HOUR:
            n = math.floor(((now - FIRST_HIGH) / HOUR + 8) / TIDE_HOURS)
            self.agencies.issued = (high(n) - 8 * HOUR).replace(minute=5, second=0)
            worker.current(self.store, now, self.agencies.get)
            now += HOUR
        return now

    def test_the_worker_stores_each_run_once_and_tunes_new_runs(self) -> None:
        end = self._follow(6)
        runs = self.store.runs(high(0) - 9 * HOUR, end)
        self.assertEqual(len(runs), len({r.issued_at for r in runs}))
        self.assertGreaterEqual(len(runs), 7)
        self.assertTrue(all(len(r.points) == 72 for r in runs))
        last = runs[-1]
        self.assertAlmostEqual(last.recent_miss_ft, -1.0, delta=0.06)
        self.assertTrue(last.recent_miss_live)
        self.assertIsNone(runs[0].recent_miss_ft)

    def test_quiet_polls_leave_the_gauge_and_tide_services_alone(self) -> None:
        now = self._follow(4)
        self.agencies.calls.clear()
        worker.current(self.store, now, self.agencies.get)
        self.assertEqual(self.agencies.calls, ["api.water.noaa.gov"])

    def test_catch_up_fills_a_missed_run_without_changing_live_ones(self) -> None:
        end = self._follow(5)
        before = {r.issued_at: r for r in self.store.runs(high(0) - 9 * HOUR, end)}
        missed = (high(4) - 3 * HOUR).replace(minute=20, second=0)
        self.agencies.archive = sorted([*before, missed])
        first = worker.catch_up(self.store, end - timedelta(days=10), end, self.agencies.get)
        again = worker.catch_up(self.store, end - timedelta(days=10), end, self.agencies.get)
        self.assertEqual((first["runs_added"], again["runs_added"]), (1, 0))
        after = {r.issued_at: r for r in self.store.runs(high(0) - 9 * HOUR, end)}
        self.assertEqual({k: v for k, v in after.items() if k != missed}, before)
        self.assertEqual(after[missed].source, "iem")
        self.assertFalse(after[missed].recent_miss_live)

    def test_a_gauge_outage_leaves_the_high_unscored_until_readings_return(self) -> None:
        self.agencies.gauge_down = True
        end = self._follow(3)
        highs = self.store.highs(high(0) - HOUR, end)
        self.assertTrue(highs and all(h["observed_ft"] is None for h in highs))
        self.agencies.gauge_down = False
        worker.current(self.store, end, self.agencies.get)
        self.assertTrue(all(abs(h["observed_ft"] - 11) < 0.05 for h in self.store.highs(high(0) - HOUR, end)))
        self.agencies.gauge_down = True
        worker.score(self.store, high(0) - HOUR, end, self.agencies.get)
        self.assertTrue(all(h["observed_ft"] is not None for h in self.store.highs(high(0) - HOUR, end)))

    def test_routes_report_runs_misses_and_accuracy(self) -> None:
        end = self._follow(6)
        api = ObservationAPI(water_forecast=WaterForecastAPI(self.store))

        def call(route: str, query: str = "") -> tuple[int, dict]:
            status, headers, body = api.handle_request("GET", f"/v1/environment/water-forecast/{route}", query_string=query)
            self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
            return status, json.loads(body)

        window = f"start={stamp(high(5) - HOUR)}&end={stamp(high(5) + HOUR)}"
        status, highs = call("highs", window)
        self.assertEqual(status, 200)
        (only,) = highs["highs"]
        newest = only["runs"][-1]
        self.assertAlmostEqual(only["observed_ft"], 11.0, delta=0.02)
        self.assertAlmostEqual(newest["miss_ft"], -1.0, delta=0.06)
        self.assertAlmostEqual(newest["tuned_miss_ft"], -0.4, delta=0.06)

        _, runs = call("runs", window)
        self.assertEqual({r["issued_at"] for r in only["runs"]}, {r["issued_at"] for r in runs["runs"]})
        self.assertEqual(runs["point_fields"], ["valid_at", "forecast_ft", "tuned_ft"])

        _, accuracy = call("accuracy")
        day_one = next(g for g in accuracy["groups"] if g["scope"] == "all" and g["hours_from"] == 1)
        self.assertGreater(day_one["forecast_mean_miss_ft"], day_one["tuned_mean_miss_ft"])
        self.assertEqual(accuracy["stored"]["runs"], len(self.store.runs(high(0) - timedelta(days=2), end)))
        self.assertTrue(accuracy["biggest_highs"])

        for query in ("", "start=2026-01-01&end=2026-01-02", f"start={stamp(end)}&end={stamp(end - HOUR)}", "start=2026-01-01T00:00:00Z&end=2026-03-01T00:00:00Z"):
            self.assertEqual(call("runs", query)[0], 400, query)
        self.assertEqual(call("nothing")[0], 404)

    def test_routes_are_closed_when_the_source_is_off(self) -> None:
        status, _, _ = ObservationAPI().handle_request("GET", "/v1/environment/water-forecast/accuracy")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
