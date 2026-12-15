"""Isolated Railway fixture runner exercising scheduled jobs, history corrections, concurrent reads, and health (#147)."""

from __future__ import annotations

import concurrent.futures
import json
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from deploy.railway.observations.job_runner import run_job
from observations.providers.usgs.summaries import rebuild_pending_invalidations
from observations.providers.usgs.current import build_usgs_health_event

from .compose import RuntimeStack


def _synthetic_usgs_row(
    obs_iso: str,
    val: float,
    *,
    kind: str,
    rev_iso: str | None = None,
    approval: str = "Provisional",
) -> dict[str, Any]:
    obs_dt = datetime.fromisoformat(obs_iso.replace("Z", "+00:00"))
    return {
        "version": 1,
        "dataset": "water.observed-usgs-macmillan" if kind == "current" else "water.history-usgs-macmillan",
        "edition": "2026-12-15.1-fixture",
        "station": "usgs-macmillan",
        "sensor": "gage_height",
        "source": "usgs",
        "series": "5a8911f1ef0b473dbbb3e5f0ea5618b5",
        "statistic": "00011",
        "kind": kind,
        "observed_at": obs_iso,
        "window_start_at": None,
        "window_end_at": None,
        "interval_s": 0,
        "retrieved_at": "2026-12-15T06:00:00Z",
        "provider_revised_at": rev_iso or obs_iso,
        "expires_at": (obs_dt + timedelta(seconds=1200)).strftime("%Y-%m-%dT%H:%M:%SZ") if kind == "current" else None,
        "values": {"gage_height_ft_navd88": val},
        "units": {"gage_height_ft_navd88": "ft"},
        "vertical_reference": {"datum": "NAVD88", "epoch": None, "units": "ft", "positive": "up"},
        "quality": "provisional" if approval == "Provisional" else "approved",
        "approval_status": approval,
        "qualifier": None,
        "permitted_fields": ["gage_height_ft_navd88", "approval_status", "qualifier"],
        "attribution": "U.S. Geological Survey (USGS) National Water Information System, via Town of Provincetown",
        "mapping_version": "usgs-v1",
        "withdrawn": False,
        "synthetic": True,
    }


