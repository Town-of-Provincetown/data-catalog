"""Tests for USGS daily observed extrema & range summaries (#151)."""

from __future__ import annotations

import json
import os
import unittest
from datetime import date, datetime, timedelta, timezone

from observations.api.app import ObservationAPI
from observations.api.handlers import DatasetPolicy
from observations.providers.usgs.current import register_usgs_api_station
from observations.providers.usgs.history import backfill_usgs_history
from observations.providers.usgs.summaries import (
    compute_daily_usgs_summary,
    eastern_day_utc_bounds,
    rebuild_pending_invalidations,
    rebuild_usgs_summaries,
)
from observations.storage.memory_store import MemoryObservationArchiveStore
from products.water.usgs import USGS_SERIES_ID, USGS_SITE_ID


def _arch_row(obs_iso: str, val: float, *, approval: str = "Approved", revision_id: int = 1, last_mod: str | None = None) -> dict:
    return {
        "version": 1,
        "dataset": "water.history-usgs-macmillan",
        "edition": "2026-12-15.1",
        "station": "usgs-macmillan",
        "sensor": "gage_height",
        "source": "usgs",
        "series": USGS_SERIES_ID,
        "statistic": "00011",
        "kind": "archive",
        "observed_at": obs_iso,
        "window_start_at": None,
        "window_end_at": None,
        "interval_s": 0,
        "retrieved_at": "2026-12-15T06:00:00Z",
        "provider_revised_at": last_mod or obs_iso,
        "expires_at": None,
        "values": {"gage_height_ft_navd88": val},
        "units": {"gage_height_ft_navd88": "ft"},
        "vertical_reference": {"datum": "NAVD88", "epoch": None, "units": "ft", "positive": "up"},
        "quality": "provisional" if approval == "Provisional" else "approved",
        "approval_status": approval,
        "qualifier": None,
        "permitted_fields": ["gage_height_ft_navd88"],
        "attribution": "U.S. Geological Survey (USGS) National Water Information System, via Town of Provincetown",
        "mapping_version": "usgs-v1",
        "revision_id": revision_id,
        "withdrawn": False,
        "synthetic": False,
    }


def _gen_series(start_dt: datetime, end_dt: datetime, step_s: int, values_fn, *, approval: str = "Approved") -> list[dict]:
    out = []
    cur = start_dt
    idx = 0
    while cur < end_dt:
        iso = cur.strftime("%Y-%m-%dT%H:%M:%SZ")
        out.append(_arch_row(iso, values_fn(idx, cur), approval=approval))
        cur += timedelta(seconds=step_s)
        idx += 1
    return out


