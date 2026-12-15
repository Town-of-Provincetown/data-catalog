"""V4 environmental observation contract: validation, UTC windowing, cursors, and store protocol."""

from __future__ import annotations

import base64
import copy
import functools
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"

OBSERVATION_KINDS = ("current", "archive", "local", "derived_summary", "simulation")
ALLOWED_SOURCES = ("usgs", "weatherlink", "synthetic")
ALLOWED_QUALITY = ("ok", "provisional", "approved", "partial", "suspect", "missing", "withdrawn")


def parse_utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Empty UTC timestamp")
    text = value.strip()
    if not text.endswith("Z"):
        raise ValueError(f"UTC timestamp must end with Z: {value!r}")
    dt = datetime.fromisoformat(text[:-1] + "+00:00")
    if dt.tzinfo is None:
        raise ValueError(f"Timezone required: {value!r}")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime, *, preserve_millis: bool = False) -> str:
    utc_dt = dt.astimezone(timezone.utc)
    if preserve_millis and utc_dt.microsecond:
        ms = utc_dt.microsecond // 1000
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{ms:03d}Z"
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def usgs_inclusive_to_half_open(start_iso: str, end_iso: str) -> tuple[str, str]:
    """Convert USGS [start, end] inclusive UTC bounds into shared (start_excl, end_incl] UTC bounds."""
    start_dt = parse_utc(start_iso)
    end_dt = parse_utc(end_iso)
    if end_dt < start_dt:
        raise ValueError("end must be >= start")
    start_excl = start_dt - timedelta(milliseconds=1)
    return format_utc(start_excl, preserve_millis=True), format_utc(end_dt, preserve_millis=True)


def half_open_to_usgs_inclusive(start_excl_iso: str, end_incl_iso: str) -> tuple[str, str]:
    """Convert shared (start_excl, end_incl] UTC bounds back into USGS [start, end] inclusive bounds."""
    start_dt = parse_utc(start_excl_iso) + timedelta(milliseconds=1)
    end_dt = parse_utc(end_incl_iso)
    if end_dt < start_dt:
        raise ValueError("end_incl must be >= start_incl")
    return format_utc(start_dt, preserve_millis=True), format_utc(end_dt, preserve_millis=True)


def davis_epoch_to_utc(epoch_seconds: int) -> str:
    if isinstance(epoch_seconds, bool) or not isinstance(epoch_seconds, int) or epoch_seconds < 0:
        raise ValueError(f"Invalid Davis epoch seconds: {epoch_seconds!r}")
    return format_utc(datetime.fromtimestamp(epoch_seconds, tz=timezone.utc))


def utc_to_davis_epoch(utc_iso: str) -> int:
    return int(parse_utc(utc_iso).timestamp())


def davis_interval_to_window(observed_at_iso: str, interval_s: int) -> tuple[str, str]:
    """Map Davis archive interval-end timestamp and duration to (window_start_at, window_end_at]."""
    if isinstance(interval_s, bool) or not isinstance(interval_s, int) or interval_s <= 0:
        raise ValueError(f"Archive interval_s must be positive integer, got {interval_s!r}")
    end_dt = parse_utc(observed_at_iso)
    start_dt = end_dt - timedelta(seconds=interval_s)
    return format_utc(start_dt), format_utc(end_dt)


@functools.lru_cache(maxsize=1)
def _schema_registry() -> Registry:
    reg = Registry()
    for schema_file in sorted(SCHEMA_DIR.glob("*.schema.json")):
        schema = json.loads(schema_file.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        resource = Resource.from_contents(schema)
        schema_id = schema.get("$id")
        if schema_id:
            reg = reg.with_resource(schema_id, resource)
        reg = reg.with_resource(schema_file.name, resource)
    return reg


@functools.lru_cache(maxsize=8)
def _validator(filename: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / filename).read_text(encoding="utf-8"))
    return Draft202012Validator(schema, registry=_schema_registry(), format_checker=FormatChecker())


def _validate_schema(filename: str, payload: Any, label: str) -> None:
    validator = _validator(filename)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        err = errors[0]
        path = ".".join(str(p) for p in err.path) or "<root>"
        raise ValueError(f"{label} failed schema validation at {path}: {err.message}")


def validate_station(payload: dict[str, Any]) -> None:
    _validate_schema("station.schema.json", payload, "station")


