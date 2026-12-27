"""Runtime packaging and Railway worker behavior verification tests (#139)."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from deploy.railway.observations.job_runner import JOB_SCHEDULES, is_provider_enabled, redact_secrets
from deploy.railway.observations.smoke_test import run_smoke_suite

ROOT = Path(__file__).resolve().parents[3]
DEPLOY_DIR = ROOT / "deploy" / "railway" / "observations"


class RuntimePackagingTests(unittest.TestCase):
    def test_dockerfiles_compose_and_railway_configs_valid(self) -> None:
        required_files = [
            DEPLOY_DIR / "Dockerfile.api",
            DEPLOY_DIR / "Dockerfile.usgs-worker",
            DEPLOY_DIR / "Dockerfile.weatherlink-worker",
            DEPLOY_DIR / "docker-compose.yml",
            DEPLOY_DIR / "env.example",
            DEPLOY_DIR / "railway.api.json",
            DEPLOY_DIR / "railway.usgs-current.json",
            DEPLOY_DIR / "railway.usgs-reconcile.json",
            DEPLOY_DIR / "railway.weatherlink-current.json",
            DEPLOY_DIR / "railway.weatherlink-archive.json",
            DEPLOY_DIR / "railway.summaries-nightly.json",
            DEPLOY_DIR / "railway.nwps-current.json",
            DEPLOY_DIR / "railway.nwps-reconcile.json",
            ROOT / "observations" / "requirements.txt",
        ]
        for path in required_files:
            self.assertTrue(path.is_file(), f"Missing runtime packaging file: {path}")

        api_cfg = json.loads((DEPLOY_DIR / "railway.api.json").read_text(encoding="utf-8"))
        self.assertEqual(api_cfg["deploy"]["healthcheckPath"], "/healthz")
        self.assertNotIn("cronSchedule", api_cfg["deploy"])

        expected_crons = {
            "railway.usgs-current.json": "*/10 * * * *",
            "railway.usgs-reconcile.json": "20 3 * * *",
            "railway.weatherlink-current.json": "*/5 * * * *",
            "railway.weatherlink-archive.json": "15 * * * *",
            "railway.summaries-nightly.json": "30 5 * * *",
            "railway.nwps-current.json": "*/10 * * * *",
            "railway.nwps-reconcile.json": "50 3 * * *",
        }
        for filename, cron in expected_crons.items():
            cfg = json.loads((DEPLOY_DIR / filename).read_text(encoding="utf-8"))
            self.assertEqual(cfg["deploy"]["cronSchedule"], cron, filename)
            self.assertEqual(cfg["deploy"]["restartPolicyType"], "NEVER", filename)

        env_text = (DEPLOY_DIR / "env.example").read_text(encoding="utf-8")
        for var in (
            "OBS_DB_READ_URL",
            "OBS_DB_WRITE_URL",
            "OBS_DB_MIGRATE_URL",
            "OBS_ENABLE_USGS",
            "OBS_ENABLE_WEATHERLINK",
            "WEATHERLINK_API_KEY",
            "WEATHERLINK_API_SECRET",
        ):
            self.assertIn(var, env_text)
        self.assertNotIn("prod_secret", env_text)

    def test_job_schedules_kill_switches_redaction_and_smoke_suite(self) -> None:
        self.assertEqual(JOB_SCHEDULES["usgs-current"]["cadence_seconds"], 600)
        self.assertEqual(JOB_SCHEDULES["weatherlink-current"]["cadence_seconds"], 300)
        self.assertTrue(is_provider_enabled("usgs", {"OBS_ENABLE_USGS": "true"}))
        self.assertFalse(is_provider_enabled("weatherlink", {"OBS_ENABLE_WEATHERLINK": "false"}))

        red = redact_secrets("failed https://key:mysecret@api.weatherlink.com/v2/current?api-signature=abc12345")
        self.assertNotIn("mysecret", red)
        self.assertNotIn("abc12345", red)

        smoke = run_smoke_suite()
        self.assertEqual(smoke["baseline_usgs"]["exit_code"], 0)
        self.assertEqual(len(smoke["skipped_interval_catchup"]["catchup_windows"]), 2)
        self.assertEqual(smoke["stuck_job_timeout"]["exit_code"], 1)
        self.assertEqual(smoke["retry_recovery"]["attempts"], 2)
        self.assertEqual(smoke["provider_isolation"]["weatherlink"]["exit_code"], 1)
        self.assertEqual(smoke["provider_isolation"]["usgs"]["exit_code"], 0)

    def test_cli_fixture_entrypoint_exits_cleanly(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", "deploy/railway/observations/job_runner.py", "--job", "usgs-current", "--fixture"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout.strip())
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["job"], "usgs-current")


if __name__ == "__main__":
    unittest.main()
