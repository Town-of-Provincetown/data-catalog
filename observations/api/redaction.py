"""Strict response, error, and log redaction for V4 public observation endpoints (#144)."""

from __future__ import annotations

import copy
import re
from typing import Any, Iterable

from observations.contract import assert_live_safe, filter_permitted_fields

RESTRICTED_FIELD_NAMES = frozenset(
    {
        "station_id",
        "did",
        "lsid",
        "tx_id",
        "device_id",
        "battery_status",
        "rx_state",
        "api_key",
        "api_secret",
        "password",
        "token",
        "dsn",
    }
)

OBSERVATION_SCHEMA_FIELDS = (
    "version",
    "dataset",
    "edition",
    "station",
    "sensor",
    "source",
    "series",
    "statistic",
    "kind",
    "observed_at",
    "window_start_at",
    "window_end_at",
    "interval_s",
    "retrieved_at",
    "provider_revised_at",
    "expires_at",
    "values",
    "units",
    "vertical_reference",
    "quality",
    "approval_status",
    "qualifier",
    "permitted_fields",
    "attribution",
    "mapping_version",
    "revision_id",
    "withdrawn",
    "synthetic",
)

DSN_RE = re.compile(r"(?i)postgres(?:ql)?://[^\s\"']+")
CRED_URL_RE = re.compile(r"(https?://)([^:@\s]+):([^@\s]+)@")
SECRET_KV_RE = re.compile(
    r"(?i)(api[-_]?key|api[-_]?secret|x-api-secret|authorization|password|token|station[-_]?id|device[-_]?id|did|lsid)\s*[:=]\s*([^\s,;\"'&]+)"
)
LOCAL_PATH_RE = re.compile(r"(?:/Users/|/home/|/Volumes/|[a-zA-Z]:[\\/]+Users[\\/])[^\s\"']*")


def sanitize_error_message(message: str, extra_secrets: Iterable[str] = ()) -> str:
    text = str(message or "Request failed")
    for sec in extra_secrets:
        if sec and len(str(sec)) >= 3:
            text = text.replace(str(sec), "[REDACTED]")
    text = DSN_RE.sub("postgresql://[REDACTED]", text)
    text = CRED_URL_RE.sub(r"\1[REDACTED]:[REDACTED]@", text)
    text = SECRET_KV_RE.sub(r"\1=[REDACTED]", text)
    text = LOCAL_PATH_RE.sub("[REDACTED_PATH]", text)
    return text


def sanitize_log_entry(entry: dict[str, Any], extra_secrets: Iterable[str] = ()) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (entry or {}).items():
        lk = str(k).lower()
        if lk in RESTRICTED_FIELD_NAMES or any(s in lk for s in ("secret", "password", "token", "dsn", "api_key")):
            out[k] = "[REDACTED]"
        elif isinstance(v, str):
            out[k] = sanitize_error_message(v, extra_secrets)
        elif isinstance(v, dict):
            out[k] = sanitize_log_entry(v, extra_secrets)
        else:
            out[k] = v
    return out


def sanitize_public_observation(
    row: dict[str, Any],
    *,
    allowed_fields: Iterable[str] | None = None,
    allow_synthetic: bool = False,
) -> dict[str, Any]:
    """Strip restricted/staff-only keys, enforce schema properties, and block synthetic leaks."""
    if not allow_synthetic:
        assert_live_safe(row)

    allow = set(allowed_fields) if allowed_fields is not None else set(row.get("permitted_fields") or [])
    allow -= RESTRICTED_FIELD_NAMES
    filtered = filter_permitted_fields(row, allow) if allow else copy.deepcopy(row)

    vals = filtered.get("values") or {}
    filtered["values"] = {k: v for k, v in vals.items() if k not in RESTRICTED_FIELD_NAMES}
    if isinstance(filtered.get("units"), dict):
        filtered["units"] = {k: v for k, v in filtered["units"].items() if k in filtered["values"]}
    if "permitted_fields" in filtered:
        filtered["permitted_fields"] = sorted(
            f for f in filtered["permitted_fields"] if f not in RESTRICTED_FIELD_NAMES
        )

    out: dict[str, Any] = {}
    for field in OBSERVATION_SCHEMA_FIELDS:
        if field in filtered:
            out[field] = filtered[field]
    return out
