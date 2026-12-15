"""Local fixture smoke test exercising timeouts, catch-up, retries, redaction, and isolation (#139)."""

from __future__ import annotations

import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deploy.railway.observations.job_runner import redact_secrets, run_job


def run_smoke_suite() -> dict[str, dict]:
    results: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as tmp:
        sdir = Path(tmp)
        t0 = datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc)

        # 1. Baseline fixture run succeeds and writes checkpoint
        r_ok = run_job("usgs-current", mode="fixture", state_dir=sdir, now_dt=t0)
        assert r_ok["exit_code"] == 0, r_ok
        results["baseline_usgs"] = r_ok

        # 2. Skipped 30 minutes -> computes 2 missed 10-minute catch-up windows
        r_catchup = run_job(
            "usgs-current",
            mode="fixture",
            state_dir=sdir,
            now_dt=t0 + timedelta(minutes=30),
        )
        assert r_catchup["exit_code"] == 0
        assert len(r_catchup["catchup_windows"]) == 2
        results["skipped_interval_catchup"] = r_catchup

        # 3. Stuck job terminates cleanly with timeout error and exit_code=1
        def stuck_handler(_ctx):
            time.sleep(0.5)
            return {"status": "late"}

        r_timeout = run_job(
            "weatherlink-current",
            mode="fixture",
            timeout_s=0.1,  # type: ignore[arg-type]
            retries=0,
            state_dir=sdir,
            now_dt=t0,
            handler=stuck_handler,
        )
        assert r_timeout["exit_code"] == 1
        assert "timed out" in r_timeout["error"]
        results["stuck_job_timeout"] = r_timeout

        # 4. Manual retry after transient failure succeeds
        calls = {"count": 0}

        def flaky_handler(_ctx):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("Transient error with https://user:secret@api.weatherlink.com")
            return {"status": "recovered"}

        r_retry = run_job(
            "weatherlink-current",
            mode="fixture",
            retries=1,
            backoff_s=0.01,
            state_dir=sdir,
            now_dt=t0 + timedelta(minutes=5),
            handler=flaky_handler,
        )
        assert r_retry["exit_code"] == 0
        assert r_retry["attempts"] == 2
        results["retry_recovery"] = r_retry

        # 5. Provider isolation: WeatherLink failure leaves USGS unaffected
        def failing_wl(_ctx):
            raise RuntimeError("WeatherLink 429 API_KEY=wl_demo_secret")

        wl_fail = run_job(
            "weatherlink-current",
            mode="fixture",
            retries=0,
            state_dir=sdir,
            now_dt=t0 + timedelta(minutes=10),
            handler=failing_wl,
        )
        usgs_after = run_job(
            "usgs-current",
            mode="fixture",
            state_dir=sdir,
            now_dt=t0 + timedelta(minutes=40),
        )
        assert wl_fail["exit_code"] == 1
        assert "[REDACTED]" in wl_fail["error"]
        assert "wl_demo_secret" not in wl_fail["error"]
        assert usgs_after["exit_code"] == 0
        results["provider_isolation"] = {"weatherlink": wl_fail, "usgs": usgs_after}

        # 6. Redaction check
        scrubbed = redact_secrets("postgresql://obs_write:pw123@postgres.railway.internal:5432/observations")
        assert "pw123" not in scrubbed
        results["redaction"] = {"scrubbed": scrubbed}

    return results


if __name__ == "__main__":
    out = run_smoke_suite()
    print(f"Smoke suite passed: {sorted(out.keys())}")
