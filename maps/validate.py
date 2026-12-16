"""Schema, geographic, rights, privacy, and catalog-parent validator for v1 map manifests."""

from __future__ import annotations

import argparse
import datetime as dt
import functools
import ipaddress
import json
import math
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from jsonschema import Draft202012Validator, FormatChecker
from pyproj import CRS
from pyproj.exceptions import CRSError

from .manifest import (
    HEIGHT_QUANTITIES,
    INTEGER_DTYPE_RANGES,
    LENGTH_UNITS,
    MANIFEST_SCHEMA_PATH,
    MAX_MANIFEST_BYTES,
    SCHEMA_VERSION,
    UNKNOWN_TOKENS,
    ManifestLoadError,
    find_catalog_root,
    load_catalog_records,
    load_schema,
    parse_json_strict,
    read_utf8_file_strict,
)

# Exact parity with scripts/catalog/checks.py:181-188.
PRIVATE = re.compile(
    r"(?i)(?:/Users/|/home/|/Volumes/|[a-z]:[\\/]+Users[\\/]|\\\\[a-z0-9.-]+\\|"
    r"(?:file|smb)://|https?://(?:localhost|127\.|10\.|192\.168\.|[^/\s]+\.internal\b)|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:github_pat_|gh[pousr]_)[\w]{20,}|"
    r"(?:token|password|api[_-]?key|signature)\s*[\x22']?\s*[:=]\s*[\x22']?[\w-]{6,}|"
    r"\b\d{3}-\d{2}-\d{4}\b|[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|"
    r"\b(?:ssn|social_security_number|owner_name|home_phone|personal_email)\b)"
)

EDITION_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.(\d+)$")
UTC_TIMESTAMP_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?Z$"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
EPSG_RE = re.compile(r"^EPSG:([1-9][0-9]*)$")
TEMPLATE_TOKEN_RE = re.compile(r"\{([^{}]*)\}")

ALLOWED_TEMPLATE_TOKENS: frozenset[str] = frozenset({"z", "x", "y", "-y", "r", "ratio", "s"})
FORBIDDEN_HOSTED_SEGMENTS: frozenset[str] = frozenset(
    {"candidate", "candidates", "map-candidates", "restricted", "map-restricted"}
)
ALLOWED_FORMATS_BY_KIND: dict[str, frozenset[str]] = {
    "vector": frozenset({"pmtiles", "xyz"}),
    "raster": frozenset({"pmtiles", "xyz", "terrarium"}),
    "numeric_grid": frozenset({"int16-grid", "uint8-grid", "float32-grid", "json", "terrarium"}),
    "geojson": frozenset({"geojson"}),
}
FORMAT_TO_DTYPE: dict[str, str] = {
    "int16-grid": "int16",
    "uint8-grid": "uint8",
    "float32-grid": "float32",
}
MULTI_BYTE_DTYPES: frozenset[str] = frozenset(
    {"int16", "uint16", "int32", "uint32", "float32", "float64"}
)
ALLOWED_VERTICAL_DATUMS: frozenset[str] = frozenset({"NAVD88", "MLLW", "MLW", "LMSL", "MSL"})
ALLOWED_VERTICAL_POSITIVE: frozenset[str] = frozenset({"up", "down"})
ALLOWED_REDISTRIBUTION: frozenset[str] = frozenset({"permitted", "prohibited", "conditional"})

HEIGHT_ID_KEYWORDS: tuple[str, ...] = (
    "elevation",
    "depth",
    "bathy",
    "topobathy",
    "water-level",
    "water_level",
    "inundation",
    "flood",
    "reach",
    "sounding",
    "shoal",
    "surge",
    "wave-height",
    "wave_height",
    "dem",
    "dtm",
    "dsm",
    "height",
)

PII_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "owner" + "_name",
        "owner",
        "owner" + "_addr",
        "mailing_address",
        "mailing_addr",
        "mail_addr",
        "mail_address",
        "s" + "sn",
        "social_security" + "_number",
        "home" + "_phone",
        "personal" + "_email",
    }
)


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_known(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() not in UNKNOWN_TOKENS


def _scrub(message: str) -> str:
    if PRIVATE.search(message):
        return "privacy: possible private path, credential, or PII detected (redacted)"
    return message


def _format_json_path(parts: list[Any] | tuple[Any, ...]) -> str:
    out = "$"
    for part in parts:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}"
    return out


def _parse_utc_timestamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    match = UTC_TIMESTAMP_RE.fullmatch(value)
    if not match:
        return None
    year, month, day, hour, minute, second, frac = match.groups()
    microsecond = int(frac[:6].ljust(6, "0")) if frac else 0
    try:
        return dt.datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(second),
            microsecond,
            tzinfo=dt.timezone.utc,
        )
    except ValueError:
        return None


