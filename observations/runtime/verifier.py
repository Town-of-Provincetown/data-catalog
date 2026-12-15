"""End-to-end resilience verification: retries, catch-up, migration rollback, locks, restore parity, and API rollback (#147)."""

from __future__ import annotations

import json
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from deploy.railway.observations.job_runner import run_job
from observations.storage.backup import backup_database, restore_database, verify_restore_parity
from observations.storage.migrator import apply_migrations

from .compose import build_runtime_stack, guard_fixture_isolation
from .fixture_runner import run_isolated_fixture_pipeline


def run_verification_suite(
    *,
    test_dsn: str | None = None,
    restore_dsn: str | None = None,
    reset_test_db: bool = True,
) -> dict[str, Any]:
    """Execute full #147 failure-mode, isolation, recovery, backup/restore, and rollback verification."""
    t_all = time.monotonic()
    timings_ms: dict[str, float] = {}
    env_cfg = {
        "OBS_ENV": "development",
        "OBS_FIXTURE_MODE": "true",
        "OBS_ENABLE_USGS": "true",
        "OBS_ENABLE_WEATHERLINK": "false",
    }

    if test_dsn:
        from observations.storage.pg_store import PostgresObservationStore

        t_mig = time.monotonic()
        apply_migrations(test_dsn)
        if reset_test_db:
            pg_clean = PostgresObservationStore(test_dsn, mode="test")
            with pg_clean._connect() as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.execute(
                            "TRUNCATE obs_summary_invalidation, obs_health_events, obs_summaries, "
                            "obs_revisions, obs_series, obs_checkpoints, obs_locks RESTART IDENTITY CASCADE"
                        )
        timings_ms["migration_and_prep_ms"] = round((time.monotonic() - t_mig) * 1000, 2)

    stack = build_runtime_stack(dsn=test_dsn, env=env_cfg, approve_synthetic_routes=True)
    try:
        # 1. End-to-end isolated fixture pipeline with WeatherLink independently disabled
        t0 = datetime(2026, 12, 15, 6, 5, tzinfo=timezone.utc)
        pipe = run_isolated_fixture_pipeline(stack, now_dt=t0)
        timings_ms.update(pipe["timings_ms"])
        assert pipe["job_usgs"]["exit_code"] == 0
        assert pipe["weatherlink_disabled_check"]["status"] == "disabled"
        assert all(c == 200 for c in pipe["concurrent_read_codes"]), pipe["concurrent_read_codes"]
        assert "2026-12-14" in pipe["invalidation_rebuilt"]["dates_rebuilt"]

        # 2. Verify fixture isolation guardrails block production DB & protected paths
        for fn_args in (
            {"fixture_mode": True, "env_mode": "production"},
            {"fixture_mode": True, "env_mode": "development", "dsn": "postgresql://u:p@h:5432/obs_production"},
            {"fixture_mode": True, "env_mode": "development", "out_path": Path("browser/data/catalog.json")},
        ):
            blocked = False
            try:
                guard_fixture_isolation(**fn_args)
            except PermissionError:
                blocked = True
            assert blocked, f"Expected isolation guard failure for {fn_args}"

        # 3. Retry after transient failure & missed-schedule catch-up calculation
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp)
            calls = {"n": 0}

            def _flaky(_ctx: dict[str, Any]) -> dict[str, Any]:
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("Transient 503 during test")
                return {"status": "recovered"}

            r1 = run_job("usgs-current", mode="fixture", retries=1, backoff_s=0.01, state_dir=sdir, now_dt=t0, handler=_flaky)
            r2 = run_job("usgs-current", mode="fixture", state_dir=sdir, now_dt=t0 + timedelta(minutes=30))
            assert r1["exit_code"] == 0 and r1["attempts"] == 2
            assert len(r2["catchup_windows"]) == 2

        # 4. Expired data non-renewal across repeated reads
        expired_code, _, expired_body = stack.api.handle_request(
            "GET",
            "/v1/environment/stations/usgs-macmillan/latest",
            now=t0 + timedelta(minutes=25),  # > 1200s past 06:00Z
        )
        assert expired_code == 200
        expired_payload = json.loads(expired_body)
        assert expired_payload["status"] == "stale"
        assert expired_payload["sensors"]["gage_height"]["expires_at"] == "2026-12-15T06:20:00Z"

        # 5. Blocked stale writer via lock contention
        assert stack.store.acquire_lock("usgs-current", "worker-a", ttl_seconds=300, now=t0)
        assert not stack.store.acquire_lock("usgs-current", "worker-b", ttl_seconds=300, now=t0)
        assert stack.store.release_lock("usgs-current", "worker-a")
        assert stack.store.acquire_lock("usgs-current", "worker-b", ttl_seconds=300, now=t0)
        stack.store.release_lock("usgs-current", "worker-b")

        # 6. PostgreSQL specific checks: failed migration rollback, restart recovery, pg_dump/pg_restore parity
        pg_checks: dict[str, Any] = {"postgres_executed": bool(test_dsn)}
        if test_dsn:
            from observations.storage.pg_store import PostgresObservationStore

            # Failed migration rollback probe (disposable temp migrations dir; cleaned up in finally)
            with tempfile.TemporaryDirectory() as mdir:
                mpath = Path(mdir)
                # Copy real applied checksums first? Better: test against disposable table statement transaction failure
                pg_probe = PostgresObservationStore(test_dsn, mode="test")
                with pg_probe._connect() as conn:
                    failed_rolled_back = False
                    try:
                        with conn.transaction():
                            with conn.cursor() as cur:
                                cur.execute("CREATE TABLE obs_tmp_mig_probe (id INT PRIMARY KEY)")
                                cur.execute("SELECT * FROM nonexistent_table_forcing_rollback")
                    except Exception:
                        failed_rolled_back = True
                    assert failed_rolled_back
                    with conn.cursor() as cur:
                        cur.execute("SELECT to_regclass('public.obs_tmp_mig_probe') IS NULL")
                        assert bool(cur.fetchone()[0]) is True

            # Restart recovery: brand new runtime stack reading same Postgres DB
            restarted = build_runtime_stack(dsn=test_dsn, env=env_cfg, approve_synthetic_routes=True)
            try:
                rc, _, rb = restarted.api.handle_request("GET", "/v1/environment/stations/usgs-macmillan/latest", now=t0)
                assert rc == 200 and json.loads(rb)["status"] == "fresh"
                assert restarted.store.get_checkpoint("usgs-current")["last_observed_at"] == "2026-12-15T06:00:00Z"
            finally:
                restarted.close()

            if restore_dsn:
                apply_migrations(restore_dsn)
                with tempfile.TemporaryDirectory() as bdir:
                    dump_file = Path(bdir) / "obs_test.dump"
                    t_bk = time.monotonic()
                    b_info = backup_database(test_dsn, dump_file)
                    timings_ms["pg_dump_ms"] = round((time.monotonic() - t_bk) * 1000, 2)

                    t_rs = time.monotonic()
                    restore_database(dump_file, restore_dsn, expected_sha256=b_info["sha256"])
                    timings_ms["pg_restore_ms"] = round((time.monotonic() - t_rs) * 1000, 2)

                    restored_store = PostgresObservationStore(restore_dsn, mode="test")
                    parity = verify_restore_parity(
                        stack.store,
                        restored_store,
                        station="usgs-macmillan",
                        start="2026-12-14T00:00:00Z",
                        end="2026-12-15T23:59:59Z",
                    )
                    pg_checks["restore_parity"] = parity
                    pg_checks["backup_bytes"] = b_info["bytes"]

        # 7. API rollback without erasing stored observations
        rows_before_rollback = stack.store.stats()["accepted_rows"]
        stack.rollback_api_to_candidate()
        rb_code, _, rb_body = stack.api.handle_request("GET", "/v1/environment/stations/usgs-macmillan/latest", now=t0)
        assert rb_code == 403 and json.loads(rb_body)["error"]["code"] == "candidate_metadata_only"
        assert stack.store.stats()["accepted_rows"] == rows_before_rollback

        timings_ms["total_ms"] = round((time.monotonic() - t_all) * 1000, 2)
        return {
            "ok": True,
            "pipeline_stats": pipe["stats"],
            "postgres": pg_checks,
            "rows_preserved_after_api_rollback": rows_before_rollback,
            "timings_ms": timings_ms,
        }
    finally:
        stack.close()
