"""Tests for V4 observation health monitoring, persisted event evaluation, and V3 integration (#145)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from forecast.monitor import (
    DEFAULT_OBS_POLICY_PATH,
    build_combined_health_summary,
    evaluate_observation_suite,
    run_operational_monitor,
    validate_observation_health_report,
)
from observations.contract import validate_health_event
from observations.storage import MemoryObservationArchiveStore

ROOT = Path(__file__).resolve().parents[3]
FORECASTS_ROOT = ROOT / "browser" / "data" / "forecasts"


def _collector_event(
    feed_id: str,
    station: str,
    dataset: str,
    now_dt: datetime,
    *,
    status: str = "fresh",
    obs_age_s: int = 120,
    max_age_s: int = 1200,
    attempt_lag_s: int = 10,
    http_status: int | None = 200,
    retained_last_good: bool = False,
    failure_reason: str | None = None,
    sensor_health: dict | None = None,
    checks: dict | None = None,
    synthetic: bool = False,
) -> dict:
    obs_dt = now_dt - timedelta(seconds=obs_age_s)
    att_dt = now_dt - timedelta(seconds=attempt_lag_s)
    exp_dt = obs_dt + timedelta(seconds=max_age_s)
    ev = {
        "version": 1,
        "feed_id": feed_id,
        "dataset": dataset,
        "station": station,
        "provider": "USGS" if station == "usgs-macmillan" else "Davis WeatherLink",
        "data_kind": "observation",
        "synthetic": synthetic,
        "status": status,
        "warning": status != "fresh",
        "source_time": obs_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "retrieved_at": att_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "provider_revised_at": obs_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_attempt": att_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_success": att_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if status in ("fresh", "partial", "stale") else (att_dt - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "next_expected_update": (att_dt + timedelta(seconds=300 if "weather" in feed_id else 600)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expires_at": exp_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "age_seconds": max(0, obs_age_s),
        "max_age_seconds": max_age_s,
        "http_status": http_status,
        "retained_last_good": retained_last_good,
        "failure_reason": failure_reason,
        "affected_consumers": ["water" if "usgs" in station else "weather"],
        "checks": checks or {"upstream_ok": status in ("fresh", "partial"), "store_persisted": True},
    }
    if sensor_health is not None:
        ev["sensor_health"] = sensor_health
    if not synthetic:
        validate_health_event(ev)
    return ev


class ObservationMonitoringTests(unittest.TestCase):
    def test_zero_upstream_calls_partial_sensors_expiry_and_dynamic_totals(self) -> None:
        now_dt = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)
        store = MemoryObservationArchiveStore(mode="live")

        usgs_ev = _collector_event(
            "water.observed-usgs-macmillan",
            "usgs-macmillan",
            "water.observed-usgs-macmillan",
            now_dt,
            obs_age_s=240,
            max_age_s=1200,
        )
        wl_partial_ev = _collector_event(
            "weather.observed-harbor",
            "harbor-weather",
            "weather.observed-harbor",
            now_dt,
            status="partial",
            obs_age_s=180,
            max_age_s=900,
            sensor_health={
                "outdoor": {
                    "status": "fresh",
                    "observed_at": (now_dt - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "expires_at": (now_dt + timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "age_seconds": 180,
                },
                "barometer": {
                    "status": "missing",
                    "observed_at": None,
                    "expires_at": None,
                    "age_seconds": None,
                },
            },
        )
        store.record_health_event(usgs_ev)
        store.record_health_event(wl_partial_ev)

        # 1. Default enabled set (USGS only -> total_feeds=1); zero upstream HTTP calls
        obs_usgs_only = evaluate_observation_suite(store=store, now_dt=now_dt)
        validate_observation_health_report(obs_usgs_only)
        self.assertEqual(obs_usgs_only["summary"]["total_feeds"], 1)
        self.assertEqual(obs_usgs_only["feeds"]["water.observed-usgs-macmillan"]["status"], "fresh")
        self.assertFalse(obs_usgs_only["feeds"]["water.observed-usgs-macmillan"]["checks"]["upstream_called"])

        # 2. Both enabled dynamically -> total_feeds=2, WeatherLink reports partial without hiding outdoor
        obs_both = evaluate_observation_suite(
            store=store,
            now_dt=now_dt,
            enabled_overrides={"weather.observed-harbor": True},
        )
        validate_observation_health_report(obs_both)
        self.assertEqual(obs_both["summary"]["total_feeds"], 2)
        self.assertEqual(obs_both["summary"]["partial"], 1)
        self.assertEqual(obs_both["feeds"]["weather.observed-harbor"]["status"], "partial")

        # 3. Cache expires BETWEEN sweeps (evaluate 16 minutes later without collector writing new event)
        # WeatherLink expires at +12m (status overdue because attempt > 600s + stale sensor); check retained expiry unchanged
        later_dt = now_dt + timedelta(minutes=16)
        stale_between = evaluate_observation_suite(
            events_by_feed={
                "water.observed-usgs-macmillan": _collector_event(
                    "water.observed-usgs-macmillan",
                    "usgs-macmillan",
                    "water.observed-usgs-macmillan",
                    now_dt,
                    obs_age_s=900, # observed 15m before now_dt -> 31m old at later_dt
                    max_age_s=1200,
                    attempt_lag_s=-600, # swept at +10m so not overdue yet
                )
            },
            now_dt=later_dt,
        )
        usgs_entry = stale_between["feeds"]["water.observed-usgs-macmillan"]
        self.assertEqual(usgs_entry["status"], "stale")
        self.assertTrue(usgs_entry["retained_data"])
        self.assertIn("Stale despite HTTP 200", usgs_entry["failure_reason"])

        # 4. Combine V3 (15 feeds) + V4 (2 feeds) -> dynamic total 17
        v3_base = run_operational_monitor(
            forecasts_root=FORECASTS_ROOT,
            fixture_map={
                "https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow": {"status_code": 503, "error": "down"},
                "water.astronomical": {"status_code": 503, "error": "down"},
                "wind.observed": {"status_code": 503, "error": "down"},
            },
            check_upstream=False,
            now_dt=datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc),
        )
        combined = build_combined_health_summary(v3_base, obs_both)
        self.assertEqual(combined["v3_feeds"], 15)
        self.assertEqual(combined["observation_feeds"], 2)
        self.assertEqual(combined["total_feeds"], 17)

    def test_fault_modes_redaction_and_preview_publish_block(self) -> None:
        now_dt = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc)
        baseline = evaluate_observation_suite(
            events_by_feed={
                "water.observed-usgs-macmillan": _collector_event(
                    "water.observed-usgs-macmillan",
                    "usgs-macmillan",
                    "water.observed-usgs-macmillan",
                    now_dt,
                ),
                "weather.observed-harbor": _collector_event(
                    "weather.observed-harbor",
                    "harbor-weather",
                    "weather.observed-harbor",
                    now_dt,
                    max_age_s=900,
                ),
            },
            now_dt=now_dt,
            enabled_overrides={"weather.observed-harbor": True},
        )

        # A. 429 rate limiting, malformed payload, missed cron run, clock skew, blocked corrections, restricted telemetry scrub
        faults = evaluate_observation_suite(
            events_by_feed={
                "water.observed-usgs-macmillan": _collector_event(
                    "water.observed-usgs-macmillan",
                    "usgs-macmillan",
                    "water.observed-usgs-macmillan",
                    now_dt + timedelta(minutes=10),
                    status="provider_failure",
                    http_status=429,
                    retained_last_good=True,
                    failure_reason="429 too many requests from postgresql://obs_write:pw@host:5432/db",
                ),
                "weather.observed-harbor": {
                    **_collector_event(
                        "weather.observed-harbor",
                        "harbor-weather",
                        "weather.observed-harbor",
                        now_dt + timedelta(minutes=10),
                        max_age_s=900,
                        checks={"correction_blocked": True, "payload_valid": True},
                    ),
                    "station_id": "secret-davis-station-id",
                    "battery_status": 3.2,
                },
            },
            now_dt=now_dt + timedelta(minutes=10),
            enabled_overrides={"weather.observed-harbor": True},
            previous_report=baseline,
        )
        usgs_f = faults["feeds"]["water.observed-usgs-macmillan"]
        wl_f = faults["feeds"]["weather.observed-harbor"]
        self.assertEqual(usgs_f["status"], "provider_failure")
        self.assertTrue(usgs_f["checks"]["rate_limited"])
        self.assertIn("[REDACTED]", usgs_f["failure_reason"])
        self.assertNotIn("pw@host", usgs_f["failure_reason"])
        self.assertTrue(wl_f["checks"]["blocked_corrections"])
        self.assertTrue(wl_f["warning"])
        self.assertNotIn("station_id", wl_f)
        self.assertNotIn("battery_status", wl_f)

        # B. Missed cron run -> overdue while retaining last good observation & expiry
        overdue = evaluate_observation_suite(
            events_by_feed=None,
            previous_report=baseline,
            now_dt=now_dt + timedelta(minutes=30),
            enabled_overrides={"weather.observed-harbor": True},
        )
        self.assertEqual(overdue["feeds"]["water.observed-usgs-macmillan"]["status"], "overdue")
        self.assertTrue(overdue["feeds"]["water.observed-usgs-macmillan"]["retained_data"])
        self.assertEqual(
            overdue["feeds"]["water.observed-usgs-macmillan"]["expires_at"],
            baseline["feeds"]["water.observed-usgs-macmillan"]["expires_at"],
        )

        # C. Clock skew & simulation rejection & preview publish guard
        skew = evaluate_observation_suite(
            events_by_feed={
                "water.observed-usgs-macmillan": _collector_event(
                    "water.observed-usgs-macmillan",
                    "usgs-macmillan",
                    "water.observed-usgs-macmillan",
                    now_dt,
                    obs_age_s=-900, # +15 min future (> +300s limit)
                )
            },
            now_dt=now_dt,
            previous_report=baseline,
        )
        self.assertEqual(skew["feeds"]["water.observed-usgs-macmillan"]["status"], "missing_data")
        self.assertIn("Clock skew rejected", skew["feeds"]["water.observed-usgs-macmillan"]["failure_reason"])

        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "obs-health.json"
            with self.assertRaises(PermissionError):
                evaluate_observation_suite(
                    now_dt=now_dt,
                    output_path=out_file,
                    is_preview=True,
                )
            with self.assertRaises(PermissionError):
                evaluate_observation_suite(
                    now_dt=now_dt,
                    output_path=out_file,
                    is_simulation=True,
                )
            self.assertFalse(out_file.exists())

            # Operational non-preview run writes validated output cleanly, then recovery clears warnings
            rec = evaluate_observation_suite(
                events_by_feed={
                    "water.observed-usgs-macmillan": _collector_event(
                        "water.observed-usgs-macmillan",
                        "usgs-macmillan",
                        "water.observed-usgs-macmillan",
                        now_dt + timedelta(minutes=35),
                    )
                },
                now_dt=now_dt + timedelta(minutes=35),
                previous_report=overdue,
                output_path=out_file,
            )
            self.assertTrue(out_file.is_file())
            self.assertEqual(rec["summary"]["fresh"], 1)
            self.assertEqual(rec["summary"]["warnings"], 0)


if __name__ == "__main__":
    unittest.main()
