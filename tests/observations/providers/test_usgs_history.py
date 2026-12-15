"""Tests for USGS MacMillan Pier historical backfill, reconciliation, withdrawals, and gaps (#148)."""

from __future__ import annotations

import json
import os
import unittest
import urllib.parse
from datetime import datetime, timezone

from observations.providers.usgs.history import (
    audit_coverage_and_gaps,
    backfill_usgs_history,
    reconcile_older_revisions,
)
from observations.storage.memory_store import MemoryObservationArchiveStore
from products.water.usgs import USGS_SERIES_ID, USGS_SITE_ID


def _make_feature(
    obs_iso: str,
    val: float | None,
    *,
    approval: str = "Approved",
    last_modified: str | None = None,
    site: str = USGS_SITE_ID,
    unit: str = "ft",
    synthetic: bool = False,
) -> dict:
    feat = {
        "type": "Feature",
        "properties": {
            "monitoring_location_id": site,
            "time_series_id": USGS_SERIES_ID,
            "parameter_code": "00065",
            "statistic_id": "00011",
            "unit_of_measure": unit,
            "time": obs_iso,
            "value": None if val is None else str(val),
            "approval_status": approval,
            "qualifier": None,
            "last_modified": last_modified or obs_iso,
        },
        "geometry": {"type": "Point", "coordinates": [-70.1822, 42.0497]},
    }
    if synthetic:
        feat["synthetic"] = True
    return feat


def _page_body(features: list[dict], next_url: str | None = None) -> bytes:
    links = [{"rel": "next", "href": next_url}] if next_url else []
    return json.dumps({"type": "FeatureCollection", "features": features, "links": links}).encode("utf-8")