def _is_valid_edition_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    match = EDITION_RE.fullmatch(value)
    if not match:
        return False
    year, month, day, _ = match.groups()
    try:
        dt.date(int(year), int(month), int(day))
    except ValueError:
        return False
    return True


def _decode_path_fully(raw_path: str) -> str:
    decoded = raw_path
    for _ in range(3):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    return decoded


def _has_path_traversal(raw_path: str) -> bool:
    for candidate in (raw_path, _decode_path_fully(raw_path)):
        if "\\" in candidate:
            return True
        segments = candidate.split("/")
        if any(seg == ".." for seg in segments):
            return True
    return False


def _validate_public_url(
    url: Any,
    path_prefix: str,
    errors: list[str],
    *,
    allow_tile_templates: bool = False,
) -> None:
    if not isinstance(url, str) or not url:
        errors.append(f"{path_prefix}: url: must be a non-empty https:// string")
        return
    if any(ch.isspace() for ch in url) or "\\" in url or "\0" in url:
        errors.append(f"{path_prefix}: url: contains forbidden whitespace, backslash, or NUL")
        return
    try:
        parsed = urlsplit(url)
    except ValueError:
        errors.append(f"{path_prefix}: url: malformed URL")
        return

    if parsed.scheme != "https":
        errors.append(f"{path_prefix}: url: must use https:// scheme")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        errors.append(f"{path_prefix}: url: embedded credentials are forbidden")

    host = parsed.hostname or ""
    host_norm = host.rstrip(".").lower()
    if not host_norm or host_norm == "localhost":
        errors.append(f"{path_prefix}: url: must use a public fully qualified domain name")
    elif host_norm.endswith((".local", ".internal", ".lan")):
        errors.append(f"{path_prefix}: url: internal/local hostnames are forbidden")
    else:
        try:
            address = ipaddress.ip_address(host_norm)
        except ValueError:
            if "." not in host_norm:
                errors.append(
                    f"{path_prefix}: url: must use a public fully qualified domain name"
                )
        else:
            if not address.is_global:
                errors.append(f"{path_prefix}: url: non-global IP addresses are forbidden")

    if _has_path_traversal(parsed.path):
        errors.append(f"{path_prefix}: url: path traversal segments ('..') are forbidden")

    if not allow_tile_templates:
        decoded_url = _decode_path_fully(url)
        if "{" in url or "}" in url or "{" in decoded_url or "}" in decoded_url:
            errors.append(f"{path_prefix}: url: template placeholders are not allowed here")


def _validate_wgs84_bounds(bounds: Any, path_prefix: str, errors: list[str]) -> None:
    if not isinstance(bounds, list) or len(bounds) != 4:
        errors.append(f"{path_prefix}: bounds: must be a 4-element [west, south, east, north] array")
        return
    if not all(_is_finite_number(v) for v in bounds):
        errors.append(f"{path_prefix}: bounds: all four coordinates must be finite numbers (not bool)")
        return
    west, south, east, north = (float(v) for v in bounds)
    if not (-180.0 <= west <= 180.0 and -180.0 <= east <= 180.0):
        errors.append(f"{path_prefix}: bounds: longitudes must be within [-180, 180]")
    if not (-90.0 <= south <= 90.0 and -90.0 <= north <= 90.0):
        errors.append(f"{path_prefix}: bounds: latitudes must be within [-90, 90]")
    if not (west < east):
        errors.append(f"{path_prefix}: bounds: west ({west}) must be strictly less than east ({east})")
    if not (south < north):
        errors.append(
            f"{path_prefix}: bounds: south ({south}) must be strictly less than north ({north})"
        )


def _validate_crs_code(code: Any, path_prefix: str, errors: list[str]) -> None:
    if not isinstance(code, str):
        errors.append(f"{path_prefix}: crs: must be an EPSG code string")
        return
    match = EPSG_RE.fullmatch(code)
    if not match:
        errors.append(f"{path_prefix}: crs: expected 'EPSG:<code>', got {code!r}")
        return
    epsg_int = int(match.group(1))
    try:
        crs = CRS.from_epsg(epsg_int)
    except CRSError:
        errors.append(f"{path_prefix}: crs: unknown EPSG code {code!r}")
        return
    if not (crs.is_geographic or crs.is_projected):
        errors.append(
            f"{path_prefix}: crs: {code!r} must be a horizontal geographic or projected CRS"
        )


