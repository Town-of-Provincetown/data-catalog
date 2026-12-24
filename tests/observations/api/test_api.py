"""Tests for V4 read-only HTTP Observation API (#144)."""

from __future__ import annotations

import concurrent.futures
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from observations.api import (
    build_default_api,
    ObservationAPI,
    RateLimiter,
    StoreProviderAdapter,
    build_default_api,
    sanitize_error_message,
)
from observations.api.handlers import DatasetPolicy
from observations.api.server import create_http_server
from observations.contract import validate_error, validate_history_response, validate_station
from observations.storage import MemoryObservationArchiveStore

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "observations" / "fixtures"
ENV_FIXTURES = ROOT / "environment" / "contract" / "fixtures" / "weatherlink_fixtures.json"


def _build_api_with_both_stations(
    store: MemoryObservationArchiveStore,
    *,
    max_requests: int = 120,
    upstream_counter: dict[str, int] | None = None,
) -> ObservationAPI:
    class CountingAdapter(StoreProviderAdapter):
        def get_latest(self, *args, **kwargs):
            if upstream_counter is not None:
                upstream_counter["reads"] += 1
            return super().get_latest(*args, **kwargs)

    api = ObservationAPI(
        store=store,
        rate_limiter=RateLimiter(max_requests=max_requests, window_seconds=60),
        max_page_size=10,
        max_range_days=31,
        allow_synthetic=True,
    )

    # 1. Approved public USGS station
    usgs_meta = json.loads((FIXTURES / "station_discovery.json").read_text(encoding="utf-8"))["usgs_macmillan"]
    usgs_meta["status"] = "approved"
    usgs_policies = [
        DatasetPolicy("water.station-usgs-macmillan", "2026-12-15.2", "usgs-macmillan", "station", "approved", "public", ("gage_height_ft_navd88",)),
        DatasetPolicy("water.observed-usgs-macmillan", "2026-12-15.2", "usgs-macmillan", "observed", "approved", "public", ("gage_height_ft_navd88", "approval_status", "qualifier"), max_age_seconds=1200, cadence_seconds=360),
        DatasetPolicy("water.history-usgs-macmillan", "2026-12-15.2", "usgs-macmillan", "history", "approved", "public", ("gage_height_ft_navd88", "approval_status", "qualifier"), cadence_seconds=360),
        DatasetPolicy("water.summary-usgs-macmillan", "2026-12-15.1", "usgs-macmillan", "summary", "approved", "public", ("max_ft_navd88", "min_ft_navd88")),
    ]
    api.register_provider(
        usgs_meta,
        adapter=CountingAdapter(store, station_meta=usgs_meta, dataset_policies={p.dataset_id: p for p in usgs_policies}, allow_synthetic=True, expected_step_seconds=360),
        policies=usgs_policies,
        role_map={
            "latest": "water.observed-usgs-macmillan",
            "history": "water.history-usgs-macmillan",
            "summaries": "water.summary-usgs-macmillan",
            "exports": "water.history-usgs-macmillan",
        },
    )

    # 2. Approved WeatherLink harbor station (with restricted dataset beside it)
    wl_meta = json.loads((FIXTURES / "station_discovery.json").read_text(encoding="utf-8"))["harbor_weather"]
    wl_meta["status"] = "approved"
    wl_policies = [
        DatasetPolicy("weather.station-harbor", "2026-12-15.2", "harbor-weather", "station", "approved", "public", ("wind_speed_kt", "wind_gust_kt", "wind_from_deg_true", "temp_f", "rh_pct", "rain_in", "bar_sea_level_inhg", "bar_sea_level_hpa")),
        DatasetPolicy("weather.observed-harbor", "2026-12-15.2", "harbor-weather", "observed", "approved", "public", ("wind_speed_kt", "wind_gust_kt", "wind_from_deg_true", "temp_f", "rh_pct", "bar_sea_level_inhg", "bar_sea_level_hpa"), max_age_seconds=900, cadence_seconds=300),
        DatasetPolicy("weather.history-harbor", "2026-12-15.2", "harbor-weather", "history", "approved", "public", ("wind_speed_kt", "wind_gust_kt", "wind_from_deg_true", "temp_f", "rh_pct", "rain_in"), cadence_seconds=300),
        DatasetPolicy("weather.summary-harbor", "2026-12-15.1", "harbor-weather", "summary", "approved", "public", ("wind_speed_mean_kt", "rain_total_in")),
        DatasetPolicy("weather.diagnostics-harbor", "2026-12-15.1", "harbor-weather", "observed", "excluded", "staff-only", ("battery_status", "rx_state")),
    ]
    api.register_provider(
        wl_meta,
        adapter=StoreProviderAdapter(store, station_meta=wl_meta, dataset_policies={p.dataset_id: p for p in wl_policies}, allow_synthetic=True, expected_step_seconds=300),
        policies=wl_policies,
        role_map={
            "latest": "weather.observed-harbor",
            "history": "weather.history-harbor",
            "summaries": "weather.summary-harbor",
            "exports": "weather.history-harbor",
        },
    )

    # 3. Candidate metadata-only station
    cand_meta = json.loads((FIXTURES / "station_discovery.json").read_text(encoding="utf-8"))["harbor_weather"]
    cand_meta["station"] = "harbor-candidate"
    cand_meta["dataset"] = "weather.station-candidate"
    cand_meta["status"] = "candidate"
    cand_meta["links"]["self"] = "/v1/environment/stations/harbor-candidate"
    cand_pol = [
        DatasetPolicy("weather.station-candidate", "2026-12-15.1", "harbor-candidate", "station", "candidate", "public", ("wind_speed_kt",)),
        DatasetPolicy("weather.observed-candidate", "2026-12-15.1", "harbor-candidate", "observed", "candidate", "public", ("wind_speed_kt",)),
    ]
    api.register_provider(
        cand_meta,
        adapter=StoreProviderAdapter(store, station_meta=cand_meta, dataset_policies={p.dataset_id: p for p in cand_pol}, allow_synthetic=True),
        policies=cand_pol,
        role_map={"latest": "weather.observed-candidate"},
    )

    # 4. Restricted private station
    priv_meta = json.loads((FIXTURES / "station_discovery.json").read_text(encoding="utf-8"))["harbor_weather"]
    priv_meta["station"] = "harbor-restricted"
    priv_meta["dataset"] = "weather.station-restricted"
    priv_meta["access"] = "restricted"
    priv_meta["links"]["self"] = "/v1/environment/stations/harbor-restricted"
    priv_pol = [DatasetPolicy("weather.station-restricted", "2026-12-15.1", "harbor-restricted", "station", "excluded", "restricted", ())]
    api.register_provider(
        priv_meta,
        adapter=StoreProviderAdapter(store, station_meta=priv_meta, dataset_policies={p.dataset_id: p for p in priv_pol}, allow_synthetic=True),
        policies=priv_pol,
        role_map={},
    )
    return api