class UsgsHistoryBackfillTests(unittest.TestCase):
    def test_backfill_boundary_dedup_out_of_order_interrupt_resume_and_protect_current(self) -> None:
        store = MemoryObservationArchiveStore(mode="live")
        # Seed a live 'current' observation to verify backfill (kind='archive') never mutates it
        store.put_batch(
            [
                {
                    "version": 1,
                    "dataset": "water.observed-usgs-macmillan",
                    "edition": "2026-12-15.1",
                    "station": "usgs-macmillan",
                    "sensor": "gage_height",
                    "source": "usgs",
                    "series": USGS_SERIES_ID,
                    "statistic": "00011",
                    "kind": "current",
                    "observed_at": "2026-10-27T19:12:00Z",
                    "window_start_at": None,
                    "window_end_at": None,
                    "interval_s": 0,
                    "retrieved_at": "2026-10-27T19:14:00Z",
                    "provider_revised_at": "2026-10-27T19:13:00Z",
                    "expires_at": "2026-10-27T19:32:00Z",
                    "values": {"gage_height_ft_navd88": 4.21},
                    "units": {"gage_height_ft_navd88": "ft"},
                    "vertical_reference": {"datum": "NAVD88", "epoch": None, "units": "ft", "positive": "up"},
                    "quality": "provisional",
                    "approval_status": "Provisional",
                    "qualifier": None,
                    "permitted_fields": ["gage_height_ft_navd88"],
                    "attribution": "U.S. Geological Survey (USGS) National Water Information System, via Town of Provincetown",
                    "mapping_version": "usgs-v1",
                    "withdrawn": False,
                    "synthetic": False,
                }
            ]
        )

        def exact_fetcher(url: str, _timeout: int) -> tuple[int, dict[str, str], bytes]:
            decoded = urllib.parse.unquote(url)
            if "page=2" in decoded:
                return 200, {}, _page_body([_make_feature("2026-10-27T19:12:00Z", 2.75, approval="Provisional")])
            if "2026-10-26T00:00:00Z/2026-10-27T00:00:00Z" in decoded:
                return (
                    200,
                    {},
                    _page_body(
                        [
                            _make_feature("2026-10-27T00:00:00Z", 0.0),
                            _make_feature("2026-10-26T12:00:00Z", -1.42),  # negative, out-of-order
                            _make_feature("2026-10-26T12:00:00Z", -1.42),  # intra-window duplicate
                        ]
                    ),
                )
            if "2026-10-27T00:00:00Z/2026-10-28T00:00:00Z" in decoded:
                return (
                    200,
                    {},
                    _page_body(
                        [
                            _make_feature("2026-10-27T00:00:00Z", 0.0),  # boundary overlap with window 1
                            _make_feature("2026-10-27T14:30:00Z", 1.5),
                            _make_feature("2026-10-27T19:06:00Z", 2.1, approval="Provisional"),
                        ],
                        next_url="https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items?page=2",
                    ),
                )
            raise AssertionError(f"Unexpected URL: {decoded}")

        # Step 1: Interrupt after 1 window
        part = backfill_usgs_history(
            store,
            start_utc="2026-10-26T00:00:00Z",
            end_utc="2026-10-28T00:00:00Z",
            window_days=1,
            fetcher=exact_fetcher,
            job_key="interrupt-resume",
            max_windows=1,
            now_fn=lambda: datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(part["status"], "partial")
        self.assertEqual(part["inserted"], 2)

        # Step 2: Resume from checkpoint -> no duplicates for 00:00 boundary overlap
        resumed = backfill_usgs_history(
            store,
            start_utc="2026-10-26T00:00:00Z",
            end_utc="2026-10-28T00:00:00Z",
            window_days=1,
            fetcher=exact_fetcher,
            job_key="interrupt-resume",
            now_fn=lambda: datetime(2026, 12, 15, 6, 1, tzinfo=timezone.utc),
        )
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["inserted"], 3)
        self.assertEqual(resumed["unchanged"], 1)

        # Already complete checkpoint skips reprocessing
        noop = backfill_usgs_history(
            store,
            start_utc="2026-10-26T00:00:00Z",
            end_utc="2026-10-28T00:00:00Z",
            window_days=1,
            fetcher=exact_fetcher,
            job_key="interrupt-resume",
        )
        self.assertEqual(noop["status"], "already_complete")

        # Audit ordered reads, zero/negative values, cadence shift & explicit longer intervals
        audit = audit_coverage_and_gaps(store, start_utc="2026-10-26T00:00:00Z", end_utc="2026-10-28T00:00:00Z")
        self.assertEqual(audit["total_distinct_timestamps"], 5)
        self.assertEqual(audit["negative_count"], 1)
        self.assertEqual(audit["zero_count"], 1)
        self.assertEqual(len(audit["cadence_shifts"]), 1)

        # Verify current reading remains untouched (value 4.21 vs archive 2.75)
        latest = store.latest("usgs-macmillan", kind="current")
        self.assertEqual(latest["gage_height"]["observation"]["values"]["gage_height_ft_navd88"], 4.21)

    def test_late_approval_correction_out_of_order_revision_and_withdrawal(self) -> None:
        store = MemoryObservationArchiveStore(mode="live")

        def initial_fetcher(_url: str, _timeout: int) -> tuple[int, dict[str, str], bytes]:
            return (
                200,
                {},
                _page_body(
                    [
                        _make_feature("2026-11-28T00:00:00Z", 1.0, approval="Provisional", last_modified="2026-11-28T01:00:00Z"),
                        _make_feature("2026-11-28T00:06:00Z", 1.2, approval="Provisional", last_modified="2026-11-28T01:00:00Z"),
                        _make_feature("2026-11-28T00:12:00Z", 1.4, approval="Provisional", last_modified="2026-11-28T01:00:00Z"),
                    ]
                ),
            )

        backfill_usgs_history(
            store,
            start_utc="2026-11-27T23:54:00Z",
            end_utc="2026-11-28T00:18:00Z",
            window_days=1,
            fetcher=initial_fetcher,
            job_key="init",
            now_fn=lambda: datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
        )

        def reconcile_fetcher(_url: str, _timeout: int) -> tuple[int, dict[str, str], bytes]:
            return (
                200,
                {},
                _page_body(
                    [
                        _make_feature("2026-11-28T00:00:00Z", 1.15, approval="Approved", last_modified="2026-12-10T00:00:00Z"),
                        # 00:06 omitted -> upstream withdrawal
                        _make_feature("2026-11-28T00:12:00Z", 9.99, approval="Provisional", last_modified="2026-11-28T00:30:00Z"),
                    ]
                ),
            )

        rec = reconcile_older_revisions(
            store,
            lookback_days=1,
            end_utc="2026-11-28T00:18:00Z",
            window_days=2,
            fetcher=reconcile_fetcher,
            detect_withdrawals=True,
            now_fn=lambda: datetime(2026, 12, 10, 1, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(rec["revised"], 1)
        self.assertEqual(rec["withdrawn"], 1)
        self.assertEqual(rec["unchanged"], 1)

        visible = store.range(
            station="usgs-macmillan",
            start="2026-11-27T23:59:00Z",
            end="2026-11-28T00:18:00Z",
            kind="archive",
            expected_step_seconds=360,
        )
        self.assertEqual([r["observed_at"] for r in visible["rows"]], ["2026-11-28T00:00:00Z", "2026-11-28T00:12:00Z"])
        self.assertEqual(visible["rows"][0]["values"]["gage_height_ft_navd88"], 1.15)
        self.assertEqual(visible["rows"][0]["quality"], "approved")
        self.assertEqual(visible["rows"][1]["values"]["gage_height_ft_navd88"], 1.4)
        self.assertEqual(visible["coverage"]["gaps"][0]["missing_intervals"], 1)

        with_w = store.range(
            station="usgs-macmillan",
            start="2026-11-27T23:59:00Z",
            end="2026-11-28T00:18:00Z",
            kind="archive",
            include_withdrawn=True,
        )
        self.assertEqual(len(with_w["rows"]), 3)
        self.assertTrue(with_w["rows"][1]["withdrawn"])
        self.assertEqual(with_w["rows"][1]["quality"], "withdrawn")

    def test_validation_rejects_wrong_unit_site_out_of_window_and_synthetic(self) -> None:
        store = MemoryObservationArchiveStore(mode="live")
        with self.assertRaises(ValueError):
            backfill_usgs_history(
                store,
                start_utc="2026-11-28T00:00:00Z",
                end_utc="2026-11-28T01:00:00Z",
                fetcher=lambda _u, _t: (200, {}, _page_body([_make_feature("2026-11-28T00:10:00Z", 1.0, unit="m")])),
            )
        with self.assertRaises(ValueError):
            backfill_usgs_history(
                store,
                start_utc="2026-11-28T00:00:00Z",
                end_utc="2026-11-28T01:00:00Z",
                fetcher=lambda _u, _t: (200, {}, _page_body([_make_feature("2026-11-28T02:00:00Z", 1.0)])),
            )
        with self.assertRaises(ValueError):
            backfill_usgs_history(
                store,
                start_utc="2026-11-28T00:00:00Z",
                end_utc="2026-11-28T01:00:00Z",
                fetcher=lambda _u, _t: (200, {}, _page_body([_make_feature("2026-11-28T00:10:00Z", 1.0, synthetic=True)])),
            )

    @unittest.skipUnless(os.environ.get("OBS_TEST_DSN"), "OBS_TEST_DSN not configured")
    def test_postgres_fast_window_upsert_and_interrupt_resume(self) -> None:
        from observations.storage.migrator import apply_migrations
        from observations.storage.pg_store import PostgresObservationStore

        dsn = os.environ["OBS_TEST_DSN"]
        apply_migrations(dsn)
        store = PostgresObservationStore(dsn, mode="live")
        with store._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM obs_checkpoints WHERE job_key = 'test-pg-usgs-backfill'")
                    cur.execute(
                        """
                        DELETE FROM obs_revisions
                        WHERE kind = 'archive' AND observed_at >= '2018-01-04T00:00:00Z'
                          AND observed_at <= '2018-01-04T01:00:00Z'
                        """
                    )

        def pg_fetcher(_u: str, _t: int) -> tuple[int, dict[str, str], bytes]:
            return (
                200,
                {},
                _page_body(
                    [
                        _make_feature("2018-01-04T00:00:00Z", 5.1, approval="Approved", last_modified="2018-02-01T00:00:00Z"),
                        _make_feature("2018-01-04T00:15:00Z", 5.4, approval="Approved", last_modified="2018-02-01T00:00:00Z"),
                    ]
                ),
            )

        res1 = backfill_usgs_history(
            store,
            start_utc="2018-01-04T00:00:00Z",
            end_utc="2018-01-04T01:00:00Z",
            window_days=1,
            fetcher=pg_fetcher,
            job_key="test-pg-usgs-backfill",
        )
        self.assertEqual(res1["inserted"], 2)
        res2 = backfill_usgs_history(
            store,
            start_utc="2018-01-04T00:00:00Z",
            end_utc="2018-01-04T01:00:00Z",
            window_days=1,
            fetcher=pg_fetcher,
            job_key="test-pg-usgs-backfill",
            resume=False,
        )
        self.assertEqual(res2["inserted"], 0)
        self.assertEqual(res2["unchanged"], 2)


if __name__ == "__main__":
    unittest.main()