def _pre_schema_walk(node: Any, path: list[Any], errors: list[str]) -> None:
    path_str = _format_json_path(path)
    if isinstance(node, dict):
        for key, value in node.items():
            if not isinstance(key, str):
                errors.append(f"{path_str}: type: object keys must be strings")
                continue
            if "\0" in key:
                errors.append(f"{path_str}: privacy: NUL byte detected in object key")
            elif PRIVATE.search(key):
                errors.append(
                    f"{path_str}: privacy: possible private path, credential, or PII detected in key"
                )
            _pre_schema_walk(value, [*path, key], errors)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _pre_schema_walk(item, [*path, idx], errors)
    elif isinstance(node, float):
        if not math.isfinite(node):
            errors.append(f"{path_str}: number: non-finite float (NaN/Infinity) is forbidden")
    elif isinstance(node, str):
        if "\0" in node:
            errors.append(f"{path_str}: privacy: NUL byte detected in string value")
        elif PRIVATE.search(node):
            errors.append(
                f"{path_str}: privacy: possible private path, credential, or PII detected"
            )


@functools.lru_cache(maxsize=4)
def _get_schema_validator(schema_path: Path = MANIFEST_SCHEMA_PATH) -> Draft202012Validator:
    schema = load_schema(schema_path)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _has_structured_vertical(record: dict[str, Any]) -> bool:
    spatial = record.get("spatial")
    if not isinstance(spatial, dict):
        return False
    vertical = spatial.get("vertical")
    return isinstance(vertical, dict) and bool(vertical.get("datum"))


def _asset_id_has_height_keyword(asset_id: str) -> bool:
    lowered = asset_id.lower()
    tokens = re.split(r"[._-]+", lowered)
    for kw in HEIGHT_ID_KEYWORDS:
        if "-" in kw or "_" in kw:
            if kw in lowered:
                return True
        elif kw in tokens or (len(kw) >= 5 and kw in lowered):
            return True
    return False


def _validate_resolution(res: Any, path_prefix: str, errors: list[str]) -> None:
    if isinstance(res, dict):
        if "value" in res:
            val = res["value"]
            if not _is_finite_number(val) or float(val) <= 0:
                errors.append(f"{path_prefix}.resolution.value: must be a positive finite number")
        if "degrees" in res:
            deg = res["degrees"]
            if not _is_finite_number(deg) or float(deg) <= 0:
                errors.append(f"{path_prefix}.resolution.degrees: must be a positive finite number")
    elif not _is_finite_number(res) or float(res) <= 0:
        errors.append(f"{path_prefix}.resolution: must be a positive finite number or object")


def _validate_grid(asset: dict[str, Any], path_prefix: str, errors: list[str]) -> None:
    grid = asset.get("grid")
    if not isinstance(grid, dict):
        errors.append(f"{path_prefix}.grid: must be an object")
        return

    for dim in ("width", "height"):
        val = grid.get(dim)
        if not _is_strict_int(val) or val < 1:
            errors.append(f"{path_prefix}.grid.{dim}: must be a strict integer >= 1")

    cell_size = grid.get("cell_size")
    if isinstance(cell_size, list):
        if len(cell_size) != 2 or not all(_is_finite_number(v) and float(v) > 0 for v in cell_size):
            errors.append(
                f"{path_prefix}.grid.cell_size: 2-element array must contain positive finite numbers"
            )
        if "cell_size_y" in grid:
            errors.append(
                f"{path_prefix}.grid.cell_size_y: cannot be set when cell_size is a 2-element array"
            )
    elif not _is_finite_number(cell_size) or float(cell_size) <= 0:
        errors.append(f"{path_prefix}.grid.cell_size: must be a positive finite number")

    if "cell_size_y" in grid:
        csy = grid["cell_size_y"]
        if not _is_finite_number(csy) or float(csy) <= 0:
            errors.append(f"{path_prefix}.grid.cell_size_y: must be a positive finite number")

    scale = grid.get("scale")
    if not _is_finite_number(scale) or float(scale) <= 0:
        errors.append(f"{path_prefix}.grid.scale: must be a positive finite number")

    for num_field in ("origin_x", "origin_y", "offset"):
        val = grid.get(num_field)
        if not _is_finite_number(val):
            errors.append(f"{path_prefix}.grid.{num_field}: must be a finite number (not bool)")

    dtype = grid.get("dtype")
    byte_order = grid.get("byte_order")
    fmt = asset.get("format")
    expected_dtype = FORMAT_TO_DTYPE.get(fmt) if isinstance(fmt, str) else None
    if expected_dtype is not None and dtype != expected_dtype:
        errors.append(
            f"{path_prefix}.grid.dtype: format {fmt!r} requires dtype {expected_dtype!r}, got {dtype!r}"
        )
    if dtype in MULTI_BYTE_DTYPES and byte_order == "none":
        errors.append(
            f"{path_prefix}.grid.byte_order: multi-byte dtype {dtype!r} cannot use byte_order 'none'"
        )

    if "nodata" in asset:
        nodata = asset["nodata"]
        if isinstance(nodata, bool):
            errors.append(f"{path_prefix}.nodata: boolean values are not valid numeric nodata")
        elif isinstance(nodata, (int, float)):
            if not math.isfinite(nodata):
                errors.append(f"{path_prefix}.nodata: must be finite")
            elif isinstance(dtype, str) and dtype in INTEGER_DTYPE_RANGES:
                lo, hi = INTEGER_DTYPE_RANGES[dtype]
                if not _is_strict_int(nodata) or not (lo <= nodata <= hi):
                    errors.append(
                        f"{path_prefix}.nodata: integer dtype {dtype!r} requires integer nodata in [{lo}, {hi}]"
                    )


