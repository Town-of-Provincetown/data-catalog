"""End-to-end integration tests wiring #139 Railway runner, #143 PostgreSQL, #144 API, and #145 health (#147)."""

from __future__ import annotations

import os
import unittest

from observations.runtime.compose import build_runtime_stack
from observations.runtime.fixture_runner import run_isolated_fixture_pipeline
from observations.runtime.verifier import run_verification_suite


class RailwayRuntimeIntegrationTests(unittest.TestCase):
    def test_memory_isolated_suite_retries_locks_kill_switches_and_api_rollback(self) -> None:
        report = run_verification_suite()
        self.assertTrue(report["ok"])
        self.assertGreater(report["rows_preserved_after_api_rollback"], 0)
        self.assertIn("total_ms", report["timings_ms"])

    def test_independently_disabled_usgs_leaves_weatherlink_fixture_running(self) -> None:
        stack = build_runtime_stack(
            env={
                "OBS_ENV": "development",
                "OBS_FIXTURE_MODE": "true",
                "OBS_ENABLE_USGS": "false",
                "OBS_ENABLE_WEATHERLINK": "true",
            },
            approve_synthetic_routes=True,
        )
        res = run_isolated_fixture_pipeline(stack)
        self.assertEqual(res["job_usgs"]["status"], "ok")
        self.assertIn("200", str(res["concurrent_read_codes"]))
        self.assertEqual(res["stats"]["accepted_rows"], 2)  # outdoor + barometer synthetic only

    @unittest.skipUnless(
        os.environ.get("OBS_TEST_DSN") and os.environ.get("OBS_RESTORE_DSN"),
        "OBS_TEST_DSN and OBS_RESTORE_DSN required for full PostgreSQL restore verification",
    )
    def test_postgres_full_composition_migration_rollback_restart_and_pg_restore_parity(self) -> None:
        report = run_verification_suite(
            test_dsn=os.environ["OBS_TEST_DSN"],
            restore_dsn=os.environ["OBS_RESTORE_DSN"],
            reset_test_db=True,
        )
        self.assertTrue(report["ok"])
        self.assertTrue(report["postgres"]["postgres_executed"])
        self.assertIn("restore_parity", report["postgres"])


if __name__ == "__main__":
    unittest.main()