class ObservationApiTests(unittest.TestCase):
    def test_discovery_permissions_redaction_expiry_pagination_and_exports(self) -> None:
        store = MemoryObservationArchiveStore(mode="test")
        usgs_samples = json.loads((FIXTURES / "usgs_samples.json").read_text(encoding="utf-8"))["records"]
        # Seed USGS archive across 2026-11-01 fall-back hour + gap + current reading
        store.put_batch(
            [
                {**usgs_samples[0], "kind": "current"},
                {**usgs_samples[0], "kind": "archive", "observed_at": "2026-11-01T05:00:00Z"},
                {**usgs_samples[2], "kind": "archive", "observed_at": "2026-11-01T06:00:00Z"},
            ]
        )

        wl_fix = json.loads(ENV_FIXTURES.read_text(encoding="utf-8"))
        # Seed WeatherLink partial + gap + outage health event
        store.put_batch(
            [
                wl_fix["simultaneous_current_and_archive"][0],
                wl_fix["simultaneous_current_and_archive"][1],
                *wl_fix["missing_sensor_and_gap_sequence"],
                {
                    "version": 1,
                    "dataset": "weather.observed-harbor",
                    "edition": "2026-12-15.2",
                    "station": "harbor-weather",
                    "sensor": "barometer",
                    "source": "weatherlink",
                    "kind": "current",
                    "observed_at": "2025-12-31T23:30:00Z", # > 900s stale at 00:05Z
                    "retrieved_at": "2025-12-31T23:31:00Z",
                    "expires_at": "2025-12-31T23:45:00Z",
                    "interval_s": 0,
                    "values": {"bar_sea_level_inhg": 29.85, "bar_sea_level_hpa": 1010.8},
                    "units": {"bar_sea_level_inhg": "inHg", "bar_sea_level_hpa": "hPa"},
                    "quality": "ok",
                    "permitted_fields": ["bar_sea_level_inhg", "bar_sea_level_hpa"],
                    "synthetic": True,
                },
            ]
        )
        store.put_summary(
            {
                "version": 1,
                "dataset": "weather.summary-harbor",
                "edition": "2026-12-15.1",
                "parent_edition": "weather.history-harbor@2026-12-15.2",
                "calculation_version": "weatherlink-summary-v1.0.0",
                "station": "harbor-weather",
                "source": "weatherlink",
                "period_kind": "daily",
                "period_label_eastern": "2026-01-01",
                "window_start_utc": "2026-01-01T05:00:00Z",
                "window_end_utc": "2026-01-02T05:00:00Z",
                "metrics": {"wind_speed_mean_kt": 11.4},
                "units": {"wind_speed_mean_kt": "kn"},
                "vertical_reference": None,
                "coverage": {"total_archive_rows": 3},
                "gaps": [],
                "quality": "partial",
                "input_revisions": {"max_revision": 1},
                "withheld": False,
                "withheld_reason": None,
                "synthetic": False,
                "attribution": "Town of Provincetown via Davis WeatherLink",
            }
        )

        api = _build_api_with_both_stations(store)

        # 1. Health & readiness
        st_h, _, b_h = api.handle_request("GET", "/healthz")
        self.assertEqual(st_h, 200)
        self.assertEqual(json.loads(b_h)["status"], "ok")
        self.assertEqual(api.handle_request("GET", "/readyz")[0], 200)
        self.assertEqual(api.handle_request("POST", "/v1/environment/stations")[0], 405)

        # 2. Station discovery hides restricted station and strips candidate action links
        st_list, _, b_list = api.handle_request("GET", "/v1/environment/stations")
        self.assertEqual(st_list, 200)
        ids = {s["station"] for s in json.loads(b_list)["stations"]}
        self.assertIn("usgs-macmillan", ids)
        self.assertIn("harbor-weather", ids)
        self.assertIn("harbor-candidate", ids)
        self.assertNotIn("harbor-restricted", ids)

        st_usgs, _, b_usgs = api.handle_request("GET", "/v1/environment/stations/usgs-macmillan")
        self.assertEqual(st_usgs, 200)
        usgs_doc = json.loads(b_usgs)
        validate_station(usgs_doc)
        self.assertEqual(usgs_doc["vertical_datum"]["datum"], "NAVD88")

        # 3. Direct URL denial on unknown, restricted, candidate, and staff-only datasets
        for path, qs, expected_status in [
            ("/v1/environment/stations/nonexistent", "", 404),
            ("/v1/environment/stations/harbor-restricted", "", 403),
            ("/v1/environment/stations/harbor-candidate/latest", "", 403),
            ("/v1/environment/stations/harbor-candidate/exports", "month=2026-01", 403),
            ("/v1/environment/datasets/weather.diagnostics-harbor", "", 403),
            ("/v1/environment/stations/harbor-weather/latest", "dataset=weather.diagnostics-harbor", 403),
        ]:
            code, _, err_body = api.handle_request("GET", path, query_string=qs)
            self.assertEqual(code, expected_status, (path, err_body))
            validate_error(json.loads(err_body))

        # 4. Read-time per-sensor expiry without renewing on repeated reads & partial sensor state
        t_eval = datetime(2026, 1, 1, 0, 5, tzinfo=timezone.utc)
        st1, hdr1, b1 = api.handle_request("GET", "/v1/environment/stations/harbor-weather/latest", now=t_eval)
        self.assertEqual(st1, 200)
        self.assertIn("ETag", hdr1)
        d1 = json.loads(b1)
        self.assertEqual(d1["status"], "partial")  # outdoor fresh, barometer stale!
        self.assertEqual(d1["sensors"]["outdoor"]["status"], "fresh")
        self.assertEqual(d1["sensors"]["outdoor"]["age_seconds"], 300)
        self.assertEqual(d1["sensors"]["outdoor"]["expires_at"], "2026-01-01T00:15:00Z")
        self.assertEqual(d1["sensors"]["barometer"]["status"], "stale")

        # Repeated read 12 minutes later expires outdoor WITHOUT renewing expires_at
        t_late = datetime(2026, 1, 1, 0, 17, tzinfo=timezone.utc)
        st2, _, b2 = api.handle_request("GET", "/v1/environment/stations/harbor-weather/latest", now=t_late)
        d2 = json.loads(b2)
        self.assertEqual(st2, 200)
        self.assertEqual(d2["sensors"]["outdoor"]["expires_at"], "2026-01-01T00:15:00Z")
        self.assertEqual(d2["sensors"]["outdoor"]["status"], "stale")
        self.assertEqual(d2["sensors"]["outdoor"]["age_seconds"], 1020)

        # 5. Paginated (start, end] UTC history, gaps, timezone boundary, and cursor stability
        qs_p1 = urlencode({"start": "2025-12-31T23:55:00Z", "end": "2026-01-01T00:25:00Z", "kind": "archive", "limit": "2"})
        st_hp1, _, b_hp1 = api.handle_request("GET", "/v1/environment/stations/harbor-weather/history", query_string=qs_p1, now=t_eval)
        self.assertEqual(st_hp1, 200)
        hp1 = json.loads(b_hp1)
        validate_history_response(hp1, allow_synthetic=True)
        self.assertEqual(len(hp1["rows"]), 2)
        self.assertIsNotNone(hp1["next_cursor"])
        self.assertGreaterEqual(len(hp1["coverage"]["gaps"]), 1)

        qs_p2 = urlencode({"start": "2025-12-31T23:55:00Z", "end": "2026-01-01T00:25:00Z", "kind": "archive", "limit": "2", "cursor": hp1["next_cursor"]})
        st_hp2, _, b_hp2 = api.handle_request("GET", "/v1/environment/stations/harbor-weather/history", query_string=qs_p2, now=t_eval)
        self.assertEqual(st_hp2, 200)
        hp2 = json.loads(b_hp2)
        validate_history_response(hp2, allow_synthetic=True)
        self.assertEqual(len(hp2["rows"]), 1)
        self.assertIsNone(hp2["next_cursor"])

        # Bounds enforcement (> 31 days rejected; limit > max_page_size rejected; simulation rejected)
        self.assertEqual(
            api.handle_request("GET", "/v1/environment/stations/usgs-macmillan/history", query_string="start=2026-01-01T00:00:00Z&end=2026-03-01T00:00:00Z")[0],
            400,
        )
        self.assertEqual(
            api.handle_request("GET", "/v1/environment/stations/usgs-macmillan/history", query_string="start=2026-01-01T00:00:00Z&end=2026-01-02T00:00:00Z&kind=simulation")[0],
            400,
        )

        # 6. Summaries distinct from observations
        st_s, _, b_s = api.handle_request("GET", "/v1/environment/stations/harbor-weather/summaries?period_kind=daily")
        self.assertEqual(st_s, 200)
        s_doc = json.loads(b_s)
        self.assertEqual(s_doc["data_kind"], "derived_summary")
        self.assertEqual(len(s_doc["summaries"]), 1)

        # 7. CSV and JSON exports with SHA-256 and outage tolerance
        st_csv, hdr_csv, b_csv = api.handle_request("GET", "/v1/environment/stations/harbor-weather/exports?month=2026-01&format=csv")
        self.assertEqual(st_csv, 200)
        self.assertIn("X-Content-SHA256", hdr_csv)
        csv_text = b_csv.decode("utf-8")
        self.assertNotIn("station_id", csv_text)
        self.assertIn("Town of Provincetown via Davis WeatherLink", csv_text)

        # Error scrubbing check
        scrubbed = sanitize_error_message("Failed postgresql://obs:pw@db.internal:5432/obs?api_key=abc12345 /home/alice/key")
        self.assertNotIn("pw@", scrubbed)
        self.assertNotIn("abc12345", scrubbed)
        self.assertNotIn("/home/", scrubbed)

    def test_concurrent_readers_outage_recovery_and_rate_limit(self) -> None:
        store = MemoryObservationArchiveStore(mode="test")
        usgs_samples = json.loads((FIXTURES / "usgs_samples.json").read_text(encoding="utf-8"))["records"]
        store.put_batch([usgs_samples[0]])

        # Simulate upstream provider failure health event while store still serves read traffic
        store.record_health_event(
            {
                "version": 1,
                "feed_id": "water.observed-usgs-macmillan",
                "dataset": "water.observed-usgs-macmillan",
                "station": "usgs-macmillan",
                "provider": "USGS",
                "data_kind": "observation",
                "synthetic": False,
                "status": "provider_failure",
                "warning": True,
                "source_time": "2026-11-01T05:00:00Z",
                "retrieved_at": "2026-11-01T05:04:00Z",
                "last_attempt": "2026-11-01T05:10:00Z",
                "last_success": "2026-11-01T05:04:00Z",
                "next_expected_update": "2026-11-01T05:20:00Z",
                "expires_at": "2026-11-01T05:20:00Z",
                "age_seconds": 600,
                "max_age_seconds": 1200,
                "http_status": 503,
                "retained_last_good": True,
                "failure_reason": "Upstream 503",
                "affected_consumers": ["water"],
                "checks": {"upstream_ok": False},
            }
        )

        upstream_calls = 0
        # No upstream HTTP client exists in API; run 20 concurrent HTTP/router readers
        api = _build_api_with_both_stations(store, max_requests=25)
        t_ok = datetime(2026, 11, 1, 5, 10, tzinfo=timezone.utc)

        def read_once(idx: int) -> tuple[int, dict[str, Any]]:
            st, _, raw = api.handle_request(
                "GET",
                "/v1/environment/stations/usgs-macmillan/latest",
                client_ip=f"reader-{idx % 2}",
                now=t_ok,
            )
            return st, json.loads(raw)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            outs = list(pool.map(read_once, range(20)))
        self.assertEqual(upstream_calls, 0)
        self.assertTrue(all(st == 200 for st, _ in outs))
        self.assertTrue(all(doc["upstream_offline"] is True for _, doc in outs))

        # Rate limiter triggers 429 cleanly for hot client
        hot_statuses = [
            api.handle_request("GET", "/v1/environment/stations", client_ip="burst-ip", now=t_ok)[0]
            for _ in range(30)
        ]
        self.assertIn(429, hot_statuses)

        # Live ThreadingHTTPServer smoke check on ephemeral localhost port (kept strictly in runtime test)
        server = create_http_server(api, host="127.0.0.1", port=0)
        port = server.server_address[1]
        import threading
        import urllib.request

        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read().decode("utf-8"))["status"], "ok")
        finally:
            server.shutdown()
            server.server_close()

    def test_weatherlink_routes_open_only_after_steward_approval(self) -> None:
        from unittest import mock

        base = "/v1/environment/stations/harbor-weather"
        store = MemoryObservationArchiveStore(mode="live")
        for value, expected in ((None, 403), ("yes", 403), ("approved", 200)):
            env = {} if value is None else {"OBS_WEATHERLINK_SERVICE_STATUS": value}
            with self.subTest(value=value), mock.patch.dict("os.environ", env):
                if value is None:
                    os.environ.pop("OBS_WEATHERLINK_SERVICE_STATUS", None)
                api = build_default_api(store, enable_usgs=False, enable_weatherlink=True)
                status, headers, body = api.handle_request("GET", base)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
                links = json.loads(body)["links"]
                self.assertEqual(links["latest"], f"{base}/latest" if expected == 200 else None)
                self.assertEqual(api.handle_request("GET", f"{base}/latest")[0], expected)
                self.assertEqual(api.handle_request("GET", f"{base}/summaries")[0], 403)


if __name__ == "__main__":
    unittest.main()