def validate_observation(
    payload: dict[str, Any],
    *,
    allow_synthetic: bool = True,
    expected_units: dict[str, str] | None = None,
) -> None:
    _validate_schema("observation.schema.json", payload, "observation")
    if payload.get("window_start_at") and payload.get("window_end_at"):
        ws = parse_utc(payload["window_start_at"])
        we = parse_utc(payload["window_end_at"])
        if we < ws:
            raise ValueError("observation window_end_at must be >= window_start_at")
    if not allow_synthetic:
        assert_live_safe(payload)
    if expected_units:
        actual_units = payload.get("units") or {}
        for field, unit in expected_units.items():
            if field in actual_units and actual_units[field] != unit:
                raise ValueError(
                    f"Unit mismatch for {field}: expected {unit!r}, got {actual_units[field]!r}"
                )


def validate_history_response(payload: dict[str, Any], *, allow_synthetic: bool = False) -> None:
    _validate_schema("history-response.schema.json", payload, "history_response")
    start_dt = parse_utc(payload["window"]["start"])
    end_dt = parse_utc(payload["window"]["end"])
    if end_dt < start_dt:
        raise ValueError("history window.end must be >= window.start")
    for row in payload["rows"]:
        obs_dt = parse_utc(row["observed_at"])
        if not (start_dt < obs_dt <= end_dt):
            raise ValueError(f"row observed_at {row['observed_at']} outside (start, end]")
        if not allow_synthetic:
            assert_live_safe(row)


def validate_summary(payload: dict[str, Any], *, allow_synthetic: bool = True) -> None:
    _validate_schema("summary.schema.json", payload, "summary")
    ws = parse_utc(payload["window_start_utc"])
    we = parse_utc(payload["window_end_utc"])
    if we <= ws:
        raise ValueError("summary window_end_utc must be > window_start_utc")
    if not allow_synthetic and (payload.get("synthetic") or payload.get("source") == "synthetic"):
        raise ValueError("Synthetic summary rejected in live context")


def validate_health_event(payload: dict[str, Any]) -> None:
    _validate_schema("health-event.schema.json", payload, "health_event")


def validate_error(payload: dict[str, Any]) -> None:
    _validate_schema("error.schema.json", payload, "error")


def assert_live_safe(row: dict[str, Any]) -> None:
    if row.get("synthetic") is True or row.get("kind") == "simulation" or row.get("source") == "synthetic":
        raise ValueError("Synthetic or simulated observation rejected from live endpoint")


def filter_permitted_fields(
    row: dict[str, Any],
    allowed_fields: Iterable[str] | None = None,
) -> dict[str, Any]:
    allow = set(allowed_fields) if allowed_fields is not None else set(row.get("permitted_fields") or [])
    if not allow:
        return copy.deepcopy(row)
    filtered = copy.deepcopy(row)
    filtered["values"] = {k: v for k, v in (row.get("values") or {}).items() if k in allow}
    if "units" in filtered and isinstance(filtered["units"], dict):
        filtered["units"] = {k: v for k, v in filtered["units"].items() if k in allow}
    filtered["permitted_fields"] = sorted(allow)
    return filtered


def observation_identity_key(row: dict[str, Any]) -> tuple[str, str, str, str, str, int]:
    """Stable idempotent key excluding retrieval/retry timestamps."""
    obs_norm = format_utc(parse_utc(row["observed_at"]), preserve_millis=True)
    return (
        row["station"],
        row["sensor"],
        row["source"],
        row["kind"],
        obs_norm,
        int(row["interval_s"]),
    )


def _canonical_content(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "values": row.get("values") or {},
        "units": row.get("units") or {},
        "quality": row.get("quality"),
        "approval_status": row.get("approval_status"),
        "qualifier": row.get("qualifier"),
        "withdrawn": bool(row.get("withdrawn", False)),
        "vertical_reference": row.get("vertical_reference"),
        "mapping_version": row.get("mapping_version"),
    }


def encode_cursor(observed_at: str, sensor: str, kind: str, interval_s: int) -> str:
    payload = {
        "v": 1,
        "observed_at": format_utc(parse_utc(observed_at), preserve_millis=True),
        "sensor": sensor,
        "kind": kind,
        "interval_s": int(interval_s),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str, str, int]:
    if not isinstance(cursor, str) or not cursor:
        raise ValueError("Empty cursor")
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Malformed cursor") from exc
    if not isinstance(data, dict) or data.get("v") != 1:
        raise ValueError("Unsupported cursor version")
    return (
        format_utc(parse_utc(data["observed_at"]), preserve_millis=True),
        str(data["sensor"]),
        str(data["kind"]),
        int(data["interval_s"]),
    )


