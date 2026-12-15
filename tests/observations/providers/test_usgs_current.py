"""Tests for USGS 10-minute current collector, health events, and #144 read-only handler (#150)."""

from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timezone

from deploy.railway.observations.job_runner import _EXTENSION_HANDLERS, run_job
from observations.api.app import ObservationAPI
from observations.providers.usgs.current import (
    collect_usgs_current,
    register_usgs_api_station,
    register_usgs_current_job,
)
from observations.providers.usgs.history import backfill_usgs_history
from observations.storage.memory_store import MemoryObservationArchiveStore
from products.water.usgs import USGS_SERIES_ID, USGS_SITE_ID


def _make_feature(
    obs_iso: str,
    val: float,
    *,
    approval: str = "Provisional",
    unit: str = "ft",
    last_modified: str | None = None,
) -> dict:
    return {
        "type": "Feature",
        "properties": {
            "monitoring_location_id": USGS_SITE_ID,
            "time_series_id": USGS_SERIES_ID,
            "parameter_code": "00065",
            "statistic_id": "00011",
            "unit_of_measure": unit,
            "time": obs_iso,
            "value": str(val),
            "approval_status": approval,
            "qualifier": None,
            "last_modified": last_modified or obs_iso,
        },
        "geometry": {"type": "Point", "coordinates": [-70.1822, 42.0497]},
    }


def _page(features: list[dict]) -> bytes:
    return json.dumps({"type": "FeatureCollection", "features": features, "links": []}).encode("utf-8")


