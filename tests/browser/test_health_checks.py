"""Fixture-based tests for scripts/health/check_sources.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts.health.check_sources import (
    apply_overdue_status,
    is_approved_public_endpoint,
    is_safe_public_url,
    run_health_checks,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
INDEX_PATH = REPO_ROOT / "releases" / "v1" / "index.json"
MATRIX_PATH = REPO_ROOT / "browser" / "data" / "matrix.json"


class HealthCheckerTests(unittest.TestCase):
    def test_excludes_restricted_candidate_and_credentials(self) -> None:
        index_data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        checked_ids = {r["id"] for r in index_data["records"] if is_approved_public_endpoint(r)}
        self.assertEqual(len(checked_ids), 28)
        for rec in index_data["records"]:
            if rec["status"] != "approved" or rec["rights"]["access"] in ("restricted", "unknown"):
                self.assertNotIn(rec["id"], checked_ids)

        self.assertFalse(is_safe_public_url("https://user:pass@example.com/data"))
        self.assertFalse(is_safe_public_url("http://example.com/insecure"))
        self.assertFalse(is_safe_public_url("https://127.0.0.1/local"))
        self.assertTrue(is_safe_public_url("https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow"))

    def test_pvhm3_observed_stale_vs_forecast_fresh_and_all_states(self) -> None:
        now = datetime(2026, 12, 14, 22, 0, 0, tzinfo=timezone.utc)
        pvhm3_payload = {
            "observed": {
                "data": [
                    {"validTime": "2026-12-14T21:25:00Z", "primary": 4.12},  # 35 min old > 20 min limit -> stale!
                ]
            },
            "forecast": {
                "issuedTime": "2026-12-14T20:00:00Z",  # 2h old <= 6h limit -> fresh!
                "data": [
                    {"validTime": "2026-12-14T22:00:00Z", "primary": 4.35},
                ],
            },
        }
        fixtures = {
            "water.observed": {"status_code": 200, "body": pvhm3_payload},
            "water.forecast": {"status_code": 200, "body": pvhm3_payload},
            "wind.observed": {
                "status_code": 200,
                "body": {"properties": {"timestamp": "2026-12-14T21:45:00Z"}},  # 15 min old -> fresh
            },
            "wind.model": {"status_code": 200, "body": "{not-valid-json"},  # malformed -> failed
            "water.waves": {"status_code": 403, "error": "HTTP 403: Forbidden"},  # blocked -> failed
            "water.astronomical": {"status_code": 404, "error": "HTTP 404: Not Found"},  # missing -> failed
            "basemap.nautical": {"status_code": 200, "body": ""},  # reference reachable, NO freshness claim
            "law.bylaws-general": {"status_code": 404, "error": "HTTP 404: Not Found"},  # reference unreachable
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            fixture_path = tmp / "fixtures.json"
            out_path = tmp / "health.json"
            fixture_path.write_text(json.dumps(fixtures), encoding="utf-8")

            report = run_health_checks(
                index_path=INDEX_PATH,
                matrix_path=MATRIX_PATH if MATRIX_PATH.exists() else None,
                output_path=out_path,
                fixture_path=fixture_path,
                now=now,
            )

            ds = report["datasets"]
            # PVHM3 observed vs forecast evaluated independently
            self.assertEqual(ds["water.observed"]["status"], "stale")
            self.assertTrue(ds["water.observed"]["warning"])
            self.assertEqual(ds["water.observed"]["http_status"], 200)
            self.assertIn("water", ds["water.observed"]["affected_tools"])

            self.assertEqual(ds["water.forecast"]["status"], "fresh")
            self.assertFalse(ds["water.forecast"]["warning"])
            self.assertEqual(ds["water.forecast"]["http_status"], 200)

            # Fresh, malformed, blocked, missing
            self.assertEqual(ds["wind.observed"]["status"], "fresh")
            self.assertEqual(ds["wind.model"]["status"], "failed")
            self.assertIn("Malformed JSON", ds["wind.model"]["failure_reason"])
            self.assertEqual(ds["water.waves"]["status"], "failed")
            self.assertEqual(ds["water.astronomical"]["status"], "failed")

            # Reference link makes no freshness claim
            self.assertEqual(ds["basemap.nautical"]["status"], "reachable")
            self.assertFalse(ds["basemap.nautical"]["freshness_claim"])
            self.assertIsNone(ds["basemap.nautical"]["source_timestamp"])
            self.assertEqual(ds["law.bylaws-general"]["status"], "unreachable")

            # Subsequent failure preserves last_success from prior run
            fixtures["wind.observed"] = {"status_code": 503, "error": "HTTP 503: Unavailable"}
            fixture_path.write_text(json.dumps(fixtures), encoding="utf-8")
            later = datetime(2026, 12, 14, 23, 0, 0, tzinfo=timezone.utc)
            report2 = run_health_checks(
                index_path=INDEX_PATH,
                matrix_path=MATRIX_PATH if MATRIX_PATH.exists() else None,
                output_path=out_path,
                fixture_path=fixture_path,
                now=later,
            )
            self.assertEqual(report2["datasets"]["wind.observed"]["status"], "failed")
            self.assertEqual(report2["datasets"]["wind.observed"]["last_success"], "2026-12-14T22:00:00Z")

            # Overdue detection when scheduler hasn't run for > 12h
            way_later = datetime(2026, 12, 15, 18, 0, 0, tzinfo=timezone.utc)
            overdue_report = apply_overdue_status(report2, way_later)
            self.assertEqual(overdue_report["datasets"]["water.forecast"]["status"], "overdue")
            self.assertTrue(overdue_report["datasets"]["water.forecast"]["warning"])


if __name__ == "__main__":
    unittest.main()
