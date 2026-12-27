"""Unit and real PostgreSQL 16 integration tests for V4 observation storage (#143)."""

from __future__ import annotations

import concurrent.futures
import copy
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from observations.contract import usgs_inclusive_to_half_open
from observations.storage import MemoryObservationArchiveStore, PostgresObservationStore, apply_migrations, list_applied_migrations, rollback_check
from observations.storage.backup import backup_database, restore_database, verify_restore_parity
from observations.storage.cli import bootstrap

ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS_DIR = ROOT / "observations" / "storage" / "migrations"


def _usgs_row(
    observed_at: str,
    *,
    value: float = 4.2,
    kind: str = "archive",
    approval_status: str = "Provisional",
    quality: str = "provisional",
    provider_revised_at: str | None = None,
    retrieved_at: str = "2026-12-15T05:10:00Z",
    withdrawn: bool = False,
    synthetic: bool = False,
    sensor: str = "gage_height",
    station: str = "usgs-macmillan",
) -> dict:
    return {
        "version": 1,
        "dataset": "water.history-usgs-macmillan" if kind == "archive" else "water.observed-usgs-macmillan",
        "edition": "2026-12-15.1",
        "station": station,
        "sensor": sensor,
        "source": "usgs",
        "series": "5a8911f1ef0b473dbbb3e5f0ea5618b5",
        "kind": kind,
        "observed_at": observed_at,
        "window_start_at": None,
        "window_end_at": None,
        "interval_s": 0,
        "retrieved_at": retrieved_at,
        "provider_revised_at": provider_revised_at or observed_at,
        "expires_at": "2026-12-15T05:30:00Z" if kind == "current" else None,
        "values": {"gage_height_ft_navd88": None if withdrawn else value},
        "units": {"gage_height_ft_navd88": "ft"},
        "vertical_reference": {"datum": "NAVD88", "epoch": "1988", "units": "ft", "positive": "up"},
        "quality": "withdrawn" if withdrawn else quality,
        "approval_status": approval_status,
        "qualifier": None,
        "permitted_fields": ["gage_height_ft_navd88"],
        "attribution": "U.S. Geological Survey",
        "mapping_version": "usgs-v1",
        "withdrawn": withdrawn,
        "synthetic": synthetic,
    }


def _wl_summary(station: str = "harbor-weather", rain_total: float = 0.18) -> dict:
    return {
        "version": 1,
        "dataset": "weather.summary-harbor",
        "edition": "2026-12-15.1",
        "parent_edition": "weather.history-harbor@2026-12-15.1",
        "calculation_version": "weatherlink-summary-v1.0.0",
        "station": station,
        "source": "weatherlink",
        "period_kind": "daily",
        "period_label_eastern": "2026-01-15",
        "window_start_utc": "2026-01-15T05:00:00Z",
        "window_end_utc": "2026-01-16T05:00:00Z",
        "metrics": {"rain_total_in": rain_total},
        "units": {"rain_total_in": "in"},
        "vertical_reference": None,
        "coverage": {"total_archive_rows": 2},
        "gaps": [],
        "quality": "partial",
        "input_revisions": {"max_revision": 2},
        "withheld": False,
        "withheld_reason": None,
        "synthetic": False,
        "attribution": "Town of Provincetown via Davis WeatherLink",
    }


