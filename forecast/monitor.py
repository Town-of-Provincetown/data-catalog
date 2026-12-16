"""Freshness, completeness, clock-skew, and outage monitor for V3 operational feeds."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .timegrid import format_utc, parse_utc
from .validator import (
    validate_health_report,
    validate_manifest,
    validate_monitoring_policy,
    validate_subset,
    verify_run_checksums,
)

USER_AGENT = "TownOfProvincetown-ForecastMonitor/1.0 (+https://town-of-provincetown.github.io/data-catalog/)"
DEFAULT_POLICY_PATH = Path(__file__).resolve().parent / "monitoring_policy.json"
DEFAULT_FORECASTS_ROOT = Path("browser/data/forecasts")
DEFAULT_HEALTH_OUTPUT = Path("browser/data/operational-health.json")


def _parse_any_ts(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _request_with_policy(
    url: str,
    policy_feed: dict[str, Any],
    *,
    method: str = "GET",
    timeout: int = 15,
    fixture_map: dict[str, Any] | None = None,
    url_cache: dict[str, tuple[int, bytes, str | None]] | None = None,
    cache_key: str | None = None,
) -> tuple[int, bytes, str | None]:
    feed_id = policy_feed["feed_id"]
    if fixture_map:
        entry = fixture_map.get(feed_id)
        if entry is None:
            entry = fixture_map.get(url)
        if entry is not None:
            if entry.get("error"):
                return int(entry.get("status_code") or 0), b"", str(entry["error"])
            body = entry.get("body", "")
            raw = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else str(body).encode("utf-8")
            return int(entry.get("status_code", 200)), raw, None

    if url_cache is not None and cache_key and cache_key in url_cache:
        return url_cache[cache_key]

    attempts = max(1, int(policy_feed.get("retry_attempts", 1)))
    backoffs = [float(b) for b in policy_feed.get("retry_backoff_seconds", [0.5])]
    min_wait = float(policy_feed.get("rate_limit_min_interval_seconds", 0.0))

    status_code = 0
    payload = b""
    err_msg: str | None = None

    for idx in range(attempts):
        if min_wait > 0 and idx == 0:
            time.sleep(min(min_wait, 0.25))
        req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status_code = int(resp.status)
                payload = b"" if method == "HEAD" else resp.read(4 * 1024 * 1024)
                err_msg = None
                break
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (403, 404, 405, 501):
                # Some hosts disallow HEAD; try tiny GET range instead.
                try:
                    req2 = urllib.request.Request(url, method="GET", headers={"User-Agent": USER_AGENT, "Range": "bytes=0-255"})
                    with urllib.request.urlopen(req2, timeout=timeout) as resp2:
                        status_code = int(resp2.status)
                        payload = resp2.read(256)
                        err_msg = None
                        break
                except Exception as exc2:
                    err_msg = f"HTTP fallback error: {exc2}"
                    status_code = int(getattr(exc2, "code", 0) or exc.code)
            else:
                status_code = int(exc.code)
                err_msg = f"HTTP {exc.code}: {exc.reason}"
                if exc.code not in (429, 500, 502, 503, 504):
                    break
        except Exception as exc:
            status_code = 0
            err_msg = f"Network error: {exc}"

        if idx + 1 < attempts:
            delay = backoffs[min(idx, len(backoffs) - 1)]
            time.sleep(min(delay, 2.0))

    result = (status_code, payload, err_msg)
    if url_cache is not None and cache_key:
        url_cache[cache_key] = result
    return result


def _build_live_probe_url(policy_feed: dict[str, Any], manifest: dict[str, Any] | None, now_dt: datetime) -> str:
    feed_id = policy_feed["feed_id"]
    base_url = policy_feed["url"]
    if feed_id == "water.astronomical":
        day = now_dt.astimezone(timezone.utc).strftime("%Y%m%d")
        qs = urllib.parse.urlencode(
            {
                "product": "predictions",
                "application": "ptown-harbor-tools",
                "station": "8446121",
                "datum": "MLLW",
                "units": "english",
                "time_zone": "gmt",
                "format": "json",
                "begin_date": day,
                "end_date": day,
            }
        )
        return f"{base_url}?{qs}"

    if manifest and feed_id.startswith("forecast."):
        run_dt = parse_utc(manifest["run_time"])
        ymd = run_dt.strftime("%Y%m%d")
        cyc = run_dt.strftime("%H")
        stamp = f"{ymd}{cyc}0000"
        if feed_id in ("forecast.wind.gfs", "forecast.pressure.gfs"):
            return f"https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{ymd}/{cyc}/atmos/gfs.t{cyc}z.pgrb2.0p25.f000.idx"
        if feed_id in ("forecast.wind.hrrr", "forecast.pressure.hrrr"):
            return f"https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{ymd}/conus/hrrr.t{cyc}z.wrfsfcf00.grib2.idx"
        if feed_id in ("forecast.wind.ecmwf-ifs", "forecast.pressure.ecmwf-ifs"):
            return f"https://data.ecmwf.int/forecasts/{ymd}/{cyc}z/ifs/0p25/oper/{stamp}-0h-oper-fc.index"
        if feed_id in ("forecast.wind.dwd-icon", "forecast.pressure.dwd-icon"):
            run_tag = urllib.parse.quote(run_dt.strftime("%Y-%m-%dT%H:%M"), safe="")
            return f"https://opendata.dwd.de/weather/nwp/v1/m/icon/p/PMSL/r/{run_tag}/s/PT000H00M.grib2"
        if feed_id == "forecast.waves.gfswave":
            return f"https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{ymd}/{cyc}/wave/gridded/gfswave.t{cyc}z.atlocn.0p16.f000.grib2.idx"
        if feed_id == "forecast.waves.ecmwf-wam":
            return f"https://data.ecmwf.int/forecasts/{ymd}/{cyc}z/ifs/0p25/wave/{stamp}-0h-wave-fc.index"
        if feed_id == "forecast.waves.dwd-gwam":
            ymdh = run_dt.strftime("%Y%m%d%H")
            return f"https://opendata.dwd.de/weather/maritime/wave_models/gwam/grib/{cyc}/swh/GWAM_SWH_{ymdh}_000.grib2.bz2"
    return base_url


def _retain_last_good(
    prior: dict[str, Any] | None,
    fallback_source: str | None,
    fallback_run: str | None,
    fallback_expires: str | None,
    fallback_last_success: str | None,
) -> tuple[bool, str | None, str | None, str | None, str | None]:
    if prior and prior.get("last_success"):
        return (
            True,
            prior.get("source_time") or fallback_source,
            prior.get("run_time") if prior.get("run_time") is not None else fallback_run,
            prior.get("expires_at") or fallback_expires,
            prior.get("last_success"),
        )
    if fallback_last_success and fallback_source:
        return (True, fallback_source, fallback_run, fallback_expires, fallback_last_success)
    return (False, fallback_source, fallback_run, fallback_expires, fallback_last_success)


def _evaluate_api_feed(
    policy_feed: dict[str, Any],
    now_dt: datetime,
    *,
    prior: dict[str, Any] | None,
    simulated_outage: bool,
    fixture_map: dict[str, Any] | None,
    url_cache: dict[str, tuple[int, bytes, str | None]],
    timeout: int,
) -> dict[str, Any]:
    feed_id = policy_feed["feed_id"]
    max_age = int(policy_feed["max_age_seconds"])
    max_skew = int(policy_feed["max_future_skew_seconds"])
    next_expected = format_utc(now_dt + timedelta(seconds=int(policy_feed["check_interval_seconds"])))
    last_attempt = format_utc(now_dt)

    if simulated_outage:
        retained, src_t, run_t, exp_t, last_ok = _retain_last_good(prior, None, None, None, None)
        age = int((now_dt - _parse_any_ts(src_t)).total_seconds()) if src_t else None
        return {
            "feed_id": feed_id,
            "dataset": policy_feed["dataset"],
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "provider_failure",
            "warning": True,
            "source_time": src_t,
            "run_time": run_t,
            "last_attempt": last_attempt,
            "last_success": last_ok,
            "next_expected_update": next_expected,
            "expires_at": exp_t,
            "age_seconds": age,
            "max_age_seconds": max_age,
            "http_status": 503,
            "retained_last_good": retained,
            "failure_reason": f"Simulated outage active for {feed_id} (last good state retained without fabrication)",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"simulated_outage": True, "required_fields_ok": False},
        }

    probe_url = _build_live_probe_url(policy_feed, None, now_dt)
    cache_key = f"GET::{probe_url}"
    status_code, body, net_err = _request_with_policy(
        probe_url,
        policy_feed,
        method="GET",
        timeout=timeout,
        fixture_map=fixture_map,
        url_cache=url_cache,
        cache_key=cache_key,
    )

    if net_err or status_code < 200 or status_code >= 300:
        retained, src_t, run_t, exp_t, last_ok = _retain_last_good(prior, None, None, None, None)
        age = int((now_dt - _parse_any_ts(src_t)).total_seconds()) if src_t else None
        return {
            "feed_id": feed_id,
            "dataset": policy_feed["dataset"],
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "provider_failure",
            "warning": True,
            "source_time": src_t,
            "run_time": run_t,
            "last_attempt": last_attempt,
            "last_success": last_ok,
            "next_expected_update": next_expected,
            "expires_at": exp_t,
            "age_seconds": age,
            "max_age_seconds": max_age,
            "http_status": status_code,
            "retained_last_good": retained,
            "failure_reason": net_err or f"HTTP {status_code}",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"http_ok": False, "shared_url": policy_feed["url"]},
        }

    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception as exc:
        retained, src_t, run_t, exp_t, last_ok = _retain_last_good(prior, None, None, None, None)
        return {
            "feed_id": feed_id,
            "dataset": policy_feed["dataset"],
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "missing_data",
            "warning": True,
            "source_time": src_t,
            "run_time": run_t,
            "last_attempt": last_attempt,
            "last_success": last_ok,
            "next_expected_update": next_expected,
            "expires_at": exp_t,
            "age_seconds": int((now_dt - _parse_any_ts(src_t)).total_seconds()) if src_t else None,
            "max_age_seconds": max_age,
            "http_status": status_code,
            "retained_last_good": retained,
            "failure_reason": f"Malformed JSON payload: {exc}",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"http_ok": True, "json_valid": False},
        }

    if not isinstance(payload, dict) or payload.get("synthetic") is True or payload.get("data_kind") == "simulation":
        retained, src_t, run_t, exp_t, last_ok = _retain_last_good(prior, None, None, None, None)
        return {
            "feed_id": feed_id,
            "dataset": policy_feed["dataset"],
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "missing_data",
            "warning": True,
            "source_time": src_t,
            "run_time": run_t,
            "last_attempt": last_attempt,
            "last_success": last_ok,
            "next_expected_update": next_expected,
            "expires_at": exp_t,
            "age_seconds": int((now_dt - _parse_any_ts(src_t)).total_seconds()) if src_t else None,
            "max_age_seconds": max_age,
            "http_status": status_code,
            "retained_last_good": retained,
            "failure_reason": "Simulation or invalid payload rejected as operational data",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"http_ok": True, "rejected_simulation": True},
        }

    source_dt: datetime | None = None
    run_dt: datetime | None = None
    missing_reason: str | None = None

    if feed_id == "water.observed":
        obs_list = ((payload.get("observed") or {}).get("data")) or []
        valid_obs = [x for x in obs_list if isinstance(x, dict) and isinstance(x.get("primary"), (int, float)) and x["primary"] > -900]
        dts = [_parse_any_ts(x.get("validTime")) for x in valid_obs]
        dts = [d for d in dts if d is not None]
        if not valid_obs or not dts:
            missing_reason = "Missing valid PVHM3 observed.data[].validTime/primary entries"
        else:
            source_dt = max(dts)

    elif feed_id == "water.forecast":
        fc_obj = payload.get("forecast") or {}
        fc_data = fc_obj.get("data") or []
        valid_fc = [x for x in fc_data if isinstance(x, dict) and isinstance(x.get("primary"), (int, float)) and x["primary"] > -900]
        issued_dt = _parse_any_ts(fc_obj.get("issuedTime"))
        if not valid_fc or issued_dt is None:
            missing_reason = "Missing valid PVHM3 forecast.issuedTime or forecast.data[]"
        else:
            source_dt = issued_dt
            run_dt = issued_dt

    elif feed_id == "water.astronomical":
        preds = payload.get("predictions") or []
        valid_t = [_parse_any_ts(p.get("t")) for p in preds if isinstance(p, dict) and p.get("v") is not None]
        valid_t = [t for t in valid_t if t is not None]
        if not valid_t:
            missing_reason = "Missing CO-OPS 8446121 harmonic predictions[]"
        else:
            source_dt = now_dt if min(valid_t) <= now_dt <= max(valid_t) else min(valid_t)

    elif feed_id == "wind.observed":
        props = payload.get("properties") or {}
        ts_dt = _parse_any_ts(props.get("timestamp"))
        ws = (props.get("windSpeed") or {}).get("value") if isinstance(props.get("windSpeed"), dict) else None
        wd = (props.get("windDirection") or {}).get("value") if isinstance(props.get("windDirection"), dict) else None
        if ts_dt is None or (ws is None and wd is None):
            missing_reason = "Missing NWS KPVC timestamp or wind fields"
        else:
            source_dt = ts_dt

    if missing_reason or source_dt is None:
        retained, src_t, run_t, exp_t, last_ok = _retain_last_good(prior, None, None, None, None)
        return {
            "feed_id": feed_id,
            "dataset": policy_feed["dataset"],
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "missing_data",
            "warning": True,
            "source_time": src_t,
            "run_time": run_t,
            "last_attempt": last_attempt,
            "last_success": last_ok,
            "next_expected_update": next_expected,
            "expires_at": exp_t,
            "age_seconds": int((now_dt - _parse_any_ts(src_t)).total_seconds()) if src_t else None,
            "max_age_seconds": max_age,
            "http_status": status_code,
            "retained_last_good": retained,
            "failure_reason": missing_reason or "Missing timestamp",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"http_ok": True, "required_fields_ok": False},
        }

    age_seconds = int((now_dt - source_dt).total_seconds())
    source_iso = format_utc(source_dt)
    run_iso = format_utc(run_dt) if run_dt else None
    expires_iso = format_utc(source_dt + timedelta(seconds=max_age))

    if age_seconds < -max_skew:
        retained, src_t, ret_run, exp_t, last_ok = _retain_last_good(prior, source_iso, run_iso, expires_iso, None)
        return {
            "feed_id": feed_id,
            "dataset": policy_feed["dataset"],
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "missing_data",
            "warning": True,
            "source_time": src_t,
            "run_time": ret_run,
            "last_attempt": last_attempt,
            "last_success": last_ok,
            "next_expected_update": next_expected,
            "expires_at": exp_t,
            "age_seconds": age_seconds,
            "max_age_seconds": max_age,
            "http_status": status_code,
            "retained_last_good": retained,
            "failure_reason": f"Clock skew rejected: source_time {source_iso} leads UTC now by {-age_seconds}s (limit {max_skew}s)",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"http_ok": True, "clock_skew_ok": False},
        }

    if age_seconds > max_age:
        return {
            "feed_id": feed_id,
            "dataset": policy_feed["dataset"],
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "stale",
            "warning": True,
            "source_time": source_iso,
            "run_time": run_iso,
            "last_attempt": last_attempt,
            "last_success": (prior or {}).get("last_success") or last_attempt,
            "next_expected_update": next_expected,
            "expires_at": expires_iso,
            "age_seconds": age_seconds,
            "max_age_seconds": max_age,
            "http_status": status_code,
            "retained_last_good": True,
            "failure_reason": f"Stale despite HTTP {status_code}: age {age_seconds}s exceeds max_age_seconds {max_age}s",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"http_ok": True, "required_fields_ok": True, "freshness_ok": False},
        }

    return {
        "feed_id": feed_id,
        "dataset": policy_feed["dataset"],
        "data_kind": policy_feed["data_kind"],
        "synthetic": False,
        "status": "fresh",
        "warning": False,
        "source_time": source_iso,
        "run_time": run_iso,
        "last_attempt": last_attempt,
        "last_success": last_attempt,
        "next_expected_update": next_expected,
        "expires_at": expires_iso,
        "age_seconds": max(0, age_seconds),
        "max_age_seconds": max_age,
        "http_status": status_code,
        "retained_last_good": False,
        "failure_reason": None,
        "affected_consumers": policy_feed["affected_consumers"],
        "checks": {"http_ok": True, "required_fields_ok": True, "clock_skew_ok": True, "freshness_ok": True},
    }


def _evaluate_published_forecast_feed(
    policy_feed: dict[str, Any],
    forecasts_root: Path,
    now_dt: datetime,
    *,
    prior: dict[str, Any] | None,
    simulated_outage: bool,
    check_upstream: bool,
    fixture_map: dict[str, Any] | None,
    url_cache: dict[str, tuple[int, bytes, str | None]],
    timeout: int,
) -> dict[str, Any]:
    feed_id = policy_feed["feed_id"]
    dataset = policy_feed["dataset"]
    max_age = int(policy_feed["max_age_seconds"])
    max_skew = int(policy_feed["max_future_skew_seconds"])
    cycle_s = int(policy_feed.get("cycle_seconds") or 21600)
    delay_s = int(policy_feed["publication_delay_seconds"])
    last_attempt = format_utc(now_dt)
    fallback_next = format_utc(now_dt + timedelta(seconds=int(policy_feed["check_interval_seconds"])))

    latest_path = forecasts_root / "latest" / f"{dataset}.json"
    if not latest_path.is_file():
        retained, src_t, run_t, exp_t, last_ok = _retain_last_good(prior, None, None, None, None)
        return {
            "feed_id": feed_id,
            "dataset": dataset,
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "missing_data",
            "warning": True,
            "source_time": src_t,
            "run_time": run_t,
            "last_attempt": last_attempt,
            "last_success": last_ok,
            "next_expected_update": fallback_next,
            "expires_at": exp_t,
            "age_seconds": int((now_dt - _parse_any_ts(src_t)).total_seconds()) if src_t else None,
            "max_age_seconds": max_age,
            "http_status": None,
            "retained_last_good": retained,
            "failure_reason": f"Missing latest pointer {latest_path}",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"bundle_present": False},
        }

    manifest: dict[str, Any] | None = None
    src_iso: str | None = None
    run_iso: str | None = None
    exp_iso: str | None = None
    retrieved_iso: str | None = None
    next_expected = fallback_next

    try:
        latest_ptr = json.loads(latest_path.read_text(encoding="utf-8"))
        manifest_path = forecasts_root / latest_ptr["manifest_path"]
        run_dir = manifest_path.parent
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        if manifest.get("synthetic") is True or manifest.get("data_kind") == "simulation":
            raise ValueError("Simulation manifest rejected as operational forecast")

        validate_manifest(manifest)
        verify_run_checksums(run_dir)
        req_fields = set(policy_feed["required_fields"])
        for reg, sub_info in manifest["subsets"].items():
            sub_path = run_dir / sub_info["path"]
            subset = json.loads(sub_path.read_text(encoding="utf-8"))
            if subset.get("synthetic") is True or subset.get("data_kind") == "simulation":
                raise ValueError(f"Simulation subset rejected in {reg}")
            validate_subset(subset, manifest=manifest)
            if not req_fields.issubset(set(subset.get("fields") or [])):
                missing = sorted(req_fields - set(subset.get("fields") or []))
                raise ValueError(f"Missing required fields {missing} in {reg}")

        run_iso = manifest["run_time"]
        src_iso = manifest["run_time"]
        exp_iso = manifest["expires_at"]
        retrieved_iso = manifest["retrieved_at"]
        run_dt = parse_utc(run_iso)
        exp_dt = parse_utc(exp_iso)
        next_expected = format_utc(run_dt + timedelta(seconds=cycle_s + delay_s))
    except Exception as exc:
        retained, ret_src, ret_run, ret_exp, ret_ok = _retain_last_good(prior, None, None, None, None)
        return {
            "feed_id": feed_id,
            "dataset": dataset,
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "missing_data",
            "warning": True,
            "source_time": ret_src,
            "run_time": ret_run,
            "last_attempt": last_attempt,
            "last_success": ret_ok,
            "next_expected_update": fallback_next,
            "expires_at": ret_exp,
            "age_seconds": int((now_dt - _parse_any_ts(ret_src)).total_seconds()) if ret_src else None,
            "max_age_seconds": max_age,
            "http_status": None,
            "retained_last_good": retained,
            "failure_reason": f"Bundle integrity validation failed: {exc}",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"bundle_valid": False},
        }

    age_seconds = int((now_dt - run_dt).total_seconds())

    if simulated_outage:
        retained, ret_src, ret_run, ret_exp, ret_ok = _retain_last_good(
            prior, src_iso, run_iso, exp_iso, retrieved_iso
        )
        return {
            "feed_id": feed_id,
            "dataset": dataset,
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "provider_failure",
            "warning": True,
            "source_time": ret_src,
            "run_time": ret_run,
            "last_attempt": last_attempt,
            "last_success": ret_ok,
            "next_expected_update": next_expected,
            "expires_at": ret_exp,
            "age_seconds": max(0, age_seconds),
            "max_age_seconds": max_age,
            "http_status": 503,
            "retained_last_good": retained,
            "failure_reason": f"Simulated outage active for {feed_id}; retaining last complete verified run {manifest['run_id']} with original timestamps",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"bundle_valid": True, "simulated_outage": True, "upstream_ok": False},
        }

    upstream_status: int | None = None
    mirror_used = False
    probe_url = _build_live_probe_url(policy_feed, manifest, now_dt)
    if check_upstream or (fixture_map and (feed_id in fixture_map or probe_url in fixture_map)):
        upstream_status, _, net_err = _request_with_policy(
            probe_url,
            policy_feed,
            method="HEAD",
            timeout=timeout,
            fixture_map=fixture_map,
            url_cache=url_cache,
            cache_key=f"HEAD::{probe_url}",
        )
        if (net_err or upstream_status < 200 or upstream_status >= 400) and (
            not fixture_map or (feed_id not in fixture_map and probe_url not in fixture_map)
        ) and probe_url.startswith("https://data.ecmwf.int/forecasts/"):
            s3_probe = probe_url.replace(
                "https://data.ecmwf.int/forecasts/",
                "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com/",
                1,
            )
            s3_status, _, s3_err = _request_with_policy(
                s3_probe,
                policy_feed,
                method="HEAD",
                timeout=timeout,
                fixture_map=fixture_map,
                url_cache=url_cache,
                cache_key=f"HEAD::{s3_probe}",
            )
            if not s3_err and 200 <= s3_status < 400:
                upstream_status, net_err, mirror_used = s3_status, None, True
        if net_err or upstream_status < 200 or upstream_status >= 400:
            retained, ret_src, ret_run, ret_exp, ret_ok = _retain_last_good(
                prior, src_iso, run_iso, exp_iso, retrieved_iso
            )
            return {
                "feed_id": feed_id,
                "dataset": dataset,
                "data_kind": policy_feed["data_kind"],
                "synthetic": False,
                "status": "provider_failure",
                "warning": True,
                "source_time": ret_src,
                "run_time": ret_run,
                "last_attempt": last_attempt,
                "last_success": ret_ok,
                "next_expected_update": next_expected,
                "expires_at": ret_exp,
                "age_seconds": max(0, age_seconds),
                "max_age_seconds": max_age,
                "http_status": upstream_status,
                "retained_last_good": retained,
                "failure_reason": f"Upstream probe failed ({net_err or upstream_status}); retaining last verified run {manifest['run_id']}",
                "affected_consumers": policy_feed["affected_consumers"],
                "checks": {"bundle_valid": True, "upstream_ok": False, "mirror_used": mirror_used},
            }

    if age_seconds < -max_skew:
        retained, ret_src, ret_run, ret_exp, ret_ok = _retain_last_good(prior, src_iso, run_iso, exp_iso, retrieved_iso)
        return {
            "feed_id": feed_id,
            "dataset": dataset,
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "missing_data",
            "warning": True,
            "source_time": ret_src,
            "run_time": ret_run,
            "last_attempt": last_attempt,
            "last_success": ret_ok,
            "next_expected_update": next_expected,
            "expires_at": ret_exp,
            "age_seconds": age_seconds,
            "max_age_seconds": max_age,
            "http_status": upstream_status,
            "retained_last_good": retained,
            "failure_reason": f"Clock skew rejected: run_time {run_iso} leads UTC now by {-age_seconds}s (limit {max_skew}s)",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"bundle_valid": True, "clock_skew_ok": False},
        }

    is_expired = now_dt > exp_dt or age_seconds > max_age
    if is_expired:
        return {
            "feed_id": feed_id,
            "dataset": dataset,
            "data_kind": policy_feed["data_kind"],
            "synthetic": False,
            "status": "stale",
            "warning": True,
            "source_time": src_iso,
            "run_time": run_iso,
            "last_attempt": last_attempt,
            "last_success": retrieved_iso,
            "next_expected_update": next_expected,
            "expires_at": exp_iso,
            "age_seconds": age_seconds,
            "max_age_seconds": max_age,
            "http_status": upstream_status,
            "retained_last_good": True,
            "failure_reason": f"Run {manifest['run_id']} expired at {exp_iso} (age {age_seconds}s > limit {max_age}s)",
            "affected_consumers": policy_feed["affected_consumers"],
            "checks": {"bundle_valid": True, "upstream_ok": True, "freshness_ok": False},
        }

    delayed_cycle = now_dt > (run_dt + timedelta(seconds=cycle_s + delay_s + 1800))
    return {
        "feed_id": feed_id,
        "dataset": dataset,
        "data_kind": policy_feed["data_kind"],
        "synthetic": False,
        "status": "fresh",
        "warning": bool(delayed_cycle),
        "source_time": src_iso,
        "run_time": run_iso,
        "last_attempt": last_attempt,
        "last_success": last_attempt,
        "next_expected_update": next_expected,
        "expires_at": exp_iso,
        "age_seconds": max(0, age_seconds),
        "max_age_seconds": max_age,
        "http_status": upstream_status,
        "retained_last_good": False,
        "failure_reason": "Next upstream cycle is past expected publication window; current run remains within expiry" if delayed_cycle else None,
        "affected_consumers": policy_feed["affected_consumers"],
        "checks": {
            "bundle_valid": True,
            "checksums_ok": True,
            "upstream_ok": True,
            "delayed_cycle": delayed_cycle,
            "freshness_ok": True,
        },
    }


def evaluate_monitor_overdue(report: dict[str, Any], now_dt: datetime | None = None) -> dict[str, Any]:
    """Check whether an operational health snapshot itself is overdue (> 2x scheduler interval)."""
    cur = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    interval = int(report.get("scheduler_interval_seconds") or 900)
    threshold = interval * 2
    gen = parse_utc(report["generated_at"])
    age = int((cur - gen).total_seconds())
    return {
        "overdue": age > threshold,
        "age_seconds": age,
        "threshold_seconds": threshold,
    }


def summarize_feeds(feeds: dict[str, dict[str, Any]]) -> dict[str, int]:
    counts = {
        "total_feeds": len(feeds),
        "fresh": 0,
        "stale": 0,
        "provider_failure": 0,
        "missing_data": 0,
        "overdue": 0,
        "warnings": 0,
    }
    for entry in feeds.values():
        st = entry.get("status")
        if st in counts:
            counts[st] += 1
        if entry.get("warning"):
            counts["warnings"] += 1
    return counts


def run_operational_monitor(
    *,
    policy_path: Path = DEFAULT_POLICY_PATH,
    forecasts_root: Path = DEFAULT_FORECASTS_ROOT,
    output_path: Path | None = None,
    feed_filter: str | None = None,
    simulate_outage: str | set[str] | None = None,
    fixture_map: dict[str, Any] | None = None,
    previous_report: dict[str, Any] | None = None,
    check_upstream: bool = True,
    now_dt: datetime | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Run operational freshness checks for all 15 feeds and validate against forecast-health.schema.json."""
    cur_dt = (now_dt or datetime.now(timezone.utc)).replace(microsecond=0).astimezone(timezone.utc)
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    validate_monitoring_policy(policy)

    if previous_report is None and output_path and output_path.is_file():
        try:
            previous_report = json.loads(output_path.read_text(encoding="utf-8"))
        except Exception:
            previous_report = None

    prior_feeds = (previous_report or {}).get("feeds") or {}
    sim_set: set[str] = set()
    if isinstance(simulate_outage, str) and simulate_outage.strip():
        sim_set = {s.strip() for s in simulate_outage.split(",") if s.strip()}
    elif isinstance(simulate_outage, (set, list, tuple)):
        sim_set = {str(s).strip() for s in simulate_outage if str(s).strip()}

    url_cache: dict[str, tuple[int, bytes, str | None]] = {}
    results: dict[str, dict[str, Any]] = {}
    scheduler_interval = min(int(f["check_interval_seconds"]) for f in policy["feeds"])

    for p_feed in policy["feeds"]:
        fid = p_feed["feed_id"]
        prior = prior_feeds.get(fid)
        if feed_filter and fid != feed_filter:
            if prior:
                # Flag retained entry as overdue if its own check timestamp exceeds 2x check interval
                retained_entry = dict(prior)
                last_chk = _parse_any_ts(retained_entry.get("last_attempt"))
                limit = int(p_feed["check_interval_seconds"]) * 2
                if last_chk and (cur_dt - last_chk).total_seconds() > limit:
                    retained_entry["status"] = "overdue"
                    retained_entry["warning"] = True
                    retained_entry["failure_reason"] = f"Check overdue (> {limit}s since {retained_entry.get('last_attempt')})"
                results[fid] = retained_entry
            continue

        is_sim = fid in sim_set
        if fid.startswith("forecast."):
            results[fid] = _evaluate_published_forecast_feed(
                p_feed,
                forecasts_root,
                cur_dt,
                prior=prior,
                simulated_outage=is_sim,
                check_upstream=check_upstream,
                fixture_map=fixture_map,
                url_cache=url_cache,
                timeout=timeout,
            )
        else:
            results[fid] = _evaluate_api_feed(
                p_feed,
                cur_dt,
                prior=prior,
                simulated_outage=is_sim,
                fixture_map=fixture_map,
                url_cache=url_cache,
                timeout=timeout,
            )

    report = {
        "schema_version": 1,
        "generated_at": format_utc(cur_dt),
        "scheduler_interval_seconds": scheduler_interval,
        "simulated_outage": bool(sim_set),
        "summary": summarize_feeds(results),
        "feeds": dict(sorted(results.items())),
    }
    validate_health_report(report)

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


