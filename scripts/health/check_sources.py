"""Scheduled and on-demand source health checker for approved public catalog endpoints.

Reads releases/v1/index.json (read-only) and migrations/v2/baseline/matrix.json
(or browser/data/matrix.json fallback) to evaluate each approved public service
and reference dataset independently, writing timestamped results to
browser/data/health.json.
"""

from __future__ import annotations

import argparse
import email.utils
import ipaddress
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

USER_AGENT = "TownOfProvincetown-DataCatalogHealthCheck/1.0 (+https://town-of-provincetown.github.io/data-catalog/)"
DEFAULT_SCHEDULER_INTERVAL_SECONDS = 21600  # 6 hours (matches cron */6)
ALLOWED_PUBLIC_ACCESS = {"public", "reference-only"}
CHECKABLE_KINDS = {"service", "reference"}


def utc_now_iso(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_timestamp(value: str | None) -> datetime | None:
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
                dt = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
                return dt
            except ValueError:
                continue
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_safe_public_url(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme != "https":
        return False
    if parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    except ValueError:
        pass
    return True


def is_approved_public_endpoint(record: dict[str, Any]) -> bool:
    """Return True only for approved public/reference-only service or reference endpoints."""
    if record.get("status") != "approved":
        return False
    access = (record.get("rights") or {}).get("access")
    if access not in ALLOWED_PUBLIC_ACCESS:
        return False
    dist = record.get("distribution") or {}
    if dist.get("kind") not in CHECKABLE_KINDS:
        return False
    return is_safe_public_url(dist.get("url"))


def build_affected_tools_map(
    index_data: dict[str, Any],
    matrix_data: dict[str, Any] | None,
) -> dict[str, list[str]]:
    """Map each dataset id to a sorted list of affected consumer tools."""
    tools_by_id: dict[str, set[str]] = {}
    for rec in index_data.get("records", []):
        rec_id = rec.get("id")
        if not rec_id:
            continue
        tools = tools_by_id.setdefault(rec_id, set())
        for c in rec.get("consumers") or []:
            tools.add(c)

    if matrix_data:
        for binding in matrix_data.get("bindings", []):
            target_id = binding.get("target_id")
            consumer = binding.get("consumer")
            if target_id and consumer:
                tools_by_id.setdefault(target_id, set()).add(consumer)

    deps = index_data.get("dependencies") or {}
    if isinstance(deps, dict):
        for tool_name, dep_info in deps.items():
            reads = dep_info if isinstance(dep_info, list) else (dep_info.get("reads") or [])
            for item in reads:
                target_id = item.get("id") if isinstance(item, dict) else item
                if isinstance(target_id, str):
                    tools_by_id.setdefault(target_id, set()).add(tool_name)

    return {k: sorted(v) for k, v in tools_by_id.items()}


def build_request_url(record: dict[str, Any], now: datetime) -> str:
    """Construct concrete probe URL for a service or reference record."""
    rec_id = record["id"]
    dist = record.get("distribution") or {}
    base_url = dist["url"]

    if rec_id == "water.astronomical":
        day = now.astimezone(timezone.utc).strftime("%Y%m%d")
        params = urllib.parse.urlencode(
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
        return f"{base_url}?{params}"
    if rec_id == "water.waves":
        params = urllib.parse.urlencode(
            {
                "latitude": "42.0497",
                "longitude": "-70.1822",
                "current": "wave_height,wave_direction,wave_period,swell_wave_height,swell_wave_direction,swell_wave_period",
                "timeformat": "unixtime",
            }
        )
        return f"{base_url}?{params}"
    if rec_id == "wind.model":
        params = urllib.parse.urlencode(
            {
                "latitude": "42.0497",
                "longitude": "-70.1822",
                "current": "temperature_2m,wind_speed_10m,wind_direction_10m,wind_gusts_10m,weather_code",
                "temperature_unit": "fahrenheit",
                "wind_speed_unit": "kn",
                "timeformat": "unixtime",
            }
        )
        return f"{base_url}?{params}"
    if rec_id == "coast.eelgrass-state":
        return f"{base_url}?f=json"
    if rec_id == "basemap.street":
        return base_url.replace("{z}", "12").replace("{x}", "1249").replace("{y}", "1520")
    if rec_id == "imagery.satellite":
        return f"{base_url}/6/24/19.jpeg"
    return base_url


class HttpResponse:
    def __init__(
        self,
        status_code: int,
        headers: dict[str, str],
        body: bytes,
        error: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = {k.lower(): v for k, v in headers.items()}
        self.body = body
        self.error = error


def fetch_live(url: str, method: str = "GET", timeout: int = 15) -> HttpResponse:
    req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            headers = {k: v for k, v in resp.headers.items()}
            body = b"" if method == "HEAD" else resp.read(4 * 1024 * 1024)
            return HttpResponse(resp.status, headers, body)
    except urllib.error.HTTPError as exc:
        if method == "HEAD" and exc.code in (403, 404, 405, 501):
            return fetch_live_range_get(url, timeout=timeout)
        return HttpResponse(exc.code, dict(exc.headers or {}), b"", error=f"HTTP {exc.code}: {exc.reason}")
    except urllib.error.URLError as exc:
        return HttpResponse(0, {}, b"", error=f"Network error: {exc.reason}")
    except Exception as exc:  # pragma: no cover - defensive
        return HttpResponse(0, {}, b"", error=f"Request error: {exc}")


def fetch_live_range_get(url: str, timeout: int = 15) -> HttpResponse:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": USER_AGENT, "Range": "bytes=0-1023"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            headers = {k: v for k, v in resp.headers.items()}
            body = resp.read(1024)
            return HttpResponse(resp.status, headers, body)
    except urllib.error.HTTPError as exc:
        return HttpResponse(exc.code, dict(exc.headers or {}), b"", error=f"HTTP {exc.code}: {exc.reason}")
    except urllib.error.URLError as exc:
        return HttpResponse(0, {}, b"", error=f"Network error: {exc.reason}")
    except Exception as exc:  # pragma: no cover - defensive
        return HttpResponse(0, {}, b"", error=f"Request error: {exc}")


def response_from_fixture(entry: dict[str, Any]) -> HttpResponse:
    if entry.get("error"):
        return HttpResponse(
            int(entry.get("status_code", 0)),
            entry.get("headers") or {},
            b"",
            error=str(entry["error"]),
        )
    raw_body = entry.get("body", "")
    if isinstance(raw_body, (dict, list)):
        body_bytes = json.dumps(raw_body).encode("utf-8")
    elif isinstance(raw_body, str):
        body_bytes = raw_body.encode("utf-8")
    else:
        body_bytes = b""
    return HttpResponse(
        int(entry.get("status_code", 200)),
        entry.get("headers") or {},
        body_bytes,
        error=None,
    )


def _extract_json(resp: HttpResponse) -> tuple[Any | None, str | None]:
    try:
        return json.loads(resp.body.decode("utf-8")), None
    except Exception as exc:
        return None, f"Malformed JSON payload: {exc}"


def _parse_last_modified(headers: dict[str, str]) -> datetime | None:
    lm = headers.get("last-modified")
    if not lm:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(lm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def validate_service_response(
    record: dict[str, Any],
    resp: HttpResponse,
    now: datetime,
) -> tuple[str, datetime | None, bool, bool, str | None]:
    """Validate a service response and return (status, source_ts, freshness_claim, warning, reason)."""
    rec_id = record["id"]
    max_age = (record.get("distribution") or {}).get("max_age_seconds")

    if resp.error or resp.status_code < 200 or resp.status_code >= 300:
        reason = resp.error or f"HTTP {resp.status_code}"
        return "failed", None, False, False, reason

    # Binary tile services
    if rec_id in ("basemap.street", "imagery.satellite"):
        ctype = resp.headers.get("content-type", "").lower()
        is_image = (
            "image/" in ctype
            or resp.body.startswith(b"\x89PNG")
            or resp.body.startswith(b"\xff\xd8\xff")
            or len(resp.body) > 0
        )
        if not is_image:
            return "failed", None, False, False, "Malformed tile response (expected image payload)"
        lm = _parse_last_modified(resp.headers)
        if lm is not None and isinstance(max_age, (int, float)):
            age = (now - lm).total_seconds()
            if age > max_age:
                return (
                    "stale",
                    lm,
                    True,
                    True,
                    f"Tile Last-Modified age {int(age)}s exceeds max_age_seconds {int(max_age)}s",
                )
            return "fresh", lm, True, False, None
        return "unknown", None, False, False, "Tile endpoint reachable; no source observation timestamp"

    payload, err = _extract_json(resp)
    if err:
        return "failed", None, False, False, err
    if not isinstance(payload, dict):
        return "failed", None, False, False, "Malformed JSON payload: expected object"

    source_ts: datetime | None = None

    if rec_id == "water.observed":
        obs_list = ((payload.get("observed") or {}).get("data")) or []
        valid_obs = [
            item for item in obs_list
            if isinstance(item, dict) and isinstance(item.get("primary"), (int, float)) and item["primary"] > -900
        ]
        if not valid_obs:
            return "failed", None, False, False, "Malformed PVHM3 response: no valid observed.data[] entries"
        latest_dt = None
        for item in valid_obs:
            dt = parse_iso_timestamp(item.get("validTime"))
            if dt and (latest_dt is None or dt > latest_dt):
                latest_dt = dt
        if latest_dt is None:
            return "failed", None, False, False, "Malformed PVHM3 response: missing validTime in observed.data[]"
        source_ts = latest_dt

    elif rec_id == "water.forecast":
        forecast_obj = payload.get("forecast") or {}
        fdata = forecast_obj.get("data") or []
        valid_fc = [
            item for item in fdata
            if isinstance(item, dict) and isinstance(item.get("primary"), (int, float)) and item["primary"] > -900
        ]
        if not valid_fc:
            return "failed", None, False, False, "Malformed PVHM3 response: no valid forecast.data[] entries"
        source_ts = parse_iso_timestamp(forecast_obj.get("issuedTime"))
        if source_ts is None:
            source_ts = parse_iso_timestamp(valid_fc[0].get("validTime"))
        if source_ts is None:
            return "failed", None, False, False, "Malformed PVHM3 response: missing forecast.issuedTime"

    elif rec_id == "water.astronomical":
        preds = payload.get("predictions")
        if not isinstance(preds, list) or not preds:
            return "failed", None, False, False, "Malformed CO-OPS response: missing predictions[]"
        first_t = parse_iso_timestamp(preds[0].get("t") if isinstance(preds[0], dict) else None)
        if first_t is None:
            return "failed", None, False, False, "Malformed CO-OPS response: invalid predictions[].t"
        # Astronomical tide predictions are deterministic harmonic tables; freshness reflects
        # whether predictions cover today's UTC window.
        if abs((now - first_t).total_seconds()) <= (max_age or 86400):
            source_ts = now
        else:
            source_ts = first_t

    elif rec_id in ("water.waves", "wind.model"):
        cur = payload.get("current")
        if not isinstance(cur, dict) or "time" not in cur:
            return "failed", None, False, False, "Malformed Open-Meteo response: missing current.time"
        try:
            source_ts = datetime.fromtimestamp(float(cur["time"]), tz=timezone.utc)
        except (TypeError, ValueError):
            return "failed", None, False, False, "Malformed Open-Meteo response: invalid unixtime"

    elif rec_id == "wind.observed":
        props = payload.get("properties")
        if not isinstance(props, dict) or not props.get("timestamp"):
            return "failed", None, False, False, "Malformed NWS KPVC response: missing properties.timestamp"
        source_ts = parse_iso_timestamp(props.get("timestamp"))
        if source_ts is None:
            return "failed", None, False, False, "Malformed NWS KPVC response: invalid properties.timestamp"

    elif rec_id == "coast.eelgrass-state":
        if "error" in payload:
            return "failed", None, False, False, f"ArcGIS error: {payload['error']}"
        if not any(k in payload for k in ("name", "fields", "features", "objectIdFieldName")):
            return "failed", None, False, False, "Malformed ArcGIS FeatureServer response"
        edit_ms = (payload.get("editingInfo") or {}).get("lastEditDate")
        if isinstance(edit_ms, (int, float)):
            source_ts = datetime.fromtimestamp(edit_ms / 1000.0, tz=timezone.utc)
        else:
            return "unknown", None, False, False, "FeatureServer metadata valid; no editingInfo.lastEditDate"

    else:
        return "unknown", None, False, False, "Service responded HTTP 200; no timestamp validator configured"

    if source_ts is None:
        return "unknown", None, False, False, "Missing source timestamp"

    if isinstance(max_age, (int, float)):
        age_seconds = (now - source_ts).total_seconds()
        if age_seconds > max_age:
            return (
                "stale",
                source_ts,
                True,
                True,
                f"Source timestamp {utc_now_iso(source_ts)} is {int(age_seconds)}s old (limit {int(max_age)}s)",
            )
    return "fresh", source_ts, True, False, None


def check_dataset(
    record: dict[str, Any],
    affected_tools: list[str],
    now: datetime,
    previous_entry: dict[str, Any] | None = None,
    fixture_map: dict[str, Any] | None = None,
    url_cache: dict[str, HttpResponse] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Evaluate one approved public dataset independently."""
    rec_id = record["id"]
    dist = record.get("distribution") or {}
    kind = dist.get("kind")
    probe_url = build_request_url(record, now)
    now_iso = utc_now_iso(now)
    prev_success = (previous_entry or {}).get("last_success")

    if fixture_map is not None:
        fixture_entry = fixture_map.get(rec_id) or fixture_map.get(probe_url) or fixture_map.get(dist.get("url", ""))
        if fixture_entry is None:
            resp = HttpResponse(0, {}, b"", error=f"Missing fixture for {rec_id}")
        else:
            resp = response_from_fixture(fixture_entry)
    else:
        cache_key = f"{kind}:{probe_url}"
        if url_cache is not None and cache_key in url_cache:
            resp = url_cache[cache_key]
        else:
            method = "HEAD" if kind == "reference" else "GET"
            resp = fetch_live(probe_url, method=method, timeout=timeout)
            if url_cache is not None:
                url_cache[cache_key] = resp

    if kind == "reference":
        if not resp.error and 200 <= resp.status_code < 400:
            status = "reachable"
            last_success = now_iso
            failure_reason = None
        else:
            status = "unreachable"
            last_success = prev_success
            failure_reason = resp.error or f"HTTP {resp.status_code}"
        return {
            "id": rec_id,
            "edition": record.get("edition"),
            "title": record.get("title"),
            "kind": "reference",
            "url": dist.get("url"),
            "status": status,
            "warning": False,
            "freshness_claim": False,
            "http_status": resp.status_code,
            "last_attempt": now_iso,
            "last_success": last_success,
            "source_timestamp": None,
            "age_seconds": None,
            "max_age_seconds": None,
            "failure_reason": failure_reason,
            "affected_tools": affected_tools,
        }

    # Service endpoint
    status, source_ts, freshness_claim, warning, reason = validate_service_response(record, resp, now)
    source_iso = utc_now_iso(source_ts) if source_ts is not None else None
    age_seconds = int((now - source_ts).total_seconds()) if source_ts is not None else None
    last_success = now_iso if status in ("fresh", "stale", "unknown") else prev_success

    return {
        "id": rec_id,
        "edition": record.get("edition"),
        "title": record.get("title"),
        "kind": "service",
        "url": dist.get("url"),
        "status": status,
        "warning": warning,
        "freshness_claim": freshness_claim,
        "http_status": resp.status_code,
        "last_attempt": now_iso,
        "last_success": last_success,
        "source_timestamp": source_iso,
        "age_seconds": age_seconds,
        "max_age_seconds": dist.get("max_age_seconds"),
        "failure_reason": reason,
        "affected_tools": affected_tools,
    }


def apply_overdue_status(
    health_data: dict[str, Any],
    now: datetime,
    max_overdue_seconds: int = DEFAULT_SCHEDULER_INTERVAL_SECONDS * 2,
) -> dict[str, Any]:
    """Mark entries whose last_attempt is older than max_overdue_seconds as overdue."""
    datasets = health_data.get("datasets") or {}
    for entry in datasets.values():
        last_dt = parse_iso_timestamp(entry.get("last_attempt"))
        if last_dt is None or (now - last_dt).total_seconds() > max_overdue_seconds:
            entry["status"] = "overdue"
            entry["warning"] = True
            if not entry.get("failure_reason"):
                entry["failure_reason"] = f"Last health check attempt exceeded {max_overdue_seconds}s schedule window"
    health_data["summary"] = summarize_results(datasets)
    return health_data


def summarize_results(datasets: dict[str, dict[str, Any]]) -> dict[str, int]:
    counts = {
        "total_checked": len(datasets),
        "fresh": 0,
        "stale": 0,
        "failed": 0,
        "overdue": 0,
        "unknown": 0,
        "reachable": 0,
        "unreachable": 0,
        "warnings": 0,
    }
    for entry in datasets.values():
        st = entry.get("status", "unknown")
        if st in counts:
            counts[st] += 1
        if entry.get("warning"):
            counts["warnings"] += 1
    return counts


def run_health_checks(
    index_path: Path,
    matrix_path: Path | None = None,
    output_path: Path | None = None,
    fixture_path: Path | None = None,
    now: datetime | None = None,
    dataset_filter: str | None = None,
    timeout: int = 15,
    operational_health_path: Path | None = None,
) -> dict[str, Any]:
    now_dt = now or datetime.now(timezone.utc)
    index_data = json.loads(index_path.read_text(encoding="utf-8"))

    matrix_data = None
    if matrix_path and matrix_path.exists():
        matrix_data = json.loads(matrix_path.read_text(encoding="utf-8"))

    previous_datasets: dict[str, Any] = {}
    if output_path and output_path.exists():
        try:
            prev = json.loads(output_path.read_text(encoding="utf-8"))
            previous_datasets = prev.get("datasets") or {}
        except Exception:
            previous_datasets = {}

    fixture_map = None
    if fixture_path:
        fixture_map = json.loads(fixture_path.read_text(encoding="utf-8"))

    tools_map = build_affected_tools_map(index_data, matrix_data)
    url_cache: dict[str, HttpResponse] = {}
    results: dict[str, dict[str, Any]] = dict(previous_datasets) if dataset_filter else {}

    for rec in index_data.get("records", []):
        if not is_approved_public_endpoint(rec):
            continue
        if dataset_filter and rec["id"] != dataset_filter:
            continue
        entry = check_dataset(
            rec,
            affected_tools=tools_map.get(rec["id"], []),
            now=now_dt,
            previous_entry=previous_datasets.get(rec["id"]),
            fixture_map=fixture_map,
            url_cache=url_cache,
            timeout=timeout,
        )
        results[rec["id"]] = entry

    output: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": utc_now_iso(now_dt),
        "scheduler_interval_seconds": DEFAULT_SCHEDULER_INTERVAL_SECONDS,
        "summary": summarize_results(results),
        "datasets": dict(sorted(results.items())),
    }
    if operational_health_path and operational_health_path.exists():
        try:
            op_health = json.loads(operational_health_path.read_text(encoding="utf-8"))
            if isinstance(op_health, dict) and isinstance(op_health.get("summary"), dict):
                output["operational_summary"] = {
                    "generated_at": op_health.get("generated_at"),
                    "scheduler_interval_seconds": op_health.get("scheduler_interval_seconds"),
                    **op_health["summary"],
                }
        except Exception:
            pass
    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check approved public Town of Provincetown catalog endpoints.")
    parser.add_argument("--index", type=Path, default=Path("releases/v1/index.json"))
    parser.add_argument("--matrix", type=Path, default=Path("migrations/v2/baseline/matrix.json"))
    parser.add_argument("--fallback-matrix", type=Path, default=Path("browser/data/matrix.json"))
    parser.add_argument("--output", type=Path, default=Path("browser/data/health.json"))
    parser.add_argument("--fixture", type=Path, default=None, help="JSON fixture mapping dataset IDs or URLs to mock responses")
    parser.add_argument("--now", type=str, default=None, help="Override UTC timestamp (ISO-8601) for deterministic checks")
    parser.add_argument("--dataset", type=str, default=None, help="Check a single approved public dataset ID")
    parser.add_argument("--timeout", type=int, default=15)
    parser.add_argument("--operational-health", type=Path, default=None, help="Optional operational-health.json path to summarize")
    args = parser.parse_args(argv)

    matrix_path = args.matrix if args.matrix.exists() else (args.fallback_matrix if args.fallback_matrix.exists() else None)
    now_dt = parse_iso_timestamp(args.now) if args.now else None
    if args.now and now_dt is None:
        print(f"Invalid --now timestamp: {args.now}", file=sys.stderr)
        return 2

    result = run_health_checks(
        index_path=args.index,
        matrix_path=matrix_path,
        output_path=args.output,
        fixture_path=args.fixture,
        now=now_dt,
        dataset_filter=args.dataset,
        timeout=args.timeout,
        operational_health_path=args.operational_health,
    )
    summary = result["summary"]
    print(
        f"Checked {summary['total_checked']} approved public endpoints: "
        f"fresh={summary['fresh']}, stale={summary['stale']}, failed={summary['failed']}, "
        f"overdue={summary['overdue']}, unknown={summary['unknown']}, "
        f"reachable={summary['reachable']}, unreachable={summary['unreachable']}, "
        f"warnings={summary['warnings']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