def _run_shared_store_contract(tc: unittest.TestCase, live_store, make_test_store_fn) -> None:
    # 1. Synthetic rejection in live mode
    with tc.assertRaises(ValueError):
        live_store.put_batch([_usgs_row("2026-12-15T05:00:00Z", synthetic=True)])

    # 2. Restricted / staff-only WeatherLink field rejection + atomic batch rollback
    good = _usgs_row("2026-12-15T05:00:00Z", value=3.1)
    bad_wl = {
        "version": 1,
        "station": "harbor-weather",
        "sensor": "outdoor",
        "source": "weatherlink",
        "kind": "current",
        "observed_at": "2026-12-15T05:00:00Z",
        "retrieved_at": "2026-12-15T05:01:00Z",
        "interval_s": 0,
        "values": {"wind_speed_kt": 12.0, "station_id": "leaked-device-id"},
        "units": {"wind_speed_kt": "kn"},
        "quality": "ok",
        "permitted_fields": ["wind_speed_kt"],
        "synthetic": False,
    }
    with tc.assertRaises(ValueError):
        live_store.put_batch([good, bad_wl])
    # Atomic guarantee: good row in the failed batch MUST NOT have been committed
    tc.assertEqual(
        live_store.range(
            station="usgs-macmillan",
            start="2026-12-15T04:00:00Z",
            end="2026-12-15T06:00:00Z",
        )["rows"],
        [],
    )

    # 3. Idempotent retry preserves first_retrieved_at and counts unchanged
    r1 = _usgs_row("2026-12-15T05:00:00Z", value=3.1, retrieved_at="2026-12-15T05:02:00Z")
    r1_retry = _usgs_row("2026-12-15T05:00:00Z", value=3.1, retrieved_at="2026-12-15T05:12:00Z")
    res1 = live_store.put_batch([r1])
    tc.assertEqual(res1["inserted"], 1)
    res_dup = live_store.put_batch([r1_retry])
    tc.assertEqual(res_dup["unchanged"], 1)
    revs = live_store.revisions_for(r1)
    tc.assertEqual(len(revs), 1)
    tc.assertEqual(revs[0]["first_retrieved_at"], "2026-12-15T05:02:00Z")

    # 4. Out-of-order older writer rejected vs newer revision accepted + invalidates summaries
    older = _usgs_row(
        "2026-12-15T05:00:00Z",
        value=9.99,
        provider_revised_at="2026-12-15T04:55:00Z",
        retrieved_at="2026-12-15T05:20:00Z",
    )
    tc.assertEqual(live_store.put_batch([older])["unchanged"], 1)

    newer = _usgs_row(
        "2026-12-15T05:00:00Z",
        value=3.25,
        approval_status="Approved",
        quality="approved",
        provider_revised_at="2026-12-15T05:30:00Z",
        retrieved_at="2026-12-15T05:35:00Z",
    )
    tc.assertEqual(live_store.put_batch([newer])["revised"], 1)
    revs2 = live_store.revisions_for(r1)
    tc.assertEqual(len(revs2), 2)
    tc.assertEqual(revs2[1]["first_retrieved_at"], "2026-12-15T05:02:00Z")
    invs = live_store.pending_invalidations(station="usgs-macmillan", source="usgs")
    tc.assertTrue(any(i["reason"] == "revision" for i in invs))
    marked = live_store.mark_invalidated([invs[-1]["invalidation_id"]])
    tc.assertEqual(marked, 1)

    # 5. Withdrawals exclude from default range & latest unless include_withdrawn=True
    r2 = _usgs_row("2026-12-15T05:06:00Z", value=-0.45, retrieved_at="2026-12-15T05:08:00Z")
    r3 = _usgs_row("2026-12-15T05:12:00Z", value=0.0, retrieved_at="2026-12-15T05:14:00Z")
    live_store.put_batch([r2, r3])
    live_store.put_batch(
        [
            _usgs_row(
                "2026-12-15T05:12:00Z",
                withdrawn=True,
                provider_revised_at="2026-12-15T05:40:00Z",
                retrieved_at="2026-12-15T05:41:00Z",
            )
        ]
    )
    half_start, half_end = usgs_inclusive_to_half_open("2026-12-15T05:00:00Z", "2026-12-15T05:12:00Z")
    p1 = live_store.range(
        station="usgs-macmillan",
        start=half_start,
        end=half_end,
        kind="archive",
        limit=1,
        expected_step_seconds=360,
    )
    tc.assertEqual(len(p1["rows"]), 1)
    tc.assertIsNotNone(p1["next_cursor"])
    p2 = live_store.range(
        station="usgs-macmillan",
        start=half_start,
        end=half_end,
        kind="archive",
        cursor=p1["next_cursor"],
        limit=5,
    )
    tc.assertEqual(len(p2["rows"]), 1)
    tc.assertEqual(p2["rows"][0]["values"]["gage_height_ft_navd88"], -0.45)

    withdrawn_res = live_store.range(
        station="usgs-macmillan",
        start=half_start,
        end=half_end,
        include_withdrawn=True,
    )
    tc.assertEqual(len(withdrawn_res["rows"]), 3)

    # 6. Current vs Archive key isolation + latest() + checkpoints + locks + summaries + health
    cur = _usgs_row("2026-12-15T05:18:00Z", kind="current", value=1.25, retrieved_at="2026-12-15T05:19:00Z")
    live_store.put_batch([cur])
    lat = live_store.latest("usgs-macmillan", "current", now=datetime(2026, 12, 15, 5, 25, tzinfo=timezone.utc), max_age_seconds=1200)
    tc.assertEqual(lat["gage_height"]["observation"]["values"]["gage_height_ft_navd88"], 1.25)
    tc.assertEqual(lat["gage_height"]["freshness"]["status"], "fresh")

    live_store.set_checkpoint("usgs-backfill", {"last_end": "2026-12-15T05:12:00Z"})
    tc.assertEqual(live_store.get_checkpoint("usgs-backfill")["last_end"], "2026-12-15T05:12:00Z")

    t0 = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)
    tc.assertTrue(live_store.acquire_lock("job:usgs-current", "worker-1", ttl_seconds=60, now=t0))
    tc.assertFalse(live_store.acquire_lock("job:usgs-current", "worker-2", ttl_seconds=60, now=t0 + timedelta(seconds=10)))
    tc.assertTrue(live_store.release_lock("job:usgs-current", "worker-1"))

    live_store.put_summary(_wl_summary())
    sums = live_store.list_summaries("harbor-weather", period_kind="daily")
    tc.assertEqual(sums[0]["metrics"]["rain_total_in"], 0.18)

    live_store.record_health_event(
        {
            "version": 1,
            "feed_id": "water.observed-usgs-macmillan",
            "dataset": "water.observed-usgs-macmillan",
            "station": "usgs-macmillan",
            "provider": "USGS",
            "data_kind": "observation",
            "synthetic": False,
            "status": "fresh",
            "warning": False,
            "source_time": "2026-12-15T05:18:00Z",
            "retrieved_at": "2026-12-15T05:19:00Z",
            "last_attempt": "2026-12-15T05:20:00Z",
            "last_success": "2026-12-15T05:20:00Z",
            "next_expected_update": "2026-12-15T05:30:00Z",
            "expires_at": "2026-12-15T05:38:00Z",
            "age_seconds": 120,
            "max_age_seconds": 1200,
            "http_status": 200,
            "retained_last_good": False,
            "failure_reason": None,
            "affected_consumers": ["water"],
            "checks": {"upstream_ok": True},
        }
    )
    tc.assertIn("water.observed-usgs-macmillan", live_store.latest_health_events())