def _validate_temporal(temporal: Any, path_prefix: str, errors: list[str]) -> None:
    if not isinstance(temporal, dict):
        errors.append(f"{path_prefix}.temporal: must be an object")
        return

    parsed_times: dict[str, dt.datetime] = {}
    for field in ("run_time", "issued_at", "expires_at", "valid_from", "valid_to"):
        if field in temporal:
            ts = _parse_utc_timestamp(temporal[field])
            if ts is None:
                errors.append(f"{path_prefix}.temporal.{field}: invalid UTC RFC 3339 timestamp")
            else:
                parsed_times[field] = ts

    if "issued_at" in parsed_times and "expires_at" in parsed_times:
        if not (parsed_times["expires_at"] > parsed_times["issued_at"]):
            errors.append(f"{path_prefix}.temporal: expires_at must be strictly after issued_at")

    if "valid_from" in parsed_times and "valid_to" in parsed_times:
        if not (parsed_times["valid_from"] <= parsed_times["valid_to"]):
            errors.append(f"{path_prefix}.temporal: valid_from must be <= valid_to")

    if "native_step_seconds" in temporal:
        step = temporal["native_step_seconds"]
        if not _is_strict_int(step) or step < 1:
            errors.append(
                f"{path_prefix}.temporal.native_step_seconds: must be a strict integer >= 1"
            )

    if "valid_times" in temporal:
        raw_list = temporal["valid_times"]
        if isinstance(raw_list, list):
            vt_parsed: list[dt.datetime] = []
            for idx, item in enumerate(raw_list):
                ts = _parse_utc_timestamp(item)
                if ts is None:
                    errors.append(
                        f"{path_prefix}.temporal.valid_times[{idx}]: invalid UTC RFC 3339 timestamp"
                    )
                else:
                    vt_parsed.append(ts)
            for idx in range(1, len(vt_parsed)):
                if not (vt_parsed[idx] > vt_parsed[idx - 1]):
                    errors.append(
                        f"{path_prefix}.temporal.valid_times: timestamps must be strictly increasing"
                    )
                    break
            if vt_parsed:
                if "valid_from" in parsed_times and vt_parsed[0] < parsed_times["valid_from"]:
                    errors.append(
                        f"{path_prefix}.temporal.valid_times: first timestamp precedes valid_from"
                    )
                if "valid_to" in parsed_times and vt_parsed[-1] > parsed_times["valid_to"]:
                    errors.append(
                        f"{path_prefix}.temporal.valid_times: last timestamp exceeds valid_to"
                    )


