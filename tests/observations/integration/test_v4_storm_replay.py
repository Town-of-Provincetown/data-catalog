"""Cross-station storm replay and V4 closeout verification tests (#153)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from browser.build import build_catalog_bundle
from observations.examples.storm_replay import replay_storm_from_catalog
from observations.providers.usgs.current import USGS_MAX_AGE_SECONDS, collect_usgs_current
from observations.providers.usgs.history import backfill_usgs_history
from observations.providers.usgs.service import USGS_SUPPLEMENT_PATH, build_usgs_service_api
from observations.providers.usgs.summaries import rebuild_usgs_summaries
from observations.storage.memory_store import MemoryObservationArchiveStore
from products.water.usgs import USGS_SERIES_ID, USGS_SITE_ID, fetch_usgs_window
from scripts.catalog.supplement import resolve_supplements

REPO_ROOT = Path(__file__).resolve().parents[3]
WEATHERLINK_SUPPLEMENT_PATH = (
    REPO_ROOT / "releases" / "supplements" / "v4-weatherlink-harbor" / "2026-12-15.1.json"
)
EXPECTED_V1_INDEX_SHA256 = "b271f083aa2c37adfce920764b4778e31dab6a93579ea6a2851fc96fdcf99633"


def _usgs_feature(
    obs_iso: str,
    val: float,
    *,
    approval: str = "Approved",
    qualifier: str | None = None,
    last_modified: str | None = None,
) -> dict:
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
            "qualifier": qualifier,
            "last_modified": last_modified or obs_iso,
        },
        "geometry": {"type": "Point", "coordinates": [-70.1822, 42.0497]},
    }


def _page(features: list[dict]) -> bytes:
    return json.dumps({"type": "FeatureCollection", "features": features, "links": []}).encode("utf-8")


class V4StormReplayAndCloseoutTests(unittest.TestCase):
    def test_cross_station_storm_replay_and_invariants(self) -> None:
        store = MemoryObservationArchiveStore(mode="live")

        # Initial Jan 2018 storm day with an intentional gap at 2018-01-04T12:00:00Z
        initial_features = [
            _usgs_feature("2018-01-04T11:15:00Z", -5.49),
            _usgs_feature("2018-01-04T11:30:00Z", -4.20),
            _usgs_feature("2018-01-04T11:45:00Z", -2.10),
            # 12:00Z omitted intentionally to assert real gap preservation
            _usgs_feature("2018-01-04T12:15:00Z", 1.25),
            _usgs_feature("2018-01-04T17:30:00Z", 9.61, approval="Provisional"),
            _usgs_feature("2018-01-04T17:45:00Z", 9.77, approval="Provisional"),
        ]
        backfill_usgs_history(
            store,
            start_utc="2018-01-04T00:00:00Z",
            end_utc="2018-01-04T23:59:59Z",
            window_days=1,
            fetcher=lambda _u, _t: (200, {}, _page(initial_features)),
            history_edition="2026-12-15.2",
            now_fn=lambda: datetime(2026, 12, 15, 7, 0, tzinfo=timezone.utc),
        )
        # Reconcile an upstream approval upgrade at 17:45Z so revision metadata is preserved
        revised_features = [
            *initial_features[:-1],
            _usgs_feature(
                "2018-01-04T17:45:00Z",
                9.77,
                approval="Approved",
                last_modified="2018-05-01T00:00:00Z",
            ),
        ]
        backfill_usgs_history(
            store,
            start_utc="2018-01-04T00:00:00Z",
            end_utc="2018-01-04T23:59:59Z",
            window_days=1,
            fetcher=lambda _u, _t: (200, {}, _page(revised_features)),
            history_edition="2026-12-15.2",
            resume=False,
            now_fn=lambda: datetime(2026, 12, 15, 7, 5, tzinfo=timezone.utc),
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
                _page([_usgs_feature("2026-12-15T06:48:00Z", 2.70, approval="Provisional")]),
            ),
            dataset_edition="2026-12-15.2",
        )

        # Synthetic WeatherLink sample contains duplicate (observed_at, interval_s) rows that must deduplicate
        synthetic_wl = [
            {
                "observed_at": "2018-01-04T17:45:00Z",
                "interval_s": 300,
                "revision_num": 1,
                "values": {"wind_speed_kt": 34.0, "rain_in": 0.12, "temp_f": 28.4},
                "units": {"wind_speed_kt": "kn", "rain_in": "in", "temp_f": "degF"},
            },
            {
                "observed_at": "2018-01-04T17:45:00Z",
                "interval_s": 300,
                "revision_num": 2,
                "values": {"wind_speed_kt": 36.0, "rain_in": 0.14, "temp_f": 28.4},
                "units": {"wind_speed_kt": "kn", "rain_in": "in", "temp_f": "degF"},
            },
        ]
        kpvc = [{"observed_at": "2018-01-04T17:45:00Z", "values": {"wind_speed_kt": 33.0, "temp_f": 27.0}}]
        # Include an extra forecast/astro timestamp without USGS observation to verify zero fabricated gauge points
        pvhm3 = [
            {"observed_at": "2018-01-04T12:00:00Z", "stage_ft_mllw": 0.42, "data_kind": "forecast"},
            {"observed_at": "2018-01-04T17:45:00Z", "stage_ft_mllw": 14.35, "data_kind": "forecast"},
        ]
        coops = [
            {"observed_at": "2018-01-04T12:00:00Z", "predicted_ft_mllw": -1.10},
            {"observed_at": "2018-01-04T17:45:00Z", "predicted_ft_mllw": 10.62},
        ]

        api = build_usgs_service_api(store, include_pending_weatherlink=True, include_restricted_probe=True)

        # Normal mode at 06:55Z -> /latest fresh
        normal = replay_storm_from_catalog(
            api=api,
            start_utc="2018-01-04T04:59:59Z",
            end_utc="2018-01-05T04:59:59Z",
            weather_synthetic_rows=synthetic_wl,
            kpvc_series=kpvc,
            pvhm3_series=pvhm3,
            coops_astro_series=coops,
            now_utc="2026-12-15T06:55:00Z",
            mode="normal",
        )
        self.assertEqual(normal["latest_status"]["overall"], "fresh")
        self.assertEqual(normal["discovery"]["weather_station"]["status"], "candidate")
        self.assertEqual(normal["discovery"]["weather_station"]["live_route_probe_status"], 403)
        self.assertEqual(normal["discovery"]["weather_station"]["live_route_probe_code"], "candidate_metadata_only")
        self.assertFalse(normal["datum_separation"]["conversion_applied"])
        self.assertEqual(normal["interval_stats"]["usgs_navd88"]["max_ft_navd88"], 9.77)
        self.assertEqual(normal["interval_stats"]["usgs_navd88"]["min_ft_navd88"], -5.49)
        self.assertEqual(normal["interval_stats"]["usgs_navd88"]["range_ft"], 15.26)
        self.assertGreaterEqual(len(normal["interval_stats"]["usgs_navd88"]["gaps"]), 1)
        self.assertEqual(normal["interval_stats"]["weatherlink"]["raw_input_count"], 2)
        self.assertEqual(normal["interval_stats"]["weatherlink"]["deduplicated_count"], 1)
        self.assertEqual(normal["interval_stats"]["weatherlink"]["total_rain_in"], 0.14)
        self.assertTrue(all(normal["invariants"].values()))

        gap_row = next(r for r in normal["timeline"] if r["utc"] == "2018-01-04T12:00:00Z")
        self.assertIsNone(gap_row["usgs_navd88"])
        self.assertEqual(gap_row["noaa_pvhm3_mllw"]["datum"], "MLLW")
        self.assertEqual(gap_row["noaa_pvhm3_mllw"]["data_kind"], "forecast")

        peak_row = next(r for r in normal["timeline"] if r["utc"] == "2018-01-04T17:45:00Z")
        self.assertEqual(peak_row["eastern"], "2018-01-04 12:45 EST (-05:00)")
        self.assertEqual(peak_row["usgs_navd88"]["datum"], "NAVD88")
        self.assertEqual(peak_row["usgs_navd88"]["approval_status"], "Approved")
        self.assertTrue(peak_row["weatherlink"]["synthetic"])
        self.assertEqual(peak_row["noaa_pvhm3_mllw"]["datum"], "MLLW")
        self.assertEqual(peak_row["coops_8446121_astro_mllw"]["datum"], "MLLW")

        # Simulate upstream outage + expired reading past USGS_MAX_AGE_SECONDS (1200s past 06:48Z -> 07:15Z)
        fail = collect_usgs_current(
            store,
            now=datetime(2026, 12, 15, 7, 15, tzinfo=timezone.utc),
            fetcher=lambda _u, _t: (503, {}, b"upstream down"),
            dataset_edition="2026-12-15.2",
        )
        self.assertFalse(fail["ok"])

        for replay_mode in ("upstream_outage", "expired_reading", "offline_archive"):
            res = replay_storm_from_catalog(
                api=api,
                start_utc="2018-01-04T04:59:59Z",
                end_utc="2018-01-05T04:59:59Z",
                weather_synthetic_rows=synthetic_wl,
                kpvc_series=kpvc,
                pvhm3_series=pvhm3,
                coops_astro_series=coops,
                now_utc="2026-12-15T07:15:00Z",
                mode=replay_mode,
            )
            self.assertEqual(res["latest_status"]["overall"], "stale")
            self.assertTrue(res["latest_status"]["upstream_offline"])
            self.assertGreater(res["latest_status"]["sensor"]["age_seconds"], USGS_MAX_AGE_SECONDS)
            self.assertEqual(res["interval_stats"]["usgs_navd88"]["count"], 6)
            self.assertEqual(res["interval_stats"]["weatherlink"]["total_rain_in"], 0.14)
            self.assertTrue(all(res["invariants"].values()))

    def test_restricted_access_independent_rollback_and_frozen_v1(self) -> None:
        # 1. Direct URLs to restricted internal dataset or WeatherLink candidate remain denied 403
        store = MemoryObservationArchiveStore(mode="live")
        api = build_usgs_service_api(store, include_pending_weatherlink=True, include_restricted_probe=True)
        c_res, _, b_res = api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/latest",
            query_string="dataset=water.internal-usgs-diagnostics",
        )
        self.assertEqual(c_res, 403)
        self.assertEqual(json.loads(b_res)["error"]["code"], "access_restricted")

        c_wl, _, b_wl = api.handle_request("GET", "/v1/environment/stations/harbor-weather/history?start=2026-12-14T00:00:00Z&end=2026-12-15T00:00:00Z")
        self.assertEqual(c_wl, 403)
        self.assertEqual(json.loads(b_wl)["error"]["code"], "candidate_metadata_only")

        # 2. Independent supplement composition & rollback checks
        usgs_only = resolve_supplements([USGS_SUPPLEMENT_PATH], allow_draft=False)
        wl_only = resolve_supplements([WEATHERLINK_SUPPLEMENT_PATH], allow_draft=True)
        both = resolve_supplements([USGS_SUPPLEMENT_PATH, WEATHERLINK_SUPPLEMENT_PATH], allow_draft=True)
        self.assertEqual(len(usgs_only["records"]), 87)
        self.assertEqual(len(wl_only["records"]), 84)
        self.assertEqual(len(both["records"]), 91)

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            b_both = build_catalog_bundle(
                out_dir=tpath / "both",
                matrix_path=REPO_ROOT / "browser" / "data" / "matrix.json",
                supplement_paths=[USGS_SUPPLEMENT_PATH, WEATHERLINK_SUPPLEMENT_PATH],
                allow_draft_supplement=True,
            )
            self.assertEqual(b_both["counts"]["editions"], 91)
            obs_both = json.loads((tpath / "both" / "observations.json").read_text(encoding="utf-8"))
            self.assertTrue(obs_both["enabled"])
            self.assertEqual({s["station"] for s in obs_both["stations"]}, {"usgs-macmillan", "harbor-weather"})

            # Rollback WeatherLink -> USGS-only approved view
            b_usgs = build_catalog_bundle(
                out_dir=tpath / "usgs_only",
                matrix_path=REPO_ROOT / "browser" / "data" / "matrix.json",
                supplement_paths=[USGS_SUPPLEMENT_PATH],
                allow_draft_supplement=False,
            )
            self.assertEqual(b_usgs["counts"]["editions"], 87)

            # Rollback both V4 supplements -> intact V1 baseline
            b_v1 = build_catalog_bundle(
                out_dir=tpath / "v1",
                matrix_path=REPO_ROOT / "browser" / "data" / "matrix.json",
            )
            self.assertEqual(b_v1["counts"]["logical_datasets"], 79)
            self.assertEqual(b_v1["counts"]["editions"], 80)
            obs_v1 = json.loads((tpath / "v1" / "observations.json").read_text(encoding="utf-8"))
            self.assertFalse(obs_v1["enabled"])

        # 3. Frozen V1 index hash unchanged
        v1_sha = hashlib.sha256((REPO_ROOT / "releases" / "v1" / "index.json").read_bytes()).hexdigest()
        self.assertEqual(v1_sha, EXPECTED_V1_INDEX_SHA256)

    @unittest.skipUnless(
        os.environ.get("OBS_USGS_BACKFILL_DSN"),
        "OBS_USGS_BACKFILL_DSN not configured",
    )
    def test_live_backfill_storm_replay_and_restore_parity(self) -> None:
        from observations.storage.pg_store import PostgresObservationStore

        backfill_pg = PostgresObservationStore(os.environ["OBS_USGS_BACKFILL_DSN"], mode="live")
        api_backfill = build_usgs_service_api(backfill_pg, include_pending_weatherlink=True)

        live_storm = fetch_usgs_window("2018-01-02T00:00:00Z", "2018-01-07T23:59:59Z", limit=10000)
        live_by_ts = {
            r["observed_at"]: r["values"]["gage_height_ft_navd88"]
            for r in live_storm["rows"]
            if r["observed_at"] > "2018-01-02T00:00:00Z"
        }

        rep_main = replay_storm_from_catalog(
            api=api_backfill,
            start_utc="2018-01-02T00:00:00Z",
            end_utc="2018-01-07T23:59:59Z",
            now_utc="2026-12-15T07:15:00Z",
            mode="offline_archive",
        )

        self.assertEqual(rep_main["interval_stats"]["usgs_navd88"]["count"], len(live_by_ts))
        self.assertEqual(rep_main["interval_stats"]["usgs_navd88"]["max_ft_navd88"], max(live_by_ts.values()))
        self.assertEqual(rep_main["interval_stats"]["usgs_navd88"]["min_ft_navd88"], min(live_by_ts.values()))
        self.assertEqual(
            rep_main["interval_stats"]["usgs_navd88"]["range_ft"],
            round(max(live_by_ts.values()) - min(live_by_ts.values()), 4),
        )
        for row in rep_main["timeline"]:
            if row["usgs_navd88"]:
                self.assertEqual(row["usgs_navd88"]["gage_height_ft_navd88"], live_by_ts[row["utc"]])

        restore_dsn = os.environ.get("OBS_USGS_RESTORE_DSN")
        if restore_dsn:
            restore_pg = PostgresObservationStore(restore_dsn, mode="live")
            api_restore = build_usgs_service_api(restore_pg, include_pending_weatherlink=True)
            rep_rest = replay_storm_from_catalog(
                api=api_restore,
                start_utc="2018-01-02T00:00:00Z",
                end_utc="2018-01-07T23:59:59Z",
                now_utc="2026-12-15T07:15:00Z",
                mode="offline_archive",
            )
            self.assertEqual(rep_main["interval_stats"]["usgs_navd88"], rep_rest["interval_stats"]["usgs_navd88"])
            self.assertEqual(
                [r["usgs_navd88"] for r in rep_main["timeline"]],
                [r["usgs_navd88"] for r in rep_rest["timeline"]],
            )

        # Verify Jan 4 Eastern daily extrema (96 intervals: max 9.77, min -5.49, range 15.26)
        rep_jan4 = replay_storm_from_catalog(
            api=api_backfill,
            start_utc="2018-01-04T04:59:59Z",
            end_utc="2018-01-05T04:59:59Z",
            now_utc="2026-12-15T07:15:00Z",
            mode="offline_archive",
        )
        self.assertEqual(rep_jan4["interval_stats"]["usgs_navd88"]["count"], 96)
        self.assertEqual(rep_jan4["interval_stats"]["usgs_navd88"]["max_ft_navd88"], 9.77)
        self.assertEqual(rep_jan4["interval_stats"]["usgs_navd88"]["min_ft_navd88"], -5.49)
        self.assertEqual(rep_jan4["interval_stats"]["usgs_navd88"]["range_ft"], 15.26)


if __name__ == "__main__":
    unittest.main()