class ObservationStorageTests(unittest.TestCase):
    def test_memory_store_full_contract_and_concurrency(self) -> None:
        store = MemoryObservationArchiveStore(mode="live")
        _run_shared_store_contract(self, store, lambda: MemoryObservationArchiveStore(mode="test"))

        def worker(idx: int):
            r = _usgs_row(
                "2026-12-15T07:00:00Z",
                value=2.0 + idx * 0.1,
                provider_revised_at=f"2026-12-15T07:0{idx}:00Z",
            )
            return store.put_batch([r])

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(worker, range(4)))
        self.assertEqual(sum(x["inserted"] for x in results), 1)

    def test_postgres_migrations_rollback_concurrency_and_restore_parity(self) -> None:
        test_dsn = os.environ.get("OBS_TEST_DATABASE_URL")
        restore_dsn = os.environ.get("OBS_RESTORE_DATABASE_URL")
        if not test_dsn:
            self.skipTest("OBS_TEST_DATABASE_URL not configured")

        import psycopg

        # Reset test & restore schemas cleanly to test empty-DB migration
        for dsn in [d for d in (test_dsn, restore_dsn) if d]:
            with psycopg.connect(dsn) as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            DROP TABLE IF EXISTS
                              obs_summaries, obs_health_events, obs_summary_invalidation,
                              obs_locks, obs_checkpoints, obs_revisions, obs_series,
                              obs_source_policies, obs_schema_migrations CASCADE
                            """
                        )

        # Bootstrap creates the login roles first, so the migration grants reach them
        applied = bootstrap(test_dsn, "read-test", "write-test")
        self.assertEqual(applied, ["001_init", "002_roles_and_access", "003_water_forecast_runs"])
        self.assertEqual(bootstrap(test_dsn, "read-test", "write-test"), [])
        with psycopg.connect(test_dsn) as conn:
            for role, can_write in (("obs_read", False), ("obs_write", True)):
                granted = conn.execute("SELECT has_table_privilege(%s, 'obs_revisions', 'INSERT')", (role,)).fetchone()[0]
                self.assertEqual(granted, can_write, role)
        # Re-running apply_migrations is idempotent
        self.assertEqual(apply_migrations(test_dsn), [])
        chk = rollback_check(test_dsn)
        self.assertTrue(chk["compatible_for_app_rollback"])

        # Failed migration rolls back completely without recording in obs_schema_migrations
        with tempfile.TemporaryDirectory() as tmpdir:
            mdir = Path(tmpdir)
            for p in MIGRATIONS_DIR.glob("*.sql"):
                (mdir / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
            (mdir / "999_broken.sql").write_text(
                "CREATE TABLE should_rollback_tbl (id INT);\nINVALID SQL STATEMENT;\n",
                encoding="utf-8",
            )
            with self.assertRaises(Exception):
                apply_migrations(test_dsn, migrations_dir=mdir)
            self.assertNotIn("999_broken", list_applied_migrations(test_dsn))
            with psycopg.connect(test_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('public.should_rollback_tbl')")
                    self.assertIsNone(cur.fetchone()[0])

        # Shared storage contract on real Postgres 16
        pg_store = PostgresObservationStore(test_dsn, mode="live")
        _run_shared_store_contract(self, pg_store, lambda: PostgresObservationStore(test_dsn, mode="test"))

        # Concurrent multi-threaded writers updating overlapping timestamps safely via advisory locks
        def pg_worker(idx: int):
            r = _usgs_row(
                "2026-12-15T08:00:00Z",
                value=5.0 + idx * 0.25,
                provider_revised_at=f"2026-12-15T08:0{idx}:00Z",
                retrieved_at="2026-12-15T08:10:00Z",
            )
            return pg_store.put_batch([r])

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(pg_worker, range(4)))
        self.assertEqual(sum(x["inserted"] for x in results), 1)
        accepted = pg_store.range(
            station="usgs-macmillan",
            start="2026-12-15T07:59:00Z",
            end="2026-12-15T08:01:00Z",
            kind="archive",
        )["rows"]
        self.assertEqual(len(accepted), 1)

        # Backup & restore into isolated database (obs_restore_test) and verify full parity
        if restore_dsn:
            with tempfile.TemporaryDirectory() as tmpdir:
                dump_file = Path(tmpdir) / "obs_test.dump"
                bk = backup_database(test_dsn, dump_file)
                restore_database(dump_file, restore_dsn, expected_sha256=bk["sha256"])
                restored_store = PostgresObservationStore(restore_dsn, mode="live")
                parity = verify_restore_parity(
                    pg_store,
                    restored_store,
                    station="usgs-macmillan",
                    start="2026-12-15T04:00:00Z",
                    end="2026-12-15T09:00:00Z",
                    kind="archive",
                )
                self.assertTrue(parity["parity_ok"])


if __name__ == "__main__":
    unittest.main()