def _validate_asset(
    asset: Any,
    idx: int,
    seen_ids: set[str],
    catalog_records: dict[tuple[str, str], dict[str, Any]] | None,
    errors: list[str],
) -> None:
    prefix = f"$.assets[{idx}]"
    if not isinstance(asset, dict):
        errors.append(f"{prefix}: must be an object")
        return

    asset_id = asset.get("id")
    if isinstance(asset_id, str):
        if ".." in asset_id:
            errors.append(f"{prefix}.id: '..' path traversal sequence is forbidden in asset ID")
        if asset_id in seen_ids:
            errors.append(f"{prefix}.id: duplicate asset id {asset_id!r}")
        else:
            seen_ids.add(asset_id)

    edition = asset.get("edition")
    if isinstance(edition, str) and not _is_valid_edition_date(edition):
        errors.append(
            f"{prefix}.edition: invalid calendar date or format in edition {edition!r}"
        )

    kind = asset.get("kind")
    fmt = asset.get("format")
    delivery_mode = asset.get("delivery_mode")

    # Kind <-> Format compatibility
    if isinstance(kind, str) and isinstance(fmt, str):
        allowed_formats = ALLOWED_FORMATS_BY_KIND.get(kind)
        if allowed_formats is not None and fmt not in allowed_formats:
            errors.append(
                f"{prefix}.format: format {fmt!r} is incompatible with kind {kind!r}"
            )

    # Bounds
    if "bounds" in asset:
        _validate_wgs84_bounds(asset["bounds"], prefix, errors)

    # Zoom checks (strict int, rejecting bool)
    zoom_required = kind in ("vector", "raster") or fmt in ("pmtiles", "xyz", "terrarium")
    has_min = "minzoom" in asset
    has_max = "maxzoom" in asset
    if zoom_required and (not has_min or not has_max):
        errors.append(f"{prefix}: zoom: minzoom and maxzoom are required for {kind}/{fmt}")
    if has_min != has_max:
        errors.append(f"{prefix}: zoom: minzoom and maxzoom must be specified together")
    if has_min and has_max:
        minz, maxz = asset["minzoom"], asset["maxzoom"]
        if not _is_strict_int(minz) or not _is_strict_int(maxz):
            errors.append(f"{prefix}: zoom: minzoom and maxzoom must be strict integers (not bool)")
        elif not (0 <= minz <= maxz <= 24):
            errors.append(
                f"{prefix}: zoom: require 0 <= minzoom ({minz}) <= maxzoom ({maxz}) <= 24"
            )

    if "tile_size" in asset and isinstance(asset["tile_size"], bool):
        errors.append(f"{prefix}.tile_size: must be an integer (256 or 512), not bool")

    if "resolution" in asset:
        _validate_resolution(asset["resolution"], prefix, errors)

    # URL & delivery mode checks
    url = asset.get("url")
    is_direct_tile = delivery_mode == "direct" and fmt in ("xyz", "terrarium")
    _validate_public_url(url, prefix, errors, allow_tile_templates=is_direct_tile)

    if isinstance(url, str):
        parsed_url = urlsplit(url)
        decoded_segments = [
            seg.lower() for seg in _decode_path_fully(parsed_url.path).split("/") if seg
        ]
        if delivery_mode == "hosted":
            for seg in decoded_segments:
                if seg in FORBIDDEN_HOSTED_SEGMENTS:
                    errors.append(
                        f"{prefix}.url: hosted URLs cannot reference restricted or candidate zone segment {seg!r}"
                    )
                    break
        elif is_direct_tile:
            # Verify balanced braces and allowed tokens
            stripped = TEMPLATE_TOKEN_RE.sub("", url)
            if "{" in stripped or "}" in stripped:
                errors.append(f"{prefix}.url: unbalanced or nested braces in tile template")
            tokens = TEMPLATE_TOKEN_RE.findall(url)
            token_set = set(tokens)
            unknown_tokens = sorted(t for t in token_set if t not in ALLOWED_TEMPLATE_TOKENS)
            if unknown_tokens:
                errors.append(
                    f"{prefix}.url: unsupported tile template placeholder(s): {unknown_tokens}"
                )
            if not ("z" in token_set and "x" in token_set and ("y" in token_set or "-y" in token_set)):
                errors.append(
                    f"{prefix}.url: direct {fmt!r} tile URL must include {{z}}, {{x}}, and {{y}} (or {{-y}})"
                )

    # Hosted integrity checks
    if delivery_mode == "hosted":
        sha = asset.get("sha256")
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            errors.append(
                f"{prefix}.sha256: delivery_mode 'hosted' requires a 64-character lowercase hex sha256"
            )
        size_bytes = asset.get("size_bytes")
        if not _is_strict_int(size_bytes) or size_bytes < 0:
            errors.append(
                f"{prefix}.size_bytes: delivery_mode 'hosted' requires a non-negative integer size_bytes"
            )
    else:
        if "size_bytes" in asset and asset["size_bytes"] is not None:
            if not _is_strict_int(asset["size_bytes"]) or asset["size_bytes"] < 0:
                errors.append(f"{prefix}.size_bytes: must be a non-negative integer or null")

    # CRS checks
    if "crs" in asset:
        _validate_crs_code(asset["crs"], prefix, errors)
    if "working_crs" in asset:
        _validate_crs_code(asset["working_crs"], f"{prefix}.working_crs", errors)

    # Grid & nodata checks
    if kind == "numeric_grid" or "grid" in asset:
        if kind == "numeric_grid" and "grid" not in asset:
            errors.append(f"{prefix}.grid: required for numeric_grid assets")
        elif "grid" in asset:
            _validate_grid(asset, prefix, errors)

    if "nodata" in asset and isinstance(asset["nodata"], bool):
        errors.append(f"{prefix}.nodata: boolean values are not allowed")

    # Units & Rights checks
    units = asset.get("units")
    if not _is_known(units):
        errors.append(f"{prefix}.units: must be a known, non-placeholder unit string")

    rights = asset.get("rights")
    if isinstance(rights, dict):
        if rights.get("access") != "public":
            errors.append(f"{prefix}.rights.access: public map manifests require rights.access == 'public'")
        redistribution = rights.get("redistribution")
        if redistribution not in ALLOWED_REDISTRIBUTION:
            errors.append(
                f"{prefix}.rights.redistribution: must be one of permitted, prohibited, conditional"
            )
        if delivery_mode == "hosted" and redistribution == "prohibited":
            errors.append(
                f"{prefix}.rights.redistribution: delivery_mode 'hosted' cannot have redistribution 'prohibited'"
            )
        if not _is_known(rights.get("license")):
            errors.append(f"{prefix}.rights.license: must be a known license string")
        if not _is_known(rights.get("attribution")):
            errors.append(f"{prefix}.rights.attribution: must be a known attribution string")
        if "terms_url" in rights:
            _validate_public_url(rights["terms_url"], f"{prefix}.rights.terms_url", errors)
        if isinstance(rights.get("fields"), list):
            for f_idx, field_name in enumerate(rights["fields"]):
                if isinstance(field_name, str) and field_name.strip().lower() in PII_FIELD_NAMES:
                    errors.append(
                        f"{prefix}.rights.fields[{f_idx}]: prohibited personal/owner field name detected"
                    )

    # Source editions checks
    source_editions = asset.get("source_editions")
    if isinstance(source_editions, list):
        for se_idx, item in enumerate(source_editions):
            if not isinstance(item, dict):
                continue
            se_prefix = f"{prefix}.source_editions[{se_idx}]"
            if "coverage_bounds" in item:
                _validate_wgs84_bounds(item["coverage_bounds"], se_prefix, errors)
            if "url" in item:
                _validate_public_url(item["url"], f"{se_prefix}.url", errors)

    # Temporal checks
    if "temporal" in asset:
        _validate_temporal(asset["temporal"], prefix, errors)

    # Parents deduplication & catalog resolution
    parents = asset.get("parents")
    resolved_parents: list[tuple[str, str, dict[str, Any]]] = []
    if isinstance(parents, list):
        seen_parents: set[tuple[str, str]] = set()
        for p_idx, parent in enumerate(parents):
            if not isinstance(parent, dict):
                continue
            p_id = parent.get("id")
            p_ed = parent.get("edition")
            if not isinstance(p_id, str) or not isinstance(p_ed, str):
                continue
            key = (p_id, p_ed)
            if key in seen_parents:
                errors.append(
                    f"{prefix}.parents[{p_idx}]: duplicate parent reference {p_id}@{p_ed}"
                )
                continue
            seen_parents.add(key)

            if catalog_records is None:
                continue
            rec = catalog_records.get(key)
            if rec is None:
                errors.append(
                    f"{prefix}.parents[{p_idx}]: catalog parent {p_id}@{p_ed} not found in catalog"
                )
                continue
            resolved_parents.append((p_id, p_ed, rec))

            p_status = rec.get("status")
            p_rights = rec.get("rights") if isinstance(rec.get("rights"), dict) else {}
            p_access = p_rights.get("access")
            p_review = p_rights.get("review")
            p_redist = p_rights.get("redistribution")
            p_dist = rec.get("distribution") if isinstance(rec.get("distribution"), dict) else {}
            p_dist_kind = p_dist.get("kind")

            if p_access != "public":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: restricted or non-public catalog parent "
                    f"{p_id}@{p_ed} (rights.access={p_access!r}) is forbidden in public manifests"
                )
            if p_status != "approved":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: catalog parent {p_id}@{p_ed} has status="
                    f"{p_status!r}; only 'approved' parents are allowed in public manifests"
                )
            if p_review != "approved":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: catalog parent {p_id}@{p_ed} has rights.review="
                    f"{p_review!r}; only 'approved' parents are allowed"
                )
            if p_dist_kind == "metadata":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: metadata-only catalog parent {p_id}@{p_ed} "
                    f"cannot back a public map asset"
                )
            if delivery_mode == "hosted" and p_redist != "permitted":
                errors.append(
                    f"{prefix}.parents[{p_idx}]: delivery_mode 'hosted' is forbidden for catalog "
                    f"parent {p_id}@{p_ed} with rights.redistribution={p_redist!r}"
                )
            if (
                delivery_mode == "direct"
                and p_redist == "prohibited"
                and isinstance(rights, dict)
                and rights.get("redistribution") != "prohibited"
            ):
                errors.append(
                    f"{prefix}.rights.redistribution: direct asset referencing prohibited parent "
                    f"{p_id}@{p_ed} must declare rights.redistribution == 'prohibited'"
                )
            if rec.get("synthetic") is True:
                if asset.get("synthetic") is not True:
                    errors.append(
                        f"{prefix}.synthetic: asset referencing synthetic parent {p_id}@{p_ed} "
                        f"must set synthetic: true"
                    )
                if not isinstance(rights, dict) or not _is_known(rights.get("display_warning")):
                    errors.append(
                        f"{prefix}.rights.display_warning: asset referencing synthetic parent "
                        f"{p_id}@{p_ed} must include a non-empty rights.display_warning"
                    )

    # Vertical datum & height semantics
    contains_height = asset.get("contains_elevation_or_depth")
    quantity = asset.get("quantity")
    quantity_is_height = isinstance(quantity, str) and quantity in HEIGHT_QUANTITIES
    parent_has_vertical = any(_has_structured_vertical(rec) for _, _, rec in resolved_parents)
    units_is_length = isinstance(units, str) and units in LENGTH_UNITS
    id_has_height_kw = isinstance(asset_id, str) and _asset_id_has_height_keyword(asset_id)

    if contains_height is False and (fmt == "terrarium" or quantity_is_height):
        errors.append(
            f"{prefix}.contains_elevation_or_depth: cannot be false when format is 'terrarium' "
            f"or quantity ({quantity!r}) is an elevation/depth quantity"
        )

    height_triggered = (
        contains_height is True
        or quantity_is_height
        or fmt == "terrarium"
        or (
            kind == "numeric_grid"
            and contains_height is not False
            and (
                "quantity" not in asset
                or quantity_is_height
                or units_is_length
                or parent_has_vertical
            )
        )
        or (
            contains_height is not False
            and parent_has_vertical
            and (units_is_length or id_has_height_kw)
        )
    )

    vdatum = asset.get("vertical_datum")
    if height_triggered and not isinstance(vdatum, dict):
        errors.append(
            f"{prefix}.vertical_datum: vertical_datum is required for elevation, depth, "
            f"bathymetry, water-level, flood/reach, and terrarium assets"
        )

    if (kind == "numeric_grid" or (kind == "raster" and height_triggered)) and "nodata" not in asset:
        errors.append(
            f"{prefix}.nodata: nodata is required for numeric_grid and elevation/depth raster assets"
        )

    if isinstance(vdatum, dict):
        if vdatum.get("datum") not in ALLOWED_VERTICAL_DATUMS:
            errors.append(f"{prefix}.vertical_datum.datum: unsupported datum {vdatum.get('datum')!r}")
        if not _is_known(vdatum.get("epoch")):
            errors.append(f"{prefix}.vertical_datum.epoch: epoch must be a known, non-placeholder string")
        vd_units = vdatum.get("units")
        if vd_units not in LENGTH_UNITS:
            errors.append(f"{prefix}.vertical_datum.units: must be one of m, ft, ftUS")
        if vdatum.get("positive") not in ALLOWED_VERTICAL_POSITIVE:
            errors.append(f"{prefix}.vertical_datum.positive: must be 'up' or 'down'")
        if units_is_length and vd_units in LENGTH_UNITS and units != vd_units:
            errors.append(
                f"{prefix}.vertical_datum.units: asset units ({units!r}) must match "
                f"vertical_datum.units ({vd_units!r})"
            )