DEFAULT_OBS_POLICY_PATH = Path(__file__).resolve().parents[1] / "observations" / "monitoring_policy.json"
OBS_HEALTH_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "observations" / "schema" / "observation-health.schema.json"

import re as _re

_OBS_CRED_RE = _re.compile(
    r"(?i)(?:postgres(?:ql)?://[^\s\"']+|(https?://)[^:@\s]+:[^@\s]+@|(api[-_]?key|api[-_]?secret|authorization|password|token)\s*[:=]\s*[^\s,;\"'&]+)"
)


def _scrub_restricted_telemetry(value: Any, restricted_fields: set[str]) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if str(k) in restricted_fields or any(
                tok in str(k).lower() for tok in ("secret", "password", "token", "api_key", "dsn")
            ):
                continue
            out[k] = _scrub_restricted_telemetry(v, restricted_fields)
        return out
    if isinstance(value, list):
        return [_scrub_restricted_telemetry(x, restricted_fields) for x in value]
    if isinstance(value, str):
        return _OBS_CRED_RE.sub("[REDACTED]", value)
    return value


def validate_observation_health_report(report: dict[str, Any]) -> None:
    """Validate V4 observation health output against observations/schema/observation-health.schema.json."""
    from jsonschema import Draft202012Validator, FormatChecker

    schema = json.loads(OBS_HEALTH_SCHEMA_PATH.read_text(encoding="utf-8"))
    val = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(val.iter_errors(report), key=lambda e: list(e.path))
    if errors:
        err = errors[0]
        p = ".".join(str(x) for x in err.path) or "<root>"
        raise ValueError(f"observation health report failed schema validation at {p}: {err.message}")