def _synthetic_weather_row(obs_iso: str, sensor: str, values: dict[str, Any], units: dict[str, str]) -> dict[str, Any]:
    obs_dt = datetime.fromisoformat(obs_iso.replace("Z", "+00:00"))
    return {
        "version": 1,
        "dataset": "weather.observed-harbor",
        "edition": "2026-12-15.1-fixture",
        "station": "harbor-weather",
        "sensor": sensor,
        "source": "weatherlink",
        "series": f"fixture-{sensor}",
        "kind": "current",
        "observed_at": obs_iso,
        "window_start_at": None,
        "window_end_at": None,
        "interval_s": 0,
        "retrieved_at": "2026-12-15T06:00:00Z",
        "provider_revised_at": obs_iso,
        "expires_at": (obs_dt + timedelta(seconds=900)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "values": values,
        "units": units,
        "vertical_reference": None,
        "quality": "ok",
        "approval_status": "Fixture",
        "qualifier": None,
        "permitted_fields": sorted(values.keys()),
        "attribution": "Town of Provincetown via Davis WeatherLink",
        "mapping_version": "wl-fixture-v1",
        "withdrawn": False,
        "synthetic": True,
    }


def run_isolated_fixture_pipeline(
    stack: RuntimeStack,
    *,
    now_dt: datetime | None = None,
    worker_threads: int = 4,
) -> dict[str, Any]:
    """Run scheduled fixture workers, bounded backfill, correction+invalidation, concurrent API reads, and #145 health."""
    cur_dt = (now_dt or datetime(2026, 12, 15, 6, 5, tzinfo=timezone.utc)).astimezone(timezone.utc)
    timings_ms: dict[str, float] = {}

    with tempfile.TemporaryDirectory() as tmpdir:
        state_dir = Path(tmpdir)

        # 1. Scheduled worker execution honoring provider kill switches
        t0 = time.monotonic()

        def _usgs_job_handler(_ctx: dict[str, Any]) -> dict[str, Any]:
            if not stack.config["enable_usgs"]:
                return {"status": "disabled"}
            res = stack.store.put_batch(
                [
                    _synthetic_usgs_row("2026-12-15T05:54:00Z", -0.25, kind="current"),
                    _synthetic_usgs_row("2026-12-15T06:00:00Z", 0.0, kind="current"),
                ]
            )
            latest = stack.store.latest("usgs-macmillan", kind="current", now=cur_dt).get("gage_height")
            ev = build_usgs_health_event(
                now_dt=cur_dt,
                latest_entry=latest,
                http_status=200,
                checks={"fixture_isolation": True},
            )
            stack.store.record_health_event(ev)
            stack.store.set_checkpoint("usgs-current", {"last_observed_at": "2026-12-15T06:00:00Z"})
            return {"status": "ok", "put": res}

        def _wl_job_handler(_ctx: dict[str, Any]) -> dict[str, Any]:
            if not stack.config["enable_weatherlink"]:
                return {"status": "disabled"}
            res = stack.store.put_batch(
                [
                    _synthetic_weather_row(
                        "2026-12-15T06:00:00Z",
                        "outdoor",
                        {"wind_speed_kt": 12.4, "wind_gust_kt": 16.0, "temp_f": 38.2, "rain_in": 0.0},
                        {"wind_speed_kt": "kn", "wind_gust_kt": "kn", "temp_f": "degF", "rain_in": "in"},
                    ),
                    _synthetic_weather_row(
                        "2026-12-15T06:00:00Z",
                        "barometer",
                        {"bar_sea_level_inhg": 29.92},
                        {"bar_sea_level_inhg": "inHg"},
                    ),
                ]
            )
            return {"status": "ok", "put": res}

        job_usgs = run_job(
            "usgs-current",
            mode="fixture",
            state_dir=state_dir,
            now_dt=cur_dt,
            handler=_usgs_job_handler,
        )
        job_wl = run_job(
            "weatherlink-current",
            mode="fixture",
            state_dir=state_dir,
            now_dt=cur_dt,
            env={"OBS_ENABLE_WEATHERLINK": "true" if stack.config["enable_weatherlink"] else "false"},
            handler=_wl_job_handler,
        )
        if not stack.config["enable_weatherlink"]:
            wl_disabled_check = run_job(
                "weatherlink-current",
                mode="live",
                state_dir=state_dir,
                now_dt=cur_dt,
                env={"OBS_ENABLE_WEATHERLINK": "false"},
            )
        else:
            wl_disabled_check = {"status": "enabled"}
        timings_ms["workers_ms"] = round((time.monotonic() - t0) * 1000, 2)

        # 2. Bounded historical backfill + correction -> triggers invalidation + summary rebuild
        t1 = time.monotonic()
        if stack.config["enable_usgs"]:
            stack.store.put_batch(
                [
                    _synthetic_usgs_row(f"2026-12-14T{h:02d}:00:00Z", -0.5 + h * 0.2, kind="archive", approval="Approved")
                    for h in range(4, 24)
                ]
            )
            stack.store.put_batch(
                [
                    _synthetic_usgs_row(
                        "2026-12-14T12:00:00Z",
                        4.85,
                        kind="archive",
                        rev_iso="2026-12-15T05:00:00Z",
                        approval="Approved",
                    )
                ]
            )
            invalidation_res = rebuild_pending_invalidations(
                stack.store,
                history_edition="2026-12-15.1-fixture",
                withhold_min_coverage=0.1,
                allow_synthetic=True,
            )
        else:
            invalidation_res = {"dates_rebuilt": []}
        timings_ms["history_and_correction_ms"] = round((time.monotonic() - t1) * 1000, 2)

        # 3. Concurrent API reads across multiple threads
        t2 = time.monotonic()
        endpoints = []
        if stack.config["enable_usgs"]:
            endpoints.extend(
                [
                    ("/v1/environment/stations/usgs-macmillan/latest", ""),
                    ("/v1/environment/stations/usgs-macmillan/history", "start=2026-12-14T00:00:00Z&end=2026-12-15T00:00:00Z&kind=archive&limit=50"),
                ]
            )
        if stack.config["enable_weatherlink"]:
            endpoints.append(("/v1/environment/stations/harbor-weather/latest", ""))

        def _hit(target: tuple[str, str]) -> int:
            path, qs = target
            code, _, _body = stack.api.handle_request("GET", path, query_string=qs, client_ip="198.51.100.10", now=cur_dt)
            return code

        read_codes: list[int] = []
        if endpoints:
            with concurrent.futures.ThreadPoolExecutor(max_workers=worker_threads) as pool:
                read_codes = list(pool.map(_hit, endpoints * 3))
        timings_ms["concurrent_reads_ms"] = round((time.monotonic() - t2) * 1000, 2)

        # 4. Evaluate #145 health suite without upstream requests
        t3 = time.monotonic()
        health_report = stack.evaluate_health(now_dt=cur_dt)
        timings_ms["health_eval_ms"] = round((time.monotonic() - t3) * 1000, 2)

        # Inspect sample latest payload
        latest_status_code = None
        if stack.config["enable_usgs"]:
            latest_status_code, _, raw = stack.api.handle_request(
                "GET",
                "/v1/environment/stations/usgs-macmillan/latest",
                now=cur_dt,
            )
            latest_payload = json.loads(raw) if latest_status_code == 200 else None
        else:
            latest_payload = None

        return {
            "job_usgs": job_usgs,
            "job_weatherlink": job_wl,
            "weatherlink_disabled_check": wl_disabled_check,
            "invalidation_rebuilt": invalidation_res,
            "concurrent_read_codes": read_codes,
            "latest_status_code": latest_status_code,
            "latest_payload_status": (latest_payload or {}).get("status"),
            "health_summary": health_report["summary"],
            "stats": stack.store.stats(),
            "timings_ms": timings_ms,
        }