def validate_manifest(data: Any, catalog_root: Path | str | None = None) -> list[str]:
    """Validate an in-memory map manifest dict against schema, semantic, privacy, and catalog rules.

    Returns an ordered list of human-readable error strings (empty list means valid).
    """
    errors: list[str] = []

    if not isinstance(data, dict):
        return ["$: type: manifest root must be a JSON object"]

    # 1. Pre-schema deep walk (non-finite floats, NUL bytes, PRIVATE leaks, non-str keys)
    _pre_schema_walk(data, [], errors)

    # 2. JSON Schema Draft 2020-12 validation
    try:
        validator = _get_schema_validator()
    except Exception as exc:
        errors.append(f"$: schema: failed to load manifest schema ({type(exc).__name__}: {_scrub(str(exc))})")
    else:
        schema_errors = sorted(
            validator.iter_errors(data),
            key=lambda err: ([str(p) for p in err.path], err.validator, err.message),
        )
        for err in schema_errors:
            jpath = _format_json_path(list(err.path))
            msg = _scrub(err.message)
            errors.append(f"{jpath}: schema.{err.validator}: {msg}")

    # 3. Top-level strict Python type, ID, date, and timestamp checks
    sv = data.get("schema_version")
    if not (_is_strict_int(sv) and sv == SCHEMA_VERSION):
        errors.append(
            f"$.schema_version: must be integer {SCHEMA_VERSION} (bool is not allowed)"
        )

    manifest_id = data.get("manifest_id")
    if isinstance(manifest_id, str) and ".." in manifest_id:
        errors.append("$.manifest_id: '..' path traversal sequence is forbidden")

    edition = data.get("edition")
    if isinstance(edition, str) and not _is_valid_edition_date(edition):
        errors.append(f"$.edition: invalid calendar date or format in edition {edition!r}")

    published_at = data.get("published_at")
    if isinstance(published_at, str) and _parse_utc_timestamp(published_at) is None:
        errors.append("$.published_at: must be a valid UTC RFC 3339 timestamp ending in 'Z'")

    supersedes = data.get("supersedes")
    if isinstance(supersedes, dict):
        sup_id = supersedes.get("manifest_id")
        if isinstance(sup_id, str) and ".." in sup_id:
            errors.append("$.supersedes.manifest_id: '..' path traversal sequence is forbidden")
        sup_ed = supersedes.get("edition")
        if isinstance(sup_ed, str) and not _is_valid_edition_date(sup_ed):
            errors.append(
                f"$.supersedes.edition: invalid calendar date or format in edition {sup_ed!r}"
            )

    # 4. Catalog parent records loading
    catalog_records: dict[tuple[str, str], dict[str, Any]] | None = None
    if catalog_root is not None:
        try:
            catalog_records = load_catalog_records(catalog_root)
        except ManifestLoadError as exc:
            errors.append(f"$: catalog: {_scrub(str(exc))}")
    else:
        discovered = find_catalog_root()
        if discovered is None:
            errors.append("$: catalog: could not locate catalog root (provide catalog_root)")
        else:
            try:
                catalog_records = load_catalog_records(discovered)
            except ManifestLoadError as exc:
                errors.append(f"$: catalog: {_scrub(str(exc))}")

    # 5. Per-asset semantic & policy checks
    assets = data.get("assets")
    if isinstance(assets, list):
        seen_ids: set[str] = set()
        for idx, asset in enumerate(assets):
            _validate_asset(asset, idx, seen_ids, catalog_records, errors)

    # Deduplicate while preserving deterministic order and scrubbing any accidental private strings.
    deduped: list[str] = []
    seen_msgs: set[str] = set()
    for err in errors:
        clean = _scrub(err)
        if clean not in seen_msgs:
            seen_msgs.add(clean)
            deduped.append(clean)
    return deduped


