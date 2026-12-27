"""Railway short-lived worker wrapper: timeouts, locking, catch-up, redaction, and clean exit (#139)."""

from __future__ import annotations

import argparse
import concurrent.futures
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

JOB_SCHEDULES: dict[str, dict[str, Any]] = {
    "usgs-current": {
        "provider": "usgs",
        "cadence_seconds": 600,
        "cron_utc": "*/10 * * * *",
        "default_timeout_s": 120,
        "entry": "python -B -m observations.providers.usgs.current",
    },
    "usgs-reconcile": {
        "provider": "usgs",
        "cadence_seconds": 86400,
        "cron_utc": "20 3 * * *",
        "default_timeout_s": 420,
        "entry": "python -B -m observations.providers.usgs.history --reconcile",
    },
    "usgs-backfill": {
        "provider": "usgs",
        "cadence_seconds": None,
        "cron_utc": None,
        "default_timeout_s": 900,
        "entry": "python -B -m observations.providers.usgs.history --backfill",
    },
    "weatherlink-current": {
        "provider": "weatherlink",
        "cadence_seconds": 300,
        "cron_utc": "*/5 * * * *",
        "default_timeout_s": 120,
        "entry": "node environment/current/cli.mjs",
    },
    "weatherlink-archive": {
        "provider": "weatherlink",
        "cadence_seconds": 3600,
        "cron_utc": "15 * * * *",
        "default_timeout_s": 300,
        "entry": "node environment/archive/cli.mjs --reconcile",
    },
    "weatherlink-backfill": {
        "provider": "weatherlink",
        "cadence_seconds": None,
        "cron_utc": None,
        "default_timeout_s": 900,
        "entry": "node environment/archive/cli.mjs --backfill",
    },
    "nwps-current": {
        "provider": "nwps",
        "cadence_seconds": 600,
        "cron_utc": "*/10 * * * *",
        "default_timeout_s": 240,
        "entry": "python -B -m observations.water_forecast.worker --current",
    },
    "nwps-reconcile": {
        "provider": "nwps",
        "cadence_seconds": 86400,
        "cron_utc": "50 3 * * *",
        "default_timeout_s": 420,
        "entry": "python -B -m observations.water_forecast.worker --reconcile",
    },
    "nwps-backfill": {
        "provider": "nwps",
        "cadence_seconds": None,
        "cron_utc": None,
        "default_timeout_s": 1800,
        "entry": "python -B -m observations.water_forecast.worker --backfill",
    },
    "summaries-nightly": {
        "provider": "shared",
        "cadence_seconds": 86400,
        "cron_utc": "30 5 * * *",
        "default_timeout_s": 300,
        "entry": "python -B -m observations.providers.usgs.summaries --rebuild",
    },
}

SECRET_ENV_NAMES = (
    "OBS_DB_READ_URL",
    "OBS_DB_WRITE_URL",
    "OBS_DB_MIGRATE_URL",
    "WEATHERLINK_API_KEY",
    "WEATHERLINK_API_SECRET",
    "WEATHERLINK_STATION_ID",
    "RAILWAY_API_TOKEN",
)

DSN_RE = re.compile(r"(?i)postgres(?:ql)?://[^\s\"']+")
CRED_URL_RE = re.compile(r"(https?://)([^:@\s]+):([^@\s]+)@")
HEADER_SECRET_RE = re.compile(r"(?i)(api[-_]?key|api[-_]?secret|api[-_]?signature|authorization|password|token)\s*[:=]\s*([^\s,;\"']+)")

