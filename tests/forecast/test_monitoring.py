"""Tests for V3 operational forecast monitoring, outage retention, clock skew, and recovery (#123)."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

from forecast.monitor import (
    DEFAULT_POLICY_PATH,
    evaluate_monitor_overdue,
    run_operational_monitor,
)
from forecast.validator import validate_health_report, validate_monitoring_policy

ROOT = Path(__file__).resolve().parents[2]
FORECASTS_ROOT = ROOT / "browser" / "data" / "forecasts"

EXPECTED_FEEDS = {
    "water.observed",
    "water.forecast",
    "water.astronomical",
    "wind.observed",
    "forecast.wind.gfs",
    "forecast.wind.hrrr",
    "forecast.wind.ecmwf-ifs",
    "forecast.wind.dwd-icon",
    "forecast.waves.gfswave",
    "forecast.waves.ecmwf-wam",
    "forecast.waves.dwd-gwam",
    "forecast.pressure.gfs",
    "forecast.pressure.hrrr",
    "forecast.pressure.ecmwf-ifs",
    "forecast.pressure.dwd-icon",
}


def _healthy_api_fixtures(now_dt: datetime) -> dict[str, dict]:
    obs_iso = (now_dt - timedelta(minutes=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fc_iso = (now_dt - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    kpvc_iso = (now_dt - timedelta(minutes=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    day_hm = now_dt.strftime("%Y-%m-%d %H:%M")
    return {
        **{key: {"status_code": 200} for key in EXPECTED_FEEDS if key.startswith("forecast.")},
        "https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow": {
            "status_code": 200,
            "body": {
                "observed": {"data": [{"validTime": obs_iso, "primary": 5.4}]},
                "forecast": {"issuedTime": fc_iso, "data": [{"validTime": obs_iso, "primary": 5.5}]},
            },
        },
        "water.astronomical": {
            "status_code": 200,
            "body": {"predictions": [{"t": day_hm, "v": "4.8"}]},
        },
        "wind.observed": {
            "status_code": 200,
            "body": {
                "properties": {
                    "timestamp": kpvc_iso,
                    "windSpeed": {"value": 18.0},
                    "windDirection": {"value": 290},
                }
            },
        },
    }


class ForecastMonitoringTests(unittest.TestCase):
    def test_policy_schema_and_fifteen_feeds(self) -> None:
        policy = json.loads(DEFAULT_POLICY_PATH.read_text(encoding="utf-8"))
        validate_monitoring_policy(policy)
        feed_ids = {f["feed_id"] for f in policy["feeds"]}
        self.assertEqual(feed_ids, EXPECTED_FEEDS)

    def test_pvhm3_shared_url_split_stale_vs_fresh_outage_recovery_and_skew(self) -> None:
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))
        # Anchor now_dt inside the published HRRR/GFS freshness window (+2h after run_time)
        run_dt = datetime.fromisoformat(idx["datasets"]["forecast.wind.gfs"]["run_time"].replace("Z", "+00:00"))
        now_dt = run_dt + timedelta(hours=6)

        # 1) Baseline healthy run using local bundles + fresh API fixtures
        base = run_operational_monitor(
            forecasts_root=FORECASTS_ROOT,
            fixture_map=_healthy_api_fixtures(now_dt),
            check_upstream=False,
            now_dt=now_dt,
        )
        validate_health_report(base)
        self.assertEqual(base["summary"]["total_feeds"], 15)
        self.assertEqual(base["summary"]["fresh"], 15)
        self.assertFalse(base["simulated_outage"])

        # 2) Shared PVHM3 URL: observed stale (> 20m) while forecast fresh (< 6h) on HTTP 200
        split_fixtures = _healthy_api_fixtures(now_dt)
        stale_obs_iso = (now_dt - timedelta(minutes=28)).strftime("%Y-%m-%dT%H:%M:%SZ")
        fresh_fc_iso = (now_dt - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        split_fixtures["https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow"] = {
            "status_code": 200,
            "body": {
                "observed": {"data": [{"validTime": stale_obs_iso, "primary": 5.1}]},
                "forecast": {"issuedTime": fresh_fc_iso, "data": [{"validTime": fresh_fc_iso, "primary": 5.3}]},
            },
        }
        # Also simulate provider failure on GFS wind while retaining last good run
        outage = run_operational_monitor(
            forecasts_root=FORECASTS_ROOT,
            fixture_map=split_fixtures,
            simulate_outage="forecast.wind.gfs",
            previous_report=base,
            check_upstream=False,
            now_dt=now_dt + timedelta(minutes=15),
        )
        validate_health_report(outage)
        self.assertTrue(outage["simulated_outage"])
        self.assertEqual(outage["feeds"]["water.observed"]["status"], "stale")
        self.assertTrue(outage["feeds"]["water.observed"]["warning"])
        self.assertEqual(outage["feeds"]["water.observed"]["source_time"], stale_obs_iso)
        self.assertEqual(outage["feeds"]["water.forecast"]["status"], "fresh")

        gfs_fail = outage["feeds"]["forecast.wind.gfs"]
        self.assertEqual(gfs_fail["status"], "provider_failure")
        self.assertTrue(gfs_fail["retained_last_good"])
        self.assertEqual(gfs_fail["source_time"], base["feeds"]["forecast.wind.gfs"]["source_time"])
        self.assertEqual(gfs_fail["expires_at"], base["feeds"]["forecast.wind.gfs"]["expires_at"])
        self.assertEqual(gfs_fail["last_success"], base["feeds"]["forecast.wind.gfs"]["last_success"])

        # 3) Recovery restores all 15 fresh
        rec_now = now_dt + timedelta(minutes=30)
        recovered = run_operational_monitor(
            forecasts_root=FORECASTS_ROOT,
            fixture_map=_healthy_api_fixtures(rec_now),
            previous_report=outage,
            check_upstream=False,
            now_dt=rec_now,
        )
        validate_health_report(recovered)
        self.assertEqual(recovered["summary"]["fresh"], 15)
        self.assertEqual(recovered["summary"]["provider_failure"], 0)

        # 4) Future clock skew (+10m > +5m limit) rejected as missing_data
        skew_fixtures = _healthy_api_fixtures(now_dt)
        skew_ts = (now_dt + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        skew_fixtures["wind.observed"] = {
            "status_code": 200,
            "body": {"properties": {"timestamp": skew_ts, "windSpeed": {"value": 12.0}, "windDirection": {"value": 250}}},
        }
        skew_rep = run_operational_monitor(
            forecasts_root=FORECASTS_ROOT,
            feed_filter="wind.observed",
            fixture_map=skew_fixtures,
            previous_report=base,
            check_upstream=False,
            now_dt=now_dt,
        )
        self.assertEqual(skew_rep["feeds"]["wind.observed"]["status"], "missing_data")
        self.assertIn("Clock skew rejected", skew_rep["feeds"]["wind.observed"]["failure_reason"])

        # 5) Delayed forecast warning while still unexpired, then stale past expires_at
        delayed_now = run_dt + timedelta(hours=11)
        delayed_fixtures = _healthy_api_fixtures(delayed_now)
        delayed_hrrr = run_operational_monitor(
            forecasts_root=FORECASTS_ROOT,
            feed_filter="forecast.wind.hrrr",
            fixture_map=delayed_fixtures,
            check_upstream=False,
            now_dt=delayed_now,
        )
        delayed_gfs = run_operational_monitor(
            forecasts_root=FORECASTS_ROOT,
            feed_filter="forecast.wind.gfs",
            fixture_map=delayed_fixtures,
            check_upstream=False,
            now_dt=delayed_now,
        )
        self.assertEqual(delayed_hrrr["feeds"]["forecast.wind.hrrr"]["status"], "stale")
        self.assertEqual(delayed_gfs["feeds"]["forecast.wind.gfs"]["status"], "fresh")
        self.assertTrue(delayed_gfs["feeds"]["forecast.wind.gfs"]["warning"])
        self.assertTrue(delayed_gfs["feeds"]["forecast.wind.gfs"]["checks"]["delayed_cycle"])

    def test_partial_download_simulation_rejection_and_overdue_checks(self) -> None:
        now_dt = datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp) / "forecasts"
            shutil.copytree(FORECASTS_ROOT, tmp_root)

            # Corrupt one subset to test partial download / missing required fields rejection
            latest_gfs = json.loads((tmp_root / "latest" / "forecast.wind.gfs.json").read_text(encoding="utf-8"))
            harbor_file = (tmp_root / latest_gfs["manifest_path"]).parent / "wind" / "harbor.json"
            harbor_file.write_text('{"truncated": true', encoding="utf-8")

            # Mark another dataset as synthetic simulation -> must be rejected as operational
            latest_icon = json.loads((tmp_root / "latest" / "forecast.wind.dwd-icon.json").read_text(encoding="utf-8"))
            icon_man_path = tmp_root / latest_icon["manifest_path"]
            icon_man = json.loads(icon_man_path.read_text(encoding="utf-8"))
            icon_man["synthetic"] = True
            icon_man_path.write_text(json.dumps(icon_man), encoding="utf-8")

            idx_now = datetime.fromisoformat(icon_man["run_time"].replace("Z", "+00:00")) + timedelta(hours=5)
            rep = run_operational_monitor(
                forecasts_root=tmp_root,
                fixture_map=_healthy_api_fixtures(idx_now),
                check_upstream=False,
                now_dt=idx_now,
            )
            self.assertEqual(rep["feeds"]["forecast.wind.gfs"]["status"], "missing_data")
            self.assertEqual(rep["feeds"]["forecast.wind.dwd-icon"]["status"], "missing_data")
            self.assertIn("Simulation", rep["feeds"]["forecast.wind.dwd-icon"]["failure_reason"])

            # Overdue report evaluation (> 30 min)
            overdue_state = evaluate_monitor_overdue(rep, idx_now + timedelta(minutes=35))
            self.assertTrue(overdue_state["overdue"])
            fresh_state = evaluate_monitor_overdue(rep, idx_now + timedelta(minutes=10))
            self.assertFalse(fresh_state["overdue"])

            # Single-feed rerun marks stale retained entries as overdue
            partial_overdue = run_operational_monitor(
                forecasts_root=FORECASTS_ROOT,
                feed_filter="wind.observed",
                fixture_map=_healthy_api_fixtures(idx_now + timedelta(minutes=45)),
                previous_report=rep,
                check_upstream=False,
                now_dt=idx_now + timedelta(minutes=45),
            )
            self.assertEqual(partial_overdue["feeds"]["wind.observed"]["status"], "fresh")
            self.assertEqual(partial_overdue["feeds"]["forecast.wind.hrrr"]["status"], "overdue")

    def test_published_operational_health_and_outage_demo_artifacts(self) -> None:
        live_path = ROOT / "browser" / "data" / "operational-health.json"
        self.assertTrue(live_path.is_file(), f"Missing {live_path}")
        live_rep = json.loads(live_path.read_text(encoding="utf-8"))
        validate_health_report(live_rep)
        self.assertEqual(live_rep["summary"]["total_feeds"], 15)

        demo_path = ROOT / "docs" / "forecast" / "verification" / "outage-demo.json"
        self.assertTrue(demo_path.is_file(), f"Missing {demo_path}")
        demo = json.loads(demo_path.read_text(encoding="utf-8"))
        for phase in ("baseline", "outage", "recovery"):
            validate_health_report(demo["phases"][phase])
        self.assertEqual(demo["phases"]["baseline"]["summary"]["fresh"], 15)
        self.assertEqual(demo["phases"]["outage"]["feeds"]["forecast.wind.gfs"]["status"], "provider_failure")
        self.assertTrue(demo["phases"]["outage"]["feeds"]["forecast.wind.gfs"]["retained_last_good"])
        self.assertEqual(demo["phases"]["outage"]["feeds"]["water.observed"]["status"], "stale")
        self.assertEqual(demo["phases"]["outage"]["feeds"]["water.forecast"]["status"], "fresh")
        self.assertEqual(demo["phases"]["recovery"]["summary"]["fresh"], 15)

    def test_scheduled_workflows_and_health_summary_integration(self) -> None:
        from scripts.health.check_sources import run_health_checks

        mon_wf = ROOT / ".github" / "workflows" / "forecast-monitor.yml"
        ref_wf = ROOT / ".github" / "workflows" / "forecast-refresh.yml"
        self.assertTrue(mon_wf.is_file(), f"Missing {mon_wf}")
        self.assertTrue(ref_wf.is_file(), f"Missing {ref_wf}")

        mon_text = mon_wf.read_text(encoding="utf-8")
        ref_text = ref_wf.read_text(encoding="utf-8")
        schedules = (ROOT / "deploy/railway/catalog/.railway/railway.ts").read_text(encoding="utf-8")
        for name, cron in (("forecast-monitor", "*/15 * * * *"),
                           ("forecast-refresh", "35 * * * *"),
                           ("catalog-health", "17 */6 * * *")):
            with self.subTest(job=name):
                self.assertIn(f'job("{name}", "{cron}"', schedules)
                workflow = (ROOT / ".github/workflows" / f"{name}.yml").read_text(encoding="utf-8")
                self.assertNotIn("schedule:", workflow)
                self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("simulate_outage", mon_text)
        self.assertIn("rollback_dataset", ref_text)
        self.assertLess(ref_text.index("unittest discover"), ref_text.index("forecast.cli refresh"))

        with tempfile.TemporaryDirectory() as tmp:
            fix_path = Path(tmp) / "fixture.json"
            fix_path.write_text(
                json.dumps(
                    {
                        "water.astronomical": {
                            "status_code": 200,
                            "body": {"predictions": [{"t": "2026-12-15 01:50", "v": "4.2"}]},
                        }
                    }
                ),
                encoding="utf-8",
            )
            out_path = Path(tmp) / "health.json"
            res = run_health_checks(
                index_path=ROOT / "releases" / "v1" / "index.json",
                matrix_path=ROOT / "migrations" / "v2" / "baseline" / "matrix.json",
                output_path=out_path,
                fixture_path=fix_path,
                now=datetime(2026, 12, 15, 1, 50, tzinfo=timezone.utc),
                dataset_filter="water.astronomical",
                operational_health_path=ROOT / "browser" / "data" / "operational-health.json",
            )
            self.assertIn("operational_summary", res)
            self.assertEqual(res["operational_summary"]["total_feeds"], 15)

    def test_check_upstream_false_partial_fixture_map_makes_no_network_calls(self) -> None:
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))
        run_dt = datetime.fromisoformat(idx["datasets"]["forecast.wind.gfs"]["run_time"].replace("Z", "+00:00"))
        now_dt = run_dt + timedelta(hours=6)
        partial_fixtures = {
            k: v for k, v in _healthy_api_fixtures(now_dt).items() if not k.startswith("forecast.")
        }
        with patch("forecast.monitor.urllib.request.urlopen", side_effect=AssertionError("Unexpected live network call")) as mock_open:
            rep = run_operational_monitor(
                forecasts_root=FORECASTS_ROOT,
                feed_filter="forecast.wind.gfs",
                fixture_map=partial_fixtures,
                check_upstream=False,
                now_dt=now_dt,
            )
            mock_open.assert_not_called()
        validate_health_report(rep)
        self.assertEqual(rep["summary"]["total_feeds"], 1)
        self.assertEqual(rep["summary"]["fresh"], 1)
        self.assertEqual(rep["feeds"]["forecast.wind.gfs"]["status"], "fresh")

        override_fixtures = {**partial_fixtures, "forecast.wind.gfs": {"status_code": 503}}
        with patch("forecast.monitor.urllib.request.urlopen", side_effect=AssertionError("Unexpected live network call")) as mock_open:
            fail_rep = run_operational_monitor(
                forecasts_root=FORECASTS_ROOT,
                feed_filter="forecast.wind.gfs",
                fixture_map=override_fixtures,
                check_upstream=False,
                now_dt=now_dt,
            )
            mock_open.assert_not_called()
        validate_health_report(fail_rep)
        self.assertEqual(fail_rep["feeds"]["forecast.wind.gfs"]["status"], "provider_failure")
        self.assertEqual(fail_rep["feeds"]["forecast.wind.gfs"]["http_status"], 503)


if __name__ == "__main__":
    unittest.main()