class UsgsCurrentCollectorTests(unittest.TestCase):
    def test_fresh_zero_negative_overlap_non_regression_and_zero_upstream_api_reads(self) -> None:
        store = MemoryObservationArchiveStore(mode="live")
        fetch_calls = 0

        def fetcher1(_u: str, _t: int) -> tuple[int, dict[str, str], bytes]:
            nonlocal fetch_calls
            fetch_calls += 1
            return (
                200,
                {},
                _page(
                    [
                        _make_feature("2026-12-15T05:54:00Z", -0.15),
                        _make_feature("2026-12-15T06:00:00Z", 0.0),
                    ]
                ),
            )

        r1 = collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 6, 5, tzinfo=timezone.utc),
            fetcher=fetcher1,
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["status"], "fresh")
        self.assertEqual(r1["inserted"], 2)
        self.assertEqual(r1["latest"]["observation"]["values"]["gage_height_ft_navd88"], 0.0)
        self.assertEqual(r1["latest"]["observation"]["expires_at"], "2026-12-15T06:20:00Z")

        # Overlapping run with concurrent archive backfill cannot duplicate or move latest backward
        backfill_usgs_history(
            store,
            start_utc="2026-12-15T05:00:00Z",
            end_utc="2026-12-15T06:00:00Z",
            window_days=1,
            fetcher=lambda _u, _t: (200, {}, _page([_make_feature("2026-12-15T05:54:00Z", -9.99, approval="Approved")])),
        )
        r2 = collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 6, 6, tzinfo=timezone.utc),
            fetcher=lambda _u, _t: (
                200,
                {},
                _page(
                    [
                        _make_feature("2026-12-15T05:54:00Z", -0.15),  # older overlap point unchanged
                        _make_feature("2026-12-15T06:00:00Z", 0.0),  # duplicate unchanged
                    ]
                ),
            ),
        )
        self.assertEqual(r2["inserted"], 0)
        self.assertEqual(r2["unchanged"], 2)
        self.assertEqual(r2["latest"]["observation"]["observed_at"], "2026-12-15T06:00:00Z")
        self.assertEqual(r2["latest"]["observation"]["values"]["gage_height_ft_navd88"], 0.0)

        # Repeated #144 API reads make ZERO additional upstream HTTP calls
        calls_before_api = fetch_calls
        api = ObservationAPI(store=store)
        register_usgs_api_station(api, store, edition="2026-12-15.1", status="approved", access="public")
        for read_min in (7, 10, 15):
            status, _headers, body = api.handle_request(
                "GET",
                "/v1/environment/stations/usgs-macmillan/latest",
                now=datetime(2026, 12, 15, 6, read_min, tzinfo=timezone.utc),
            )
            self.assertEqual(status, 200)
            payload = json.loads(body)
            self.assertEqual(payload["status"], "fresh")
            self.assertEqual(payload["sensors"]["gage_height"]["vertical_reference"]["datum"], "NAVD88")
        # Read at 06:21 (past 06:20 expiry) re-evaluates to stale without calling USGS
        st_stale, _, body_stale = api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/latest",
            now=datetime(2026, 12, 15, 6, 21, tzinfo=timezone.utc),
        )
        self.assertEqual(st_stale, 200)
        self.assertEqual(json.loads(body_stale)["status"], "stale")
        self.assertEqual(fetch_calls, calls_before_api)

    def test_stale_http200_wrong_units_empty_429_retry_and_catchup(self) -> None:
        store = MemoryObservationArchiveStore(mode="live")

        # 1. HTTP 200 reading older than 20 minutes -> stale health event persisted
        stale_res = collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc),
            fetcher=lambda _u, _t: (200, {}, _page([_make_feature("2026-12-15T06:00:00Z", 1.25)])),
        )
        self.assertTrue(stale_res["ok"])
        self.assertEqual(stale_res["status"], "stale")
        self.assertEqual(stale_res["health_event"]["status"], "stale")
        self.assertGreater(stale_res["health_event"]["age_seconds"], 1200)

        # 2. Empty upstream response -> retains last good timestamp visible on failure
        empty_res = collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 6, 40, tzinfo=timezone.utc),
            fetcher=lambda _u, _t: (200, {}, _page([])),
        )
        self.assertFalse(empty_res["ok"])
        self.assertEqual(empty_res["status"], "missing_data")
        self.assertTrue(empty_res["health_event"]["retained_last_good"])
        self.assertEqual(empty_res["health_event"]["source_time"], "2026-12-15T06:00:00Z")

        # 3. Wrong units ('m') rejected and records provider_failure health event while keeping prior reading
        bad_res = collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 6, 45, tzinfo=timezone.utc),
            fetcher=lambda _u, _t: (200, {}, _page([_make_feature("2026-12-15T06:42:00Z", 0.5, unit="m")])),
        )
        self.assertFalse(bad_res["ok"])
        self.assertEqual(bad_res["status"], "provider_failure")
        self.assertIn("unit_of_measure", bad_res["error"])
        self.assertEqual(
            store.latest_health_events(station="usgs-macmillan")["water.observed-usgs-macmillan"]["status"],
            "provider_failure",
        )
        from observations.providers.usgs.current import validate_current_usgs_rows

        with self.assertRaises(ValueError):
            validate_current_usgs_rows(
                [{"station": "usgs-macmillan", "source": "usgs", "units": {"gage_height_ft_navd88": "m"}}]
            )

        # 4. Skipped schedule catch-up (e.g. next run at 10:10 -> start reaches back to last_observed - 60m) + 429 retry recovery
        seen_urls: list[str] = []
        attempts = 0
        sleeps: list[float] = []

        def retry_then_ok(url: str, _t: int) -> tuple[int, dict[str, str], bytes]:
            nonlocal attempts
            seen_urls.append(url)
            attempts += 1
            if attempts == 1:
                return 429, {"Retry-After": "0.01"}, b"rate limited"
            return (
                200,
                {},
                _page([_make_feature("2026-12-15T10:06:00Z", 2.34, approval="Provisional")]),
            )

        rec_res = collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 10, 10, tzinfo=timezone.utc),
            backoff_seconds=(0.01,),
            sleep_fn=lambda sec: sleeps.append(sec),
            fetcher=retry_then_ok,
        )
        self.assertTrue(rec_res["ok"])
        self.assertEqual(rec_res["status"], "fresh")
        self.assertGreaterEqual(len(sleeps), 1)
        # Verify catch-up reached back before 06:00:00Z (checkpoint 06:00 - 60m = 05:00:00Z)
        self.assertIn("2026-12-15T05%3A00%3A00Z", seen_urls[0])

    def test_railway_job_runner_registration_fixture_and_postgres_if_set(self) -> None:
        from deploy.railway.observations.job_runner import register_job_handler

        register_usgs_current_job(register_job_handler)
        try:
            res = run_job("usgs-current", mode="fixture")
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["exit_code"], 0)
        finally:
            _EXTENSION_HANDLERS.pop("usgs-current", None)

        dsn = os.environ.get("OBS_TEST_DSN")
        if dsn:
            from observations.storage.migrator import apply_migrations
            from observations.storage.pg_store import PostgresObservationStore

            apply_migrations(dsn)
            pg = PostgresObservationStore(dsn, mode="live")
            with pg._connect() as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute("DELETE FROM obs_revisions WHERE kind = 'current'")
                        cur.execute("DELETE FROM obs_checkpoints WHERE job_key = 'test-pg-usgs-current'")
            out = collect_usgs_current(
                pg,
                now=datetime(2026, 12, 15, 6, 10, tzinfo=timezone.utc),
                fetcher=lambda _u, _t: (200, {}, _page([_make_feature("2026-12-15T06:06:00Z", 3.11)])),
                job_key="test-pg-usgs-current",
            )
            self.assertTrue(out["ok"])
            self.assertEqual(out["status"], "fresh")


if __name__ == "__main__":
    unittest.main()
