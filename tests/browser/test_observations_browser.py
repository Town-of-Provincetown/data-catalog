"""Tests for V4 catalog browser supplement integration, station views, DST/datum labels, and V1 parity (#146)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from browser.build import build_catalog_bundle
from forecast.monitor import evaluate_observation_suite

REPO_ROOT = Path(__file__).resolve().parents[2]
BROWSER_DIR = REPO_ROOT / "browser"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_temp_supplement(
    tmpdir: Path,
    *,
    supplement_id: str,
    status: str,
    selected_records: list[dict],
    publisher_revision: int = 1,
) -> Path:
    base_sha = _sha256_file(REPO_ROOT / "releases" / "v1" / "index.json")
    path = tmpdir / f"{supplement_id}.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "supplement_id": supplement_id,
                "edition": "2026-12-15.1",
                "base_release": "v1.0.0",
                "base_index_path": "releases/v1/index.json",
                "base_index_sha256": base_sha,
                "previous_version": None,
                "publisher_revision": publisher_revision,
                "reviewed_by": "Town Steward Fixture Test",
                "status": status,
                "selected_records": selected_records,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _record_entry(owner: str, rid: str, edition: str, status: str) -> dict:
    p = REPO_ROOT / "products" / owner / "records" / rid / f"{edition}.json"
    return {
        "id": rid,
        "edition": edition,
        "owner": owner,
        "status": status,
        "sha256": _sha256_file(p),
    }


class ObservationBrowserTests(unittest.TestCase):
    def test_v1_neither_supplement_and_usgs_weatherlink_both_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # Build observation health fixture
            now_dt = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)
            obs_health = evaluate_observation_suite(
                events_by_feed={
                    "water.observed-usgs-macmillan": {
                        "version": 1,
                        "feed_id": "water.observed-usgs-macmillan",
                        "dataset": "water.observed-usgs-macmillan",
                        "station": "usgs-macmillan",
                        "provider": "USGS",
                        "data_kind": "observation",
                        "synthetic": False,
                        "status": "fresh",
                        "warning": False,
                        "source_time": "2026-12-15T05:54:00Z",
                        "retrieved_at": "2026-12-15T05:55:00Z",
                        "last_attempt": "2026-12-15T05:55:00Z",
                        "last_success": "2026-12-15T05:55:00Z",
                        "next_expected_update": "2026-12-15T06:05:00Z",
                        "expires_at": "2026-12-15T06:14:00Z",
                        "age_seconds": 360,
                        "max_age_seconds": 1200,
                        "http_status": 200,
                        "retained_last_good": False,
                        "failure_reason": None,
                        "affected_consumers": ["water"],
                        "checks": {"upstream_ok": True},
                    }
                },
                now_dt=now_dt,
            )
            obs_health_path = tmp_path / "observation-health.json"
            obs_health_path.write_text(json.dumps(obs_health), encoding="utf-8")

            # Case 1: Neither supplement -> preserves exact V1 counts & creates disabled observations.json
            out_v1 = tmp_path / "out_v1"
            b_v1 = build_catalog_bundle(
                index_path=REPO_ROOT / "releases" / "v1" / "index.json",
                manifest_path=REPO_ROOT / "releases" / "v1" / "manifest.json",
                matrix_path=BROWSER_DIR / "data" / "matrix.json",
                ledger_path=REPO_ROOT / "migrations" / "v2" / "results" / "ledger.json",
                out_dir=out_v1,
            )
            self.assertEqual(b_v1["counts"]["logical_datasets"], 79)
            self.assertEqual(b_v1["counts"]["editions"], 80)
            obs_stub = json.loads((out_v1 / "observations.json").read_text(encoding="utf-8"))
            self.assertFalse(obs_stub["enabled"])
            self.assertEqual(obs_stub["stations"], [])

            # Case 2: USGS alone
            sup_usgs = _create_temp_supplement(
                tmp_path,
                supplement_id="test-usgs",
                status="draft",
                selected_records=[
                    _record_entry("water", "water.station-usgs-macmillan", "2026-12-15.1", "candidate"),
                    _record_entry("water", "water.observed-usgs-macmillan", "2026-12-15.1", "candidate"),
                ],
            )
            out_usgs = tmp_path / "out_usgs"
            build_catalog_bundle(
                out_dir=out_usgs,
                matrix_path=BROWSER_DIR / "data" / "matrix.json",
                supplement_paths=[sup_usgs],
                allow_draft_supplement=True,
                observation_health_path=obs_health_path,
            )
            obs_usgs = json.loads((out_usgs / "observations.json").read_text(encoding="utf-8"))
            self.assertEqual(len(obs_usgs["stations"]), 1)
            st_u = obs_usgs["stations"][0]
            self.assertEqual(st_u["station"], "usgs-macmillan")
            self.assertEqual(st_u["datum"], "NAVD88")
            self.assertTrue(st_u["candidate_only"])
            self.assertIsNone(st_u["api_links"]["latest"])
            self.assertIn("NAVD88", obs_usgs["datum_notes"]["usgs_navd88"])
            self.assertIn("MLLW", obs_usgs["datum_notes"]["noaa_mllw"])

            # Case 3: WeatherLink alone
            sup_wl = _create_temp_supplement(
                tmp_path,
                supplement_id="test-wl",
                status="draft",
                publisher_revision=2,
                selected_records=[
                    _record_entry("weather", "weather.station-harbor", "2026-12-15.1", "candidate"),
                    _record_entry("weather", "weather.observed-harbor", "2026-12-15.1", "candidate"),
                    _record_entry("weather", "weather.history-harbor", "2026-12-15.1", "candidate"),
                    _record_entry("weather", "weather.summary-harbor", "2026-12-15.1", "candidate"),
                ],
            )
            out_wl = tmp_path / "out_wl"
            build_catalog_bundle(
                out_dir=out_wl,
                matrix_path=BROWSER_DIR / "data" / "matrix.json",
                supplement_paths=[sup_wl],
                allow_draft_supplement=True,
            )
            obs_wl = json.loads((out_wl / "observations.json").read_text(encoding="utf-8"))
            self.assertEqual(len(obs_wl["stations"]), 1)
            st_w = obs_wl["stations"][0]
            self.assertEqual(st_w["station"], "harbor-weather")
            self.assertTrue(st_w["candidate_only"])
            self.assertEqual(set(st_w["linked_records"].keys()), {"station", "latest", "history", "summaries"})

            # Case 4: Both stations loaded + verify zero secrets/private keys leaked in generated bundles
            out_both = tmp_path / "out_both"
            b_both = build_catalog_bundle(
                out_dir=out_both,
                matrix_path=BROWSER_DIR / "data" / "matrix.json",
                supplement_paths=[sup_usgs, sup_wl],
                allow_draft_supplement=True,
                observation_health_path=obs_health_path,
            )
            obs_both = json.loads((out_both / "observations.json").read_text(encoding="utf-8"))
            self.assertEqual({s["station"] for s in obs_both["stations"]}, {"usgs-macmillan", "harbor-weather"})
            # Search kind labels distinguish observed, derived, predicted, forecast, simulated
            kinds = {r["kind_label"] for r in b_both["records"]}
            self.assertTrue({"observed", "derived", "predicted", "forecast"}.issubset(kinds))

            raw_json = (out_both / "observations.json").read_text(encoding="utf-8") + (out_both / "catalog.json").read_text(encoding="utf-8")
            for forbidden in ("battery_status", "rx_state", "api_secret", "/home/", "/Users/", "127.0.0.1"):
                self.assertNotIn(forbidden, raw_json)

    def test_approved_harbor_station_links_to_the_live_service(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            build_catalog_bundle(
                out_dir=out,
                matrix_path=BROWSER_DIR / "data" / "matrix.json",
                supplement_paths=[
                    REPO_ROOT / "releases/supplements/v6-weather-harbor-archive/2026-12-24.1.json",
                    REPO_ROOT / "releases/supplements/v7-weather-harbor-live/2026-12-24.1.json",
                ],
            )
            (station,) = json.loads((out / "observations.json").read_text(encoding="utf-8"))["stations"]
            self.assertFalse(station["candidate_only"])
            self.assertRegex(station["api_links"]["latest"], r"^https://[^/]+/v1/environment/stations/harbor-weather/latest$")
            self.assertIsNone(station["api_links"]["summaries"])

    def test_observations_js_live_readings(self) -> None:
        script = """
        const assert = require('node:assert/strict');
        const obs = require('./browser/observations.js');
        const at = '2026-12-24T03:35:00Z';
        const payload = { status: 'fresh', sensors: {
          outdoor: { observed_at: at, expires_at: '2026-12-24T03:50:00Z', values: { wind_from_deg_true: 359, temp_f: 51.44, solar_wm2: null, wind_gust_kt: 0 } },
          barometer: { observed_at: '2026-12-24T03:30:00Z', expires_at: '2026-12-24T03:45:00Z', values: { bar_absolute_inhg: 30.351 } },
        } };
        assert.deepEqual(obs.formatLatestReadings(payload).map((r) => r.text), ['N (359° true)', '0 kn', '51.4 °F', '30.35 inHg']);
        assert.deepEqual(obs.formatLatestReadings(null), []);
        const st = { max_age_seconds: 900, api_links: { latest: 'x' } };
        const health = obs.healthFromLatest(payload);
        assert.equal(obs.describeStationState(st, health, Date.parse('2026-12-24T03:40:00Z')).badge, 'fresh');
        // The barometer is out of date first, so the station is stale.
        assert.equal(obs.describeStationState(st, health, Date.parse('2026-12-24T03:46:00Z')).badge, 'stale');
        assert.equal(obs.describeStationState(st, { status: 'unreachable' }, 0).badge, 'failed');
        assert.equal(obs.describeStationState(st, obs.healthFromLatest({ sensors: {} }), 0).badge, 'failed');
        """
        subprocess.run(["node", "-e", script], cwd=REPO_ROOT, check=True)

    def test_observations_js_dst_age_gap_and_ui_hooks(self) -> None:
        # Execute browser/observations.js logic directly in Node to verify UTC/Eastern repeated fall-back hours,
        # read-time age non-renewal, private-key stripping, and offline/stale/partial/restricted state badges.
        node_script = """
        const assert = require('node:assert/strict');
        const obs = require('./browser/observations.js');

        // 1. Fall-back DST repeated 01:00 EDT (-04:00) vs 01:00 EST (-05:00)
        const tEdt = obs.formatUtcAndEastern('2026-11-01T05:30:00Z');
        const tEst = obs.formatUtcAndEastern('2026-11-01T06:30:00Z');
        assert.match(tEdt.eastern, /2026-11-01 01:30 EDT \\(-04:00\\)/);
        assert.match(tEst.eastern, /2026-11-01 01:30 EST \\(-05:00\\)/);

        // 2. Client-side read-time expiry evaluation without extending expires_at
        const nowFresh = Date.parse('2026-12-15T06:10:00Z');
        const nowExpired = Date.parse('2026-12-15T06:20:00Z');
        const f1 = obs.evaluateAgeAtReadTime('2026-12-15T05:54:00Z', '2026-12-15T06:14:00Z', 1200, nowFresh);
        const f2 = obs.evaluateAgeAtReadTime('2026-12-15T05:54:00Z', '2026-12-15T06:14:00Z', 1200, nowExpired);
        assert.equal(f1.stale, false);
        assert.equal(f2.stale, true);
        assert.equal(f2.expires_at, '2026-12-15T06:14:00Z');

        // 3. State classification: candidate, restricted, offline, partial, stale, fresh
        assert.equal(obs.describeStationState({ candidate_only: true }, null, nowFresh).badge, 'candidate');
        assert.equal(obs.describeStationState({ restricted: true }, null, nowFresh).badge, 'failed');
        assert.equal(obs.describeStationState({ candidate_only: false }, null, nowFresh).badge, 'unknown');
        assert.equal(obs.describeStationState({ candidate_only: false }, { status: 'provider_failure' }, nowFresh).badge, 'failed');
        assert.equal(obs.describeStationState({ candidate_only: false, max_age_seconds: 900 }, { status: 'partial', last_observation: '2026-12-15T06:05:00Z', expires_at: '2026-12-15T06:20:00Z' }, nowFresh).badge, 'stale');

        // 4. Scrub private fields & compute range gaps
        const formatted = obs.formatHistoryRows([
          { observed_at: '2026-11-01T05:00:00Z', quality: 'ok', values: { wind_speed_kt: 10, station_id: 'secret', battery_status: 3.1 } },
          { observed_at: '2026-11-01T05:15:00Z', quality: 'ok', values: { wind_speed_kt: 12 } }
        ], 300);
        assert.equal(formatted.rows[0].values.station_id, undefined);
        assert.equal(formatted.rows[0].values.battery_status, undefined);
        assert.equal(formatted.gaps.length, 1);
        assert.equal(formatted.gaps[0].missing_intervals, 2);
        """
        proc = subprocess.run(
            ["node", "-e", node_script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

        # Verify keyboard, mobile & station UI tokens present cleanly in browser/index.html & browser/app.js
        html = (BROWSER_DIR / "index.html").read_text(encoding="utf-8")
        js = (BROWSER_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="tab-stations"', html)
        self.assertIn('id="filter-kind"', html)
        self.assertIn('src="observations.js"', html)
        self.assertIn("ObservationsBrowser", js)
        self.assertIn("handleCardKeydown", js)


if __name__ == "__main__":
    unittest.main()
