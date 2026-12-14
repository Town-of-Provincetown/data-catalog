"""Synthetic contract tests for relay (#29): event time, freshness, reconnect, unknown asset, stale status."""

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELAY_DIR = Path(__file__).resolve().parent
RECORDS_DIR = RELAY_DIR / "records"
DEPS_PATH = ROOT / "inventory" / "relay" / "dependencies.json"

ALLOWED_STATUSES = {"good", "warning", "not_working", "alarm", "comm_lost", "unknown"}
SSE_RECONNECT_BACKOFF_MS = (3000, 6000, 15000, 30000)
HEARTBEAT_TIMEOUT_MS = 300_000


class SyntheticRelayState:
    def __init__(self, assets, timeout_ms=HEARTBEAT_TIMEOUT_MS):
        self.timeout_ms = timeout_ms
        self.assets = {
            a["asset_id"]: {
                "asset_id": a["asset_id"],
                "telemetry_mode": a["telemetry_mode"],
                "status": "good",
                "acknowledged": False,
                "manual_override": False,
                "last_heartbeat_ms": a["init_ms"],
                "updated_at_ms": a["init_ms"],
            }
            for a in assets
        }

    def ingest(self, asset_id, status, event_ms):
        if asset_id not in self.assets:
            return 404, {"error": "unknown asset"}
        if status not in ALLOWED_STATUSES:
            return 400, {"error": "invalid status"}
        st = self.assets[asset_id]
        st["status"] = status
        st["last_heartbeat_ms"] = event_ms
        st["updated_at_ms"] = event_ms
        if status == "good":
            st["acknowledged"] = False
        return 200, dict(st)

    def evaluate_watchdog(self, now_ms):
        changed = []
        for st in self.assets.values():
            if st["telemetry_mode"] not in ("auto", "hybrid"):
                continue
            if st["manual_override"] or st["status"] == "comm_lost":
                continue
            if now_ms - st["last_heartbeat_ms"] > self.timeout_ms:
                st["status"] = "comm_lost"
                st["acknowledged"] = False
                st["updated_at_ms"] = now_ms
                changed.append(st["asset_id"])
        return changed


def next_reconnect_delay_ms(attempt_index):
    idx = min(max(0, attempt_index), len(SSE_RECONNECT_BACKOFF_MS) - 1)
    return SSE_RECONNECT_BACKOFF_MS[idx]


def is_status_stale(updated_at_ms, now_ms, max_age_ms=HEARTBEAT_TIMEOUT_MS):
    return (now_ms - updated_at_ms) > max_age_ms


class TestRelaySurvey(unittest.TestCase):
    def test_record_metadata_and_dependencies(self):
        deps = json.loads(DEPS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(deps["consumer"], "relay")
        self.assertEqual(
            deps["reads"],
            [{"id": "infrastructure.asset-registry", "edition": "2026-12-14.1"}],
        )
        rec = json.loads((RECORDS_DIR / "operations.asset-status" / "2026-12-14.1.json").read_text(encoding="utf-8"))
        self.assertEqual(rec["id"], "operations.asset-status")
        self.assertEqual(rec["edition"], "2026-12-14.1")
        self.assertEqual(rec["consumers"], ["relay", "pack"])
        self.assertEqual(rec["distribution"]["kind"], "metadata")
        self.assertEqual(rec["rights"]["access"], "restricted")
        self.assertNotIn("observed_at", rec["time"])

    def test_event_time_freshness_and_stale_watchdog(self):
        t0 = int(datetime(2026, 12, 14, 18, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        relay = SyntheticRelayState([
            {"asset_id": "synthetic-panel-01", "telemetry_mode": "auto", "init_ms": t0},
            {"asset_id": "synthetic-valve-01", "telemetry_mode": "manual", "init_ms": t0},
        ])
        # Event time update within freshness window
        code, st = relay.ingest("synthetic-panel-01", "warning", t0 + 60_000)
        self.assertEqual(code, 200)
        self.assertEqual(st["status"], "warning")
        self.assertFalse(is_status_stale(st["updated_at_ms"], t0 + 360_000))

        # Exactly at 300s boundary: not yet stale (> timeout required)
        self.assertEqual(relay.evaluate_watchdog(t0 + 360_000), [])
        self.assertEqual(relay.assets["synthetic-panel-01"]["status"], "warning")

        # Past 300s freshness threshold: auto asset transitions to comm_lost, manual stays good
        self.assertTrue(is_status_stale(st["updated_at_ms"], t0 + 360_001))
        changed = relay.evaluate_watchdog(t0 + 360_001)
        self.assertEqual(changed, ["synthetic-panel-01"])
        self.assertEqual(relay.assets["synthetic-panel-01"]["status"], "comm_lost")
        self.assertEqual(relay.assets["synthetic-valve-01"]["status"], "good")

        # Heartbeat recovery restores status and clears stale flag
        code, recovered = relay.ingest("synthetic-panel-01", "good", t0 + 400_000)
        self.assertEqual(code, 200)
        self.assertEqual(recovered["status"], "good")
        self.assertFalse(is_status_stale(recovered["updated_at_ms"], t0 + 410_000))

    def test_unknown_asset_rejected_and_reconnect_backoff(self):
        t0 = int(datetime(2026, 12, 14, 18, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        relay = SyntheticRelayState([
            {"asset_id": "synthetic-panel-01", "telemetry_mode": "auto", "init_ms": t0},
        ])
        code, err = relay.ingest("unknown-asset-999", "alarm", t0 + 1000)
        self.assertEqual(code, 404)
        self.assertEqual(err["error"], "unknown asset")
        self.assertEqual(
            [next_reconnect_delay_ms(i) for i in range(6)],
            [3000, 6000, 15000, 30000, 30000, 30000],
        )


if __name__ == "__main__":
    unittest.main()