def validate_manifest_file(
    path: Path | str, catalog_root: Path | str | None = None
) -> list[str]:
    """Validate a map manifest JSON file on disk (including raw UTF-8, size, symlink, and privacy checks)."""
    file_path = Path(path)
    try:
        raw_text = read_utf8_file_strict(file_path, max_bytes=MAX_MANIFEST_BYTES)
    except ManifestLoadError as exc:
        return [f"$: load: {_scrub(str(exc))}"]

    if PRIVATE.search(raw_text):
        return ["$: privacy: possible private path, credential, or PII detected in manifest file"]

    try:
        data = parse_json_strict(raw_text, source=file_path.name or "<file>")
    except ManifestLoadError as exc:
        return [f"$: load: {_scrub(str(exc))}"]

    resolved_root: Path | str | None = catalog_root
    if resolved_root is None:
        resolved_root = find_catalog_root(start=file_path.resolve().parent)

    return validate_manifest(data, catalog_root=resolved_root)


def assert_valid_manifest(data: Any, catalog_root: Path | str | None = None) -> None:
    """Raise ValueError with all structured errors if the manifest is invalid."""
    errors = validate_manifest(data, catalog_root=catalog_root)
    if errors:
        raise ValueError("Invalid map manifest:\n" + "\n".join(f"  - {e}" for e in errors))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m maps.validate",
        description="Validate v1 Provincetown map asset manifest files against schema and catalog policy.",
    )
    parser.add_argument(
        "manifests",
        nargs="+",
        help="One or more map manifest JSON file paths to validate.",
    )
    parser.add_argument(
        "--catalog-root",
        default=None,
        help="Path to the data-catalog repository root (auto-detected if omitted).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON validation results to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    results: list[dict[str, Any]] = []
    all_valid = True

    for raw_path in args.manifests:
        errors = validate_manifest_file(raw_path, catalog_root=args.catalog_root)
        valid = not errors
        if not valid:
            all_valid = False
        asset_count: int | None = None
        if valid:
            try:
                loaded = parse_json_strict(read_utf8_file_strict(raw_path))
                if isinstance(loaded, dict) and isinstance(loaded.get("assets"), list):
                    asset_count = len(loaded["assets"])
            except ManifestLoadError:
                asset_count = None
        results.append(
            {
                "path": raw_path,
                "valid": valid,
                "asset_count": asset_count,
                "errors": errors,
            }
        )

    if args.as_json:
        print(
            json.dumps(
                {"valid": all_valid, "results": results},
                sort_keys=True,
                indent=2,
            )
        )
    else:
        for item in results:
            if item["valid"]:
                count = item["asset_count"]
                suffix = f" ({count} assets)" if count is not None else ""
                print(f"OK: {item['path']}{suffix}")
            else:
                print(f"INVALID: {item['path']}", file=sys.stderr)
                for err in item["errors"]:
                    print(f"  - {err}", file=sys.stderr)

    return 0 if all_valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