def check_freshness(
    observed_at: str | None,
    *,
    now: datetime,
    expires_at: str | None = None,
    max_age_seconds: int | None = None,
    max_future_skew_seconds: int = 300,
) -> dict[str, Any]:
    now_utc = now.astimezone(timezone.utc)
    if not observed_at:
        return {"status": "missing", "age_seconds": None, "stale": True, "clock_skew_rejected": False}
    obs_dt = parse_utc(observed_at)
    age_s = int((now_utc - obs_dt).total_seconds())
    if age_s < -max_future_skew_seconds:
        return {"status": "missing", "age_seconds": age_s, "stale": True, "clock_skew_rejected": True}
    exp_dt = parse_utc(expires_at) if expires_at else None
    is_stale = bool((exp_dt is not None and now_utc > exp_dt) or (max_age_seconds is not None and age_s > max_age_seconds))
    return {
        "status": "stale" if is_stale else "fresh",
        "age_seconds": max(0, age_s),
        "stale": is_stale,
        "clock_skew_rejected": False,
    }


def make_error(
    code: str,
    message: str,
    status: int,
    *,
    retryable: bool = False,
    request_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    err = {
        "version": 1,
        "error": {
            "code": code,
            "message": message,
            "status": status,
            "retryable": retryable,
            "request_id": request_id,
            "details": details,
        },
    }
    validate_error(err)
    return err


class MemoryObservationStore:
    """In-memory conformance implementation of the V4 store adapter (put_batch, latest, range)."""

    def __init__(self, *, mode: str = "live") -> None:
        if mode not in ("live", "test"):
            raise ValueError(f"Invalid store mode: {mode!r}")
        self.mode = mode
        self._accepted: dict[tuple[str, str, str, str, str, int], dict[str, Any]] = {}
        self._revisions: dict[tuple[str, str, str, str, str, int], list[dict[str, Any]]] = {}

    def put_batch(
        self,
        rows: list[dict[str, Any]],
        *,
        expected_units: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        inserted = 0
        revised = 0
        unchanged = 0
        ranges: dict[str, list[datetime]] = {}

        for raw_row in rows:
            row = copy.deepcopy(raw_row)
            validate_observation(
                row,
                allow_synthetic=(self.mode == "test"),
                expected_units=expected_units,
            )
            key = observation_identity_key(row)
            existing = self._accepted.get(key)
            if existing is None:
                self._accepted[key] = row
                self._revisions.setdefault(key, []).append(row)
                inserted += 1
            else:
                in_rev = parse_utc(row.get("provider_revised_at") or row["observed_at"])
                ex_rev = parse_utc(existing.get("provider_revised_at") or existing["observed_at"])
                if _canonical_content(row) == _canonical_content(existing):
                    unchanged += 1
                    continue
                if in_rev < ex_rev:
                    unchanged += 1
                    continue
                # Preserve first_retrieved_at from earliest receipt while updating accepted revision
                if "retrieved_at" in existing:
                    row.setdefault("mapping_version", existing.get("mapping_version"))
                self._accepted[key] = row
                self._revisions.setdefault(key, []).append(row)
                revised += 1

            obs_dt = parse_utc(row["observed_at"])
            bounds = ranges.setdefault(row["station"], [obs_dt, obs_dt])
            if obs_dt < bounds[0]:
                bounds[0] = obs_dt
            if obs_dt > bounds[1]:
                bounds[1] = obs_dt

        affected_ranges = [
            {
                "station": st,
                "min_observed_at": format_utc(b[0], preserve_millis=True),
                "max_observed_at": format_utc(b[1], preserve_millis=True),
            }
            for st, b in sorted(ranges.items())
        ]
        return {
            "inserted": inserted,
            "revised": revised,
            "unchanged": unchanged,
            "affected_ranges": affected_ranges,
        }

    def latest(
        self,
        station: str,
        kind: str = "current",
        *,
        now: datetime | None = None,
        max_age_seconds: int | None = None,
    ) -> dict[str, dict[str, Any]]:
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        by_sensor: dict[str, dict[str, Any]] = {}
        for row in self._accepted.values():
            if row["station"] != station or row["kind"] != kind or row.get("withdrawn"):
                continue
            sensor = row["sensor"]
            prev = by_sensor.get(sensor)
            if prev is None or parse_utc(row["observed_at"]) > parse_utc(prev["observed_at"]):
                by_sensor[sensor] = row

        result: dict[str, dict[str, Any]] = {}
        for sensor, row in sorted(by_sensor.items()):
            copy_row = copy.deepcopy(row)
            freshness = check_freshness(
                copy_row["observed_at"],
                now=now_dt,
                expires_at=copy_row.get("expires_at"),
                max_age_seconds=max_age_seconds,
            )
            result[sensor] = {
                "observation": copy_row,
                "freshness": freshness,
                "revisions": len(self._revisions.get(observation_identity_key(row), [])),
            }
        return result

    def range(
        self,
        *,
        station: str,
        start: str,
        end: str,
        kind: str | None = None,
        cursor: str | None = None,
        limit: int = 500,
        include_withdrawn: bool = False,
        expected_step_seconds: int | None = None,
    ) -> dict[str, Any]:
        if limit < 1 or limit > 5000:
            raise ValueError("limit must be between 1 and 5000")
        start_dt = parse_utc(start)
        end_dt = parse_utc(end)
        if end_dt < start_dt:
            raise ValueError("end must be >= start")

        cursor_tuple = decode_cursor(cursor) if cursor else None

        matching: list[dict[str, Any]] = []
        for row in self._accepted.values():
            if row["station"] != station:
                continue
            if kind is not None and row["kind"] != kind:
                continue
            if not include_withdrawn and row.get("withdrawn"):
                continue
            obs_dt = parse_utc(row["observed_at"])
            if not (start_dt < obs_dt <= end_dt):
                continue
            matching.append(row)

        def sort_key(r: dict[str, Any]) -> tuple[str, str, str, int]:
            return (
                format_utc(parse_utc(r["observed_at"]), preserve_millis=True),
                r["sensor"],
                r["kind"],
                int(r["interval_s"]),
            )

        matching.sort(key=sort_key)

        filtered = (
            [r for r in matching if sort_key(r) > cursor_tuple]
            if cursor_tuple is not None
            else matching
        )
        page = [copy.deepcopy(r) for r in filtered[:limit]]
        next_cursor = (
            encode_cursor(
                page[-1]["observed_at"],
                page[-1]["sensor"],
                page[-1]["kind"],
                int(page[-1]["interval_s"]),
            )
            if len(filtered) > limit
            else None
        )

        # Compute coverage over full (start, end] window
        distinct_times = sorted({parse_utc(r["observed_at"]) for r in matching})
        gaps: list[dict[str, Any]] = []
        expected_count: int | None = None
        completeness_ratio: float | None = None
        if expected_step_seconds and expected_step_seconds > 0:
            total_s = int((end_dt - start_dt).total_seconds())
            expected_count = max(0, total_s // expected_step_seconds)
            observed_count = len(distinct_times)
            completeness_ratio = (
                round(min(1.0, observed_count / expected_count), 4)
                if expected_count > 0
                else (1.0 if observed_count > 0 else 0.0)
            )
            for prev_t, cur_t in zip(distinct_times, distinct_times[1:]):
                diff_s = int((cur_t - prev_t).total_seconds())
                if diff_s > expected_step_seconds:
                    missing = (diff_s // expected_step_seconds) - 1
                    if missing >= 1:
                        gaps.append(
                            {
                                "start": format_utc(prev_t),
                                "end": format_utc(cur_t),
                                "missing_intervals": missing,
                                "reason": "missing_upstream_intervals",
                            }
                        )
        else:
            observed_count = len(distinct_times)

        coverage = {
            "expected_count": expected_count,
            "observed_count": observed_count,
            "completeness_ratio": completeness_ratio,
            "earliest_at": format_utc(distinct_times[0]) if distinct_times else None,
            "latest_at": format_utc(distinct_times[-1]) if distinct_times else None,
            "gaps": gaps,
        }
        return {"rows": page, "next_cursor": next_cursor, "coverage": coverage}

    def revisions_for(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        return copy.deepcopy(self._revisions.get(observation_identity_key(row), []))