class UsgsSummariesTests(unittest.TestCase):
    def test_hand_calculated_negative_zero_ties_sparse_withheld_and_empty_day(self) -> None:
        # Full 15-min day 2025-01-15 with negative (-2.5), zero (0.0), tied maxima (3.75 at index 10 and 50), tied minima (-2.5 at 2 and 60)
        _, s_dt, e_dt = eastern_day_utc_bounds("2025-01-15")
        def _val(i: int, _dt: datetime) -> float:
            if i in (2, 60):
                return -2.5
            if i == 20:
                return 0.0
            if i in (10, 50):
                return 3.75
            return 1.25
        rows = _gen_series(s_dt, e_dt, 900, _val)
        summary = compute_daily_usgs_summary(rows, eastern_date="2025-01-15", history_edition="2026-12-15.1")
        self.assertFalse(summary["withheld"])
        self.assertEqual(summary["quality"], "ok")
        self.assertEqual(summary["coverage"]["expected_count"], 96)
        self.assertEqual(summary["coverage"]["observed_count"], 96)
        self.assertEqual(summary["metrics"]["max_ft_navd88"], 3.75)
        self.assertEqual(summary["metrics"]["min_ft_navd88"], -2.5)
        self.assertEqual(summary["metrics"]["observed_range_ft"], 6.25)
        self.assertEqual(len(summary["metrics"]["max_ties_utc"]), 2)
        self.assertEqual(len(summary["metrics"]["min_ties_utc"]), 2)
        self.assertEqual(summary["metrics"]["max_observed_at_utc"], summary["metrics"]["max_ties_utc"][0])
        self.assertEqual(summary["vertical_reference"]["datum"], "NAVD88")

        # Sparse day missing high tide peak (<50% coverage -> withheld)
        sparse = compute_daily_usgs_summary(rows[:30], eastern_date="2025-01-15", history_edition="2026-12-15.1")
        self.assertTrue(sparse["withheld"])
        self.assertEqual(sparse["quality"], "withheld")
        self.assertIsNone(sparse["metrics"]["max_ft_navd88"])
        self.assertIsNone(sparse["metrics"]["min_ft_navd88"])
        self.assertIsNone(sparse["metrics"]["observed_range_ft"])
        self.assertIn("insufficient_coverage", sparse["withheld_reason"])

        # Empty day -> withheld
        empty = compute_daily_usgs_summary([], eastern_date="2025-01-16", history_edition="2026-12-15.1")
        self.assertTrue(empty["withheld"])
        self.assertIn("empty_day", empty["withheld_reason"])

    def test_dst_transitions_and_cadence_shift_day(self) -> None:
        # 1. Spring forward 2026-03-08 (23 hours, 15m -> 92 expected samples)
        _, sf_s, sf_e = eastern_day_utc_bounds("2026-03-08")
        sf_rows = _gen_series(sf_s, sf_e, 900, lambda i, _dt: -0.5 + (i % 4) * 0.5)
        sf_sum = compute_daily_usgs_summary(sf_rows, eastern_date="2026-03-08", history_edition="2026-12-15.1")
        self.assertEqual(sf_sum["coverage"]["duration_hours"], 23.0)
        self.assertEqual(sf_sum["coverage"]["expected_count"], 92)
        self.assertEqual(sf_sum["coverage"]["observed_count"], 92)
        self.assertFalse(sf_sum["coverage"]["has_gaps"])

        # 2. Fall back 2026-11-01 (25 hours, 6m -> 250 expected samples; repeated 01:00 hour EDT->EST)
        _, fb_s, fb_e = eastern_day_utc_bounds("2026-11-01")
        fb_rows = _gen_series(
            fb_s,
            fb_e,
            360,
            lambda _i, dt: 4.9 if dt == datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc) else 0.0,
            approval="Provisional",
        )
        fb_sum = compute_daily_usgs_summary(fb_rows, eastern_date="2026-11-01", history_edition="2026-12-15.1")
        self.assertEqual(fb_sum["coverage"]["duration_hours"], 25.0)
        self.assertEqual(fb_sum["coverage"]["expected_count"], 250)
        self.assertEqual(fb_sum["coverage"]["observed_count"], 250)
        self.assertEqual(fb_sum["metrics"]["max_ft_navd88"], 4.9)
        self.assertEqual(fb_sum["metrics"]["max_observed_at_utc"], "2026-11-01T06:30:00Z")
        self.assertEqual(fb_sum["quality"], "provisional")

        # 3. Cadence shift day 2026-10-27 (900s before 19:06Z -> 360s from 19:06Z)
        _, cs_s, cs_e = eastern_day_utc_bounds("2026-10-27")
        shift_dt = datetime(2026, 10, 27, 19, 6, tzinfo=timezone.utc)
        cs_rows = _gen_series(cs_s, datetime(2026, 10, 27, 14, 45, tzinfo=timezone.utc), 900, lambda i, _d: float(i % 3))
        cs_rows.extend(_gen_series(shift_dt, cs_e, 360, lambda i, _d: float(i % 5) - 1.0, approval="Provisional"))
        cs_sum = compute_daily_usgs_summary(cs_rows, eastern_date="2026-10-27", history_edition="2026-12-15.1")
        self.assertIsNotNone(cs_sum["coverage"]["cadence_transition"])
        self.assertEqual(cs_sum["metrics"]["min_ft_navd88"], -1.0)
        self.assertEqual(cs_sum["metrics"]["max_ft_navd88"], 3.0)
        self.assertTrue(cs_sum["coverage"]["has_gaps"])

    def test_invalidation_rebuild_on_corrected_reading_and_paginated_reproducibility(self) -> None:
        store = MemoryObservationArchiveStore(mode="live")
        _, d_s, d_e = eastern_day_utc_bounds("2026-11-02")
        batch = _gen_series(d_s, d_e, 360, lambda i, _d: 1.0 + (i % 10) * 0.1, approval="Provisional")
        store.put_batch(batch)
        store.mark_invalidated([inv["invalidation_id"] for inv in store.pending_invalidations()])

        # Compare page_size=5 vs page_size=500 -> exact bit-for-bit equality
        s_small = rebuild_usgs_summaries(
            store, start_date="2026-11-02", end_date="2026-11-02", history_edition="2026-12-15.1", page_size=5
        )[0]
        s_large = rebuild_usgs_summaries(
            store, start_date="2026-11-02", end_date="2026-11-02", history_edition="2026-12-15.1", page_size=500
        )[0]
        self.assertEqual(s_small, s_large)
        self.assertEqual(s_large["metrics"]["max_ft_navd88"], 1.9)

        # Simulate USGS correction (+4.45 ft Approved) arriving later via backfill -> triggers invalidation rebuild
        corr = _arch_row("2026-11-02T12:00:00Z", 4.45, approval="Approved", last_mod="2026-11-10T00:00:00Z")
        store.put_batch([corr])
        inv_out = rebuild_pending_invalidations(store, history_edition="2026-12-15.1")
        self.assertEqual(inv_out["dates_rebuilt"], ["2026-11-02"])
        self.assertEqual(store.pending_invalidations(), [])

        updated = store.list_summaries("usgs-macmillan", period_kind="daily", period_label_eastern="2026-11-02")[0]
        self.assertEqual(updated["metrics"]["max_ft_navd88"], 4.45)

        # Serve via #144 API /summaries endpoint
        api = ObservationAPI(store=store)
        register_usgs_api_station(
            api,
            store,
            edition="2026-12-15.1",
            status="approved",
            access="public",
            extra_policies=[
                DatasetPolicy(
                    dataset_id="water.summary-usgs-macmillan",
                    edition="2026-12-15.1",
                    station="usgs-macmillan",
                    kind="summary",
                    status="approved",
                    access="public",
                    allowed_fields=("max_ft_navd88", "min_ft_navd88", "observed_range_ft"),
                )
            ],
            extra_role_map={"summaries": "water.summary-usgs-macmillan"},
        )
        code, _, body = api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/summaries",
            query_string="period_kind=daily&period_label_eastern=2026-11-02",
        )
        self.assertEqual(code, 200)
        resp = json.loads(body)
        self.assertEqual(resp["summaries"][0]["metrics"]["max_ft_navd88"], 4.45)

    @unittest.skipUnless(os.environ.get("OBS_USGS_BACKFILL_DSN"), "OBS_USGS_BACKFILL_DSN not configured")
    def test_real_backfill_storm_and_dst_summaries(self) -> None:
        from observations.storage.pg_store import PostgresObservationStore

        # Read-only verification against real backfilled obs_usgs_backfill archive
        pg = PostgresObservationStore(os.environ["OBS_USGS_BACKFILL_DSN"], mode="live")
        for day_str in ("2018-01-04", "2026-10-27", "2026-11-01"):
            _, s_dt, e_dt = eastern_day_utc_bounds(day_str)
            page = pg.range(
                station="usgs-macmillan",
                start=(s_dt - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                end=e_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                kind="archive",
                sensor="gage_height",
                limit=500,
            )
            out = compute_daily_usgs_summary(page["rows"], eastern_date=day_str, history_edition="2026-12-15.1")
            self.assertFalse(out["withheld"], day_str)
            self.assertIsNotNone(out["metrics"]["max_ft_navd88"])


if __name__ == "__main__":
    unittest.main()