def _retaining_entry_for_event(
    policy_feed: dict[str, Any],
    *,
    prior: dict[str, Any] | None,
    status: str,
    now_dt: datetime,
    reason: str,
    http_status: int | None = None,
    checks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    poll_s = int(policy_feed["poll_interval_seconds"])
    max_age = int(policy_feed["max_age_seconds"])
    last_obs = (prior or {}).get("last_observation")
    prev_rev = (prior or {}).get("provider_revision")
    prev_ok = (prior or {}).get("successful_collection")
    prev_exp = (prior or {}).get("expires_at")
    age_s = int((now_dt - _parse_any_ts(last_obs)).total_seconds()) if last_obs and _parse_any_ts(last_obs) else None
    return {
        "feed_id": policy_feed["feed_id"],
        "station": policy_feed["station"],
        "dataset": policy_feed["dataset"],
        "affected_datasets": list(policy_feed["affected_datasets"]),
        "data_kind": "observation",
        "synthetic": False,
        "status": status,
        "warning": True,
        "last_observation": last_obs,
        "provider_revision": prev_rev,
        "attempted_collection": format_utc(now_dt),
        "successful_collection": prev_ok,
        "next_scheduled_run": format_utc(now_dt + timedelta(seconds=poll_s)),
        "expires_at": prev_exp,
        "age_seconds": max(0, age_s) if age_s is not None else None,
        "max_age_seconds": max_age,
        "http_status": http_status,
        "retained_data": bool(prev_ok or last_obs),
        "failure_reason": reason,
        "affected_consumers": list(policy_feed["affected_consumers"]),
        "checks": checks or {},
    }


def evaluate_observation_feed(
    policy_feed: dict[str, Any],
    persisted_event: dict[str, Any] | None,
    now_dt: datetime,
    *,
    prior: dict[str, Any] | None = None,
    restricted_fields: set[str] | None = None,
) -> dict[str, Any]:
    """Evaluate one observation feed purely from persisted collector health events (0 upstream calls)."""
    cur_dt = now_dt.astimezone(timezone.utc)
    restricted = restricted_fields or {
        "station_id", "did", "lsid", "tx_id", "device_id", "battery_status", "rx_state",
        "api_key", "api_secret", "password", "token", "dsn",
    }
    poll_s = int(policy_feed["poll_interval_seconds"])
    max_age = int(policy_feed["max_age_seconds"])
    max_skew = int(policy_feed["max_future_skew_seconds"])

    if persisted_event is None:
        if prior and prior.get("attempted_collection"):
            att_dt = _parse_any_ts(prior["attempted_collection"])
            if att_dt and (cur_dt - att_dt).total_seconds() > poll_s * 2:
                return _retaining_entry_for_event(
                    policy_feed,
                    prior=prior,
                    status="overdue",
                    now_dt=cur_dt,
                    reason=f"Missed scheduled collector run (> {poll_s * 2}s since {prior['attempted_collection']})",
                    checks={"schedule_ok": False, "upstream_called": False},
                )
        return _retaining_entry_for_event(
            policy_feed,
            prior=prior,
            status="missing_data",
            now_dt=cur_dt,
            reason="No persisted collector health event available",
            checks={"event_present": False, "upstream_called": False},
        )

    ev = _scrub_restricted_telemetry(persisted_event, restricted)
    if ev.get("synthetic") is True or ev.get("data_kind") == "simulation":
        return _retaining_entry_for_event(
            policy_feed,
            prior=prior,
            status="missing_data",
            now_dt=cur_dt,
            reason="Simulation or synthetic health event rejected from operational status",
            checks={"rejected_simulation": True, "upstream_called": False},
        )

    last_obs = ev.get("source_time")
    last_attempt = ev.get("last_attempt") or format_utc(cur_dt)
    last_success = ev.get("last_success")
    next_sched = ev.get("next_expected_update") or format_utc(
        (_parse_any_ts(last_attempt) or cur_dt) + timedelta(seconds=poll_s)
    )
    expires_at = ev.get("expires_at")
    if not expires_at and last_obs and _parse_any_ts(last_obs):
        expires_at = format_utc(_parse_any_ts(last_obs) + timedelta(seconds=max_age))

    http_status = ev.get("http_status")
    ev_checks = dict(ev.get("checks") or {})
    ev_checks["upstream_called"] = False  # Monitor never issues a second upstream request
    ev_status = ev.get("status")

    obs_dt = _parse_any_ts(last_obs) if last_obs else None
    att_dt = _parse_any_ts(last_attempt) if last_attempt else None
    exp_dt = _parse_any_ts(expires_at) if expires_at else None

    age_s = int((cur_dt - obs_dt).total_seconds()) if obs_dt else None

    # 1. Clock skew check
    if age_s is not None and age_s < -max_skew:
        return _retaining_entry_for_event(
            policy_feed,
            prior=prior,
            status="missing_data",
            now_dt=cur_dt,
            http_status=http_status,
            reason=f"Clock skew rejected: observation {last_obs} leads UTC now by {-age_s}s (limit {max_skew}s)",
            checks={**ev_checks, "clock_skew_ok": False},
        )

    # 2. Check collector failure (outage / 429 rate limit)
    if ev_status == "provider_failure":
        reason = ev.get("failure_reason") or "Collector reported provider failure"
        if http_status == 429:
            reason = f"Provider rate limited (HTTP 429): {reason}"
        return {
            "feed_id": policy_feed["feed_id"],
            "station": policy_feed["station"],
            "dataset": policy_feed["dataset"],
            "affected_datasets": list(policy_feed["affected_datasets"]),
            "data_kind": "observation",
            "synthetic": False,
            "status": "provider_failure",
            "warning": True,
            "last_observation": last_obs,
            "provider_revision": ev.get("provider_revised_at") or last_obs,
            "attempted_collection": last_attempt,
            "successful_collection": last_success,
            "next_scheduled_run": next_sched,
            "expires_at": expires_at,
            "age_seconds": max(0, age_s) if age_s is not None else None,
            "max_age_seconds": max_age,
            "http_status": http_status,
            "retained_data": bool(last_success or ev.get("retained_last_good")),
            "sensor_health": ev.get("sensor_health") or {},
            "failure_reason": reason,
            "affected_consumers": list(policy_feed["affected_consumers"]),
            "checks": {**ev_checks, "rate_limited": http_status == 429},
        }

    # 3. Check malformed / empty collector result
    if ev_status == "missing_data" or ev_checks.get("payload_valid") is False:
        return {
            "feed_id": policy_feed["feed_id"],
            "station": policy_feed["station"],
            "dataset": policy_feed["dataset"],
            "affected_datasets": list(policy_feed["affected_datasets"]),
            "data_kind": "observation",
            "synthetic": False,
            "status": "missing_data",
            "warning": True,
            "last_observation": last_obs,
            "provider_revision": ev.get("provider_revised_at") or last_obs,
            "attempted_collection": last_attempt,
            "successful_collection": last_success,
            "next_scheduled_run": next_sched,
            "expires_at": expires_at,
            "age_seconds": max(0, age_s) if age_s is not None else None,
            "max_age_seconds": max_age,
            "http_status": http_status,
            "retained_data": bool(last_success or ev.get("retained_last_good")),
            "sensor_health": ev.get("sensor_health") or {},
            "failure_reason": ev.get("failure_reason") or "Empty or malformed provider response",
            "affected_consumers": list(policy_feed["affected_consumers"]),
            "checks": {**ev_checks, "payload_valid": False},
        }

    # 4. Missed cron run / overdue attempt
    if att_dt and (cur_dt - att_dt).total_seconds() > poll_s * 2:
        return {
            "feed_id": policy_feed["feed_id"],
            "station": policy_feed["station"],
            "dataset": policy_feed["dataset"],
            "affected_datasets": list(policy_feed["affected_datasets"]),
            "data_kind": "observation",
            "synthetic": False,
            "status": "overdue",
            "warning": True,
            "last_observation": last_obs,
            "provider_revision": ev.get("provider_revised_at") or last_obs,
            "attempted_collection": last_attempt,
            "successful_collection": last_success,
            "next_scheduled_run": next_sched,
            "expires_at": expires_at,
            "age_seconds": max(0, age_s) if age_s is not None else None,
            "max_age_seconds": max_age,
            "http_status": http_status,
            "retained_data": bool(last_success or last_obs),
            "sensor_health": ev.get("sensor_health") or {},
            "failure_reason": f"Missed scheduled collector sweep (last attempt {last_attempt} exceeds 2x {poll_s}s cadence)",
            "affected_consumers": list(policy_feed["affected_consumers"]),
            "checks": {**ev_checks, "schedule_ok": False},
        }

    # 5. Evaluate per-sensor freshness & expiry at cur_dt without renewing
    raw_sensors = ev.get("sensor_health") or {}
    eval_sensors: dict[str, Any] = {}
    any_sensor_fresh = False
    any_sensor_degraded = False
    for s_name, s_info in sorted(raw_sensors.items()):
        s_obs = _parse_any_ts(s_info.get("observed_at")) if isinstance(s_info, dict) else None
        s_exp = _parse_any_ts(s_info.get("expires_at")) if isinstance(s_info, dict) else None
        s_age = int((cur_dt - s_obs).total_seconds()) if s_obs else None
        s_status = s_info.get("status", "missing") if isinstance(s_info, dict) else "missing"
        if s_status in ("fresh", "ok") and ((s_exp and cur_dt > s_exp) or (s_age is not None and s_age > max_age)):
            s_status = "stale"
        if s_status in ("fresh", "ok"):
            any_sensor_fresh = True
        else:
            any_sensor_degraded = True
        eval_sensors[s_name] = {
            "status": s_status,
            "observed_at": s_info.get("observed_at") if isinstance(s_info, dict) else None,
            "expires_at": s_info.get("expires_at") if isinstance(s_info, dict) else None,
            "age_seconds": max(0, s_age) if s_age is not None else s_info.get("age_seconds"),
        }

    # 6. Check stale HTTP 200 or expired cache between sweeps
    is_expired = bool((exp_dt is not None and cur_dt > exp_dt) or (age_s is not None and age_s > max_age))
    correction_blocked = bool(ev_checks.get("correction_blocked"))

    if is_expired:
        reason = ev.get("failure_reason") or (
            f"Stale despite HTTP {http_status}: observation {last_obs} expired at {expires_at} (age {age_s}s > {max_age}s)"
            if http_status == 200
            else f"Cached observation {last_obs} expired at {expires_at}"
        )
        return {
            "feed_id": policy_feed["feed_id"],
            "station": policy_feed["station"],
            "dataset": policy_feed["dataset"],
            "affected_datasets": list(policy_feed["affected_datasets"]),
            "data_kind": "observation",
            "synthetic": False,
            "status": "stale",
            "warning": True,
            "last_observation": last_obs,
            "provider_revision": ev.get("provider_revised_at") or last_obs,
            "attempted_collection": last_attempt,
            "successful_collection": last_success,
            "next_scheduled_run": next_sched,
            "expires_at": expires_at,
            "age_seconds": max(0, age_s) if age_s is not None else None,
            "max_age_seconds": max_age,
            "http_status": http_status,
            "retained_data": True,
            "sensor_health": eval_sensors,
            "failure_reason": reason,
            "affected_consumers": list(policy_feed["affected_consumers"]),
            "checks": {**ev_checks, "freshness_ok": False, "blocked_corrections": correction_blocked},
        }

    if ev_status == "partial" or (any_sensor_fresh and any_sensor_degraded and policy_feed.get("allow_partial_sensors")):
        return {
            "feed_id": policy_feed["feed_id"],
            "station": policy_feed["station"],
            "dataset": policy_feed["dataset"],
            "affected_datasets": list(policy_feed["affected_datasets"]),
            "data_kind": "observation",
            "synthetic": False,
            "status": "partial",
            "warning": True,
            "last_observation": last_obs,
            "provider_revision": ev.get("provider_revised_at") or last_obs,
            "attempted_collection": last_attempt,
            "successful_collection": last_success,
            "next_scheduled_run": next_sched,
            "expires_at": expires_at,
            "age_seconds": max(0, age_s) if age_s is not None else None,
            "max_age_seconds": max_age,
            "http_status": http_status,
            "retained_data": False,
            "sensor_health": eval_sensors,
            "failure_reason": ev.get("failure_reason") or "Partial sensor coverage or degraded sensor fields",
            "affected_consumers": list(policy_feed["affected_consumers"]),
            "checks": {**ev_checks, "partial_sensors": True, "blocked_corrections": correction_blocked},
        }

    if correction_blocked:
        return {
            "feed_id": policy_feed["feed_id"],
            "station": policy_feed["station"],
            "dataset": policy_feed["dataset"],
            "affected_datasets": list(policy_feed["affected_datasets"]),
            "data_kind": "observation",
            "synthetic": False,
            "status": "partial" if policy_feed.get("allow_partial_sensors") else "fresh",
            "warning": True,
            "last_observation": last_obs,
            "provider_revision": ev.get("provider_revised_at") or last_obs,
            "attempted_collection": last_attempt,
            "successful_collection": last_success,
            "next_scheduled_run": next_sched,
            "expires_at": expires_at,
            "age_seconds": max(0, age_s) if age_s is not None else None,
            "max_age_seconds": max_age,
            "http_status": http_status,
            "retained_data": False,
            "sensor_health": eval_sensors,
            "failure_reason": ev.get("failure_reason") or "Incoming provider corrections blocked or deferred",
            "affected_consumers": list(policy_feed["affected_consumers"]),
            "checks": {**ev_checks, "blocked_corrections": True},
        }

    return {
        "feed_id": policy_feed["feed_id"],
        "station": policy_feed["station"],
        "dataset": policy_feed["dataset"],
        "affected_datasets": list(policy_feed["affected_datasets"]),
        "data_kind": "observation",
        "synthetic": False,
        "status": "fresh",
        "warning": False,
        "last_observation": last_obs,
        "provider_revision": ev.get("provider_revised_at") or last_obs,
        "attempted_collection": last_attempt,
        "successful_collection": last_success,
        "next_scheduled_run": next_sched,
        "expires_at": expires_at,
        "age_seconds": max(0, age_s) if age_s is not None else None,
        "max_age_seconds": max_age,
        "http_status": http_status,
        "retained_data": False,
        "sensor_health": eval_sensors,
        "failure_reason": None,
        "affected_consumers": list(policy_feed["affected_consumers"]),
        "checks": {**ev_checks, "freshness_ok": True, "clock_skew_ok": True, "blocked_corrections": False},
    }


def evaluate_observation_suite(
    *,
    obs_policy_path: Path = DEFAULT_OBS_POLICY_PATH,
    events_by_feed: dict[str, dict[str, Any]] | None = None,
    store: Any | None = None,
    now_dt: datetime | None = None,
    enabled_overrides: dict[str, bool] | None = None,
    previous_report: dict[str, Any] | None = None,
    output_path: Path | None = None,
    allow_publish: bool = True,
    is_preview: bool = False,
    is_simulation: bool = False,
    synthetic: bool = False,
) -> dict[str, Any]:
    """Evaluate enabled observation feeds dynamically with preview/simulation publish blocking."""
    if output_path is not None and (is_preview or is_simulation or synthetic or not allow_publish):
        raise PermissionError(
            "Simulation, synthetic, or preview runs cannot write published observation health reports"
        )

    cur_dt = (now_dt or datetime.now(timezone.utc)).replace(microsecond=0).astimezone(timezone.utc)
    policy = json.loads(obs_policy_path.read_text(encoding="utf-8"))
    restricted = set(policy.get("restricted_telemetry_fields") or [])
    prior_feeds = (previous_report or {}).get("feeds") or {}

    persisted_events = dict(events_by_feed or {})
    if store is not None and hasattr(store, "latest_health_events"):
        for k, v in store.latest_health_events().items():
            persisted_events.setdefault(k, v)

    results: dict[str, dict[str, Any]] = {}
    enabled_intervals: list[int] = []
    for p_feed in policy["feeds"]:
        fid = p_feed["feed_id"]
        is_enabled = (
            enabled_overrides[fid]
            if enabled_overrides and fid in enabled_overrides
            else bool(p_feed.get("enabled", False))
        )
        if not is_enabled:
            continue
        enabled_intervals.append(int(p_feed["poll_interval_seconds"]))
        results[fid] = evaluate_observation_feed(
            p_feed,
            persisted_events.get(fid),
            cur_dt,
            prior=prior_feeds.get(fid),
            restricted_fields=restricted,
        )

    summary = {
        "total_feeds": len(results),
        "fresh": 0,
        "partial": 0,
        "stale": 0,
        "provider_failure": 0,
        "missing_data": 0,
        "overdue": 0,
        "warnings": 0,
    }
    for entry in results.values():
        st = entry["status"]
        if st in summary:
            summary[st] += 1
        if entry.get("warning"):
            summary["warnings"] += 1

    sched_interval = min(enabled_intervals) if enabled_intervals else int(policy.get("scheduler_interval_seconds") or 300)
    report = {
        "schema_version": 1,
        "generated_at": format_utc(cur_dt),
        "scheduler_interval_seconds": sched_interval,
        "synthetic": bool(synthetic),
        "preview_or_simulation": bool(is_preview or is_simulation),
        "summary": summary,
        "feeds": dict(sorted(results.items())),
    }
    validate_observation_health_report(report)

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def build_combined_health_summary(v3_report: dict[str, Any], obs_report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Combine V3 operational feeds with enabled V4 observation feeds dynamically."""
    v3_sum = dict(v3_report.get("summary") or {})
    obs_sum = dict((obs_report or {}).get("summary") or {})
    return {
        "total_feeds": int(v3_sum.get("total_feeds", 0)) + int(obs_sum.get("total_feeds", 0)),
        "v3_feeds": int(v3_sum.get("total_feeds", 0)),
        "observation_feeds": int(obs_sum.get("total_feeds", 0)),
        "fresh": int(v3_sum.get("fresh", 0)) + int(obs_sum.get("fresh", 0)),
        "partial": int(obs_sum.get("partial", 0)),
        "stale": int(v3_sum.get("stale", 0)) + int(obs_sum.get("stale", 0)),
        "provider_failure": int(v3_sum.get("provider_failure", 0)) + int(obs_sum.get("provider_failure", 0)),
        "missing_data": int(v3_sum.get("missing_data", 0)) + int(obs_sum.get("missing_data", 0)),
        "overdue": int(v3_sum.get("overdue", 0)) + int(obs_sum.get("overdue", 0)),
        "warnings": int(v3_sum.get("warnings", 0)) + int(obs_sum.get("warnings", 0)),
    }

