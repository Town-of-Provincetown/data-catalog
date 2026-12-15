"""Release verification tests for USGS MacMillan Pier service (#152)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from browser.build import build_catalog_bundle
from observations.providers.usgs.current import build_usgs_health_event, collect_usgs_current
from observations.providers.usgs.history import backfill_usgs_history
from observations.providers.usgs.service import USGS_SUPPLEMENT_PATH, build_usgs_service_api
from observations.providers.usgs.summaries import eastern_day_utc_bounds, rebuild_usgs_summaries
from observations.storage.memory_store import MemoryObservationArchiveStore
from products.water.usgs import USGS_SERIES_ID, USGS_SITE_ID, fetch_usgs_window
from scripts.catalog.supplement import resolve_supplements

REPO_ROOT = Path(__file__).resolve().parents[3]


def _usgs_feature(obs_iso: str, val: float, *, approval: str = "Approved") -> dict:
    return {
        "type": "Feature",
        "properties": {
            "monitoring_location_id": USGS_SITE_ID,
            "time_series_id": USGS_SERIES_ID,
            "parameter_code": "00065",
            "statistic_id": "00011",
            "unit_of_measure": "ft",
            "time": obs_iso,
            "value": str(val),
            "approval_status": approval,
            "qualifier": None,
            "last_modified": obs_iso,
        },
        "geometry": {"type": "Point", "coordinates": [-70.1822, 42.0497]},
    }


def _page(features: list[dict]) -> bytes:
    return json.dumps({"type": "FeatureCollection", "features": features, "links": []}).encode("utf-8")


class UsgsServiceReleaseTests(unittest.TestCase):
    def test_supplement_browser_discovery_access_control_offline_reads_and_rollback(self) -> None:
        # 1. Approved supplement resolves cleanly and preserves V1 NOAA PVHM3 MLLW separation
        resolved = resolve_supplements([USGS_SUPPLEMENT_PATH], allow_draft=False)
        by_id_ed = {(r["id"], r["edition"]): r for r in resolved["records"]}
        for rid, ed in (
            ("water.station-usgs-macmillan", "2026-12-15.2"),
            ("water.observed-usgs-macmillan", "2026-12-15.2"),
            ("water.history-usgs-macmillan", "2026-12-15.2"),
            ("water.summary-usgs-macmillan", "2026-12-15.1"),
        ):
            self.assertEqual(by_id_ed[(rid, ed)]["status"], "approved")
            self.assertEqual(by_id_ed[(rid, ed)]["distribution"]["kind"], "service")
            self.assertEqual(by_id_ed[(rid, ed)]["spatial"]["vertical"]["datum"], "NAVD88")

        pvhm3 = next(r for r in resolved["records"] if r["id"] == "water.station-pvhm3")
        self.assertEqual(pvhm3["spatial"]["vertical"]["datum"], "MLLW")

        # 2. Browser build with v4-usgs-macmillan exposes live USGS station, while V1 rollback disables it cleanly
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            build_catalog_bundle(
                out_dir=tpath / "with_usgs",
                matrix_path=REPO_ROOT / "browser" / "data" / "matrix.json",
                supplement_paths=[USGS_SUPPLEMENT_PATH],
                allow_draft_supplement=False,
            )
            obs_on = json.loads((tpath / "with_usgs" / "observations.json").read_text(encoding="utf-8"))
            self.assertTrue(obs_on["enabled"])
            self.assertEqual(len(obs_on["stations"]), 1)
            st = obs_on["stations"][0]
            self.assertEqual(st["station"], "usgs-macmillan")
            self.assertFalse(st["candidate_only"])
            self.assertEqual(st["api_links"]["latest"], "/v1/environment/stations/usgs-macmillan/latest")
            self.assertEqual(st["datum"], "NAVD88")

            # Independent rollback to V1 preserves exact counts and disables observation tab
            b_v1 = build_catalog_bundle(
                out_dir=tpath / "rollback_v1",
                matrix_path=REPO_ROOT / "browser" / "data" / "matrix.json",
            )
            self.assertEqual(b_v1["counts"]["logical_datasets"], 79)
            self.assertEqual(b_v1["counts"]["editions"], 80)
            obs_off = json.loads((tpath / "rollback_v1" / "observations.json").read_text(encoding="utf-8"))
            self.assertFalse(obs_off["enabled"])

        # 3. API service resolution, direct-URL restriction denial, offline history/exports & read-time expiry
        store = MemoryObservationArchiveStore(mode="live")
        backfill_usgs_history(
            store,
            start_utc="2018-01-04T00:00:00Z",
            end_utc="2018-01-04T23:59:59Z",
            window_days=1,
            fetcher=lambda _u, _t: (
                200,
                {},
                _page(
                    [
                        _usgs_feature(f"2018-01-04T{h:02d}:{m:02d}:00Z", round(-0.5 + (h % 6) * 0.8, 2))
                        for h in range(5, 24)
                        for m in (0, 15, 30, 45)
                    ]
                ),
            ),
            history_edition="2026-12-15.2",
            now_fn=lambda: datetime(2026, 12, 15, 7, 0, tzinfo=timezone.utc),
        )
        rebuild_usgs_summaries(
            store,
            start_date="2018-01-04",
            end_date="2018-01-04",
            history_edition="2026-12-15.2",
        )
        collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 6, 55, tzinfo=timezone.utc),
            fetcher=lambda _u, _t: (
                200,
                {},
                _page([_usgs_feature("2026-12-15T06:48:00Z", 2.7, approval="Provisional")]),
            ),
            dataset_edition="2026-12-15.2",
        )
        # Simulate USGS upstream outage immediately afterward -> latest retains last good, history/exports keep working
        fail_res = collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 7, 15, tzinfo=timezone.utc),
            fetcher=lambda _u, _t: (503, {}, b"upstream outage"),
            dataset_edition="2026-12-15.2",
        )
        self.assertFalse(fail_res["ok"])
        self.assertEqual(fail_res["status"], "provider_failure")

        api = build_usgs_service_api(store, include_pending_weatherlink=True, include_restricted_probe=True)

        # Discovery shows approved USGS links and keeps pending WeatherLink null
        c_st, _, b_st = api.handle_request("GET", "/v1/environment/stations/usgs-macmillan")
        self.assertEqual(c_st, 200)
        st_doc = json.loads(b_st)
        self.assertEqual(st_doc["vertical_datum"]["datum"], "NAVD88")
        self.assertIsNotNone(st_doc["links"]["summaries"])

        c_wl, _, b_wl = api.handle_request("GET", "/v1/environment/stations/harbor-weather/latest")
        self.assertEqual(c_wl, 403)
        self.assertEqual(json.loads(b_wl)["error"]["code"], "candidate_metadata_only")

        # Direct URL to restricted dataset/fields returns 403 access_restricted
        c_res, _, b_res = api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/latest",
            query_string="dataset=water.internal-usgs-diagnostics",
        )
        self.assertEqual(c_res, 403)
        self.assertEqual(json.loads(b_res)["error"]["code"], "access_restricted")

        # Offline /latest shows real stale expiry past 07:08Z (20m past 06:48Z) and upstream_offline=True
        c_lat, _, b_lat = api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/latest",
            now=datetime(2026, 12, 15, 7, 15, tzinfo=timezone.utc),
        )
        self.assertEqual(c_lat, 200)
        lat_doc = json.loads(b_lat)
        self.assertEqual(lat_doc["status"], "stale")
        self.assertTrue(lat_doc["upstream_offline"])
        self.assertEqual(lat_doc["sensors"]["gage_height"]["observed_at"], "2026-12-15T06:48:00Z")
        self.assertEqual(lat_doc["sensors"]["gage_height"]["expires_at"], "2026-12-15T07:08:00Z")

        # Offline /history, /summaries, and CSV export still work during USGS upstream failure
        c_h, _, b_h = api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/history",
            query_string="start=2018-01-04T04:59:59Z&end=2018-01-05T04:00:00Z&kind=archive&limit=500",
        )
        self.assertEqual(c_h, 200)
        h_doc = json.loads(b_h)
        self.assertEqual(len(h_doc["rows"]), 76)

        c_exp, h_exp, _ = api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/exports",
            query_string="start=2018-01-04T04:59:59Z&end=2018-01-05T04:00:00Z&format=csv",
        )
        self.assertEqual(c_exp, 200)
        self.assertIn("X-Content-SHA256", h_exp)

        c_sum, _, b_sum = api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/summaries",
            query_string="period_kind=daily&period_label_eastern=2018-01-04",
        )
        self.assertEqual(c_sum, 200)
        sum_doc = json.loads(b_sum)
        self.assertEqual(sum_doc["summaries"][0]["metrics"]["max_ft_navd88"], 3.5)

    @unittest.skipUnless(os.environ.get("OBS_USGS_BACKFILL_DSN"), "OBS_USGS_BACKFILL_DSN not configured")
    def test_live_api_parity_storm_2018_recent_day_and_cadence_shift(self) -> None:
        from observations.storage.pg_store import PostgresObservationStore

        pg = PostgresObservationStore(os.environ["OBS_USGS_BACKFILL_DSN"], mode="live")
        api = build_usgs_service_api(pg, include_pending_weatherlink=True)

        for label, s_utc, e_utc in (
            ("jan_2018_storm", "2018-01-02T00:00:00Z", "2018-01-07T23:59:59Z"),
            ("recent_day_2026_12_14", "2026-12-14T00:00:00Z", "2026-12-14T23:59:59Z"),
        ):
            live = fetch_usgs_window(s_utc, e_utc, limit=10000)
            live_map = {r["observed_at"]: r["values"]["gage_height_ft_navd88"] for r in live["rows"] if r["observed_at"] > s_utc}
            api_rows = []
            cursor = None
            while True:
                qs = f"start={s_utc}&end={e_utc}&kind=archive&limit=500" + (f"&cursor={cursor}" if cursor else "")
                code, _, body = api.handle_request("GET", "/v1/environment/stations/usgs-macmillan/history", query_string=qs)
                self.assertEqual(code, 200, label)
                doc = json.loads(body)
                api_rows.extend(doc["rows"])
                cursor = doc.get("next_cursor")
                if not cursor:
                    break
            self.assertEqual(len(api_rows), len(live_map), label)
            for row in api_rows:
                self.assertEqual(row["values"]["gage_height_ft_navd88"], live_map[row["observed_at"]], row["observed_at"])


if __name__ == "__main__":
    unittest.main()
