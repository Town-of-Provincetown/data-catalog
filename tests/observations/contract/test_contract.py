"""Offline conformance tests for the V4 observation format and store contract (#138)."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from observations.contract import (
    MemoryObservationStore,
    check_freshness,
    davis_epoch_to_utc,
    davis_interval_to_window,
    decode_cursor,
    encode_cursor,
    filter_permitted_fields,
    half_open_to_usgs_inclusive,
    make_error,
    usgs_inclusive_to_half_open,
    utc_to_davis_epoch,
    validate_health_event,
    validate_history_response,
    validate_observation,
    validate_station,
    validate_summary,
)

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "observations" / "fixtures"


def _load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class ObservationContractTests(unittest.TestCase):
    def test_station_discovery_fixtures_validate(self) -> None:
        stations = _load("station_discovery.json")
        for key, station in stations.items():
            with self.subTest(station=key):
                validate_station(station)
                self.assertEqual(station["links"]["self"], f"/v1/environment/stations/{station['station']}")

    def test_usgs_and_weatherlink_fixtures_and_store_round_trip(self) -> None:
        usgs = _load("usgs_samples.json")["records"]
        wl = _load("weatherlink_samples.json")["records"]

        for row in usgs + wl:
            validate_observation(row, allow_synthetic=True)

        # Zero and negative tide heights + revision replacement + retry invariance
        store = MemoryObservationStore(mode="test")
        res1 = store.put_batch(usgs[:2], expected_units={"gage_height_ft_navd88": "ft"})
        self.assertEqual(res1["inserted"], 2)
        self.assertEqual(res1["revised"], 0)

        # Retry identical content with newer retrieved_at must count unchanged
        retry_row = dict(usgs[0], retrieved_at="2026-11-01T05:10:00Z")
        res_retry = store.put_batch([retry_row])
        self.assertEqual(res_retry["unchanged"], 1)
        self.assertEqual(res_retry["revised"], 0)

        # Revised reading (Provisional -> Approved, -0.42 -> -0.39) updates accepted & triggers affected range
        res_rev = store.put_batch([usgs[2]])
        self.assertEqual(res_rev["revised"], 1)
        self.assertEqual(res_rev["affected_ranges"][0]["min_observed_at"], "2026-11-01T06:00:00Z")

        # Stale older revision must NOT replace newer approved reading
        stale_rev = dict(usgs[1], values={"gage_height_ft_navd88": -0.50})
        res_stale = store.put_batch([stale_rev])
        self.assertEqual(res_stale["unchanged"], 1)

        # Simultaneous current & archive at same timestamp both survive ingestion
        res_wl = store.put_batch(wl)
        self.assertEqual(res_wl["inserted"], 3)
        page_example = store.range(
            station="example",
            start="2025-12-31T23:59:59Z",
            end="2026-01-01T00:00:00Z",
        )
        self.assertEqual(len(page_example["rows"]), 2)
        self.assertEqual({r["kind"] for r in page_example["rows"]}, {"current", "archive"})

        # (start, end] excludes exact start and includes exact end, with pagination
        p1 = store.range(
            station="usgs-macmillan",
            start="2026-11-01T04:59:59Z",
            end="2026-11-01T06:00:00Z",
            limit=1,
            expected_step_seconds=360,
        )
        self.assertEqual(len(p1["rows"]), 1)
        self.assertEqual(p1["rows"][0]["observed_at"], "2026-11-01T05:00:00Z")
        self.assertEqual(p1["rows"][0]["values"]["gage_height_ft_navd88"], 0.0)
        self.assertIsNotNone(p1["next_cursor"])

        p2 = store.range(
            station="usgs-macmillan",
            start="2026-11-01T04:59:59Z",
            end="2026-11-01T06:00:00Z",
            cursor=p1["next_cursor"],
            limit=1,
            expected_step_seconds=360,
        )
        self.assertEqual(len(p2["rows"]), 1)
        self.assertEqual(p2["rows"][0]["values"]["gage_height_ft_navd88"], -0.39)
        self.assertIsNone(p2["next_cursor"])
        self.assertEqual(len(p2["coverage"]["gaps"]), 1)

        # Non-synthetic history response validation rejects synthetic fixtures in live context
        history_payload = {
            "version": 1,
            "station": "usgs-macmillan",
            "dataset": "water.history-usgs-macmillan",
            "edition": "2026-12-15.1",
            "window": {
                "start": "2026-11-01T04:59:59Z",
                "end": "2026-11-01T06:00:00Z",
                "semantics": "(start, end]",
                "timezone_display": "America/New_York",
            },
            "rows": [dict(r, synthetic=False) for r in p1["rows"] + p2["rows"]],
            "next_cursor": None,
            "coverage": p2["coverage"],
            "freshness": {
                "evaluated_at": "2026-11-01T06:05:00Z",
                "status": "fresh",
                "age_seconds": 300,
                "expires_at": "2026-11-01T06:20:00Z",
                "upstream_offline": False,
            },
            "access": "public",
            "attribution": "U.S. Geological Survey (USGS) via Town of Provincetown",
        }
        validate_history_response(history_payload, allow_synthetic=False)

    def test_negative_cases_and_live_safety(self) -> None:
        invalid = _load("invalid_samples.json")
        with self.assertRaisesRegex(ValueError, "Unit mismatch"):
            validate_observation(
                invalid["mismatched_unit"],
                allow_synthetic=True,
                expected_units={"gage_height_ft_navd88": "ft"},
            )
        live_store = MemoryObservationStore(mode="live")
        with self.assertRaisesRegex(ValueError, "Synthetic"):
            live_store.put_batch([invalid["simulation_as_live"]])
        with self.assertRaises(ValueError):
            validate_observation(invalid["non_utc_timestamp"], allow_synthetic=True)

        stale = check_freshness(
            invalid["stale_observation"]["observed_at"],
            now=datetime(2026, 12, 15, 4, 30, 0, tzinfo=timezone.utc),
            expires_at=invalid["stale_observation"]["expires_at"],
            max_age_seconds=1200,
        )
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["age_seconds"], 1800)

        # Public field filtering strips non-allowlisted fields
        filtered = filter_permitted_fields(
            {
                "version": 1,
                "station": "harbor-weather",
                "sensor": "outdoor",
                "source": "weatherlink",
                "kind": "current",
                "observed_at": "2026-01-01T00:00:00Z",
                "retrieved_at": "2026-01-01T00:01:00Z",
                "interval_s": 0,
                "values": {"wind_speed_kt": 10, "battery_volts": 3.7, "tx_id": 1},
                "units": {"wind_speed_kt": "kn", "battery_volts": "V"},
                "quality": "ok",
                "synthetic": True,
            },
            allowed_fields=["wind_speed_kt"],
        )
        self.assertEqual(filtered["values"], {"wind_speed_kt": 10})
        self.assertEqual(filtered["units"], {"wind_speed_kt": "kn"})

    def test_window_conversions_cursors_summaries_health_and_errors(self) -> None:
        start_excl, end_incl = usgs_inclusive_to_half_open("2018-01-04T15:00:00Z", "2018-01-04T18:00:00Z")
        self.assertEqual(start_excl, "2018-01-04T14:59:59.999Z")
        self.assertEqual(end_incl, "2018-01-04T18:00:00Z")
        self.assertEqual(
            half_open_to_usgs_inclusive(start_excl, end_incl),
            ("2018-01-04T15:00:00Z", "2018-01-04T18:00:00Z"),
        )

        self.assertEqual(
            davis_interval_to_window("2026-01-01T00:05:00Z", 300),
            ("2026-01-01T00:00:00Z", "2026-01-01T00:05:00Z"),
        )
        epoch = utc_to_davis_epoch("2026-01-01T00:05:00Z")
        self.assertEqual(davis_epoch_to_utc(epoch), "2026-01-01T00:05:00Z")

        cur = encode_cursor("2026-11-01T05:00:00Z", "gage_height", "current", 0)
        self.assertEqual(decode_cursor(cur), ("2026-11-01T05:00:00Z", "gage_height", "current", 0))

        validate_summary(
            {
                "version": 1,
                "dataset": "water.summary-usgs-macmillan",
                "edition": "2026-12-15.1",
                "parent_edition": "2026-12-15.1",
                "calculation_version": "usgs-summary-v1",
                "station": "usgs-macmillan",
                "source": "usgs",
                "period_kind": "daily",
                "period_label_eastern": "2026-11-01",
                "window_start_utc": "2026-11-01T04:00:00Z",
                "window_end_utc": "2026-11-02T05:00:00Z",
                "metrics": {"max_ft_navd88": 5.12, "min_ft_navd88": -0.39},
                "units": {"max_ft_navd88": "ft", "min_ft_navd88": "ft"},
                "vertical_reference": {"datum": "NAVD88", "epoch": None, "units": "ft", "positive": "up"},
                "coverage": {"observed_count": 248, "expected_count": 250},
                "gaps": [],
                "quality": "provisional",
                "input_revisions": {"history_edition": "2026-12-15.1"},
                "withheld": False,
                "withheld_reason": None,
                "synthetic": True,
                "attribution": "U.S. Geological Survey (USGS) via Town of Provincetown",
            }
        )
        validate_health_event(
            {
                "version": 1,
                "feed_id": "water.observed-usgs-macmillan",
                "dataset": "water.observed-usgs-macmillan",
                "station": "usgs-macmillan",
                "provider": "USGS NWIS OGC API",
                "data_kind": "observation",
                "synthetic": False,
                "status": "fresh",
                "warning": False,
                "source_time": "2026-12-15T05:30:00Z",
                "retrieved_at": "2026-12-15T05:35:00Z",
                "provider_revised_at": "2026-12-15T05:34:49Z",
                "last_attempt": "2026-12-15T05:35:00Z",
                "last_success": "2026-12-15T05:35:00Z",
                "next_expected_update": "2026-12-15T05:45:00Z",
                "expires_at": "2026-12-15T05:50:00Z",
                "age_seconds": 300,
                "max_age_seconds": 1200,
                "http_status": 200,
                "retained_last_good": False,
                "failure_reason": None,
                "affected_consumers": ["water"],
                "checks": {"unit_ok": True, "station_ok": True},
            }
        )
        err = make_error("restricted_dataset", "Restricted data is not available via public API", 403)
        self.assertEqual(err["error"]["status"], 403)


if __name__ == "__main__":
    unittest.main()