_EXTENSION_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def register_job_handler(job_name: str, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    """Extension point allowing provider modules to register runnable job handlers."""
    _EXTENSION_HANDLERS[job_name] = handler


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    if not text:
        return ""
    scrubbed = text
    for name in SECRET_ENV_NAMES:
        val = os.environ.get(name, "")
        if val and len(val) >= 4:
            scrubbed = scrubbed.replace(val, "[REDACTED]")
    for sec in extra_secrets or []:
        if sec and len(sec) >= 4:
            scrubbed = scrubbed.replace(sec, "[REDACTED]")
    scrubbed = CRED_URL_RE.sub(r"\1[REDACTED]:[REDACTED]@", scrubbed)
    scrubbed = DSN_RE.sub("postgresql://[REDACTED]", scrubbed)
    scrubbed = HEADER_SECRET_RE.sub(r"\1=[REDACTED]", scrubbed)
    return scrubbed


def is_provider_enabled(provider: str, env: dict[str, str] | None = None) -> bool:
    src = env if env is not None else os.environ
    if provider == "usgs":
        return src.get("OBS_ENABLE_USGS", "true").lower() == "true"
    if provider == "weatherlink":
        return src.get("OBS_ENABLE_WEATHERLINK", "false").lower() == "true"
    if provider == "nwps":
        return src.get("OBS_ENABLE_NWPS", "false").lower() == "true"
    return True


def _utc_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _checkpoint_path(state_dir: Path, job: str) -> Path:
    return state_dir / f"{job}.checkpoint.json"


def _compute_catchup_windows(
    *,
    last_success_iso: str | None,
    now_dt: datetime,
    cadence_s: int | None,
    max_windows: int = 12,
) -> list[dict[str, str]]:
    if not cadence_s or not last_success_iso:
        return []
    last_dt = datetime.fromisoformat(last_success_iso.replace("Z", "+00:00")).astimezone(timezone.utc)
    missed = int((now_dt - last_dt).total_seconds() // cadence_s) - 1
    if missed <= 0:
        return []
    count = min(missed, max_windows)
    windows = []
    for idx in range(count):
        w_start = last_dt + timedelta(seconds=cadence_s * idx)
        w_end = w_start + timedelta(seconds=cadence_s)
        windows.append(
            {
                "start": w_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": w_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
    return windows


def _default_fixture_handler(ctx: dict[str, Any]) -> dict[str, Any]:
    job = ctx["job"]
    spec = JOB_SCHEDULES[job]
    if ctx["mode"] == "fixture":
        return {
            "status": "ok",
            "job": job,
            "provider": spec["provider"],
            "mode": "fixture",
            "catchup_count": len(ctx["catchup_windows"]),
            "processed": 1 + len(ctx["catchup_windows"]),
        }
    entry_parts = spec["entry"].split()
    proc = subprocess.run(
        entry_parts,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=ctx["timeout_s"],
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(redact_secrets(proc.stderr.strip() or f"Exit code {proc.returncode}"))
    return {
        "status": "ok",
        "job": job,
        "provider": spec["provider"],
        "mode": "live",
        "stdout": redact_secrets(proc.stdout.strip()),
    }


def run_job(
    job: str,
    *,
    mode: str = "fixture",
    timeout_s: int | None = None,
    retries: int = 2,
    backoff_s: float = 0.05,
    state_dir: Path | None = None,
    now_dt: datetime | None = None,
    env: dict[str, str] | None = None,
    handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if job not in JOB_SCHEDULES:
        raise ValueError(f"Unknown job: {job!r}")
    spec = JOB_SCHEDULES[job]
    provider = spec["provider"]
    if not is_provider_enabled(provider, env=env) and mode != "fixture":
        return {
            "job": job,
            "provider": provider,
            "status": "disabled",
            "exit_code": 0,
            "reason": f"Provider {provider} disabled via kill switch",
        }

    sdir = state_dir or Path(os.environ.get("OBS_STATE_DIR", tempfile.gettempdir())) / "obs-worker-state"
    sdir.mkdir(parents=True, exist_ok=True)
    lock_path = sdir / f"{job}.lock"
    cp_path = _checkpoint_path(sdir, job)
    eff_timeout = int(timeout_s or spec["default_timeout_s"])
    cur_dt = _utc_now(now_dt)

    prior_cp = json.loads(cp_path.read_text(encoding="utf-8")) if cp_path.is_file() else {}
    catchup = _compute_catchup_windows(
        last_success_iso=prior_cp.get("last_success"),
        now_dt=cur_dt,
        cadence_s=spec["cadence_seconds"],
    )

    fn = handler or _EXTENSION_HANDLERS.get(job) or _default_fixture_handler
    ctx = {
        "job": job,
        "provider": provider,
        "mode": mode,
        "timeout_s": eff_timeout,
        "now_utc": cur_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "catchup_windows": catchup,
    }

    with lock_path.open("w", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {
                "job": job,
                "provider": provider,
                "status": "locked_skipped",
                "exit_code": 0,
                "reason": "Another worker instance holds the job lock",
            }

        attempts = 0
        last_err: str | None = None
        for idx in range(max(1, retries + 1)):
            attempts += 1
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            fut = pool.submit(fn, ctx)
            try:
                res = fut.result(timeout=eff_timeout)
                pool.shutdown(wait=False, cancel_futures=True)
                cp_data = {
                    "job": job,
                    "last_success": ctx["now_utc"],
                    "attempts": attempts,
                }
                cp_path.write_text(json.dumps(cp_data, indent=2) + "\n", encoding="utf-8")
                return {
                    "job": job,
                    "provider": provider,
                    "status": "ok",
                    "exit_code": 0,
                    "attempts": attempts,
                    "catchup_windows": catchup,
                    "result": res,
                    "timestamp": ctx["now_utc"],
                }
            except concurrent.futures.TimeoutError:
                pool.shutdown(wait=False, cancel_futures=True)
                last_err = f"Job {job} timed out after {eff_timeout}s"
            except Exception as exc:
                pool.shutdown(wait=False, cancel_futures=True)
                last_err = redact_secrets(str(exc))

            if idx < retries:
                time.sleep(backoff_s * (2**idx))

        return {
            "job": job,
            "provider": provider,
            "status": "failed",
            "exit_code": 1,
            "attempts": attempts,
            "catchup_windows": catchup,
            "error": last_err,
            "timestamp": ctx["now_utc"],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Town of Provincetown V4 Railway job wrapper.")
    parser.add_argument("--job", required=True, choices=sorted(JOB_SCHEDULES.keys()))
    parser.add_argument("--fixture", action="store_true", help="Run offline fixture mode")
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--retries", type=int, default=2)
    args = parser.parse_args(argv)

    res = run_job(
        args.job,
        mode="fixture" if args.fixture else "live",
        timeout_s=args.timeout,
        retries=args.retries,
    )
    print(redact_secrets(json.dumps(res, sort_keys=True)))
    return int(res["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
